"""Synthetic source acquisition tests, including the actual C# CLI in CI."""
from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path

import pytest

from scripts import audit_nif_native_terrain as native
from scripts import prepare_native_terrain_import as prep


def pack(fmt, *values):
    return struct.pack("<" + fmt, *values)


def sized(text):
    data = text.encode("ascii")
    return pack("I", len(data)) + data


def av(x=0, z=0, *, scale=1):
    return pack("iIiH3f9ffIi", -1, 0, -1, 0, x, 0, z,
                1, 0, 0, 0, 1, 0, 0, 0, 1, scale, 0, -1)


def nif(*, x=512, z=256, mesh_scale=1, child=1, root_kind="NiTerrainNode"):
    side = 129
    positions = b"".join(pack("3f", 2*i, 0, 2*j) for j in range(side) for i in range(side))
    normals = pack("3f", 0, 1, 0) * (side**2)
    faces = bytearray()
    for j in range(side-1):
        for i in range(side-1):
            a = j*side+i
            faces += pack("6H", a, a+side, a+1, a+1, a+side, a+side+1)
    strings = ["material", "INDEX", "NORMAL", "COLOR", "POSITION"]
    data = [("INDEX", 0, 0x10215, bytes(faces), len(faces)//2),
            ("NORMAL", 1, 0x30437, normals, side**2),
            ("COLOR", 1, 0x4013C, bytes((127,127,127,255))*side**2, side**2),
            ("POSITION", 1, 0x30437, positions, side**2)]
    mesh = av(scale=mesh_scale) + pack("IIiiBIHB4fI", 1, 0, -1, 0, 0, 0, 1, 0,
                                       128, 0, 128, 181.1, len(data))
    blocks = [(root_kind, av(x, z) + pack("III", 1, child, 0)), ("NiMesh", b"")]
    for i, (name, usage, fmt, body, count) in enumerate(data):
        mesh += pack("IBHHIII", i+2, 0, 1, 0, 1, strings.index(name), 0)
        blocks.append((f"NiDataStream\x01{usage}\x0121", pack("7I", len(body), 1, 1, 0, count, 1, fmt)+body+b"\1"))
    blocks[1] = ("NiMesh", mesh + pack("I", 0))
    types = list(dict.fromkeys(kind for kind, _ in blocks))
    header = native.MAGIC + pack("IBIIH", 0x14060000, 1, 0, len(blocks), len(types))
    header += b"".join(sized(t) for t in types)
    header += pack(f"{len(blocks)}H", *(types.index(t) for t,_ in blocks))
    header += pack(f"{len(blocks)}I", *(len(b) for _,b in blocks))
    header += pack("II", len(strings), max(map(len,strings))) + b"".join(sized(s) for s in strings) + pack("I",0)
    return header + b"".join(b for _,b in blocks) + pack("II",1,0)


@pytest.fixture(scope="module")
def payload():
    return nif()


def test_identity_and_namespace(payload):
    result = prep.terrain_identity(payload, native.digest(payload), 1, "world2")
    assert result["logicalNameCandidate"] == "world2_terrain_512_256.nif"
    assert result["rootTranslation"] == [512, 0, 256]
    assert (result["vertices"], result["triangles"]) == (16641, 32768)
    assert prep.fnv1("world2_terrain_8960_6400_baked.dds") == 0xf47ce7f9


@pytest.mark.parametrize("kwargs", [{"x":513}, {"mesh_scale":2}, {"child":2}, {"root_kind":"NiNode"}])
def test_bad_root_rejected(kwargs):
    source = nif(**kwargs)
    with pytest.raises(ValueError):
        prep.terrain_identity(source, native.digest(source), 1, "world")


@pytest.mark.parametrize("world", ["../world", "WORLD", "world2/other"])
def test_bad_namespace(payload, world):
    with pytest.raises(ValueError):
        prep.terrain_identity(payload, native.digest(payload), 1, world)


def row_for(identity, index=0, **overrides):
    return {"Index":index, "IdPrefix":identity["contentIdPrefix"], "Size":identity["decodedBytes"],
            "FilenameFnv1Hash":prep.fnv1(identity["logicalNameCandidate"]),
            "NameLength":len(identity["logicalNameCandidate"]), "PakIndex":0, "PakOffset":100, **overrides}


def listing(path, rows):
    path.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")


@pytest.fixture
def identity(payload):
    return prep.terrain_identity(payload, native.digest(payload), 1, "world")


def test_full_listing_selects_filename_not_first_id(tmp_path, identity):
    path=tmp_path/"entries.jsonl"
    wrong=row_for(identity, 0, FilenameFnv1Hash=42)
    good=row_for(identity, 1)
    listing(path,[wrong,good])
    assert prep.resolve_row(path,identity,2)==good


@pytest.mark.parametrize("case", ["different-id", "ambiguous-other-id", "short", "reordered", "bool-index", "wrong-size"])
def test_rejects_unqualified_manifest_listing(tmp_path, identity, case):
    path=tmp_path/"entries.jsonl"
    good=row_for(identity)
    count=1
    rows=[good]
    if case=="different-id":
        rows=[{**good,"IdPrefix":"0"*16}]
    elif case=="ambiguous-other-id":
        rows=[good,row_for(identity,1,IdPrefix="0"*16)]
        count=2
    elif case=="short":
        count=2
    elif case=="reordered":
        rows=[row_for(identity,1)]
    elif case=="bool-index":
        rows=[{**good,"Index":False}]
    elif case=="wrong-size":
        rows=[{**good,"Size":1}]
    listing(path,rows)
    with pytest.raises(ValueError):
        prep.resolve_row(path,identity,count)


def fixture_files(root, payload, identity):
    # Same documented TWAM/TWAD layout as the existing C# manifest tests.
    root.mkdir()
    (root/"Assets").mkdir()
    sha1=hashlib.sha1(payload).digest()
    manifest=bytearray(80+58*2)
    manifest[:4]=b"TWAM"
    struct.pack_into("<I",manifest,16,80)
    struct.pack_into("<I",manifest,28,53)
    struct.pack_into("<4I",manifest,32,80,116,2,58)
    for i, row in enumerate((row_for(identity,0,FilenameFnv1Hash=42),row_for(identity,1))):
        offset=80+58*i
        manifest[offset:offset+8]=sha1[:8]
        struct.pack_into("<4IH",manifest,offset+8,row["FilenameFnv1Hash"],100+i,len(payload),len(payload),0)
        manifest[offset+32:offset+52]=sha1
        struct.pack_into("<H",manifest,offset+56,row["NameLength"])
    (root/"assets64.manifest").write_bytes(manifest)
    archive=pack("4sIIII",b"TWAD",1,20,1,1)
    archive+=pack("8sIIIHH20s",sha1[:8],64,len(payload),0,1,0,sha1)+payload
    (root/"Assets"/"assets.001").write_bytes(archive)
    (root/"retained.nif").write_bytes(payload)


def test_manifest_extent_and_truncation(tmp_path,payload,identity):
    fixture_files(tmp_path/"source",payload,identity)
    data=(tmp_path/"source"/"assets64.manifest").read_bytes()
    assert prep.manifest_count(data)==2
    with pytest.raises(ValueError):
        prep.manifest_count(data[:-1])


def test_extraction_checks_real_archive_and_exact_row(tmp_path,payload,identity):
    root=tmp_path/"source"
    fixture_files(root,payload,identity)
    stage=tmp_path/"stage"
    stage.mkdir()
    (stage/"payload.nif").write_bytes(payload)
    row=row_for(identity,1,PakOffset=101)
    sample={**prep.source_selectors(row),"ArchiveName":"assets.001","EntryIndex":0,
            "PackedSize":len(payload),"PackedSha1":hashlib.sha1(payload).hexdigest(),
            "UnpackedSize":len(payload),"UnpackedSha1":hashlib.sha1(payload).hexdigest(),
            "RelativePath":"payload.nif"}
    receipt={"Archives":[{"ArchiveName":"assets.001","Written":1,"Failed":0,"Samples":[sample]}]}
    report=stage/"extract-report.json"
    report.write_text(json.dumps(receipt),encoding="utf-8")
    args=(report,row,"assets.001",root/"Assets"/"assets.001",payload)
    assert prep.verify_extraction(*args)["packedSha256"]==native.digest(payload)
    sample["ManifestEntryIndex"]=0
    report.write_text(json.dumps(receipt),encoding="utf-8")
    with pytest.raises(ValueError,match="ManifestEntryIndex"):
        prep.verify_extraction(*args)


def test_actual_cli_integration(tmp_path,monkeypatch,payload,identity):
    dll=os.environ.get("RAD_TERRAIN_DLL")
    if not dll:
        pytest.skip("Actual C# producer integration is run by the dedicated CI job")
    root=tmp_path/"source"
    fixture_files(root,payload,identity)
    monkeypatch.setattr(prep,"ROOT",tmp_path)
    result=prep.prepare(source_path=root/"retained.nif",source_sha256=native.digest(payload),
                        mesh_index=1,world="world",manifest=root/"assets64.manifest",
                        manifest_sha256=prep.sha256_file(root/"assets64.manifest"),
                        archive_root=root,archive_name="assets.001",dll=Path(dll),
                        output=tmp_path/"Exports"/"bundle")
    assert result["manifestRow"]["ManifestEntryIndex"]==1
    assert result["triangles"]==32768
    assert not result["worldPlacementQualified"]
    assert (tmp_path/"Exports"/"bundle"/"terrain-probe.json").is_file()
    assert (tmp_path/"Exports"/"bundle"/"extract-report.json").is_file()
