"""
MP3 parser with ID3 and MPEG frame validation.
"""

from __future__ import annotations

from typing import Optional

from .base import FormatParser, FormatValidation


MPEG1_LAYER3_BITRATES = {
    1: 32, 2: 40, 3: 48, 4: 56, 5: 64, 6: 80, 7: 96, 8: 112,
    9: 128, 10: 160, 11: 192, 12: 224, 13: 256, 14: 320,
}
MPEG2_LAYER3_BITRATES = {
    1: 8, 2: 16, 3: 24, 4: 32, 5: 40, 6: 48, 7: 56, 8: 64,
    9: 80, 10: 96, 11: 112, 12: 128, 13: 144, 14: 160,
}
MPEG1_SAMPLE_RATES = {0: 44100, 1: 48000, 2: 32000}
MPEG2_SAMPLE_RATES = {0: 22050, 1: 24000, 2: 16000}
MPEG25_SAMPLE_RATES = {0: 11025, 1: 12000, 2: 8000}


class MP3Parser(FormatParser):
    name = "mp3"
    extensions = ("mp3",)

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        sample = data[offset:offset + 4]
        return sample[:3] == b"ID3" or self._is_frame_header(sample)

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    @staticmethod
    def _syncsafe_to_int(raw: bytes) -> int:
        if len(raw) != 4:
            return 0
        return ((raw[0] & 0x7F) << 21) | ((raw[1] & 0x7F) << 14) | ((raw[2] & 0x7F) << 7) | (raw[3] & 0x7F)

    @staticmethod
    def _is_frame_header(raw: bytes) -> bool:
        if len(raw) < 4:
            return False
        value = int.from_bytes(raw[:4], "big")
        if (value & 0xFFE00000) != 0xFFE00000:
            return False
        version = (value >> 19) & 0x03
        layer = (value >> 17) & 0x03
        bitrate_index = (value >> 12) & 0x0F
        sample_rate_index = (value >> 10) & 0x03
        return version != 1 and layer == 1 and bitrate_index not in (0, 15) and sample_rate_index != 3

    @staticmethod
    def _frame_length(raw: bytes) -> Optional[dict]:
        if not MP3Parser._is_frame_header(raw):
            return None
        value = int.from_bytes(raw[:4], "big")
        version = (value >> 19) & 0x03
        bitrate_index = (value >> 12) & 0x0F
        sample_rate_index = (value >> 10) & 0x03
        padding = (value >> 9) & 0x01

        if version == 3:
            bitrate = MPEG1_LAYER3_BITRATES.get(bitrate_index)
            sample_rate = MPEG1_SAMPLE_RATES.get(sample_rate_index)
            coefficient = 144
            version_name = "MPEG1"
        elif version == 2:
            bitrate = MPEG2_LAYER3_BITRATES.get(bitrate_index)
            sample_rate = MPEG2_SAMPLE_RATES.get(sample_rate_index)
            coefficient = 72
            version_name = "MPEG2"
        else:
            bitrate = MPEG2_LAYER3_BITRATES.get(bitrate_index)
            sample_rate = MPEG25_SAMPLE_RATES.get(sample_rate_index)
            coefficient = 72
            version_name = "MPEG2.5"

        if not bitrate or not sample_rate:
            return None

        frame_length = int((coefficient * bitrate * 1000) / sample_rate) + padding
        return {
            "frame_length": frame_length,
            "bitrate_kbps": bitrate,
            "sample_rate": sample_rate,
            "version": version_name,
        }

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        first = reader.read_at(offset, 16)
        found_header = self.match_header(first)
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["MP3 ID3/frame sync not found"],
            )

        max_end = min(reader.size, offset + size) if size and size > 0 else reader.size
        cursor = offset
        id3_size = 0
        has_id3 = first[:3] == b"ID3"
        if has_id3:
            id3_header = reader.read_at(offset, 10)
            if len(id3_header) < 10:
                issues.append("ID3 header is truncated")
            else:
                id3_size = 10 + self._syncsafe_to_int(id3_header[6:10])
                cursor = min(offset + id3_size, max_end)

        frame_count = 0
        first_frame = None
        while cursor + 4 <= max_end and frame_count < 64:
            raw = reader.read_at(cursor, 4)
            frame = self._frame_length(raw)
            if frame is None:
                if frame_count == 0:
                    cursor += 1
                    continue
                break
            if first_frame is None:
                first_frame = dict(frame)
            frame_length = frame["frame_length"]
            if frame_length <= 4:
                issues.append("invalid MP3 frame length")
                break
            if cursor + frame_length > max_end:
                issues.append("last MP3 frame is truncated")
                break
            frame_count += 1
            cursor += frame_length

        if frame_count == 0:
            issues.append("no MPEG audio frame found")
            status = "partial" if has_id3 else "corrupt"
            structural_score = 0.25 if has_id3 else 0.0
        elif frame_count >= 2 and not issues:
            status = "valid"
            structural_score = 0.95
        else:
            status = "partial"
            structural_score = 0.65

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=(cursor - offset) if frame_count else None,
            found_header=found_header,
            found_footer=frame_count >= 1 and not issues,
            details={
                "has_id3": has_id3,
                "id3_size": id3_size,
                "frame_count": frame_count,
                "first_frame": first_frame or {},
            },
            issues=issues,
        )
