import io
import json
import random
import struct
import zipfile
import zlib
from pathlib import Path

import pytest
from PIL import Image

from core.carver import FileCarver
from core.io import BytesMediaReader
from core.repairs import OFFICE_PARTS, repair_recovered_file
from core.scanner import DiskScanner, ScanMode


def zip_without_directory(entries, buffer=None):
    buffer = buffer if buffer is not None else io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    data = buffer.getvalue()
    directory, = struct.unpack_from("<I", data, len(data) - 6)
    return data[:directory]


def test_raw_zip_scans_and_repairs_without_replacing_original(tmp_path):
    members = {"one.txt": b"test" * 200, "two.txt": b"another entry"}
    data = zip_without_directory(members)
    source = tmp_path / "disk.img"
    source.write_bytes(b"prefix" + data + bytes(1024))
    results = DiskScanner().scan_drive(str(source), ScanMode.DEEP, ["zip"])
    assert [(item.offset, item.size) for item in results] == [(6, len(data))]
    carver = FileCarver(str(tmp_path / "output"))
    original, = carver.carve_multiple(str(source), results)
    assert original.repair is None
    result, = carver.carve_multiple(str(source), results, attempt_repair=True)
    assert result.success and result.verification_status == "partial"
    assert Path(result.recovered_path).read_bytes() == data
    assert source.read_bytes() == b"prefix" + data + bytes(1024)
    report = json.loads(Path(result.repair["report_path"]).read_text(encoding="utf-8"))
    assert report["validation_before"]["status"] == "partial"
    assert report["validation_after"]["status"] == "valid"
    assert report["original_sha256"] == result.hash_sha256
    with zipfile.ZipFile(report["repaired_path"]) as archive:
        assert {key: archive.read(key) for key in archive.namelist()} == members


def test_repair_validates_openxml_declarations_and_never_overwrites(tmp_path):
    part = "word/document.xml"
    kind = OFFICE_PARTS[part][1]
    types = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f'<Override PartName="/{part}" ContentType="{kind}"/></Types>'
    ).encode()
    src = tmp_path / "document.zip"
    invalid = zip_without_directory({"[Content_Types].xml": b"<Types/>", part: b"content"})
    src.write_bytes(invalid)
    assert repair_recovered_file(src, "zip") is None
    valid = zip_without_directory({"[Content_Types].xml": types, part: b"content"})
    src.write_bytes(valid)
    image = tmp_path / "openxml.img"
    image.write_bytes(valid + bytes(512))
    candidate, = DiskScanner().scan_drive(str(image), ScanMode.DEEP, ["docx"])
    assert candidate.size == len(valid) and candidate.extension == "docx"
    report = repair_recovered_file(src, "zip")
    copy = Path(report["repaired_path"])
    assert copy.name == "document_repaired.docx"
    with zipfile.ZipFile(copy) as archive:
        assert archive.testzip() is None
    with pytest.raises(FileExistsError):
        repair_recovered_file(src, "zip")
    assert src.read_bytes() == valid and copy.exists()


def test_raw_zip_does_not_hide_known_truncated_final_entry(tmp_path):
    data = zip_without_directory({"one.txt": b"complete", "two.txt": b"truncated" * 20})
    source = tmp_path / "disk.img"
    source.write_bytes(data[:-2])
    assert DiskScanner().scan_drive(str(source), ScanMode.DEEP, ["zip"]) == []


def test_zip_repair_rejects_invalid_entry_crc(tmp_path):
    data = bytearray(zip_without_directory({"one.txt": b"data" * 200}))
    data[14] ^= 1
    src = tmp_path / "invalid.zip"
    src.write_bytes(data)
    assert repair_recovered_file(src, "zip") is None
    assert set(tmp_path.iterdir()) == {src}


@pytest.mark.parametrize("signed", [False, True])
def test_repair_zip_deflate_data_descriptor(tmp_path, signed):
    class NonSeekable(io.BytesIO):
        def seek(self, *_args):
            raise io.UnsupportedOperation("stream")

    files = {"a.txt": b"alpha" * 1000, "b.txt": b"bravo" * 1000}
    data = zip_without_directory(files, NonSeekable())
    if not signed:
        data = data.replace(b"PK\x07\x08", b"")
    path = tmp_path / "stream.zip"
    path.write_bytes(data)
    rows = DiskScanner().scan_drive(str(path), ScanMode.DEEP, ["zip"])
    assert [(row.offset, row.size) for row in rows] == [(0, len(data))]
    report = repair_recovered_file(path, "zip")
    with zipfile.ZipFile(report["repaired_path"]) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == files


