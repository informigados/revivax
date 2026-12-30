"""Integration coverage for catalog-driven carving."""

import io
import struct
import tarfile
import zipfile
from pathlib import Path

import pytest

from core.carver import FileCarver
from core.formats import ZIPOpenXMLParser
from core.io import BytesMediaReader
from core.scanner import DiskScanner, SIGNATURE_CATALOG, ScanMode, ScanResult


def make_zip(entries, comment=b""):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
        archive.comment = comment
    return output.getvalue()


def test_pronom_header_identifies_file_without_guessing_a_raw_boundary(tmp_path):
    folder = tmp_path / "known-boundary"
    folder.mkdir()
    content = b"[ARCEXPLORER]\r\n" + b"sample content"
    (folder / "renamed.dat").write_bytes(content)
    scanner = DiskScanner()
    result, = scanner.scan_drive(str(folder), ScanMode.QUICK, ["aep"])
    assert result.extension == "aep" and result.signature_matched == "pronom:fixed-header"
    assert result.size == len(content)
    raw = tmp_path / "raw.img"
    raw.write_bytes(bytes(512) + content)
    assert scanner.scan_drive(str(raw), ScanMode.DEEP, ["aep"]) == []
    patterns = {(item.offset, magic) for item in SIGNATURE_CATALOG.all() for magic in item.signatures}
    patterns.update(
        (offset, magic) for offset, groups in SIGNATURE_CATALOG.identification.items()
        for rules in groups.values() for magic, _ in rules
    )
    assert len(patterns) >= 500


def make_riff(kind, chunks):
    payload = kind + b"".join(
        struct.pack("<4sI", name, len(body)) + body + bytes(len(body) % 2)
        for name, body in chunks
    )
    return b"RIFF" + struct.pack("<I", len(payload)) + payload


def make_tar():
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        entry = tarfile.TarInfo("sample.txt")
        entry.size = 4
        archive.addfile(entry, io.BytesIO(b"text"))
    return output.getvalue()[:2048]


def make_iso():
    volume = bytearray(19 * 2048)
    primary = memoryview(volume)[16 * 2048:17 * 2048]
    primary[:7] = b"\x01CD001\x01"
    primary[80:88] = struct.pack("<I", 19) + struct.pack(">I", 19)
    primary[128:132] = struct.pack("<H", 2048) + struct.pack(">H", 2048)
    volume[17 * 2048:17 * 2048 + 7] = b"\xffCD001\x01"
    return bytes(volume)


@pytest.mark.parametrize("mode", [ScanMode.QUICK, ScanMode.DEEP])
@pytest.mark.parametrize(("extension", "data"), [
    ("wav", make_riff(b"WAVE", [(b"fmt ", struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)), (b"data", b"\0\1")])),
    ("avi", make_riff(b"AVI ", [(b"LIST", b"hdrl"), (b"LIST", b"movi")])),
    ("webp", make_riff(b"WEBP", [(b"VP8L", b"\x2f\0\0\0\0")])),
    ("tar", make_tar()),
    ("iso", make_iso()),
    ("mov", b"\0\0\0\x14ftypqt  \0\0\0\0qt  \0\0\0\x08moov\0\0\0\x0cmdatdata"),
], ids=["wav", "avi", "webp", "tar", "iso", "mov"])
def test_exact_carving_from_displaced_signature(tmp_path, monkeypatch, mode, extension, data):
    # Force chunk boundaries through the prefix or signature in deep mode.
    monkeypatch.setattr("core.scanner.DEEP_SCAN_CHUNK_SIZE", 512)
    source = tmp_path / "sample.img"
    offset = 509
    source.write_bytes(b"\xf0" * offset + data + bytes(1024))
    results = DiskScanner().scan_drive(str(source), mode, [extension])
    assert [(row.offset, row.size) for row in results] == [(offset, len(data))]
    result = FileCarver(str(tmp_path / "recovered")).carve_file(str(source), results[0])
    assert result.success, result.error_message
    assert Path(result.recovered_path).read_bytes() == data


