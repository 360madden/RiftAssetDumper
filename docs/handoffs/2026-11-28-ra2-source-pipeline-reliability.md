# RA-2 — Source pipeline reliability and reproducible CI

**Date:** November 28, 2026 (Asia/Manila)

**Development host:** Linux cloud checkout, Python 3.14.10

**Branch / starting HEAD:** `feat/ra1-source-provenance` / `dba1ba6f849a7abdeaae645966ed1b5d116ecf79`

**Roadmap:** RA-2 source compatibility, followed by the same-session RA-2l independent control.

## Context recovered from actual repositories

The GitHub branch and a fresh Git clone both resolved to the November 18 README
checkpoint. A recalled later `fcab43e` commit was not present in this repository;
it must not be used as proof of Assets progress. `main` remained at `7e1d5a8`.

The machine-specific connection independently returned hostname `LEGION`. Its
historical `C:/RIFT MODDING/Assets` folder was absent, and no Assets checkout
appeared among the immediate `C:/work` projects. Development continued in the
verified cloud checkout. A new clone was subsequently created at
`C:/work/RiftAssetDumper`; Python 3.14.10, the default RIFT Live installation,
`Assets/assets.100`, and `assets64.manifest` were confirmed present. No other
project, game input, process memory, or installed archive was modified.

## Implemented changes

### Bounded extraction through the existing reader

`extract_live_nifs.py` now uses the established strict TWAD table reader and
seeks to individual entries. It no longer loads the entire archive before
extracting a few NIFs. Every non-null entry range is checked before any output,
including entries beyond the requested extraction count.

- Defaults: 16 MiB packed bytes and 64 MiB decoded bytes per entry, exposed as
  `--max-packed-bytes` and `--max-decoded-bytes`.
- zlib/raw-deflate and supported direct/enveloped LZMA forms use bounded decoder
  objects. A separate 128 MiB LZMA memory ceiling bounds dictionary allocation.
- A decoded stream must reach EOF, stay within its limit, and have no trailing
  input. Enveloped LZMA output must also match the declared length.
- Malformed archive metadata, invalid payload ranges, short reads, and output
  I/O failures return a failing CLI result. Oversized, unsupported, or
  undecodable entries retain the scan utility's explicit warning-and-skip behavior.
- A file counts only after its atomic publication succeeds. Each NIF and manifest
  uses a unique sibling temporary file, closed before replacement on Windows.
- Manifest `archive_path` is now the portable locator `Assets/assets.NNN`.
  No inspected repository consumer depended on its former absolute host path.
- `read_archive()` delegates to the strict table reader. Unlike its former
  permissive implementation, malformed metadata raises an error.

The 42 new synthetic cases cover compression modes, limits, malformed streams,
invalid tables/ranges, output failure, manifests, and successful extraction.
A 256 MiB sparse archive with one payload is read using only
`20 + 44 + 20 + payload length` bytes in the extraction test.

### Concurrent source reports

The shared `audit_live_archive_samples.write_report()` previously reused one
`report.json.tmp` filename. Two overlapping writers could publish one another's
bytes or delete a staging file still in use. Each invocation now owns a unique
temporary file in the destination directory and cleans up only that file.
Three deterministic regressions check interleaving, failed replacement, and
preservation of another writer's staging file. The existing `Exports/` boundary
is retained. Other standalone legacy JSON writers are outside this fix's scope.

### Portable manifest paths

`Path.is_absolute()` evaluates paths according to the running OS. On Linux it
accepted a Windows drive path that the existing test correctly expected to
reject. Manifest names now undergo portable component checks before slash
normalization is emitted. Absolute, drive-relative, UNC, rooted, traversal,
dot/empty-component and colon-containing names are rejected on either host.
Valid relative Windows separators are still accepted and normalized. Twenty
additional cases cover these forms; the previous failing case now passes.

### Dedicated source-evidence workflow

`.github/workflows/source-evidence.yml` runs the explicit 14-file synthetic
source suite on Windows and Ubuntu with Python 3.14. It triggers on pushes to
`main` and the active feature branch, relevant pull requests, and manual dispatch.
It has read-only repository permissions, bounded job time, and strict pytest
configuration. Missing selected files fail collection. It requires neither
private game data nor .NET, and it does not change the older broad CI workflow.

README setup commands now match the working explicit dependency installation in
`CONTRIBUTING.md`; the previously advertised `[dev]` package extra does not exist.

## Validation before publication