def test_pdf_repair_restores_classic_xref(tmp_path):
    pdf = (
        b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Count 1 /Kids [3 0 R] >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
        b"/Resources << >> /Contents 4 0 R >>\nendobj\n"
        b"4 0 obj\n<< /Length 3 >>\nstream\nq Q\nendstream\nendobj\n"
    )
    src = tmp_path / "document.pdf"
    src.write_bytes(pdf.replace(b"/Contents 4 0 R", b"/Contents 8 0 R"))
    assert repair_recovered_file(src, "pdf") is None
    src.write_bytes(pdf)
    report = repair_recovered_file(src, "pdf")
    repaired = Path(report["repaired_path"]).read_bytes()
    assert repaired.startswith(pdf)
    assert src.read_bytes() == pdf
    assert repaired.endswith(b"%%EOF\n")
    xref = int(repaired.split(b"startxref\n")[1].splitlines()[0])
    assert repaired[xref:].startswith(b"xref\n")
    for number in range(1, 5):
        assert f"{pdf.index(f'{number} 0 obj'.encode()):010d} 00000 n".encode() in repaired[xref:]
    truncated = tmp_path / "missing-eof.pdf"
    truncated.write_bytes(repaired[:-6])
    eof_report = repair_recovered_file(truncated, "pdf")
    assert eof_report["operation"] == "restore_pdf_eof"
    assert Path(eof_report["repaired_path"]).read_bytes() == repaired


@pytest.mark.parametrize("compressed", [False, True])
def test_pdf_repairs_missing_eof_after_verified_xref_stream(tmp_path, compressed):
    header = b"%PDF-1.5\n"
    catalog = b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    pages = b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
    prefix = header + catalog + pages

    def fixture(root_offset):
        entries = b"".join(struct.pack(">BIH", kind, offset, generation) for kind, offset, generation in [
            (0, 0, 65535), (1, root_offset, 0), (1, len(header) + len(catalog), 0), (1, len(prefix), 0),
        ])
        payload = zlib.compress(entries) if compressed else entries
        filter_tag = b" /Filter /FlateDecode" if compressed else b""
        return (
            prefix + b"3 0 obj\n<< /Type /XRef /Size 4 /W [1 4 2] /Root 1 0 R /Length "
            + str(len(payload)).encode() + filter_tag + b" >>\nstream\n" + payload
            + b"\nendstream\nendobj\nstartxref\n" + str(len(prefix)).encode() + b"\n"
        )

    source = tmp_path / "xref-stream.pdf"
    source.write_bytes(fixture(len(header) + 1))
    assert repair_recovered_file(source, "pdf") is None
    data = fixture(len(header))
    source.write_bytes(data)
    report = repair_recovered_file(source, "pdf")
    assert report["operation"] == "restore_pdf_eof"
    assert Path(report["repaired_path"]).read_bytes() == data + b"%%EOF\n"


def test_jpeg_repair_preserves_exif_and_rejects_a_missing_end(tmp_path):
    buffer = io.BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "RevivaX test"
    Image.new("RGB", (12, 12), "orange").save(buffer, format="JPEG", exif=exif)
    jpeg = buffer.getvalue()
    src = tmp_path / "image.jpg"
    src.write_bytes(jpeg[:-2])
    assert repair_recovered_file(src, "jpg") is None
    src.write_bytes(jpeg + b"unrelated data")
    report = repair_recovered_file(src, "jpg")
    assert Path(report["repaired_path"]).read_bytes() == jpeg
    with Image.open(report["repaired_path"]) as image:
        assert image.getexif()[0x010F] == "RevivaX test"


