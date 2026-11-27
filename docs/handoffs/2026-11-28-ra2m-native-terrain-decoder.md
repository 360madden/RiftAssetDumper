# RA-2m — Native terrain decoder and source-local OBJ

**Date / host:** November 28, 2026 (Asia/Manila), physical LEGION, `C:/work/RiftAssetDumper`.

**Starting commit:** `4b9b045832fa1d37e6363c71091b291d422f6088` on `feat/ra1-source-provenance`.

## Root cause and scope

The legacy heuristic used block size minus declared payload size as the start of
the data. For the examined NiDataStream profile this is 29, but the record
actually contains a 28-byte header, exactly the declared payload, then a
one-byte streamable flag. The previous offset included the flag and discarded
the first payload byte. This explains the byte-rotated floats, misleading
big-endian index values and periodic winding hypothesis. The earlier negative
controls remain valuable historical evidence, but are not a native decoder.

The [NifTools format reference](https://github.com/niftools/nifxml/blob/develop/nif.xml)
defines the MaterialData, MeshPrimitiveType, DataStreamRef, Region and
NiDataStream field order and component formats. The raw serialized bytes
independently agree for the three checked NIFs. MaterialData is consumed
before the primitive enum (0 = triangles), followed by one submesh and
non-instanced bounds. Each binding identifies one component, region zero,
and its actual semantic string. The stream header declares one region,
element count, one component, and its exact format. POSITION/NORMAL are
little-endian float32x3, TEXCOORD float32x2, COLOR normalized BGRA8 (kept as
raw bytes), and INDEX little-endian uint16 scalar. No fitted winding,
byte rotation, index correction, omitted edge bytes or invented triangles
are required.

The new Python module `scripts/audit_nif_native_terrain.py` independently
reads the serialized block and string tables, requires the source SHA-256,
and accepts only the bounded 20.6.0.0, user version zero, little-endian,
single-root, single-material, one-submesh, single-region terrain profile.
It is not a general NIF decoder. Legacy C# and Python exporters remain
unchanged.

## Real-source validation

Input NIFs were extracted and independently hash-checked in RA-2l.

| Content ID | Mesh | Side | Native triangles | Logical cells | Spatial degeneracies | Minimum face/normal dot | Source-local geometry |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 2153bdf22e1f8ef1 | 2 | 129 | 32,768 | 16,384 | 0 | 0.9999735521 | PASS |
| 212527b89db62c4c | 2 | 129 | 32,768 | 16,384 | 0 | 0.9971391640 | PASS |
| 2264dbac8c09d35b | 1 | 33 | 2,048 | 1,024 | 256 | -0.1168009099 | FAIL |

All three have zero invalid indices, duplicate-index triangles, nonlocal
triangles or bad logical cell triangulations. Each cell has two distinct
triangles sharing a diagonal. Edge incidence is exactly 512 boundary and
48,896 interior edges for the full tiles, and 128 / 3,008 for the LOD.
The corrected full-resolution INDEX SHA-256 is
`f0cf86936b96fb32c4877661f7169c375e9b6ceb4ac8956aeb5988a9c83d28f9`;
the independent LOD INDEX SHA-256 is
`43effdf6c16fa1c8725a32a21709ea723e9c9de5c6521e2c814bc7247505016c`.

The LOD has only 841 distinct horizontal positions for 1,089 records,
256 degenerate geometry/normal cases, and 224 nondegenerate face/normal
comparisons below 0.99. Its index connectivity is qualified; its geometry
is not. Do not silently remove or repair source faces to make it pass.

## Actual source-local export

The CLI has opt-in `--obj`, restricted to an ignored Exports/ destination
and enabled only after the source-local geometry gate passes. Native face
order, vertex positions, normals and UVs are preserved. No node/world
transform or material assignment is applied. The report binds the OBJ
path, length and hash. Publication is atomic per file, not a multi-file
transaction; check report and OBJ hash together. Exit code 0 means the
source-local geometry gate passed; 2 means diagnostic-only, no new OBJ;
1 means malformed input or I/O failure. A previous file is not deleted
by a failed run, so use fresh output paths.

Two complete OBJ files were generated under ignored
`Exports/20261128-ra2m/`. An independent OBJ reader reconstructed the
original float32 position/normal/UV bytes and uint16 triangle stream
exactly for both files.

| File | SHA-256 |
| --- | --- |
| 2153bdf22e1f8ef1.json | 520a28fea5bcc0c420ee617a91c5258e30490128381c7ed21ab70587e26f45c8 |
| 2153bdf22e1f8ef1.obj | 90b160c57393eea8ac967a34e02db9e4fc9fc5e7281efa843463274086cd235d |
| 212527b89db62c4c.json | 2e0210d11899c6a3074b6b3c4da187525a338ce72b50a2ece044c32878ca2172 |
| 212527b89db62c4c.obj | 37f41186a9778e8c0f59bec2efd1948e4a05246523afa44503a17c7213e38101 |
| 2264dbac8c09d35b.json | e3d41411de64454fabd99fb99886553fef7ff6c128d05df784f6514238697d35 |

The LOD CLI exited 2 and produced no OBJ. No game files were modified.
No generated assets are committed.

Reproduction from repository root (source NIF hashes in RA-2l handoff):

```text
python scripts/audit_nif_native_terrain.py --nif Exports/20261128-extraction-smoke/Assets/2153bdf22e1f8ef1.nif --sha256 583d7403d8373655198320c670e940db5260437178dfd60fe811fddb025a6a69 --mesh-block 2 --out Exports/20261128-ra2m/2153bdf22e1f8ef1.json --obj Exports/20261128-ra2m/2153bdf22e1f8ef1.obj
```

## Tests and remaining boundaries

19 new synthetic tests (including actual face-order/attribute export and
rejection of unsupported descriptors, bad connectivity, wrong hashes,
truncation and collapsed geometry). The exact 15-suite source evidence
selection passed **255/255 on LEGION**. Ruff lint/format and focused mypy
passed. Full historical suite and broad .NET suite were not rerun for this
Python-only checkpoint; their known baseline limitations remain.

Native source-local triangles are now qualified for these two full tiles.
This does not qualify all terrain families, LOD spatial geometry, world
placement, native Havok collision, pathfinding, or RiftWorld model/scene
integration. The source receipt schema and consumer promotion flags remain
unchanged. No cross-repo edits.

## Next actionable milestone: RA-2n

1. Join the three sources to exact primary manifest rows.
2. Compare mesh-local/node transforms and matched full-tile/LOD source data.
3. Identify the LOD seam/collapse mechanism without removing source records.
4. Produce a minimal source-local mesh/transform adapter compatible with
   existing RiftWorld contracts; qualify placement independently.
5. Validate additional terrain families before changing legacy generic
   NIF/export paths. Prefer a targeted regression over blanket replacement.
