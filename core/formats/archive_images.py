"""Boundary validation for uncompressed USTAR archives and ISO 9660 images."""

from __future__ import annotations

import tarfile

from .base import FormatParser, FormatValidation


class TARParser(FormatParser):
    name = "tar"
    extensions = ("tar",)

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset + 257:offset + 263] in (b"ustar\0", b"ustar ")

    def estimate_size(self, reader, offset: int) -> int | None:
        return self.validate(reader, offset).size_estimate

    def validate(self, reader, offset: int, size: int | None = None) -> FormatValidation:
        end = min(reader.size, offset + size) if size is not None else reader.size
        cursor = offset
        for _ in range(65536):
            if cursor + 512 > end:
                break
            header = reader.read_at(cursor, 512)
            if cursor == offset and not self.match_header(header):
                break
            if cursor > offset and header == bytes(512):
                if cursor + 1024 <= end and reader.read_at(cursor + 512, 512) == bytes(512):
                    return FormatValidation("valid", self.name, 1.0, cursor + 1024 - offset, True, True)
                break
            try:
                member = tarfile.TarInfo.frombuf(header, "utf-8", "surrogateescape")
            except tarfile.HeaderError:
                break
            if member.size < 0 or member.type == tarfile.GNUTYPE_SPARSE:
                break
            cursor += 512 + (member.size + 511) // 512 * 512
        return FormatValidation("partial" if cursor > offset else "corrupt",
                                self.name, 0.35 if cursor > offset else 0, None, cursor > offset, False)


class ISO9660Parser(FormatParser):
    name = "iso9660"
    extensions = ("iso",)
    sector = 2048

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        start = offset + self.sector * 16
        return data[start + 1:start + 7] == b"CD001\x01"

    def estimate_size(self, reader, offset: int) -> int | None:
        return self.validate(reader, offset).size_estimate

    def validate(self, reader, offset: int, size: int | None = None) -> FormatValidation:
        limit = min(reader.size - offset, size) if size is not None else reader.size - offset
        declared = None
        found = False
        for sector_index in range(16, 64):
            start = sector_index * self.sector
            if start + self.sector > limit:
                break
            descriptor = reader.read_at(offset + start, self.sector)
            if len(descriptor) != self.sector or descriptor[1:7] != b"CD001\x01":
                break
            found = True
            if descriptor[0] == 1:
                blocks = int.from_bytes(descriptor[80:84], "little")
                block_size = int.from_bytes(descriptor[128:130], "little")
                if (block_size != self.sector or blocks != int.from_bytes(descriptor[84:88], "big")
                        or block_size != int.from_bytes(descriptor[130:132], "big")):
                    break
                declared = blocks * block_size
            elif descriptor[0] == 255:
                if declared is not None and start + self.sector <= declared <= limit:
                    return FormatValidation("valid", self.name, 0.95, declared, True, True)
                break
        return FormatValidation("partial" if found else "corrupt", self.name,
                                0.35 if found else 0, None, found, False)
