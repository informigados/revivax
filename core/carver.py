"""
RevivaX - Carver Module
Módulo de extração de arquivos (File Carving)
"""

import os
import re
import hashlib
import logging
import base64
import stat
from pathlib import Path
from typing import List, Dict, Optional, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import uuid4
import threading

from .scanner import DiskScanner, ScanResult, SIGNATURES_BY_EXTENSION
from .formats import (
    CABParser, ISO9660Parser, JPEGParser, MP3Parser, MP4MOVParser, OLEParser, PDFParser, PNGParser,
    RIFFParser, SQLiteParser, TARParser, WAVParser, ZIPOpenXMLParser,
)
from .io import BytesMediaReader, FileMediaReader
from .io.devices import destination_is_on_disk, native_disk, open_native_disk
from .repairs import repair_recovered_file

logger = logging.getLogger(__name__)


def _output_stamp() -> str:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return f"{timestamp}_{uuid4().hex[:12]}"

# Mantido alinhado ao scanner para leituras sequenciais mais consistentes
# durante carving em dispositivos/imagens grandes.
CARVER_CHUNK_SIZE = 16 * 1024 * 1024
CONTAINER_PARSERS = {
    **dict.fromkeys(ZIPOpenXMLParser.extensions, ZIPOpenXMLParser()),
    **dict.fromkeys(RIFFParser.extensions, RIFFParser()),
    **dict.fromkeys(OLEParser.extensions, OLEParser()),
    'iso': ISO9660Parser(),
    'cab': CABParser(),
    'tar': TARParser(),
    'wav': WAVParser(),
}


@dataclass
class CarveResult:
    """Resultado da extração de um arquivo"""
    success: bool
    source_offset: int
    recovered_path: Optional[str]
    original_size: int
    recovered_size: int
    hash_md5: Optional[str]
    hash_sha256: Optional[str]
    error_message: Optional[str] = None
    verification_status: str = "unknown"  # verified, partial, corrupted, unknown
    repair: Optional[Dict] = None
    reconstruction: Optional[List[Dict]] = None
    alternative_reconstructions: Optional[List[Dict]] = None


