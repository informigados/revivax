"""
PNG parser with chunk-order and CRC validation.
"""

from __future__ import annotations

import struct
import zlib
from typing import Optional

from .base import FormatParser, FormatValidation


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class PNGParser(FormatParser):
    name = "png"
    extensions = ("png",)

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + len(PNG_SIGNATURE)] == PNG_SIGNATURE

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        chunks = []
        found_header = self.match_header(reader.read_at(offset, len(PNG_SIGNATURE)))
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["PNG signature not found"],
            )

        cursor = offset + len(PNG_SIGNATURE)
        saw_ihdr = False
        saw_idat = False
        found_footer = False
        width = None
        height = None
        max_end = offset + size if size and size > 0 else reader.size

        while cursor + 12 <= reader.size and cursor + 12 <= max_end:
            header = reader.read_at(cursor, 8)
            if len(header) < 8:
                issues.append("truncated chunk header")
                break

            length, chunk_type = struct.unpack(">I4s", header)
            data_start = cursor + 8
            data_end = data_start + length
            crc_end = data_end + 4
            if data_end > reader.size or crc_end > reader.size:
                issues.append(f"chunk {chunk_type.decode('ascii', 'replace')} exceeds available data")
                break
            if crc_end > max_end:
                issues.append(f"chunk {chunk_type.decode('ascii', 'replace')} exceeds requested size")
                break

            chunk_data = reader.read_at(data_start, length)
            crc_raw = reader.read_at(data_end, 4)
            if len(chunk_data) != length or len(crc_raw) != 4:
                issues.append(f"chunk {chunk_type.decode('ascii', 'replace')} is truncated")
                break

            expected_crc = struct.unpack(">I", crc_raw)[0]
            actual_crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
            chunk_name = chunk_type.decode("ascii", "replace")
            if actual_crc != expected_crc:
                issues.append(f"chunk {chunk_name} has invalid CRC")

            chunks.append(chunk_name)

            if chunk_type == b"IHDR":
                if saw_ihdr:
                    issues.append("multiple IHDR chunks")
                if chunks[0] != "IHDR":
                    issues.append("IHDR is not the first chunk")
                saw_ihdr = True
                if length == 13:
                    width, height = struct.unpack(">II", chunk_data[:8])
                else:
                    issues.append("IHDR length is invalid")
            elif not saw_ihdr:
                issues.append(f"chunk {chunk_name} appears before IHDR")

            if chunk_type == b"IDAT":
                saw_idat = True
            elif chunk_type == b"IEND":
                found_footer = True
                cursor = crc_end
                break
            elif found_footer:
                issues.append(f"chunk {chunk_name} appears after IEND")

            cursor = crc_end

        if found_footer and saw_ihdr and saw_idat and not issues:
            status = "valid"
            structural_score = 1.0
        elif found_footer and saw_ihdr:
            status = "partial" if issues else "valid"
            structural_score = 0.75 if issues else 0.9
        elif saw_ihdr:
            status = "partial"
            structural_score = 0.45
        else:
            status = "corrupt"
            structural_score = 0.2 if found_header else 0.0

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=(cursor - offset) if found_footer else None,
            found_header=found_header,
            found_footer=found_footer,
            details={
                "chunks": chunks,
                "width": width,
                "height": height,
            },
            issues=issues,
        )
