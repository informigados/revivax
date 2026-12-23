"""
JPEG parser with marker-level validation.
"""

from __future__ import annotations

from typing import Optional

from .base import FormatParser, FormatValidation


SOI = b"\xff\xd8"
EOI = b"\xff\xd9"
STANDALONE_MARKERS = {0x01, *range(0xD0, 0xD8)}
SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


class JPEGParser(FormatParser):
    name = "jpeg"
    extensions = ("jpg", "jpeg")

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + 2] == SOI

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        header = reader.read_at(offset, 2)
        found_header = self.match_header(header)
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["JPEG SOI marker not found"],
            )

        max_end = min(reader.size, offset + size) if size and size > 0 else reader.size
        cursor = offset + 2
        markers = ["SOI"]
        width = None
        height = None
        saw_sos = False
        found_footer = False

        while cursor + 1 < max_end:
            prefix = reader.read_at(cursor, 1)
            if prefix != b"\xff":
                if saw_sos:
                    tail_size = max_end - cursor
                    tail = reader.read_at(cursor, tail_size)
                    eoi_pos = tail.find(EOI)
                    if eoi_pos >= 0:
                        found_footer = True
                        cursor = cursor + eoi_pos + 2
                    else:
                        issues.append("EOI marker not found after scan data")
                    break
                tail = reader.read_at(cursor, max_end - cursor)
                eoi_pos = tail.find(EOI)
                if eoi_pos >= 0:
                    found_footer = True
                    cursor = cursor + eoi_pos + 2
                    markers.append("EOI")
                    issues.append("irregular marker sequence before EOI")
                else:
                    issues.append("expected JPEG marker prefix")
                break

            while cursor < max_end and reader.read_at(cursor, 1) == b"\xff":
                cursor += 1
            marker_raw = reader.read_at(cursor, 1)
            if not marker_raw:
                issues.append("truncated marker")
                break
            marker = marker_raw[0]
            cursor += 1

            if marker == 0xD9:
                markers.append("EOI")
                found_footer = True
                break
            if marker in STANDALONE_MARKERS or marker == 0xD8:
                markers.append(f"FF{marker:02X}")
                continue

            length_raw = reader.read_at(cursor, 2)
            if len(length_raw) < 2:
                issues.append("truncated segment length")
                break
            segment_length = int.from_bytes(length_raw, "big")
            if segment_length < 2:
                issues.append("invalid segment length")
                break
            segment_start = cursor + 2
            segment_end = cursor + segment_length
            if segment_end > max_end or segment_end > reader.size:
                tail = reader.read_at(cursor, max_end - cursor)
                eoi_pos = tail.find(EOI)
                if eoi_pos >= 0:
                    found_footer = True
                    cursor = cursor + eoi_pos + 2
                    markers.append("EOI")
                    issues.append(f"segment FF{marker:02X} length is inconsistent before EOI")
                else:
                    issues.append(f"segment FF{marker:02X} exceeds available data")
                break

            markers.append(f"FF{marker:02X}")
            if marker in SOF_MARKERS and segment_length >= 7:
                sof = reader.read_at(segment_start, min(segment_length - 2, 8))
                if len(sof) >= 5:
                    height = int.from_bytes(sof[1:3], "big")
                    width = int.from_bytes(sof[3:5], "big")

            cursor = segment_end
            if marker == 0xDA:
                saw_sos = True
                tail_size = max_end - cursor
                tail = reader.read_at(cursor, tail_size)
                eoi_pos = tail.find(EOI)
                if eoi_pos >= 0:
                    found_footer = True
                    cursor = cursor + eoi_pos + 2
                    markers.append("EOI")
                else:
                    issues.append("EOI marker not found after scan data")
                break

        if found_footer and not issues:
            status = "valid"
            structural_score = 1.0
        elif found_footer:
            status = "partial"
            structural_score = 0.75
        else:
            status = "partial"
            structural_score = 0.45 if saw_sos else 0.3

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=(cursor - offset) if found_footer else None,
            found_header=found_header,
            found_footer=found_footer,
            details={
                "markers": markers,
                "width": width,
                "height": height,
                "saw_scan": saw_sos,
            },
            issues=issues,
        )