class FileCarver:
    """
    Motor de file carving para extração de arquivos
    """
    
    def __init__(self, output_dir: str = "recovered", read_only: bool = True):
        self.output_dir = Path(output_dir).resolve()
        self.read_only = read_only
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        
        # Cria diretório de saída
        self.output_dir.mkdir(parents=True, exist_ok=True)
        
        # Estatísticas
        self.stats = {
            'files_processed': 0,
            'files_success': 0,
            'files_failed': 0,
            'bytes_recovered': 0,
            'start_time': None,
            'elapsed_time': 0
        }
    
    def stop(self):
        """Para o carving"""
        self._stop_event.set()
    
    def pause(self):
        """Pausa o carving"""
        self._pause_event.clear()
    
    def resume(self):
        """Retoma o carving"""
        self._pause_event.set()
    
    def _check_pause(self):
        """Verifica e aguarda se está pausado"""
        self._pause_event.wait()
    
    def carve_file(self,
                   drive_path: str,
                   scan_result: ScanResult,
                   output_filename: Optional[str] = None,
                   verify: bool = True) -> CarveResult:
        """
        Extrai um único arquivo do drive
        
        Args:
            drive_path: Caminho do drive
            scan_result: Resultado da varredura
            output_filename: Nome do arquivo de saída (opcional)
            verify: Se deve verificar integridade
            
        Returns:
            CarveResult com resultado da extração
        """
        self._check_pause()
        
        if self._stop_event.is_set():
            return CarveResult(
                success=False,
                source_offset=scan_result.offset,
                recovered_path=None,
                original_size=scan_result.size,
                recovered_size=0,
                hash_md5=None,
                hash_sha256=None,
                error_message="Operação cancelada pelo usuário"
            )
        
        # Gera nome de arquivo se não fornecido
        if not output_filename:
            timestamp = _output_stamp()
            output_filename = f"recovered_{timestamp}_{scan_result.offset}.{scan_result.extension}"
        
        output_path = self.output_dir / output_filename
        
        # Adiciona extensão se não tiver
        if not output_path.suffix and not self._is_conventional_name(output_path.name, scan_result.extension):
            output_path = output_path.with_suffix(f".{scan_result.extension}")
        source = (scan_result.metadata or {}).get('source_device') or drive_path
        disk = native_disk(source)
        if disk and destination_is_on_disk(disk, output_path.parent):
            return CarveResult(False, scan_result.offset, None, scan_result.size, 0, None, None,
                               error_message="destination must be on a verified separate disk")

        # ── Modo pasta: copia arquivo diretamente do caminho original ─────────
        metadata = scan_result.metadata or {}
        original_path = metadata.get('original_path')
        discovery = metadata.get('discovery_method') or metadata.get('scan_source')
        if original_path and discovery in (None, 'filesystem_walk'):
            try:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                md5 = hashlib.md5()
                sha256 = hashlib.sha256()
                bytes_read = 0
                with open(original_path, 'rb') as source, open(output_path, 'xb') as target:
                    for chunk in iter(lambda: source.read(1024 * 1024), b''):
                        target.write(chunk)
                        md5.update(chunk)
                        sha256.update(chunk)
                        bytes_read += len(chunk)

                v_status = self._verify_output(output_path, scan_result.extension) if verify else 'unknown'
                self.stats['files_processed'] += 1
                self.stats['files_success']   += 1
                self.stats['bytes_recovered'] += bytes_read
                logger.info(f"Arquivo copiado (modo pasta): {output_path} ({bytes_read} bytes)")
                return CarveResult(
                    success=True,
                    source_offset=scan_result.offset,
                    recovered_path=str(output_path),
                    original_size=scan_result.size,
                    recovered_size=bytes_read,
                    hash_md5=md5.hexdigest(),
                    hash_sha256=sha256.hexdigest(),
                    verification_status=v_status,
                )
            except (PermissionError, OSError) as e:
                logger.error(f"Não foi possível copiar {original_path}: {e}")
                self.stats['files_processed'] += 1
                self.stats['files_failed']    += 1
                return CarveResult(
                    success=False,
                    source_offset=scan_result.offset,
                    recovered_path=None,
                    original_size=scan_result.size,
                    recovered_size=0,
                    hash_md5=None,
                    hash_sha256=None,
                    error_message=str(e),
                )

        resident_data_b64 = (scan_result.metadata or {}).get('resident_data_b64')
        if resident_data_b64:
            return self._carve_resident_data(scan_result, output_path, resident_data_b64, verify)

        source_extents = (scan_result.metadata or {}).get('source_extents')
        source_device = (scan_result.metadata or {}).get('source_device')
        if source_extents and source_device:
            return self._carve_from_source_extents(scan_result, output_path, source_device, source_extents, verify)

        data_runs = (scan_result.metadata or {}).get('data_runs')
        cluster_size = int((scan_result.metadata or {}).get('cluster_size') or 0)
        if data_runs and source_device and cluster_size > 0:
            return self._carve_from_data_runs(scan_result, output_path, source_device, data_runs, cluster_size, verify)
        
        try:
            # ── Modo raw device: abre drive e lê bytes no offset ───────────────
            with self._open_source_for_carving(drive_path) as drive:
                
                # Lê os dados em chunks para não estourar a RAM
                bytes_read = 0
                md5 = hashlib.md5()
                sha256 = hashlib.sha256()
                
                verification_status = "unknown"
                
                self.output_dir.mkdir(parents=True, exist_ok=True)  # Garante destino
                
                with open(output_path, 'xb') as out_f:
                    while bytes_read < scan_result.size:
                        if self._stop_event.is_set():
                            raise Exception("Operação cancelada pelo usuário")
                        self._check_pause()
                        
                        chunk_to_read = min(CARVER_CHUNK_SIZE, scan_result.size - bytes_read)
                        chunk = DiskScanner._aligned_read(drive, scan_result.offset + bytes_read, chunk_to_read)
                        
                        if not chunk:
                            break
                        
                        md5.update(chunk)
                        sha256.update(chunk)
                        
                            
                        out_f.write(chunk)
                        bytes_read += len(chunk)

                if bytes_read == 0:
                    output_path.unlink(missing_ok=True)
                    return CarveResult(
                        success=False,
                        source_offset=scan_result.offset,
                        recovered_path=None,
                        original_size=scan_result.size,
                        recovered_size=0,
                        hash_md5=None,
                        hash_sha256=None,
                        error_message="Nenhum dado lido do offset especificado"
                    )
                
                if verify:
                    verification_status = self._verify_output(output_path, scan_result.extension)

                hash_md5 = md5.hexdigest()
                hash_sha256 = sha256.hexdigest()
                
                # Atualiza estatísticas
                self.stats['files_processed'] += 1
                self.stats['files_success'] += 1
                self.stats['bytes_recovered'] += bytes_read
                
                logger.info(f"Arquivo recuperado: {output_path} ({bytes_read} bytes)")
                
                return CarveResult(
                    success=True,
                    source_offset=scan_result.offset,
                    recovered_path=str(output_path),
                    original_size=scan_result.size,
                    recovered_size=bytes_read,
                    hash_md5=hash_md5,
                    hash_sha256=hash_sha256,
                    verification_status=verification_status
                )
                
        except PermissionError as e:
            logger.error(f"Permissão negada: {e}")
            self.stats['files_processed'] += 1
            self.stats['files_failed'] += 1
            return CarveResult(
                success=False,
                source_offset=scan_result.offset,
                recovered_path=None,
                original_size=scan_result.size,
                recovered_size=0,
                hash_md5=None,
                hash_sha256=None,
                error_message=f"Permissão negada: {str(e)}"
            )
            
        except Exception as e:
            logger.error(f"Erro ao extrair arquivo: {e}")
            self.stats['files_processed'] += 1
            self.stats['files_failed'] += 1
            return CarveResult(
                success=False,
                source_offset=scan_result.offset,
                recovered_path=None,
                original_size=scan_result.size,
                recovered_size=0,
                hash_md5=None,
                hash_sha256=None,
                error_message=str(e)
            )

    def _carve_resident_data(self, scan_result: ScanResult, output_path: Path, resident_data_b64: str, verify: bool) -> CarveResult:
        try:
            data = base64.b64decode(resident_data_b64.encode('ascii'))
            self.output_dir.mkdir(parents=True, exist_ok=True)
            with open(output_path, 'xb') as out_f:
                out_f.write(data)

            md5_val = hashlib.md5(data).hexdigest()
            sha256_val = hashlib.sha256(data).hexdigest()
            verification_status = self._verify_file_integrity(data, scan_result.extension) if verify else 'unknown'
            self.stats['files_processed'] += 1
            self.stats['files_success'] += 1
            self.stats['bytes_recovered'] += len(data)
            return CarveResult(
                success=True,
                source_offset=scan_result.offset,
                recovered_path=str(output_path),
                original_size=scan_result.size,
                recovered_size=len(data),
                hash_md5=md5_val,
                hash_sha256=sha256_val,
                verification_status=verification_status,
            )
        except Exception as exc:
            logger.error("Erro ao reconstruir resident data NTFS: %s", exc)
            self.stats['files_processed'] += 1
            self.stats['files_failed'] += 1
            return CarveResult(
                success=False,
                source_offset=scan_result.offset,
                recovered_path=None,
                original_size=scan_result.size,
                recovered_size=0,
                hash_md5=None,
                hash_sha256=None,
                error_message=str(exc),
            )

    def _carve_from_source_extents(
        self,
        scan_result: ScanResult,
        output_path: Path,
        source_device: str,
        source_extents: List[Dict],
        verify: bool,
    ) -> CarveResult:
        bytes_read = 0
        created = False
        md5 = hashlib.md5()
        sha256 = hashlib.sha256()
        metadata = scan_result.metadata or {}
        initialized = scan_result.size
        if metadata.get('filesystem') == 'exFAT':
            initialized = min(initialized, max(0, int(metadata.get('valid_data_length', initialized))))

        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            with self._open_source_for_carving(source_device) as drive, open(output_path, 'xb') as out_f:
                created = True
                for extent in source_extents:
                    if self._stop_event.is_set():
                        raise Exception("Operação cancelada pelo usuário")
                    self._check_pause()

                    offset = int(extent.get('offset') or 0)
                    length = int(extent.get('length') or 0)
                    if length <= 0:
                        continue

                    remaining = max(initialized - bytes_read, 0)
                    if remaining <= 0:
                        break
                    bytes_to_consume = min(length, remaining)

                    sparse = bool(extent.get('sparse'))
                    if not sparse:
                        drive.seek(offset)
                    remaining_in_extent = bytes_to_consume
                    while remaining_in_extent > 0:
                        if self._stop_event.is_set():
                            raise IOError("Operação cancelada pelo usuário")
                        self._check_pause()
                        amount = min(CARVER_CHUNK_SIZE, remaining_in_extent)
                        chunk = bytes(amount) if sparse else drive.read(amount)
                        if not chunk:
                            raise IOError("Leitura incompleta de um extent.")
                        out_f.write(chunk)
                        md5.update(chunk)
                        sha256.update(chunk)
                        bytes_read += len(chunk)
                        remaining_in_extent -= len(chunk)

                if bytes_read == initialized and initialized < scan_result.size:
                    padding = bytes(min(CARVER_CHUNK_SIZE, scan_result.size - initialized))
                    while bytes_read < scan_result.size:
                        if self._stop_event.is_set():
                            raise IOError("Operação cancelada pelo usuário")
                        self._check_pause()
                        chunk = padding[:scan_result.size - bytes_read]
                        out_f.write(chunk)
                        md5.update(chunk)
                        sha256.update(chunk)
                        bytes_read += len(chunk)

            if bytes_read == 0:
                raise IOError("Nenhum dado lido a partir dos extents.")
            if (scan_result.metadata or {}).get('fragment_hypothesis') and bytes_read != scan_result.size:
                raise IOError("Leitura incompleta dos fragmentos da reconstrução.")

            verification_status = 'unknown'
            if verify:
                verification_status = self._verify_output(output_path, scan_result.extension)

            self.stats['files_processed'] += 1
            self.stats['files_success'] += 1
            self.stats['bytes_recovered'] += bytes_read
            return CarveResult(
                success=True,
                source_offset=scan_result.offset,
                recovered_path=str(output_path),
                original_size=scan_result.size,
                recovered_size=bytes_read,
                hash_md5=md5.hexdigest(),
                hash_sha256=sha256.hexdigest(),
                verification_status=verification_status,
            )
        except Exception as exc:
            if created:
                try:
                    output_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Não foi possível remover a saída incompleta %s", output_path)
            logger.error("Erro ao recuperar arquivo por extents: %s", exc)
            self.stats['files_processed'] += 1
            self.stats['files_failed'] += 1
            return CarveResult(
                success=False,
                source_offset=scan_result.offset,
                recovered_path=None,
                original_size=scan_result.size,
                recovered_size=0,
                hash_md5=None,
                hash_sha256=None,
                error_message=str(exc),
            )

    def _open_source_for_carving(self, source_device: str):
        if os.name == 'nt' and DiskScanner._is_windows_device_path(source_device):
            normalized = source_device
            if len(normalized) == 2 and normalized[1] == ':':
                normalized = r'\\.' + '\\' + normalized
            elif len(normalized) == 3 and normalized[1] == ':' and normalized[2] in ('\\', '/'):
                normalized = r'\\.' + '\\' + normalized[:2]
            drive_file, _ = DiskScanner._open_windows_drive(normalized)
            return drive_file
        disk = native_disk(source_device)
        if disk:
            return open_native_disk(disk)[0]
        return open(source_device, 'rb')

    def read_candidate_prefix(self, drive_path: str, result: ScanResult, limit: int) -> bytes:
        """Read a bounded prefix in logical file order without creating an output file."""
        size = min(result.size, limit)
        if size <= 0:
            return b''
        metadata = result.metadata or {}
        original = metadata.get('original_path')
        discovery = metadata.get('discovery_method') or metadata.get('scan_source')
        if original and discovery in (None, 'filesystem_walk'):
            root = Path(drive_path).resolve(strict=True)
            path = Path(original)
            if path.is_symlink() or not path.resolve(strict=True).is_relative_to(root) or not path.is_file():
                raise OSError('Candidate path changed since the scan')
            with path.open('rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise OSError('Candidate is no longer a regular file')
                return stream.read(size)

        resident = metadata.get('resident_data_b64')
        if resident:
            encoded_size = ((size + 2) // 3) * 4
            return base64.b64decode(resident[:encoded_size], validate=True)[:size]

        source = metadata.get('source_device') or drive_path
        source_extents = metadata.get('source_extents')
        runs = metadata.get('data_runs')
        cluster_size = int(metadata.get('cluster_size') or 0)
        initialized = result.size
        pad_tail = False
        if source_extents:
            ranges = ((int(extent.get('offset') or 0), int(extent.get('length') or 0),
                       bool(extent.get('sparse'))) for extent in source_extents)
            if metadata.get('filesystem') == 'exFAT':
                initialized = max(0, min(result.size, int(metadata.get('valid_data_length', result.size))))
                pad_tail = True
        elif runs and cluster_size > 0:
            base = int(metadata.get('partition_offset') or 0)
            ranges = ((base + int(run.get('lcn') or 0) * cluster_size,
                       int(run.get('length_clusters') or 0) * cluster_size, run.get('lcn') is None) for run in runs)
            valid_size = (metadata.get('ntfs_sizes') or {}).get('initialized')
            if valid_size is not None:
                initialized = max(0, min(result.size, int(valid_size)))
        else:
            ranges = ((result.offset, size, False),)

        prefix = bytearray()
        with self._open_source_for_carving(source) as stream:
            for offset, length, sparse in ranges:
                remaining = size - len(prefix)
                if not remaining or (pad_tail and len(prefix) >= initialized):
                    break
                amount = min(remaining, length)
                if amount <= 0:
                    continue
                data_length = 0 if sparse else min(amount, max(0, initialized - len(prefix)))
                if data_length:
                    data = DiskScanner._aligned_read(stream, offset, data_length)
                    prefix.extend(data)
                    if len(data) < data_length:
                        return bytes(prefix)
                prefix.extend(bytes(amount - data_length))

        if pad_tail and len(prefix) >= initialized and len(prefix) < size:
            prefix.extend(bytes(size - len(prefix)))
        return bytes(prefix)

    def _carve_from_data_runs(
        self,
        scan_result: ScanResult,
        output_path: Path,
        source_device: str,
        data_runs: List[Dict],
        cluster_size: int,
        verify: bool,
    ) -> CarveResult:
        bytes_read = 0
        md5 = hashlib.md5()
        sha256 = hashlib.sha256()

        created = False
        metadata = scan_result.metadata or {}
        partition_offset = int(metadata.get('partition_offset', 0))
        initialized = (metadata.get('ntfs_sizes') or {}).get('initialized')
        initialized = scan_result.size if initialized is None else min(scan_result.size, max(0, int(initialized)))
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            with self._open_source_for_carving(source_device) as drive, open(output_path, 'xb') as out_f:
                created = True
                zero_block = None
                for run in data_runs:
                    if self._stop_event.is_set():
                        raise Exception("Operação cancelada pelo usuário")
                    self._check_pause()

                    length_clusters = int(run.get('length_clusters') or 0)
                    if length_clusters <= 0:
                        continue

                    run_bytes = length_clusters * cluster_size
                    remaining = max(scan_result.size - bytes_read, 0)
                    if remaining <= 0:
                        break
                    bytes_to_consume = min(run_bytes, remaining)

                    lcn = run.get('lcn')
                    if lcn is not None and bytes_read < initialized:
                        drive.seek(partition_offset + int(lcn) * cluster_size)

                    remaining_in_run = bytes_to_consume
                    while remaining_in_run > 0:
                        if self._stop_event.is_set():
                            raise OSError("Opera??o cancelada pelo usu?rio")
                        self._check_pause()
                        amount = min(CARVER_CHUNK_SIZE, remaining_in_run)
                        if lcn is None or bytes_read >= initialized:
                            if zero_block is None:
                                zero_block = bytes(min(CARVER_CHUNK_SIZE, scan_result.size))
                            chunk = zero_block[:amount]
                        else:
                            chunk = drive.read(min(amount, initialized - bytes_read))
                        if not chunk:
                            raise OSError("Leitura incompleta de um segmento NTFS.")
                        out_f.write(chunk)
                        md5.update(chunk)
                        sha256.update(chunk)
                        bytes_read += len(chunk)
                        remaining_in_run -= len(chunk)

                if bytes_read != scan_result.size:
                    raise OSError("Os segmentos NTFS n?o cobrem o tamanho original.")

            verification_status = 'unknown'
            if verify:
                verification_status = self._verify_output(output_path, scan_result.extension)

            self.stats['files_processed'] += 1
            self.stats['files_success'] += 1
            self.stats['bytes_recovered'] += bytes_read
            return CarveResult(
                success=True,
                source_offset=scan_result.offset,
                recovered_path=str(output_path),
                original_size=scan_result.size,
                recovered_size=bytes_read,
                hash_md5=md5.hexdigest(),
                hash_sha256=sha256.hexdigest(),
                verification_status=verification_status,
            )
        except Exception as exc:
            if created:
                try:
                    output_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("N?o foi poss?vel remover a sa?da NTFS incompleta: %s", output_path)
            logger.error("Erro ao recuperar arquivo via data runs NTFS: %s", exc)
            self.stats['files_processed'] += 1
            self.stats['files_failed'] += 1
            return CarveResult(
                success=False,
                source_offset=scan_result.offset,
                recovered_path=None,
                original_size=scan_result.size,
                recovered_size=0,
                hash_md5=None,
                hash_sha256=None,
                error_message=str(exc),
            )
    
    def carve_multiple(self,
                       drive_path: str,
                       scan_results: List[ScanResult],
                       progress_callback: Optional[Callable[[int, int, str], None]] = None,
                       verify: bool = True,
                       attempt_repair: bool = False,
                       export_alternatives: bool = False) -> List[CarveResult]:
        """
        Extrai múltiplos arquivos
        
        Args:
            drive_path: Caminho do drive
            scan_results: Lista de resultados da varredura
            progress_callback: Callback de progresso
            verify: Se deve verificar integridade
            
        Returns:
            Lista de CarveResult
        """
        results = []
        total = len(scan_results)
        
        self.stats['start_time'] = datetime.now()
        self._stop_event.clear()
        self._pause_event.set()
        output_root = self.output_dir.resolve()
        disk = native_disk(drive_path)
        if disk and destination_is_on_disk(disk, output_root):
            raise ValueError("destination must be on a verified separate disk")
        
        for i, scan_result in enumerate(scan_results):
            if self._stop_event.is_set():
                break
            
            self._check_pause()
            
            # Gera nome único
            timestamp = _output_stamp()
            metadata = scan_result.metadata or {}
            original_name = metadata.get('filename') or metadata.get('original_path') or scan_result.file_type
            basename = re.split(r'[\\/]', original_name)[-1]
            stem = re.sub(r'[<>:"|?*\x00-\x1f]', '_', Path(basename).stem).strip(' .')
            filename = f"{i+1:04d}_{stem[:100] or 'recovered'}_{timestamp}.{scan_result.extension}"
            
            # Cria subdiretório por tipo
            type_dir = (output_root / scan_result.extension).resolve()
            if not type_dir.is_relative_to(output_root):
                raise ValueError("O subdiretório de recuperação está fora do destino selecionado")
            type_dir.mkdir(parents=True, exist_ok=True)
            
            output_path = type_dir / filename
            if self._is_conventional_name(basename, scan_result.extension):
                named_dir = type_dir / f"{i+1:04d}_{timestamp}"
                named_dir.mkdir()
                output_path = named_dir / basename
            
            # Extrai arquivo
            result = self.carve_file(drive_path, scan_result, str(output_path), verify)
            if result.success:
                result.reconstruction = metadata.get('fragment_hypothesis')
                alternatives = metadata.get('alternate_fragment_hypotheses')
                if export_alternatives and alternatives:
                    result.alternative_reconstructions = self._carve_alternatives(
                        drive_path, scan_result, output_path, alternatives, verify,
                    )
                if attempt_repair and not self._stop_event.is_set():
                    try:
                        result.repair = repair_recovered_file(Path(result.recovered_path), scan_result.extension)
                    except (OSError, ValueError) as exc:
                        logger.warning("Falha no reparo de %s: %s", result.recovered_path, exc)
                        result.repair = {'operation': 'repair_error'}
            results.append(result)
            
            # Callback de progresso
            if progress_callback:
                progress_callback(i + 1, total, f"Extraindo: {scan_result.file_type}")
        
        self.stats['elapsed_time'] = (datetime.now() - self.stats['start_time']).total_seconds()
        
        logger.info(f"Carving concluído: {self.stats['files_success']}/{total} arquivos recuperados")
        
        return results

    def _carve_alternatives(self, drive_path, scan_result, output_path, alternatives, verify):
        results = []
        for rank, parts in enumerate(alternatives, 2):
            if self._stop_event.is_set():
                break
            alt = replace(
                scan_result, size=sum(part['length'] for part in parts),
                metadata={**scan_result.metadata, 'source_extents': parts, 'fragment_hypothesis': parts},
            )
            path = output_path.with_stem(f"{output_path.stem}_alternative_{rank:02d}")
            result = self.carve_file(drive_path, alt, str(path), verify)
            results.append({
                'rank': rank,
                'path': result.recovered_path,
                'sha256': result.hash_sha256,
                'verification_status': result.verification_status,
                'fragments': parts,
                'error': result.error_message,
            })
        return results

    @staticmethod
    def _is_conventional_name(name: str, extension: str) -> bool:
        item = SIGNATURES_BY_EXTENSION.get(extension)
        return bool(item and (name.casefold() in item.basenames
                              or (item.text and name.casefold() == f'.{extension}')))
    
    def _verify_output(self, path: Path, extension: str) -> str:
        with FileMediaReader(path) as reader:
            if extension in CONTAINER_PARSERS:
                return self._verify_container(reader, extension)
            if reader.size <= 10 * 1024 * 1024:
                return self._verify_file_integrity(reader.read_at(0, reader.size), extension)
        return 'unknown'

    @staticmethod
    def _verify_container(reader, extension: str) -> str:
        validation = CONTAINER_PARSERS[extension].validate(reader, 0, reader.size)
        if validation.status == 'valid':
            actual = validation.details.get('extension', extension)
            return 'verified' if actual == extension or extension in ('zip', 'ole') else 'partial'
        return 'partial' if validation.status == 'partial' else 'corrupted'

    def _verify_file_integrity(self, data: bytes, extension: str) -> str:
        """
        Verifica integridade do arquivo recuperado
        
        Returns:
            'verified', 'partial', 'corrupted', ou 'unknown'
        """
        if len(data) == 0:
            return 'corrupted'
        
        # Verificações específicas por tipo
        verifiers = {
            'jpg': self._verify_jpg,
            'jpeg': self._verify_jpg,
            'png': self._verify_png,
            'gif': self._verify_gif,
            'pdf': self._verify_pdf,
            'mp4': self._verify_mp4,
            'mp3': self._verify_mp3,
            'sqlite': self._verify_sqlite,
            'sqlite3': self._verify_sqlite,
            'db': self._verify_sqlite,
        }
        
        verifier = verifiers.get(extension.lower())
        if verifier:
            return verifier(data)
        
        # Verificação genérica: verifica header e footer
        return self._verify_generic(data, extension)
    
    def _verify_jpg(self, data: bytes) -> str:
        """Verifica integridade de JPEG"""
        validation = JPEGParser().validate(BytesMediaReader(data), 0, len(data))
        if validation.status == 'valid':
            return 'verified'
        if validation.status == 'partial':
            return 'partial'
        return 'corrupted'
    
    def _verify_png(self, data: bytes) -> str:
        """Verifica integridade de PNG"""
        validation = PNGParser().validate(BytesMediaReader(data), 0, len(data))
        if validation.status == 'valid':
            return 'verified'
        if validation.status == 'partial':
            return 'partial'
        return 'corrupted'
    
    def _verify_gif(self, data: bytes) -> str:
        """Verifica integridade de GIF"""
        if len(data) < 10:
            return 'corrupted'
        
        valid_header = data[:4] in [b'GIF87a', b'GIF89a']
        valid_footer = data[-1:] == b'\x3b' or b'\x00\x3b' in data[-10:]
        
        if valid_header and valid_footer:
            return 'verified'
        elif valid_header:
            return 'partial'
        else:
            return 'corrupted'
    
    def _verify_pdf(self, data: bytes) -> str:
        """Verifica integridade de PDF"""
        validation = PDFParser().validate(BytesMediaReader(data), 0, len(data))
        if validation.status == 'valid':
            return 'verified'
        if validation.status == 'partial':
            return 'partial'
        return 'corrupted'
    
    def _verify_mp4(self, data: bytes) -> str:
        """Verifica integridade de MP4"""
        validation = MP4MOVParser().validate(BytesMediaReader(data), 0, len(data))
        if validation.status == 'valid':
            return 'verified'
        if validation.status == 'partial':
            return 'partial'
        return 'corrupted'
    
    def _verify_mp3(self, data: bytes) -> str:
        """Verifica integridade de MP3"""
        validation = MP3Parser().validate(BytesMediaReader(data), 0, len(data))
        if validation.status == 'valid':
            return 'verified'
        if validation.status == 'partial':
            return 'partial'
        return 'corrupted'

    def _verify_sqlite(self, data: bytes) -> str:
        """Verifica integridade de SQLite."""
        validation = SQLiteParser().validate(BytesMediaReader(data), 0, len(data))
        if validation.status == 'valid':
            return 'verified'
        if validation.status == 'partial':
            return 'partial'
        return 'corrupted'
    
    def _verify_generic(self, data: bytes, extension: str) -> str:
        """Verificação genérica de arquivo"""
        if len(data) == 0:
            return 'corrupted'
        
        # Verifica se tem conteúdo significativo
        if len(data) < 100:
            return 'partial'
        
        # Verifica se não é apenas zeros ou dados aleatórios
        zero_count = data.count(b'\x00')
        if zero_count > len(data) * 0.9:
            return 'corrupted'
        
        return 'unknown'

    def get_stats(self) -> Dict:
        """Retorna estatísticas do carving"""
        stats = self.stats.copy()
        if self.stats['start_time']:
            stats['elapsed_time'] = (datetime.now() - self.stats['start_time']).total_seconds()
        return stats
    
    def generate_report(self, results: List[CarveResult], output_file: Optional[str] = None) -> str:
        """Gera relatório de recuperação"""
        if not output_file:
            timestamp = _output_stamp()
            output_file = self.output_dir / f"recovery_report_{timestamp}.txt"
        
        lines = [
            "=" * 70,
            "REVIVAX - RELATÓRIO DE RECUPERAÇÃO",
            "=" * 70,
            f"Data/Hora: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"Total de arquivos processados: {len(results)}",
            f"Arquivos recuperados com sucesso: {sum(1 for r in results if r.success)}",
            f"Arquivos com falha: {sum(1 for r in results if not r.success)}",
            "-" * 70,
            "",
            "DETALHES:",
            "-" * 70,
        ]
        
        for i, result in enumerate(results, 1):
            status = "✓ SUCESSO" if result.success else "✗ FALHA"
            lines.append(f"\n[{i}] {status}")
            lines.append(f"    Offset: {result.source_offset}")
            lines.append(f"    Tamanho original: {result.original_size} bytes")
            
            if result.success:
                lines.append(f"    Tamanho recuperado: {result.recovered_size} bytes")
                lines.append(f"    Caminho: {result.recovered_path}")
                lines.append(f"    MD5: {result.hash_md5}")
                lines.append(f"    SHA256: {result.hash_sha256}")
                lines.append(f"    Verificação: {result.verification_status}")
                if result.reconstruction:
                    lines.append("    Reconstruído por heurística:")
                    for part in result.reconstruction:
                        lines.append(f"      Offset {part['offset']}, {part['length']} bytes")
                for alternative in result.alternative_reconstructions or []:
                    lines.append(f"    Hipótese {alternative['rank']}: {alternative['path'] or alternative['error']}")
                    for part in alternative['fragments']:
                        lines.append(f"      Offset {part['offset']}, {part['length']} bytes")
                if result.repair:
                    lines.append(f"    Reparo/diagnóstico: {result.repair['operation']}")
                    if result.repair.get('report_path'):
                        lines.append(f"    Relatório de reparo: {result.repair['report_path']}")
                    if result.repair.get('repaired_path'):
                        lines.append(f"    Cópia reparada: {result.repair['repaired_path']}")
            else:
                lines.append(f"    Erro: {result.error_message}")
        
        lines.extend([
            "",
            "=" * 70,
            "FIM DO RELATÓRIO",
            "=" * 70,
        ])
        
        report_text = "\n".join(lines)
        
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(report_text)
        
        logger.info(f"Relatório gerado: {output_file}")
        
        return report_text


if __name__ == '__main__':
    # Teste do carver
    logging.basicConfig(level=logging.INFO)
    
    carver = FileCarver()
    print(f"Diretório de saída: {carver.output_dir}")
