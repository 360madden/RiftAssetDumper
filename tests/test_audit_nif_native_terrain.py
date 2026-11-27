"""Synthetic native terrain regressions; no game files or external tools."""

from __future__ import annotations

import hashlib
import struct

import pytest

from scripts import audit_nif_native_terrain as terrain


def sized(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<I", len(raw)) + raw


def make_nif(
    *,
    faces: tuple[int, ...] = (0, 2, 1, 1, 2, 3),
    primitive: int = 0,
    flag: int = 1,
    region_start: int = 0,
    index_format: int = 0x10215,
    collapse: bool = False,
    duplicate_semantic: bool = False,
    version: int = 0x14060000,
    endian: int = 1,
    uv: bool = False,
) -> bytes:
    # One node, one mesh, then independently ordered streams.
    strings = ["material", "POSITION", "NORMAL", "COLOR", "INDEX", "TEXCOORD"]
    pos = [(0.0, 0.0, 0.0), (0.0 if collapse else 1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 1.0)]
    streams = [
        ("NORMAL", 1, 0x30437, struct.pack("<12f", *([0.0, 1.0, 0.0] * 4)), 4),
        ("INDEX", 0, index_format, struct.pack("<6H", *faces), 6),
        ("COLOR", 1, 0x4013C, bytes([127, 127, 127, 255]) * 4, 4),
        ("POSITION", 1, 0x30437, struct.pack("<12f", *(v for p in pos for v in p)), 4),
    ]
    if uv:
        streams.append(("TEXCOORD", 1, 0x20436, struct.pack("<8f", 0, 0, 1, 0, 0, 1, 1, 1), 4))
    # AVObject: name, extra count, controller, flags, translation, rotation,
    # scale, property count, collision. MaterialData then primitive/bounds.
    mesh = struct.pack("<iIiH3f9ffIi", -1, 0, -1, 0, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 0, -1)
    mesh += struct.pack("<IIiiBIHB4fI", 1, 0, -1, 0, 0, primitive, 1, 0, 0.5, 0.0, 0.5, 1.0, len(streams))
    blocks = [("NiNode", b"synthetic-root"), ("NiMesh", b"")]
    for i, (semantic, usage, fmt, data, count) in enumerate(streams):
        name_index = strings.index("NORMAL" if duplicate_semantic and semantic == "POSITION" else semantic)
        mesh += struct.pack("<IBHHIII", i + 2, 0, 1, 0, 1, name_index, 0)
        blocks.append(
            (
                f"NiDataStream\x01{usage}\x0119",
                struct.pack("<7I", len(data), 0, 1, region_start if semantic == "INDEX" else 0, count, 1, fmt)
                + data
                + bytes([flag if semantic == "INDEX" else 1]),
            )
        )
    mesh += struct.pack("<I", 0)
    blocks[1] = ("NiMesh", mesh)
    types = list(dict.fromkeys(t for t, _ in blocks))
    header = terrain.MAGIC + struct.pack("<IBIIH", version, endian, 0, len(blocks), len(types))
    header += b"".join(sized(t) for t in types)
    header += struct.pack(f"<{len(blocks)}H", *(types.index(t) for t, _ in blocks))
    header += struct.pack(f"<{len(blocks)}I", *(len(data) for _, data in blocks))
    header += struct.pack("<II", len(strings), max(map(len, strings))) + b"".join(sized(s) for s in strings)
    return header + struct.pack("<I", 0) + b"".join(data for _, data in blocks) + struct.pack("<II", 1, 0)


def analyze(source: bytes) -> dict:
    return terrain.analyze(source, hashlib.sha256(source).hexdigest(), 1)


@pytest.mark.parametrize("uv", [False, True])
def test_exact_payload_boundary_and_semantic_order(uv: bool) -> None:
    source = make_nif(uv=uv)
    report = analyze(source)
    stream = report["mesh"]["streams"]["INDEX"]
    assert report["mesh"]["primitiveValue"] == 0
    assert stream["block"] == 3
    assert stream["dataOffsetInBlock"] == 28
    body = struct.pack("<6H", 0, 2, 1, 1, 2, 3)
    assert stream["payloadSha256"] == hashlib.sha256(body).hexdigest()
    assert source[stream["dataOffsetInNif"] : stream["dataOffsetInNif"] + 12] == body
    assert report["geometry"]["nativeGridConnectivityQualified"]
    assert report["geometry"]["sourceLocalGeometryQualified"]
    assert report["geometry"]["triangleRecords"] == 2
    assert not report["consumerBoundary"]["riftworldModelReady"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"primitive": 1},
        {"flag": 2},
        {"region_start": 1},
        {"index_format": 0x10211},
        {"duplicate_semantic": True},
        {"version": 0x14050000},
        {"endian": 0},
    ],
)
def test_unsupported_layout_rejected(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        analyze(make_nif(**kwargs))


@pytest.mark.parametrize(
    "faces",
    [
        (0, 2, 4, 1, 2, 3),
        (0, 0, 1, 1, 2, 3),
        (0, 2, 1, 0, 2, 1),
        (0, 2, 1, 0, 2, 3),
    ],
)
def test_bad_connectivity_remains_unqualified(faces: tuple[int, ...]) -> None:
    result = analyze(make_nif(faces=faces))["geometry"]
    assert not result["nativeGridConnectivityQualified"]
    assert not result["sourceLocalGeometryQualified"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"collapse": True},
        {"faces": (0, 1, 2, 1, 3, 2)},
    ],
)
def test_topology_is_not_spatial_geometry(kwargs: dict) -> None:
    result = analyze(make_nif(**kwargs))["geometry"]
    assert result["nativeGridConnectivityQualified"]
    assert not result["sourceLocalGeometryQualified"]


def test_corrupt_source_hash_and_truncated_footer() -> None:
    source = make_nif()
    with pytest.raises(ValueError, match="SHA256"):
        terrain.analyze(source, "0" * 64, 1)
    with pytest.raises(ValueError):
        analyze(source[:-1])


@pytest.mark.parametrize("uv", [False, True])
def test_obj_preserves_native_order_and_attributes(uv: bool) -> None:
    source = make_nif(uv=uv)
    sha = hashlib.sha256(source).hexdigest()
    _, bodies = terrain.decode(source, sha, 1)
    result = terrain.encode_source_obj(bodies, sha)
    assert result == terrain.encode_source_obj(bodies, sha)
    lines = result.decode("ascii").splitlines()
    assert sum(line.startswith("v ") for line in lines) == 4
    assert sum(line.startswith("vn ") for line in lines) == 4
    assert sum(line.startswith("vt ") for line in lines) == (4 if uv else 0)
    faces = [line for line in lines if line.startswith("f ")]
    assert faces == (["f 1/1/1 3/3/3 2/2/2", "f 2/2/2 3/3/3 4/4/4"] if uv else ["f 1//1 3//3 2//2", "f 2//2 3//3 4//4"])


def test_obj_refuses_unqualified_geometry() -> None:
    source = make_nif(collapse=True)
    sha = hashlib.sha256(source).hexdigest()
    _, bodies = terrain.decode(source, sha, 1)
    with pytest.raises(ValueError, match="validation"):
        terrain.encode_source_obj(bodies, sha)
