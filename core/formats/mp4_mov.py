"""
MP4/MOV parser with top-level box validation.
"""

from __future__ import annotations

import struct
from typing import Optional

from .base import FormatParser, FormatValidation


VIDEO_BRANDS = {
    "isom", "iso2", "mp41", "mp42", "M4V ", "qt  ", "avc1", "dash", "MSNV",
}


class MP4MOVParser(FormatParser):
    name = "mp4_mov"
    extensions = ("mp4", "mov", "m4v")

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        if data[offset + 4:offset + 8] == b"ftyp":
            return True
        return data[offset:offset + 4] == b"ftyp"

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    def _resolve_box_start(self, reader, offset: int) -> tuple[int, bool]:
        if reader.read_at(offset + 4, 4) == b"ftyp":
            return offset, False
        if reader.read_at(offset, 4) == b"ftyp" and offset >= 4:
            raw_size = reader.read_at(offset - 4, 4)
            if len(raw_size) == 4:
                box_size = struct.unpack(">I", raw_size)[0]
                if box_size >= 8:
                    return offset - 4, True
        return offset, False

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        box_start, offset_adjusted = self._resolve_box_start(reader, offset)
        header = reader.read_at(box_start, 16)
        found_header = len(header) >= 8 and header[4:8] == b"ftyp"
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["ftyp box not found"],
            )

        max_end = min(reader.size, offset + size) if size and size > 0 else reader.size
        cursor = box_start
        boxes = []
        brands = []
        has_ftyp = False
        has_moov = False
        has_mdat = False
        coherent_end = box_start

        while cursor + 8 <= max_end and len(boxes) < 65536:
            box_header = reader.read_at(cursor, 8)
            if len(box_header) < 8:
                issues.append("truncated box header")
                break
            box_size = struct.unpack(">I", box_header[:4])[0]
            box_type_raw = box_header[4:8]
            if has_ftyp and (box_type_raw == b"ftyp" or not all(32 <= byte <= 126 for byte in box_type_raw)):
                break
            box_type = box_type_raw.decode("ascii", errors="replace")
            header_size = 8
            if box_size == 1:
                large_size_raw = reader.read_at(cursor + 8, 8)
                if len(large_size_raw) < 8:
                    issues.append(f"box {box_type} has truncated 64-bit size")
                    break
                box_size = struct.unpack(">Q", large_size_raw)[0]
                header_size = 16
            elif box_size == 0:
                if box_type_raw != b"mdat" or max_end != reader.size:
                    issues.append("unbounded box size")
                    break
                box_size = max_end - cursor

            if box_size < header_size:
                issues.append(f"box {box_type} has invalid size")
                break
            box_end = cursor + box_size
            if box_end > reader.size or box_end > max_end:
                issues.append(f"box {box_type} exceeds available data")
                break
            if not has_ftyp and not (header_size + 8 <= box_size <= 4096):
                issues.append("invalid ftyp box size")
                break

            boxes.append({"type": box_type, "offset": cursor - box_start, "size": int(box_size)})
            coherent_end = box_end
            if box_type_raw == b"ftyp":
                has_ftyp = True
                payload = reader.read_at(cursor + header_size, min(box_size - header_size, 64))
                if len(payload) >= 4:
                    brands.append(payload[:4].decode("ascii", errors="replace"))
                    for index in range(8, len(payload), 4):
                        brand = payload[index:index + 4]
                        if len(brand) == 4:
                            brands.append(brand.decode("ascii", errors="replace"))
            elif box_type_raw == b"moov":
                has_moov = True
            elif box_type_raw == b"mdat":
                has_mdat = True

            cursor = box_end

        if offset_adjusted:
            issues.append("scanner offset pointed to ftyp payload; box start is 4 bytes earlier")
        if not has_moov:
            issues.append("moov box not found")
        if not has_mdat:
            issues.append("mdat box not found")

        known_brand = any(brand in VIDEO_BRANDS for brand in brands)
        found_footer = has_moov and has_mdat and coherent_end > box_start
        score = 0.25
        if has_ftyp:
            score += 0.2
        if known_brand:
            score += 0.1
        if has_moov:
            score += 0.25
        if has_mdat:
            score += 0.15
        if boxes:
            score += 0.05
        structural_score = min(1.0, score)

        if has_ftyp and has_moov and has_mdat and not [issue for issue in issues if "scanner offset" not in issue]:
            status = "valid"
        elif has_ftyp and (has_moov or has_mdat):
            status = "partial"
        else:
            status = "corrupt"

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=(coherent_end - offset) if coherent_end > offset else None,
            found_header=found_header,
            found_footer=found_footer,
            details={
                "box_start": box_start,
                "offset_adjusted": offset_adjusted,
                "boxes": boxes,
                "brands": brands,
                "has_moov": has_moov,
                "has_mdat": has_mdat,
            },
            issues=issues,
        )
