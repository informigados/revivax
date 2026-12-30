"""Read-only identification of common OLE Compound File Binary formats."""

from __future__ import annotations

import io
import struct

import olefile

from .base import FormatParser, FormatValidation

MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
MAX_OLE_SIZE = 128 * 1024 * 1024
MAX_REGULAR_SECTOR = 0xFFFFFFFA


class _CompoundFileView(io.RawIOBase):
    def __init__(self, reader, start: int, size: int):
        super().__init__()
        self.reader = reader
        self.start = start
        self.size = size
        self.position = 0

    def tell(self):
        return self.position

    def seek(self, offset, whence=io.SEEK_SET):
        start = {io.SEEK_SET: 0, io.SEEK_CUR: self.position, io.SEEK_END: self.size}[whence]
        position = start + offset
        if position < 0:
            raise ValueError("Negative seek")
        self.position = position
        return self.position

    def read(self, size=-1):
        available = max(0, self.size - self.position)
        length = available if size < 0 else min(size, available)
        data = self.reader.read_at(self.start + self.position, length)
        self.position += len(data)
        return data


class OLEParser(FormatParser):
    name = "ole2"
    extensions = ("ole", "doc", "xls", "ppt", "msg")

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + len(MAGIC)] == MAGIC

    def estimate_size(self, reader, offset: int) -> int | None:
        return self.validate(reader, offset).size_estimate

    def validate(self, reader, offset: int, size: int | None = None) -> FormatValidation:
        limit = min(reader.size - offset, size if size is not None else MAX_OLE_SIZE, MAX_OLE_SIZE)
        header = reader.read_at(offset, min(512, limit))
        if not self.match_header(header):
            return FormatValidation("corrupt", self.name, 0, None, False, False)
        if len(header) < 512:
            return FormatValidation("partial", self.name, .3, None, True, False)
        major, order, shift = struct.unpack_from("<HHH", header, 26)
        if order != 0xfffe or (major, shift) not in ((3, 9), (4, 12)):
            return FormatValidation("corrupt", self.name, 0, None, True, False)
        sector_size = 1 << shift
        # The CFB FAT and directory describe which sectors belong to a contiguous candidate.
        limit -= limit % sector_size
        try:
            with _CompoundFileView(reader, offset, limit) as view:
                with olefile.OleFileIO(view, raise_defects=olefile.DEFECT_INCORRECT) as compound:
                    extension = self._identify(compound.listdir())
                    self._check_stream_chains(compound)
                    last = next(
                        (index for index in range(len(compound.fat) - 1, -1, -1)
                         if compound.fat[index] != olefile.FREESECT),
                        -1,
                    )
                    end = (last + 2) * sector_size
                    if last < 1 or end > limit or any(
                        last < next_sector <= MAX_REGULAR_SECTOR for next_sector in compound.fat
                    ):
                        raise ValueError("Incomplete compound file sector table")
        except (OSError, ValueError, IndexError, struct.error, RecursionError):
            return FormatValidation("partial", self.name, .35, None, True, False)
        return FormatValidation(
            "valid", self.name, .9, end, True, True, details={"extension": extension}
        )

    @staticmethod
    def _check_stream_chains(compound):
        used_regular, used_mini = set(), set()
        for entry in compound.direntries:
            if entry is None or not entry.size or entry.entry_type not in (olefile.STGTY_ROOT, olefile.STGTY_STREAM):
                continue
            if entry.is_minifat:
                if compound.minifat is None:
                    compound.loadminifat()
                table, used = compound.minifat, used_mini
                unit = compound.mini_sector_size
            else:
                table, used = compound.fat, used_regular
                unit = compound.sector_size
            sector = entry.isectStart
            for _ in range((entry.size + unit - 1) // unit):
                if sector >= len(table) or sector in used:
                    raise ValueError("Missing or overlapping compound file sectors")
                used.add(sector)
                sector = table[sector]
            if sector != olefile.ENDOFCHAIN:
                raise ValueError("Compound file chain exceeds the declared stream size")

    @staticmethod
    def _identify(paths: list[list[str]]) -> str:
        names = {path[0].casefold() for path in paths if len(path) == 1}
        matches = []
        if "worddocument" in names:
            matches.append("doc")
        if names & {"workbook", "book"}:
            matches.append("xls")
        if "powerpoint document" in names:
            matches.append("ppt")
        if "__properties_version1.0" in names and any(name.startswith("__substg1.0_") for name in names):
            matches.append("msg")
        return matches[0] if len(matches) == 1 else "ole"
