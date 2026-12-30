"""
RevivaX - Scanner Module
Módulo de varredura de disco para recuperação de arquivos
"""

import os
import re
import struct
import logging
import mmap
import base64
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import List, Dict, Optional, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import threading
import time

from .ntfs import (
    build_full_paths,
    collect_descendants,
    iter_mft_records,
    load_cluster_bitmap,
    load_usn_journal,
    merge_attribute_list_data_streams,
    open_binary_stream,
    read_boot_sector,
    resolve_folder_record,
)
from .fat32 import (
    contiguous_clusters as fat32_contiguous_clusters,
    cluster_chain as fat32_cluster_chain,
    iter_directory_entries as fat32_iter_directory_entries,
    read_boot_sector as read_fat32_boot_sector,
    read_fat_copies as read_fat32_tables,
    fat_entry as fat32_fat_entry,
)
from .exfat import (
    contiguous_clusters as exfat_contiguous_clusters,
    cluster_chain as exfat_cluster_chain,
    iter_directory_entries as exfat_iter_directory_entries,
    read_allocation_bitmap as read_exfat_allocation_bitmap,
    read_boot_sector as read_exfat_boot_sector,
    read_fat as read_exfat_table,
    read_root_directory as read_exfat_root_directory,
)
from .candidates import Extent, RecoveryCandidate
from .ext4 import Ext4Volume
from .sessions import file_identity
from .formats import (
    CABParser, ISO9660Parser, JPEGParser, MP3Parser, MP4MOVParser, OLEParser, PDFParser, PNGParser,
    RIFFParser, SQLiteParser, TARParser, WAVParser, ZIPOpenXMLParser,
)
from .formats.base import FormatValidation
from .formats.zip_openxml import MAX_CARVE_SIZE, MAX_REPAIR_BYTES
from .free_fragments import find_free_fragments
from .fragments import reconstruct_aligned, reconstruct_png
from .io.media import BytesMediaReader, FileMediaReader
from .io.devices import available_native_disks, native_disk, open_native_disk
from .io.partitions import PartitionStream, read_partition_table
from .scoring import score_from_validation
from .signatures import FileSignature, SignatureCatalog

logger = logging.getLogger(__name__)

WINDOWS_DRIVE_RE = re.compile(r'[A-Za-z]:\\?')
WINDOWS_ROOTED_PATH_RE = re.compile(r'[A-Za-z]:\\.*')
WINDOWS_RAW_DEVICE_RE = re.compile(r'\\\\\.\\PHYSICALDRIVE\d+', re.IGNORECASE)
# Margem extra para não perder assinaturas que cruzam a borda do chunk.
OVERLAP_SAFETY_MARGIN = 16
# Chunk base da varredura profunda, alinhado por setor depois.
DEEP_SCAN_CHUNK_SIZE = 2 * 1024 * 1024

def get_extension_category(extension: str) -> str:
    signature = SIGNATURES_BY_EXTENSION.get((extension or '').lower().lstrip('.'))
    return signature.category if signature else 'other'


def _normalize_path_for_match(path: str) -> str:
    expanded = os.path.abspath(os.path.expanduser(path or ""))
    if os.name == 'nt':
        normalized = expanded.replace('/', '\\').rstrip('\\')
        if len(normalized) == 2 and normalized[1] == ':':
            normalized += '\\'
        return normalized.upper()
    return expanded.rstrip('/') or '/'


def _sanitize_scan_target_path(target_path: str) -> str:
    candidate = (target_path or '').strip()
    if not candidate:
        raise ValueError("scan target is required")

    if os.name == 'nt':
        normalized = candidate.replace('/', '\\')
        if WINDOWS_RAW_DEVICE_RE.fullmatch(normalized):
            return normalized.upper()
        if WINDOWS_DRIVE_RE.fullmatch(normalized):
            return normalized[:2].upper()
        if not WINDOWS_ROOTED_PATH_RE.fullmatch(normalized):
            raise ValueError("scan target must be an absolute local path")
        absolute = os.path.abspath(os.path.expanduser(normalized))
        normalized_absolute = os.path.normpath(absolute)
        if normalized_absolute.startswith('\\\\'):
            raise ValueError("UNC scan targets are not supported")
        if not WINDOWS_ROOTED_PATH_RE.fullmatch(normalized_absolute):
            raise ValueError("scan target must remain an absolute local path")
        return normalized_absolute

    absolute = os.path.abspath(os.path.expanduser(candidate))
    normalized_absolute = os.path.normpath(absolute)
    if not normalized_absolute.startswith('/'):
        raise ValueError("scan target must be an absolute path")
    return normalized_absolute


def _is_directory_scan_target(target_path: str) -> bool:
    if os.name == 'nt':
        normalized = target_path.replace('/', '\\')
        if WINDOWS_RAW_DEVICE_RE.fullmatch(normalized) or WINDOWS_DRIVE_RE.fullmatch(normalized):
            return False
        if WINDOWS_ROOTED_PATH_RE.fullmatch(normalized):
            return normalized.rstrip('\\') not in {normalized[:2], normalized[:3]}
        return False

    return os.path.isdir(target_path)


def _get_partition_for_path(target_path: str) -> Optional[Dict]:
    try:
        import psutil
    except ImportError:
        return None

    normalized_target = _normalize_path_for_match(target_path)
    partitions = sorted(
        psutil.disk_partitions(),
        key=lambda part: len(_normalize_path_for_match(part.mountpoint)),
        reverse=True,
    )

    for partition in partitions:
        mount = _normalize_path_for_match(partition.mountpoint)
        if os.name == 'nt':
            if normalized_target.startswith(mount):
                return {
                    'device': partition.device.rstrip('\\'),
                    'mountpoint': partition.mountpoint,
                    'fstype': (partition.fstype or '').upper(),
                    'opts': partition.opts,
                }
        else:
            if normalized_target == mount or normalized_target.startswith(f"{mount}/"):
                return {
                    'device': partition.device,
                    'mountpoint': partition.mountpoint,
                    'fstype': (partition.fstype or '').upper(),
                    'opts': partition.opts,
                }
    return None


def get_scan_target_context(target_path: str, requested_mode: Optional["ScanMode"] = None) -> Dict[str, Optional[str]]:
    sanitized_target = _sanitize_scan_target_path(target_path)
    requested = requested_mode.value if isinstance(requested_mode, ScanMode) else str(requested_mode or ScanMode.QUICK.value)
    is_directory_target = _is_directory_scan_target(sanitized_target)
    if is_directory_target:
        partition = _get_partition_for_path(sanitized_target) or {}
        filesystem = (partition.get('fstype') or '').upper() or 'UNKNOWN'
        supports_deep_folder_scan = os.name == 'nt' and filesystem == 'NTFS' and bool(partition.get('device'))
        effective_mode = requested
        strategy = 'filesystem_walk'
        note_code = 'folder_accessible_files'
        if requested == ScanMode.DEEP.value:
            if supports_deep_folder_scan:
                strategy = 'ntfs_mft'
                note_code = 'folder_ntfs_metadata'
            else:
                effective_mode = ScanMode.QUICK.value
                note_code = 'folder_deep_unsupported'
        return {
            'source_kind': 'folder',
            'filesystem': filesystem,
            'volume_device': partition.get('device'),
            'volume_mountpoint': partition.get('mountpoint'),
            'supports_deep_folder_scan': supports_deep_folder_scan,
            'requested_mode': requested,
            'effective_mode': effective_mode,
            'strategy': strategy,
            'note_code': note_code,
        }

    return {
        'source_kind': 'drive',
        'filesystem': None,
        'volume_device': sanitized_target,
        'volume_mountpoint': sanitized_target,
        'supports_deep_folder_scan': False,
        'requested_mode': requested,
        'effective_mode': requested,
        'strategy': 'raw_signature_scan',
        'note_code': 'drive_raw_signature',
    }


class ScanMode(Enum):
    """Modos de varredura disponíveis"""
    QUICK = "quick"
    DEEP = "deep"


@dataclass
class ScanResult:
    """Resultado de um arquivo encontrado na varredura"""
    offset: int
    size: int
    file_type: str
    extension: str
    confidence: float  # 0.0 a 1.0
    signature_matched: str
    is_fragmented: bool = False
    metadata: Dict = field(default_factory=dict)


class _HandleMediaReader:
    """Read-at adapter for the existing scanner handle path."""

    def __init__(self, scanner: "DiskScanner", handle, source_id: str, size: int, sector_size: int):
        self._scanner = scanner
        self._handle = handle
        self.source_id = source_id
        self.size = size
        self._sector_size = sector_size

    def read_at(self, offset: int, size: int) -> bytes:
        if self._scanner.was_stopped() or not 0 <= offset < self.size or size <= 0:
            return b''
        return self._scanner._aligned_read(self._handle, offset, min(size, self.size - offset), self._sector_size)


SIGNATURE_CATALOG = SignatureCatalog.load_builtin()
FILE_SIGNATURES = SIGNATURE_CATALOG.all()
SIGNATURES_BY_EXTENSION = {signature.extension: signature for signature in FILE_SIGNATURES}
NAMED_FILES = {
    basename: signature.extension for signature in FILE_SIGNATURES for basename in signature.basenames
}


def filename_extension(name: str) -> str:
    """Catalog key for extensions, dotfiles and conventional extensionless names."""
    name = name.casefold()
    return NAMED_FILES.get(name) or (name.rsplit('.', 1)[1] if '.' in name else '')


