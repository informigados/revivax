"""
RevivaX - Minimal NTFS helpers
Leitura suficiente de NTFS para localizar arquivos deletados por pasta via $MFT.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import BinaryIO, Dict, Iterable, List, Optional


@dataclass
class NtfsVolumeInfo:
    bytes_per_sector: int
    sectors_per_cluster: int
    cluster_size: int
    mft_lcn: int
    mft_record_size: int
    index_record_size: int


@dataclass
class NtfsDataRun:
    lcn: Optional[int]
    length_clusters: int


@dataclass
class NtfsStandardInformation:
    created_time: Optional[str] = None
    modified_time: Optional[str] = None
    mft_modified_time: Optional[str] = None
    accessed_time: Optional[str] = None
    file_attributes: int = 0


@dataclass
class NtfsDataStream:
    name: str = ""
    size: int = 0
    allocated_size: int = 0
    initialized_size: int = 0
    data_runs: List[NtfsDataRun] = field(default_factory=list)
    resident_data: Optional[bytes] = None
    is_resident: bool = False
    is_compressed: bool = False
    is_sparse: bool = False
    is_encrypted: bool = False
    source_record_numbers: List[int] = field(default_factory=list)


@dataclass
class NtfsAttributeListEntry:
    attr_type: int
    name: str
    lowest_vcn: int
    record_reference: int
    attribute_id: int


@dataclass
class NtfsClusterBitmap:
    """In-memory view of the NTFS $Bitmap allocation map."""

    data: bytes
    source_record: int
    stream_size: int

    def is_allocated(self, lcn: int) -> Optional[bool]:
        if lcn < 0:
            return None
        byte_index = lcn // 8
        if byte_index >= len(self.data):
            return None
        bit_index = lcn % 8
        return bool(self.data[byte_index] & (1 << bit_index))

    def analyze_runs(self, runs: Iterable["NtfsDataRun"]) -> Dict[str, object]:
        total_clusters = 0
        disk_clusters = 0
        sparse_clusters = 0
        free_clusters = 0
        allocated_clusters = 0
        unknown_clusters = 0
        first_allocated_lcn: Optional[int] = None

        for run in runs:
            length = max(int(run.length_clusters or 0), 0)
            if length <= 0:
                continue
            total_clusters += length
            if run.lcn is None:
                sparse_clusters += length
                continue

            disk_clusters += length
            for cluster_offset in range(length):
                lcn = int(run.lcn) + cluster_offset
                allocated = self.is_allocated(lcn)
                if allocated is None:
                    unknown_clusters += 1
                elif allocated:
                    allocated_clusters += 1
                    if first_allocated_lcn is None:
                        first_allocated_lcn = lcn
                else:
                    free_clusters += 1

        known_clusters = free_clusters + allocated_clusters
        free_ratio = (free_clusters / known_clusters) if known_clusters else None
        allocated_ratio = (allocated_clusters / known_clusters) if known_clusters else None

        return {
            "bitmap_available": True,
            "total_clusters": total_clusters,
            "disk_clusters": disk_clusters,
            "sparse_clusters": sparse_clusters,
            "free_clusters": free_clusters,
            "allocated_clusters": allocated_clusters,
            "unknown_clusters": unknown_clusters,
            "free_ratio": free_ratio,
            "allocated_ratio": allocated_ratio,
            "all_known_clusters_free": bool(known_clusters and allocated_clusters == 0),
            "has_allocated_clusters": allocated_clusters > 0,
            "first_allocated_lcn": first_allocated_lcn,
        }


@dataclass
class NtfsUsnJournalRecord:
    record_length: int
    major_version: int
    minor_version: int
    file_reference: int
    parent_reference: int
    usn: int
    timestamp: Optional[str]
    reason: int
    reason_flags: List[str]
    file_attributes: int
    name: str

    def to_metadata(self) -> Dict[str, object]:
        return {
            "record_length": self.record_length,
            "major_version": self.major_version,
            "minor_version": self.minor_version,
            "file_reference": self.file_reference,
            "parent_reference": self.parent_reference,
            "usn": self.usn,
            "timestamp": self.timestamp,
            "reason": self.reason,
            "reason_flags": list(self.reason_flags),
            "file_attributes": self.file_attributes,
            "name": self.name,
        }


@dataclass
class NtfsRecord:
    number: int
    name: str = ""
    parent_reference: Optional[int] = None
    is_directory: bool = False
    is_in_use: bool = False
    size: int = 0
    allocated_size: int = 0
    data_runs: List[NtfsDataRun] = field(default_factory=list)
    resident_data: Optional[bytes] = None
    data_streams: List[NtfsDataStream] = field(default_factory=list)
    attribute_list: List[NtfsAttributeListEntry] = field(default_factory=list)
    standard_information: Optional[NtfsStandardInformation] = None
    record_offset: int = 0
    full_path: str = ""


def parse_boot_sector(sector: bytes) -> NtfsVolumeInfo:
    if len(sector) < 80:
        raise ValueError("Boot sector NTFS inválido ou incompleto.")

    if sector[3:11] != b"NTFS    ":
        raise ValueError("O volume não reporta assinatura NTFS.")

    bytes_per_sector = struct.unpack_from("<H", sector, 11)[0]
    sectors_per_cluster = sector[13]
    cluster_size = bytes_per_sector * sectors_per_cluster
    mft_lcn = struct.unpack_from("<Q", sector, 48)[0]

    record_size_raw = struct.unpack_from("<b", sector, 64)[0]
    if record_size_raw < 0:
        mft_record_size = 1 << (-record_size_raw)
    else:
        mft_record_size = record_size_raw * cluster_size

    index_size_raw = struct.unpack_from("<b", sector, 68)[0]
    if index_size_raw < 0:
        index_record_size = 1 << (-index_size_raw)
    else:
        index_record_size = index_size_raw * cluster_size

    if bytes_per_sector <= 0 or cluster_size <= 0 or mft_record_size <= 0:
        raise ValueError("Parâmetros NTFS inválidos no boot sector.")

    return NtfsVolumeInfo(
        bytes_per_sector=bytes_per_sector,
        sectors_per_cluster=sectors_per_cluster,
        cluster_size=cluster_size,
        mft_lcn=mft_lcn,
        mft_record_size=mft_record_size,
        index_record_size=index_record_size,
    )


def apply_update_sequence(record: bytes, bytes_per_sector: int) -> bytes:
    fixed = bytearray(record)
    usa_offset = struct.unpack_from("<H", fixed, 4)[0]
    usa_count = struct.unpack_from("<H", fixed, 6)[0]

    if usa_offset == 0 or usa_count <= 1:
        return bytes(fixed)

    usa_size = usa_count * 2
    if usa_offset + usa_size > len(fixed):
        raise ValueError("Update Sequence Array fora do record NTFS.")

    usa = fixed[usa_offset:usa_offset + usa_size]
    sequence_number = usa[:2]
    replacements = [usa[i:i + 2] for i in range(2, len(usa), 2)]

    for index, replacement in enumerate(replacements, start=1):
        end = (bytes_per_sector * index) - 2
        if end + 2 > len(fixed):
            break
        if fixed[end:end + 2] != sequence_number:
            raise ValueError("Falha ao validar fixup sequence de record NTFS.")
        fixed[end:end + 2] = replacement

    return bytes(fixed)


def decode_runlist(runlist: bytes) -> List[NtfsDataRun]:
    runs: List[NtfsDataRun] = []
    cursor = 0
    current_lcn = 0

    while cursor < len(runlist):
        header = runlist[cursor]
        cursor += 1
        if header == 0:
            break

        length_size = header & 0x0F
        offset_size = (header >> 4) & 0x0F
        if length_size == 0 or cursor + length_size + offset_size > len(runlist):
            break

        run_length = int.from_bytes(runlist[cursor:cursor + length_size], "little", signed=False)
        cursor += length_size

        run_offset = 0
        if offset_size:
            raw_offset = runlist[cursor:cursor + offset_size]
            sign_fill = b"\xff" if raw_offset[-1] & 0x80 else b"\x00"
            run_offset = int.from_bytes(raw_offset + sign_fill * (8 - offset_size), "little", signed=True)
            cursor += offset_size

        if offset_size == 0:
            runs.append(NtfsDataRun(lcn=None, length_clusters=run_length))
            continue

        current_lcn += run_offset
        runs.append(NtfsDataRun(lcn=current_lcn, length_clusters=run_length))

    return runs


def filetime_to_iso(filetime: int) -> Optional[str]:
    if filetime <= 0:
        return None
    try:
        unix_seconds = (filetime - 116444736000000000) / 10_000_000
        if unix_seconds < 0:
            return None
        return datetime.fromtimestamp(unix_seconds, tz=timezone.utc).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def _decode_attr_name(fixed: bytes, cursor: int, attr_length: int, name_length: int) -> str:
    if not name_length:
        return ""
    name_offset = struct.unpack_from("<H", fixed, cursor + 10)[0]
    start = cursor + name_offset
    end = start + (name_length * 2)
    if start < cursor or end > cursor + attr_length or end > len(fixed):
        return ""
    return fixed[start:end].decode("utf-16le", errors="ignore")


def _attribute_flags(fixed: bytes, cursor: int) -> Dict[str, bool]:
    flags = struct.unpack_from("<H", fixed, cursor + 12)[0]
    return {
        "is_compressed": bool(flags & 0x0001),
        "is_encrypted": bool(flags & 0x4000),
        "is_sparse": bool(flags & 0x8000),
    }


def _parse_standard_information(value: bytes) -> Optional[NtfsStandardInformation]:
    if len(value) < 36:
        return None
    return NtfsStandardInformation(
        created_time=filetime_to_iso(struct.unpack_from("<Q", value, 0)[0]),
        modified_time=filetime_to_iso(struct.unpack_from("<Q", value, 8)[0]),
        mft_modified_time=filetime_to_iso(struct.unpack_from("<Q", value, 16)[0]),
        accessed_time=filetime_to_iso(struct.unpack_from("<Q", value, 24)[0]),
        file_attributes=struct.unpack_from("<I", value, 32)[0],
    )


def _parse_attribute_list(value: bytes) -> List[NtfsAttributeListEntry]:
    entries: List[NtfsAttributeListEntry] = []
    cursor = 0

    while cursor + 26 <= len(value):
        attr_type = struct.unpack_from("<I", value, cursor)[0]
        if attr_type == 0:
            break

        entry_length = struct.unpack_from("<H", value, cursor + 4)[0]
        if entry_length < 26 or cursor + entry_length > len(value):
            break

        name_length = value[cursor + 6]
        name_offset = value[cursor + 7]
        lowest_vcn = struct.unpack_from("<Q", value, cursor + 8)[0]
        record_reference = struct.unpack_from("<Q", value, cursor + 16)[0] & 0x0000FFFFFFFFFFFF
        attribute_id = struct.unpack_from("<H", value, cursor + 24)[0]

        name = ""
        if name_length:
            name_start = cursor + name_offset
            name_end = name_start + (name_length * 2)
            if cursor <= name_start <= name_end <= cursor + entry_length:
                name = value[name_start:name_end].decode("utf-16le", errors="ignore")

        entries.append(NtfsAttributeListEntry(
            attr_type=int(attr_type),
            name=name,
            lowest_vcn=int(lowest_vcn),
            record_reference=int(record_reference),
            attribute_id=int(attribute_id),
        ))
        cursor += entry_length

    return entries


def _select_default_stream(record: NtfsRecord) -> None:
    if not record.data_streams:
        return
    default_stream = next((stream for stream in record.data_streams if not stream.name), record.data_streams[0])
    record.size = int(default_stream.size)
    record.allocated_size = int(default_stream.allocated_size)
    record.data_runs = list(default_stream.data_runs)
    record.resident_data = default_stream.resident_data


def _stream_identity(stream: NtfsDataStream) -> tuple:
    return (
        stream.name,
        bool(stream.is_resident),
        bool(stream.is_compressed),
        bool(stream.is_sparse),
        bool(stream.is_encrypted),
    )


def _merge_data_stream(target: NtfsDataStream, extra: NtfsDataStream) -> None:
    target.size = max(int(target.size or 0), int(extra.size or 0))
    target.allocated_size = max(int(target.allocated_size or 0), int(extra.allocated_size or 0))
    target.initialized_size = max(int(target.initialized_size or 0), int(extra.initialized_size or 0))
    target.data_runs.extend(extra.data_runs)
    if target.resident_data is None and extra.resident_data is not None:
        target.resident_data = extra.resident_data
    target.is_resident = target.is_resident and extra.is_resident
    target.is_compressed = target.is_compressed or extra.is_compressed
    target.is_sparse = target.is_sparse or extra.is_sparse
    target.is_encrypted = target.is_encrypted or extra.is_encrypted
    for source_record_number in extra.source_record_numbers:
        if source_record_number not in target.source_record_numbers:
            target.source_record_numbers.append(source_record_number)


def merge_attribute_list_data_streams(records: Dict[int, NtfsRecord]) -> None:
    """Attach $DATA streams stored in NTFS extension records to their base record."""

    for base_record in list(records.values()):
        if not base_record.attribute_list:
            continue

        for entry in base_record.attribute_list:
            if entry.attr_type != 0x80 or entry.record_reference == base_record.number:
                continue

            extension_record = records.get(entry.record_reference)
            if extension_record is None:
                continue

            for extension_stream in extension_record.data_streams:
                if extension_stream.name != entry.name:
                    continue

                matching_stream = next(
                    (
                        stream for stream in base_record.data_streams
                        if _stream_identity(stream) == _stream_identity(extension_stream)
                    ),
                    None,
                )
                if matching_stream is None:
                    base_record.data_streams.append(extension_stream)
                else:
                    _merge_data_stream(matching_stream, extension_stream)

        _select_default_stream(base_record)


def _read_data_runs(
    stream: BinaryIO,
    volume_info: NtfsVolumeInfo,
    data_runs: Iterable[NtfsDataRun],
    expected_size: int,
    max_bytes: int,
) -> bytes:
    if expected_size < 0 or expected_size > max_bytes:
        raise ValueError("Stream NTFS grande demais para leitura em memória.")

    chunks: List[bytes] = []
    bytes_read = 0
    for run in data_runs:
        length_clusters = max(int(run.length_clusters or 0), 0)
        if length_clusters <= 0:
            continue

        run_bytes = length_clusters * volume_info.cluster_size
        remaining = expected_size - bytes_read
        if remaining <= 0:
            break
        to_read = min(run_bytes, remaining)

        if run.lcn is None:
            chunks.append(b"\x00" * to_read)
            bytes_read += to_read
            continue

        stream.seek(int(run.lcn) * volume_info.cluster_size)
        data = stream.read(to_read)
        chunks.append(data)
        bytes_read += len(data)
        if len(data) < to_read:
            break

    return b"".join(chunks)[:expected_size]


def load_cluster_bitmap(
    stream: BinaryIO,
    volume_info: NtfsVolumeInfo,
    records: Dict[int, NtfsRecord],
    max_bytes: int = 256 * 1024 * 1024,
) -> Optional[NtfsClusterBitmap]:
    """Load NTFS $Bitmap when it is small enough for direct analysis."""

    bitmap_record = records.get(6)
    if bitmap_record is None or bitmap_record.name.casefold() != "$bitmap":
        bitmap_record = next(
            (record for record in records.values() if record.name.casefold() == "$bitmap"),
            None,
        )
    if bitmap_record is None:
        return None

    bitmap_stream = next((data_stream for data_stream in bitmap_record.data_streams if not data_stream.name), None)
    if bitmap_stream is None:
        return None

    stream_size = int(bitmap_stream.size or 0)
    if stream_size <= 0 or stream_size > max_bytes:
        return None

    if bitmap_stream.resident_data is not None:
        data = bitmap_stream.resident_data[:stream_size]
    elif bitmap_stream.data_runs:
        data = _read_data_runs(stream, volume_info, bitmap_stream.data_runs, stream_size, max_bytes)
    else:
        return None

    if not data:
        return None

    return NtfsClusterBitmap(
        data=data,
        source_record=bitmap_record.number,
        stream_size=stream_size,
    )


USN_REASON_FLAGS = {
    0x00000001: "DATA_OVERWRITE",
    0x00000002: "DATA_EXTEND",
    0x00000004: "DATA_TRUNCATION",
    0x00000010: "NAMED_DATA_OVERWRITE",
    0x00000020: "NAMED_DATA_EXTEND",
    0x00000040: "NAMED_DATA_TRUNCATION",
    0x00000100: "FILE_CREATE",
    0x00000200: "FILE_DELETE",
    0x00000400: "EA_CHANGE",
    0x00000800: "SECURITY_CHANGE",
    0x00001000: "RENAME_OLD_NAME",
    0x00002000: "RENAME_NEW_NAME",
    0x00004000: "INDEXABLE_CHANGE",
    0x00008000: "BASIC_INFO_CHANGE",
    0x00010000: "HARD_LINK_CHANGE",
    0x00020000: "COMPRESSION_CHANGE",
    0x00040000: "ENCRYPTION_CHANGE",
    0x00080000: "OBJECT_ID_CHANGE",
    0x00100000: "REPARSE_POINT_CHANGE",
    0x00200000: "STREAM_CHANGE",
    0x00400000: "TRANSACTED_CHANGE",
    0x80000000: "CLOSE",
}


def decode_usn_reason(reason: int) -> List[str]:
    return [name for bit, name in USN_REASON_FLAGS.items() if reason & bit]


def parse_usn_journal(data: bytes, max_records: int = 100000) -> List[NtfsUsnJournalRecord]:
    records: List[NtfsUsnJournalRecord] = []
    cursor = 0

    while cursor + 8 <= len(data) and len(records) < max_records:
        record_length = struct.unpack_from("<I", data, cursor)[0]
        if record_length == 0:
            cursor += 8
            continue
        if record_length < 60 or cursor + record_length > len(data):
            cursor += 8
            continue

        major_version = struct.unpack_from("<H", data, cursor + 4)[0]
        minor_version = struct.unpack_from("<H", data, cursor + 6)[0]

        try:
            if major_version == 2:
                file_reference = struct.unpack_from("<Q", data, cursor + 8)[0] & 0x0000FFFFFFFFFFFF
                parent_reference = struct.unpack_from("<Q", data, cursor + 16)[0] & 0x0000FFFFFFFFFFFF
                usn = struct.unpack_from("<q", data, cursor + 24)[0]
                timestamp = filetime_to_iso(struct.unpack_from("<Q", data, cursor + 32)[0])
                reason = struct.unpack_from("<I", data, cursor + 40)[0]
                file_attributes = struct.unpack_from("<I", data, cursor + 52)[0]
                name_length = struct.unpack_from("<H", data, cursor + 56)[0]
                name_offset = struct.unpack_from("<H", data, cursor + 58)[0]
            elif major_version == 3 and record_length >= 76:
                file_reference = int.from_bytes(data[cursor + 8:cursor + 24], "little") & 0x0000FFFFFFFFFFFF
                parent_reference = int.from_bytes(data[cursor + 24:cursor + 40], "little") & 0x0000FFFFFFFFFFFF
                usn = struct.unpack_from("<q", data, cursor + 40)[0]
                timestamp = filetime_to_iso(struct.unpack_from("<Q", data, cursor + 48)[0])
                reason = struct.unpack_from("<I", data, cursor + 56)[0]
                file_attributes = struct.unpack_from("<I", data, cursor + 68)[0]
                name_length = struct.unpack_from("<H", data, cursor + 72)[0]
                name_offset = struct.unpack_from("<H", data, cursor + 74)[0]
            else:
                cursor += record_length
                continue

            name_start = cursor + name_offset
            name_end = name_start + name_length
            if name_start < cursor or name_end > cursor + record_length:
                cursor += record_length
                continue

            name = data[name_start:name_end].decode("utf-16le", errors="ignore")
            records.append(NtfsUsnJournalRecord(
                record_length=int(record_length),
                major_version=int(major_version),
                minor_version=int(minor_version),
                file_reference=int(file_reference),
                parent_reference=int(parent_reference),
                usn=int(usn),
                timestamp=timestamp,
                reason=int(reason),
                reason_flags=decode_usn_reason(int(reason)),
                file_attributes=int(file_attributes),
                name=name,
            ))
        except (struct.error, UnicodeDecodeError, ValueError):
            pass

        cursor += record_length

    return records


def load_usn_journal(
    stream: BinaryIO,
    volume_info: NtfsVolumeInfo,
    records: Dict[int, NtfsRecord],
    max_bytes: int = 64 * 1024 * 1024,
    max_records: int = 100000,
) -> List[NtfsUsnJournalRecord]:
    """Load and parse $Extend\\$UsnJrnl:$J when it is within a safe size limit."""

    journal_record = next(
        (record for record in records.values() if record.name.casefold() == "$usnjrnl"),
        None,
    )
    if journal_record is None:
        return []

    journal_stream = next(
        (data_stream for data_stream in journal_record.data_streams if data_stream.name.casefold() == "$j"),
        None,
    )
    if journal_stream is None:
        return []

    stream_size = int(journal_stream.size or 0)
    if stream_size <= 0 or stream_size > max_bytes:
        return []

    if journal_stream.resident_data is not None:
        data = journal_stream.resident_data[:stream_size]
    elif journal_stream.data_runs:
        data = _read_data_runs(stream, volume_info, journal_stream.data_runs, stream_size, max_bytes)
    else:
        return []

    return parse_usn_journal(data, max_records=max_records)


def parse_file_record(record: bytes, volume_info: NtfsVolumeInfo, record_number: int, record_offset: int = 0) -> Optional[NtfsRecord]:
    if len(record) < volume_info.mft_record_size or record[:4] != b"FILE":
        return None

    fixed = apply_update_sequence(record, volume_info.bytes_per_sector)
    flags = struct.unpack_from("<H", fixed, 22)[0]
    first_attr_offset = struct.unpack_from("<H", fixed, 20)[0]

    parsed = NtfsRecord(
        number=record_number,
        is_in_use=bool(flags & 0x0001),
        is_directory=bool(flags & 0x0002),
        record_offset=record_offset,
    )

    best_name_score = -1
    cursor = first_attr_offset

    while cursor + 8 <= len(fixed):
        attr_type = struct.unpack_from("<I", fixed, cursor)[0]
        if attr_type == 0xFFFFFFFF:
            break

        attr_length = struct.unpack_from("<I", fixed, cursor + 4)[0]
        if attr_length <= 0 or cursor + attr_length > len(fixed):
            break

        non_resident = fixed[cursor + 8]
        name_length = fixed[cursor + 9]
        attr_name = _decode_attr_name(fixed, cursor, attr_length, name_length)
        attr_flags = _attribute_flags(fixed, cursor)

        if attr_type == 0x10 and non_resident == 0:
            value_length = struct.unpack_from("<I", fixed, cursor + 16)[0]
            value_offset = struct.unpack_from("<H", fixed, cursor + 20)[0]
            start = cursor + value_offset
            end = start + value_length
            if end <= len(fixed):
                parsed.standard_information = _parse_standard_information(bytes(fixed[start:end]))

        if attr_type == 0x20 and non_resident == 0:
            value_length = struct.unpack_from("<I", fixed, cursor + 16)[0]
            value_offset = struct.unpack_from("<H", fixed, cursor + 20)[0]
            start = cursor + value_offset
            end = start + value_length
            if end <= len(fixed):
                parsed.attribute_list.extend(_parse_attribute_list(bytes(fixed[start:end])))

        if attr_type == 0x30 and non_resident == 0:
            value_length = struct.unpack_from("<I", fixed, cursor + 16)[0]
            value_offset = struct.unpack_from("<H", fixed, cursor + 20)[0]
            start = cursor + value_offset
            end = start + value_length
            if end <= len(fixed) and value_length >= 66:
                value = fixed[start:end]
                parent_reference = struct.unpack_from("<Q", value, 0)[0] & 0x0000FFFFFFFFFFFF
                allocated_size = struct.unpack_from("<Q", value, 40)[0]
                real_size = struct.unpack_from("<Q", value, 48)[0]
                file_flags = struct.unpack_from("<I", value, 56)[0]
                file_name_length = value[64]
                namespace = value[65]
                name_start = 66
                name_end = name_start + (file_name_length * 2)
                if name_end <= len(value):
                    try:
                        file_name = value[name_start:name_end].decode("utf-16le", errors="ignore")
                    except UnicodeDecodeError:
                        file_name = ""
                    score = 0 if namespace == 2 else 10
                    score += len(file_name)
                    if score > best_name_score:
                        parsed.name = file_name
                        parsed.parent_reference = int(parent_reference)
                        parsed.allocated_size = int(allocated_size)
                        parsed.size = int(real_size)
                        parsed.is_directory = bool(file_flags & 0x10000000) or parsed.is_directory
                        best_name_score = score

        if attr_type == 0x80:
            if non_resident == 0:
                value_length = struct.unpack_from("<I", fixed, cursor + 16)[0]
                value_offset = struct.unpack_from("<H", fixed, cursor + 20)[0]
                start = cursor + value_offset
                end = start + value_length
                if end <= len(fixed):
                    parsed.data_streams.append(NtfsDataStream(
                        name=attr_name,
                        size=int(value_length),
                        allocated_size=int(value_length),
                        initialized_size=int(value_length),
                        resident_data=bytes(fixed[start:end]),
                        is_resident=True,
                        source_record_numbers=[record_number],
                        **attr_flags,
                    ))
            else:
                run_offset = struct.unpack_from("<H", fixed, cursor + 32)[0]
                data_size = struct.unpack_from("<Q", fixed, cursor + 48)[0]
                allocated_size = struct.unpack_from("<Q", fixed, cursor + 40)[0]
                initialized_size = struct.unpack_from("<Q", fixed, cursor + 56)[0]
                run_start = cursor + run_offset
                run_end = cursor + attr_length
                if run_start < run_end <= len(fixed):
                    parsed.data_streams.append(NtfsDataStream(
                        name=attr_name,
                        size=int(data_size),
                        allocated_size=int(allocated_size),
                        initialized_size=int(initialized_size),
                        data_runs=decode_runlist(bytes(fixed[run_start:run_end])),
                        is_resident=False,
                        source_record_numbers=[record_number],
                        **attr_flags,
                    ))

        cursor += attr_length
        if name_length and cursor % 8:
            cursor += 8 - (cursor % 8)

    _select_default_stream(parsed)
    return parsed if parsed.name or parsed.attribute_list or parsed.data_streams or parsed.number in (0, 5) else None


def iter_mft_records(
    stream: BinaryIO,
    volume_info: NtfsVolumeInfo,
    max_records: Optional[int] = None,
    stop_after_invalid: int = 128,
) -> Iterable[NtfsRecord]:
    mft_offset = volume_info.mft_lcn * volume_info.cluster_size
    invalid_streak = 0
    record_number = 0

    while max_records is None or record_number < max_records:
        record_offset = mft_offset + (record_number * volume_info.mft_record_size)
        stream.seek(record_offset)
        raw_record = stream.read(volume_info.mft_record_size)
        if len(raw_record) < volume_info.mft_record_size:
            break

        if raw_record[:4] != b"FILE":
            invalid_streak += 1
            if invalid_streak >= stop_after_invalid:
                break
            record_number += 1
            continue

        invalid_streak = 0
        try:
            record = parse_file_record(raw_record, volume_info, record_number, record_offset=record_offset)
        except ValueError:
            record = None

        if record is not None:
            yield record

        record_number += 1


def resolve_folder_record(records: Dict[int, NtfsRecord], components: List[str]) -> Optional[int]:
    current = 5
    for component in components:
        component_fold = component.casefold()
        match = None
        for record in records.values():
            if record.parent_reference != current or not record.is_directory or not record.name:
                continue
            if record.name.casefold() != component_fold:
                continue
            if match is None or (record.is_in_use and not match.is_in_use):
                match = record
        if match is None:
            return None
        current = match.number
    return current


def build_full_paths(records: Dict[int, NtfsRecord]) -> None:
    cache: Dict[int, str] = {}

    def _resolve(record_number: int, seen: Optional[set] = None) -> str:
        if record_number in cache:
            return cache[record_number]
        if record_number == 5:
            cache[record_number] = ""
            return ""

        seen = seen or set()
        if record_number in seen:
            return ""
        seen.add(record_number)

        record = records.get(record_number)
        if not record or not record.name:
            return ""

        parent_path = _resolve(record.parent_reference or 5, seen)
        full_path = f"{parent_path}\\{record.name}" if parent_path else record.name
        cache[record_number] = full_path
        return full_path

    for number, record in records.items():
        record.full_path = _resolve(number)


def collect_descendants(records: Dict[int, NtfsRecord], root_record: int) -> set:
    descendants = {root_record}
    changed = True
    while changed:
        changed = False
        for record in records.values():
            if record.number in descendants:
                continue
            if record.parent_reference in descendants:
                descendants.add(record.number)
                changed = True
    return descendants


def read_boot_sector(stream: BinaryIO) -> NtfsVolumeInfo:
    stream.seek(0)
    return parse_boot_sector(stream.read(512))


def open_binary_stream(source: str) -> BinaryIO:
    if isinstance(source, (io.BufferedIOBase, io.BytesIO)):
        return source
    return open(source, "rb")
