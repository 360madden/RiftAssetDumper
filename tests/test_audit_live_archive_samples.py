"""RA-1 deterministic source-provenance CLI tests with synthetic TWAD files only."""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

import pytest

from scripts import audit_live_archive_samples as audit


def _sample_root(tmp_path: Path, archive_name: str = "assets.001") -> tuple[Path, bytes]:
    root = tmp_path / "Live"
    assets = root / "Assets"
    assets.mkdir(parents=True)
    payload_a = b"compressed-first-entry"
    payload_b = b"plain-2nd"
    offset = 20 + 3 * 44
    first = struct.pack(
        "<8sIIIHH20s",
        bytes.fromhex("0011223344556677"),
        offset,
        len(payload_a),
        0,
        0,
        1,
        bytes.fromhex("11" * 20),
    )
    second = struct.pack(
        "<8sIIIHH20s",
        bytes.fromhex("8899aabbccddeeff"),
        offset + len(payload_a),
        len(payload_b),
        0,
        1,
        0,
        bytes.fromhex("22" * 20),
    )
    data = struct.pack("<4sIIII", b"TWAD", 1, 20, 3, 3) + first + second + bytes(44) + payload_a + payload_b
    (assets / archive_name).write_bytes(data)
    return root, data


def test_archive_report_binds_source_table_and_packed_hashes(tmp_path: Path) -> None:
    root, data = _sample_root(tmp_path)
    record = audit.audit_archive(root, "assets.001", samples=2)
    assert record["source_path"] == "Assets/assets.001"
    assert record["archive_sha256"] == hashlib.sha256(data).hexdigest()
    assert record["twad_header"]["max_entries"] == 3
    assert record["table_entries"] == 3
    assert record["non_null_entries"] == 2
    assert [row["entry_index"] for row in record["samples"]] == [0, 1]
    assert [row["id_prefix"] for row in record["samples"]] == [
        "0011223344556677",
        "8899aabbccddeeff",
    ]
    assert record["samples"][0]["packed_sha256"] == hashlib.sha256(b"compressed-first-entry").hexdigest()
    assert record["samples"][0]["stored_sha1_field"] == "11" * 20
    assert record["evidence"]["decompressed_payload_qualified"] is False
    assert record["evidence"]["world_placement_qualified"] is False
    assert record["evidence"]["native_collision_or_traversal_qualified"] is False


def test_sample_selection_skips_oversized_payloads_without_promotion(tmp_path: Path) -> None:
    root, _data = _sample_root(tmp_path)
    record = audit.audit_archive(root, "assets.001", samples=2, max_packed_bytes=10)
    assert len(record["samples"]) == 1
    assert record["samples"][0]["entry_index"] == 1
    assert record["oversized_before_sample_limit"] == 1


def test_compression_filter_targets_raw_entries_without_changing_default(tmp_path: Path) -> None:
    root, _data = _sample_root(tmp_path)
    all_entries = audit.audit_archive(root, "assets.001", samples=2)
    filtered = audit.audit_archive(root, "assets.001", samples=2, compression_code=0)
    assert [row["entry_index"] for row in all_entries["samples"]] == [0, 1]
    assert "selected_compression_code" not in all_entries
    assert filtered["selected_compression_code"] == 0
    assert [row["entry_index"] for row in filtered["samples"]] == [1]
    assert filtered["samples"][0]["compression_code"] == 0
    missing = audit.build_report(root, ["assets.001"], compression_code=2)
    assert missing["sample_count"] == 0
    assert missing["archives"][0]["selected_compression_code"] == 2


@pytest.mark.parametrize("bad", [-1, 65536])
def test_compression_filter_rejects_out_of_range_codes(tmp_path: Path, bad: int) -> None:
    root, _data = _sample_root(tmp_path)
    with pytest.raises(ValueError, match="compression_code"):
        audit.audit_archive(root, "assets.001", compression_code=bad)


def test_report_is_repeatable_and_archive_order_is_deterministic(tmp_path: Path) -> None:
    root, _data = _sample_root(tmp_path, "assets.002")
    other = root / "Assets" / "assets.001"
    other.write_bytes((root / "Assets" / "assets.002").read_bytes())
    first = audit.build_report(root, ["assets.002", "assets.001", "assets.002"], samples=1)
    second = audit.build_report(root, ["assets.001", "assets.002"], samples=1)
    assert first == second
    assert first["archive_count"] == 2
    assert first["sample_count"] == 2
    assert [item["source_path"] for item in first["archives"]] == [
        "Assets/assets.001",
        "Assets/assets.002",
    ]


def test_invalid_archive_name_and_truncated_payload_fail_closed(tmp_path: Path) -> None:
    root, _data = _sample_root(tmp_path)
    with pytest.raises(ValueError, match="invalid archive name"):
        audit.audit_archive(root, "../assets.001")
    with pytest.raises(FileNotFoundError, match="unavailable"):
        audit.audit_archive(root, "assets.002")
    path = root / "Assets" / "assets.001"
    path.write_bytes(path.read_bytes()[:-5])
    with pytest.raises(ValueError, match="payload bounds"):
        audit.audit_archive(root, "assets.001")


