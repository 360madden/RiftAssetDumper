"""RA-2m: decode the native, single-region Gamebryo 20.6 terrain profile.

Source-local geometry only. No placement, collision, traversal, or general NIF
export promotion. NifTools nif.xml (NiRenderObject, NiMesh, DataStreamRef,
NiDataStream) defines the field ordering; real archive bytes verify the profile.
The legacy 29-byte heuristic is deliberately not changed in other consumers.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import statistics
import struct
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.audit_live_archive_samples import write_report  # noqa: E402
from scripts.audit_nif_terrain_node_transform import parse_niavobject  # noqa: E402
from scripts.extract_live_nifs import _atomic_write_bytes  # noqa: E402

MAX_SOURCE = 16 * 1024 * 1024
MAGIC = b"Gamebryo File Format, Version 20.6.0.0\n"
# Exact component enums and element widths, not guessed from payload lengths.
FORMATS = {
    "POSITION": (0x30437, 12),
    "NORMAL": (0x30437, 12),
    "TEXCOORD": (0x20436, 8),
    "COLOR": (0x4013C, 4),
    "INDEX": (0x10215, 2),
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Cursor:
    """Bounded cursor; all fields are explicitly little endian."""

    def __init__(self, data: bytes, offset: int = 0):
        self.data = data
        self.offset = offset

    def take(self, count: int) -> bytes:
        if count < 0 or self.offset + count > len(self.data):
            raise ValueError("truncated source field")
        start = self.offset
        self.offset += count
        return self.data[start : self.offset]

    def read(self, fmt: str) -> tuple:
        return struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))

    def u32(self) -> int:
        return self.read("I")[0]

    def string(self, limit: int) -> str:
        n = self.u32()
        if n > limit:
            raise ValueError("oversized source string")
        return self.take(n).decode("utf-8")


@dataclass(frozen=True)
class Block:
    kind: str
    offset: int
    data: bytes


def read_blocks(source: bytes) -> tuple[list[Block], list[str]]:
    """Read actual serialized block/string tables, not an editable probe report.

    Narrow version/user-version/endian/group/footer constraints are intentional;
    unsupported file layouts must use their own qualified reader.
    """
    if not len(MAGIC) < len(source) <= MAX_SOURCE or not source.startswith(MAGIC):
        raise ValueError("unsupported or oversized NIF")
    c = Cursor(source, len(MAGIC))
    version, endian, user, n, nt = c.read("IBIIH")
    if (version, endian, user) != (0x14060000, 1, 0) or not 1 <= n <= 4096 or not 1 <= nt <= n:
        raise ValueError("unsupported NIF header profile")
    types = [c.string(256) for _ in range(nt)]
    type_ids = c.read(f"{n}H")
    sizes = c.read(f"{n}I")
    ns, max_string = c.read("II")
    if ns > 8192 or max_string > 65536 or any(i >= nt for i in type_ids):
        raise ValueError("invalid block/string table")
    strings = [c.string(max_string) for _ in range(ns)]
    if c.u32() != 0:
        raise ValueError("grouped NIF unsupported")
    # One root index at the footer is part of this observed profile.
    if sum(sizes) + 8 != len(source) - c.offset:
        raise ValueError("block sizes do not cover exact source extent")
    blocks = [Block(types[i], c.offset, c.take(size)) for i, size in zip(type_ids, sizes, strict=True)]
    roots, root = c.read("II")
    if roots != 1 or root >= n or blocks[root].kind not in ("NiNode", "NiTerrainNode"):
        raise ValueError("unsupported root footer")
    return blocks, strings


def read_stream(block: Block, semantic: str) -> tuple[bytes, dict]:
    """Parse one region and one component, then consume the trailing flag.

    The old length-minus-size slice read from offset 29, incorrectly treating
    the flag as a prefix. The on-disk record has data at offset 28 instead.
    """
    fields = block.kind.split("\x01")
    expected_usage = "0" if semantic == "INDEX" else "1"
    if len(fields) != 3 or fields[:2] != ["NiDataStream", expected_usage] or fields[2] not in ("19", "21"):
        raise ValueError("unsupported stream usage/access")
    c = Cursor(block.data)
    size, cloning, region_count, start, count, components, fmt = c.read("7I")
    expected_format, stride = FORMATS[semantic]
    if (
        cloning not in (0, 1)
        or (region_count, start, components) != (1, 0, 1)
        or fmt != expected_format
        or not 0 < count <= 196608
        or size != count * stride
    ):
        raise ValueError("unsupported stream descriptor/region")
    data = c.take(size)
    flag = c.read("B")[0]
    if flag not in (0, 1) or c.offset != len(block.data):
        raise ValueError("invalid streamable flag or trailing bytes")
    return data, {
        "usage": int(fields[1]),
        "access": int(fields[2]),
        "cloneBehavior": cloning,
        "regionStart": start,
        "elementCount": count,
        "componentFormat": f"0x{fmt:08x}",
        "elementBytes": stride,
        "dataOffsetInBlock": 28,
        "dataOffsetInNif": block.offset + 28,
        "payloadBytes": size,
        "payloadSha256": digest(data),
        "streamable": bool(flag),
    }


def read_mesh(blocks: list[Block], strings: list[str], mesh_index: int) -> tuple[dict, dict[str, bytes]]:
    if not 0 <= mesh_index < len(blocks) or blocks[mesh_index].kind != "NiMesh":
        raise ValueError("selected block is not NiMesh")
    mesh = blocks[mesh_index].data
    transform = parse_niavobject(mesh)
    c = Cursor(mesh, transform["byteCount"])
    # MaterialData is variable length generally. Require one material for this
    # profile, and consume its fields before interpreting the primitive.
    materials = c.u32()
    if materials != 1:
        raise ValueError("unsupported material count")
    name, extra, active, update = c.read("IiiB")
    if name >= len(strings) or active not in (-1, 0) or update not in (0, 1):
        raise ValueError("invalid material data")
    primitive_offset = c.offset
    primitive, submeshes, instanced = c.read("IHB")
    sphere = c.read("4f")
    if (primitive, submeshes, instanced) != (0, 1, 0):
        raise ValueError("only non-instanced triangle lists with one submesh are supported")
    if not all(math.isfinite(v) for v in sphere) or sphere[3] < 0:
        raise ValueError("invalid mesh bounds")
    n = c.u32()
    if n not in (4, 5):
        raise ValueError("unsupported terrain stream count")
    bodies: dict[str, bytes] = {}
    descriptors = {}
    targets = set()
    for _ in range(n):
        offset = c.offset
        target, instance, maps, region, components, string_index, ordinal = c.read("IBHHIII")
        if (instance, maps, region, components, ordinal) != (0, 1, 0, 1, 0):
            raise ValueError("unsupported stream binding")
        if target >= len(blocks) or target in targets or string_index >= len(strings):
            raise ValueError("invalid stream reference")
        semantic = strings[string_index]
        if semantic not in FORMATS or semantic in bodies:
            raise ValueError("unsupported or duplicate stream semantic")
        targets.add(target)
        bodies[semantic], descriptor = read_stream(blocks[target], semantic)
        descriptors[semantic] = {"block": target, "bindingOffset": offset, **descriptor}
    if not {"POSITION", "NORMAL", "COLOR", "INDEX"} <= bodies.keys() or c.u32() != 0 or c.offset != len(mesh):
        raise ValueError("missing streams or unsupported mesh modifiers")
    return {
        "block": mesh_index,
        "meshSha256": digest(mesh),
        "primitive": "triangles",
        "primitiveValue": primitive,
        "primitiveOffset": primitive_offset,
        "submeshes": submeshes,
        "materialNameIndex": name,
        "materialExtraData": extra,
        "materialActive": active,
        "boundingSphere": list(sphere),
        "streams": descriptors,
    }, bodies


def inspect_geometry(bodies: dict[str, bytes]) -> dict:
    positions = list(struct.iter_unpack("<3f", bodies["POSITION"]))
    normals = list(struct.iter_unpack("<3f", bodies["NORMAL"]))
    if len(normals) != len(positions) or not 4 <= len(positions) <= 65536:
        raise ValueError("mismatched vertex streams")
    if len(bodies["COLOR"]) != 4 * len(positions) or (
        "TEXCOORD" in bodies and len(bodies["TEXCOORD"]) != 8 * len(positions)
    ):
        raise ValueError("mismatched attribute counts")
    if not all(math.isfinite(x) for row in positions + normals for x in row):
        raise ValueError("nonfinite vertex data")
    if "TEXCOORD" in bodies and not all(
        math.isfinite(x) for uv in struct.iter_unpack("<2f", bodies["TEXCOORD"]) for x in uv
    ):
        raise ValueError("nonfinite UV data")
    side = math.isqrt(len(positions))
    if side * side != len(positions) or len(bodies["INDEX"]) != 12 * (side - 1) ** 2:
        raise ValueError("not a complete square-grid triangle record set")
    normal_error = max(abs(math.sqrt(sum(v * v for v in n)) - 1) for n in normals)
    # Logical row/column connectivity and actual spatial geometry are separate.
    cells: dict[tuple[int, int], list[frozenset[int]]] = defaultdict(list)
    edge_counts: Counter = Counter()
    invalid = duplicate = nonlocal_faces = zero = weak = 0
    dots = []
    for a, b, c in struct.iter_unpack("<3H", bodies["INDEX"]):
        if max(a, b, c) >= len(positions):
            invalid += 1
            continue
        if len({a, b, c}) != 3:
            duplicate += 1
            continue
        x, z = min(i % side for i in (a, b, c)), min(i // side for i in (a, b, c))
        if max(i % side for i in (a, b, c)) != x + 1 or max(i // side for i in (a, b, c)) != z + 1:
            nonlocal_faces += 1
            continue
        cells[x, z].append(frozenset((a, b, c)))
        for u, v in ((a, b), (b, c), (c, a)):
            edge_counts[tuple(sorted((u, v)))] += 1
        pa, pb, pc = (positions[i] for i in (a, b, c))
        ab = [pb[k] - pa[k] for k in range(3)]
        ac = [pc[k] - pa[k] for k in range(3)]
        cross = (ab[1] * ac[2] - ab[2] * ac[1], ab[2] * ac[0] - ab[0] * ac[2], ab[0] * ac[1] - ab[1] * ac[0])
        normal = [sum(normals[i][k] for i in (a, b, c)) / 3 for k in range(3)]
        scale = math.sqrt(sum(v * v for v in cross) * sum(v * v for v in normal))
        if scale <= 1e-10:
            zero += 1
            continue
        dot = sum(u * v for u, v in zip(cross, normal, strict=True)) / scale
        dots.append(dot)
        weak += dot < 0.99
    # Each logical cell must contain two distinct triangles sharing the
    # diagonal (not a side), covering all four vertices exactly.
    bad_cells = 0
    for faces in cells.values():
        if len(faces) != 2 or len(faces[0] | faces[1]) != 4 or len(faces[0] & faces[1]) != 2:
            bad_cells += 1
            continue
        u, v = faces[0] & faces[1]
        if abs(u % side - v % side) != 1 or abs(u // side - v // side) != 1:
            bad_cells += 1
    edge_hist = Counter(edge_counts.values())
    cell_count = (side - 1) ** 2
    logical = (
        invalid == duplicate == nonlocal_faces == bad_cells == 0
        and len(cells) == cell_count
        and edge_hist == {1: 4 * (side - 1), 2: 3 * (side - 1) ** 2 - 2 * (side - 1)}
    )
    x0, _, z0 = positions[0]
    dx = (positions[side - 1][0] - x0) / (side - 1)
    dz = (positions[-1][2] - z0) / (side - 1)
    regular = (
        dx > 0
        and dz > 0
        and all(
            abs(p[0] - (x0 + (i % side) * dx)) <= 1e-4 and abs(p[2] - (z0 + (i // side) * dz)) <= 1e-4
            for i, p in enumerate(positions)
        )
    )
    geometry = logical and regular and zero == weak == 0 and normal_error <= 0.05
    return {
        "side": side,
        "vertexCount": len(positions),
        "triangleRecords": len(bodies["INDEX"]) // 6,
        "invalidIndices": invalid,
        "duplicateTriangleIndices": duplicate,
        "nonlocalTriangles": nonlocal_faces,
        "gridCellsCovered": len(cells),
        "expectedCells": cell_count,
        "badCellTriangulations": bad_cells,
        "edgeIncidenceHistogram": dict(sorted(edge_hist.items())),
        "regularXZGrid": regular,
        "uniqueXZPositions": len({(p[0], p[2]) for p in positions}),
        "degenerateGeometryOrNormal": zero,
        "normalDotBelow099": weak,
        "minimumNormalDot": min(dots, default=None),
        "meanNormalDot": statistics.fmean(dots) if dots else None,
        "maxUnitNormalError": normal_error,
        "nativeGridConnectivityQualified": logical,
        "sourceLocalGeometryQualified": geometry,
    }


def decode(source: bytes, expected_sha256: str, mesh_index: int) -> tuple[dict, dict[str, bytes]]:
    if digest(source) != expected_sha256.lower():
        raise ValueError("source NIF SHA256 mismatch")
    blocks, strings = read_blocks(source)
    metadata, bodies = read_mesh(blocks, strings, mesh_index)
    report = {
        "schema": "ra2m-native-terrain-source/1",
        "sourceNifSha256": digest(source),
        "mesh": metadata,
        "geometry": inspect_geometry(bodies),
        "consumerBoundary": {
            "worldPlacementQualified": False,
            "collisionQualified": False,
            "riftworldModelReady": False,
            "riftworldSceneReady": False,
        },
    }
    return report, bodies


def analyze(source: bytes, expected_sha256: str, mesh_index: int) -> dict:
    return decode(source, expected_sha256, mesh_index)[0]


def encode_source_obj(bodies: dict[str, bytes], source_sha256: str) -> bytes:
    """Preserve source-local coordinates, UVs, normals and native face order.

    This explicit opt-in path never changes the legacy general NIF exporter.
    Validate the actual bodies, rather than trusting a caller-supplied flag.
    """
    if not inspect_geometry(bodies)["sourceLocalGeometryQualified"]:
        raise ValueError("source-local geometry did not pass validation")
    lines = [
        "# RiftAssetDumper source-local geometry; not world placement or collision",
        f"# Source NIF SHA256: {source_sha256}",
    ]
    for label, semantic, fmt in (("v", "POSITION", "<3f"), ("vn", "NORMAL", "<3f"), ("vt", "TEXCOORD", "<2f")):
        if semantic in bodies:
            lines.extend(
                label + " " + " ".join(format(x, ".9g") for x in row)
                for row in struct.iter_unpack(fmt, bodies[semantic])
            )
    # OBJ indices are one-based; all components share the native vertex index.
    uv = "TEXCOORD" in bodies
    for face in struct.iter_unpack("<3H", bodies["INDEX"]):
        refs = [f"{i + 1}/{i + 1}/{i + 1}" if uv else f"{i + 1}//{i + 1}" for i in face]
        lines.append("f " + " ".join(refs))
    return ("\n".join(lines) + "\n").encode("ascii")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--nif", type=Path, required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--mesh-block", type=int, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--obj", type=Path, help="Optional validated source-local OBJ under Exports/")
    args = p.parse_args(argv)
    try:
        if not args.nif.is_file() or args.nif.stat().st_size > MAX_SOURCE:
            raise ValueError("source missing or oversized")
        report, bodies = decode(args.nif.read_bytes(), args.sha256, args.mesh_block)
        g = report["geometry"]
        # Preflight both destinations before publishing any geometry.
        allowed = (ROOT / "Exports").resolve()
        dest = args.out.resolve()
        if not dest.is_relative_to(allowed) or dest.suffix.lower() != ".json":
            raise ValueError("report must be a JSON file under Exports/")
        if args.obj is not None:
            obj = args.obj.resolve()
            if not obj.is_relative_to(allowed) or obj.suffix.lower() != ".obj" or obj == dest:
                raise ValueError("OBJ must be a distinct file under Exports/")
            if g["sourceLocalGeometryQualified"]:
                payload = encode_source_obj(bodies, report["sourceNifSha256"])
                obj.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write_bytes(str(obj), payload)
                report["sourceLocalObj"] = {
                    "path": obj.relative_to(ROOT).as_posix(),
                    "bytes": len(payload),
                    "sha256": digest(payload),
                }
        write_report(dest, report)
        print(
            f"RA-2m: {g['side']}x{g['side']}, {g['triangleRecords']} triangles, "
            f"connectivity={g['nativeGridConnectivityQualified']}, geometry={g['sourceLocalGeometryQualified']}"
        )
        return 0 if g["sourceLocalGeometryQualified"] else 2
    except (OSError, ValueError, struct.error) as exc:
        print(f"RA-2m ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
