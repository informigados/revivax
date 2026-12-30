"""
WAV/RIFF parser.
"""

from __future__ import annotations

import struct
from typing import Optional

from .base import FormatParser, FormatValidation


class WAVParser(FormatParser):
    name = "wav"
    extensions = ("wav",)

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + 4] == b"RIFF" and data[offset + 8:offset + 12] == b"WAVE"

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        header = reader.read_at(offset, 12)
        found_header = self.match_header(header)
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["RIFF/WAVE header not found"],
            )

        riff_size = struct.unpack_from("<I", header, 4)[0]
        declared_size = riff_size + 8
        available = min(reader.size - offset, size) if size is not None else reader.size - offset
        max_end = offset + min(available, declared_size)
        cursor = offset + 12
        chunks = []
        found_fmt = False
        found_data = False
        audio_format = None
        channels = None
        sample_rate = None
        bits_per_sample = None
        data_size = None

        while cursor + 8 <= max_end:
            chunk_header = reader.read_at(cursor, 8)
            if len(chunk_header) < 8:
                issues.append("truncated chunk header")
                break
            chunk_id = chunk_header[:4]
            chunk_size = struct.unpack_from("<I", chunk_header, 4)[0]
            data_start = cursor + 8
            data_end = data_start + chunk_size
            padded_end = data_end + (chunk_size % 2)
            chunk_name = chunk_id.decode("ascii", errors="replace")
            if padded_end > max_end:
                issues.append(f"chunk {chunk_name} exceeds available data")
                break

            chunks.append(chunk_name)
            if chunk_id == b"fmt ":
                found_fmt = True
                fmt = reader.read_at(data_start, min(chunk_size, 16))
                if len(fmt) >= 16:
                    audio_format, channels, sample_rate, _, _, bits_per_sample = struct.unpack_from("<HHIIHH", fmt, 0)
                else:
                    issues.append("fmt chunk is truncated")
            elif chunk_id == b"data":
                found_data = True
                data_size = chunk_size

            cursor = padded_end

        coherent_size = 12 <= declared_size <= available and cursor == offset + declared_size
        found_footer = found_fmt and found_data and coherent_size
        if not coherent_size:
            issues.append("declared RIFF size exceeds available data")
        if not found_fmt:
            issues.append("fmt chunk not found")
        if not found_data:
            issues.append("data chunk not found")

        if found_fmt and found_data and coherent_size and not issues:
            status = "valid"
            structural_score = 1.0
        elif found_fmt or found_data:
            status = "partial"
            structural_score = 0.65
        else:
            status = "corrupt"
            structural_score = 0.25

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=declared_size if coherent_size else None,
            found_header=found_header,
            found_footer=found_footer,
            details={
                "chunks": chunks,
                "audio_format": audio_format,
                "channels": channels,
                "sample_rate": sample_rate,
                "bits_per_sample": bits_per_sample,
                "data_size": data_size,
                "declared_size": declared_size,
            },
            issues=issues,
        )
