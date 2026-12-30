import base64
import hashlib
import importlib
import io
import json
import logging
import os
import sqlite3
import struct
import sys
import threading
import time
import zipfile
import zlib
from pathlib import Path

import pytest

import core.smartctl_setup as smartctl_setup
from scripts.prepare_smartctl import verify_sha256
from core.carver import FileCarver
from core.formats import JPEGParser, MP3Parser, MP4MOVParser, PDFParser, PNGParser, SQLiteParser, WAVParser, ZIPOpenXMLParser
from core.exfat import entry_set_checksum, parse_boot_sector as parse_exfat_boot_sector
from core.fat32 import parse_boot_sector as parse_fat32_boot_sector
from core.io import BytesMediaReader
from core.io.imaging import ForensicImager, ImageControl
from core.io.partitions import read_partition_table
from core.ntfs import parse_boot_sector, parse_file_record, parse_usn_journal
import core.recovery as recovery_module
from core.scanner import DiskScanner, FILE_SIGNATURES, ScanMode, ScanResult
from core.signatures import SignatureCatalog

webapp = importlib.import_module("web.app")

PNG_DATA = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aW7sAAAAASUVORK5CYII="
)
JPG_DATA = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wCEAAkGBxAQEBUQEBAVFRUVFRUVFRUVFRUVFRUVFRUWFhUVFRUYHSggGBolHRUVITEhJSkrLi4uFx8zODMsNygtLisBCgoKDg0OGhAQGi0fHyUtLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLf/AABEIAAEAAgMBIgACEQEDEQH/xAAXAAADAQAAAAAAAAAAAAAAAAAAAQID/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEAMQAAAB6A//xAAZEAEAAwEBAAAAAAAAAAAAAAABAAIRITH/2gAIAQEAAT8AqLk0Y//EABQRAQAAAAAAAAAAAAAAAAAAABD/2gAIAQIBAT8Af//EABQRAQAAAAAAAAAAAAAAAAAAABD/2gAIAQMBAT8Af//Z"
)


def _png_chunk(chunk_type, payload=b""):
    return (
        struct.pack(">I", len(payload))
        + chunk_type
        + payload
        + struct.pack(">I", zlib.crc32(chunk_type + payload) & 0xFFFFFFFF)
    )


VALID_PNG_DATA = (
    b"\x89PNG\r\n\x1a\n"
    + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
    + _png_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00\x00"))
    + _png_chunk(b"IEND")
)


PDF_DATA = (
    b"%PDF-1.4\n"
    b"1 0 obj\n<< /Type /Catalog >>\nendobj\n"
    b"xref\n0 2\n0000000000 65535 f \n0000000009 00000 n \n"
    b"trailer\n<< /Root 1 0 R /Size 2 >>\n"
    b"startxref\n45\n%%EOF"
)


def _build_zip_data():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("[Content_Types].xml", "<Types></Types>")
        zf.writestr("word/document.xml", "<w:document/>")
    return buffer.getvalue()


ZIP_DATA = _build_zip_data()


def _mp4_box(box_type, payload=b""):
    return struct.pack(">I4s", len(payload) + 8, box_type) + payload


MP4_DATA = (
    _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isommp42")
    + _mp4_box(b"moov", b"\x00" * 16)
    + _mp4_box(b"mdat", b"\x00\x01\x02\x03")
)


MP4_MISSING_MOOV_DATA = (
    _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isommp42")
    + _mp4_box(b"mdat", b"\x00\x01\x02\x03")
)


WAV_DATA = (
    b"RIFF"
    + struct.pack("<I", 36 + 4)
    + b"WAVE"
    + b"fmt "
    + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
    + b"data"
    + struct.pack("<I", 4)
    + b"\x00\x00\x00\x00"
)


MP3_FRAME = b"\xff\xfb\x90\x64" + (b"\x00" * 413)
MP3_DATA = b"ID3\x04\x00\x00\x00\x00\x00\x00" + MP3_FRAME + MP3_FRAME


def _build_sqlite_database(path):
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO messages(body) VALUES (?)", ("revivax",))
        conn.commit()
    return path.read_bytes()


def _encode_runlist(runs):
    payload = bytearray()
    current_lcn = 0
    for lcn, length_clusters in runs:
        length_raw = int(length_clusters).to_bytes(1, "little", signed=False)
        if lcn is None:
            payload.append(len(length_raw))
            payload.extend(length_raw)
            continue
        delta = int(lcn) - current_lcn
        current_lcn = int(lcn)
        offset_raw = int(delta).to_bytes(1 if -128 <= delta <= 127 else 2, "little", signed=True)
        payload.append(len(length_raw) | (len(offset_raw) << 4))
        payload.extend(length_raw)
        payload.extend(offset_raw)
    payload.append(0)
    return bytes(payload)


def _build_cluster_bitmap(allocated_lcns, size=32):
    bitmap = bytearray(size)
    for lcn in allocated_lcns:
        if lcn < 0:
            continue
        byte_index = int(lcn) // 8
        bit_index = int(lcn) % 8
        if byte_index < len(bitmap):
            bitmap[byte_index] |= 1 << bit_index
    return bytes(bitmap)


def _align8(value):
    return value + ((8 - (value % 8)) % 8)


def _build_resident_attr(attr_type, value, name="", attr_flags=0):
    value = bytes(value)
    name_raw = name.encode("utf-16le")
    value_offset = _align8(24 + len(name_raw))
    total_length = _align8(value_offset + len(value))
    attr = bytearray(total_length)
    struct.pack_into("<I", attr, 0, attr_type)
    struct.pack_into("<I", attr, 4, total_length)
    attr[8] = 0
    attr[9] = len(name)
    struct.pack_into("<H", attr, 10, 24 if name else 0)
    struct.pack_into("<H", attr, 12, attr_flags)
    struct.pack_into("<I", attr, 16, len(value))
    struct.pack_into("<H", attr, 20, value_offset)
    attr[24:24 + len(name_raw)] = name_raw
    attr[value_offset:value_offset + len(value)] = value
    return bytes(attr)


def _build_nonresident_data_attr(runlist, real_size, name="", attr_flags=0):
    name_raw = name.encode("utf-16le")
    run_offset = _align8(0x40 + len(name_raw))
    total_length = _align8(run_offset + len(runlist))
    attr = bytearray(total_length)
    struct.pack_into("<I", attr, 0, 0x80)
    struct.pack_into("<I", attr, 4, total_length)
    attr[8] = 1
    attr[9] = len(name)
    struct.pack_into("<H", attr, 10, 0x40 if name else 0)
    struct.pack_into("<H", attr, 12, attr_flags)
    struct.pack_into("<Q", attr, 16, 0)
    struct.pack_into("<Q", attr, 24, 0)
    struct.pack_into("<H", attr, 32, run_offset)
    allocated_size = len(runlist) * 0 + real_size
    struct.pack_into("<Q", attr, 40, allocated_size)
    struct.pack_into("<Q", attr, 48, real_size)
    struct.pack_into("<Q", attr, 56, real_size)
    attr[0x40:0x40 + len(name_raw)] = name_raw
    attr[run_offset:run_offset + len(runlist)] = runlist
    return bytes(attr)


def _build_standard_information_attr(file_attributes=0x20):
    value = bytearray(72)
    filetime = 132537600000000000
    for offset in (0, 8, 16, 24):
        struct.pack_into("<Q", value, offset, filetime)
    struct.pack_into("<I", value, 32, file_attributes)
    return _build_resident_attr(0x10, value)


def _build_attribute_list_attr(entries):
    value = bytearray()
    for entry in entries:
        name = entry.get("name", "")
        name_raw = name.encode("utf-16le")
        name_offset = 26 if name else 0
        entry_length = _align8(26 + len(name_raw))
        payload = bytearray(entry_length)
        struct.pack_into("<I", payload, 0, int(entry["attr_type"]))
        struct.pack_into("<H", payload, 4, entry_length)
        payload[6] = len(name)
        payload[7] = name_offset
        struct.pack_into("<Q", payload, 8, int(entry.get("lowest_vcn", 0)))
        struct.pack_into("<Q", payload, 16, int(entry["record_reference"]))
        struct.pack_into("<H", payload, 24, int(entry.get("attribute_id", 0)))
        if name_raw:
            payload[name_offset:name_offset + len(name_raw)] = name_raw
        value.extend(payload)
    return _build_resident_attr(0x20, value)


def _build_usn_v2_record(file_reference, parent_reference, name, reason, usn=1):
    name_raw = name.encode("utf-16le")
    name_offset = 60
    record_length = _align8(name_offset + len(name_raw))
    record = bytearray(record_length)
    struct.pack_into("<I", record, 0, record_length)
    struct.pack_into("<H", record, 4, 2)
    struct.pack_into("<H", record, 6, 0)
    struct.pack_into("<Q", record, 8, int(file_reference))
    struct.pack_into("<Q", record, 16, int(parent_reference))
    struct.pack_into("<q", record, 24, int(usn))
    struct.pack_into("<Q", record, 32, 132537600000000000)
    struct.pack_into("<I", record, 40, int(reason))
    struct.pack_into("<I", record, 52, 0x20)
    struct.pack_into("<H", record, 56, len(name_raw))
    struct.pack_into("<H", record, 58, name_offset)
    record[name_offset:name_offset + len(name_raw)] = name_raw
    return bytes(record)


def _build_filename_attr(name, parent_reference, is_dir, real_size):
    name_utf16 = name.encode("utf-16le")
    value = bytearray(66 + len(name_utf16))
    struct.pack_into("<Q", value, 0, parent_reference)
    struct.pack_into("<Q", value, 40, real_size)
    struct.pack_into("<Q", value, 48, real_size)
    struct.pack_into("<I", value, 56, 0x10000000 if is_dir else 0)
    value[64] = len(name)
    value[65] = 1
    value[66:66 + len(name_utf16)] = name_utf16
    return _build_resident_attr(0x30, value)


def _build_mft_record(
    record_number,
    name,
    parent_reference,
    *,
    is_dir=False,
    in_use=True,
    resident_data=None,
    data_runs=None,
    data_streams=None,
    real_size=0,
    include_standard_info=False,
    attribute_list_entries=None,
    include_filename=True,
):
    record = bytearray(1024)
    record[:4] = b"FILE"
    struct.pack_into("<H", record, 4, 0x30)
    struct.pack_into("<H", record, 6, 3)
    struct.pack_into("<H", record, 20, 0x38)
    flags = (0x0002 if is_dir else 0) | (0x0001 if in_use else 0)
    struct.pack_into("<H", record, 22, flags)
    struct.pack_into("<I", record, 44, record_number)
    attrs = bytearray()
    if include_standard_info:
        attrs.extend(_build_standard_information_attr())
    if attribute_list_entries:
        attrs.extend(_build_attribute_list_attr(attribute_list_entries))
    if include_filename:
        attrs.extend(_build_filename_attr(name, parent_reference, is_dir, real_size))
    if data_streams is not None:
        for stream in data_streams:
            stream_name = stream.get("name", "")
            stream_flags = int(stream.get("attr_flags", 0))
            if "resident_data" in stream:
                attrs.extend(_build_resident_attr(0x80, stream["resident_data"], name=stream_name, attr_flags=stream_flags))
            else:
                encoded = _encode_runlist(stream["data_runs"])
                attrs.extend(_build_nonresident_data_attr(encoded, stream["real_size"], name=stream_name, attr_flags=stream_flags))
    elif resident_data is not None:
        attrs.extend(_build_resident_attr(0x80, resident_data))
    elif data_runs is not None:
        attrs.extend(_build_nonresident_data_attr(_encode_runlist(data_runs), real_size))
    attrs.extend(struct.pack("<I", 0xFFFFFFFF))
    record[0x38:0x38 + len(attrs)] = attrs
    struct.pack_into("<I", record, 24, 0x38 + len(attrs))

    sequence = b"\xaa\xbb"
    fixup_1 = b"\x11\x22"
    fixup_2 = b"\x33\x44"
    record[0x30:0x36] = sequence + fixup_1 + fixup_2
    record[510:512] = sequence
    record[1022:1024] = sequence
    return bytes(record)


