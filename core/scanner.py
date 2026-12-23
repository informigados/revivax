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
from contextlib import contextmanager
from pathlib import Path
from typing import List, Dict, Optional, Callable
from dataclasses import dataclass, field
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
    is_cluster_free as fat32_is_cluster_free,
    iter_directory_entries as fat32_iter_directory_entries,
    read_boot_sector as read_fat32_boot_sector,
    read_fat as read_fat32_table,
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
from .formats import JPEGParser, MP3Parser, MP4MOVParser, PDFParser, PNGParser, SQLiteParser, WAVParser, ZIPOpenXMLParser
from .io.media import BytesMediaReader, FileMediaReader
from .scoring import score_from_validation
from .signatures import SignatureCatalog

logger = logging.getLogger(__name__)

WINDOWS_DRIVE_RE = re.compile(r'[A-Za-z]:\\?')
WINDOWS_ROOTED_PATH_RE = re.compile(r'[A-Za-z]:\\.*')
WINDOWS_RAW_DEVICE_RE = re.compile(r'\\\\\.\\PHYSICALDRIVE\d+', re.IGNORECASE)
# Margem extra para não perder assinaturas que cruzam a borda do chunk.
OVERLAP_SAFETY_MARGIN = 16
# Chunk base da varredura profunda, alinhado por setor depois.
DEEP_SCAN_CHUNK_SIZE = 2 * 1024 * 1024

EXTENSION_CATEGORY_MAP = {
    'jpg': 'image', 'jpeg': 'image', 'png': 'image', 'gif': 'image', 'bmp': 'image',
    'tiff': 'image', 'webp': 'image', 'avif': 'image', 'psd': 'image', 'svg': 'image',
    'ico': 'image',
    'mp4': 'video', 'avi': 'video', 'mkv': 'video', 'mov': 'video', 'wmv': 'video',
    'flv': 'video',
    'mp3': 'audio', 'wav': 'audio', 'flac': 'audio', 'ogg': 'audio', 'aac': 'audio',
    'm4a': 'audio',
    'pdf': 'document', 'doc': 'document', 'docx': 'document', 'xls': 'document',
    'xlsx': 'document', 'ppt': 'document', 'pptx': 'document', 'txt': 'document',
    'rtf': 'document',
    'zip': 'archive', 'rar': 'archive', '7z': 'archive', 'gz': 'archive',
    'bz2': 'archive', 'tar': 'archive',
    'sqlite': 'database', 'sqlite3': 'database', 'db': 'database',
}


def get_extension_category(extension: str) -> str:
    """Retorna a categoria funcional de uma extensão."""
    return EXTENSION_CATEGORY_MAP.get((extension or '').lower(), 'other')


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

    return target_path != '/'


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


@dataclass
class FileSignature:
    """Assinatura de arquivo para identificação"""
    name: str
    extension: str
    mime_type: str
    signatures: List[bytes]  # Múltiplas assinaturas possíveis
    footers: List[bytes] = field(default_factory=list)
    max_size: int = 100 * 1024 * 1024  # 100MB padrão
    min_size: int = 0


class _HandleMediaReader:
    """Read-at adapter for the existing scanner handle path."""

    def __init__(self, scanner: "DiskScanner", handle, source_id: str, size: int, sector_size: int):
        self._scanner = scanner
        self._handle = handle
        self.source_id = source_id
        self.size = size
        self._sector_size = sector_size

    def read_at(self, offset: int, size: int) -> bytes:
        return self._scanner._aligned_read(self._handle, offset, size, self._sector_size)


