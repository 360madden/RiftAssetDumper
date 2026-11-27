"""Synthetic extraction regressions: no installed game or copied asset bytes."""

from __future__ import annotations

import hashlib
import json
import lzma
import os
import struct
import zlib
from pathlib import Path

import pytest

from scripts import extract_live_nifs as extract

NIF = b"Gamebryo File Format, Version 20.6.0.0\n" + b"synthetic-only" * 32


def packed_forms(payload: bytes) -> list[tuple[int, bytes]]:
    raw = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    xz = lzma.compress(payload)
    return [
        (0, payload),
        (1, zlib.compress(payload)),
        (1, raw.compress(payload) + raw.flush()),
        (2, xz),
        (2, struct.pack("<I", len(payload)) + xz),
        (2, lzma.compress(payload, format=lzma.FORMAT_ALONE)),
    ]


def archive_bytes(payloads: list[tuple[int, bytes]], *, header_size: int = 20) -> bytes:
    """Make source-valid TWAD metadata with wholly synthetic payloads."""
    offset = header_size + 44 * len(payloads)
    rows = []
    for ordinal, (compression, packed) in enumerate(payloads):
        rows.append(
            struct.pack(
                "<8sIIIHH20s",
                (ordinal + 1).to_bytes(8, "big"),
                offset,
                len(packed),
                0,
                0,
                compression,
                hashlib.sha1(packed).digest(),
            )
        )
        offset += len(packed)
    return (
        struct.pack("<4sIIII", b"TWAD", 1, header_size, len(rows), 0)
        + bytes(header_size - 20)
        + b"".join(rows)
        + b"".join(packed for _, packed in payloads)
    )


@pytest.mark.parametrize("compression,packed", packed_forms(NIF))
def test_bounded_decoder_preserves_supported_forms(compression: int, packed: bytes) -> None:
    assert extract.decompress_payload({"compression": compression}, packed, max_decoded_bytes=len(NIF)) == NIF
    assert extract.decompress_payload({"compression": compression}, packed, max_decoded_bytes=len(NIF) - 1) is None


@pytest.mark.parametrize("compression,packed", packed_forms(NIF)[1:])
@pytest.mark.parametrize("corruption", ["truncated", "trailing", "concatenated"])
def test_rejects_incomplete_or_extra_compressed_streams(compression: int, packed: bytes, corruption: str) -> None:
    bad = {"truncated": packed[:-1], "trailing": packed + b"extra", "concatenated": packed + packed}[corruption]
    assert extract.decompress_payload({"compression": compression}, bad) is None


def test_lzma_envelope_length_is_checked() -> None:
    packed = struct.pack("<I", len(NIF) + 1) + lzma.compress(NIF)
    assert extract.decompress_payload({"compression": 2}, packed) is None


def test_large_compression_ratio_stops_at_output_ceiling() -> None:
    payload = b"a" * (2 * 1024 * 1024)
    for compression, packed in ((1, zlib.compress(payload)), (2, lzma.compress(payload))):
        assert len(packed) < 4096
        assert extract.decompress_payload({"compression": compression}, packed, max_decoded_bytes=4096) is None


def test_all_supported_forms_extract_identical_nif_bytes(tmp_path: Path) -> None:
    archive = tmp_path / "assets.001"
    archive.write_bytes(archive_bytes(packed_forms(NIF), header_size=24))
    destination = tmp_path / "output"
    rows = extract.extract_nifs_from_archive(str(archive), archive.name, str(destination))
    assert len(rows) == len(packed_forms(NIF))
    assert [entry["index"] for entry in rows] == list(range(len(rows)))
    assert all((destination / f"{entry['id_prefix']}.nif").read_bytes() == NIF for entry in rows)
    assert not list(destination.glob("*.tmp"))


def test_max_count_counts_only_written_nifs(tmp_path: Path) -> None:
    archive = tmp_path / "assets.001"
    archive.write_bytes(archive_bytes([(0, b"not-a-nif"), (99, NIF), (0, NIF), (0, NIF)]))
    destination = tmp_path / "output"
    rows = extract.extract_nifs_from_archive(str(archive), archive.name, str(destination), 1)
    assert [entry["index"] for entry in rows] == [2]
    assert len(list(destination.glob("*.nif"))) == 1