def _build_ntfs_image(image_path, mount_cluster_runs=None, resident_data=None, bitmap_data=None):
    image_size = 64 * 1024
    image = bytearray(image_size)
    image[3:11] = b"NTFS    "
    struct.pack_into("<H", image, 11, 512)
    image[13] = 1
    struct.pack_into("<Q", image, 48, 1)
    struct.pack_into("<b", image, 64, -10)  # 1024-byte record
    struct.pack_into("<b", image, 68, 1)

    mft_offset = 512
    image[mft_offset + (5 * 1024):mft_offset + (6 * 1024)] = _build_mft_record(5, "", 5, is_dir=True, in_use=True)
    if bitmap_data is not None:
        image[mft_offset + (6 * 1024):mft_offset + (7 * 1024)] = _build_mft_record(
            6,
            "$Bitmap",
            5,
            is_dir=False,
            in_use=True,
            resident_data=bitmap_data,
            real_size=len(bitmap_data),
        )
    image[mft_offset + (10 * 1024):mft_offset + (11 * 1024)] = _build_mft_record(10, "Target", 5, is_dir=True, in_use=True)
    image[mft_offset + (11 * 1024):mft_offset + (12 * 1024)] = _build_mft_record(
        11,
        "deleted.png",
        10,
        is_dir=False,
        in_use=False,
        resident_data=resident_data,
        data_runs=mount_cluster_runs,
        real_size=len(resident_data) if resident_data is not None else len(PNG_DATA),
    )
    image_path.write_bytes(image)


def _build_fat32_deleted_png_image(image_path):
    bytes_per_sector = 512
    sectors_per_cluster = 1
    reserved_sectors = 1
    fat_count = 1
    sectors_per_fat = 1
    root_cluster = 2
    deleted_cluster = 3
    total_sectors = 16
    cluster_size = bytes_per_sector * sectors_per_cluster
    data_offset = (reserved_sectors + (fat_count * sectors_per_fat)) * bytes_per_sector

    image = bytearray(total_sectors * bytes_per_sector)
    image[0:3] = b"\xeb\x58\x90"
    image[3:11] = b"REVIVAX "
    struct.pack_into("<H", image, 11, bytes_per_sector)
    image[13] = sectors_per_cluster
    struct.pack_into("<H", image, 14, reserved_sectors)
    image[16] = fat_count
    struct.pack_into("<H", image, 17, 0)
    struct.pack_into("<H", image, 19, 0)
    image[21] = 0xF8
    struct.pack_into("<H", image, 22, 0)
    struct.pack_into("<I", image, 32, total_sectors)
    struct.pack_into("<I", image, 36, sectors_per_fat)
    struct.pack_into("<I", image, 44, root_cluster)
    struct.pack_into("<H", image, 48, 1)
    image[82:90] = b"FAT32   "
    image[510:512] = b"\x55\xaa"

    fat_offset = reserved_sectors * bytes_per_sector
    struct.pack_into("<I", image, fat_offset + 0, 0x0FFFFFF8)
    struct.pack_into("<I", image, fat_offset + 4, 0x0FFFFFFF)
    struct.pack_into("<I", image, fat_offset + (root_cluster * 4), 0x0FFFFFFF)
    struct.pack_into("<I", image, fat_offset + (deleted_cluster * 4), 0x00000000)

    root_offset = data_offset + ((root_cluster - 2) * cluster_size)
    entry = bytearray(32)
    entry[0] = 0xE5
    entry[1:8] = b"ELETED "
    entry[8:11] = b"PNG"
    entry[11] = 0x20
    struct.pack_into("<H", entry, 20, deleted_cluster >> 16)
    struct.pack_into("<H", entry, 26, deleted_cluster & 0xFFFF)
    struct.pack_into("<I", entry, 28, len(PNG_DATA))
    image[root_offset:root_offset + 32] = entry

    data_cluster_offset = data_offset + ((deleted_cluster - 2) * cluster_size)
    image[data_cluster_offset:data_cluster_offset + len(PNG_DATA)] = PNG_DATA
    image_path.write_bytes(image)
    return {
        "deleted_cluster": deleted_cluster,
        "data_offset": data_cluster_offset,
        "cluster_size": cluster_size,
    }


def _build_exfat_deleted_png_image(image_path):
    bytes_per_sector = 512
    sectors_per_cluster = 1
    cluster_size = bytes_per_sector * sectors_per_cluster
    fat_offset_sector = 1
    fat_length_sectors = 1
    cluster_heap_sector = 2
    root_cluster = 2
    bitmap_cluster = 3
    deleted_cluster = 4
    cluster_count = 12
    total_sectors = 32
    root_offset = cluster_heap_sector * bytes_per_sector
    bitmap_offset = root_offset + ((bitmap_cluster - 2) * cluster_size)
    deleted_offset = root_offset + ((deleted_cluster - 2) * cluster_size)

    image = bytearray(total_sectors * bytes_per_sector)
    image[0:3] = b"\xeb\x76\x90"
    image[3:11] = b"EXFAT   "
    struct.pack_into("<Q", image, 72, total_sectors)
    struct.pack_into("<I", image, 80, fat_offset_sector)
    struct.pack_into("<I", image, 84, fat_length_sectors)
    struct.pack_into("<I", image, 88, cluster_heap_sector)
    struct.pack_into("<I", image, 92, cluster_count)
    struct.pack_into("<I", image, 96, root_cluster)
    struct.pack_into("<I", image, 100, 0x12345678)
    struct.pack_into("<H", image, 104, 0x0100)
    image[108] = 9
    image[109] = 0
    image[110] = 1
    image[111] = 0x80
    image[112] = 20
    image[510:512] = b"\x55\xaa"

    fat_offset = fat_offset_sector * bytes_per_sector
    struct.pack_into("<I", image, fat_offset + (root_cluster * 4), 0xFFFFFFFF)
    struct.pack_into("<I", image, fat_offset + (bitmap_cluster * 4), 0xFFFFFFFF)
    struct.pack_into("<I", image, fat_offset + (deleted_cluster * 4), 0xFFFFFFFF)

    bitmap_entry = bytearray(32)
    bitmap_entry[0] = 0x81
    struct.pack_into("<I", bitmap_entry, 20, bitmap_cluster)
    struct.pack_into("<Q", bitmap_entry, 24, 4)
    image[root_offset:root_offset + 32] = bitmap_entry

    file_entry = bytearray(32)
    file_entry[0] = 0x05
    file_entry[1] = 2
    struct.pack_into("<H", file_entry, 4, 0x20)
    image[root_offset + 32:root_offset + 64] = file_entry

    stream_entry = bytearray(32)
    stream_entry[0] = 0x40
    stream_entry[1] = 0x03
    stream_entry[3] = len("deleted.png")
    struct.pack_into("<Q", stream_entry, 8, len(PNG_DATA))
    struct.pack_into("<I", stream_entry, 20, deleted_cluster)
    struct.pack_into("<Q", stream_entry, 24, len(PNG_DATA))
    image[root_offset + 64:root_offset + 96] = stream_entry

    name_entry = bytearray(32)
    name_entry[0] = 0x41
    name_raw = "deleted.png".encode("utf-16le")
    name_entry[2:2 + len(name_raw)] = name_raw
    image[root_offset + 96:root_offset + 128] = name_entry

    bitmap = bytearray(4)
    # Clusters 2 and 3 are allocated; cluster 4 is free after deletion.
    bitmap[0] = 0b00000011
    image[bitmap_offset:bitmap_offset + len(bitmap)] = bitmap
    image[deleted_offset:deleted_offset + len(PNG_DATA)] = PNG_DATA
    image_path.write_bytes(image)
    return {
        "deleted_cluster": deleted_cluster,
        "data_offset": deleted_offset,
        "cluster_size": cluster_size,
    }


class _UnavailableSmartMonitor:
    def is_available(self):
        return False


def _wait_for(client, fetcher, timeout=5.0):
    deadline = time.time() + timeout
    last_payload = None
    while time.time() < deadline:
        last_payload = fetcher()
        if last_payload:
            return last_payload
        time.sleep(0.05)
    raise AssertionError(f"Timeout aguardando resposta: {last_payload}")


def _normal_path_text(path):
    text = os.path.normcase(os.path.normpath(str(path)))
    if text.startswith("\\\\?\\"):
        text = text[4:]
    return text


def test_regular_file_scan_detects_embedded_png(tmp_path):
    image_path = tmp_path / "sample.img"
    image_path.write_bytes(b"\x00" * 4096 + PNG_DATA + b"\x00" * 4096)

    for mode in (ScanMode.QUICK, ScanMode.DEEP):
        scanner = DiskScanner()
        results = scanner.scan_drive(str(image_path), mode=mode)
        png_matches = [result for result in results if result.extension == "png"]

        assert png_matches, f"Modo {mode.value} nao encontrou o PNG embutido"
        assert len(results) == 1
        assert png_matches[0].offset == 4096
        assert png_matches[0].size > 0
        assert png_matches[0].metadata["format_validation"]["parser"] == "png"
        assert png_matches[0].metadata["format_validation"]["status"] in {"valid", "partial"}
        assert png_matches[0].metadata["format_validation"]["found_footer"] is True
        assert png_matches[0].metadata["recoverability"]["score"] >= 55


def test_png_parser_validates_structure_and_size():
    parser = PNGParser()
    validation = parser.validate(BytesMediaReader(VALID_PNG_DATA), 0, len(VALID_PNG_DATA))

    assert validation.status == "valid"
    assert validation.found_header is True
    assert validation.found_footer is True
    assert validation.size_estimate == len(VALID_PNG_DATA)
    assert validation.details["width"] == 1
    assert validation.details["height"] == 1


