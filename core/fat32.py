"""
RevivaX - FAT32 helpers.

Initial filesystem-aware FAT32 parser focused on boot metadata, FAT chains and
directory entries, including deleted entries.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from typing import BinaryIO, Dict, Iterable, List, Optional


FAT32_EOF = 0x0FFFFFF8
FAT32_BAD_CLUSTER = 0x0FFFFFF7
MAX_FAT_BYTES = 64 * 1024 * 1024


@dataclass
class Fat32VolumeInfo:
    bytes_per_sector: int
    sectors_per_cluster: int
    reserved_sectors: int
    fat_count: int
    sectors_per_fat: int
    root_cluster: int
    total_sectors: int
    fsinfo_sector: int
    fat_offset: int
    data_offset: int
    cluster_size: int
    active_fat: Optional[int] = None

    def cluster_to_offset(self, cluster: int) -> int:
        return self.data_offset + ((int(cluster) - 2) * self.cluster_size)


@dataclass
class Fat32DirectoryEntry:
    name: str
    short_name: str
    path: str
    start_cluster: int
    size: int
    attributes: int
    is_deleted: bool
    is_directory: bool
    raw_first_byte: int
    parent_path: str = ""


def parse_boot_sector(sector: bytes) -> Fat32VolumeInfo:
    if len(sector) < 512:
        raise ValueError("Boot sector FAT32 invalido ou incompleto.")
    if sector[510:512] != b"\x55\xaa":
        raise ValueError("Boot sector sem assinatura 0x55AA.")

    bytes_per_sector = struct.unpack_from("<H", sector, 11)[0]
    sectors_per_cluster = sector[13]
    reserved_sectors = struct.unpack_from("<H", sector, 14)[0]
    fat_count = sector[16]
    root_entry_count = struct.unpack_from("<H", sector, 17)[0]
    total_sectors_16 = struct.unpack_from("<H", sector, 19)[0]
    sectors_per_fat_16 = struct.unpack_from("<H", sector, 22)[0]
    total_sectors_32 = struct.unpack_from("<I", sector, 32)[0]
    sectors_per_fat_32 = struct.unpack_from("<I", sector, 36)[0]
    flags = struct.unpack_from("<H", sector, 40)[0]
    root_cluster = struct.unpack_from("<I", sector, 44)[0]
    fsinfo_sector = struct.unpack_from("<H", sector, 48)[0]

    if (bytes_per_sector not in (512, 1024, 2048, 4096) or not 1 <= sectors_per_cluster <= 128
            or sectors_per_cluster & (sectors_per_cluster - 1) or not reserved_sectors or fat_count not in (1, 2)):
        raise ValueError("Parametros FAT32 invalidos.")
    if root_entry_count != 0 or sectors_per_fat_16 != 0 or sectors_per_fat_32 == 0:
        raise ValueError("Volume nao parece FAT32.")

    total_sectors = total_sectors_16 or total_sectors_32
    active_fat = flags & 0xf if flags & 0x80 else None
    data_sector = reserved_sectors + fat_count * sectors_per_fat_32
    cluster_count = (total_sectors - data_sector) // sectors_per_cluster
    if (not 2 <= root_cluster < cluster_count + 2
            or (active_fat is not None and active_fat >= fat_count)
            or (cluster_count + 2) * 4 > sectors_per_fat_32 * bytes_per_sector):
        raise ValueError("Layout FAT32 inválido.")
    cluster_size = bytes_per_sector * sectors_per_cluster
    fat_offset = reserved_sectors * bytes_per_sector
    data_offset = (reserved_sectors + (fat_count * sectors_per_fat_32)) * bytes_per_sector

    return Fat32VolumeInfo(
        bytes_per_sector=int(bytes_per_sector),
        sectors_per_cluster=int(sectors_per_cluster),
        reserved_sectors=int(reserved_sectors),
        fat_count=int(fat_count),
        sectors_per_fat=int(sectors_per_fat_32),
        root_cluster=int(root_cluster),
        total_sectors=int(total_sectors),
        fsinfo_sector=int(fsinfo_sector),
        fat_offset=int(fat_offset),
        data_offset=int(data_offset),
        cluster_size=int(cluster_size),
        active_fat=active_fat,
    )


def read_boot_sector(stream: BinaryIO) -> Fat32VolumeInfo:
    stream.seek(0)
    return parse_boot_sector(stream.read(512))


def read_fat(stream: BinaryIO, volume_info: Fat32VolumeInfo) -> bytes:
    return read_fat_copies(stream, volume_info)[0][1]


def read_fat_copies(stream: BinaryIO, volume_info: Fat32VolumeInfo) -> list[tuple[int, bytes]]:
    size = volume_info.sectors_per_fat * volume_info.bytes_per_sector
    if size > MAX_FAT_BYTES:
        raise ValueError("FAT32 acima do limite de leitura de metadados.")
    copies = []
    indices = range(volume_info.fat_count) if volume_info.active_fat is None else (volume_info.active_fat,)
    for index in indices:
        stream.seek(volume_info.fat_offset + index * size)
        data = stream.read(size)
        root = fat_entry(data, volume_info.root_cluster) or 0
        cluster_count = (volume_info.total_sectors * volume_info.bytes_per_sector - volume_info.data_offset) // volume_info.cluster_size
        if (len(data) == size and (fat_entry(data, 0) or 0) & 0x0ffffff0 == 0x0ffffff0
                and (2 <= root < cluster_count + 2 or root >= FAT32_EOF)):
            copies.append((index, data))
    if not copies:
        raise ValueError("Nenhuma cópia utilizável da FAT32.")
    return copies


def fat_entry(fat: bytes, cluster: int) -> Optional[int]:
    offset = int(cluster) * 4
    if cluster < 0 or offset + 4 > len(fat):
        return None
    return struct.unpack_from("<I", fat, offset)[0] & 0x0FFFFFFF


def cluster_chain(fat: bytes, start_cluster: int, max_clusters: int = 100000) -> List[int]:
    if start_cluster < 2:
        return []

    chain: List[int] = []
    seen = set()
    current = int(start_cluster)
    while current >= 2 and current not in seen and len(chain) < max_clusters:
        seen.add(current)
        chain.append(current)
        entry = fat_entry(fat, current)
        if entry is None or entry == 0 or entry == FAT32_BAD_CLUSTER or entry >= FAT32_EOF:
            break
        current = int(entry)
    return chain


def is_cluster_free(fat: bytes, cluster: int) -> Optional[bool]:
    entry = fat_entry(fat, cluster)
    if entry is None:
        return None
    return entry == 0


def _read_clusters(
    stream: BinaryIO,
    volume_info: Fat32VolumeInfo,
    clusters: Iterable[int],
    max_bytes: Optional[int] = None,
) -> bytes:
    chunks: List[bytes] = []
    total = 0
    for cluster in clusters:
        end = volume_info.cluster_to_offset(cluster) + volume_info.cluster_size
        if cluster < 2 or end > volume_info.total_sectors * volume_info.bytes_per_sector:
            break
        remaining = None if max_bytes is None else max(max_bytes - total, 0)
        if remaining == 0:
            break
        to_read = volume_info.cluster_size if remaining is None else min(volume_info.cluster_size, remaining)
        stream.seek(volume_info.cluster_to_offset(cluster))
        data = stream.read(to_read)
        chunks.append(data)
        total += len(data)
        if len(data) < to_read:
            break
    return b"".join(chunks)


def _decode_lfn_part(entry: bytes) -> str:
    raw = entry[1:11] + entry[14:26] + entry[28:32]
    chars = []
    for index in range(0, len(raw), 2):
        code_unit = raw[index:index + 2]
        if code_unit in (b"\x00\x00", b"\xff\xff"):
            break
        chars.append(code_unit)
    return b"".join(chars).decode("utf-16le", errors="ignore")


def _decode_short_name(entry: bytes, deleted: bool) -> str:
    raw_name = bytearray(entry[:11])
    if deleted:
        raw_name[0] = ord("_")
    base = bytes(raw_name[:8]).decode("ascii", errors="ignore").strip()
    ext = bytes(raw_name[8:11]).decode("ascii", errors="ignore").strip()
    return f"{base}.{ext}" if ext else base


def parse_directory_entries(data: bytes, parent_path: str = "") -> List[Fat32DirectoryEntry]:
    entries: List[Fat32DirectoryEntry] = []
    lfn_parts: List[tuple[int, str]] = []

    for offset in range(0, len(data) - 31, 32):
        entry = data[offset:offset + 32]
        first_byte = entry[0]
        if first_byte == 0x00:
            break
        attributes = entry[11]
        if first_byte == 0x05:
            entry = bytes([0xE5]) + entry[1:]

        if attributes == 0x0F:
            if first_byte != 0xE5:
                sequence = entry[0] & 0x1F
                lfn_parts.append((sequence, _decode_lfn_part(entry)))
            continue

        if attributes & 0x08:
            lfn_parts.clear()
            continue

        deleted = first_byte == 0xE5
        short_name = _decode_short_name(entry, deleted)
        if lfn_parts and not deleted:
            name = "".join(part for _, part in sorted(lfn_parts, key=lambda item: item[0]))
        else:
            name = short_name
        lfn_parts.clear()

        high = struct.unpack_from("<H", entry, 20)[0]
        low = struct.unpack_from("<H", entry, 26)[0]
        start_cluster = (high << 16) | low
        size = struct.unpack_from("<I", entry, 28)[0]
        is_directory = bool(attributes & 0x10)
        path = f"{parent_path}/{name}" if parent_path else name

        entries.append(Fat32DirectoryEntry(
            name=name,
            short_name=short_name,
            path=path,
            start_cluster=int(start_cluster),
            size=int(size),
            attributes=int(attributes),
            is_deleted=deleted,
            is_directory=is_directory,
            raw_first_byte=int(first_byte),
            parent_path=parent_path,
        ))

    return entries


def iter_directory_entries(
    stream: BinaryIO,
    volume_info: Fat32VolumeInfo,
    fat: bytes,
    start_cluster: Optional[int] = None,
    parent_path: str = "",
    max_depth: int = 16,
    visited: Optional[set[int]] = None,
) -> Iterable[Fat32DirectoryEntry]:
    root = volume_info.root_cluster if start_cluster is None else int(start_cluster)
    if visited is None:
        visited = set()
    if root in visited:
        return
    visited.add(root)
    chain = cluster_chain(fat, root)
    if not chain:
        chain = [root]
    data = _read_clusters(stream, volume_info, chain, max_bytes=MAX_FAT_BYTES)

    for entry in parse_directory_entries(data, parent_path=parent_path):
        yield entry
        if (
            max_depth > 0
            and entry.is_directory
            and not entry.is_deleted
            and entry.name not in (".", "..")
            and entry.start_cluster >= 2
        ):
            yield from iter_directory_entries(
                stream,
                volume_info,
                fat,
                start_cluster=entry.start_cluster,
                parent_path=entry.path,
                max_depth=max_depth - 1,
                visited=visited,
            )


def contiguous_clusters(start_cluster: int, size: int, cluster_size: int) -> List[int]:
    if start_cluster < 2 or size <= 0 or cluster_size <= 0:
        return []
    count = (int(size) + int(cluster_size) - 1) // int(cluster_size)
    return [int(start_cluster) + index for index in range(count)]


def open_binary_stream(source: str) -> BinaryIO:
    if isinstance(source, (io.BufferedIOBase, io.BytesIO)):
        return source
    return open(source, "rb")