def test_sparse_archive_never_uses_an_unbounded_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = tmp_path / "assets.001"
    archive.write_bytes(archive_bytes([(0, NIF)]))
    # File size greatly exceeds the decoded ceiling; the useful entry is tiny.
    # truncate creates sparse padding instead of allocating a huge test fixture.
    with archive.open("r+b") as file:
        file.truncate(256 * 1024 * 1024)
    original_open = open
    reads: list[int] = []

    class BoundedReader:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self.file.__exit__(*exc)

        def read(self, count=-1):
            assert 0 <= count <= len(NIF), "extractor attempted a whole-file/oversized read"
            reads.append(count)
            return self.file.read(count)

        def seek(self, *args):
            return self.file.seek(*args)

        def tell(self):
            return self.file.tell()

    def bounded_open(path, mode="r", *args, **kwargs):
        file = original_open(path, mode, *args, **kwargs)
        return BoundedReader(file) if os.fspath(path) == str(archive) and mode == "rb" else file

    monkeypatch.setattr(extract, "open", bounded_open, raising=False)
    rows = extract.extract_nifs_from_archive(str(archive), archive.name, str(tmp_path / "out"))
    assert len(rows) == 1
    assert sum(reads) == 20 + 44 + 20 + len(NIF)


def test_oversized_packed_entry_is_skipped_before_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = tmp_path / "assets.001"
    archive.write_bytes(archive_bytes([(0, NIF)]))

    def unexpected_decode(*args, **kwargs):
        raise AssertionError("oversized packed entry must not reach decoder")

    monkeypatch.setattr(extract, "decompress_payload", unexpected_decode)
    assert (
        extract.extract_nifs_from_archive(
            str(archive),
            archive.name,
            str(tmp_path / "out"),
            max_packed_bytes=8,
        )
        == []
    )


@pytest.mark.parametrize("corrupt", ["short-table", "unsupported-version", "table-overlap", "late-out-of-bounds"])
def test_bad_archive_is_rejected_before_any_output(tmp_path: Path, corrupt: str) -> None:
    data = bytearray(archive_bytes([(0, NIF), (0, NIF)]))
    if corrupt == "short-table":
        data = data[:80]
    elif corrupt == "unsupported-version":
        struct.pack_into("<I", data, 4, 2)
    elif corrupt == "table-overlap":
        struct.pack_into("<I", data, 20 + 8, 20)
    else:
        struct.pack_into("<I", data, 20 + 44 + 8, len(data))
    archive = tmp_path / "assets.001"
    archive.write_bytes(data)
    destination = tmp_path / "out"
    with pytest.raises(ValueError):
        extract.extract_nifs_from_archive(str(archive), archive.name, str(destination), 1)
    assert not destination.exists()


def test_output_failure_preserves_existing_file_and_fails_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = tmp_path / "live"
    (live / "Assets").mkdir(parents=True)
    (live / "Assets" / "assets.001").write_bytes(archive_bytes([(0, NIF)]))
    output = tmp_path / "out"
    (output / "Assets").mkdir(parents=True)
    previous = output / "Assets" / "0000000000000001.nif"
    previous.write_bytes(b"prior-complete-file")

    def denied_replace(*args, **kwargs):
        raise OSError("synthetic output failure")

    monkeypatch.setattr(extract.os, "replace", denied_replace)
    assert extract.main(["--archive", "1", "--live-root", str(live), "--out", str(output)]) == 1
    assert previous.read_bytes() == b"prior-complete-file"
    assert not (output / "extract-manifest.json").exists()
    assert not list((output / "Assets").glob("*.tmp"))


def test_cli_writes_success_manifest_only_for_published_files(tmp_path: Path) -> None:
    live = tmp_path / "live"
    (live / "Assets").mkdir(parents=True)
    (live / "Assets" / "assets.001").write_bytes(archive_bytes([(0, NIF)]))
    output = tmp_path / "out"
    assert extract.main(["--archive", "1", "--live-root", str(live), "--out", str(output)]) == 0
    manifest = json.loads((output / "extract-manifest.json").read_text(encoding="utf-8"))
    assert manifest["archive_path"] == "Assets/assets.001"
    assert manifest["nif_count"] == 1
    assert len(manifest["nif_entries"]) == 1
    assert str(live) not in json.dumps(manifest)


@pytest.mark.parametrize("argument", ["max_count", "max_packed_bytes", "max_decoded_bytes"])
@pytest.mark.parametrize("value", [0, -1, True])
def test_bad_limits_rejected_before_archive_access(argument: str, value: int) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        extract.extract_nifs_from_archive("not-present", "assets.001", "not-created", **{argument: value})
