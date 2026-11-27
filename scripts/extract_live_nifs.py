"""Extract NIF files from live RIFT TWAD archives, handling LZMA2 decompression.

Usage:
    python scripts/extract_live_nifs.py --archive 50 --max 200 --out Exports/live-nifs-050
    python scripts/extract_live_nifs.py --archive 53 --max 200 --out Exports/live-nifs-053
"""

import argparse
import json
import lzma
import os
import struct
import sys
import tempfile
import zlib

LIVE_ROOT = "C:/Program Files (x86)/Glyph/Games/RIFT/Live"
ARCHIVE_ENTRY_SIZE = 44
ARCHIVE_HEADER_SIZE = 0x14
DEFAULT_MAX_PACKED_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_DECODED_BYTES = 64 * 1024 * 1024
# LZMA dictionary allocation is independent of the decoded-output limit.
MAX_LZMA_MEMORY_BYTES = 128 * 1024 * 1024


def read_archive_entry(data: bytes, offset: int, index: int) -> dict:
    """Read a single archive entry (44 bytes) at the given offset."""
    entry_data = data[offset : offset + ARCHIVE_ENTRY_SIZE]
    id_bytes = entry_data[0:8]
    data_offset = struct.unpack_from("<I", entry_data, 8)[0]
    size = struct.unpack_from("<I", entry_data, 12)[0]
    _streamed_or_unknown = struct.unpack_from("<I", entry_data, 16)[0]
    next_raw = struct.unpack_from("<H", entry_data, 20)[0]
    compression = struct.unpack_from("<H", entry_data, 22)[0]
    sha1 = entry_data[24:44].hex()

    is_null = all(b == 0 for b in id_bytes) and data_offset == 0 and size == 0

    return {
        "index": index,
        "id_prefix": id_bytes.hex(),
        "offset": data_offset,
        "size": size,
        "compression": compression,
        "next_raw": next_raw,
        "sha1": sha1,
        "is_null": is_null,
    }


def decompress_payload(
    entry: dict,
    packed: bytes,
    *,
    max_decoded_bytes: int = DEFAULT_MAX_DECODED_BYTES,
) -> bytes | None:
    """Decode one complete bounded stream, or return None for rejected bytes.

    A size check *after* zlib.decompress/lzma.decompress is too late: those
    helpers have already allocated the expanded payload. Incremental decoders
    instead stop at the configured ceiling plus one rejection byte. Requiring
    EOF and no unused input also rejects truncated or concatenated payloads.
    """
    if type(max_decoded_bytes) is not int or max_decoded_bytes <= 0:
        raise ValueError("max_decoded_bytes must be a positive integer")
    comp = entry["compression"]

    if comp == 0:
        return packed if len(packed) <= max_decoded_bytes else None

    if comp == 1:
        for window_bits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                decoder = zlib.decompressobj(window_bits)
                result = decoder.decompress(packed, max_decoded_bytes + 1)
                if (
                    len(result) <= max_decoded_bytes
                    and decoder.eof
                    and not decoder.unused_data
                    and not decoder.unconsumed_tail
                ):
                    return result
            except zlib.error:
                continue
        return None

    if comp == 2:
        # Preserve the legacy envelope/direct auto-detection paths. These are
        # supported decoder forms, not new proof of RIFT compression-2 usage.
        candidates: list[tuple[bytes, int | None]] = []
        if len(packed) >= 4:
            declared_size = struct.unpack_from("<I", packed)[0]
            if 0 < declared_size <= max_decoded_bytes:
                candidates.append((packed[4:], declared_size))
        candidates.append((packed, None))
        for candidate, declared_size in candidates:
            try:
                lzma_decoder = lzma.LZMADecompressor(memlimit=MAX_LZMA_MEMORY_BYTES)
                result = lzma_decoder.decompress(candidate, max_length=max_decoded_bytes + 1)
                if (
                    len(result) <= max_decoded_bytes
                    and lzma_decoder.eof
                    and not lzma_decoder.unused_data
                    and (declared_size is None or len(result) == declared_size)
                ):
                    return result
            except lzma.LZMAError:
                continue
        return None

    return None  # Unknown compression


NIF_MAGIC_BYTES = {
    b"Gamebryo",
    b"NetImmerse",
    b"NS2000",
}


def is_nif_magic(data: bytes) -> bool:
    """Check if data starts with NIF magic bytes."""
    if len(data) < 8:
        return False
    for magic in NIF_MAGIC_BYTES:
        if data[: len(magic)] == magic:
            return True
    return False