@pytest.mark.parametrize("extension,brand", [("mp4", b"isom"), ("mov", b"qt  ")])
def test_video_without_moov_creates_diagnostic_only(tmp_path, extension, brand):
    data = b"\0\0\0\x14ftyp" + brand + bytes(4) + brand + b"\0\0\0\x0cmdatdata"
    src = tmp_path / f"video.{extension}"
    src.write_bytes(data)
    report = repair_recovered_file(src, extension)
    assert report["operation"] == "missing_video_index"
    assert report["repaired_path"] is None and report["validation_after"] is None
    assert set(tmp_path.iterdir()) == {src, Path(report["report_path"])}


def png_chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


def test_deep_raw_scan_reconstructs_decodable_png_across_zero_sector(tmp_path):
    pixels = random.Random(42).randbytes(2000)
    pixel_data = b"\0" + pixels
    compressed = zlib.compress(pixel_data)
    header = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">2I5B", 2000, 1, 8, 0, 0, 0, 0))
    first = header + png_chunk(b"IDAT", compressed[:467])
    assert len(first) == 512
    second = png_chunk(b"IDAT", compressed[467:]) + png_chunk(b"IEND", b"")
    source = tmp_path / "image.img"
    original = bytes(512) + first + bytes(1024) + second
    source.write_bytes(original)
    scanner = DiskScanner()
    scan, = scanner.scan_drive(str(source), ScanMode.DEEP, ["png"])
    assert scan.metadata["discovery_method"] == "heuristic_reconstruction"
    assert scan.metadata["source_extents"] == [
        {"offset": 512, "length": len(first)},
        {"offset": 2048, "length": len(second)},
    ]
    carver = FileCarver(str(tmp_path / "output"))
    result, = carver.carve_multiple(str(source), [scan])
    assert result.verification_status == "verified"
    assert result.reconstruction[1]["gap_bytes"] == 1024
    assert Path(result.recovered_path).read_bytes() == first + second
    with Image.open(result.recovered_path) as recovered:
        assert recovered.tobytes() == pixels
    source.write_bytes(original[:1024] + b"\x01" + original[1025:])
    contaminated, = scanner.scan_drive(str(source), ScanMode.DEEP, ["png"])
    assert contaminated.metadata["discovery_method"] != "heuristic_reconstruction"
    bad_second = png_chunk(b"IDAT", compressed[467:-1] + bytes([compressed[-1] ^ 1])) + png_chunk(b"IEND", b"")
    source.write_bytes(original[:2048] + bad_second)
    bad_stream, = scanner.scan_drive(str(source), ScanMode.DEEP, ["png"])
    assert bad_stream.metadata["discovery_method"] != "heuristic_reconstruction"


def test_deep_raw_scan_reconstructs_gap_inside_single_png_chunk(tmp_path):
    pixels = random.Random(123).randbytes(2000)
    data = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">2I5B", 2000, 1, 8, 0, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(b"\0" + pixels))
        + png_chunk(b"IEND", b"")
    )
    source = tmp_path / "raw.img"
    source.write_bytes(data[:512] + bytes(512) + data[512:])
    scan, = DiskScanner().scan_drive(str(source), ScanMode.DEEP, ["png"])
    assert scan.metadata["discovery_method"] == "heuristic_reconstruction"
    result, = FileCarver(str(tmp_path / "output")).carve_multiple(str(source), [scan])
    assert Path(result.recovered_path).read_bytes() == data


def test_png_reconstructs_two_gaps_and_keeps_foreign_zip_discoverable(tmp_path):
    pixels = random.Random(987).randbytes(2000)
    compressed = zlib.compress(b"\0" + pixels)
    head = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">2I5B", 2000, 1, 8, 0, 0, 0, 0))
    first = head + png_chunk(b"IDAT", compressed[:467])
    second = png_chunk(b"IDAT", compressed[467:967])
    third = png_chunk(b"IDAT", compressed[967:]) + png_chunk(b"IEND", b"")
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w") as archive:
        archive.writestr("other.txt", b"an independent file")
    foreign = zip_buffer.getvalue()
    source = tmp_path / "mixed.img"
    source.write_bytes(first + bytes(512) + second + foreign.ljust(512, b"\0") + third)
    png, archive = DiskScanner().scan_drive(str(source), ScanMode.DEEP, ["png", "zip"])
    assert [part["gap_occupied"] for part in png.metadata["fragment_hypothesis"]] == [False, False, True]
    assert archive.offset == 1536 and archive.size == len(foreign)
    carved, = FileCarver(str(tmp_path / "out")).carve_multiple(str(source), [png])
    assert Path(carved.recovered_path).read_bytes() == first + second + third


