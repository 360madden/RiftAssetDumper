"""RA-2n: prepare exact terrain source receipts with the existing C# producer.

No game process, new world importer, or geometry/world promotion. A fresh
bundle is published only after retained NIF, manifest, archive and receipts
agree. The expected namespace is explicit; world2 is never renamed to world.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import audit_nif_native_terrain as native  # noqa: E402
from scripts.audit_live_archive_samples import sha256_file  # noqa: E402
from scripts.audit_nif_terrain_node_transform import _child_refs, parse_niavobject  # noqa: E402
from scripts.extract_live_nifs import decompress_payload, read_archive_table_streaming  # noqa: E402
from scripts.join_live_archive_manifest_samples import _relative_pak_path  # noqa: E402

MAX_MANIFEST = 128 * 1024 * 1024
MAX_LISTING = 512 * 1024 * 1024
MAX_JSON = 16 * 1024 * 1024
MAX_ROWS = 1_000_000
SHA256 = re.compile(r"[0-9a-f]{64}")
ARCHIVE = re.compile(r"assets\.[0-9]{3}")
WORLD = re.compile(r"world[0-9]{0,4}")
IDENTITY = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def exact(value: Any, expected: Any) -> bool:
    # JSON booleans and floats must not alias integer selectors.
    return type(value) is type(expected) and value == expected


def unique_keys(pairs: list[tuple[str, Any]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def bounded_bytes(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(0 < len(data) <= limit, "input missing, empty or oversized")
    return data


def read_json(path: Path) -> dict:
    obj = json.loads(bounded_bytes(path, MAX_JSON).decode("utf-8-sig"), object_pairs_hook=unique_keys)
    require(isinstance(obj, dict), "receipt must be a JSON object")
    return obj


def fnv1(name: str) -> int:
    value = 2166136261
    for byte in name.encode("ascii"):
        value = ((value * 16777619) & 0xFFFFFFFF) ^ byte
    return value


def terrain_identity(source: bytes, expected_sha256: str, mesh_index: int, world: str) -> dict:
    """Only admit the complete 256-unit, 129x129 full-resolution terrain profile."""
    require(WORLD.fullmatch(world) is not None, "unsupported terrain namespace")
    report, bodies = native.decode(source, expected_sha256, mesh_index)
    geometry = report["geometry"]
    require(
        geometry["sourceLocalGeometryQualified"] and geometry["side"] == 129,
        "full-resolution source-local terrain geometry is not qualified",
    )
    blocks, _ = native.read_blocks(source)
    root = struct.unpack_from("<I", source, len(source) - 4)[0]
    require(
        root == 0 and blocks[root].kind == "NiTerrainNode"
        and sum(block.kind == "NiMesh" for block in blocks) == 1,
        "expected one terrain root and one mesh",
    )
    parent = parse_niavobject(blocks[root].data)
    mesh = parse_niavobject(blocks[mesh_index].data)
    children, effects, _ = _child_refs(blocks[root].data, parent["byteCount"])
    require(children == [mesh_index] and not effects, "terrain root must directly own the sole mesh")
    for obj in (parent, mesh):
        require(
            obj["rotationRows"] == IDENTITY and obj["scale"] == 1.0
            and obj["controllerIndex"] == -1 and obj["collisionIndex"] == -1,
            "unsupported terrain transform or controller/collision link",
        )
    require(mesh["translation"] == [0.0, 0.0, 0.0], "mesh-local translation is not identity")
    x, y, z = parent["translation"]
    require(
        y == 0 and abs(x) <= 2**24 and abs(z) <= 2**24 and x % 256 == 0 and z % 256 == 0,
        "terrain root origin is not aligned to the source tile grid",
    )
    first = struct.unpack_from("<3f", bodies["POSITION"])
    last = struct.unpack_from("<3f", bodies["POSITION"], len(bodies["POSITION"]) - 12)
    require((first[0], first[2], last[0], last[2]) == (0, 0, 256, 256), "unexpected tile extent")
    return {
        "logicalNameCandidate": f"{world}_terrain_{int(x)}_{int(z)}.nif",
        "namespace": world,
        "rootBlock": root,
        "meshBlock": mesh_index,
        "rootTranslation": [int(x), 0, int(z)],
        "sourceNifSha256": native.digest(source),
        "contentIdPrefix": hashlib.sha1(source).hexdigest()[:16],
        "decodedBytes": len(source),
        "vertices": geometry["vertexCount"],
        "triangles": geometry["triangleRecords"],
    }


def manifest_count(raw: bytes) -> int:
    """Read only the table extent/count, not the entries: C# parses the rows."""
    require(len(raw) >= 80 and raw[:4] == b"TWAM", "invalid primary manifest header")
    offset, size, count, stride = struct.unpack_from("<4I", raw, 32)
    require(
        0 < count <= MAX_ROWS and stride == 58 and offset >= 80
        and size == count * stride and offset + size <= len(raw),
        "invalid manifest entry table extent",
    )
    return count