def test_jpeg_parser_validates_complete_and_truncated_data():
    parser = JPEGParser()
    valid = parser.validate(BytesMediaReader(JPG_DATA), 0, len(JPG_DATA))
    truncated = parser.validate(BytesMediaReader(JPG_DATA[:-2]), 0, len(JPG_DATA) - 2)
    false_positive = parser.validate(BytesMediaReader(b"\xff\xd8not-a-real-jpeg"), 0, 16)

    assert valid.found_header is True
    assert valid.found_footer is True
    assert valid.size_estimate == len(JPG_DATA)
    assert valid.status in {"valid", "partial"}
    assert truncated.found_footer is False
    assert truncated.status == "partial"
    assert false_positive.status in {"partial", "corrupt"}


def test_pdf_parser_validates_eof_and_startxref():
    parser = PDFParser()
    valid = parser.validate(BytesMediaReader(PDF_DATA), 0, len(PDF_DATA))
    truncated = parser.validate(BytesMediaReader(PDF_DATA.replace(b"%%EOF", b"")), 0, len(PDF_DATA) - 5)

    assert valid.status in {"valid", "partial"}
    assert valid.found_header is True
    assert valid.found_footer is True
    assert valid.details["has_startxref"] is True
    assert valid.size_estimate == len(PDF_DATA)
    assert truncated.found_footer is False
    assert truncated.status == "partial"


def test_zip_openxml_parser_detects_office_structure():
    parser = ZIPOpenXMLParser()
    valid = parser.validate(BytesMediaReader(ZIP_DATA), 0, len(ZIP_DATA))
    truncated = parser.validate(BytesMediaReader(ZIP_DATA[:40]), 0, 40)

    assert valid.status in {"valid", "partial"}
    assert valid.found_header is True
    assert valid.found_footer is True
    assert valid.details["has_content_types"] is True
    assert valid.details["office_type"] == "docx"
    assert valid.size_estimate == len(ZIP_DATA)
    assert truncated.status == "partial"
    assert truncated.found_footer is False


def test_wav_parser_validates_riff_chunks():
    parser = WAVParser()
    valid = parser.validate(BytesMediaReader(WAV_DATA), 0, len(WAV_DATA))
    truncated = parser.validate(BytesMediaReader(WAV_DATA[:-4]), 0, len(WAV_DATA) - 4)

    assert valid.status == "valid"
    assert valid.found_header is True
    assert valid.found_footer is True
    assert valid.size_estimate == len(WAV_DATA)
    assert valid.details["channels"] == 1
    assert valid.details["sample_rate"] == 8000
    assert truncated.status in {"partial", "corrupt"}
    assert truncated.found_footer is False


def test_mp4_mov_parser_validates_boxes_and_missing_moov():
    parser = MP4MOVParser()
    valid = parser.validate(BytesMediaReader(MP4_DATA), 0, len(MP4_DATA))
    missing_moov = parser.validate(BytesMediaReader(MP4_MISSING_MOOV_DATA), 0, len(MP4_MISSING_MOOV_DATA))
    ftyp_offset = parser.validate(BytesMediaReader(MP4_DATA), 4, len(MP4_DATA) - 4)

    assert valid.status == "valid"
    assert valid.found_header is True
    assert valid.found_footer is True
    assert valid.details["has_moov"] is True
    assert valid.details["has_mdat"] is True
    assert valid.size_estimate == len(MP4_DATA)
    assert missing_moov.status == "partial"
    assert missing_moov.details["has_moov"] is False
    assert "moov box not found" in missing_moov.issues
    assert ftyp_offset.status in {"valid", "partial"}
    assert ftyp_offset.details["offset_adjusted"] is True


def test_mp3_parser_validates_id3_and_frames():
    parser = MP3Parser()
    valid = parser.validate(BytesMediaReader(MP3_DATA), 0, len(MP3_DATA))
    truncated = parser.validate(BytesMediaReader(MP3_DATA[:-100]), 0, len(MP3_DATA) - 100)

    assert valid.status == "valid"
    assert valid.found_header is True
    assert valid.found_footer is True
    assert valid.details["has_id3"] is True
    assert valid.details["frame_count"] == 2
    assert valid.details["first_frame"]["bitrate_kbps"] == 128
    assert valid.details["first_frame"]["sample_rate"] == 44100
    assert truncated.status == "partial"
    assert truncated.found_footer is False


def test_sqlite_parser_validates_database_header_and_page(tmp_path):
    db_path = tmp_path / "sample.sqlite"
    sqlite_data = _build_sqlite_database(db_path)

    parser = SQLiteParser()
    valid = parser.validate(BytesMediaReader(sqlite_data), 0, len(sqlite_data))
    corrupt = parser.validate(BytesMediaReader(b"SQLite format 3\x00" + b"\x00" * 128), 0, 144)

    assert valid.status == "valid"
    assert valid.found_header is True
    assert valid.found_footer is True
    assert valid.details["page_size"] >= 512
    assert valid.details["first_page_type"] in {0x02, 0x05, 0x0A, 0x0D}
    assert valid.size_estimate == len(sqlite_data)
    assert corrupt.status in {"partial", "corrupt"}


def test_scanner_uses_format_parser_size_estimates(tmp_path):
    image_path = tmp_path / "format-estimates.img"
    image_path.write_bytes(PDF_DATA + b"TRAILING-GARBAGE" + (b"\x00" * 4096))

    scanner = DiskScanner()
    results = scanner.scan_drive(str(image_path), mode=ScanMode.QUICK, file_types=["pdf"])

    assert len(results) == 1
    result = results[0]
    assert result.extension == "pdf"
    assert result.size == len(PDF_DATA)
    assert result.metadata["format_validation"]["parser"] == "pdf"
    assert result.metadata["format_validation"]["found_footer"] is True
    assert result.metadata["recoverability"]["score"] >= 70


def test_scanner_detects_sqlite_with_parser_metadata(tmp_path):
    db_path = tmp_path / "source.sqlite"
    sqlite_data = _build_sqlite_database(db_path)
    image_path = tmp_path / "sqlite-carve.img"
    image_path.write_bytes((b"\x00" * 1024) + sqlite_data + b"TRAILING")

    scanner = DiskScanner()
    results = scanner.scan_drive(str(image_path), mode=ScanMode.QUICK, file_types=["sqlite"])

    assert len(results) == 1
    result = results[0]
    assert result.extension == "sqlite"
    assert result.offset == 1024
    assert result.size == len(sqlite_data)
    assert result.metadata["format_validation"]["parser"] == "sqlite"
    assert result.metadata["format_validation"]["status"] == "valid"


def test_signature_catalog_filters_by_extension():
    catalog = SignatureCatalog.from_signatures(FILE_SIGNATURES)
    png_signatures = catalog.filter_extensions(["png"])

    assert len(png_signatures) == 1
    assert png_signatures[0].extension == "png"


def test_fat32_boot_sector_and_deleted_file_scan(tmp_path):
    image_path = tmp_path / "fat32-deleted.img"
    fixture = _build_fat32_deleted_png_image(image_path)

    volume = parse_fat32_boot_sector(image_path.read_bytes()[:512])
    assert volume.bytes_per_sector == 512
    assert volume.sectors_per_cluster == 1
    assert volume.root_cluster == 2

    scanner = DiskScanner()
    results = scanner.scan_drive(str(image_path), mode=ScanMode.DEEP, file_types=["png"])

    assert len(results) == 1
    result = results[0]
    assert result.signature_matched == "fat32:directory"
    assert result.offset == fixture["data_offset"]
    assert result.extension == "png"
    assert result.metadata["filesystem"] == "FAT32"
    assert result.metadata["deleted"] is True
    assert result.metadata["chain_source"] == "contiguous_deleted"
    assert result.metadata["clusters"] == [fixture["deleted_cluster"]]
    assert result.metadata["fat32_cluster_usage"]["all_known_clusters_free"] is True
    assert result.metadata["source_extents"] == [{"offset": fixture["data_offset"], "length": len(PNG_DATA)}]
    assert result.metadata["recoverability"]["components"]["cluster_bitmap"] == 10


def test_carver_recovers_fat32_deleted_file_from_source_extents(tmp_path):
    image_path = tmp_path / "fat32-carve.img"
    fixture = _build_fat32_deleted_png_image(image_path)

    output_dir = tmp_path / "fat32-output"
    carver = FileCarver(output_dir=str(output_dir), read_only=True)
    scan_result = ScanResult(
        offset=fixture["data_offset"],
        size=len(PNG_DATA),
        file_type="PNG Image",
        extension="png",
        confidence=0.9,
        signature_matched="fat32:directory",
        metadata={
            "source_device": str(image_path),
            "source_extents": [
                {"offset": fixture["data_offset"], "length": len(PNG_DATA)},
            ],
        },
    )

    result = carver.carve_file(str(image_path), scan_result, verify=True)

    assert result.success is True
    recovered_path = Path(result.recovered_path)
    assert recovered_path.exists()
    assert recovered_path.read_bytes() == PNG_DATA
    assert result.verification_status in {"verified", "partial"}


def test_exfat_boot_sector_and_deleted_file_scan(tmp_path):
    image_path = tmp_path / "exfat-deleted.img"
    fixture = _build_exfat_deleted_png_image(image_path)

    volume = parse_exfat_boot_sector(image_path.read_bytes()[:512])
    assert volume.bytes_per_sector == 512
    assert volume.sectors_per_cluster == 1
    assert volume.root_directory_cluster == 2

    scanner = DiskScanner()
    results = scanner.scan_drive(str(image_path), mode=ScanMode.DEEP, file_types=["png"])

    assert len(results) == 1
    result = results[0]
    assert result.signature_matched == "exfat:directory"
    assert result.offset == fixture["data_offset"]
    assert result.extension == "png"
    assert result.metadata["filesystem"] == "exFAT"
    assert result.metadata["deleted"] is True
    assert result.metadata["no_fat_chain"] is True
    assert result.metadata["chain_source"] == "nofatchain_contiguous"
    assert result.metadata["clusters"] == [fixture["deleted_cluster"]]
    assert result.metadata["exfat_cluster_usage"]["all_known_clusters_free"] is True
    assert result.metadata["source_extents"] == [{"offset": fixture["data_offset"], "length": len(PNG_DATA)}]
    assert result.metadata["recoverability"]["components"]["cluster_bitmap"] == 10


def test_exfat_nested_deleted_entry_recovers_only_initialized_bytes(tmp_path):
    path = tmp_path / "nested-exfat.img"
    fixture = _build_exfat_deleted_png_image(path)
    image = bytearray(path.read_bytes())
    root = 1024
    slot = root + 32
    original = image[slot:slot + 96]
    struct.pack_into("<Q", original, 32 + 24, len(PNG_DATA) + 32)
    contents = fixture["data_offset"]
    image[contents + len(PNG_DATA):contents + len(PNG_DATA) + 32] = b"X" * 32
    child_cluster = 5
    child_offset = root + (child_cluster - 2) * 512
    image[child_offset:child_offset + len(original)] = original
    folder = bytearray(96)
    folder[0:2] = b"\x85\x02"
    struct.pack_into("<H", folder, 4, 0x10)
    folder[32:36] = b"\xc0\x03\x00\x03"
    struct.pack_into("<Q", folder, 32 + 8, 512)
    struct.pack_into("<I", folder, 32 + 20, child_cluster)
    struct.pack_into("<Q", folder, 32 + 24, 512)
    folder[64] = 0xc1
    folder[66:72] = "sub".encode("utf-16le")
    struct.pack_into("<H", folder, 2, entry_set_checksum(folder))
    image[slot:slot + len(folder)] = folder
    image[root + 512] |= 1 << (child_cluster - 2)
    path.write_bytes(image)

    row, = DiskScanner().scan_drive(str(path), ScanMode.DEEP, ["png"])
    assert row.metadata["original_path"] == "sub/deleted.png"
    assert row.metadata["valid_data_length"] == len(PNG_DATA)
    recovered = FileCarver(str(tmp_path / "out")).carve_file(str(path), row)
    assert recovered.success
    assert Path(recovered.recovered_path).read_bytes() == PNG_DATA + bytes(32)