# Assinaturas de arquivos suportados
FILE_SIGNATURES = [
    # ── Imagens ────────────────────────────────────────────────
    FileSignature(
        name="JPEG Image", extension="jpg", mime_type="image/jpeg",
        signatures=[b'\xff\xd8\xff\xe0', b'\xff\xd8\xff\xe1',
                    b'\xff\xd8\xff\xe8', b'\xff\xd8\xff\xdb'],
        footers=[b'\xff\xd9'],
        min_size=4 * 1024,          # mínimo 4 KB
        max_size=50 * 1024 * 1024
    ),
    FileSignature(
        name="PNG Image", extension="png", mime_type="image/png",
        signatures=[b'\x89PNG\r\n\x1a\n'],
        footers=[b'IEND\xaeB`\x82'],
        min_size=1 * 1024,
        max_size=30 * 1024 * 1024
    ),
    FileSignature(
        name="GIF Image", extension="gif", mime_type="image/gif",
        signatures=[b'GIF87a', b'GIF89a'],
        footers=[b'\x00\x3b'],
        min_size=512,
        max_size=10 * 1024 * 1024
    ),
    FileSignature(
        name="BMP Image", extension="bmp", mime_type="image/bmp",
        signatures=[b'BM'],
        min_size=54,                # BMP header mínimo
        max_size=20 * 1024 * 1024
    ),
    FileSignature(
        name="TIFF Image", extension="tiff", mime_type="image/tiff",
        signatures=[b'II*\x00', b'MM\x00*'],
        min_size=1 * 1024,
        max_size=50 * 1024 * 1024
    ),
    FileSignature(
        name="WebP Image", extension="webp", mime_type="image/webp",
        signatures=[b'RIFF\x00\x00\x00\x00WEBP', b'WEBP'],  # mais específico
        min_size=1 * 1024,
        max_size=20 * 1024 * 1024
    ),
    FileSignature(
        name="AVIF Image", extension="avif", mime_type="image/avif",
        signatures=[b'\x00\x00\x00\x20ftypavif'],
        min_size=1 * 1024,
        max_size=20 * 1024 * 1024
    ),
    FileSignature(
        name="ICO Icon", extension="ico", mime_type="image/x-icon",
        signatures=[b'\x00\x00\x01\x00'],
        min_size=40,
        max_size=5 * 1024 * 1024
    ),

    # ── Vídeos ─────────────────────────────────────────────────
    FileSignature(
        name="MP4 Video", extension="mp4", mime_type="video/mp4",
        signatures=[b'ftypmp4', b'ftypisom', b'ftypM4V ', b'ftyp'],
        min_size=1 * 1024 * 1024,   # vídeos têm > 1 MB
        max_size=2 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="AVI Video", extension="avi", mime_type="video/x-msvideo",
        signatures=[b'RIFF\x00\x00\x00\x00AVI '],  # mais específico que 'RIFF'
        min_size=1 * 1024 * 1024,
        max_size=2 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="MKV Video", extension="mkv", mime_type="video/x-matroska",
        signatures=[b'\x1aE\xdf\xa3'],
        min_size=1 * 1024 * 1024,
        max_size=4 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="MOV Video", extension="mov", mime_type="video/quicktime",
        signatures=[b'ftypqt  ', b'moov'],
        min_size=1 * 1024 * 1024,
        max_size=2 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="WMV Video", extension="wmv", mime_type="video/x-ms-wmv",
        signatures=[b'\x30\x26\xb2\x75\x8e\x66\xcf\x11'],
        min_size=512 * 1024,
        max_size=2 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="FLV Video", extension="flv", mime_type="video/x-flv",
        signatures=[b'FLV\x01'],
        min_size=512 * 1024,
        max_size=1 * 1024 * 1024 * 1024
    ),

    # ── Documentos ─────────────────────────────────────────────
    FileSignature(
        name="PDF Document", extension="pdf", mime_type="application/pdf",
        signatures=[b'%PDF-1.'],
        footers=[b'%%EOF'],
        min_size=4 * 1024,
        max_size=100 * 1024 * 1024
    ),
    FileSignature(
        name="Microsoft Word", extension="doc", mime_type="application/msword",
        signatures=[b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'],
        min_size=8 * 1024,
        max_size=50 * 1024 * 1024
    ),
    FileSignature(
        name="Microsoft Word (OpenXML)", extension="docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        signatures=[b'PK\x03\x04'],  # ZIP header — usado por docx/xlsx/pptx
        min_size=8 * 1024,
        max_size=50 * 1024 * 1024
    ),
    FileSignature(
        name="Microsoft Excel (OpenXML)", extension="xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        signatures=[b'PK\x03\x04\x14\x00\x06\x00'],  # ZIP local file header específico
        min_size=8 * 1024,
        max_size=50 * 1024 * 1024
    ),
    FileSignature(
        name="Microsoft PowerPoint (OpenXML)", extension="pptx",
        mime_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        signatures=[b'PK\x03\x04\x14\x00\x00\x00'],
        min_size=16 * 1024,
        max_size=100 * 1024 * 1024
    ),
    FileSignature(
        name="Rich Text Format", extension="rtf", mime_type="application/rtf",
        signatures=[b'{\\rtf1'],
        min_size=1 * 1024,
        max_size=20 * 1024 * 1024
    ),

    # ── Áudio ──────────────────────────────────────────────────
    FileSignature(
        name="MP3 Audio", extension="mp3", mime_type="audio/mpeg",
        signatures=[b'ID3'],        # somente ID3 tag — \xff\xfb muito frequente
        min_size=64 * 1024,
        max_size=500 * 1024 * 1024
    ),
    FileSignature(
        name="WAV Audio", extension="wav", mime_type="audio/wav",
        signatures=[b'RIFF\x00\x00\x00\x00WAVE'],  # mais específico
        min_size=44,
        max_size=500 * 1024 * 1024
    ),
    FileSignature(
        name="FLAC Audio", extension="flac", mime_type="audio/flac",
        signatures=[b'fLaC'],
        min_size=64 * 1024,
        max_size=500 * 1024 * 1024
    ),
    FileSignature(
        name="OGG Audio", extension="ogg", mime_type="audio/ogg",
        signatures=[b'OggS'],
        min_size=64 * 1024,
        max_size=500 * 1024 * 1024
    ),
    FileSignature(
        name="AAC Audio", extension="aac", mime_type="audio/aac",
        signatures=[b'\xff\xf1', b'\xff\xf9'],
        min_size=64 * 1024,
        max_size=200 * 1024 * 1024
    ),

    # ── Arquivos Compactados ────────────────────────────────────
    FileSignature(
        name="ZIP Archive", extension="zip", mime_type="application/zip",
        signatures=[b'PK\x03\x04'],
        footers=[b'PK\x05\x06'],
        min_size=1 * 1024,
        max_size=2 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="RAR Archive", extension="rar", mime_type="application/x-rar",
        signatures=[b'Rar!\x1a\x07\x00', b'Rar!\x1a\x07\x01\x00'],
        min_size=1 * 1024,
        max_size=2 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="7-Zip Archive", extension="7z", mime_type="application/x-7z-compressed",
        signatures=[b"7z\xbc\xaf'\x1c"],
        min_size=1 * 1024,
        max_size=2 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="GZIP Archive", extension="gz", mime_type="application/gzip",
        signatures=[b'\x1f\x8b\x08'],
        min_size=512,
        max_size=2 * 1024 * 1024 * 1024
    ),
    FileSignature(
        name="SQLite Database", extension="sqlite", mime_type="application/vnd.sqlite3",
        signatures=[b'SQLite format 3\x00'],
        min_size=512,
        max_size=50 * 1024 * 1024 * 1024
    ),
]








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
            'zip': zip_parser,
            'docx': zip_parser,
            'xlsx': zip_parser,
            'pptx': zip_parser,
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
                   prepared: bool = False) -> List[ScanResult]:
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
        self.last_scan_context = get_scan_target_context(drive_path, mode)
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

        signatures = SignatureCatalog.from_signatures(FILE_SIGNATURES).filter_extensions(file_types)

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
                    self._scan_folder_deep_ntfs(drive_path, signatures, progress_callback, context)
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
                    if self._scan_fat32_filesystem(drive, drive_size, signatures, progress_callback, drive_path):
                        self.last_scan_context.update({
                            'filesystem': 'FAT32',
                            'strategy': 'fat32_directory',
                            'note_code': 'fat32_filesystem_metadata',
                        })
                        self.stats['elapsed_time'] = time.time() - self.stats['start_time']
                        logger.info("Varredura FAT32 concluida. %s arquivos encontrados.", len(self.results))
                        return self.results
                    if self._scan_exfat_filesystem(drive, drive_size, signatures, progress_callback, drive_path):
                        self.last_scan_context.update({
                            'filesystem': 'exFAT',
                            'strategy': 'exfat_directory',
                            'note_code': 'exfat_filesystem_metadata',
                        })
                        self.stats['elapsed_time'] = time.time() - self.stats['start_time']
                        logger.info("Varredura exFAT concluida. %s arquivos encontrados.", len(self.results))
                        return self.results
                    self._deep_scan(drive, drive_size, signatures, progress_callback, sector_size)

        except PermissionError:
            logger.error(f"Permissão negada para acessar {drive_path}. Execute como administrador.")
            raise
        except Exception as e:
            logger.error(f"Erro durante varredura: {e}")
            raise

        self.stats['elapsed_time'] = time.time() - self.stats['start_time']
        logger.info(f"Varredura concluída. {len(self.results)} arquivos encontrados em {self.stats['elapsed_time']:.2f}s")
        return self.results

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
            if validation is not None and validation.size_estimate and validation.size_estimate > 0:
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

    @staticmethod
    def _is_windows_device_path(path: str) -> bool:
        """Distingue volumes/discos crus de arquivos comuns no Windows."""
        normalized = path.replace('/', '\\')
        if normalized.startswith(r'\\.\PHYSICALDRIVE'):
            return True
        return len(normalized) in (2, 3) and normalized[1] == ':' and (
            len(normalized) == 2 or normalized[2] == '\\'
        )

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

        idx = 0
        for dirpath, dirnames, filenames in os.walk(folder_path):
            if self._stop_event.is_set():
                break

            # Filtra pastas inacessíveis sem disparar alertas (evita lentidão no log)
            accessible = []
            for d in dirnames:
                full = os.path.join(dirpath, d)
                try:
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
                
                try:
                    file_size = os.path.getsize(filepath)
                    self.stats['bytes_scanned'] += file_size

                    with open(filepath, 'rb') as f:
                        header = f.read(32)

                    for sig in signatures:
                        matched = False
                        for magic in sig.signatures:
                            if header[:len(magic)] == magic:
                                metadata = {
                                    'original_path': filepath,
                                    'filename': fn,
                                }
                                validation = None
                                try:
                                    with FileMediaReader(filepath) as reader:
                                        validation = self._validate_format(reader, 0, file_size, sig.extension)
                                except (OSError, ValueError) as exc:
                                    logger.debug("Falha ao validar formato de %s: %s", filepath, exc)

                                result = self._build_scan_result(
                                    source_id=filepath,
                                    offset=idx,
                                    size=file_size,
                                    signature=sig,
                                    matched_signature=magic,
                                    discovery_method='filesystem_walk',
                                    metadata=metadata,
                                    validation=validation,
                                    base_confidence=0.9,
                                    has_filesystem_metadata=True,
                                    has_complete_extents=True,
                                )
                                self.results.append(result)
                                self.stats['files_found'] += 1
                                cat = get_extension_category(sig.extension)
                                file_counts[cat] += 1
                                matched = True
                                break
                        if matched:
                            break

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
    ) -> None:
        context = context or get_scan_target_context(folder_path, ScanMode.DEEP)
        source_device = context.get('volume_device') or folder_path
        mountpoint = context.get('volume_mountpoint') or Path(folder_path).anchor
        normalized_folder = _normalize_path_for_match(folder_path)
        normalized_mount = _normalize_path_for_match(mountpoint)
        relative_folder = normalized_folder[len(normalized_mount):].strip('\\/')
        folder_components = [part for part in relative_folder.split('\\') if part]
        signature_by_extension = {sig.extension.lower(): sig for sig in signatures}
        file_counts = {'image': 0, 'video': 0, 'audio': 0, 'document': 0, 'archive': 0, 'other': 0}

        with self._open_source_stream(source_device) as stream:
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
                    extension_source = stream_display_name if '.' in stream_display_name else record.name
                    extension = extension_source.rsplit('.', 1)[-1].lower() if '.' in extension_source else ''
                    signature = signature_by_extension.get(extension)
                    if not signature:
                        continue
                    if stream.resident_data is None and not stream.data_runs:
                        continue

                    original_path = mountpoint.rstrip('\\/') + ('\\' if record.full_path else '') + record.full_path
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

            if progress_callback:
                progress_callback(
                    scanned_records,
                    scanned_records,
                    (
                        f"Varredura profunda em pasta (NTFS) concluída • "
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
    ) -> bool:
        try:
            volume_info = read_fat32_boot_sector(drive)
            fat = read_fat32_table(drive, volume_info)
        except ValueError:
            drive.seek(0)
            return False

        signature_by_extension = {sig.extension.lower(): sig for sig in signatures}
        file_counts = {'image': 0, 'video': 0, 'audio': 0, 'document': 0, 'archive': 0, 'other': 0}
        media_reader = _HandleMediaReader(self, drive, source_id, drive_size, volume_info.bytes_per_sector)
        scanned_entries = 0

        if progress_callback:
            progress_callback(0, 0, "Lendo diretorios FAT32...")

        for entry in fat32_iter_directory_entries(drive, volume_info, fat):
            if self._stop_event.is_set():
                break
            self._check_pause()
            scanned_entries += 1

            if entry.is_directory or entry.size <= 0 or entry.start_cluster < 2:
                continue

            extension = entry.name.rsplit('.', 1)[-1].lower() if '.' in entry.name else ''
            signature = signature_by_extension.get(extension)
            if not signature:
                continue

            first_cluster_free = fat32_is_cluster_free(fat, entry.start_cluster)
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
                length = min(volume_info.cluster_size, remaining)
                if length <= 0:
                    break
                offset = volume_info.cluster_to_offset(cluster)
                extents.append(Extent(offset=offset, length=length, lcn=cluster, sparse=False))
                source_extents.append({'offset': offset, 'length': length})
                remaining -= length

            if not extents:
                continue

            free_clusters = 0
            allocated_clusters = 0
            unknown_clusters = 0
            for cluster in clusters:
                cluster_free = fat32_is_cluster_free(fat, cluster)
                if cluster_free is None:
                    unknown_clusters += 1
                elif cluster_free:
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
                has_complete_extents=bool(source_extents),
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
    ) -> bool:
        try:
            volume_info = read_exfat_boot_sector(drive)
            fat = read_exfat_table(drive, volume_info)
            root_directory_data = read_exfat_root_directory(drive, volume_info, fat)
        except ValueError:
            drive.seek(0)
            return False

        allocation_bitmap = read_exfat_allocation_bitmap(drive, volume_info, root_directory_data)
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

            if entry.is_directory or entry.size <= 0 or entry.start_cluster < 2:
                continue

            extension = entry.name.rsplit('.', 1)[-1].lower() if '.' in entry.name else ''
            signature = signature_by_extension.get(extension)
            if not signature:
                continue

            if entry.no_fat_chain:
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
                length = min(volume_info.cluster_size, remaining)
                if length <= 0:
                    break
                offset = volume_info.cluster_to_offset(cluster)
                extents.append(Extent(offset=offset, length=length, lcn=cluster, sparse=False))
                source_extents.append({'offset': offset, 'length': length})
                remaining -= length

            if not extents:
                continue

            cluster_usage = None
            cluster_free_ratio = None
            if allocation_bitmap is not None:
                cluster_usage = allocation_bitmap.analyze_clusters(clusters)
                if cluster_usage.get('free_ratio') is not None:
                    cluster_free_ratio = float(cluster_usage['free_ratio'])

            is_fragmented = any(clusters[index] + 1 != clusters[index + 1] for index in range(len(clusters) - 1))
            validation = None
            if not is_fragmented:
                validation = self._validate_format(media_reader, extents[0].offset, entry.size, signature.extension)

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
                has_complete_extents=bool(source_extents),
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
                    f"Lendo diretorios exFAT... {scanned_entries} entradas analisadas • {self.stats['files_found']} encontrados",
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
        max_sig = max((len(pattern) for sig in signatures for pattern in sig.signatures), default=16)
        OVERLAP = ((max_sig + OVERLAP_SAFETY_MARGIN + sector_size - 1) // sector_size) * sector_size

        file_counts = {'image':0,'video':0,'audio':0,'document':0,'archive':0,'other':0}

        # Pre-build flat sig list ONCE — sorted by pattern length desc
        flat_sigs = []
        for sig in signatures:
            min_skip = max(sig.min_size, sector_size * 4)
            for pattern in sig.signatures:
                flat_sigs.append((pattern, sig, min_skip))
        flat_sigs.sort(key=lambda x: len(x[0]), reverse=True)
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
                best_skip   = sector_size * 4

                for pattern, sig, min_skip in flat_sigs:
                    found = search_buf.find(pattern, buf_pos)
                    if found == -1:
                        continue
                    if best_pos == -1 or found < best_pos or \
                       (found == best_pos and len(pattern) > len(best_pat)):
                        best_pos  = found
                        best_pat  = pattern
                        best_obj  = sig
                        best_skip = min_skip

                if best_pos == -1 or buf_base + best_pos >= limit:
                    break

                absolute_pos = buf_base + best_pos
                if best_obj is not None:
                    file_size = self._estimate_quick_file_size(
                        drive,
                        start_offset=absolute_pos,
                        signature=best_obj,
                        drive_size=drive_size,
                    )
                    validation = self._validate_format(media_reader, absolute_pos, file_size, best_obj.extension)
                    result = self._build_scan_result(
                        source_id=media_reader.source_id,
                        offset=absolute_pos,
                        size=file_size,
                        signature=best_obj,
                        matched_signature=best_pat,
                        discovery_method='raw_signature_quick',
                        validation=validation,
                        base_confidence=0.65,
                        has_generic_size=validation is None and not best_obj.footers,
                        extents=[Extent(offset=absolute_pos, length=file_size)] if file_size else [],
                    )
                    self.results.append(result)
                    self.stats['files_found'] += 1
                    cat = get_extension_category(best_obj.extension)
                    file_counts[cat] = file_counts.get(cat, 0) + 1

                buf_pos = best_pos + min(best_skip, max(file_size, len(best_pat)))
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
                    prev_tail = search_buf[-deferred:] if deferred else b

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
        max_sig_len = max((len(pattern) for sig in signatures for pattern in sig.signatures), default=16)
        overlap = max_sig_len - 1

        file_counts = {'image': 0, 'video': 0, 'audio': 0, 'document': 0, 'archive': 0, 'other': 0}
        source_id = self.last_scan_context.get('volume_device') or "scan-source"
        media_reader = _HandleMediaReader(self, drive, source_id, drive_size, sector_size)

        patterns = {}
        for signature in signatures:
            for pattern in signature.signatures:
                patterns.setdefault(pattern, signature)
        matcher = re.compile(b'|'.join(re.escape(pattern) for pattern in patterns))
        if not patterns:
            return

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
                absolute_pos = buffer_base + match.start()
                file_size = self._estimate_file_size(drive, absolute_pos, sig, drive_size)
                confidence = self._calculate_confidence(drive, absolute_pos, sig, file_size)
                validation = self._validate_format(media_reader, absolute_pos, file_size, sig.extension)
                result = self._build_scan_result(
                    source_id=media_reader.source_id,
                    offset=absolute_pos,
                    size=file_size,
                    signature=sig,
                    matched_signature=matched_signature,
                    discovery_method='raw_signature_deep',
                    validation=validation,
                    base_confidence=confidence,
                    has_generic_size=validation is None and not sig.footers,
                    extents=[Extent(offset=absolute_pos, length=file_size)] if file_size else [],
                )
                self.results.append(result)
                self.stats['files_found'] += 1
                cat = get_extension_category(sig.extension)
                file_counts[cat] = file_counts.get(cat, 0) + 1
                next_offset = absolute_pos + max(
                    len(matched_signature),
                    min(file_size, max(sig.min_size, sector_size * 4))
                )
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
                        'fstype': 'unknown',
                        'opts': '',
                        'total': 0,
                        'used': 0,
                        'free': 0,
                        'percent': 0,
                        'is_system': _is_system_partition(drive_path, system_drive, system_root),
                    })
                bitmask >>= 1
    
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
