"""Read bounded GPT and primary MBR partitions without modifying the source."""

from dataclasses import dataclass
import os
import struct
import zlib

EXTENDED_MBR = {0x05, 0x0f, 0x85}


@dataclass(frozen=True)
class Partition:
    number: int
    offset: int
    size: int
    scheme: str


def _ordered(partitions):
    result = sorted(partitions, key=lambda item: item.offset)
    if any(first.offset + first.size > next_part.offset for first, next_part in zip(result, result[1:])):
        return []
    return result


def _gpt(reader, sector, header_lba):
    header = reader.read_at(header_lba * sector, sector)
    if len(header) != sector or header[:8] != b"EFI PART":
        return []
    revision, length, checksum = struct.unpack_from("<III", header, 8)
    if revision != 0x10000 or not 92 <= length <= sector:
        return []
    if zlib.crc32(header[:16] + bytes(4) + header[20:length]) != checksum:
        return []
    current, backup, first, last = struct.unpack_from("<QQQQ", header, 24)
    entries_lba, count, stride, entries_crc = struct.unpack_from("<QIII", header, 72)
    sectors = reader.size // sector
    table_size = count * stride
    if (current != header_lba or not 1 <= backup < sectors or current == backup
            or not 2 <= first <= last < sectors - 1
            or not 1 <= count <= 4096 or not 128 <= stride <= 1024 or stride % 8
            or not 0 < table_size <= 1024 * 1024
            or not 1 < entries_lba < sectors or entries_lba * sector + table_size > reader.size):
        return []
    table_end = entries_lba + (table_size + sector - 1) // sector
    if not (table_end <= first or last < entries_lba):
        return []
    if any(entries_lba <= lba < table_end for lba in (current, backup)):
        return []
    table = reader.read_at(entries_lba * sector, table_size)
    if len(table) != table_size or zlib.crc32(table) != entries_crc:
        return []
    result = []
    for index in range(count):
        entry = index * stride
        if not any(table[entry:entry + 16]):
            continue
        start, end = struct.unpack_from("<QQ", table, entry + 32)
        if not first <= start <= end <= last:
            return []
        result.append(Partition(index + 1, start * sector, (end - start + 1) * sector, "GPT"))
    return _ordered(result)


def read_partition_table(reader, sector=512):
    if sector < 512 or reader.size < sector * 3:
        return [], sector
    boot = reader.read_at(0, 512)
    if len(boot) != 512 or boot[510:] != b"\x55\xaa":
        return [], sector
    entries = [boot[offset:offset + 16] for offset in range(446, 510, 16)]
    if any(entry[4] == 0xEE for entry in entries):
        # Raw images carry no external sector size. The GPT header identifies it.
        for step in dict.fromkeys((sector, 4096, 512)):
            for header_lba in (1, reader.size // step - 1):
                partitions = _gpt(reader, step, header_lba)
                if partitions:
                    return partitions, step
        return [], sector
    if boot[:1] in (b"\xeb", b"\xe9") and (
        boot[3:11] in (b"NTFS    ", b"EXFAT   ") or boot[82:90] == b"FAT32   "
    ):
        return [], sector
    result = []
    containers = []
    for index, entry in enumerate(entries):
        if not any(entry):
            continue
        start, count = struct.unpack_from("<II", entry, 8)
        if (entry[0] not in (0, 0x80) or not entry[4] or not start or not count
                or (start + count) * sector > reader.size):
            return [], sector
        part = Partition(index + 1, start * sector, count * sector, "MBR")
        if entry[4] in EXTENDED_MBR:
            containers.append(part)
        else:
            result.append(part)
    if not _ordered(result + containers) or len(containers) > 1:
        return [], sector
    for extended in containers:
        result.extend(_logical_mbr(reader, extended, sector) or [extended])
    return _ordered(result), sector


def _logical_mbr(reader, extended, sector):
    end = extended.offset + extended.size
    cursor = extended.offset
    visited = set()
    result = []
    for index in range(128):
        if cursor in visited or not extended.offset <= cursor < end:
            return []
        visited.add(cursor)
        record = reader.read_at(cursor, 512)
        if len(record) != 512 or record[510:] != b"\x55\xaa":
            return []
        filesystem, link = record[446:462], record[462:478]
        relative, count = struct.unpack_from("<II", filesystem, 8)
        start = cursor + relative * sector
        if (filesystem[0] not in (0, 0x80) or not filesystem[4] or filesystem[4] in EXTENDED_MBR
                or not relative or not count or start + count * sector > end):
            return []
        result.append(Partition(index + 5, start, count * sector, "MBR"))
        if not any(link):
            return _ordered(result)
        if link[0] not in (0, 0x80) or link[4] not in EXTENDED_MBR:
            return []
        next_lba, = struct.unpack_from("<I", link, 8)
        cursor = extended.offset + next_lba * sector
    return []


class PartitionStream:
    """Provide partition-relative reads without moving ownership of the source."""

    def __init__(self, reader, partition, sector):
        self._reader = reader
        self._partition = partition
        self._position = 0
        self.revivax_sector_size = sector

    def seek(self, offset, whence=os.SEEK_SET):
        position = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self._partition.size}[whence] + offset
        if position < 0:
            raise ValueError("negative seek position")
        self._position = position
        return position

    def tell(self):
        return self._position

    def read(self, length=-1):
        available = max(0, self._partition.size - self._position)
        requested = available if length < 0 else min(length, available)
        data = self._reader.read_at(self._partition.offset + self._position, requested) if requested else b""
        self._position += len(data)
        return data