def read_archive_table_streaming(archive_path: str) -> list[dict]:
    """Read TWAD header and entry table without loading the payload into memory.

    Intended for index/provenance sweeps across large live archives. Rejects
    truncated, unsupported, or implausibly large metadata tables rather than
    emitting partial or misleading provenance rows.
    """
    max_table_entries = 65_536
    with open(archive_path, "rb") as f:
        header = f.read(ARCHIVE_HEADER_SIZE)
        if len(header) != ARCHIVE_HEADER_SIZE or header[:4] != b"TWAD":
            raise ValueError(f"invalid TWAD header: {os.path.basename(archive_path)}")
        version, header_size, max_entries, _first_linked = struct.unpack_from("<IIII", header, 4)
        if version != 1 or header_size < ARCHIVE_HEADER_SIZE or max_entries > max_table_entries:
            raise ValueError(f"unsupported TWAD metadata: {os.path.basename(archive_path)}")
        f.seek(0, os.SEEK_END)
        file_size = f.tell()
        table_bytes = max_entries * ARCHIVE_ENTRY_SIZE
        if header_size + table_bytes > file_size:
            raise ValueError(f"truncated TWAD entry table: {os.path.basename(archive_path)}")
        f.seek(header_size)
        table = f.read(table_bytes)
        if len(table) != table_bytes:
            raise ValueError(f"short TWAD entry table read: {os.path.basename(archive_path)}")
    return [read_archive_entry(table, i * ARCHIVE_ENTRY_SIZE, i) for i in range(max_entries)]


def read_archive(archive_path: str) -> list[dict]:
    """Compatibility entry point; metadata-only reads use the strict reader."""
    return read_archive_table_streaming(archive_path)


def _atomic_write_bytes(path: str, payload: bytes) -> None:
    """Publish one complete file; a failed write preserves any previous file.

    Each writer owns a unique sibling temporary file. A fixed ``.tmp`` name
    would let concurrent extraction runs overwrite or remove each other's
    bytes. Close before replace for Windows compatibility.
    """
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=os.path.dirname(os.path.abspath(path)),
            prefix=f".{os.path.basename(path)}.",
            suffix=".tmp",
            delete=False,
        ) as output:
            temporary = output.name
            output.write(payload)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def extract_nifs_from_archive(
    archive_path: str,
    archive_name: str,
    out_dir: str,
    max_count: int = 200,
    *,
    max_packed_bytes: int = DEFAULT_MAX_PACKED_BYTES,
    max_decoded_bytes: int = DEFAULT_MAX_DECODED_BYTES,
) -> list[dict]:
    """Extract bounded payloads without loading the complete archive.

    All non-null entry ranges are checked before the first output is written.
    Unsupported, oversized or undecodable entries are reported and skipped;
    bad archive metadata and output I/O failures abort the run. Returned rows
    therefore refer only to files that were completely published.
    """
    for name, value in (
        ("max_count", max_count),
        ("max_packed_bytes", max_packed_bytes),
        ("max_decoded_bytes", max_decoded_bytes),
    ):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    print(f"\n=== Processing {archive_name} ===")

    stat_before = os.stat(archive_path)
    entries = read_archive_table_streaming(archive_path)
    nif_entries = []
    scanned = 0
    failures = 0

    with open(archive_path, "rb") as source:
        header = source.read(ARCHIVE_HEADER_SIZE)
        if len(header) != ARCHIVE_HEADER_SIZE:
            raise ValueError("archive header changed during extraction")
        header_size, table_count = struct.unpack_from("<II", header, 8)
        table_end = header_size + table_count * ARCHIVE_ENTRY_SIZE
        if table_count != len(entries):
            raise ValueError("archive table changed during extraction")
        for entry in entries:
            if not entry["is_null"] and (
                entry["offset"] < table_end
                or entry["size"] <= 0
                or entry["offset"] + entry["size"] > stat_before.st_size
            ):
                raise ValueError(f"entry {entry['index']} payload bounds are outside the archive data")

        os.makedirs(out_dir, exist_ok=True)
        for entry in entries:
            if len(nif_entries) >= max_count:
                break
            if entry["is_null"]:
                continue
            scanned += 1

            if entry["size"] > max_packed_bytes:
                failures += 1
                if failures <= 5:
                    print(f"  WARN: entry {entry['index']} exceeds packed-byte limit", file=sys.stderr)
                continue
            source.seek(entry["offset"])
            packed = source.read(entry["size"])
            if len(packed) != entry["size"]:
                raise ValueError(f"short packed payload read at entry {entry['index']}")
            payload = decompress_payload(entry, packed, max_decoded_bytes=max_decoded_bytes)
            if payload is None:
                failures += 1
                if failures <= 5:
                    print(f"  WARN: entry {entry['index']} rejected by bounded decoder", file=sys.stderr)
                continue

            if not is_nif_magic(payload):
                continue

            nif_path = os.path.join(out_dir, f"{entry['id_prefix']}.nif")
            _atomic_write_bytes(nif_path, payload)
            # Do not consume the success limit or append provenance until the
            # file was actually written; I/O errors must not become success.
            nif_entries.append(entry)
            nif_found = len(nif_entries)
            if nif_found <= 3 or nif_found % 50 == 0:
                print(
                    f"  [{nif_found}/{max_count}] entry={entry['index']} id={entry['id_prefix']} "
                    f"comp={entry['compression']} size={len(payload)}"
                )

    stat_after = os.stat(archive_path)
    if (stat_before.st_size, stat_before.st_mtime_ns) != (stat_after.st_size, stat_after.st_mtime_ns):
        raise ValueError("archive changed during extraction; do not use this run as a source receipt")
    print(f"\n  Done: {len(nif_entries)} NIFs extracted, {scanned} scanned, {failures} skipped/rejected entries")
    return nif_entries