def test_carver_recovers_exfat_deleted_file_from_source_extents(tmp_path):
    image_path = tmp_path / "exfat-carve.img"
    fixture = _build_exfat_deleted_png_image(image_path)

    output_dir = tmp_path / "exfat-output"
    carver = FileCarver(output_dir=str(output_dir), read_only=True)
    scan_result = ScanResult(
        offset=fixture["data_offset"],
        size=len(PNG_DATA),
        file_type="PNG Image",
        extension="png",
        confidence=0.9,
        signature_matched="exfat:directory",
        metadata={
            "source_device": str(image_path),
            "source_extents": [
                {"offset": fixture["data_offset"], "length": len(PNG_DATA)},
            ],
        },
    )

    result = carver.carve_file(str(image_path), scan_result, verify=True)

    assert result.success is True
    recovered_path = Path(result.recovered_path)
    assert recovered_path.exists()
    assert recovered_path.read_bytes() == PNG_DATA
    assert result.verification_status in {"verified", "partial"}


def test_forensic_imager_creates_image_manifest_and_hash(tmp_path):
    source = tmp_path / "source.bin"
    image_path = tmp_path / "case" / "source.img"
    source_data = b"revivax-image" * 1024
    source.write_bytes(source_data)

    progress_events = []
    manifest = ForensicImager(block_size=1024).create_image(
        str(source),
        image_path,
        progress_callback=lambda current, total, message: progress_events.append((current, total, message)),
    )

    assert image_path.read_bytes() == source_data
    assert manifest.completed is True
    assert manifest.bytes_copied == len(source_data)
    assert manifest.sha256 == hashlib.sha256(source_data).hexdigest()
    assert progress_events

    manifest_path = ForensicImager.manifest_path_for(image_path)
    manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_payload["completed"] is True
    assert manifest_payload["sha256"] == hashlib.sha256(source_data).hexdigest()
    assert manifest_payload["bad_blocks"] == []


def test_api_creates_forensic_image(tmp_path, monkeypatch):
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"),
        logs_dir=str(tmp_path / "test-logs"),
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())

    source = tmp_path / "api-source.bin"
    image_path = tmp_path / "images" / "api-source.img"
    source_data = b"api-image" * 2048
    source.write_bytes(source_data)

    webapp._reset_image_progress()
    with webapp.app.test_client() as client:
        response = client.post(
            "/api/image/create",
            json={
                "source": str(source),
                "image_path": str(image_path),
                "block_size": 1024,
            },
        )

        payload = response.get_json()
        assert response.status_code == 200
        assert payload["success"] is True
        assert _normal_path_text(payload["image_path"]) == _normal_path_text(image_path.resolve())

        def _image_done():
            progress = client.get("/api/image/progress").get_json()["progress"]
            if progress["status"] in ("completed", "error"):
                return progress
            return None

        progress = _wait_for(client, _image_done)

    assert progress["status"] == "completed"
    assert progress["sha256"] == hashlib.sha256(source_data).hexdigest()
    assert image_path.read_bytes() == source_data
    manifest_path = ForensicImager.manifest_path_for(image_path)
    assert manifest_path.exists()


def test_api_scan_recover_and_export_smoke(tmp_path, monkeypatch):
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"),
        logs_dir=str(tmp_path / "test-logs"),
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())

    sample_dir = tmp_path / "samples"
    sample_dir.mkdir()
    (sample_dir / "sample.png").write_bytes(PNG_DATA)
    (sample_dir / "sample.jpg").write_bytes(JPG_DATA)
    (sample_dir / "notes.txt").write_text("arquivo comum", encoding="utf-8")

    export_file = None

    with webapp.app.test_client() as client:
        smart_response = client.get("/api/smart")
        assert smart_response.status_code == 200
        assert smart_response.get_json()["available"] is False

        scan_response = client.post(
            "/api/scan/start",
            json={"drive": str(sample_dir), "mode": "quick"},
        )
        assert scan_response.status_code == 200
        assert scan_response.get_json()["success"] is True
        assert scan_response.get_json()["job_id"]
        assert "no-store" in scan_response.headers["Cache-Control"]

        def _scan_done():
            payload = client.get("/api/scan/progress").get_json()["progress"]
            if payload["status"] in ("completed", "error", "stopped"):
                return payload
            return None

        progress = _wait_for(client, _scan_done)
        assert progress["status"] == "completed"
        assert progress["current"] == progress["total"] == 3
        assert progress["files_found"] == 3

        results_response = client.get("/api/scan/results")
        results_payload = results_response.get_json()
        assert results_response.status_code == 200
        assert "no-store" in results_response.headers["Cache-Control"]
        assert results_payload["total"] == 3
        assert {item["extension"] for item in results_payload["results"]} == {"jpg", "png", "txt"}
        text_entry = next(item for item in results_payload["results"] if item["extension"] == "txt")
        assert text_entry["signature_matched"] == "filesystem:name"

        output_dir = tmp_path / "output"
        output_dir.mkdir()
        recover_response = client.post(
            "/api/recover/start",
            json={"indices": [0, 1, 2], "output_dir": str(output_dir)},
        )
        assert recover_response.status_code == 200
        assert recover_response.get_json()["success"] is True

        def _recovery_done():
            payload = client.get("/api/recover/results").get_json()
            if payload["total"] == 3:
                return payload
            return None

        recovery_payload = _wait_for(client, _recovery_done)
        assert recovery_payload["successful"] == 3
        for item in recovery_payload["results"]:
            assert item["success"] is True
            assert Path(item["recovered_path"]).exists()

        export_response = client.post("/api/export/results", json={"format": "json"})
        export_payload = export_response.get_json()
        assert export_response.status_code == 200
        assert export_payload["success"] is True

        export_file = manager.logs_dir / export_payload["filename"]
        assert export_file.exists()

    if export_file is not None and export_file.exists():
        export_file.unlink()


def test_scan_results_follow_current_job_id(tmp_path, monkeypatch):
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"),
        logs_dir=str(tmp_path / "test-logs"),
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())

    original_scan_drive = manager.scanner.scan_drive

    def delayed_scan_drive(drive_path, mode=ScanMode.QUICK, file_types=None, progress_callback=None, sector_size=512, *, prepared=False):
        time.sleep(0.2)
        return original_scan_drive(drive_path, mode, file_types, progress_callback, sector_size, prepared=prepared)

    monkeypatch.setattr(manager.scanner, "scan_drive", delayed_scan_drive)

    folder_a = tmp_path / "folder-a"
    folder_b = tmp_path / "folder-b"
    folder_a.mkdir()
    folder_b.mkdir()
    (folder_a / "sample.png").write_bytes(PNG_DATA)
    (folder_b / "sample.jpg").write_bytes(JPG_DATA)

    with webapp.app.test_client() as client:
        first_start = client.post("/api/scan/start", json={"drive": str(folder_a), "mode": "quick"})
        first_job_id = first_start.get_json()["job_id"]

        def _first_scan_done():
            payload = client.get("/api/scan/progress").get_json()["progress"]
            if payload["status"] == "completed" and payload["job_id"] == first_job_id:
                return payload
            return None

        _wait_for(client, _first_scan_done)
        first_results = client.get(f"/api/scan/results?job_id={first_job_id}").get_json()
        assert first_results["job_id"] == first_job_id
        assert first_results["total"] == 1
        assert {item["extension"] for item in first_results["results"]} == {"png"}

        second_start = client.post("/api/scan/start", json={"drive": str(folder_b), "mode": "quick"})
        second_job_id = second_start.get_json()["job_id"]
        assert second_job_id != first_job_id

        immediate_results = client.get(f"/api/scan/results?job_id={second_job_id}").get_json()
        assert immediate_results["job_id"] == second_job_id
        assert immediate_results["total"] == 0
        assert immediate_results["results"] == []
        assert immediate_results.get("pending", True) is True

        def _second_scan_done():
            payload = client.get("/api/scan/progress").get_json()["progress"]
            if payload["status"] == "completed" and payload["job_id"] == second_job_id:
                return payload
            return None

        progress = _wait_for(client, _second_scan_done)
        assert progress["job_id"] == second_job_id

        second_results = client.get(f"/api/scan/results?job_id={second_job_id}").get_json()
        assert second_results["job_id"] == second_job_id
        assert second_results["total"] == 1
        assert {item["extension"] for item in second_results["results"]} == {"jpg"}


def test_folder_scan_normalizes_deep_mode_to_quick(tmp_path, monkeypatch):
    monkeypatch.setattr("core.scanner._get_partition_for_path", lambda _path: {"fstype": "FAT32"})
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"),
        logs_dir=str(tmp_path / "test-logs"),
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())

    sample_dir = tmp_path / "folder-scan"
    sample_dir.mkdir()
    (sample_dir / "sample.png").write_bytes(PNG_DATA)

    with webapp.app.test_client() as client:
        scan_response = client.post(
            "/api/scan/start",
            json={"drive": str(sample_dir), "mode": "deep"},
        )

        payload = scan_response.get_json()
        assert payload["success"] is True
        assert payload["requested_mode"] == "deep"
        assert payload["source_kind"] == "folder"
        assert payload["effective_mode"] == "quick"
        assert payload["supports_deep_folder_scan"] is False

        def _scan_done():
            progress = client.get("/api/scan/progress").get_json()["progress"]
            if progress["status"] == "completed" and progress["job_id"] == payload["job_id"]:
                return progress
            return None

        _wait_for(client, _scan_done)

        results_response = client.get(f"/api/scan/results?job_id={payload['job_id']}")
        results_payload = results_response.get_json()
        assert results_payload["job_id"] == payload["job_id"]
        effective_mode = results_payload["scan_context"]["effective_mode"]
        assert results_payload["mode"] == effective_mode
        assert effective_mode == "quick"
        assert results_payload["source_kind"] == "folder"
        assert results_payload["total"] == 1


