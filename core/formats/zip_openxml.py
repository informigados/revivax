"""Locate intact single-volume ZIP containers and identify common subtypes."""

from __future__ import annotations

import struct
from typing import Optional

from .base import FormatParser, FormatValidation


ZIP_LOCAL = b"PK\x03\x04"
ZIP_EOCD = b"PK\x05\x06"
ZIP_CENTRAL = b"PK\x01\x02"
BLOCK_SIZE = 256 * 1024
MAX_CENTRAL_SIZE = 16 * 1024 * 1024
MAX_CARVE_SIZE = 128 * 1024 * 1024
DOCUMENT_MIMES = {
    b"application/vnd.oasis.opendocument.text": "odt",
    b"application/vnd.oasis.opendocument.spreadsheet": "ods",
    b"application/vnd.oasis.opendocument.presentation": "odp",
    b"application/epub+zip": "epub",
}


class ZIPOpenXMLParser(FormatParser):
    name = "zip_openxml"
    extensions = ("zip", "docx", "xlsx", "pptx", "odt", "ods", "odp", "epub", "apk", "jar")

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + 4] in (ZIP_LOCAL, ZIP_EOCD)

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        return self.validate(reader, offset).size_estimate

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        limit = min(reader.size - offset, size if size is not None else MAX_CARVE_SIZE)
        header = reader.read_at(offset, min(30, limit))
        if not self.match_header(header):
            return FormatValidation("corrupt", self.name, 0.0, None, False, False)

        if header.startswith(ZIP_EOCD):
            candidates = iter((0,))
        else:
            candidates = self._find_end_records(reader, offset, limit, header)

        for position in candidates:
            record = reader.read_at(offset + position, min(22, limit - position))
            if len(record) != 22:
                continue
            disk, directory_disk, disk_entries, entries, directory_size, directory_offset, comment = (
                struct.unpack_from("<HHHHIIH", record, 4)
            )
            end = position + 22 + comment
            if (disk or directory_disk or disk_entries != entries or entries == 0xffff
                    or directory_size > MAX_CENTRAL_SIZE or end > limit
                    or directory_offset + directory_size != position):
                continue
            if not entries and (position != 0 or directory_size != 0):
                continue

            directory = reader.read_at(offset + directory_offset, directory_size)
            parsed = self._directory_names(directory, entries, directory_offset)
            if parsed is None:
                continue
            names, first = parsed
            if first is not None:
                if len(header) != 30 or len(first) != struct.unpack_from("<H", header, 26)[0]:
                    continue
                if reader.read_at(offset + 30, len(first)) != first:
                    continue
            extension = self._classify(reader, offset, header, names)
            return FormatValidation(
                "valid", self.name, 1.0, end, True, True,
                details={
                    "extension": extension,
                    "central_directory_count": entries,
                    "has_content_types": b"[Content_Types].xml" in names,
                    "office_type": extension if extension in ("docx", "xlsx", "pptx") else None,
                },
            )
        return FormatValidation(
            "partial", self.name, 0.4, None, True, False,
            issues=["No complete single-volume ZIP directory found"],
        )

    @staticmethod
    def _find_end_records(reader, offset: int, limit: int, header: bytes):
        cursor = 30
        if len(header) == 30:
            flags, = struct.unpack_from("<H", header, 6)
            packed_size, = struct.unpack_from("<I", header, 18)
            name_size, extra_size = struct.unpack_from("<HH", header, 26)
            cursor += name_size + extra_size
            if not flags & 8 and packed_size != 0xffffffff:
                cursor += packed_size

        while cursor + 4 <= limit:
            chunk = reader.read_at(offset + cursor, min(BLOCK_SIZE + 3, limit - cursor))
            if len(chunk) < 4:
                break
            found = chunk.find(ZIP_EOCD)
            while 0 <= found < BLOCK_SIZE:
                yield cursor + found
                found = chunk.find(ZIP_EOCD, found + 4)
            cursor += min(BLOCK_SIZE, len(chunk) - 3)

    @staticmethod
    def _directory_names(directory: bytes, entries: int, data_end: int):
        cursor = 0
        names = set()
        first = None
        for _ in range(entries):
            header = directory[cursor:cursor + 46]
            if len(header) != 46 or not header.startswith(ZIP_CENTRAL):
                return None
            name_size, extra, comment, disk = struct.unpack_from("<HHHH", header, 28)
            local_offset, = struct.unpack_from("<I", header, 42)
            packed_size, = struct.unpack_from("<I", header, 20)
            start = cursor + 46
            cursor = start + name_size + extra + comment
            if (not name_size or cursor > len(directory) or disk
                    or local_offset + 30 + name_size + packed_size > data_end):
                return None
            name = directory[start:start + name_size]
            if local_offset == 0:
                if first is not None:
                    return None
                first = name
            names.add(name)
        if cursor != len(directory) or (entries and first is None):
            return None
        return names, first

    @staticmethod
    def _classify(reader, offset: int, header: bytes, names: set[bytes]) -> str:
        if b"[Content_Types].xml" in names:
            for part, extension in (
                (b"word/document.xml", "docx"),
                (b"xl/workbook.xml", "xlsx"),
                (b"ppt/presentation.xml", "pptx"),
            ):
                if part in names:
                    return extension
        if b"mimetype" in names and len(header) == 30:
            flags, method = struct.unpack_from("<HH", header, 6)
            packed_size, = struct.unpack_from("<I", header, 18)
            length, extra = struct.unpack_from("<HH", header, 26)
            if not flags & 9 and method == 0 and length == 8 and 0 < packed_size <= 80:
                if reader.read_at(offset + 30, 8) == b"mimetype":
                    mime = reader.read_at(offset + 38 + extra, packed_size)
                    if mime in DOCUMENT_MIMES:
                        return DOCUMENT_MIMES[mime]
        if b"AndroidManifest.xml" in names and any(name.endswith(b".dex") for name in names):
            return "apk"
        if b"META-INF/MANIFEST.MF" in names and any(name.endswith(b".class") for name in names):
            return "jar"
        return "zip"