def resolve_row(listing: Path, identity: dict, count: int) -> dict:
    """Require a complete unfiltered C# listing; select by name before content.

    ID-filtered results cannot detect a name hash/length on another content ID.
    """
    name = identity["logicalNameCandidate"]
    h = fnv1(name)
    matches = []
    seen = total = 0
    with listing.open("rb") as stream:
        while line := stream.readline(65537):
            total += len(line)
            require(len(line) <= 65536 and total <= MAX_LISTING, "manifest listing exceeds work bound")
            require(seen < count, "manifest listing contains extra rows")
            row = json.loads(line.decode("utf-8-sig" if seen == 0 else "utf-8"), object_pairs_hook=unique_keys)
            require(isinstance(row, dict) and exact(row.get("Index"), seen), "manifest listing incomplete or reordered")
            hash_value = row.get("FilenameFnv1Hash")
            length = row.get("NameLength")
            require(type(hash_value) is int and 0 <= hash_value <= 0xFFFFFFFF
                    and type(length) is int and 0 <= length <= 65535, "invalid manifest filename metadata")
            if hash_value == h and length == len(name):
                matches.append(row)
                require(len(matches) == 1, "ambiguous manifest filename hash and length")
            seen += 1
    require(seen == count and len(matches) == 1, "incomplete manifest listing or missing terrain name")
    row = matches[0]
    require(exact(row.get("IdPrefix"), identity["contentIdPrefix"])
            and exact(row.get("Size"), identity["decodedBytes"]), "manifest row disagrees with retained NIF")
    for key in ("PakIndex", "PakOffset"):
        require(type(row.get(key)) is int and row[key] >= 0, "invalid manifest location")
    return row


def source_selectors(row: dict) -> dict:
    return {
        "IdPrefix": row["IdPrefix"], "ManifestEntryIndex": row["Index"],
        "FilenameFnv1Hash": row["FilenameFnv1Hash"], "PakIndex": row["PakIndex"],
        "PakOffset": row["PakOffset"],
    }


def check_fields(actual: dict, expected: dict) -> None:
    require(isinstance(actual, dict), "receipt source is not an object")
    for key, value in expected.items():
        require(exact(actual.get(key), value), f"receipt disagrees on {key}")