@pytest.mark.parametrize(("extension", "entries"), [
    ("docx", {"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<Document/>"}),
    ("xlsx", {"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<Workbook/>"}),
    ("pptx", {"[Content_Types].xml": b"<Types/>", "ppt/presentation.xml": b"<Presentation/>"}),
    ("odt", {"mimetype": b"application/vnd.oasis.opendocument.text", "content.xml": b"<Document/>"}),
    ("ods", {"mimetype": b"application/vnd.oasis.opendocument.spreadsheet", "content.xml": b"<Document/>"}),
    ("odp", {"mimetype": b"application/vnd.oasis.opendocument.presentation", "content.xml": b"<Document/>"}),
    ("epub", {"mimetype": b"application/epub+zip", "META-INF/container.xml": b"<container/>"}),
    ("jar", {"META-INF/MANIFEST.MF": b"Manifest-Version: 1.0", "Example.class": b"fixture"}),
    ("apk", {"AndroidManifest.xml": b"fixture", "classes.dex": b"fixture"}),
])
def test_zip_classification_and_filter(tmp_path, extension, entries):
    data = make_zip(entries, comment=b"Comment includes PK\x05\x06")
    second = make_zip({"plain.txt": b"word/document.xml [Content_Types].xml"})
    source = tmp_path / "archive-test.img"
    source.write_bytes(b"Prefix" + data + second)
    scanner = DiskScanner()

    expected = [(6, len(data), extension), (6 + len(data), len(second), "zip")]
    for mode in (ScanMode.QUICK, ScanMode.DEEP):
        rows = scanner.scan_drive(str(source), mode, [extension, "zip"])
        assert [(r.offset, r.size, r.extension) for r in rows] == expected
        rows = scanner.scan_drive(str(source), mode, [extension])
        assert [(r.offset, r.size, r.extension) for r in rows] == expected[:1]

    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "mislabeled.dat").write_bytes(data)
    rows = scanner.scan_drive(str(folder), ScanMode.QUICK, [extension])
    assert [(r.size, r.extension, r.metadata["filename"]) for r in rows] == [
        (len(data), extension, f"mislabeled.{extension}")
    ]


def test_zip_rejects_truncated_comment():
    data = make_zip({"first.txt": b"content"}, comment=b"archive comment")
    validation = ZIPOpenXMLParser().validate(BytesMediaReader(data[:-1]), 0)
    assert validation.status == "partial"
    assert validation.size_estimate is None


def test_zip_finds_deflated_stream_with_data_descriptor(tmp_path):
    class NonSeekable(io.BytesIO):
        def seek(self, *args):
            raise io.UnsupportedOperation("stream")

    output = NonSeekable()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("plain.txt", b"Example text\n" * 100)
    data = output.getvalue()
    source = tmp_path / "stream.img"
    source.write_bytes(b"prefix" + data + b"suffix")
    results = DiskScanner().scan_drive(str(source), ScanMode.DEEP, ["zip"])
    assert [(item.offset, item.size) for item in results] == [(6, len(data))]


def test_incomplete_ntfs_run_fails_without_writing_a_partial_result(tmp_path):
    source = tmp_path / "truncated.img"
    source.write_bytes(b"First")
    output = tmp_path / "recovered"
    result = ScanResult(
        offset=0, size=8, file_type="Text", extension="txt", confidence=0.9,
        signature_matched="ntfs:mft",
        metadata={"source_device": str(source), "cluster_size": 4,
                  "data_runs": [{"lcn": 1, "length_clusters": 2}]},
    )
    recovered = FileCarver(str(output)).carve_file(str(source), result)
    assert not recovered.success
    assert not list(output.iterdir())


