"""
ZIP and Office OpenXML parser.
"""

from __future__ import annotations

import struct
from typing import Optional

from .base import FormatParser, FormatValidation


ZIP_LOCAL = b"PK\x03\x04"
ZIP_EOCD = b"PK\x05\x06"
ZIP_CENTRAL = b"PK\x01\x02"
ZIP_SPANNED = (b"PK\x07\x08",)


class ZIPOpenXMLParser(FormatParser):
    name = "zip_openxml"
    extensions = ("zip", "docx", "xlsx", "pptx")

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + 4] in (ZIP_LOCAL, ZIP_CENTRAL, ZIP_EOCD)

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        header = reader.read_at(offset, 4)
        found_header = self.match_header(header)
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["ZIP header not found"],
            )

        max_end = min(reader.size, offset + size) if size and size > 0 else reader.size
        data = reader.read_at(offset, max(max_end - offset, 0))
        eocd_pos = data.rfind(ZIP_EOCD)
        found_footer = eocd_pos >= 0
        local_count = data.count(ZIP_LOCAL)
        central_count = data.count(ZIP_CENTRAL)
        has_content_types = b"[Content_Types].xml" in data
        office_type = None
        if b"word/" in data:
            office_type = "docx"
        elif b"xl/" in data:
            office_type = "xlsx"
        elif b"ppt/" in data:
            office_type = "pptx"

        eocd = {}
        size_estimate = None
        if found_footer and eocd_pos + 22 <= len(data):
            try:
                disk_no, cd_disk, disk_entries, total_entries, cd_size, cd_offset, comment_len = struct.unpack_from(
                    "<HHHHIIH",
                    data,
                    eocd_pos + 4,
                )
                eocd = {
                    "disk_no": disk_no,
                    "central_directory_disk": cd_disk,
                    "disk_entries": disk_entries,
                    "total_entries": total_entries,
                    "central_directory_size": cd_size,
                    "central_directory_offset": cd_offset,
                    "comment_length": comment_len,
                }
                size_estimate = eocd_pos + 22 + comment_len
                if size_estimate > len(data):
                    issues.append("EOCD comment exceeds available data")
                    size_estimate = eocd_pos + 22
                if disk_no != 0 or cd_disk != 0:
                    issues.append("multi-disk ZIP is not supported")
            except struct.error:
                issues.append("EOCD is truncated")
        else:
            issues.append("EOCD not found")

        if local_count == 0:
            issues.append("local file headers not found")
        if found_footer and central_count == 0:
            issues.append("central directory headers not found")

        score = 0.25
        if local_count:
            score += 0.25
        if central_count:
            score += 0.15
        if found_footer:
            score += 0.25
        if has_content_types:
            score += 0.1
        structural_score = min(1.0, score)

        if found_footer and local_count:
            status = "valid" if not issues else "partial"
        elif local_count:
            status = "partial"
        else:
            status = "corrupt"

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=size_estimate,
            found_header=found_header,
            found_footer=found_footer,
            details={
                "local_header_count": local_count,
                "central_directory_count": central_count,
                "has_content_types": has_content_types,
                "office_type": office_type,
                "eocd": eocd,
            },
            issues=issues,
        )