def test_deep_ntfs_folder_scan_returns_deleted_files_via_mft(tmp_path):
    image_path = tmp_path / "ntfs.img"
    _build_ntfs_image(image_path, mount_cluster_runs=[(20, 1)])

    scanner = DiskScanner()
    png_signature = [sig for sig in FILE_SIGNATURES if sig.extension == "png"]
    scanner._scan_folder_deep_ntfs(
        str(tmp_path / "Target"),
        png_signature,
        context={
            "volume_device": str(image_path),
            "volume_mountpoint": str(tmp_path),
            "filesystem": "NTFS",
            "effective_mode": "deep",
            "strategy": "ntfs_mft",
        },
    )

    assert len(scanner.results) == 1
    result = scanner.results[0]
    assert result.extension == "png"
    assert result.signature_matched == "ntfs:mft"
    assert result.metadata["scan_source"] == "ntfs_mft"
    assert result.metadata["source_device"] == str(image_path)
    assert result.metadata["data_runs"] == [{"lcn": 20, "length_clusters": 1}]


def test_deep_ntfs_volume_image_recovers_resident_files_outside_catalog(tmp_path):
    image_path = tmp_path / "ntfs-volume.img"
    text = b'{"setting": true}\n'
    _build_ntfs_image(image_path)
    with image_path.open("r+b") as image:
        image.seek(512 + 11 * 1024)
        image.write(_build_mft_record(
            11, "settings.json", 10, is_dir=False, in_use=False,
            resident_data=text, real_size=len(text),
        ))
    original = image_path.read_bytes()
    scanner = DiskScanner()
    results = scanner.scan_drive(str(image_path), ScanMode.DEEP)
    assert scanner.get_last_scan_context()["strategy"] == "ntfs_volume_metadata"
    assert [(row.extension, row.size) for row in results] == [("json", len(text))]
    carved = FileCarver(str(tmp_path / "output")).carve_multiple(str(image_path), results)[0]
    assert carved.success
    assert "settings" in Path(carved.recovered_path).name
    assert Path(carved.recovered_path).read_bytes() == text
    assert image_path.read_bytes() == original
    assert scanner.scan_drive(str(image_path), ScanMode.DEEP, ["zip"]) == []