def make_compound_file(*names):
    entries = bytearray(512)

    def entry(index, name, kind, sibling, child, sector=0xfffffffe, size=0):
        offset = index * 128
        encoded = (name + "\x00").encode("utf-16le")
        entries[offset:offset + len(encoded)] = encoded
        struct.pack_into("<HBBIII", entries, offset + 64, len(encoded), kind, 1, 0xffffffff, sibling, child)
        struct.pack_into("<IQ", entries, offset + 116, sector, size)

    entry(0, "Root Entry", 5, 0xffffffff, 1)
    for index, name in enumerate(names, start=1):
        entry(index, name, 2, index + 1 if index < len(names) else 0xffffffff,
              0xffffffff, 2 + 8 * (index - 1), 4096)

    header = bytearray(512)
    header[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<HHHHH", header, 24, 62, 3, 0xfffe, 9, 6)
    struct.pack_into("<IIIIIIIII", header, 40, 0, 1, 1, 0, 4096, 0xfffffffe, 0, 0xfffffffe, 0)
    struct.pack_into("<109I", header, 76, 0, *([0xffffffff] * 108))
    sectors = [0xfffffffd, 0xfffffffe]
    for _ in names:
        start = len(sectors)
        sectors.extend([*range(start + 1, start + 8), 0xfffffffe])
    fat = struct.pack("<128I", *sectors, *([0xffffffff] * (128 - len(sectors))))
    return bytes(header) + fat + bytes(entries) + b'd' * (4096 * len(names))


@pytest.mark.parametrize(("extension", "names"), [
    ("doc", ("WordDocument",)),
    ("xls", ("Workbook",)),
    ("ppt", ("PowerPoint Document",)),
    ("msg", ("__properties_version1.0", "__substg1.0_0037001F")),
    ("ole", ("UnrelatedStream",)),
    ("ole", ("WordDocument", "Workbook")),
])
def test_ole_classifies_root_streams_and_carves_its_exact_extent(tmp_path, extension, names):
    data = make_compound_file(*names)
    image = tmp_path / "cfb.img"
    image.write_bytes(b"prefix" + data + b"padding" * 300)
    for mode in ScanMode:
        candidates = DiskScanner().scan_drive(str(image), mode, [extension])
        assert [(item.offset, item.size, item.extension) for item in candidates] == [
            (6, len(data), extension)
        ]
        dest = tmp_path / mode.value
        recovered = FileCarver(str(dest)).carve_file(str(image), candidates[0])
        assert recovered.success
        assert recovered.verification_status == "verified"
        assert Path(recovered.recovered_path).read_bytes() == data


def test_ole_does_not_label_truncated_or_overlapping_chains_as_valid():
    from core.formats import OLEParser

    parser = OLEParser()
    data = make_compound_file("WordDocument")
    assert not parser.validate(BytesMediaReader(data[:-512]), 0).size_estimate
    corrupted = bytearray(data)
    struct.pack_into("<I", corrupted, 512 + 2 * 4, 2)
    assert not parser.validate(BytesMediaReader(corrupted), 0).size_estimate


def test_development_catalog_filters_and_preserves_conventional_file_names(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    files = {
        "Dockerfile": b"FROM scratch\n",
        "GNUmakefile": b"all:\n",
        ".gitignore": b"dist/\n",
        ".env": b"REVIVAX_FIXTURE=value\n",
        "component.tsx": b"// Sample TSX text\n",
        "build.bat": b"REM Sample batch text\r\n",
        "records.csv": b"color,count\nblue,2\n",
    }
    for name, data in files.items():
        (source / name).write_bytes(data)
    scanner = DiskScanner()
    discovered = scanner.scan_drive(str(source), ScanMode.QUICK)
    assert {item.metadata["filename"] for item in discovered} == set(files)
    assert {item.signature_matched for item in discovered} == {"filesystem:name"}
    explicit = scanner.scan_drive(str(source), ScanMode.QUICK, ["dockerfile", "makefile", "gitignore", "env"])
    output = tmp_path / "recovered"
    restored = FileCarver(str(output)).carve_multiple(str(source), explicit)
    assert len(restored) == 4
    for item in restored:
        assert item.success
        path = Path(item.recovered_path)
        assert path.read_bytes() == files[path.name]
        assert path.is_relative_to(output)
    image = tmp_path / "opaque.img"
    image.write_bytes(b"prefix" + b"\x00".join(files.values()))
    assert not scanner.scan_drive(str(image), ScanMode.DEEP, ["py", "tsx", "json", "env", "csv"])


def test_catalog_cab_extracts_declared_boundaries(tmp_path):
    payload = b"test"
    member = struct.pack("<IIHHHH", len(payload), 0, 0, 0, 0, 0) + b"sample.txt\0"
    data_start = 44 + len(member)
    block = struct.pack("<IHH", 0, len(payload), len(payload)) + payload
    header = struct.pack("<4sIIIIIBBHHHHH", b"MSCF", 0, data_start + len(block), 0, 44, 0, 3, 1, 1, 1, 0, 0, 0)
    cabinet = header + struct.pack("<IHH", data_start, 1, 0) + member + block
    image = tmp_path / "cabinet.img"
    image.write_bytes(b"junk" + cabinet + bytes(30))
    rows = DiskScanner().scan_drive(str(image), ScanMode.DEEP, ["cab"])
    assert [(r.offset, r.size) for r in rows] == [(4, len(cabinet))]
    recovered = FileCarver(str(tmp_path / "out")).carve_file(str(image), rows[0])
    assert recovered.success and recovered.verification_status == "verified"
    assert Path(recovered.recovered_path).read_bytes() == cabinet
    image.write_bytes(cabinet[:-1])
    assert not DiskScanner().scan_drive(str(image), ScanMode.DEEP, ["cab"])


def test_catalog_exposes_every_requested_extension_group():
    from core.recovery import RecoveryManager

    expected = {
        "document": "txt doc docx rtf odt ods odp pdf xls xlsx csv ppt pptx epub log",
        "image": "jpg jpeg gif bmp",
        "design": "svg eps cdr dwg dxf",
        "audio": "mp3 wav aac m4a wma",
        "video": "mp4 avi mov flv mpg",
        "archive": "zip rar 7z tar gz cab bak",
        "disk": "iso dmg",
        "development": "htm html js php aspx xml md ini bat sh py ts json env dockerfile",
        "system": "exe msi dll jar app",
        "other": "bin",
    }
    listing = {item["extension"]: item for item in RecoveryManager.get_supported_file_types()}
    for category, extensions in expected.items():
        assert all(listing[extension]["category"] == category for extension in extensions.split())
    assert listing["jpeg"]["detection"] == listing["cab"]["detection"] == "signature"
    assert listing["exe"]["detection"] == listing["py"]["detection"] == "metadata"