def fragmented_zip():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("a.txt", b"a" * 477)
        archive.writestr("b.txt", b"b" * 42)
    return out.getvalue()


def fragmented_pdf():
    first = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    first += b"%" + b" " * (510 - len(first)) + b"\n"
    body = first + b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
    xref = (
        f"xref\n0 3\n0000000000 65535 f \n0000000009 00000 n \n{len(first):010d} 00000 n \n"
        f"trailer\n<< /Size 3 /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF"
    ).encode()
    return body + xref


def fragmented_jpeg():
    out = io.BytesIO()
    Image.new("RGB", (12, 12), "orange").save(out, format="JPEG")
    data = out.getvalue()
    app0_end = 4 + int.from_bytes(data[4:6], "big")
    # Keep the JFIF header and end the additional APP15 segment at byte 512.
    padding = b"a" * (512 - app0_end - 4)
    return data[:app0_end] + b"\xff\xef" + struct.pack(">H", len(padding) + 2) + padding + data[app0_end:]


def fragmented_mp4():
    def box(kind, body):
        return struct.pack(">I4s", len(body) + 8, kind) + body

    ftyp = box(b"ftyp", b"isom" + bytes(4) + b"isom")
    content = box(b"mdat", b"sample")
    index = box(b"stco", struct.pack(">III", 0, 1, 520))
    for kind in (b"stbl", b"minf", b"mdia", b"trak", b"moov"):
        index = box(kind, index)
    return ftyp + box(b"free", b"f" * 484) + content + index


@pytest.mark.parametrize(("extension", "payload"), [
    ("zip", fragmented_zip), ("pdf", fragmented_pdf), ("jpg", fragmented_jpeg), ("mp4", fragmented_mp4),
])
def test_deep_scan_reconstructs_valid_sector_gap_across_formats(tmp_path, extension, payload):
    data = payload()
    source = tmp_path / "fragmented.img"
    source.write_bytes(data[:512] + bytes(512) + data[512:])
    row, = DiskScanner().scan_drive(str(source), ScanMode.DEEP, [extension])
    assert row.metadata["discovery_method"] == "heuristic_reconstruction"
    carver = FileCarver(str(tmp_path / "out"))
    result, = carver.carve_multiple(str(source), [row])
    assert result.success
    assert Path(result.recovered_path).read_bytes() == data


def test_free_cluster_reconstruction_excludes_allocated_data():
    data = fragmented_zip()
    image = data[:512] + bytes(512) + data[512:]
    image += bytes(-len(image) % 512)
    reader = BytesMediaReader(image)
    complete = DiskScanner()
    complete._append_raw_fragments(reader, 512, 512, 0, len(image) // 512, lambda _: True, None)
    result, = complete.results
    assert result.extension == "zip"
    assert result.metadata["discovery_method"] == "heuristic_reconstruction"

    allocated = DiskScanner()
    allocated._append_raw_fragments(reader, 512, 512, 0, len(image) // 512, lambda index: index != 2, None)
    assert all(row.extension == "bin" for row in allocated.results)
    assert all(row.offset != 1024 for row in allocated.results)


def test_alternative_copy_is_exported_only_on_request(tmp_path):
    source = tmp_path / "fragmented.img"
    data = fragmented_zip()
    image = data[:512] + bytes(512) + data[512:]
    source.write_bytes(image)
    row, = DiskScanner().scan_drive(str(source), ScanMode.DEEP, ["zip"])
    first, second = row.metadata["fragment_hypothesis"]
    row.metadata["alternate_fragment_hypotheses"] = [[first, {**second, "offset": len(image)}]]
    source.write_bytes(image + data[512:])
    carver = FileCarver(str(tmp_path / "out"))
    default, = carver.carve_multiple(str(source), [row])
    assert default.alternative_reconstructions is None
    exported, = carver.carve_multiple(str(source), [row], export_alternatives=True)
    alternative, = exported.alternative_reconstructions
    assert alternative["rank"] == 2 and alternative["sha256"] == exported.hash_sha256
    assert Path(alternative["path"]).read_bytes() == data