def read_archive_entry_table(data: bytes) -> list[dict] | None:
    """Legacy bytes-input reader; reject partial/unsupported tables as a unit."""
    if len(data) < ARCHIVE_HEADER_SIZE:
        return None

    magic = data[0:4].decode("ascii", errors="replace")
    if magic != "TWAD":
        return None

    version, header_size, max_entries = struct.unpack_from("<III", data, 4)
    if (
        version != 1
        or header_size < ARCHIVE_HEADER_SIZE
        or max_entries > 65_536
        or header_size + max_entries * ARCHIVE_ENTRY_SIZE > len(data)
    ):
        return None
    return [read_archive_entry(data, header_size + i * ARCHIVE_ENTRY_SIZE, i) for i in range(max_entries)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract NIFs from live RIFT TWAD archives")
    parser.add_argument("--archive", type=int, required=True, help="Archive number (e.g. 50, 53)")
    parser.add_argument("--max", type=int, default=200, help="Max NIFs to extract")
    parser.add_argument("--out", type=str, help="Output directory (default: Exports/live-nifs-<archive>)")
    parser.add_argument("--live-root", type=str, default=LIVE_ROOT, help="Live RIFT root")
    parser.add_argument(
        "--max-packed-bytes",
        type=int,
        default=DEFAULT_MAX_PACKED_BYTES,
        help="Maximum packed bytes read for one entry (default: 16 MiB)",
    )
    parser.add_argument(
        "--max-decoded-bytes",
        type=int,
        default=DEFAULT_MAX_DECODED_BYTES,
        help="Maximum decoded bytes per entry (default: 64 MiB)",
    )
    args = parser.parse_args(argv)

    assets_dir = os.path.join(args.live_root, "Assets")
    archive_name = f"assets.{args.archive:03d}"
    archive_path = os.path.join(assets_dir, archive_name)

    out_dir = args.out or os.path.join("Exports", f"live-nifs-{args.archive:03d}")
    nif_dir = os.path.join(out_dir, "Assets")
    try:
        archive_size = os.path.getsize(archive_path)
        print(f"Archive: {archive_name} ({archive_size:,} bytes)")
        print(f"Output: {nif_dir}")
        nif_entries = extract_nifs_from_archive(
            archive_path,
            archive_name,
            nif_dir,
            args.max,
            max_packed_bytes=args.max_packed_bytes,
            max_decoded_bytes=args.max_decoded_bytes,
        )

        # A failed extraction must not publish a misleading success manifest.
        # Keep the locator relative to the install root, avoiding host usernames.
        manifest = {
            "archive": archive_name,
            "archive_path": f"Assets/{archive_name}",
            "nif_count": len(nif_entries),
            "nif_entries": [
                {"index": e["index"], "id_prefix": e["id_prefix"], "compression": e["compression"]} for e in nif_entries
            ],
        }
        manifest_path = os.path.join(out_dir, "extract-manifest.json")
        _atomic_write_bytes(manifest_path, (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
    except (OSError, ValueError) as error:
        print(f"ERROR: extraction failed: {error}", file=sys.stderr)
        return 1

    print(f"\nTotal NIFs: {len(nif_entries)}")
    print(f"Manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
