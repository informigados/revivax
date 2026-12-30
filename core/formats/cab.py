"""Validate the declared extent of a single Windows cabinet."""

from __future__ import annotations

import struct

from .base import FormatParser, FormatValidation


class CABParser(FormatParser):
    name = "cab"
    extensions = ("cab",)

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + 4] == b"MSCF"

    def estimate_size(self, reader, offset: int) -> int | None:
        return self.validate(reader, offset).size_estimate

    def validate(self, reader, offset: int, size: int | None = None) -> FormatValidation:
        limit = min(reader.size - offset, size) if size is not None else reader.size - offset
        header = reader.read_at(offset, min(36, limit))
        found = self.match_header(header)
        partial = FormatValidation("partial", self.name, .35, None, found, False)
        if len(header) != 36 or not found:
            return FormatValidation("corrupt", self.name, 0, None, found, False)
        reserved1, cabinet_size, reserved2, files_at, reserved3 = struct.unpack_from("<IIIII", header, 4)
        folders, files, flags = struct.unpack_from("<HHH", header, 26)
        if (reserved1 or reserved2 or reserved3 or header[24:26] != b"\x03\x01" or flags & ~4
                or not 36 < files_at < cabinet_size <= limit or not folders or not files):
            return partial

        cursor = 36
        folder_extra = block_extra = 0
        if flags & 4:
            reserve = reader.read_at(offset + cursor, 4)
            if len(reserve) != 4:
                return partial
            header_extra, folder_extra, block_extra = struct.unpack("<HBB", reserve)
            cursor += 4 + header_extra
        folder_table_size = (8 + folder_extra) * folders
        if cursor + folder_table_size > files_at:
            return partial
        table = reader.read_at(offset + cursor, folder_table_size)
        if len(table) != folder_table_size:
            return partial
        folder_info = [struct.unpack_from("<IH", table, i * (8 + folder_extra)) for i in range(folders)]
        data_start = min(position for position, _ in folder_info)
        if files_at + files * 17 > data_start or sum(count for _, count in folder_info) > 262144:
            return partial

        cursor = files_at
        for _ in range(files):
            entry = reader.read_at(offset + cursor, min(272, data_start - cursor))
            if len(entry) < 17:
                return partial
            folder, = struct.unpack_from("<H", entry, 8)
            nul = entry.find(b"\0", 16)
            if folder >= folders or nul <= 16:
                return partial
            cursor += nul + 1

        previous_end = cursor
        for position, count in sorted(folder_info):
            if position < previous_end or position > cabinet_size:
                return partial
            for _ in range(count):
                block = reader.read_at(offset + position, min(8, cabinet_size - position))
                if len(block) != 8:
                    return partial
                packed, = struct.unpack_from("<H", block, 4)
                position += 8 + block_extra + packed
                if not packed or position > cabinet_size:
                    return partial
            previous_end = position
        return FormatValidation("valid", self.name, .95, cabinet_size, True, True)
