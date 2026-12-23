"""
SQLite database parser.
"""

from __future__ import annotations

import math
import struct
from typing import Optional

from .base import FormatParser, FormatValidation


SQLITE_HEADER = b"SQLite format 3\x00"
BTREE_PAGE_TYPES = {0x02, 0x05, 0x0A, 0x0D}


class SQLiteParser(FormatParser):
    name = "sqlite"
    extensions = ("sqlite", "sqlite3", "db")

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + len(SQLITE_HEADER)] == SQLITE_HEADER

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    @staticmethod
    def _valid_page_size(page_size: int) -> bool:
        return page_size == 65536 or (512 <= page_size <= 32768 and page_size & (page_size - 1) == 0)

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        header = reader.read_at(offset, 100)
        found_header = self.match_header(header)
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["SQLite header not found"],
            )
        if len(header) < 100:
            return FormatValidation(
                status="partial",
                parser=self.name,
                structural_score=0.3,
                size_estimate=None,
                found_header=True,
                found_footer=False,
                issues=["SQLite database header is truncated"],
            )

        page_size_raw = struct.unpack_from(">H", header, 16)[0]
        page_size = 65536 if page_size_raw == 1 else page_size_raw
        write_version = header[18]
        read_version = header[19]
        reserved_space = header[20]
        max_payload_fraction = header[21]
        min_payload_fraction = header[22]
        leaf_payload_fraction = header[23]
        page_count = struct.unpack_from(">I", header, 28)[0]
        schema_format = struct.unpack_from(">I", header, 44)[0]
        text_encoding = struct.unpack_from(">I", header, 56)[0]

        if not self._valid_page_size(page_size):
            issues.append("invalid SQLite page size")
        if write_version not in (1, 2) or read_version not in (1, 2):
            issues.append("invalid SQLite read/write version")
        if (max_payload_fraction, min_payload_fraction, leaf_payload_fraction) != (64, 32, 32):
            issues.append("unexpected SQLite payload fractions")
        if schema_format not in (0, 1, 2, 3, 4):
            issues.append("invalid SQLite schema format")
        if text_encoding not in (0, 1, 2, 3):
            issues.append("invalid SQLite text encoding")

        first_page_type = None
        if offset + 101 <= reader.size:
            first_page_type = reader.read_at(offset + 100, 1)[0]
            if first_page_type not in BTREE_PAGE_TYPES:
                issues.append("first b-tree page type is not recognized")
        else:
            issues.append("first b-tree page is unavailable")

        size_estimate = None
        if page_count > 0 and self._valid_page_size(page_size):
            size_estimate = page_count * page_size
        elif size and size > 0 and self._valid_page_size(page_size):
            size_estimate = math.ceil(size / page_size) * page_size

        if size_estimate and offset + size_estimate > reader.size:
            issues.append("declared SQLite size exceeds available data")

        if not issues:
            status = "valid"
            structural_score = 1.0
        elif self._valid_page_size(page_size) and first_page_type in BTREE_PAGE_TYPES:
            status = "partial"
            structural_score = 0.75
        else:
            status = "corrupt"
            structural_score = 0.35

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=size_estimate if size_estimate and offset + size_estimate <= reader.size else None,
            found_header=found_header,
            found_footer=status == "valid",
            details={
                "page_size": page_size,
                "write_version": write_version,
                "read_version": read_version,
                "reserved_space": reserved_space,
                "page_count": page_count,
                "schema_format": schema_format,
                "text_encoding": text_encoding,
                "first_page_type": first_page_type,
            },
            issues=issues,
        )