| Check | Result |
| --- | --- |
| Exact source-evidence selection, Linux / Python 3.14.10 | **236 passed** |
| New extractor regression cases | **42 passed** |
| Manifest join regression cases | **30 passed** |
| Shared report writer / archive audit cases | **18 passed** |
| Ruff lint and formatting, six changed Python files | Passed |
| Mypy, three changed production modules | Passed |
| Full untouched `dba1ba6` baseline | 1,286 passed, 29 failed, 70 skipped, 3 subtests passed |
| Full combined change | 1,352 passed, 28 failed, 70 skipped, 3 subtests passed |
| Failure-ID comparison against detached untouched baseline | **Zero new failures; one existing failure fixed** |

The 28 remaining full-suite failures are the same 17 historical missing
artifact/schema/sample cases, eight Windows `ctypes.WinDLL` assumptions on Linux,
and three Windows process-list fixtures passed to the Linux parser. None was
silenced or converted to a skip. Full-suite tests must run with the activated
Python 3.14 environment because some older tests invoke bare `python`.

The workflow's full pytest command is the reproduction source of truth. For
the changed modules alone, run from the repository root:

```text
python -m pytest tests/test_extract_live_nifs.py tests/test_audit_live_archive_samples.py tests/test_join_live_archive_manifest_samples.py -q
python -m ruff check scripts/extract_live_nifs.py scripts/audit_live_archive_samples.py scripts/join_live_archive_manifest_samples.py tests/test_extract_live_nifs.py tests/test_audit_live_archive_samples.py tests/test_join_live_archive_manifest_samples.py
python -m mypy scripts/extract_live_nifs.py scripts/audit_live_archive_samples.py scripts/join_live_archive_manifest_samples.py --no-error-summary
```

## Published code and physical LEGION verification

Code checkpoint: `7e1699c5c158d6b28f3243458cbc41b5c92364b6`.
The cloud and LEGION checkouts advanced to that exact commit. The original
GitHub Actions [Source Evidence run](https://github.com/360madden/RiftAssetDumper/actions/runs/46078231601)
completed successfully on **Windows and Ubuntu**. The same 14-file selection
also passed **236/236 on physical LEGION**, using its isolated Python 3.14.10
environment. This is now executed verification, not merely workflow configuration.

The unchanged installed `Assets/assets.100` archive was read with the new
extractor using `--archive 100 --max 3`. It scanned 356 entries, emitted three
NIFs, and reported zero skipped/rejected entries. The source file contains
153,599,904 bytes and has SHA-256
`b1cc544b8e355699a7ee73f8d7b7b63e0b5b425892ec95d0e1b99996eba18ff0`.

An independent post-extraction check re-read the real archive table and packed
payloads: all three packed SHA-1 values match their stored table fields, and
all three decoded SHA-1 prefixes match the source content IDs. NIF magic and
stable archive size/mtime were also checked. This does not establish primary
manifest row identity, native faces, or world placement.

| Entry | Content ID | Packed bytes | Decoded bytes | Decoded SHA-256 |
| ---: | --- | ---: | ---: | --- |
| 353 | `2153bdf22e1f8ef1` | 267,188 | 798,065 | `583d7403d8373655198320c670e940db5260437178dfd60fe811fddb025a6a69` |
| 354 | `2264dbac8c09d35b` | 14,380 | 45,021 | `1a9d57ac570d13ea384d3fc62ca26d5f8f242f7c28cb5c9606c175dc3e18a1f7` |
| 355 | `212527b89db62c4c` | 425,500 | 798,071 | `a262a3f6fbfec6bb8cb26ccec8c45ff64aad2e0999cd400f34e739bd740cd983` |

Local-only outputs are under
`Exports/20261128-extraction-smoke/`: `extract-manifest.json`,
`content-verification.json`, and `Assets/<content-id>.nif`. Only code and
documentation are published; these outputs remain ignored on LEGION.

## Limits that remain material

Publication is atomic **per file**, not across an extraction directory. A late
failure may leave earlier outputs and a previous run's manifest; a failed run
must not be used as a new receipt. Successful decode/magic detection does not
replace packed/decoded hash and manifest qualification. Strict EOF handling is
intentionally narrower than the old convenience decoder; synthetic LZMA tests
do not establish real RIFT compression-2 usage.

No NiMesh/INDEX interpretation, world frame, collision, model/scene readiness,
source schema, or existing proof threshold was promoted. The follow-up
[RA-2l independent control](2026-11-28-ra2l-independent-index-control.md) found
distinct LOD INDEX bytes and rejected generalization of the prior winding motif;
native topology remains unqualified.

## Next priority

The original workflow, physical-source and independent-INDEX follow-ups were
completed in the same session. Continue with the ordered RA-2m actions in the
[RA-2l handoff](2026-11-28-ra2l-independent-index-control.md); source metadata
decoding now has higher value than additional fitted winding templates.
