# RA-2l — Independent INDEX control rejects the universal winding candidate

**Date:** November 28, 2026 (Asia/Manila)

**Host / repository:** LEGION / `C:/work/RiftAssetDumper`

**Code checkpoint:** `7e1699c5c158d6b28f3243458cbc41b5c92364b6` on `feat/ra1-source-provenance`

**Active roadmap:** RA-2 source compatibility; RA-2l independent-source acceptance.

## Outcome and decision

The newly extracted LOD NIF supplies a genuinely different INDEX byte exemplar.
The existing eight-group winding candidate was tested unchanged and failed to
generalize: at 128-group windows it reached at least 90% held-out agreement in
**240/256 full-tile windows but 0/16 LOD windows**. The LOD mean agreement was
**49.9765%**. This rejects the unchanged big-endian, two-word-offset, eight-group
template as a universal decoder.

RA-2l's independent-control step is complete with a negative result. Native
triangle decoding, source-world placement and collision remain unqualified.
**Next: RA-2m, inspect actual NiMesh primitive and NiDataStream descriptor/region
metadata before another topology interpretation.** No template was refitted,
edge word discarded beyond the existing diagnostic, or exporter gate relaxed.

## Source identity

The three files were extracted and independently hash-checked from installed
`Assets/assets.100`; see the [source pipeline handoff](2026-11-28-ra2-source-pipeline-reliability.md)
for packed SHA-1 / content-ID checks and full decoded SHA-256 values. The two
full tiles repeat the prior INDEX bytes; the LOD differs in both length and hash.

| NIF content ID | NiMesh block | POSITION block / decoded vectors | INDEX block / body bytes | INDEX body SHA-256 |
| --- | ---: | --- | --- | --- |
| `2153bdf22e1f8ef1` | 2 | 20 / 16,641 (129 × 129) | 24 / 196,608 | `fab639976345b5c90f91e9de30ec2b12d842a882f23c1c89516a69e2b1fb6c07` |
| `2264dbac8c09d35b` | 1 | 19 / 1,089 (33 × 33) | 22 / 12,288 | `8151e51097c5d49cd06a23e2a828c7bb382b0f8ba183078b11ff4a689650323c` |
| `212527b89db62c4c` | 2 | 20 / 16,641 (129 × 129) | 24 / 196,608 | `fab639976345b5c90f91e9de30ec2b12d842a882f23c1c89516a69e2b1fb6c07` |

These body hashes use the existing **29-byte legacy stream-body offset** so the
comparison is directly compatible with RA-2k. They do not independently settle
every stream descriptor field or payload alignment interpretation.

Embedded texture names identify Runic Descent-related terrain references. This
does not qualify the NIF's primary-manifest filename or authoritative placement.

## Actual source bindings, without relabeling blocks

| Sample | Semantic | NiMesh record byte offset | Target block | String-table index |
| --- | --- | ---: | ---: | ---: |
| First full tile | POSITION | 134 | 20 | 16 |
| First full tile | NORMAL | 197 | 23 | 19 |
| First full tile | INDEX | 218 | 24 | 20 |
| LOD | POSITION | 130 | 19 | 16 |
| LOD | NORMAL | 151 | 20 | 17 |
| LOD | INDEX | 193 | 22 | 19 |

The header string tables and exact 21-byte source records establish these roles.
The new samples have a different stream ordering from the earlier terrain
profile. Blindly treating block 20 as INDEX would inspect POSITION in the full
tile and NORMAL in the LOD. The existing hardcoded `analyze_source` wrappers
were therefore **not invoked or supplied fabricated remapped headers**.

Instead, the check reused the existing bounded `_stream_body`, ROR1 vector
decoder, `candidate_signs`, `score_window_model`, and `TEMPLATES` functions on
the actual source-bound streams. Before scoring it rechecked the previous
receipt hash, source/header/mesh hashes, stream hashes, exact semantic records,
matching vector counts, and finite components.

Maximum normal-length deviations from one were `0.000030476143495716812` for
the full tile and `0.00003040321446778904` for the LOD, both within the existing
0.05 unit-normal tolerance. **Surface-gradient qualification was not performed**;
the second older tile's strict gradient discrepancy remains unresolved.

## Unchanged independent-control results

Only 128-group windows were used. The existing first-at-most-64-group polarity
fit, held-out suffix, byte order, leading offset, strong-dot threshold and three
templates were retained. There was no new model selection or extra window sweep.

| Fixed model | Full tile windows ≥90% | Full tile mean held-out agreement | LOD windows ≥90% | LOD mean held-out agreement |
| --- | ---: | ---: | ---: | ---: |
| Uniform sign | 0 / 256 | 50.8071% | 0 / 16 | 79.5503% |
| Alternating sign | 0 / 256 | 50.2045% | 0 / 16 | 50.0428% |
| Observed eight-group candidate | **240 / 256** | **93.8853%** | **0 / 16** | **49.9765%** |