def test_mbr_disk_image_rebases_ntfs_runs_and_fat32_extents(tmp_path):
    ntfs = tmp_path / "ntfs.img"
    _build_ntfs_image(ntfs, mount_cluster_runs=[(40, 1)])
    with ntfs.open("r+b") as image:
        image.seek(40 * 512)
        image.write(PNG_DATA)
    fat = tmp_path / "fat.img"
    _build_fat32_deleted_png_image(fat)
    boot = bytearray(512)
    ntfs_lba, fat_lba = 63, 2048
    for entry, partition_type, lba, data in (
        (446, 0x07, ntfs_lba, ntfs.read_bytes()),
        (462, 0x0c, fat_lba, fat.read_bytes()),
    ):
        boot[entry + 4] = partition_type
        struct.pack_into("<II", boot, entry + 8, lba, len(data) // 512)
    boot[510:512] = b"\x55\xaa"
    source = tmp_path / "disk.img"
    image = bytearray(fat_lba * 512 + fat.stat().st_size)
    image[:512] = boot
    image[ntfs_lba * 512:ntfs_lba * 512 + ntfs.stat().st_size] = ntfs.read_bytes()
    image[fat_lba * 512:] = fat.read_bytes()
    source.write_bytes(image)

    scanner = DiskScanner()
    rows = scanner.scan_drive(str(source), ScanMode.DEEP, ["png"])
    assert [part["filesystem"] for part in scanner.get_last_scan_context()["partitions"]] == ["NTFS", "FAT32"]
    assert [row.metadata["partition_offset"] for row in rows] == [ntfs_lba * 512, fat_lba * 512]
    assert rows[0].offset == (ntfs_lba + 40) * 512
    recovered = FileCarver(str(tmp_path / "out")).carve_multiple(str(source), rows)
    assert len(recovered) == 2
    assert all(row.success and Path(row.recovered_path).read_bytes() == PNG_DATA for row in recovered)
    assert source.read_bytes() == image


def test_fat32_recovers_from_a_valid_mirror_when_the_first_copy_is_damaged(tmp_path):
    volume = tmp_path / "mirrored-fat.img"
    fixture = _build_fat32_deleted_png_image(volume)
    original = volume.read_bytes()
    boot = bytearray(original[:512])
    boot[16] = 2
    struct.pack_into("<I", boot, 32, len(original) // 512 + 1)
    volume.write_bytes(boot + bytes(512) + original[512:])
    row, = DiskScanner().scan_drive(str(volume), ScanMode.DEEP, ["png"])
    assert row.metadata["fat_copy"] == 1
    assert row.offset == fixture["data_offset"] + 512
    recovered = FileCarver(str(tmp_path / "out")).carve_file(str(volume), row)
    assert recovered.success
    assert Path(recovered.recovered_path).read_bytes() == PNG_DATA


def test_ntfs_carver_never_copies_uninitialized_on_disk_bytes(tmp_path):
    path = tmp_path / "ntfs-source.img"
    path.write_bytes(bytes(512) + b"body" + b"X" * 508)
    row = ScanResult(
        offset=512, size=12, file_type="Text", extension="txt",
        confidence=0.9, signature_matched="ntfs:mft",
        metadata={
            "source_device": str(path), "cluster_size": 512, "ntfs_sizes": {"initialized": 4},
            "data_runs": [{"lcn": 1, "length_clusters": 1}],
        },
    )
    output = FileCarver(str(tmp_path / "out")).carve_file(str(path), row)
    assert output.success
    assert Path(output.recovered_path).read_bytes() == b"body" + bytes(8)


def test_gpt_4k_discovers_partition_using_crc_valid_backup(tmp_path):
    sector, sectors = 4096, 20
    disk = bytearray(sector * sectors)
    disk[450] = 0xEE
    struct.pack_into("<II", disk, 454, 1, sectors - 1)
    disk[510:512] = b"\x55\xaa"
    entries = bytearray(128)
    entries[0] = 1
    struct.pack_into("<QQ", entries, 32, 4, 7)
    for lba, other, table in ((1, 19, 2), (19, 1, 18)):
        beginning = lba * sector
        disk[beginning:beginning + 8] = b"EFI PART"
        struct.pack_into("<III", disk, beginning + 8, 0x10000, 92, 0)
        struct.pack_into("<QQQQ", disk, beginning + 24, lba, other, 3, 17)
        struct.pack_into("<QIII", disk, beginning + 72, table, 1, 128, zlib.crc32(entries))
        struct.pack_into("<I", disk, beginning + 16, zlib.crc32(disk[beginning:beginning + 92]))
        disk[table * sector:table * sector + len(entries)] = entries
    disk[sector + 16] ^= 1
    disk[4 * sector:4 * sector + len(VALID_PNG_DATA)] = VALID_PNG_DATA
    source = tmp_path / "gpt.img"
    source.write_bytes(disk)
    partitions, alignment = read_partition_table(BytesMediaReader(disk))
    assert alignment == sector
    assert [(p.offset, p.size, p.scheme) for p in partitions] == [(4 * sector, 4 * sector, "GPT")]
    row, = DiskScanner().scan_drive(str(source), ScanMode.DEEP, ["png"])
    assert row.offset == 4 * sector
    assert row.metadata["partition_scheme"] == "GPT"


def test_cancelled_image_keeps_verified_checkpoint_and_resumes(tmp_path):
    source = tmp_path / "sample.img"
    data = b"abcde" * 2048
    source.write_bytes(data)
    destination = tmp_path / "copy.img"
    control = ImageControl()
    imager = ForensicImager(block_size=1024)

    def stop_after_first(*_args):
        control.pause()
        control.stop()

    partial = imager.create_image(str(source), destination, control=control, progress_callback=stop_after_first)
    assert not partial.completed
    assert partial.bytes_copied == 1024
    assert partial.prefix_sha256 == hashlib.sha256(data[:1024]).hexdigest()
    finished = imager.create_image(str(source), destination)
    assert finished.completed and finished.resumed
    assert destination.read_bytes() == data and source.read_bytes() == data


def test_deep_ntfs_folder_scan_scores_cluster_bitmap_evidence(tmp_path):
    image_path = tmp_path / "ntfs-bitmap.img"
    allocated_lcns = [lcn for lcn in range(32) if lcn != 20]
    _build_ntfs_image(
        image_path,
        mount_cluster_runs=[(20, 1)],
        bitmap_data=_build_cluster_bitmap(allocated_lcns),
    )

    scanner = DiskScanner()
    png_signature = [sig for sig in FILE_SIGNATURES if sig.extension == "png"]
    scanner._scan_folder_deep_ntfs(
        str(tmp_path / "Target"),
        png_signature,
        context={
            "volume_device": str(image_path),
            "volume_mountpoint": str(tmp_path),
            "filesystem": "NTFS",
            "effective_mode": "deep",
            "strategy": "ntfs_mft",
        },
    )

    assert len(scanner.results) == 1
    usage = scanner.results[0].metadata["ntfs_cluster_usage"]
    recoverability = scanner.results[0].metadata["recoverability"]
    assert usage["bitmap_available"] is True
    assert usage["free_clusters"] == 1
    assert usage["allocated_clusters"] == 0
    assert usage["all_known_clusters_free"] is True
    assert recoverability["components"]["cluster_bitmap"] == 10
    assert "Clusters ainda aparecem livres no bitmap" in recoverability["reasons"]


def test_deep_ntfs_folder_scan_merges_attribute_list_data_streams(tmp_path):
    image_path = tmp_path / "ntfs-attribute-list.img"
    image_size = 64 * 1024
    image = bytearray(image_size)
    image[3:11] = b"NTFS    "
    struct.pack_into("<H", image, 11, 512)
    image[13] = 1
    struct.pack_into("<Q", image, 48, 1)
    struct.pack_into("<b", image, 64, -10)
    struct.pack_into("<b", image, 68, 1)

    mft_offset = 512
    image[mft_offset + (5 * 1024):mft_offset + (6 * 1024)] = _build_mft_record(5, "", 5, is_dir=True, in_use=True)
    image[mft_offset + (10 * 1024):mft_offset + (11 * 1024)] = _build_mft_record(10, "Target", 5, is_dir=True, in_use=True)
    image[mft_offset + (11 * 1024):mft_offset + (12 * 1024)] = _build_mft_record(
        11,
        "deleted.png",
        10,
        is_dir=False,
        in_use=False,
        data_streams=[
            {"name": "", "data_runs": [(20, 1)], "real_size": len(PNG_DATA) + 512},
        ],
        attribute_list_entries=[
            {"attr_type": 0x80, "record_reference": 12, "lowest_vcn": 1},
        ],
        real_size=len(PNG_DATA) + 512,
    )
    image[mft_offset + (12 * 1024):mft_offset + (13 * 1024)] = _build_mft_record(
        12,
        "",
        5,
        is_dir=False,
        in_use=False,
        data_streams=[
            {"name": "", "data_runs": [(21, 1)], "real_size": len(PNG_DATA) + 512},
        ],
        real_size=len(PNG_DATA) + 512,
        include_filename=False,
    )
    image_path.write_bytes(image)

    scanner = DiskScanner()
    png_signature = [sig for sig in FILE_SIGNATURES if sig.extension == "png"]
    scanner._scan_folder_deep_ntfs(
        str(tmp_path / "Target"),
        png_signature,
        context={
            "volume_device": str(image_path),
            "volume_mountpoint": str(tmp_path),
            "filesystem": "NTFS",
            "effective_mode": "deep",
            "strategy": "ntfs_mft",
        },
    )

    assert len(scanner.results) == 1
    result = scanner.results[0]
    assert result.is_fragmented is True
    assert result.metadata["attribute_list_entries"] == 1
    assert result.metadata["stream_source_records"] == [11, 12]
    assert result.metadata["data_runs"] == [
        {"lcn": 20, "length_clusters": 1},
        {"lcn": 21, "length_clusters": 1},
    ]
    assert len(result.metadata["extents"]) == 2


def test_ntfs_usn_parser_reads_delete_event():
    journal = _build_usn_v2_record(
        file_reference=11,
        parent_reference=10,
        name="deleted.png",
        reason=0x00000200 | 0x80000000,
        usn=42,
    )

    events = parse_usn_journal(journal)

    assert len(events) == 1
    assert events[0].file_reference == 11
    assert events[0].parent_reference == 10
    assert events[0].name == "deleted.png"
    assert "FILE_DELETE" in events[0].reason_flags
    assert "CLOSE" in events[0].reason_flags


def test_deep_ntfs_folder_scan_adds_usn_journal_metadata(tmp_path):
    image_path = tmp_path / "ntfs-usn.img"
    image_size = 64 * 1024
    image = bytearray(image_size)
    image[3:11] = b"NTFS    "
    struct.pack_into("<H", image, 11, 512)
    image[13] = 1
    struct.pack_into("<Q", image, 48, 1)
    struct.pack_into("<b", image, 64, -10)
    struct.pack_into("<b", image, 68, 1)

    journal = _build_usn_v2_record(
        file_reference=11,
        parent_reference=10,
        name="deleted.png",
        reason=0x00000200 | 0x00001000 | 0x80000000,
        usn=100,
    )

    mft_offset = 512
    image[mft_offset + (5 * 1024):mft_offset + (6 * 1024)] = _build_mft_record(5, "", 5, is_dir=True, in_use=True)
    image[mft_offset + (7 * 1024):mft_offset + (8 * 1024)] = _build_mft_record(7, "$Extend", 5, is_dir=True, in_use=True)
    image[mft_offset + (8 * 1024):mft_offset + (9 * 1024)] = _build_mft_record(
        8,
        "$UsnJrnl",
        7,
        is_dir=False,
        in_use=True,
        data_streams=[
            {"name": "$J", "resident_data": journal},
        ],
        real_size=len(journal),
    )
    image[mft_offset + (10 * 1024):mft_offset + (11 * 1024)] = _build_mft_record(10, "Target", 5, is_dir=True, in_use=True)
    image[mft_offset + (11 * 1024):mft_offset + (12 * 1024)] = _build_mft_record(
        11,
        "deleted.png",
        10,
        is_dir=False,
        in_use=False,
        data_runs=[(20, 1)],
        real_size=len(PNG_DATA),
    )
    image_path.write_bytes(image)

    scanner = DiskScanner()
    png_signature = [sig for sig in FILE_SIGNATURES if sig.extension == "png"]
    scanner._scan_folder_deep_ntfs(
        str(tmp_path / "Target"),
        png_signature,
        context={
            "volume_device": str(image_path),
            "volume_mountpoint": str(tmp_path),
            "filesystem": "NTFS",
            "effective_mode": "deep",
            "strategy": "ntfs_mft",
        },
    )

    assert len(scanner.results) == 1
    usn = scanner.results[0].metadata["usn_journal"]
    assert usn["event_count"] == 1
    assert usn["has_delete_event"] is True
    assert usn["has_rename_event"] is True
    assert usn["events"][0]["name"] == "deleted.png"
    assert usn["events"][0]["usn"] == 100


def test_ntfs_parser_reads_standard_info_and_alternate_data_streams():
    record_raw = _build_mft_record(
        42,
        "carrier.bin",
        5,
        in_use=False,
        data_streams=[
            {"name": "", "resident_data": b"plain-default"},
            {"name": "hidden.png", "resident_data": PNG_DATA, "attr_flags": 0x8000},
        ],
        include_standard_info=True,
        real_size=len(PNG_DATA),
    )
    boot = bytearray(512)
    boot[3:11] = b"NTFS    "
    struct.pack_into("<H", boot, 11, 512)
    boot[13] = 1
    struct.pack_into("<Q", boot, 48, 1)
    struct.pack_into("<b", boot, 64, -10)
    struct.pack_into("<b", boot, 68, 1)
    volume = parse_boot_sector(bytes(boot))

    record = parse_file_record(record_raw, volume, 42)

    assert record.name == "carrier.bin"
    assert record.standard_information is not None
    assert record.standard_information.file_attributes == 0x20
    assert len(record.data_streams) == 2
    default_stream = next(stream for stream in record.data_streams if stream.name == "")
    ads_stream = next(stream for stream in record.data_streams if stream.name == "hidden.png")
    assert default_stream.resident_data == b"plain-default"
    assert ads_stream.resident_data == PNG_DATA
    assert ads_stream.is_sparse is True
    assert record.resident_data == b"plain-default"


def test_deep_ntfs_folder_scan_returns_ads_streams(tmp_path):
    image_path = tmp_path / "ntfs-ads.img"
    image_size = 64 * 1024
    image = bytearray(image_size)
    image[3:11] = b"NTFS    "
    struct.pack_into("<H", image, 11, 512)
    image[13] = 1
    struct.pack_into("<Q", image, 48, 1)
    struct.pack_into("<b", image, 64, -10)
    struct.pack_into("<b", image, 68, 1)

    mft_offset = 512
    image[mft_offset + (5 * 1024):mft_offset + (6 * 1024)] = _build_mft_record(5, "", 5, is_dir=True, in_use=True)
    image[mft_offset + (10 * 1024):mft_offset + (11 * 1024)] = _build_mft_record(10, "Target", 5, is_dir=True, in_use=True)
    image[mft_offset + (11 * 1024):mft_offset + (12 * 1024)] = _build_mft_record(
        11,
        "carrier.bin",
        10,
        is_dir=False,
        in_use=False,
        data_streams=[
            {"name": "", "resident_data": b"plain-default"},
            {"name": "hidden.png", "resident_data": PNG_DATA, "attr_flags": 0x8000},
        ],
        include_standard_info=True,
        real_size=len(PNG_DATA),
    )
    image_path.write_bytes(image)

    scanner = DiskScanner()
    png_signature = [sig for sig in FILE_SIGNATURES if sig.extension == "png"]
    scanner._scan_folder_deep_ntfs(
        str(tmp_path / "Target"),
        png_signature,
        context={
            "volume_device": str(image_path),
            "volume_mountpoint": str(tmp_path),
            "filesystem": "NTFS",
            "effective_mode": "deep",
            "strategy": "ntfs_mft",
        },
    )

    assert len(scanner.results) == 1
    result = scanner.results[0]
    assert result.extension == "png"
    assert result.metadata["is_ads"] is True
    assert result.metadata["stream_name"] == "hidden.png"
    assert result.metadata["original_path"].endswith("carrier.bin:hidden.png")
    assert result.metadata["ntfs_flags"]["sparse"] is True
    assert result.metadata["standard_information"]["file_attributes"] == 0x20
    assert result.metadata["resident_data_b64"] == base64.b64encode(PNG_DATA).decode("ascii")


def test_carver_recovers_ntfs_resident_data(tmp_path):
    output_dir = tmp_path / "resident-output"
    carver = FileCarver(output_dir=str(output_dir), read_only=True)
    result = carver.carve_file(
        "ignored",
        ScanResult(
            offset=0,
            size=len(PNG_DATA),
            file_type="PNG Image",
            extension="png",
            confidence=0.95,
            signature_matched="ntfs:mft",
            metadata={"resident_data_b64": base64.b64encode(PNG_DATA).decode("ascii")},
        ),
        verify=False,
    )

    assert result.success is True
    recovered_path = Path(result.recovered_path)
    assert recovered_path.exists()
    assert recovered_path.read_bytes() == PNG_DATA


def test_carver_recovers_ntfs_data_runs_from_image(tmp_path):
    image_path = tmp_path / "cluster-image.bin"
    cluster_size = 512
    first_chunk = b"A" * cluster_size
    second_chunk = b"B" * 188 + b"\x00" * (cluster_size - 188)
    image = bytearray(cluster_size * 10)
    image[4 * cluster_size:5 * cluster_size] = first_chunk
    image[8 * cluster_size:9 * cluster_size] = second_chunk
    image_path.write_bytes(image)

    output_dir = tmp_path / "runs-output"
    carver = FileCarver(output_dir=str(output_dir), read_only=True)
    scan_result = ScanResult(
        offset=4 * cluster_size,
        size=cluster_size + 188,
        file_type="PNG Image",
        extension="png",
        confidence=0.9,
        signature_matched="ntfs:mft",
        metadata={
            "source_device": str(image_path),
            "cluster_size": cluster_size,
            "data_runs": [
                {"lcn": 4, "length_clusters": 1},
                {"lcn": 8, "length_clusters": 1},
            ],
        },
    )

    result = carver.carve_file(str(image_path), scan_result, verify=False)
    assert result.success is True
    recovered_path = Path(result.recovered_path)
    assert recovered_path.exists()
    recovered = recovered_path.read_bytes()
    assert recovered == first_chunk + (b"B" * 188)


def test_progress_callback_parses_multilingual_messages(tmp_path, monkeypatch):
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"), logs_dir=str(tmp_path / "logs"),
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    webapp._reset_progress()

    webapp.progress_callback(
        3,
        10,
        "Scan progress: 7 found • Images: 2 • Videos: 1 • Audio: 1 • Documents: 2 • Archives: 1",
    )

    progress = webapp.app.test_client().get("/api/scan/progress").get_json()["progress"]
    assert progress["current"] == 3
    assert progress["total"] == 10
    assert progress["files_found"] == 7
    assert progress["file_counts"]["image"] == 2
    assert progress["file_counts"]["video"] == 1
    assert progress["file_counts"]["audio"] == 1
    assert progress["file_counts"]["document"] == 2
    assert progress["file_counts"]["archive"] == 1


def test_progress_stream_closes_for_paused_status():
    webapp._reset_progress()
    with webapp._progress_lock:
        webapp.scan_progress["status"] = "paused"
        webapp.scan_progress["message"] = "Scan paused"

    with webapp.app.test_client() as client:
        response = client.get("/api/scan/progress/stream")
        payload = response.data.decode("utf-8")

    assert response.status_code == 200
    assert "data:" in payload
    assert '"status": "paused"' in payload
    assert payload.count("data:") == 1


def test_folder_carve_releases_output_file_handle(tmp_path):
    source_dir = tmp_path / "source"
    output_dir = tmp_path / "output"
    source_dir.mkdir()
    source_file = source_dir / "sample.png"
    source_file.write_bytes(PNG_DATA)

    carver = FileCarver(output_dir=str(output_dir), read_only=True)
    result = carver.carve_file(
        str(tmp_path / "dummy.img"),
        ScanResult(
            offset=0,
            size=len(PNG_DATA),
            file_type="PNG Image",
            extension="png",
            confidence=0.9,
            signature_matched="89504e47",
            metadata={"original_path": str(source_file)},
        ),
    )

    recovered_path = Path(result.recovered_path)
    assert result.success is True
    assert recovered_path.exists()

    recovered_path.unlink()
    assert not recovered_path.exists()


def test_recovery_manager_resolves_relative_paths_from_project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery_module, "PROJECT_ROOT", tmp_path)

    manager = recovery_module.RecoveryManager(output_dir="relative-output", logs_dir="relative-logs")

    assert manager.output_dir == (tmp_path / "relative-output").resolve()
    assert manager.logs_dir == (tmp_path / "relative-logs").resolve()
    assert manager.output_dir.exists()
    assert manager.logs_dir.exists()


def test_recovery_rejects_restricted_windows_output_dir(tmp_path, monkeypatch):
    if os.name != "nt":
        return

    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"),
        logs_dir=str(tmp_path / "test-logs"),
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())

    protected_root = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(protected_root))
    sample_dir = tmp_path / "samples"
    sample_dir.mkdir()
    (sample_dir / "sample.png").write_bytes(PNG_DATA)

    with webapp.app.test_client() as client:
        client.post("/api/scan/start", json={"drive": str(sample_dir), "mode": "quick"})

        def _scan_done():
            payload = client.get("/api/scan/progress").get_json()["progress"]
            if payload["status"] == "completed":
                return payload
            return None

        _wait_for(client, _scan_done)

        blocked_output = protected_root / "Microsoft" / "RevivaX"
        response = client.post(
            "/api/recover/start",
            json={"indices": [0], "output_dir": str(blocked_output)},
        )

    assert response.status_code == 403
    assert response.get_json()["success"] is False


