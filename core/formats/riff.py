"""Validate sizes of RIFF AVI and WebP containers."""

from __future__ import annotations

import struct

from .base import FormatParser, FormatValidation


class RIFFParser(FormatParser):
    name = "riff"
    extensions = ("avi", "webp")
    types = {b"AVI ": "avi", b"WEBP": "webp"}

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + 4] == b"RIFF" and data[offset + 8:offset + 12] in self.types

    def estimate_size(self, reader, offset: int) -> int | None:
        return self.validate(reader, offset).size_estimate

    def validate(self, reader, offset: int, size: int | None = None) -> FormatValidation:
        header = reader.read_at(offset, 12)
        if not self.match_header(header):
            return FormatValidation("corrupt", self.name, 0, None, False, False)
        kind = self.types[header[8:12]]
        end = offset + 8 + struct.unpack_from("<I", header, 4)[0]
        limit = min(reader.size, offset + size) if size is not None else reader.size
        cursor = offset + 12
        markers = set()
        if end > limit or end < cursor + 8:
            return FormatValidation("partial", self.name, 0.35, None, True, False)
        for _ in range(65536):
            if cursor >= end:
                break
            chunk = reader.read_at(cursor, 8)
            if len(chunk) != 8:
                break
            tag, length = struct.unpack("<4sI", chunk)
            padded_end = cursor + 8 + length + length % 2
            if padded_end > end:
                break
            if kind == "avi" and tag == b"LIST" and length >= 4:
                markers.add(reader.read_at(cursor + 8, 4))
            elif kind == "webp" and length:
                markers.add(tag)
            cursor = padded_end
        if kind == "avi":
            complete = {b"hdrl", b"movi"} <= markers
            # OpenDML may append one or more RIFF/AVIX segments.
            while complete and cursor == end and end + 12 <= limit:
                continuation = reader.read_at(end, 12)
                if continuation[:4] != b"RIFF" or continuation[8:12] != b"AVIX":
                    break
                extended = end + 8 + struct.unpack_from("<I", continuation, 4)[0]
                if extended < end + 12 or extended > limit:
                    complete = False
                    break
                cursor = end = extended
        else:
            complete = bool(markers & {b"VP8 ", b"VP8L"}) or {b"ANIM", b"ANMF"} <= markers
        if complete and cursor == end:
            return FormatValidation("valid", self.name, 0.95, end - offset, True, True)
        return FormatValidation("partial", self.name, 0.45, None, True, False)