Rejected and ambiguous groups were retained, not filtered to improve scores:

| Candidate-group category | Full tile | LOD |
| --- | ---: | ---: |
| Candidate groups | 32,767 | 2,047 |
| Out-of-range | 2 | 37 |
| Duplicate | 0 | 0 |
| Zero area or zero averaged normal | 0 | 195 |
| Weak normal agreement | 124 | 224 |
| Strong positive | 16,485 | 1,419 |
| Strong negative | 16,156 | 172 |

These counts describe diagnostic interpretations, not qualified native faces.

## Metadata preserved for RA-2m

The LOD INDEX report observes usage `0`, access `19`, a C# descriptor
classification of `uint16xscalar (index stream)`, and 6,144 words under a uint16
interpretation. Its 29-byte source header is:

```text
0030000000000000010000000000000000180000010000001502010000
```

The LOD NiMesh AVObject prefix is 86 bytes; the first full tile's is 90 bytes.
The next 40 bytes preceding each stream count/table are preserved without
assigning primitive enum semantics:

```text
LOD:  010000000f000000ffffffff00000000000000000001000000000043bc5d3044000000438bc33543
Full: 010000000f000000ffffffff00000000000000000001000000000043bc7d334400000043e50f3543
```

## Reproduction and durable evidence

LEGION has SDK **10.0.403** and runtime **10.0.14**. The existing `net9.0`
producer built with **zero warnings and zero errors**. Execution used
per-command major roll-forward; project targets and machine settings were not
changed. From `C:/work/RiftAssetDumper`:

```text
dotnet build src/RiftAssetDumper/RiftAssetDumper.csproj --nologo
dotnet exec --roll-forward Major src/RiftAssetDumper/bin/Debug/net9.0/RiftAssetDumper.dll probe-nif --input Exports/20261128-extraction-smoke/Assets/2264dbac8c09d35b.nif --out Exports/20261128-ra2l/2264dbac8c09d35b-header.json
dotnet exec --roll-forward Major src/RiftAssetDumper/bin/Debug/net9.0/RiftAssetDumper.dll probe-nif-mesh --input Exports/20261128-extraction-smoke/Assets/2264dbac8c09d35b.nif --mesh-block 1 --out Exports/20261128-ra2l/2264dbac8c09d35b-mesh.json
dotnet exec --roll-forward Major src/RiftAssetDumper/bin/Debug/net9.0/RiftAssetDumper.dll probe-nif-stream-body --input Exports/20261128-extraction-smoke/Assets/2264dbac8c09d35b.nif --stream-block 22 --out Exports/20261128-ra2l/2264dbac8c09d35b-index-body.json
```

Header probes also passed without warnings for both full tiles. The first full
tile's mesh probe used `--mesh-block 2`. One early position-body receipt was
initially named as an index-body receipt, then corrected after inspecting the
actual stream ordering; the current LOD index-body receipt probes block 22.

All generated files remain local and ignored under `Exports/20261128-ra2l/`:

| Receipt | SHA-256 |
| --- | --- |
| `distinct-index-source-check.json` | `61d2aa4b780d9683a161de9275719ad096a2f61ef751cddbda6d0b7fec225149` |
| `independent-index-fixed-template-check.json` | `4202333eb66f185ee11a51ec642f60a0320880f949964433f099b63db7377716` |
| `2153bdf22e1f8ef1-header.json` | `0bd9079d742076485b9cd1a45976bc8d89fb0245f60562fdbb82bfe8185e60b9` |
| `2264dbac8c09d35b-header.json` | `72fcd08dea172a4e07f1ab74fd567aab3d5bfca6a333a3647037090471395cc6` |
| `212527b89db62c4c-header.json` | `84fc622049743487aa2e75db607e690cbcd6d278f8f4aea2e5b0ba04fa097ce5` |

The fixed-template receipt includes complete windows, algorithm module hashes,
actual binding records, all participating stream hashes, and explicit false/null
topology, world and readiness fields. The comparison is reproducible by loading
those exact streams and parameters into the existing pure scoring functions;
the C# probes above reproduce the source reports.

## Ten prioritized follow-ups

1. Decode the source NiMesh primitive metadata and NiDataStream regions.
2. Reconcile declared payload size, header boundaries and trailing fields against source bytes.
3. Require explicit semantic bindings when extending audits beyond the original fixed block ordering.
4. Join the three new content IDs to exact primary-manifest rows.
5. Run existing phase/index controls on the independent LOD with actual bindings.
6. Explain the 37 LOD and two full-tile out-of-range candidate groups without dropping them.
7. Qualify a second independent LOD only after a source-backed format hypothesis exists.
8. Revisit source-normal/gradient correspondence without weakening existing gates.
9. Restore genuine missing historical test inputs and separate platform-specific assumptions.
10. Review any proven decoder change against the producer contract before model/scene export.
