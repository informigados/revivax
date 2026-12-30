"""
RevivaX - exFAT helpers.

Initial parser for exFAT boot metadata, allocation bitmap and directory entry
sets. The first recovery target is contiguous files marked with NoFatChain,
which are common on removable media.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from typing import BinaryIO, Dict, Iterable, List, Optional


EXFAT_EOF = 0xFFFFFFFF
EXFAT_BAD_CLUSTER = 0xFFFFFFF7
EXFAT_ENTRY_FILE = 0x05
EXFAT_ENTRY_STREAM = 0x40
EXFAT_ENTRY_FILENAME = 0x41
EXFAT_ENTRY_BITMAP = 0x01
MAX_METADATA_BYTES = 64 * 1024 * 1024


@dataclass
class ExFatVolumeInfo:
    bytes_per_sector_shift: int
    sectors_per_cluster_shift: int
    fat_offset: int
    fat_length: int
    cluster_heap_offset: int
    cluster_count: int
    root_directory_cluster: int
    fat_count: int
    volume_length: int
    bytes_per_sector: int
    sectors_per_cluster: int
    cluster_size: int
    fat_byte_offset: int
    cluster_heap_byte_offset: int
    active_fat: int = 0

    def cluster_to_offset(self, cluster: int) -> int:
        return self.cluster_heap_byte_offset + ((int(cluster) - 2) * self.cluster_size)


@dataclass
class ExFatDirectoryEntry:
    name: str
    path: str
    start_cluster: int
    size: int
    valid_data_length: int
    attributes: int
    is_deleted: bool
    is_directory: bool
    no_fat_chain: bool
    secondary_count: int
    parent_path: str = ""
    checksum_valid: bool = False


@dataclass
class ExFatAllocationBitmap:
    data: bytes
    start_cluster: int
    size: int

    def is_allocated(self, cluster: int) -> Optional[bool]:
        if cluster < 2:
            return None
        bit_number = int(cluster) - 2
        byte_index = bit_number // 8
        bit_index = bit_number % 8
        if byte_index >= len(self.data):
            return None
        return bool(self.data[byte_index] & (1 << bit_index))

    def analyze_clusters(self, clusters: Iterable[int]) -> Dict[str, object]:
        total_clusters = 0
        free_clusters = 0
        allocated_clusters = 0
        unknown_clusters = 0
        first_allocated_cluster: Optional[int] = None

        for cluster in clusters:
            total_clusters += 1
            allocated = self.is_allocated(cluster)
            if allocated is None:
                unknown_clusters += 1
            elif allocated:
                allocated_clusters += 1
                if first_allocated_cluster is None:
                    first_allocated_cluster = int(cluster)
            else:
                free_clusters += 1

        known_clusters = free_clusters + allocated_clusters
        free_ratio = (free_clusters / known_clusters) if known_clusters else None
        allocated_ratio = (allocated_clusters / known_clusters) if known_clusters else None

        return {
            "bitmap_available": True,
            "total_clusters": total_clusters,
            "free_clusters": free_clusters,
            "allocated_clusters": allocated_clusters,
            "unknown_clusters": unknown_clusters,
            "free_ratio": free_ratio,
            "allocated_ratio": allocated_ratio,
            "all_known_clusters_free": bool(known_clusters and allocated_clusters == 0),
            "has_allocated_clusters": allocated_clusters > 0,
            "first_allocated_cluster": first_allocated_cluster,
        }


def parse_boot_sector(sector: bytes) -> ExFatVolumeInfo:
    if len(sector) < 512:
        raise ValueError("Boot sector exFAT invalido ou incompleto.")
    if sector[3:11] != b"EXFAT   ":
        raise ValueError("Volume nao reporta assinatura exFAT.")
    if sector[510:512] != b"\x55\xaa":
        raise ValueError("Boot sector sem assinatura 0x55AA.")

    volume_length = struct.unpack_from("<Q", sector, 72)[0]
    fat_offset = struct.unpack_from("<I", sector, 80)[0]
    fat_length = struct.unpack_from("<I", sector, 84)[0]
    cluster_heap_offset = struct.unpack_from("<I", sector, 88)[0]
    cluster_count = struct.unpack_from("<I", sector, 92)[0]
    root_directory_cluster = struct.unpack_from("<I", sector, 96)[0]
    bytes_per_sector_shift = sector[108]
    sectors_per_cluster_shift = sector[109]
    fat_count = sector[110]
    active_fat = struct.unpack_from("<H", sector, 106)[0] & 1 if fat_count == 2 else 0

    if not 9 <= bytes_per_sector_shift <= 12 or sectors_per_cluster_shift > 25 - bytes_per_sector_shift:
        raise ValueError("Parametros exFAT invalidos.")
    if (fat_offset <= 0 or fat_length <= 0 or fat_count not in (1, 2)
            or cluster_heap_offset < fat_offset + fat_length * fat_count
            or not 2 <= root_directory_cluster < cluster_count + 2
            or cluster_heap_offset + (cluster_count << sectors_per_cluster_shift) > volume_length):
        raise ValueError("Layout exFAT invalido.")

    bytes_per_sector = 1 << bytes_per_sector_shift
    sectors_per_cluster = 1 << sectors_per_cluster_shift
    cluster_size = bytes_per_sector * sectors_per_cluster

    return ExFatVolumeInfo(
        bytes_per_sector_shift=int(bytes_per_sector_shift),
        sectors_per_cluster_shift=int(sectors_per_cluster_shift),
        fat_offset=int(fat_offset),
        fat_length=int(fat_length),
        cluster_heap_offset=int(cluster_heap_offset),
        cluster_count=int(cluster_count),
        root_directory_cluster=int(root_directory_cluster),
        fat_count=int(fat_count),
        volume_length=int(volume_length),
        bytes_per_sector=int(bytes_per_sector),
        sectors_per_cluster=int(sectors_per_cluster),
        cluster_size=int(cluster_size),
        fat_byte_offset=int(fat_offset * bytes_per_sector),
        cluster_heap_byte_offset=int(cluster_heap_offset * bytes_per_sector),
        active_fat=active_fat,
    )


def read_boot_sector(stream: BinaryIO) -> ExFatVolumeInfo:
    stream.seek(0)
    return parse_boot_sector(stream.read(512))


def read_fat(stream: BinaryIO, volume_info: ExFatVolumeInfo) -> bytes:
    size = volume_info.fat_length * volume_info.bytes_per_sector
    if size > MAX_METADATA_BYTES:
        raise ValueError("FAT exFAT acima do limite de leitura de metadados.")
    stream.seek(volume_info.fat_byte_offset + volume_info.active_fat * size)
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("FAT exFAT incompleta.")
    return data


def fat_entry(fat: bytes, cluster: int) -> Optional[int]:
    offset = int(cluster) * 4
    if cluster < 0 or offset + 4 > len(fat):
        return None
    return struct.unpack_from("<I", fat, offset)[0]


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
        if entry is None or entry == 0 or entry == EXFAT_BAD_CLUSTER or entry >= EXFAT_EOF:
            break
        current = int(entry)
    return chain


def contiguous_clusters(start_cluster: int, size: int, cluster_size: int) -> List[int]:
    if start_cluster < 2 or size <= 0 or cluster_size <= 0:
        return []
    count = (int(size) + int(cluster_size) - 1) // int(cluster_size)
    return [int(start_cluster) + index for index in range(count)]


def _read_clusters(
    stream: BinaryIO,
    volume_info: ExFatVolumeInfo,
    clusters: Iterable[int],
    max_bytes: Optional[int] = None,
) -> bytes:
    chunks: List[bytes] = []
    total = 0
    for cluster in clusters:
        if not 2 <= cluster < volume_info.cluster_count + 2:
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


def _entry_kind(entry_type: int) -> int:
    return entry_type & 0x7F


def _entry_deleted(entry_type: int) -> bool:
    return not bool(entry_type & 0x80)


def entry_set_checksum(data: bytes, *, deleted=False) -> int:
    checksum = 0
    for index, value in enumerate(data):
        if index in (2, 3):
            continue
        if deleted and index % 32 == 0:
            value |= 0x80
        checksum = (((checksum >> 1) | (checksum << 15)) + value) & 0xffff
    return checksum


def parse_directory_entries(data: bytes, parent_path: str = "") -> List[ExFatDirectoryEntry]:
    entries: List[ExFatDirectoryEntry] = []
    index = 0

    while index + 32 <= len(data):
        entry = data[index:index + 32]
        entry_type = entry[0]
        if entry_type == 0x00:
            break

        if _entry_kind(entry_type) != EXFAT_ENTRY_FILE:
            index += 32
            continue

        secondary_count = entry[1]
        set_end = index + ((secondary_count + 1) * 32)
        if secondary_count < 2 or set_end > len(data):
            index += 32
            continue

        deleted = _entry_deleted(entry_type)
        expected, = struct.unpack_from("<H", entry, 2)
        checksum_valid = entry_set_checksum(data[index:set_end], deleted=deleted) == expected
        if not deleted and not checksum_valid:
            index = set_end
            continue
        attributes = struct.unpack_from("<H", entry, 4)[0]
        is_directory = bool(attributes & 0x10)
        stream_entry = None
        name_parts: List[str] = []

        for sec_index in range(index + 32, set_end, 32):
            secondary = data[sec_index:sec_index + 32]
            secondary_kind = _entry_kind(secondary[0])
            if secondary_kind == EXFAT_ENTRY_STREAM and sec_index == index + 32:
                stream_entry = secondary
            elif secondary_kind == EXFAT_ENTRY_FILENAME:
                raw_name = secondary[2:32]
                part = raw_name.decode("utf-16le", errors="ignore").rstrip("\x00\uffff")
                name_parts.append(part)

        if stream_entry is not None:
            general_flags = stream_entry[1]
            name_length = stream_entry[3]
            valid_data_length = struct.unpack_from("<Q", stream_entry, 8)[0]
            start_cluster = struct.unpack_from("<I", stream_entry, 20)[0]
            data_length = struct.unpack_from("<Q", stream_entry, 24)[0]
            if not 0 < name_length <= 255 or not name_parts or valid_data_length > data_length:
                index = set_end
                continue
            name = "".join(name_parts)[:name_length]
            path = f"{parent_path}/{name}" if parent_path else name
            entries.append(ExFatDirectoryEntry(
                name=name,
                path=path,
                start_cluster=int(start_cluster),
                size=int(data_length),
                valid_data_length=int(valid_data_length),
                attributes=int(attributes),
                is_deleted=deleted,
                is_directory=is_directory,
                no_fat_chain=bool(general_flags & 0x02),
                secondary_count=int(secondary_count),
                parent_path=parent_path,
                checksum_valid=checksum_valid,
            ))

        index = set_end

    return entries


def parse_allocation_bitmap_entries(data: bytes, active_fat=0) -> List[tuple[int, int]]:
    bitmaps: List[tuple[int, int]] = []
    for offset in range(0, len(data) - 31, 32):
        entry = data[offset:offset + 32]
        if entry[0] == 0x00:
            break
        if entry[0] != 0x80 | EXFAT_ENTRY_BITMAP or entry[1] & 1 != active_fat:
            continue
        start_cluster = struct.unpack_from("<I", entry, 20)[0]
        size = struct.unpack_from("<Q", entry, 24)[0]
        if start_cluster >= 2 and size > 0:
            bitmaps.append((int(start_cluster), int(size)))
    return bitmaps


def read_allocation_bitmap(
    stream: BinaryIO,
    volume_info: ExFatVolumeInfo,
    root_directory_data: bytes,
    fat: bytes,
) -> Optional[ExFatAllocationBitmap]:
    bitmap_entries = parse_allocation_bitmap_entries(root_directory_data, volume_info.active_fat)
    if not bitmap_entries:
        return None
    start_cluster, size = bitmap_entries[0]
    if not (volume_info.cluster_count + 7) // 8 <= size <= MAX_METADATA_BYTES:
        return None
    if size > (volume_info.cluster_count + 2 - start_cluster) * volume_info.cluster_size:
        return None
    clusters = cluster_chain(fat, start_cluster)
    data = _read_clusters(stream, volume_info, clusters, max_bytes=size)
    if len(data) != size:
        return None
    return ExFatAllocationBitmap(data=data, start_cluster=start_cluster, size=size)


def read_root_directory(stream: BinaryIO, volume_info: ExFatVolumeInfo, fat: bytes) -> bytes:
    chain = cluster_chain(fat, volume_info.root_directory_cluster)
    if not chain:
        chain = [volume_info.root_directory_cluster]
    return _read_clusters(stream, volume_info, chain, max_bytes=MAX_METADATA_BYTES)


def iter_directory_entries(
    stream: BinaryIO,
    volume_info: ExFatVolumeInfo,
    fat: bytes,
    root_directory_data: Optional[bytes] = None,
) -> Iterable[ExFatDirectoryEntry]:
    data = root_directory_data if root_directory_data is not None else read_root_directory(stream, volume_info, fat)
    seen = {volume_info.root_directory_cluster}
    stack = [iter(parse_directory_entries(data))]
    budget = MAX_METADATA_BYTES
    while stack:
        entry = next(stack[-1], None)
        if entry is None:
            stack.pop()
            continue
        yield entry
        if (entry.is_deleted or not entry.is_directory or entry.start_cluster in seen
                or not 0 < entry.size <= budget or len(stack) >= 64
                or not 2 <= entry.start_cluster < volume_info.cluster_count + 2):
            continue
        seen.add(entry.start_cluster)
        if entry.no_fat_chain:
            available = (volume_info.cluster_count + 2 - entry.start_cluster) * volume_info.cluster_size
            if entry.size > available:
                continue
            children = contiguous_clusters(entry.start_cluster, entry.size, volume_info.cluster_size)
        else:
            children = cluster_chain(fat, entry.start_cluster)
        data = _read_clusters(stream, volume_info, children, max_bytes=entry.size)
        budget -= len(data)
        if data:
            stack.append(iter(parse_directory_entries(data, parent_path=entry.path)))


def open_binary_stream(source: str) -> BinaryIO:
    if isinstance(source, (io.BufferedIOBase, io.BytesIO)):
        return source
    return open(source, "rb")
