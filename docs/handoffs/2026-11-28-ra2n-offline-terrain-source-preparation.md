# RA-2n — Offline terrain source preparation

Starting commit: `8984720`. Its hosted source CI is green. This checkpoint
does not require a running RIFT client. LEGION connection returned HTTP 429
during preflight; retained real files could not be accessed in this session.

## Producer-side implementation

`scripts/prepare_native_terrain_import.py` reuses the native terrain decoder,
NiAVObject parser, archive table reader and bounded decompressor. It validates
the actual single-mesh root hierarchy, identity rotations and scale, zero mesh
translation, aligned 256-unit root origin and the full 129×129 spatial mesh.
The supplied world namespace is explicit; no cross-world relabeling.

The tool executes the existing C# producer commands. The unfiltered
`list-entries` listing must account for every declared primary-manifest row.
Filename FNV1 plus byte length must select exactly one row globally, not just
among rows with the retained content ID. The row must agree with the retained
NIF hash prefix and size. The manifest-index selector then directs
`extract-archives` and `probe-nif` to that row.

The wrapper verifies packed source SHA-1 and independent decompression against
the retained bytes; it checks extraction and probe selectors and byte-bound
NIF block/string identities. It hashes the manifest, archive and NIF before
and after acquisition. Successful runs publish a fresh directory containing
the existing C# extraction/probe receipts, payload and a source-only preflight
record. Failure cleans only the new staging directory. Nothing is written
to the game installation or committed from Exports.

Example (use actual known input hashes and a fresh destination):

```text
python scripts/prepare_native_terrain_import.py --nif Exports/retained.nif --sha256 <nif-sha256> --mesh-block 2 --world-prefix world --manifest <retained-root>/assets64.manifest --manifest-sha256 <manifest-sha256> --archive-root <retained-root> --archive assets.100 --dll src/RiftAssetDumper/bin/Debug/net9.0/RiftAssetDumper.dll --out-dir Exports/terrain-import-new
```

On a .NET 10-only host use the optional process-local `--roll-forward-major`
switch. For a different world use its actual namespace; the canonical-world
consumer is not assumed compatible with any other namespace.

## Exact-row bug reproduced in actual integration

The first actual C# integration run failed on ManifestEntryIndex: the extractor
filtered the requested content ID, then used the first duplicate ID row for
its output filename and receipt. The C# extraction command now uses its
existing exact-selector resolver before output, constrains the filter to the
selected row's content ID, and passes that row through the writer. Conflicting
explicit ID/FNV selectors are rejected. Legacy ID-only behavior is unchanged.
The dedicated .NET job also runs targeted selector regressions. The wrapper
caps the archive at 256 MiB because the existing C# extractor reads it whole.

## Qualification

New synthetic tests cover actual serialized root transforms, namespace,
global name ambiguity, listing completeness, packed archive and receipt
identity. The source-evidence workflow also has a separate Windows .NET 9
job that builds and executes the real C# producer against synthetic source
bytes. See Actions for results; creation of a workflow is not itself a pass.

RA-2n implementation is staged for offline verification; real manifest rows
and real import bundles remain pending until the retained sources can be
accessed. The downstream importer already exists; no RiftWorld code was
changed or copied into this repository. Native world placement, collision,
navigation and model/scene promotion remain false.
