"""
PDF parser with conservative EOF/startxref validation.
"""

from __future__ import annotations

import re
from typing import Optional

from .base import FormatParser, FormatValidation


PDF_HEADER = b"%PDF-"
PDF_EOF = b"%%EOF"


class PDFParser(FormatParser):
    name = "pdf"
    extensions = ("pdf",)

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + len(PDF_HEADER)] == PDF_HEADER

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        header = reader.read_at(offset, 16)
        found_header = self.match_header(header)
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["PDF header not found"],
            )

        max_end = min(reader.size, offset + size) if size and size > 0 else reader.size
        scan_size = max(max_end - offset, 0)
        data = reader.read_at(offset, scan_size)
        eof_pos = data.rfind(PDF_EOF)
        found_footer = eof_pos >= 0
        version_match = re.match(rb"%PDF-(\d\.\d)", data[:16])
        version = version_match.group(1).decode("ascii") if version_match else None
        object_count = len(re.findall(rb"\n?\d+\s+\d+\s+obj\b", data))
        has_xref = b"\nxref" in data or data.startswith(b"xref")
        has_trailer = b"trailer" in data
        has_startxref = b"startxref" in data

        if not version:
            issues.append("PDF version not parsed")
        if not found_footer:
            issues.append("%%EOF not found")
        if not has_startxref:
            issues.append("startxref not found")
        if not has_xref:
            issues.append("xref table not found")
        if not has_trailer:
            issues.append("trailer not found")

        score = 0.25
        if version:
            score += 0.15
        if object_count:
            score += min(0.2, object_count * 0.05)
        if has_xref:
            score += 0.15
        if has_trailer:
            score += 0.1
        if has_startxref:
            score += 0.1
        if found_footer:
            score += 0.15
        structural_score = min(1.0, score)

        if found_footer and has_startxref and (has_xref or object_count):
            status = "valid" if not issues else "partial"
        elif object_count or has_startxref:
            status = "partial"
        else:
            status = "corrupt"

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=(eof_pos + len(PDF_EOF)) if found_footer else None,
            found_header=found_header,
            found_footer=found_footer,
            details={
                "version": version,
                "object_count": object_count,
                "has_xref": has_xref,
                "has_trailer": has_trailer,
                "has_startxref": has_startxref,
            },
            issues=issues,
        )