def test_browse_folder_passes_title_via_environment(monkeypatch):
    if os.name != "nt":
        return

    captured = {}

    def fake_check_output(cmd, encoding, timeout, env, creationflags):
        captured["cmd"] = cmd
        captured["env"] = env
        assert creationflags == subprocess.CREATE_NO_WINDOW
        return ""

    import subprocess

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)

    with webapp.app.test_client() as client:
        response = client.post("/api/browse-folder")

    assert response.status_code == 200
    assert response.get_json()["cancelled"] is True
    assert captured["env"]["REVIVAX_BROWSE_TITLE"]
    assert "REVIVAX_BROWSE_TITLE" in captured["env"]
    assert captured["cmd"][-1] == "--choose-folder"
    assert captured["env"]["PYTHONIOENCODING"] == "utf-8"


def test_packaged_folder_picker_returns_unicode_path(monkeypatch, tmp_path):
    if os.name != "nt":
        pytest.skip("Windows folder picker")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    selected = str(tmp_path / "Recuperação")

    def run_picker(command, *, check, timeout, env):
        assert command[1:3] == ["--choose-folder", "--folder-result"]
        assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
        assert env["REVIVAX_BROWSE_TITLE"]
        Path(command[3]).write_text(selected, encoding="utf-8")

    monkeypatch.setattr(webapp.sp, "run", run_picker)
    with webapp.app.test_client() as client:
        response = client.post("/api/browse-folder")

    assert response.get_json() == {"success": True, "path": selected}
    assert response.status_code == 200


@pytest.mark.parametrize("logger_name", ["", "core.recovery"])
def test_delete_open_log_allows_new_entries(tmp_path, logger_name):
    path = tmp_path / "revivax.log"
    root = logging.getLogger(logger_name)
    handler = logging.FileHandler(path, encoding="utf-8", delay=True)
    root.addHandler(handler)
    try:
        root.warning("Before deletion")
        webapp._remove_log_file(path)
        assert not path.exists()
        root.warning("After deletion")
        assert path.read_text(encoding="utf-8") == "After deletion\n"
    finally:
        root.removeHandler(handler)
        handler.close()


def test_security_headers_are_present():
    with webapp.app.test_client() as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "Content-Security-Policy" in response.headers
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"


def test_cors_allows_only_local_origins():
    with webapp.app.test_client() as client:
        allowed = client.get("/api/file-types", headers={"Origin": "http://127.0.0.1:5000"})
        denied_local = client.get("/api/file-types", headers={"Origin": "http://127.0.0.1:9999"})
        denied = client.get("/api/file-types", headers={"Origin": "http://evil.example"})

    assert allowed.headers.get("Access-Control-Allow-Origin") == "http://127.0.0.1:5000"
    assert denied_local.headers.get("Access-Control-Allow-Origin") is None
    assert denied.headers.get("Access-Control-Allow-Origin") is None


def test_scan_start_rejects_relative_target(tmp_path, monkeypatch):
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"),
        logs_dir=str(tmp_path / "test-logs"),
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())

    with webapp.app.test_client() as client:
        response = client.post("/api/scan/start", json={"drive": "relative-folder", "mode": "quick"})

    payload = response.get_json()
    assert response.status_code == 400
    assert payload["success"] is False


def test_log_delete_rejects_path_traversal(tmp_path, monkeypatch):
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"),
        logs_dir=str(tmp_path / "test-logs"),
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())

    with webapp.app.test_client() as client:
        response = client.post("/api/logs/delete", json={"filename": "..\\secrets.txt"})

    payload = response.get_json()
    assert response.status_code == 400
    assert payload["success"] is False


def test_log_pagination_reads_older_files_and_keeps_complete_entries(tmp_path, monkeypatch):
    log_dir = tmp_path / 'logs'
    log_dir.mkdir()
    manager = recovery_module.RecoveryManager(output_dir=str(tmp_path / 'out'), logs_dir=str(log_dir))
    monkeypatch.setattr(webapp, 'recovery_manager', manager)
    monkeypatch.setattr(webapp, 'smart_monitor', _UnavailableSmartMonitor())
    long_line = 'revisão' * 12000
    for name in ('a', 'b', 'c', 'd', 'e'):
        (log_dir / f'{name}.log').write_text(name, encoding='utf-8')
    lines = [long_line, *(f'evento {index}' for index in range(54))]
    (log_dir / 'f.log').write_bytes(('\r\n'.join(lines) + '\r\n').encode('utf-8-sig'))

    with webapp.app.test_client() as client:
        first = client.get('/api/logs?page=1').get_json()
        assert first['page'] == 1
        assert first['total'] == 60
        assert first['logs'] == [{'filename': 'f.log', 'lines': lines[5:][::-1]}]

        second = client.get('/api/logs?page=2').get_json()
        assert second['logs'][0] == {'filename': 'f.log', 'lines': lines[:5][::-1]}
        assert second['logs'][-1] == {'filename': 'a.log', 'lines': ['a']}
        assert client.get('/api/logs?page=20').get_json() == second
        assert 'content' in client.get('/api/logs').get_json()['logs'][0]


def test_logs_attach_and_reveal_only_existing_managed_reports(tmp_path, monkeypatch):
    log_dir = tmp_path / 'logs'
    manager = recovery_module.RecoveryManager(output_dir=str(tmp_path / 'out'), logs_dir=str(log_dir))
    monkeypatch.setattr(webapp, 'recovery_manager', manager)
    monkeypatch.setattr(webapp, 'smart_monitor', _UnavailableSmartMonitor())
    launches = []
    monkeypatch.setattr(webapp.sp, 'Popen', lambda argv, **kwargs: launches.append(argv))
    report = log_dir / 'job_20261230_123456_123456.json'
    report.write_text('{}', encoding='utf-8')
    outside = tmp_path / report.name
    outside.write_text('{}', encoding='utf-8')
    prefix = '2026-12-30 12:34:56,000 - core.recovery - INFO - Relatório salvo: '
    (log_dir / 'zz.log').write_text(f'{prefix}{outside}\n{prefix}{report}\n', encoding='utf-8')

    with webapp.app.test_client() as client:
        entry = client.get('/api/logs?page=1').get_json()['logs'][0]
        assert entry['reports'] == {'0': {'filename': report.name, 'path': str(report), 'folder': str(log_dir)}}
        assert client.post('/api/logs/reveal', json={'filename': report.name}).status_code == 200
        assert len(launches) == 1
        assert launches[0][-1] in (str(report), str(log_dir))
        assert client.post('/api/logs/reveal', json={'filename': str(outside)}).status_code == 400
        report.unlink()
        assert client.post('/api/logs/reveal', json={'filename': report.name}).status_code == 404
        report.mkdir()
        assert client.post('/api/logs/reveal', json={'filename': report.name}).status_code == 404
        assert len(launches) == 1


def test_smartctl_download_integrity_uses_digest(tmp_path):
    installer = tmp_path / "smartctl-installer.exe"
    installer.write_bytes(b"revivax-smartctl")
    expected = hashlib.sha256(installer.read_bytes()).hexdigest()

    assert verify_sha256(installer, expected) is True
    assert verify_sha256(installer, "deadbeef") is False


def test_smartctl_prefers_bundled_binary(tmp_path, monkeypatch):
    bundled = tmp_path / "smartctl.exe"
    bundled.write_bytes(b"binary")
    monkeypatch.setattr(smartctl_setup, "SMARTCTL_BUNDLED", bundled)
    monkeypatch.setattr(smartctl_setup, "SMARTCTL_LOCAL", tmp_path / "missing-smartctl.exe")
    monkeypatch.setattr(smartctl_setup, "_is_executable", lambda path: path == str(bundled))

    assert smartctl_setup.ensure_smartctl() == str(bundled)


def test_index_uses_local_vendor_assets():
    index_html = (Path(__file__).resolve().parents[1] / "web" / "templates" / "index.html").read_text(encoding="utf-8")

    assert "vendor/tailwindcss/tailwindcdn.js" in index_html
    assert "vendor/fontawesome/css/all.min.css" in index_html
    assert "cdn.tailwindcss.com" not in index_html
    assert "cdnjs.cloudflare.com/ajax/libs/font-awesome" not in index_html
    assert "fonts.googleapis.com" not in index_html


def test_static_vendor_assets_are_served():
    with webapp.app.test_client() as client:
        tailwind = client.get("/static/vendor/tailwindcss/tailwindcdn.js")
        fontawesome = client.get("/static/vendor/fontawesome/css/all.min.css")
        icon = client.get("/static/images/revivax-icon.svg")

    assert tailwind.status_code == 200
    assert fontawesome.status_code == 200
    assert icon.status_code == 200