def verify_extraction(report_path: Path, row: dict, archive_name: str, archive: Path, source: bytes) -> dict:
    report = read_json(report_path)
    archives = report.get("Archives")
    require(isinstance(archives, list) and len(archives) == 1, "expected one archive extraction summary")
    summary = archives[0]
    check_fields(summary, {"ArchiveName": archive_name, "Written": 1, "Failed": 0})
    samples = summary.get("Samples")
    require(isinstance(samples, list) and len(samples) == 1, "expected exactly one extracted sample")
    sample = samples[0]
    check_fields(sample, {**source_selectors(row), "ArchiveName": archive_name,
                          "UnpackedSize": len(source), "UnpackedSha1": hashlib.sha1(source).hexdigest()})
    relative = _relative_pak_path(sample.get("RelativePath"))
    root = report_path.parent.resolve()
    target = (root / relative).resolve()
    require(target.is_relative_to(root), "extraction output escapes its directory")
    require(bounded_bytes(target, native.MAX_SOURCE) == source, "extracted NIF differs from retained bytes")

    # Independently re-read the actual packed member, not merely its receipt.
    entries = read_archive_table_streaming(str(archive))
    index = sample.get("EntryIndex")
    require(type(index) is int and 0 <= index < len(entries), "invalid archive entry index")
    entry = entries[index]
    require(not entry["is_null"] and entry["id_prefix"] == row["IdPrefix"], "archive content ID mismatch")
    size, offset = entry["size"], entry["offset"]
    with archive.open("rb") as stream:
        header = stream.read(20)
        header_size, entry_count = struct.unpack_from("<II", header, 8)
        require(entry_count == len(entries) and 0 < size <= native.MAX_SOURCE
                and offset >= header_size + 44 * entry_count
                and offset + size <= archive.stat().st_size, "packed archive entry outside bounds")
        stream.seek(offset)
        packed = stream.read(size)
    packed_sha1 = hashlib.sha1(packed).hexdigest()
    require(len(packed) == size and packed_sha1 == entry["sha1"], "packed bytes disagree with archive table")
    check_fields(sample, {"PackedSize": size, "PackedSha1": packed_sha1})
    require(entry["compression"] in (0, 1) and decompress_payload(entry, packed, max_decoded_bytes=native.MAX_SOURCE) == source,
            "independent packed decode differs from retained NIF")
    return {"ArchiveName": archive_name, "EntryIndex": index, "packedSha256": native.digest(packed)}


def verify_probe(probe_path: Path, row: dict, archive: dict, source: bytes) -> None:
    probe = read_json(probe_path)
    check_fields(probe, {"Length": len(source)})
    check_fields(probe.get("Source"), {**source_selectors(row), "ArchiveName": archive["ArchiveName"],
                                       "EntryIndex": archive["EntryIndex"]})
    header = probe.get("Header")
    require(isinstance(header, dict) and header.get("Warnings") == [], "unqualified C# NIF header")
    blocks, strings = native.read_blocks(source)
    check_fields(header, {"Version": 0x14060000, "Endian": 1, "UserVersion": 0, "GroupCount": 0,
                          "BlockCount": len(blocks), "StringCount": len(strings), "BlockDataOffset": blocks[0].offset})
    reported_blocks, types, reported_strings = header.get("Blocks"), header.get("BlockTypes"), header.get("Strings")
    require(isinstance(reported_blocks, list) and len(reported_blocks) == len(blocks)
            and isinstance(types, list) and isinstance(reported_strings, list)
            and len(reported_strings) == len(strings), "incomplete C# header tables")
    for i, (actual, expected) in enumerate(zip(reported_blocks, blocks, strict=True)):
        check_fields(actual, {"Index": i, "DataOffset": expected.offset, "Size": len(expected.data)})
        type_index = actual.get("TypeIndex")
        require(type(type_index) is int and 0 <= type_index < len(types), "invalid C# type index")
        check_fields(types[type_index], {"Name": expected.kind})
    for i, (actual, value) in enumerate(zip(reported_strings, strings, strict=True)):
        check_fields(actual, {"Index": i, "Value": value})


def run_cli(command: list[str], args: list[str]) -> None:
    # Literal argv, no shell, no game executable, bounded lifetime.
    result = subprocess.run([*command, *args], timeout=180, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=False)
    if result.returncode:
        raise ValueError(f"existing C# {args[0]} command failed (exit {result.returncode})")