class DiskScanner:
    """
    Scanner de disco para recuperação de arquivos
    Implementa file carving por assinatura binária
    """
    
    def __init__(self, read_only: bool = True):
        self.read_only = read_only
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self.results: List[ScanResult] = []
        self.last_scan_context: Dict = {}
        zip_parser = ZIPOpenXMLParser()
        mp4_parser = MP4MOVParser()
        riff_parser = RIFFParser()
        self.format_parsers = {
            'jpg': JPEGParser(),
            'jpeg': JPEGParser(),
            'png': PNGParser(),
            'pdf': PDFParser(),
            'mp4': mp4_parser,
            'mov': mp4_parser,
            'm4v': mp4_parser,
            'mp3': MP3Parser(),
            'sqlite': SQLiteParser(),
            'sqlite3': SQLiteParser(),
            'db': SQLiteParser(),
            'wav': WAVParser(),
            'avi': riff_parser,
            'webp': riff_parser,
            'tar': TARParser(),
            'iso': ISO9660Parser(),
            'cab': CABParser(),
            'zip': zip_parser,
            **dict.fromkeys(zip_parser.extensions, zip_parser),
            **dict.fromkeys(OLEParser.extensions, OLEParser()),
        }
        self.stats = {
            'bytes_scanned': 0,
            'files_found': 0,
            'start_time': None,
            'elapsed_time': 0
        }
        
    def stop(self):
        """Para a varredura"""
        self._stop_event.set()
        self._pause_event.set()  # Desbloqueia qualquer wait() ativo
        
    def pause(self):
        """Pausa a varredura"""
        self._pause_event.clear()
        
    def resume(self):
        """Retoma a varredura"""
        self._pause_event.set()

    def prepare_scan(self):
        self._stop_event.clear()
        self._pause_event.set()

    def was_stopped(self) -> bool:
        return self._stop_event.is_set()
        
    def is_running(self) -> bool:
        """Verifica se a varredura está em execução"""
        return not self._stop_event.is_set()
    
    def is_paused(self) -> bool:
        """Verifica se a varredura está pausada"""
        return not self._pause_event.is_set()

    def _check_pause(self):
        """Aguarda se pausado; verifica stop a cada 500ms para evitar deadlock"""
        while not self._pause_event.is_set():
            if self._stop_event.is_set():
                return
            self._pause_event.wait(timeout=0.5)
        
    def scan_drive(self, 
                   drive_path: str,
                   mode: ScanMode = ScanMode.QUICK,
                   file_types: Optional[List[str]] = None,
                   progress_callback: Optional[Callable[[int, int, str], None]] = None,
                   sector_size: int = 512,
                   *,
                   prepared: bool = False,
                   include_raw_fragments: bool = False) -> List[ScanResult]:
        """
        Varre um drive ou pasta em busca de arquivos deletados.

        Se drive_path for um diretório existente, utiliza varredura por pasta
        (os.walk + assinatura binária de cada arquivo) em vez de acesso raw.
        """
        self.results = []
        if not prepared:
            self.prepare_scan()
        self.stats = {
            'bytes_scanned': 0,
            'files_found': 0,
            'start_time': time.time(),
            'elapsed_time': 0
        }
        drive_path = _sanitize_scan_target_path(drive_path)
        if include_raw_fragments and (mode != ScanMode.DEEP or file_types or not os.path.isfile(drive_path)):
            raise ValueError("A busca de fragmentos requer uma imagem de volume, modo profundo e todos os tipos.")
        self.last_scan_context = get_scan_target_context(drive_path, mode)
        if include_raw_fragments:
            self.last_scan_context['raw_fragments_status'] = 'unavailable'
        is_directory_target = os.path.isdir(drive_path)
        if not is_directory_target and self.last_scan_context.get('source_kind') == 'folder':
            self.last_scan_context.update({
                'source_kind': 'drive',
                'filesystem': None,
                'volume_device': drive_path,
                'volume_mountpoint': drive_path,
                'supports_deep_folder_scan': False,
                'effective_mode': mode.value,
                'strategy': 'raw_signature_scan',
                'note_code': 'drive_raw_signature',
            })

        signatures = SIGNATURE_CATALOG.filter_extensions(file_types)

        # ── Modo pasta: caminho é um diretório acessível ───────────────────────
        if is_directory_target:
            context = dict(self.last_scan_context)
            logger.info(
                "Modo pasta: varrendo '%s' (requested=%s effective=%s strategy=%s fs=%s)",
                drive_path,
                mode.value,
                context.get('effective_mode'),
                context.get('strategy'),
                context.get('filesystem'),
            )
            if context.get('effective_mode') == ScanMode.DEEP.value and context.get('strategy') == 'ntfs_mft':
                try:
                    self._scan_folder_deep_ntfs(
                        drive_path, signatures, progress_callback, context, include_uncatalogued=not file_types
                    )
                except PermissionError as exc:
                    logger.warning("Fallback da varredura profunda em pasta para modo acessível: %s", exc)
                    context.update({
                        'effective_mode': ScanMode.QUICK.value,
                        'strategy': 'filesystem_walk',
                        'note_code': 'folder_deep_permission_fallback',
                        'permission_fallback': True,
                    })
                    self.last_scan_context = context
                    self._scan_folder(drive_path, signatures, progress_callback)
            else:
                self._scan_folder(drive_path, signatures, progress_callback)
            self.stats['elapsed_time'] = time.time() - self.stats['start_time']
            logger.info(f"Varredura de pasta concluída. {len(self.results)} arquivos encontrados.")
            return self.results

        try:
            with self._open_scan_source(drive_path) as (drive, drive_size):
                sector_size = getattr(drive, "revivax_sector_size", sector_size)
                logger.info(f"Iniciando varredura de {drive_path} ({self._format_size(drive_size)})")

                if mode == ScanMode.QUICK:
                    self._quick_scan(drive, drive_size, signatures, progress_callback, sector_size)
                else:
                    self._scan_disk_layout(
                        drive, drive_size, drive_path, sector_size, signatures, progress_callback,
                        include_uncatalogued=not file_types, include_raw_fragments=include_raw_fragments,
                    )

        except PermissionError:
            logger.error(f"Permissão negada para acessar {drive_path}. Execute como administrador.")
            raise
        except Exception as e:
            logger.error(f"Erro durante varredura: {e}")
            raise

        self.stats['elapsed_time'] = time.time() - self.stats['start_time']
        logger.info(f"Varredura concluída. {len(self.results)} arquivos encontrados em {self.stats['elapsed_time']:.2f}s")
        return self.results

    def _scan_disk_layout(self, drive, size, source, sector, signatures, progress,
                          *, include_uncatalogued, include_raw_fragments):
        reader = _HandleMediaReader(self, drive, source, size, sector)
        partitions, partition_sector = read_partition_table(reader, sector)
        if not partitions:
            self._scan_volume(drive, size, source, sector, signatures, progress,
                              include_uncatalogued, include_raw_fragments)
            return

        completed = self.results
        context = self.last_scan_context
        summary = []
        for partition in partitions:
            self._check_pause()
            if self.was_stopped():
                break
            self.last_scan_context = {**context}
            self.results = []
            stream = PartitionStream(reader, partition, partition_sector)

            def report(current, total, message):
                if progress:
                    portion = min(current, total) / total if total else 0
                    progress(partition.offset + int(partition.size * portion), size, message)

            try:
                self._scan_volume(stream, partition.size, source, partition_sector, signatures, report,
                                  include_uncatalogued, include_raw_fragments)
                for result in self.results:
                    self._rebase_partition_result(result, partition)
                completed.extend(self.results)
                summary.append({
                    'number': partition.number,
                    'scheme': partition.scheme,
                    'offset': partition.offset,
                    'size': partition.size,
                    'filesystem': self.last_scan_context.get('filesystem'),
                    'strategy': self.last_scan_context.get('strategy'),
                    'raw_fragments_status': self.last_scan_context.get('raw_fragments_status'),
                    'files_found': len(self.results),
                })
            finally:
                self.results = completed
                self.last_scan_context = context
        context.update(strategy='partition_table_scan', partitions=summary)
        statuses = {part['raw_fragments_status'] for part in summary}
        for status in ('stopped', 'limited', 'incomplete', 'complete'):
            if status in statuses:
                context['raw_fragments_status'] = status
                break

    @staticmethod
    def _rebase_partition_result(result, partition):
        result.offset += partition.offset
        metadata = result.metadata
        metadata['partition_number'] = partition.number
        metadata['partition_offset'] = partition.offset
        metadata['partition_scheme'] = partition.scheme
        groups = [
            metadata.get('extents', []), metadata.get('source_extents', []),
            metadata.get('fragment_hypothesis', []),
            *metadata.get('alternate_fragment_hypotheses', []),
        ]
        for extents in groups:
            for extent in extents:
                if not extent.get('sparse'):
                    extent['offset'] += partition.offset

    def _scan_volume(self, drive, size, source, sector, signatures, progress,
                     include_uncatalogued, include_raw_fragments):
        if self._aligned_read(drive, 3, 8, sector) == b'NTFS    ':
            try:
                self._scan_folder_deep_ntfs(
                    source, signatures, progress, self.last_scan_context,
                    include_uncatalogued=include_uncatalogued, volume_stream=drive,
                    volume_size=size, include_raw_fragments=include_raw_fragments,
                )
            except ValueError as exc:
                logger.debug("Metadados NTFS indisponíveis em %s: %s", source, exc)
            if (self.results or self.was_stopped()
                    or self.last_scan_context.get('raw_fragments_status') in {'complete', 'limited', 'incomplete'}):
                self.last_scan_context.update(filesystem='NTFS', strategy='ntfs_volume_metadata')
                return
        if self._scan_fat32_filesystem(
            drive, size, signatures, progress, source, include_uncatalogued=include_uncatalogued,
            include_raw_fragments=include_raw_fragments,
        ):
            self.last_scan_context.update(filesystem='FAT32', strategy='fat32_directory',
                                          note_code='fat32_filesystem_metadata')
            return
        if self._scan_exfat_filesystem(drive, size, signatures, progress, source,
                                       include_uncatalogued=include_uncatalogued,
                                       include_raw_fragments=include_raw_fragments):
            self.last_scan_context.update(filesystem='exFAT', strategy='exfat_directory',
                                          note_code='exfat_filesystem_metadata')
            return
        if self._scan_ext4_filesystem(drive, size, source, sector, signatures, progress, include_uncatalogued):
            return
        self._deep_scan(drive, size, signatures, progress, sector)

    def _scan_ext4_filesystem(self, drive, size, source, sector, signatures, progress, include_uncatalogued):
        reader = _HandleMediaReader(self, drive, source, size, sector)
        try:
            volume = Ext4Volume(reader)
        except ValueError:
            return False
        self.last_scan_context['filesystem'] = 'ext4'
        known = {signature.extension: signature for signature in signatures}
        first = len(self.results)

        def checkpoint():
            self._check_pause()
            return not self.was_stopped()

        for matched in volume.files(checkpoint):
            signature = self._metadata_signature(known, filename_extension(matched.name), include_uncatalogued)
            if signature is None:
                continue
            inode = matched.inode
            extents = matched.extents
            offset = next((part.offset for part in extents if not part.sparse), 0)
            validation = None
            if len(extents) == 1 and not extents[0].sparse:
                validation = self._validate_format(reader, offset, inode.size, signature.extension)
            self.results.append(self._build_scan_result(
                source_id=source, offset=offset, size=inode.size, signature=signature,
                matched_signature='ext4:inode', discovery_method='ext4_directory',
                filesystem='ext4', extents=list(extents), is_fragmented=len(extents) > 1,
                validation=validation, has_filesystem_metadata=True, has_complete_extents=True,
                cluster_free_ratio=1.0 if matched.deleted else None,
                has_sparse_extents=any(part.sparse for part in extents),
                metadata={
                    'filename': matched.name, 'original_path': matched.path,
                    'filesystem': 'ext4', 'deleted': matched.deleted, 'inode': inode.number,
                    'source_device': source, 'deleted_timestamp': inode.deleted_at or None,
                    'source_extents': [
                        {'offset': part.offset, 'length': part.length, 'sparse': part.sparse} for part in extents
                    ],
                },
            ))
            self.stats['files_found'] += 1
            if progress and (len(self.results) - first) % 64 == 1:
                progress(0, 0, f"Metadados ext4: {self.stats['files_found']} encontrados")
        if len(self.results) > first:
            self.last_scan_context.update(strategy='ext4_directory', note_code='ext4_filesystem_metadata')
            return True
        return self.was_stopped()

    def get_last_scan_context(self) -> Dict:
        return dict(self.last_scan_context)

    def _validate_format(self, reader, offset: int, size: int, extension: str):
        parser = self.format_parsers.get((extension or '').lower())
        if parser is None:
            return None
        try:
            return parser.validate(reader, offset, size)
        except Exception as exc:
            logger.debug("Falha no parser %s no offset %s: %s", extension, offset, exc)
            return None

    @staticmethod
    def _search_signatures(signatures):
        selected = {signature.extension for signature in signatures}
        searchable = [signature for signature in signatures if signature.signatures]
        containers = {signature.container for signature in signatures if signature.container}
        for extension in sorted(containers - selected):
            searchable.append(SIGNATURES_BY_EXTENSION[extension])
        if selected & {'mp4', 'mov'}:
            for extension in {'mp4', 'mov'} - selected:
                searchable.append(SIGNATURES_BY_EXTENSION[extension])
        return searchable, selected

    @staticmethod
    def _classify_signature(signature, validation):
        if validation and validation.status != 'corrupt':
            if ((signature.extension in ('zip', 'ole') and validation.status == 'valid')
                    or (signature.extension == 'zip' and validation.details.get('has_local_prefix'))):
                return SIGNATURES_BY_EXTENSION[validation.details['extension']]
            if signature.extension == 'mp4' and validation.details.get('brands', [])[:1] == ['qt  ']:
                return SIGNATURES_BY_EXTENSION['mov']
        return signature

    def _raw_candidate(self, drive, reader, anchor, pattern, signature, selected, quick):
        offset = anchor - signature.offset
        if offset < 0:
            return None, anchor + 1
        limit = min(signature.max_size, reader.size - offset)
        extension = signature.extension
        parser = self.format_parsers.get(extension)
        if signature.require_header:
            header_size = max(signature.offset + len(pattern) + 12, 32)
            if not parser.match_header(reader.read_at(offset, min(header_size, limit))):
                return None, anchor + 1

        estimate = self._estimate_quick_file_size if quick else self._estimate_file_size
        if extension == 'zip':
            scan_limit = min(limit, MAX_CARVE_SIZE)
        elif signature.require_header or extension in ('png', 'sqlite'):
            scan_limit = limit
        else:
            scan_limit = estimate(drive, offset, signature, reader.size)
        validation = self._validate_format(reader, offset, scan_limit, extension)
        if not quick and validation is not None:
            reconstructed = self._reconstruct_raw(reader, offset, limit, signature, validation, pattern, selected)
            if reconstructed:
                return reconstructed
        if extension == 'zip' and not quick and validation and validation.status == 'partial':
            size, subtype = parser.local_prefix(reader, offset, min(scan_limit, MAX_REPAIR_BYTES))
            if size:
                validation.size_estimate = size
                validation.details['extension'] = subtype
                validation.details['has_local_prefix'] = True
        if extension == 'zip' or signature.require_header:
            if validation is None or not validation.size_estimate or validation.status == 'corrupt':
                return None, anchor + 1
        if extension in ('mp4', 'mov') and any(
            brand in {'avif', 'avis', 'heic', 'heix', 'mif1', 'msf1', 'M4A '}
            for brand in validation.details['brands'][:1]
        ):
            return None, anchor + 1

        actual = self._classify_signature(signature, validation)
        size = validation.size_estimate if validation and validation.size_estimate else scan_limit
        size = min(size, limit)
        verified_boundary = bool(validation and validation.size_estimate and (
            validation.status == 'valid' or validation.details.get('has_local_prefix')
        ))
        skip = size if verified_boundary else min(size, max(signature.min_size, reader._sector_size * 4))
        next_anchor = max(anchor + len(pattern), offset + skip)
        if actual.extension not in selected:
            return None, next_anchor

        confidence = 0.65 if quick or validation else self._calculate_confidence(drive, offset, signature, size)
        result = self._build_scan_result(
            source_id=reader.source_id,
            offset=offset,
            size=size,
            signature=actual,
            matched_signature=pattern,
            discovery_method='raw_signature_quick' if quick else 'raw_signature_deep',
            validation=validation,
            base_confidence=confidence,
            has_generic_size=validation is None and not signature.footers,
            extents=[Extent(offset=offset, length=size)] if size else [],
        )
        return result, next_anchor

    def _reconstruct_raw(self, reader, offset, limit, signature, validation, pattern, selected):
        extension = signature.extension
        if extension == 'png' and extension in selected and validation.status == 'partial' and not validation.found_footer:
            reconstructed = reconstruct_png(reader, offset, reader._sector_size)
            if not reconstructed:
                return None
            fragments, alternatives = reconstructed
            validation = FormatValidation('valid', 'png', 1.0, None, True, True)
        elif (extension == 'pdf' and validation.found_header) or (
            extension in ('zip', 'jpg', 'jpeg', 'mp4', 'mov') and validation.status == 'partial'
        ) or (
            extension in ('mp4', 'mov') and validation.found_header
            and validation.status == 'corrupt' and validation.details.get('boxes')
        ):
            reconstructed = reconstruct_aligned(reader, offset, reader._sector_size, extension, limit)
            if not reconstructed:
                return None
            fragments, alternatives, validation = reconstructed
        else:
            return None
        actual = self._classify_signature(signature, validation)
        if actual.extension not in selected:
            return None
        if actual.extension in ('mp4', 'mov') and any(
            brand in {'avif', 'avis', 'heic', 'heix', 'mif1', 'msf1', 'M4A '}
            for brand in validation.details.get('brands', [])[:1]
        ):
            return None

        extents = [Extent(part.offset, part.length) for part in fragments]
        size = sum(part.length for part in fragments)
        validation.size_estimate = size
        validation.structural_score = min(validation.structural_score, fragments[-1].structural_score)
        validation.details['reconstruction'] = 'sector_aligned_gap'
        result = self._build_scan_result(
            source_id=reader.source_id, offset=offset, size=size, signature=actual,
            matched_signature=pattern, discovery_method='heuristic_reconstruction',
            metadata={
                'source_device': reader.source_id,
                'source_extents': [{'offset': part.offset, 'length': part.length} for part in fragments],
                'fragment_hypothesis': [part.to_metadata() for part in fragments],
                'alternate_fragment_hypotheses': [
                    [part.to_metadata() for part in hypothesis] for hypothesis in alternatives
                ],
            },
            is_fragmented=True, validation=validation, extents=extents,
        )
        resume = next(
            (part.offset - part.gap_bytes for part in fragments if part.gap_occupied),
            fragments[-1].offset + fragments[-1].length,
        )
        return result, resume

    @staticmethod
    def _metadata_signature(known, extension, include_uncatalogued):
        signature = known.get(extension)
        if signature or not include_uncatalogued:
            return signature
        safe_extension = extension if re.fullmatch(r'[a-z0-9]{1,16}', extension) else 'bin'
        if re.fullmatch(r'(?:con|aux|nul|prn|com[0-9]|lpt[0-9])', safe_extension):
            safe_extension = 'bin'
        return FileSignature(safe_extension.upper(), safe_extension, 'application/octet-stream', [])

    def _build_scan_result(
        self,
        *,
        source_id: str,
        offset: int,
        size: int,
        signature: FileSignature,
        matched_signature,
        discovery_method: str,
        metadata: Optional[Dict] = None,
        filesystem: Optional[str] = None,
        is_fragmented: bool = False,
        validation=None,
        base_confidence: float = 0.65,
        has_filesystem_metadata: bool = False,
        has_complete_extents: bool = False,
        has_generic_size: bool = False,
        cluster_free_ratio: Optional[float] = None,
        has_sparse_extents: bool = False,
        is_compressed: bool = False,
        is_encrypted: bool = False,
        extents: Optional[List[Extent]] = None,
    ) -> ScanResult:
        score = None
        confidence = base_confidence
        if validation is not None or has_filesystem_metadata:
            score = score_from_validation(
                validation=validation,
                has_filesystem_metadata=has_filesystem_metadata,
                has_complete_extents=has_complete_extents,
                is_fragmented=is_fragmented,
                has_generic_size=has_generic_size,
                cluster_free_ratio=cluster_free_ratio,
                has_sparse_extents=has_sparse_extents,
                is_compressed=is_compressed,
                is_encrypted=is_encrypted,
            )
            confidence = score.to_confidence()
            if not has_filesystem_metadata and validation is not None and validation.size_estimate and validation.size_estimate > 0:
                size = min(size, int(validation.size_estimate)) if size else int(validation.size_estimate)

        if isinstance(matched_signature, (bytes, bytearray)):
            signature_matched = bytes(matched_signature).hex()
        else:
            signature_matched = str(matched_signature)

        candidate = RecoveryCandidate(
            source_id=source_id,
            offset=offset,
            size=size,
            filesystem=filesystem,
            file_type=signature.name,
            extension=signature.extension,
            discovery_method=discovery_method,
            signature_matched=signature_matched,
            extents=extents or [],
            metadata=metadata or {},
            validation=validation,
            score=score,
        )

        return ScanResult(
            offset=offset,
            size=size,
            file_type=signature.name,
            extension=signature.extension,
            confidence=confidence,
            signature_matched=signature_matched,
            is_fragmented=is_fragmented,
            metadata=candidate.metadata_with_analysis(),
        )

    def _append_raw_fragments(self, reader, cluster_size, sector_size, start, count, is_free, progress_callback):
        claimed = [
            (extent['offset'], extent['offset'] + extent['length'])
            for result in self.results
            for extent in result.metadata.get('extents', [])
            if not extent['sparse']
        ]

        def checkpoint():
            self._check_pause()
            return not self.was_stopped()

        def progress(current, total):
            if progress_callback:
                progress_callback(current, total, "Inspecionando espaço não alocado")

        formats = ('png', 'zip', 'pdf', 'jpg', 'jpeg', 'mp4', 'mov')
        signatures = [SIGNATURES_BY_EXTENSION[extension] for extension in formats]
        def reconstruct(window):
            next_offset = window.offset
            covered = []
            for pos in range(0, len(window.data), cluster_size):
                offset = window.offset + pos
                if offset < next_offset:
                    continue
                if self.was_stopped():
                    break
                for signature in signatures:
                    anchor = offset + signature.offset
                    pattern = next((magic for magic in signature.signatures
                                    if window.data.startswith(magic, pos + signature.offset)), None)
                    if pattern is None:
                        continue
                    limit = window.size - offset
                    preliminary = self._validate_format(window, offset, limit, signature.extension)
                    if preliminary is None:
                        continue
                    result = self._reconstruct_raw(
                        window, offset, limit, signature, preliminary, pattern, formats,
                    )
                    if result:
                        row, next_offset = result
                        self.results.append(row)
                        self.stats['files_found'] += 1
                        covered.extend((part['offset'], part['offset'] + part['length'])
                                       for part in row.metadata['source_extents'])
                        break
            return covered

        fragments, status, bytes_examined = find_free_fragments(
            reader, cluster_size=cluster_size, sector_size=sector_size, start=start,
            count=count, is_free=is_free, extents=claimed, checkpoint=checkpoint, progress=progress,
            visit=reconstruct,
        )
        for fragment in fragments:
            source_extent = {'offset': fragment.offset, 'length': fragment.size}
            self.results.append(ScanResult(
                offset=fragment.offset, size=fragment.size, file_type="Raw fragment", extension="bin",
                confidence=0.25, signature_matched="allocation-map",
                metadata={
                    'source_device': reader.source_id, 'source_extents': [source_extent],
                    'discovery_method': 'unallocated_fragment',
                    'fragment_kind': fragment.kind, 'sample_entropy': fragment.entropy,
                },
            ))
            self.stats['files_found'] += 1
        self.stats['bytes_scanned'] += bytes_examined
        self.last_scan_context['raw_fragments_status'] = status

    @staticmethod
    def _is_windows_device_path(path: str) -> bool:
        """Distingue volumes/discos crus de arquivos comuns no Windows."""
        normalized = path.replace('/', '\\')
        if normalized.startswith(r'\\.\PHYSICALDRIVE'):
            return True
        return len(normalized) in (2, 3) and normalized[1] == ':' and (
            len(normalized) == 2 or normalized[2] == '\\'
        )

    def _identify_accessible_file(self, reader, name_signature, patterns, selected, header_length):
        header = reader.read_at(0, header_length)
        for signature, magic in patterns:
            if header[signature.offset:signature.offset + len(magic)] != magic:
                continue
            validation = self._validate_format(reader, 0, reader.size, signature.extension)
            if signature.require_header and (
                validation is None or not validation.found_header or validation.status == 'corrupt'
            ):
                continue
            actual = self._classify_signature(signature, validation)
            if name_signature and name_signature.alias_for == actual.extension:
                actual = name_signature
            if name_signature and name_signature.metadata_family == actual.extension:
                if name_signature.extension in selected:
                    return name_signature, 'filesystem:name', None
                return None
            if actual.extension in selected:
                return actual, magic, validation
            return None

        if header_length < SIGNATURE_CATALOG.identification_span and len(header) < reader.size:
            header += reader.read_at(len(header), SIGNATURE_CATALOG.identification_span - len(header))
        identified = SIGNATURE_CATALOG.identify_file_header(header, name_signature.extension if name_signature else '')
        if identified:
            return (identified, 'pronom:fixed-header', None) if identified.extension in selected else None

        if name_signature and name_signature.extension in selected:
            return name_signature, 'filesystem:name', None
        return None

    def _scan_folder(self,
                     folder_path: str,
                     signatures: List[FileSignature],
                     progress_callback: Optional[Callable] = None) -> None:
        """
        Varre recursivamente uma pasta, identificando arquivos por assinatura binária.
        Realizada de modo reativo on-the-fly para prevenir atraso imediato (lag inicial).
        """
        logger.info(f"Modo pasta: varredura em tempo real iniciada em '{folder_path}'")

        file_counts = {'image': 0, 'video': 0, 'audio': 0, 'document': 0, 'archive': 0, 'other': 0}

        searchable, selected = self._search_signatures(signatures)
        patterns = sorted(
            ((sig, magic) for sig in searchable for magic in sig.signatures),
            key=lambda item: len(item[1]), reverse=True,
        )
        header_length = max((sig.offset + len(magic) for sig, magic in patterns), default=0)

        idx = 0
        volume_id = os.stat(folder_path).st_dev if os.name != 'nt' else None
        for dirpath, dirnames, filenames in os.walk(folder_path):
            if self._stop_event.is_set():
                break

            # Filtra pastas inacessíveis sem disparar alertas (evita lentidão no log)
            accessible = []
            for d in dirnames:
                full = os.path.join(dirpath, d)
                try:
                    if volume_id is not None and (
                        os.path.islink(full) or os.stat(full).st_dev != volume_id
                    ):
                        continue
                    os.scandir(full).close()
                    accessible.append(d)
                except (PermissionError, OSError) as exc:
                    logger.debug("Ignorando subpasta inacessível %s: %s", full, exc)
            dirnames[:] = accessible

            for fn in filenames:
                if self._stop_event.is_set():
                    break
                self._check_pause()
                if self._stop_event.is_set():
                    break

                filepath = os.path.join(dirpath, fn)
                if os.path.islink(filepath) or not os.path.isfile(filepath):
                    continue
                
                try:
                    info = os.stat(filepath)
                    file_size = info.st_size
                    self.stats['bytes_scanned'] += file_size

                    with FileMediaReader(filepath) as reader:
                        name_signature = SIGNATURES_BY_EXTENSION.get(filename_extension(fn))
                        match = self._identify_accessible_file(reader, name_signature, patterns, selected, header_length)
                        if match is not None:
                            actual, evidence, validation = match
                            filename = fn
                            if actual is not name_signature:
                                filename = Path(fn).with_suffix(f'.{actual.extension}').name
                            result = self._build_scan_result(
                                source_id=filepath,
                                offset=idx,
                                size=file_size,
                                signature=actual,
                                matched_signature=evidence,
                                discovery_method='filesystem_walk',
                                metadata={
                                    'original_path': filepath, 'filename': filename,
                                    'source_file_identity': file_identity(info),
                                    'modified_at': datetime.fromtimestamp(info.st_mtime, tz=timezone.utc).isoformat(),
                                    'modified_source': 'folder', 'deleted': False,
                                },
                                validation=validation,
                                base_confidence=0.9,
                                has_filesystem_metadata=True,
                                has_complete_extents=True,
                            )
                            self.results.append(result)
                            self.stats['files_found'] += 1
                            category = actual.category
                            file_counts[category] = file_counts.get(category, 0) + 1

                except (PermissionError, OSError) as exc:
                    logger.debug("Ignorando arquivo inacessível %s: %s", filepath, exc)

                idx += 1
                if progress_callback and (idx % 10 == 0 or idx == 1):
                    # Progress callback emitido suavemente. Passamos 0 para o 'total' de
                    # arquivos ser tido como indeterminado (já que fluímos on-the-fly)
                    msg = (f"Analisando: {fn[:35]}... • "
                           f"{self.stats['files_found']} encontrados • "
                           f"Imagens: {file_counts['image']} • "
                           f"Vídeos: {file_counts['video']} • "
                           f"Áudios: {file_counts['audio']} • "
                           f"Docs: {file_counts['document']} • "
                           f"Arquivos: {file_counts['archive']}")
                    progress_callback(idx, 0, msg)

        if progress_callback and idx > 0:
            msg = (f"Varredura em pasta concluída • "
                   f"{self.stats['files_found']} encontrados • "
                   f"Imagens: {file_counts['image']} • "
                   f"Vídeos: {file_counts['video']} • "
                   f"Áudios: {file_counts['audio']} • "
                   f"Docs: {file_counts['document']} • "
                   f"Arquivos: {file_counts['archive']}")
            progress_callback(idx, idx, msg)

    def _scan_folder_deep_ntfs(
        self,
        folder_path: str,
        signatures: List[FileSignature],
        progress_callback: Optional[Callable] = None,
        context: Optional[Dict] = None,
        *,
        include_uncatalogued: bool = False,
        volume_stream=None,
        volume_size: int = 0,
        include_raw_fragments: bool = False,
    ) -> None:
        context = context or get_scan_target_context(folder_path, ScanMode.DEEP)
        source_device = context.get('volume_device') or folder_path
        mountpoint = ''
        folder_components = []
        if volume_stream is None:
            mountpoint = context.get('volume_mountpoint') or Path(folder_path).anchor
            normalized_folder = _normalize_path_for_match(folder_path)
            normalized_mount = _normalize_path_for_match(mountpoint)
            relative_folder = normalized_folder[len(normalized_mount):].strip('\\/')
            folder_components = [part for part in relative_folder.split('\\') if part]
        signature_by_extension = {sig.extension.lower(): sig for sig in signatures}
        file_counts = {'image': 0, 'video': 0, 'audio': 0, 'document': 0, 'archive': 0, 'other': 0}

        with (self._open_source_stream(source_device) if volume_stream is None else nullcontext(volume_stream)) as stream:
            stream.seek(0)
            volume_info = read_boot_sector(stream)
            if progress_callback:
                progress_callback(0, 0, "Lendo metadados NTFS ($MFT)...")

            records: Dict[int, object] = {}
            scanned_records = 0
            for record in iter_mft_records(stream, volume_info):
                if self._stop_event.is_set():
                    break
                self._check_pause()
                records[record.number] = record
                scanned_records += 1
                self.stats['bytes_scanned'] += volume_info.mft_record_size

                if progress_callback and (scanned_records == 1 or scanned_records % 256 == 0):
                    progress_callback(
                        scanned_records,
                        0,
                        f"Lendo metadados NTFS ($MFT)... {scanned_records} registros analisados • {self.stats['files_found']} encontrados",
                    )

            if self._stop_event.is_set():
                return

            merge_attribute_list_data_streams(records)

            cluster_bitmap = None
            try:
                cluster_bitmap = load_cluster_bitmap(stream, volume_info, records)
            except (OSError, ValueError) as exc:
                logger.debug("Falha ao carregar $Bitmap NTFS de %s: %s", source_device, exc)

            usn_events_by_record: Dict[int, List[Dict]] = {}
            try:
                for event in load_usn_journal(stream, volume_info, records):
                    event_list = usn_events_by_record.setdefault(event.file_reference, [])
                    if len(event_list) < 8:
                        event_list.append(event.to_metadata())
                    elif event_list[-1].get('usn', -1) < event.usn:
                        event_list[-1] = event.to_metadata()
            except (OSError, ValueError) as exc:
                logger.debug("Falha ao carregar $UsnJrnl NTFS de %s: %s", source_device, exc)

            build_full_paths(records)
            descendants = records
            if volume_stream is None:
                folder_record_number = resolve_folder_record(records, folder_components)
                if folder_record_number is None:
                    if progress_callback:
                        progress_callback(scanned_records, scanned_records, "Pasta não localizada na árvore NTFS atual.")
                    return
                descendants = collect_descendants(records, folder_record_number)

            for record_number in sorted(descendants):
                if self._stop_event.is_set():
                    break
                self._check_pause()
                record = records.get(record_number)
                if not record or record.is_directory or record.is_in_use or not record.name:
                    continue

                streams = record.data_streams or []
                for stream in streams:
                    stream_display_name = stream.name or record.name
                    extension = filename_extension(stream_display_name) or filename_extension(record.name)
                    signature = self._metadata_signature(signature_by_extension, extension, include_uncatalogued)
                    if not signature:
                        continue
                    if stream.resident_data is None and not stream.data_runs:
                        continue

                    original_path = record.full_path or record.name
                    if mountpoint:
                        original_path = mountpoint.rstrip('\\/') + '\\' + original_path.lstrip('\\/')
                    if stream.name:
                        original_path = f"{original_path}:{stream.name}"

                    metadata = {
                        'original_path': original_path,
                        'scan_source': 'ntfs_mft',
                        'source_device': source_device,
                        'filesystem': 'NTFS',
                        'record_number': record.number,
                        'deleted': True,
                        'cluster_size': volume_info.cluster_size,
                        'stream_name': stream.name,
                        'is_ads': bool(stream.name),
                        'attribute_list_entries': len(record.attribute_list),
                        'stream_source_records': list(stream.source_record_numbers),
                        'ntfs_flags': {
                            'resident': stream.is_resident,
                            'compressed': stream.is_compressed,
                            'sparse': stream.is_sparse,
                            'encrypted': stream.is_encrypted,
                        },
                        'ntfs_sizes': {
                            'logical': stream.size,
                            'allocated': stream.allocated_size,
                            'initialized': stream.initialized_size,
                        },
                    }
                    if record.standard_information:
                        metadata['modified_at'] = record.standard_information.modified_time
                        metadata['modified_source'] = 'ntfs'
                        metadata['standard_information'] = {
                            'created_time': record.standard_information.created_time,
                            'modified_time': record.standard_information.modified_time,
                            'mft_modified_time': record.standard_information.mft_modified_time,
                            'accessed_time': record.standard_information.accessed_time,
                            'file_attributes': record.standard_information.file_attributes,
                        }
                    if record.number in usn_events_by_record:
                        metadata['usn_journal'] = {
                            'events': usn_events_by_record[record.number],
                            'event_count': len(usn_events_by_record[record.number]),
                            'has_delete_event': any(
                                'FILE_DELETE' in event.get('reason_flags', [])
                                for event in usn_events_by_record[record.number]
                            ),
                            'has_rename_event': any(
                                'RENAME_OLD_NAME' in event.get('reason_flags', [])
                                or 'RENAME_NEW_NAME' in event.get('reason_flags', [])
                                for event in usn_events_by_record[record.number]
                            ),
                        }

                    is_fragmented = False
                    offset = record.record_offset
                    validation = None
                    cluster_usage = None

                    if stream.resident_data is not None:
                        metadata['resident_data_b64'] = base64.b64encode(stream.resident_data).decode('ascii')
                        validation = self._validate_format(
                            BytesMediaReader(stream.resident_data, source_id=f"ntfs-record-{record.number}:{stream.name or '$DATA'}"),
                            0,
                            len(stream.resident_data),
                            signature.extension,
                        )
                    elif stream.data_runs:
                        serialized_runs = []
                        for run in stream.data_runs:
                            serialized_runs.append({
                                'lcn': run.lcn,
                                'length_clusters': run.length_clusters,
                            })
                        metadata['data_runs'] = serialized_runs
                        is_fragmented = len(stream.data_runs) > 1
                        first_real_run = next((run for run in stream.data_runs if run.lcn is not None and run.length_clusters > 0), None)
                        if first_real_run is not None:
                            offset = first_real_run.lcn * volume_info.cluster_size
                        if cluster_bitmap is not None:
                            cluster_usage = cluster_bitmap.analyze_runs(stream.data_runs)
                            metadata['ntfs_cluster_usage'] = cluster_usage

                    extents = []
                    if stream.data_runs:
                        for run in stream.data_runs:
                            if run.length_clusters > 0 and run.lcn is not None:
                                extents.append(Extent(
                                    offset=run.lcn * volume_info.cluster_size,
                                    length=run.length_clusters * volume_info.cluster_size,
                                    lcn=run.lcn,
                                    sparse=False,
                                ))
                            elif run.length_clusters > 0 and run.lcn is None:
                                extents.append(Extent(
                                    offset=0,
                                    length=run.length_clusters * volume_info.cluster_size,
                                    sparse=True,
                                ))

                    has_sparse_extents = any(extent.sparse for extent in extents)
                    cluster_free_ratio = None
                    if cluster_usage and cluster_usage.get('free_ratio') is not None:
                        cluster_free_ratio = float(cluster_usage['free_ratio'])

                    result = self._build_scan_result(
                        source_id=source_device,
                        offset=offset,
                        size=stream.size,
                        signature=signature,
                        matched_signature='ntfs:mft',
                        discovery_method='ntfs_mft',
                        metadata=metadata,
                        filesystem='NTFS',
                        is_fragmented=is_fragmented,
                        validation=validation,
                        base_confidence=0.94 if stream.data_runs or stream.resident_data is not None else 0.72,
                        has_filesystem_metadata=True,
                        has_complete_extents=bool(stream.data_runs or stream.resident_data is not None),
                        cluster_free_ratio=cluster_free_ratio,
                        has_sparse_extents=has_sparse_extents,
                        is_compressed=stream.is_compressed,
                        is_encrypted=stream.is_encrypted,
                        extents=extents,
                    )
                    self.results.append(result)
                    self.stats['files_found'] += 1
                    category = get_extension_category(signature.extension)
                    file_counts[category] = file_counts.get(category, 0) + 1

            if include_raw_fragments and cluster_bitmap and not self.was_stopped():
                boot = self._aligned_read(volume_stream, 0, 512, volume_info.bytes_per_sector)
                if len(boot) == 512 and boot[510:512] == b'\x55\xaa':
                    total_sectors = int.from_bytes(boot[40:48], 'little')
                    cluster_count = total_sectors // volume_info.sectors_per_cluster
                    if (cluster_count > 1 and total_sectors * volume_info.bytes_per_sector <= volume_size
                            and len(cluster_bitmap.data) * 8 >= cluster_count):
                        reader = _HandleMediaReader(
                            self, volume_stream, source_device, volume_size, volume_info.bytes_per_sector
                        )
                        self._append_raw_fragments(
                            reader, volume_info.cluster_size, volume_info.bytes_per_sector,
                            0, cluster_count - 1, lambda index: cluster_bitmap.is_allocated(index) is False,
                            progress_callback,
                        )

            if progress_callback:
                progress_callback(
                    scanned_records,
                    scanned_records,
                    (
                        f"Varredura de metadados NTFS concluída • "
                        f"{self.stats['files_found']} encontrados • "
                        f"Imagens: {file_counts['image']} • "
                        f"Vídeos: {file_counts['video']} • "
                        f"Áudios: {file_counts['audio']} • "
                        f"Docs: {file_counts['document']} • "
                        f"Arquivos: {file_counts['archive']}"
                    ),
                )

    @staticmethod
    def _open_windows_drive(drive_path: str):
        """Abre um volume/disco no Windows usando a API nativa CreateFileW.
        
        Python open() não consegue abrir volumes crus no Windows pois não
        define as flags FILE_SHARE_READ|WRITE corretamente. Usar CreateFileW
        via ctypes é obrigatório para leitura de disco em baixo nível.
        """
        import ctypes
        import ctypes.wintypes as wintypes
        import msvcrt

        kernel32 = ctypes.windll.kernel32

        GENERIC_READ      = 0x80000000
        FILE_SHARE_READ   = 0x00000001
        FILE_SHARE_WRITE  = 0x00000002
        OPEN_EXISTING     = 3
        FILE_ATTRIBUTE_NORMAL = 0x80
        INVALID_HANDLE    = wintypes.HANDLE(-1).value

        # Define tipos exatos para prevenir Pointer Truncation e Access Violation fatal em x64
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE

        kernel32.DeviceIoControl.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
        ]
        kernel32.DeviceIoControl.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateFileW(
            drive_path,
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            None
        )

        if handle == INVALID_HANDLE or handle == -1:
            err = ctypes.get_last_error() or ctypes.GetLastError()
            if err == 5:
                raise PermissionError(f"Acesso negado a {drive_path}. Execute como Administrador.")
            raise OSError(f"CreateFileW falhou para {drive_path} (erro Windows {err})")

        # Obtém tamanho real do volume via IOCTL
        IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
        
        class DISK_LENGTH_INFO(ctypes.Structure):
            _fields_ = [("Length", ctypes.c_longlong)]

        length_info = DISK_LENGTH_INFO()
        bytes_returned = wintypes.DWORD(0)
        
        ok = kernel32.DeviceIoControl(
            handle,
            IOCTL_DISK_GET_LENGTH_INFO,
            None, 0,
            ctypes.byref(length_info), ctypes.sizeof(length_info),
            ctypes.byref(bytes_returned),
            None
        )

        if ok:
            drive_size = length_info.Length
        else:
            # Fallback: utiliza psutil para o tamanho
            try:
                import psutil
                letter = drive_path[-2:]  # ex: 'C:'
                for part in psutil.disk_partitions():
                    if part.device.startswith(letter):
                        usage = psutil.disk_usage(part.mountpoint)
                        drive_size = usage.total
                        break
                else:
                    drive_size = 0
            except Exception:
                drive_size = 0

        # Converte handle Win32 → fd → Python file object
        if drive_size <= 0:
            kernel32.CloseHandle(handle)
            raise OSError(f"Não foi possível determinar o tamanho de {drive_path}")

        class DiskGeometry(ctypes.Structure):
            _fields_ = [
                ('cylinders', ctypes.c_longlong),
                ('media_type', wintypes.DWORD),
                ('tracks_per_cylinder', wintypes.DWORD),
                ('sectors_per_track', wintypes.DWORD),
                ('bytes_per_sector', wintypes.DWORD),
            ]

        geometry = DiskGeometry()
        kernel32.DeviceIoControl(
            handle, 0x00070000, None, 0, ctypes.byref(geometry), ctypes.sizeof(geometry),
            ctypes.byref(bytes_returned), None,
        )
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except OSError:
            kernel32.CloseHandle(handle)
            raise
        drive_file = os.fdopen(fd, 'rb')
        drive_file.revivax_sector_size = geometry.bytes_per_sector or 512

        return drive_file, drive_size

    @contextmanager
    def _open_scan_source(self, drive_path: str):
        """Abre a origem da varredura com fechamento garantido do handle."""
        if os.name == 'nt' and self._is_windows_device_path(drive_path):
            normalized_path = drive_path
            if len(normalized_path) == 2 and normalized_path[1] == ':':
                normalized_path = r'\\.' + '\\' + normalized_path
            elif len(normalized_path) == 3 and normalized_path[1] == ':' and normalized_path[2] in ('\\', '/'):
                normalized_path = r'\\.' + '\\' + normalized_path[:2]
            drive, drive_size = self._open_windows_drive(normalized_path)
            try:
                yield drive, drive_size
            finally:
                drive.close()
            return

        disk = native_disk(drive_path)
        if disk:
            stream, size = open_native_disk(disk)
            with stream:
                yield stream, size
            return

        if not os.path.isfile(drive_path):
            raise ValueError("A origem deve ser um arquivo de imagem ou um volume compatível.")
        mode_flag = 'rb' if self.read_only else 'rb+'
        with open(drive_path, mode_flag) as drive:
            drive.seek(0, 2)
            drive_size = drive.tell()
            drive.seek(0)
            yield drive, drive_size

    def _open_source_stream(self, source_path: str):
        """Abre arquivo comum, volume cru ou imagem de forma uniforme."""
        if os.name == 'nt' and self._is_windows_device_path(source_path):
            normalized = source_path
            if len(normalized) == 2 and normalized[1] == ':':
                normalized = r'\\.' + '\\' + normalized
            elif len(normalized) == 3 and normalized[1] == ':' and normalized[2] in ('\\', '/'):
                normalized = r'\\.' + '\\' + normalized[:2]
            drive_file, _ = self._open_windows_drive(normalized)
            return drive_file
        disk = native_disk(source_path)
        if disk:
            return open_native_disk(disk)[0]
        return open_binary_stream(source_path)
    
    @staticmethod
    def _aligned_read(drive, offset: int, size: int, sector_size: int = 512) -> bytes:
        """Lê dados de volume cru com alinhamento de setor obrigatório (Windows)"""
        sector_size = getattr(drive, "revivax_sector_size", sector_size)
        aligned_offset = (offset // sector_size) * sector_size
        end = offset + size
        aligned_end = ((end + sector_size - 1) // sector_size) * sector_size
        aligned_size = aligned_end - aligned_offset
        
        try:
            drive.seek(aligned_offset)
            raw = drive.read(aligned_size)
        except OSError:
            return b''
        
        # Retorna apenas os bytes solicitados
        skip = offset - aligned_offset
        return raw[skip:skip + size]

    def _scan_fat32_filesystem(
        self,
        drive,
        drive_size: int,
        signatures: List[FileSignature],
        progress_callback: Optional[Callable] = None,
        source_id: str = "scan-source",
        *,
        include_uncatalogued: bool = False,
        include_raw_fragments: bool = False,
    ) -> bool:
        try:
            volume_info = read_fat32_boot_sector(drive)
            declared_end = volume_info.total_sectors * volume_info.bytes_per_sector
            if declared_end > drive_size:
                raise ValueError("Volume FAT32 incompleto.")
            cluster_count = (declared_end - volume_info.data_offset) // volume_info.cluster_size
            copies = read_fat32_tables(drive, volume_info)
            fat_index, fat = copies[0]
        except ValueError:
            drive.seek(0)
            return False

        signature_by_extension = {sig.extension.lower(): sig for sig in signatures}
        file_counts = {'image': 0, 'video': 0, 'audio': 0, 'document': 0, 'archive': 0, 'other': 0}
        media_reader = _HandleMediaReader(self, drive, source_id, drive_size, volume_info.bytes_per_sector)
        scanned_entries = 0
        mirrors = [copy for _, copy in copies[1:] if copy != fat]

        def cluster_free(cluster):
            entry = fat32_fat_entry(fat, cluster)
            if entry is None or any(fat32_fat_entry(mirror, cluster) != entry for mirror in mirrors):
                return None
            return entry == 0

        if progress_callback:
            progress_callback(0, 0, "Lendo diretorios FAT32...")

        for entry in fat32_iter_directory_entries(drive, volume_info, fat):
            if self._stop_event.is_set():
                break
            self._check_pause()
            scanned_entries += 1

            if (entry.is_directory or not 0 < entry.size <= cluster_count * volume_info.cluster_size
                    or not 2 <= entry.start_cluster < cluster_count + 2):
                continue

            extension = filename_extension(entry.name)
            signature = self._metadata_signature(signature_by_extension, extension, include_uncatalogued)
            if not signature:
                continue

            first_cluster_free = cluster_free(entry.start_cluster)
            if entry.is_deleted and first_cluster_free is True:
                clusters = fat32_contiguous_clusters(entry.start_cluster, entry.size, volume_info.cluster_size)
                chain_source = 'contiguous_deleted'
            else:
                clusters = fat32_cluster_chain(fat, entry.start_cluster)
                needed = (entry.size + volume_info.cluster_size - 1) // volume_info.cluster_size
                clusters = clusters[:needed] if needed else clusters
                chain_source = 'fat'
                if entry.is_deleted and len(clusters) <= 1:
                    clusters = fat32_contiguous_clusters(entry.start_cluster, entry.size, volume_info.cluster_size)
                    chain_source = 'contiguous_deleted_fallback'

            if not clusters:
                continue

            remaining = entry.size
            extents: List[Extent] = []
            source_extents = []
            for cluster in clusters:
                if not 2 <= cluster < cluster_count + 2:
                    break
                length = min(volume_info.cluster_size, remaining)
                if length <= 0:
                    break
                offset = volume_info.cluster_to_offset(cluster)
                extents.append(Extent(offset=offset, length=length, lcn=cluster, sparse=False))
                source_extents.append({'offset': offset, 'length': length})
                remaining -= length

            if not extents or remaining:
                continue

            free_clusters = 0
            allocated_clusters = 0
            unknown_clusters = 0
            for cluster in clusters:
                free = cluster_free(cluster)
                if free is None:
                    unknown_clusters += 1
                elif free:
                    free_clusters += 1
                else:
                    allocated_clusters += 1

            known_clusters = free_clusters + allocated_clusters
            cluster_free_ratio = (free_clusters / known_clusters) if known_clusters else None
            is_fragmented = any(clusters[index] + 1 != clusters[index + 1] for index in range(len(clusters) - 1))
            validation = None
            if not is_fragmented:
                validation = self._validate_format(media_reader, extents[0].offset, entry.size, signature.extension)

            metadata = {
                'original_path': entry.path,
                'scan_source': 'fat32_directory',
                'source_device': source_id,
                'filesystem': 'FAT32',
                'deleted': entry.is_deleted,
                'cluster_size': volume_info.cluster_size,
                'start_cluster': entry.start_cluster,
                'attributes': entry.attributes,
                'short_name': entry.short_name,
                'chain_source': chain_source,
                'fat_copy': fat_index,
                'fat_mirrors_disagree': bool(unknown_clusters and mirrors),
                'clusters': list(clusters),
                'source_extents': source_extents,
                'fat32_cluster_usage': {
                    'total_clusters': len(clusters),
                    'free_clusters': free_clusters,
                    'allocated_clusters': allocated_clusters,
                    'unknown_clusters': unknown_clusters,
                    'free_ratio': cluster_free_ratio,
                    'all_known_clusters_free': bool(known_clusters and allocated_clusters == 0),
                },
            }

            result = self._build_scan_result(
                source_id=source_id,
                offset=extents[0].offset,
                size=entry.size,
                signature=signature,
                matched_signature='fat32:directory',
                discovery_method='fat32_directory',
                metadata=metadata,
                filesystem='FAT32',
                is_fragmented=is_fragmented,
                validation=validation,
                base_confidence=0.86 if entry.is_deleted else 0.91,
                has_filesystem_metadata=True,
                has_complete_extents=unknown_clusters == 0,
                cluster_free_ratio=cluster_free_ratio,
                extents=extents,
            )
            self.results.append(result)
            self.stats['files_found'] += 1
            self.stats['bytes_scanned'] += entry.size
            category = get_extension_category(signature.extension)
            file_counts[category] = file_counts.get(category, 0) + 1

            if progress_callback and (scanned_entries == 1 or scanned_entries % 64 == 0):
                progress_callback(
                    scanned_entries,
                    0,
                    f"Lendo diretorios FAT32... {scanned_entries} entradas analisadas • {self.stats['files_found']} encontrados",
                )

        if include_raw_fragments and not self.was_stopped():
            if volume_info.active_fat is not None or len(copies) == volume_info.fat_count:
                self._append_raw_fragments(
                    media_reader, volume_info.cluster_size, volume_info.bytes_per_sector,
                    volume_info.data_offset, cluster_count,
                    lambda index: index + 2 != volume_info.root_cluster and cluster_free(index + 2),
                    progress_callback,
                )

        if progress_callback:
            progress_callback(
                scanned_entries,
                scanned_entries,
                (
                    f"Varredura FAT32 concluida • {self.stats['files_found']} encontrados • "
                    f"Imagens: {file_counts['image']} • Videos: {file_counts['video']} • "
                    f"Audios: {file_counts['audio']} • Docs: {file_counts['document']} • "
                    f"Arquivos: {file_counts['archive']}"
                ),
            )
        return True

    def _scan_exfat_filesystem(
        self,
        drive,
        drive_size: int,
        signatures: List[FileSignature],
        progress_callback: Optional[Callable] = None,
        source_id: str = "scan-source",
        *,
        include_uncatalogued: bool = False,
        include_raw_fragments: bool = False,
    ) -> bool:
        try:
            volume_info = read_exfat_boot_sector(drive)
            if volume_info.volume_length * volume_info.bytes_per_sector > drive_size:
                raise ValueError("Volume exFAT incompleto.")
            fat = read_exfat_table(drive, volume_info)
            root_directory_data = read_exfat_root_directory(drive, volume_info, fat)
        except ValueError:
            drive.seek(0)
            return False

        allocation_bitmap = read_exfat_allocation_bitmap(drive, volume_info, root_directory_data, fat)
        signature_by_extension = {sig.extension.lower(): sig for sig in signatures}
        file_counts = {'image': 0, 'video': 0, 'audio': 0, 'document': 0, 'archive': 0, 'other': 0}
        media_reader = _HandleMediaReader(self, drive, source_id, drive_size, volume_info.bytes_per_sector)
        scanned_entries = 0

        if progress_callback:
            progress_callback(0, 0, "Lendo diretorios exFAT...")

        for entry in exfat_iter_directory_entries(drive, volume_info, fat, root_directory_data=root_directory_data):
            if self._stop_event.is_set():
                break
            self._check_pause()
            scanned_entries += 1

            if (entry.is_directory or not 0 < entry.size <= volume_info.cluster_count * volume_info.cluster_size
                    or not 2 <= entry.start_cluster < volume_info.cluster_count + 2):
                continue

            extension = filename_extension(entry.name)
            signature = self._metadata_signature(signature_by_extension, extension, include_uncatalogued)
            if not signature:
                continue

            if entry.no_fat_chain:
                available = (volume_info.cluster_count + 2 - entry.start_cluster) * volume_info.cluster_size
                if entry.size > available:
                    continue
                clusters = exfat_contiguous_clusters(entry.start_cluster, entry.size, volume_info.cluster_size)
                chain_source = 'nofatchain_contiguous'
            else:
                clusters = exfat_cluster_chain(fat, entry.start_cluster)
                needed = (entry.size + volume_info.cluster_size - 1) // volume_info.cluster_size
                clusters = clusters[:needed] if needed else clusters
                chain_source = 'fat'

            if not clusters:
                continue

            remaining = entry.size
            extents: List[Extent] = []
            source_extents = []
            for cluster in clusters:
                if not 2 <= cluster < volume_info.cluster_count + 2:
                    break
                length = min(volume_info.cluster_size, remaining)
                if length <= 0:
                    break
                offset = volume_info.cluster_to_offset(cluster)
                extents.append(Extent(offset=offset, length=length, lcn=cluster, sparse=False))
                source_extents.append({'offset': offset, 'length': length})
                remaining -= length

            if not extents or remaining:
                continue

            cluster_usage = None
            cluster_free_ratio = None
            if allocation_bitmap is not None:
                cluster_usage = allocation_bitmap.analyze_clusters(clusters)
                if cluster_usage.get('free_ratio') is not None:
                    cluster_free_ratio = float(cluster_usage['free_ratio'])

            is_fragmented = any(clusters[index] + 1 != clusters[index + 1] for index in range(len(clusters) - 1))
            validation = None
            if not is_fragmented and entry.valid_data_length:
                validation = self._validate_format(
                    media_reader, extents[0].offset, entry.valid_data_length, signature.extension,
                )

            metadata = {
                'original_path': entry.path,
                'scan_source': 'exfat_directory',
                'source_device': source_id,
                'filesystem': 'exFAT',
                'deleted': entry.is_deleted,
                'cluster_size': volume_info.cluster_size,
                'start_cluster': entry.start_cluster,
                'attributes': entry.attributes,
                'no_fat_chain': entry.no_fat_chain,
                'valid_data_length': entry.valid_data_length,
                'secondary_count': entry.secondary_count,
                'entry_checksum_valid': entry.checksum_valid,
                'chain_source': chain_source,
                'clusters': list(clusters),
                'source_extents': source_extents,
            }
            if cluster_usage is not None:
                metadata['exfat_cluster_usage'] = cluster_usage

            result = self._build_scan_result(
                source_id=source_id,
                offset=extents[0].offset,
                size=entry.size,
                signature=signature,
                matched_signature='exfat:directory',
                discovery_method='exfat_directory',
                metadata=metadata,
                filesystem='exFAT',
                is_fragmented=is_fragmented,
                validation=validation,
                base_confidence=0.86 if entry.is_deleted else 0.91,
                has_filesystem_metadata=True,
                has_complete_extents=entry.checksum_valid,
                cluster_free_ratio=cluster_free_ratio,
                has_sparse_extents=entry.valid_data_length < entry.size,
                extents=extents,
            )
            self.results.append(result)
            self.stats['files_found'] += 1
            self.stats['bytes_scanned'] += entry.size
            category = get_extension_category(signature.extension)
            file_counts[category] = file_counts.get(category, 0) + 1

            if progress_callback and (scanned_entries == 1 or scanned_entries % 64 == 0):
                progress_callback(
                    scanned_entries,
                    0,
                    f"Lendo diretorios exFAT... {scanned_entries} entradas analisadas • {self.stats['files_found']} encontrados",
                )

        if include_raw_fragments and allocation_bitmap and not self.was_stopped():
            self._append_raw_fragments(
                media_reader, volume_info.cluster_size, volume_info.bytes_per_sector,
                volume_info.cluster_heap_byte_offset, volume_info.cluster_count,
                lambda number: allocation_bitmap.is_allocated(number + 2) is False, progress_callback,
            )

        if progress_callback:
            progress_callback(
                scanned_entries,
                scanned_entries,
                (
                    f"Varredura exFAT concluida • {self.stats['files_found']} encontrados • "
                    f"Imagens: {file_counts['image']} • Videos: {file_counts['video']} • "
                    f"Audios: {file_counts['audio']} • Docs: {file_counts['document']} • "
                    f"Arquivos: {file_counts['archive']}"
                ),
            )
        return True
        
    def _quick_scan(self,
                    drive,
                    drive_size: int,
                    signatures: list,
                    progress_callback,
                    sector_size: int):
        """
        Varredura rápida — mmap + single-pass greedy match.

        Melhorias vs versão anterior:
        - Tenta usar mmap (zero-copy, SO lida com paginação) quando possível
        - Para dispositivos RAW do Windows (que não suportam mmap), usa leitura
          alinhada com chunks de 16 MB (era 4 MB) para ~4× menos syscalls
        - Busca greedy single-pass: find() mais barato que loop nested
        - Padrões ordenados por comprimento desc para matches mais específicos primeiro
        """
        CHUNK   = 16 * 1024 * 1024   # 16 MB — sweet spot para HDDs e SSDs
        CHUNK   = (CHUNK // sector_size) * sector_size
        searchable, selected = self._search_signatures(signatures)
        flat_sigs = sorted(
            ((pattern, sig) for sig in searchable for pattern in sig.signatures),
            key=lambda item: len(item[0]), reverse=True,
        )
        if not flat_sigs:
            return
        max_sig = len(flat_sigs[0][0])
        OVERLAP = ((max_sig + OVERLAP_SAFETY_MARGIN + sector_size - 1) // sector_size) * sector_size
        file_counts = dict.fromkeys((item.category for item in FILE_SIGNATURES), 0)

        source_id = self.last_scan_context.get('volume_device') or "scan-source"
        media_reader = _HandleMediaReader(self, drive, source_id, drive_size, sector_size)

        # ── Tenta mmap (zero-copy) ────────────────────────────────────────────
        # mmap funciona em arquivos normais e imagens de disco; não funciona em
        # handles de dispositivo RAW do Windows (PHYSICALDRIVE) — nesse caso,
        # cairemos no loop de leitura alinhada abaixo.
        use_mmap = False
        mm = None
        try:
            fileno = drive.fileno()
            mm = mmap.mmap(fileno, 0, access=mmap.ACCESS_READ)
            use_mmap = True
            logger.debug("_quick_scan: usando mmap (zero-copy)")
        except (AttributeError, OSError, ValueError):
            logger.debug("_quick_scan: mmap indisponível, usando leitura alinhada 16MB")

        next_offset = 0

        def _process_buffer(search_buf: bytes, buf_base: int, limit: int):
            """Executa o single-pass greedy match num buffer já carregado."""
            nonlocal next_offset
            buf_pos = max(next_offset - buf_base, 0)
            while buf_base + buf_pos < limit and not self._stop_event.is_set():
                best_pos    = -1
                best_pat    = b''
                best_obj    = None

                for pattern, sig in flat_sigs:
                    found = search_buf.find(pattern, buf_pos)
                    if found == -1:
                        continue
                    if best_pos == -1 or found < best_pos or \
                       (found == best_pos and len(pattern) > len(best_pat)):
                        best_pos  = found
                        best_pat  = pattern
                        best_obj  = sig

                if best_pos == -1 or buf_base + best_pos >= limit:
                    break

                result, resume_at = self._raw_candidate(
                    drive, media_reader, buf_base + best_pos, best_pat, best_obj, selected, quick=True
                )
                if result:
                    self.results.append(result)
                    self.stats['files_found'] += 1
                    category = get_extension_category(result.extension)
                    file_counts[category] = file_counts.get(category, 0) + 1
                buf_pos = resume_at - buf_base
            next_offset = max(buf_base + buf_pos, limit)

        try:
            if use_mmap and mm is not None:
                # ── Caminho mmap: percorre com views, sem alocação extra ──────
                current_pos = 0
                while current_pos < drive_size and not self._stop_event.is_set():
                    self._check_pause()
                    if self._stop_event.is_set():
                        break

                    chunk_end  = min(current_pos + CHUNK + OVERLAP, drive_size)
                    search_buf = mm[current_pos:chunk_end]
                    read_amt = min(CHUNK, drive_size - current_pos)
                    _process_buffer(search_buf, current_pos, current_pos + read_amt)
                    self.stats['bytes_scanned'] += read_amt
                    current_pos += read_amt

                    if progress_callback:
                        pct_msg = (
                            f"Varredura rápida: {len(self.results)} encontrados \u2022 "
                            f"Imagens: {file_counts['image']} | Vídeos: {file_counts['video']} | "
                            f"Docs: {file_counts['document']} | Áudios: {file_counts['audio']} | "
                            f"Arquivos: {file_counts['archive']}"
                        )
                        progress_callback(current_pos, drive_size, pct_msg)

            else:
                # ── Caminho leitura alinhada (dispositivos RAW Windows) ───────
                current_pos = 0
                prev_tail   = b''
                while current_pos < drive_size and not self._stop_event.is_set():
                    self._check_pause()
                    if self._stop_event.is_set():
                        break

                    remaining = drive_size - current_pos
                    read_size = min(CHUNK, remaining)
                    try:
                        drive.seek(current_pos)
                        chunk = drive.read(read_size)
                    except OSError:
                        prev_tail = b''
                        current_pos += read_size
                        next_offset = current_pos
                        continue

                    if not chunk:
                        break

                    search_buf = prev_tail + chunk
                    buf_base   = current_pos - len(prev_tail)

                    chunk_end = current_pos + len(chunk)
                    deferred = max_sig - 1 if chunk_end < drive_size else 0
                    _process_buffer(search_buf, buf_base, chunk_end - deferred)

                    self.stats['bytes_scanned'] += len(chunk)
                    current_pos = chunk_end
                    prev_tail = search_buf[-deferred:] if deferred else b''

                    if progress_callback:
                        pct_msg = (
                            f"Varredura rápida: {len(self.results)} encontrados \u2022 "
                            f"Imagens: {file_counts['image']} | Vídeos: {file_counts['video']} | "
                            f"Docs: {file_counts['document']} | Áudios: {file_counts['audio']} | "
                            f"Arquivos: {file_counts['archive']}"
                        )
                        progress_callback(current_pos, drive_size, pct_msg)

        finally:
            if mm is not None:
                try:
                    mm.close()
                except (BufferError, ValueError) as exc:
                    logger.debug("Falha ao fechar mmap da varredura: %s", exc)


    def _deep_scan(self,
                   drive,
                   drive_size: int,
                   signatures: List[FileSignature],
                   progress_callback: Optional[Callable],
                   sector_size: int):
        """Varredura profunda com overlap entre chunks e checagem byte a byte."""
        chunk_size = max((DEEP_SCAN_CHUNK_SIZE // sector_size) * sector_size, sector_size)
        searchable, selected = self._search_signatures(signatures)
        patterns = {}
        for signature in searchable:
            for pattern in signature.signatures:
                patterns.setdefault(pattern, signature)
        if not patterns:
            return
        ordered_patterns = sorted(patterns, key=len, reverse=True)
        overlap = len(ordered_patterns[0]) - 1
        matcher = re.compile(b'|'.join(re.escape(pattern) for pattern in ordered_patterns))
        file_counts = dict.fromkeys((item.category for item in FILE_SIGNATURES), 0)
        source_id = self.last_scan_context.get('volume_device') or "scan-source"
        media_reader = _HandleMediaReader(self, drive, source_id, drive_size, sector_size)

        current_pos = 0
        next_offset = 0
        prev_tail = b''
        while current_pos < drive_size and not self._stop_event.is_set():
            self._check_pause()
            if self._stop_event.is_set():
                break
            read_size = min(chunk_size, drive_size - current_pos)
            try:
                drive.seek(current_pos)
                chunk = drive.read(read_size)
            except OSError:
                prev_tail = b''
                current_pos += read_size
                next_offset = current_pos
                continue

            if not chunk:
                break

            search_buffer = prev_tail + chunk
            buffer_base = current_pos - len(prev_tail)
            last_start = len(search_buffer)
            if current_pos + len(chunk) < drive_size:
                last_start -= overlap

            while not self._stop_event.is_set():
                match = matcher.search(search_buffer, max(next_offset - buffer_base, 0))
                if not match or match.start() >= last_start:
                    break

                matched_signature = match.group()
                sig = patterns[matched_signature]
                result, next_offset = self._raw_candidate(
                    drive, media_reader, buffer_base + match.start(), matched_signature, sig, selected, quick=False
                )
                if result:
                    self.results.append(result)
                    self.stats['files_found'] += 1
                    category = get_extension_category(result.extension)
                    file_counts[category] = file_counts.get(category, 0) + 1
            next_offset = max(next_offset, buffer_base + last_start)

            self.stats['bytes_scanned'] += len(chunk)
            current_pos += len(chunk)
            prev_tail = search_buffer[-overlap:] if overlap else b''

            if progress_callback:
                pct_msg = (
                    f"Varredura profunda: {len(self.results)} encontrados • "
                    f"Imagens: {file_counts['image']} | Vídeos: {file_counts['video']} | "
                    f"Docs: {file_counts['document']} | Áudios: {file_counts['audio']} | "
                    f"Arquivos: {file_counts['archive']}"
                )
                progress_callback(current_pos, drive_size, pct_msg)

    def _estimate_quick_file_size(self,
                                  drive,
                                  start_offset: int,
                                  signature: FileSignature,
                                  drive_size: int) -> int:
        """Usa heurística rápida menos agressiva para evitar truncamentos óbvios."""
        max_scan = min(signature.max_size, drive_size - start_offset)
        if max_scan <= 0:
            return 0

        if signature.footers:
            estimated = self._estimate_file_size(drive, start_offset, signature, drive_size)
            if estimated and 0 < estimated <= max_scan:
                return estimated

        header = self._aligned_read(drive, start_offset, 512)
        estimated = self._extract_size_from_header(header, signature)
        if estimated and 0 < estimated <= max_scan:
            return estimated

        category = get_extension_category(signature.extension)
        default_sizes = {
            'image': 8 * 1024 * 1024,
            'video': 128 * 1024 * 1024,
            'audio': 32 * 1024 * 1024,
            'document': 8 * 1024 * 1024,
            'archive': 32 * 1024 * 1024,
            'other': 4 * 1024 * 1024,
        }
        fallback_size = max(signature.min_size, default_sizes.get(category, default_sizes['other']))
        return min(fallback_size, max_scan)
    
    def _estimate_file_size(self,
                           drive,
                           start_offset: int,
                           signature: FileSignature,
                           drive_size: int) -> int:
        """Estima o tamanho de um arquivo encontrado"""
        max_scan = min(signature.max_size, drive_size - start_offset)
        
        # Se tem footer definido, procura por ele
        if signature.footers:
            chunk_size = 64 * 1024
            scanned = 0
            valid_footers = [footer for footer in signature.footers if isinstance(footer, (bytes, bytearray)) and footer]
            if not valid_footers:
                valid_footers = []
            
            while scanned < max_scan:
                chunk = self._aligned_read(drive, start_offset + scanned, min(chunk_size, max_scan - scanned))
                
                if not chunk:
                    break
                
                for footer in valid_footers:
                    pos = chunk.find(footer)
                    if pos != -1:
                        return scanned + pos + len(footer)

                overlap = len(max(valid_footers, key=len)) if valid_footers else 0
                advance = len(chunk) - overlap
                if advance <= 0:
                    break
                scanned += advance
        
        # Se não achou footer, usa heurísticas
        header = self._aligned_read(drive, start_offset, 512)
        
        # Tenta extrair tamanho do header para formatos conhecidos
        estimated_size = self._extract_size_from_header(header, signature)
        
        if estimated_size and estimated_size < max_scan:
            return estimated_size
        
        # Fallback: tamanho padrão baseado no tipo
        return min(1024 * 1024, max_scan)  # 1MB padrão
    
    def _extract_size_from_header(self, header: bytes, signature: FileSignature) -> Optional[int]:
        """Extrai tamanho do arquivo do header para formatos específicos"""
        try:
            if signature.extension in ['jpg', 'jpeg']:
                # Procura por segmentos JPEG
                i = 2
                while i < len(header) - 2:
                    marker = header[i]
                    if marker == 0xFF:
                        marker_type = header[i + 1]
                        if marker_type == 0xD9:  # EOI
                            return i + 2
                        elif marker_type in [0xD8, 0xD9, 0x00]:
                            i += 2
                        elif marker_type in [0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7]:
                            i += 2
                        else:
                            length = struct.unpack('>H', header[i+2:i+4])[0]
                            i += 2 + length
                    else:
                        i += 1
                        
            elif signature.extension == 'png':
                # PNG: procura chunk IEND
                if b'IEND' in header:
                    i = header.find(b'IEND')
                    return i + 8  # IEND + CRC
                    
            elif signature.extension == 'gif':
                # GIF: procura trailer
                if b'\x00\x3b' in header:
                    return header.find(b'\x00\x3b') + 2
                    
            elif signature.extension == 'zip':
                # ZIP: procura EOCD
                if b'PK\x05\x06' in header:
                    return header.find(b'PK\x05\x06') + 22
                    
        except (IndexError, struct.error, ValueError) as exc:
            logger.debug("Falha ao estimar tamanho pelo header para %s: %s", signature.extension, exc)
            
        return None
    
    def _calculate_confidence(self,
                             drive,
                             offset: int,
                             signature: FileSignature,
                             estimated_size: int) -> float:
        """Calcula confiança da recuperação (0.0 a 1.0)"""
        confidence = 0.5  # Base
        
        # Verifica se o tamanho está dentro dos limites
        if signature.min_size <= estimated_size <= signature.max_size:
            confidence += 0.2
        
        # Verifica footer se disponível
        if signature.footers:
            tail_size = min(estimated_size, 100)
            tail = self._aligned_read(drive, offset + estimated_size - tail_size, tail_size)
            for footer in signature.footers:
                if footer in tail:
                    confidence += 0.3
                    break
        
        # Verifica integridade do header
        header = self._aligned_read(drive, offset, 512)
        if self._verify_header_integrity(header, signature):
            confidence += 0.2
        
        return min(confidence, 1.0)
    
    def _verify_header_integrity(self, header: bytes, signature: FileSignature) -> bool:
        """Verifica integridade básica do header"""
        if len(header) < 8:
            return False
            
        # Verificações específicas por formato
        if signature.extension in ['jpg', 'jpeg']:
            return header[0:2] == b'\xff\xd8'
        elif signature.extension == 'png':
            return header[0:8] == b'\x89PNG\r\n\x1a\n'
        elif signature.extension == 'pdf':
            return header[0:4] == b'%PDF'
        elif signature.extension in ['docx', 'xlsx', 'pptx']:
            return header[0:4] == b'PK\x03\x04'
            
        return True
    
    def _format_size(self, size_bytes: int) -> str:
        """Formata tamanho em bytes para string legível"""
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if size_bytes < 1024:
                return f"{size_bytes:.2f} {unit}"
            size_bytes /= 1024
        return f"{size_bytes:.2f} PB"
    
    def get_stats(self) -> Dict:
        """Retorna estatísticas da varredura"""
        stats = self.stats.copy()
        if stats['start_time']:
            stats['elapsed_time'] = time.time() - stats['start_time']
        return stats


def get_available_drives() -> List[Dict]:
    """Retorna lista de drives disponíveis no sistema"""
    drives = []
    system_drive = os.environ.get('SystemDrive', 'C:').upper()
    system_root = Path(os.environ.get('SystemRoot', os.sep)).anchor.upper() if os.name == 'nt' else '/'
    
    try:
        import psutil
        
        for partition in psutil.disk_partitions():
            try:
                usage = psutil.disk_usage(partition.mountpoint)
                drives.append({
                    'device': partition.device,
                    'mountpoint': partition.mountpoint,
                    'scan_target': partition.device if os.name == 'nt' else partition.mountpoint,
                    'raw_device': os.name == 'nt',
                    'fstype': partition.fstype,
                    'opts': partition.opts,
                    'total': usage.total,
                    'used': usage.used,
                    'free': usage.free,
                    'percent': usage.percent,
                    'is_system': _is_system_partition(partition.mountpoint, system_drive, system_root),
                })
            except PermissionError:
                drives.append({
                    'device': partition.device,
                    'mountpoint': partition.mountpoint,
                    'scan_target': partition.device if os.name == 'nt' else partition.mountpoint,
                    'raw_device': os.name == 'nt',
                    'fstype': partition.fstype,
                    'opts': partition.opts,
                    'total': 0,
                    'used': 0,
                    'free': 0,
                    'percent': 0,
                    'error': 'Permission denied',
                    'is_system': _is_system_partition(partition.mountpoint, system_drive, system_root),
                })
    except ImportError:
        logger.warning("psutil não instalado. Usando método alternativo.")
        
        # Windows
        if os.name == 'nt':
            import string
            import ctypes
            
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
            for letter in string.ascii_uppercase:
                if bitmask & 1:
                    drive_path = f"{letter}:\\"
                    drives.append({
                        'device': drive_path,
                        'mountpoint': drive_path,
                        'scan_target': drive_path,
                        'raw_device': True,
                        'fstype': 'unknown',
                        'opts': '',
                        'total': 0,
                        'used': 0,
                        'free': 0,
                        'percent': 0,
                        'is_system': _is_system_partition(drive_path, system_drive, system_root),
                    })
                bitmask >>= 1
    
    drives.extend({
        'device': disk.path,
        'scan_target': disk.path,
        'mountpoint': '',
        'label': disk.label,
        'fstype': None,
        'raw_device': True,
        'total': disk.size,
        'used': None,
        'free': None,
        'percent': None,
        'is_system': False,
    } for disk in available_native_disks())
    return drives


def _is_system_partition(mountpoint: str, system_drive: str, system_root: str) -> bool:
    normalized = (mountpoint or '').replace('/', '\\').rstrip('\\').upper()
    if os.name == 'nt':
        return bool(normalized) and normalized == system_drive.rstrip('\\').upper()
    return (mountpoint or '/') == system_root


if __name__ == '__main__':
    # Teste do scanner
    logging.basicConfig(level=logging.INFO)
    
    print("Drives disponíveis:")
    for drive in get_available_drives():
        print(f"  {drive['device']} - {drive['mountpoint']} ({drive.get('fstype', 'unknown')})")