@pytest.mark.parametrize("mode", [ScanMode.QUICK, ScanMode.DEEP])
def test_signature_crosses_chunk_boundary_without_duplicates(tmp_path, monkeypatch, mode):
    scanner_module = importlib.import_module("core.scanner")
    monkeypatch.setattr(scanner_module, "DEEP_SCAN_CHUNK_SIZE", 512)
    boundary = 512 if mode is ScanMode.DEEP else 16 * 1024 * 1024
    offset = boundary - 3
    image = tmp_path / "boundary.img"
    with image.open("wb") as target:
        target.seek(offset)
        target.write(VALID_PNG_DATA)

    results = DiskScanner().scan_drive(str(image), mode=mode, file_types=["png"])
    assert [(result.offset, result.size) for result in results] == [(offset, len(VALID_PNG_DATA))]


def test_imaging_rejects_existing_outputs_and_reads_past_bad_block(tmp_path, monkeypatch):
    class UnreliableSource(io.BytesIO):
        def read(self, size=-1):
            if self.tell() == 4:
                raise OSError("unreadable block")
            return super().read(size)

    imager = ForensicImager(block_size=4)
    monkeypatch.setattr(imager, "_open_source", lambda source: (UnreliableSource(b"AAAABBBBCCCC"), 12))
    image = tmp_path / "image.img"
    result = imager.create_image("synthetic-source", image)
    expected = b"AAAA" + bytes(4) + b"CCCC"
    assert result.completed
    assert result.sha256 == hashlib.sha256(expected).hexdigest()
    assert [(block.offset, block.length) for block in result.bad_blocks] == [(4, 4)]
    with pytest.raises(FileExistsError):
        imager.create_image("synthetic-source", image)
    assert image.read_bytes() == expected


def test_scan_stop_preserves_state_during_worker_shutdown(tmp_path, monkeypatch):
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"), logs_dir=str(tmp_path / "test-logs")
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())
    source = tmp_path / "source"
    source.mkdir()
    (source / 'detected.txt').write_text('Recovered before cancellation', encoding='utf-8')
    (source / 'extra.txt').write_text('Another file', encoding='utf-8')
    started = threading.Event()
    finish = threading.Event()
    checkpoint = manager.scanner._check_pause

    def delayed_checkpoint():
        if len(manager.scanner.results) == 1:
            started.set()
            assert finish.wait(5)
        checkpoint()

    monkeypatch.setattr(manager.scanner, '_check_pause', delayed_checkpoint)
    with webapp.app.test_client() as client:
        try:
            start = client.post('/api/scan/start', json={'drive': str(source)})
            assert start.status_code == 200
            job_id = start.get_json()['job_id']
            assert started.wait(5)
            assert client.post('/api/scan/pause').get_json()['progress']['status'] == 'paused'
            assert client.post('/api/scan/resume').get_json()['progress']['status'] == 'scanning'
            assert client.post('/api/scan/pause').get_json()['progress']['status'] == 'paused'
            assert client.post('/api/scan/stop').get_json()['progress']['status'] == 'stopping'
            assert client.post("/api/scan/reset").status_code == 409
            assert client.post("/api/scan/start", json={"drive": str(source)}).status_code == 409
        finally:
            finish.set()
            if webapp._operation_worker:
                webapp._operation_worker.join(5)

        progress = client.get('/api/scan/progress').get_json()['progress']
        assert progress['status'] == 'stopped'
        assert progress['files_found'] == 1
        assert manager.get_current_job().status == recovery_module.RecoveryStatus.CANCELLED
        results = client.get(f'/api/scan/results?job_id={job_id}').get_json()
        assert results['status'] == 'cancelled'
        assert results['total'] == 1
        assert len(results['results']) == 1
        assert client.post("/api/scan/reset").status_code == 200


def test_recovery_uses_result_index_and_keeps_state_on_destination_error(tmp_path, monkeypatch):
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "recovered"), logs_dir=str(tmp_path / "test-logs")
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    source = tmp_path / "source"
    source.mkdir()
    job = manager.create_job(str(source), ScanMode.QUICK)
    job.status = recovery_module.RecoveryStatus.COMPLETED
    for index, (name, data, score) in enumerate([
        ("sample.jpg", JPG_DATA, 0.4), ("selected.png", VALID_PNG_DATA, 0.9)
    ]):
        path = source / name
        path.write_bytes(data)
        job.scan_results.append(ScanResult(
            index, len(data), path.suffix[1:].upper(), path.suffix[1:], score, "",
            metadata={"original_path": str(path)},
        ))

    with webapp.app.test_client() as client:
        top = client.get("/api/scan/results").get_json()["results"][0]
        assert top["index"] == 1
        request = {"job_id": job.id, "indices": [top["index"]]}
        assert client.post("/api/recover/start", json={**request, "output_dir": str(source / "nested")}).status_code == 400
        assert job.status == recovery_module.RecoveryStatus.COMPLETED
        assert client.post("/api/recover/start", json={**request, "indices": [-1]}).status_code == 400
        output = tmp_path / "new" / "destination"
        assert client.post("/api/recover/start", json={**request, "output_dir": str(output)}).status_code == 200
        webapp._operation_worker.join(5)
        result = client.get("/api/recover/results").get_json()
        assert result["successful"] == 1
        assert Path(result["results"][0]["recovered_path"]).read_bytes() == VALID_PNG_DATA


def test_api_mutations_require_local_browser_origin():
    with webapp.app.test_client() as client:
        response = client.post("/api/scan/reset", json={}, headers={"Origin": "https://example.com"})
        assert response.status_code == 403
        assert client.get("/", headers={"Host": "example.com"}).status_code == 400


@pytest.mark.skipif(os.name != 'nt', reason='Windows volume policy')
def test_local_path_uses_resolved_location_for_destination_policy(tmp_path, monkeypatch):
    protected = tmp_path / 'system'
    protected.mkdir()
    alias = tmp_path / 'alias'
    actual = protected / 'output'
    monkeypatch.setenv('WINDIR', str(protected))
    realpath = webapp.os.path.realpath

    def resolve(path, *args, **kwargs):
        if Path(path) == alias:
            return str(actual)
        return realpath(path, *args, **kwargs)

    monkeypatch.setattr(webapp.os.path, 'realpath', resolve)
    validated = Path(webapp._normalize_local_path(str(alias)))
    assert validated == actual
    assert webapp._is_restricted_output_dir(validated)


@pytest.mark.skipif(os.name != 'nt', reason='Windows volume policy')
def test_imaging_accepts_a_validated_volume_letter(tmp_path, monkeypatch):
    target_drive = tmp_path.drive
    raw_source = 'Z:' if target_drive != 'Z:' else 'Y:'
    monkeypatch.setattr(webapp, '_windows_local_roots', lambda: (raw_source + '\\', target_drive + '\\'))
    started = []
    monkeypatch.setattr(webapp, 'image_progress', dict(webapp.image_progress))
    monkeypatch.setattr(webapp, '_start_operation', lambda name, worker: started.append(name))
    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / 'recovered'), logs_dir=str(tmp_path / 'logs')
    )
    monkeypatch.setattr(webapp, 'recovery_manager', manager)

    with webapp.app.test_client() as client:
        response = client.post('/api/image/create', json={
            'source': raw_source, 'image_path': str(tmp_path / 'images' / 'source.img')
        })

    assert response.status_code == 200
    assert started == ['imaging']


def test_local_path_rejects_empty_and_non_string_input():
    for value in (None, 1, ' ', 'invalid\0path'):
        with pytest.raises(ValueError):
            webapp._normalize_local_path(value)


def test_opt_in_fat32_fragments_only_use_unclaimed_free_clusters(tmp_path, monkeypatch):
    image_path = tmp_path / "fat32-fragments.img"
    fixture = _build_fat32_deleted_png_image(image_path)
    cluster_size = fixture["cluster_size"]
    allocated = fixture["data_offset"] + (4 - fixture["deleted_cluster"]) * cluster_size
    fragment = fixture["data_offset"] + (5 - fixture["deleted_cluster"]) * cluster_size
    content = b"Deleted text with no directory entry. " * 4
    with image_path.open("r+b") as image:
        image.seek(512 + 4 * 4)
        image.write(struct.pack("<I", 0x0fffffff))
        image.seek(allocated)
        image.write(b"Allocated content must not be returned")
        image.seek(fragment)
        image.write(content)
        image.seek(fragment + cluster_size * 2)
        image.write(bytes(range(256)) * 2)
    original = image_path.read_bytes()
    scanner = DiskScanner()
    assert [item.extension for item in scanner.scan_drive(str(image_path), ScanMode.DEEP)] == ["png"]

    manager = recovery_module.RecoveryManager(
        output_dir=str(tmp_path / "output"), logs_dir=str(tmp_path / "test-logs")
    )
    monkeypatch.setattr(webapp, "recovery_manager", manager)
    monkeypatch.setattr(webapp, "smart_monitor", _UnavailableSmartMonitor())
    with webapp.app.test_client() as client:
        invalid = client.post("/api/scan/start", json={
            "drive": str(image_path), "mode": "quick", "include_raw_fragments": True,
        })
        assert invalid.status_code == 400
        assert client.post("/api/scan/start", json={
            "drive": str(image_path), "mode": "deep", "include_raw_fragments": True,
        }).status_code == 200
        _wait_for(client, lambda: (
            payload if (payload := client.get("/api/scan/progress").get_json()["progress"])["status"] == "completed"
            else None
        ))
        payload = client.get("/api/scan/results").get_json()
    assert payload["scan_context"]["raw_fragments_status"] == "complete"
    raw = [item for item in payload["results"] if item["fragment_kind"]]
    assert [(item["offset"], item["fragment_kind"]) for item in raw] == [
        (fragment, "text"), (fragment + cluster_size * 2, "binary"),
    ]
    assert all(item["extension"] == "bin" for item in raw)
    candidate = manager.get_current_job().scan_results[raw[0]["index"]]
    carved = FileCarver(str(tmp_path / "recovered")).carve_file(str(image_path), candidate)
    assert carved.success
    assert Path(carved.recovered_path).read_bytes() == original[fragment:fragment + cluster_size]
    assert image_path.read_bytes() == original


def test_opt_in_ntfs_fragments_respect_the_bitmap_and_deleted_file_runs(tmp_path):
    image_path = tmp_path / "ntfs-fragments.img"
    bitmap = bytearray(b"\xff" * 16)
    for cluster in (40, 41):
        bitmap[cluster // 8] &= ~(1 << (cluster % 8))
    _build_ntfs_image(image_path, mount_cluster_runs=[(40, 1)], bitmap_data=bytes(bitmap))
    with image_path.open("r+b") as image:
        image.seek(40)
        image.write(struct.pack("<Q", 128))
        image.seek(510)
        image.write(b"\x55\xaa")
        image.seek(40 * 512)
        image.write(PNG_DATA)
        image.seek(41 * 512)
        image.write(b"Example text in a free cluster. " * 4)
        image.seek(42 * 512)
        image.write(b"Allocated text must not be included. " * 4)

    scanner = DiskScanner()
    results = scanner.scan_drive(str(image_path), ScanMode.DEEP, include_raw_fragments=True)
    assert [(item.extension, item.offset) for item in results] == [("png", 40 * 512), ("bin", 41 * 512)]
    assert scanner.get_last_scan_context()["raw_fragments_status"] == "complete"