def prepare(
    *, source_path: Path, source_sha256: str, mesh_index: int, world: str,
    manifest: Path, manifest_sha256: str, archive_root: Path, archive_name: str,
    dll: Path, output: Path, roll_forward_major: bool = False,
) -> dict:
    """Acquire the exact existing C# receipts; never fabricate importer inputs."""
    require(SHA256.fullmatch(source_sha256) is not None and SHA256.fullmatch(manifest_sha256) is not None,
            "expected hashes must be lowercase SHA-256")
    require(ARCHIVE.fullmatch(archive_name) is not None, "invalid archive name")
    require(manifest.name.lower() == "assets64.manifest", "primary manifest required")
    require(dll.name == "RiftAssetDumper.dll" and dll.is_file(), "built RiftAssetDumper DLL required")
    output = output.resolve()
    allowed = (ROOT / "Exports").resolve()
    require(output != allowed and output.is_relative_to(allowed) and not output.exists()
            and not output.is_relative_to(archive_root.resolve()), "fresh output under Exports required")
    source = bounded_bytes(source_path, native.MAX_SOURCE)
    identity = terrain_identity(source, source_sha256, mesh_index, world)
    raw_manifest = bounded_bytes(manifest, MAX_MANIFEST)
    require(native.digest(raw_manifest) == manifest_sha256, "primary manifest SHA256 mismatch")
    count = manifest_count(raw_manifest)
    archive = archive_root / "Assets" / archive_name
    # The established C# extractor still reads the full archive at once.
    # Constrain that allocation rather than implying the Python streaming
    # reader also bounds the child process's memory footprint.
    require(0 < archive.stat().st_size <= 256 * 1024 * 1024, "archive size outside source bounds")
    archive_sha = sha256_file(archive)
    command = ["dotnet", "exec", *(["--roll-forward", "Major"] if roll_forward_major else []), str(dll.resolve())]
    common = ["--root", str(archive_root.resolve()), "--manifest", str(manifest.resolve())]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".terrain-preflight-", dir=output.parent) as temp:
        tmp = Path(temp)
        listing = tmp / "entries.jsonl"
        run_cli(command, ["list-entries", *common, "--out", str(listing)])
        row = resolve_row(listing, identity, count)
        stage = tmp / "bundle"
        stage.mkdir()
        selectors = ["--archive", archive_name, "--manifest-index", str(row["Index"])]
        run_cli(command, ["extract-archives", *common, *selectors, "--max-total", "1", "--out", str(stage)])
        extraction = stage / "extract-report.json"
        provenance = verify_extraction(extraction, row, archive_name, archive, source)
        probe = stage / "terrain-probe.json"
        run_cli(command, ["probe-nif", *common, *selectors, "--id", row["IdPrefix"],
                          "--fnv", f"0x{row['FilenameFnv1Hash']:08x}", "--require-unique", "--out", str(probe)])
        verify_probe(probe, row, provenance, source)
        require(sha256_file(manifest) == manifest_sha256 and sha256_file(archive) == archive_sha
                and sha256_file(source_path) == source_sha256, "source files changed during preparation")
        report = {
            **identity, "manifestSha256": manifest_sha256, "manifestRow": source_selectors(row),
            "manifestFilenameHashAndLengthUnique": True, "archiveSha256": archive_sha,
            "archiveSource": provenance, "extractionReceiptSha256": sha256_file(extraction),
            "probeReceiptSha256": sha256_file(probe),
            "canonicalWorldImporterNamespace": world == "world",
            "worldPlacementQualified": False, "collisionQualified": False,
            "riftworldModelReady": False, "navigationQualified": False,
        }
        (stage / "terrain-source-preflight.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8",
        )
        # A failed run removes only its own staging directory.
        require(not output.exists(), "output appeared during preparation")
        stage.rename(output)
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--nif", type=Path, required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--mesh-block", type=int, required=True)
    p.add_argument("--world-prefix", required=True)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--manifest-sha256", required=True)
    p.add_argument("--archive-root", type=Path, required=True)
    p.add_argument("--archive", required=True)
    p.add_argument("--dll", type=Path, required=True)
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--roll-forward-major", action="store_true")
    a = p.parse_args(argv)
    try:
        report = prepare(source_path=a.nif, source_sha256=a.sha256, mesh_index=a.mesh_block,
                         world=a.world_prefix, manifest=a.manifest, manifest_sha256=a.manifest_sha256,
                         archive_root=a.archive_root, archive_name=a.archive, dll=a.dll,
                         output=a.out_dir, roll_forward_major=a.roll_forward_major)
        print(f"Prepared {report['logicalNameCandidate']}: {report['triangles']} native triangles; source-only")
        return 0
    except (OSError, ValueError, KeyError, TypeError, struct.error, subprocess.SubprocessError) as exc:
        print(f"Terrain source preparation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