def test_archive_change_during_hash_refuses_mixed_source_epochs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _data = _sample_root(tmp_path)

    def hash_and_mutate(path: Path) -> str:
        original = path.read_bytes()
        path.write_bytes(original + b"mutated")
        return hashlib.sha256(original).hexdigest()

    monkeypatch.setattr(audit, "sha256_file", hash_and_mutate)
    with pytest.raises(ValueError, match="archive changed during audit"):
        audit.audit_archive(root, "assets.001", samples=1)


def test_report_writes_only_under_ignored_exports_and_is_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(audit, "REPO_ROOT", repo)
    report = {"schema": audit.REPORT_SCHEMA, "archives": []}
    target = repo / "Exports" / "ra1" / "report.json"
    audit.write_report(target, report)
    assert json.loads(target.read_text(encoding="utf-8")) == report
    assert not target.with_name(target.name + ".tmp").exists()
    with pytest.raises(ValueError, match="ignored Exports"):
        audit.write_report(tmp_path / "outside.json", report)


def test_interleaved_report_writers_publish_their_own_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second writer must not replace or remove the first writer's staging file."""
    monkeypatch.setattr(audit, "REPO_ROOT", tmp_path)
    target = tmp_path / "Exports" / "report.json"
    first = {"writer": "first", "source_sha256": "1" * 64}
    second = {"writer": "second", "source_sha256": "2" * 64}
    replace = audit.os.replace
    staged_paths: list[Path] = []

    def interleave(source: Path, destination: Path) -> None:
        staged_paths.append(Path(source))
        if len(staged_paths) == 1:
            # Pause the first writer immediately before publication. Complete a
            # second write to the same target, then let the first publish last.
            # This exercises a real race deterministically, without sleeps.
            audit.write_report(target, second)
            assert json.loads(target.read_text(encoding="utf-8")) == second
        replace(source, destination)

    monkeypatch.setattr(audit.os, "replace", interleave)
    audit.write_report(target, first)
    assert len(staged_paths) == len(set(staged_paths)) == 2
    assert all(path.parent == target.parent for path in staged_paths)
    assert json.loads(target.read_text(encoding="utf-8")) == first
    assert list(target.parent.iterdir()) == [target]


def test_failed_report_publication_preserves_previous_report_and_cleans_own_temp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audit, "REPO_ROOT", tmp_path)
    target = tmp_path / "Exports" / "report.json"
    original = {"source_sha256": "1" * 64}
    audit.write_report(target, original)
    staged_paths: list[Path] = []

    def refuse_publication(source: Path, _destination: Path) -> None:
        staged_paths.append(Path(source))
        raise PermissionError("publication refused")

    monkeypatch.setattr(audit.os, "replace", refuse_publication)
    with pytest.raises(PermissionError, match="publication refused"):
        audit.write_report(target, {"source_sha256": "2" * 64})
    assert len(staged_paths) == 1
    assert not staged_paths[0].exists()
    assert json.loads(target.read_text(encoding="utf-8")) == original
    assert list(target.parent.iterdir()) == [target]


def test_report_writer_does_not_touch_another_writers_fixed_temp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audit, "REPO_ROOT", tmp_path)
    target = tmp_path / "Exports" / "report.json"
    target.parent.mkdir()
    other_temp = target.with_name(target.name + ".tmp")
    other_bytes = b"another writer's pending evidence"
    other_temp.write_bytes(other_bytes)
    audit.write_report(target, {"writer": "current"})
    assert other_temp.read_bytes() == other_bytes
    assert set(target.parent.iterdir()) == {target, other_temp}


def test_cli_dry_run_emits_json_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _data = _sample_root(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(audit, "REPO_ROOT", repo)
    rc = audit.main(["--live-root", str(root), "--archive", "assets.001", "--dry-run", "--samples", "1"])
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["archive_count"] == 1
    assert parsed["sample_count"] == 1
    assert not (audit.REPO_ROOT / "Exports" / "ra1" / "live-archive-samples.json").exists()


def test_cli_filters_code_zero_in_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root, _data = _sample_root(tmp_path)
    rc = audit.main(
        [
            "--live-root",
            str(root),
            "--archive",
            "assets.001",
            "--compression-code",
            "0",
            "--samples",
            "1",
            "--dry-run",
        ]
    )
    assert rc == 0
    output = json.loads(capsys.readouterr().out)
    assert output["sample_count"] == 1
    assert output["archives"][0]["selected_compression_code"] == 0
    assert output["archives"][0]["samples"][0]["entry_index"] == 1


@pytest.mark.parametrize("samples,limit", [(0, 1024), (51, 1024), (1, 0), (1, 8 * 1024 * 1024 + 1)])
def test_limits_refuse_unbounded_sampling(tmp_path: Path, samples: int, limit: int) -> None:
    root, _data = _sample_root(tmp_path)
    with pytest.raises(ValueError, match="bounded range"):
        audit.audit_archive(root, "assets.001", samples=samples, max_packed_bytes=limit)
