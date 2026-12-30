"""RevivaX local web interface and API."""

import os
import re
import sys
import csv
import json
import logging
import subprocess as sp
import tempfile
import threading
import time
from codecs import BOM_UTF8
from contextlib import ExitStack
from collections import deque
from string import ascii_uppercase
from pathlib import Path, PureWindowsPath
from datetime import datetime
from dataclasses import asdict
from functools import wraps
from importlib.util import find_spec
from uuid import uuid4
from typing import Dict, List, Optional

from flask import Flask, Response, render_template, jsonify, request, send_from_directory
from flask_cors import CORS
from werkzeug.utils import safe_join

# Adiciona raiz ao path para importar core
sys.path.insert(0, str(Path(__file__).parent.parent))

from core import (
    CarveResult, RecoveryManager, RecoveryStatus, ScanMode,
    SMARTMonitor, get_extension_category, get_smart_monitor, get_recovery_manager, __version__
)
from core.io.imaging import DEFAULT_IMAGE_BLOCK_SIZE, ForensicImager, ImageControl
from core.io.devices import destination_is_on_disk, native_disk
from core.runtime_paths import get_logs_dir
from core.smartctl_setup import SMARTCTL_BUNDLED
from core.preview import build_preview
from core.sessions import SESSION_LIMIT, TERMINAL_SCAN, decode_session, portable_session

# ── Logging ───────────────────────────────────────────────────────────────────
logger = logging.getLogger(__name__)
WINDOWS_DRIVE_RE = re.compile(r'[A-Za-z]:\\?')
WINDOWS_ROOTED_PATH_RE = re.compile(r'[A-Za-z]:\\.*')
WINDOWS_RAW_DEVICE_RE = re.compile(r'\\\\\.\\PHYSICALDRIVE\d+', re.IGNORECASE)
# Intervalo de polling usado pelo stream SSE de progresso.
_SSE_POLL_INTERVAL_SECS = 0.5


def _get_allowed_local_origins() -> List[str]:
    """
    Define uma allowlist explícita de origens locais para CORS.

    O fluxo padrão da UI é same-origin e não depende de CORS. Esta lista só
    libera integrações locais controladas.
    """
    configured = os.environ.get('REVIVAX_ALLOWED_ORIGINS', '').strip()
    if configured:
        return [origin.strip() for origin in configured.split(',') if origin.strip()]
    return [
        'http://127.0.0.1:5000',
        'http://localhost:5000',
        'http://127.0.0.1:8000',
        'http://localhost:8000',
    ]


LOCAL_ALLOWED_ORIGINS = _get_allowed_local_origins()

# ── Flask app ─────────────────────────────────────────────────────────────────
def resource_path(relative_path: str) -> str:
    """Resolve caminho absoluto de recursos, compatível com PyInstaller e modo dev."""
    try:
        base = sys._MEIPASS           # PyInstaller bundle
    except AttributeError:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, relative_path)

app = Flask(
    __name__,
    template_folder=resource_path('templates'),
    static_folder=resource_path('static'),
)

# CORS restrito: apenas origens locais explicitamente permitidas.
CORS(app, resources={r'/api/*': {'origins': LOCAL_ALLOWED_ORIGINS}})

# Configurações básicas
app.config['TRUSTED_HOSTS'] = ['127.0.0.1', 'localhost']
app.config['MAX_CONTENT_LENGTH']  = 16 * 1024 * 1024  # 16 MB
app.json.ensure_ascii = False

_CSP_POLICY = '; '.join([
    "default-src 'self'",
    "base-uri 'self'",
    "frame-ancestors 'none'",
    "object-src 'none'",
    "connect-src 'self'",
    "img-src 'self' data:",
    "style-src 'self' 'unsafe-inline'",
    "script-src 'self' 'unsafe-inline'",
    "font-src 'self' data:",
])

# ── Instâncias globais ─────────────────────────────────────────────────────────
recovery_manager: Optional[RecoveryManager] = None
smart_monitor:    Optional[SMARTMonitor]    = None

# ── Estado de progresso (protegido por lock) ───────────────────────────────────
_progress_lock = threading.Lock()
_operation_lock = threading.Lock()
_operation_worker: Optional[threading.Thread] = None
_image_control: Optional[ImageControl] = None
_PROGRESS_EMPTY = {
    'current':     0,
    'total':       0,
    'message':     '',
    'status':      'idle',
    'job_id':      None,
    'files_found': 0,
    'file_counts': {
        'image': 0, 'video': 0, 'audio': 0,
        'document': 0, 'archive': 0, 'other': 0,
    },
}
scan_progress: dict = {**_PROGRESS_EMPTY}

_IMAGE_PROGRESS_EMPTY = {
    'current': 0,
    'total': 0,
    'message': '',
    'status': 'idle',
    'job_id': None,
    'image_path': None,
    'manifest_path': None,
    'sha256': None,
    'bad_blocks': 0,
}
image_progress: dict = {**_IMAGE_PROGRESS_EMPTY}

# ── Cache de dados SMART (evita múltiplos round-trips ao PS) ──────────────────
_smart_cache_state = {
    'data': None,
    'time': 0.0,
}
_SMART_CACHE_TTL_SECS: int = 60  # Reutiliza dados por 60 s

API_TRANSLATIONS = {
    'pt-BR': {
        'common.busy': 'Aguarde a operação atual terminar.',
        'common.invalid_request': 'Solicitação inválida.',
        'scan.inactive': 'Nenhuma varredura ativa nesse estado.',
        'recover.stale_selection': 'A seleção pertence a outra varredura.',
        'sessions.invalid': 'Sessão inválida, indisponível ou incompatível.',
        'sessions.unavailable': 'A origem da sessão ou o arquivo selecionado mudou. Faça uma nova varredura para recuperar.',
        'common.source_destination': 'Escolha um destino fora da origem.',
        'image.incomplete': 'A imagem está incompleta.',
        'common.error_with_message': 'Erro: {message}',
        'common.internal_error': 'Erro interno. Consulte os logs com o código {incident}.',
        'smart.unavailable': 'SMART indisponível. Instale o smartmontools para dados completos.',
        'smart.cache_cleared': 'Cache SMART invalidado.',
        'smart.unavailable_short': 'SMART indisponível',
        'smart.invalid_device_path': 'Caminho de dispositivo inválido.',
        'smart.info_unavailable': 'Informações SMART não disponíveis.',
        'scan.raw_fragments_image': 'A busca de fragmentos requer uma imagem de volume, modo profundo e todos os tipos.',
        'scan.drive_missing': 'Drive não especificado.',
        'scan.invalid_target': 'Alvo de varredura inválido ou não suportado.',
        'scan.system_unavailable': 'Sistema de recuperação não inicializado.',
        'scan.starting': 'Iniciando varredura...',
        'scan.completed': 'Varredura concluída: {count} arquivo(s) encontrado(s).',
        'scan.started': 'Varredura iniciada.',
        'scan.stopped_by_user': 'Varredura interrompida pelo usuário.',
        'scan.stopped': 'Varredura interrompida.',
        'scan.stopping': 'Interrompendo a varredura…',
        'scan.paused': 'Varredura pausada.',
        'scan.resumed': 'Varredura retomada.',
        'recover.no_scan_results': 'Nenhum resultado de varredura disponível.',
        'recover.no_selection': 'Nenhum arquivo selecionado para recuperação.',
        'recover.invalid_output_dir': 'Diretório de saída inválido.',
        'recover.output_dir_missing': 'O diretório de saída precisa existir.',
        'recover.protected_output_dir': 'O diretório escolhido é protegido pelo sistema. Escolha outro local.',
        'recover.restricted_output_dir': 'Diretório de saída restrito por segurança.',
        'recover.internal_failure': 'Falha interna (STAB-01): {message}',
        'recover.started': 'Recuperação iniciada: {count} arquivo(s).',
        'estimate.drive_missing': 'Drive não especificado.',
        'logs.invalid_filename': 'Nome de arquivo inválido.',
        'logs.not_found': 'Log não encontrado.',
        'export.no_scan': 'Nenhuma varredura disponível para exportar.',
        'export.unsupported_format': 'Formato "{format}" não suportado.',
        'export.csv.offset': 'Deslocamento',
        'export.csv.size': 'Tamanho',
        'export.csv.type': 'Tipo',
        'export.csv.extension': 'Extensão',
        'export.csv.confidence': 'Confiança',
        'browse.unavailable': 'Seletor de pastas indisponível. Digite o caminho no campo.',
        'browse.dialog_title': 'Selecione a pasta para varredura',
        'download.invalid_filename': 'Nome de arquivo inválido.',
        'download.not_found': 'Arquivo não encontrado.',
        'image.source_missing': 'Origem da imagem não especificada.',
        'image.path_missing': 'Caminho da imagem não especificado.',
        'image.invalid_source': 'Origem inválida ou não suportada.',
        'image.invalid_output': 'Caminho de imagem inválido.',
        'image.restricted_output': 'Destino da imagem restrito por segurança.',
        'image.started': 'Criação da imagem forense iniciada.',
        'image.completed': 'Imagem forense concluída.',
    },
    'en': {
        'common.busy': 'Wait for the current operation to finish.',
        'common.invalid_request': 'Invalid request.',
        'scan.inactive': 'No scan is active in that state.',
        'recover.stale_selection': 'This selection belongs to a different scan.',
        'sessions.invalid': 'The session is invalid, unavailable or incompatible.',
        'sessions.unavailable': 'The session source or selected file changed. Scan again to recover it.',
        'common.source_destination': 'Choose a destination outside the source.',
        'image.incomplete': 'The image is incomplete.',
        'common.error_with_message': 'Error: {message}',
        'common.internal_error': 'Internal error. Check the logs with code {incident}.',
        'smart.unavailable': 'SMART unavailable. Install smartmontools for full data.',
        'smart.cache_cleared': 'SMART cache cleared.',
        'smart.unavailable_short': 'SMART unavailable',
        'smart.invalid_device_path': 'Invalid device path.',
        'smart.info_unavailable': 'SMART information unavailable.',
        'scan.raw_fragments_image': 'Fragment search requires a volume image, deep scan, and all file types.',
        'scan.drive_missing': 'Drive not specified.',
        'scan.invalid_target': 'Invalid or unsupported scan target.',
        'scan.system_unavailable': 'Recovery system not initialized.',
        'scan.starting': 'Starting scan...',
        'scan.completed': 'Scan completed: {count} file(s) found.',
        'scan.started': 'Scan started.',
        'scan.stopped_by_user': 'Scan stopped by the user.',
        'scan.stopped': 'Scan stopped.',
        'scan.stopping': 'Stopping the scan…',
        'scan.paused': 'Scan paused.',
        'scan.resumed': 'Scan resumed.',
        'recover.no_scan_results': 'No scan results available.',
        'recover.no_selection': 'No files selected for recovery.',
        'recover.invalid_output_dir': 'Invalid output directory.',
        'recover.output_dir_missing': 'The output directory must already exist.',
        'recover.protected_output_dir': 'The selected directory is protected by the system. Choose another location.',
        'recover.restricted_output_dir': 'Output directory restricted for security reasons.',
        'recover.internal_failure': 'Internal failure (STAB-01): {message}',
        'recover.started': 'Recovery started: {count} file(s).',
        'estimate.drive_missing': 'Drive not specified.',
        'logs.invalid_filename': 'Invalid file name.',
        'logs.not_found': 'Log not found.',
        'export.no_scan': 'No scan available for export.',
        'export.unsupported_format': 'Format "{format}" is not supported.',
        'export.csv.offset': 'Offset',
        'export.csv.size': 'Size',
        'export.csv.type': 'Type',
        'export.csv.extension': 'Extension',
        'export.csv.confidence': 'Confidence',
        'browse.unavailable': 'Folder picker unavailable. Enter the path in the field.',
        'browse.dialog_title': 'Select the folder to scan',
        'download.invalid_filename': 'Invalid file name.',
        'download.not_found': 'File not found.',
        'image.source_missing': 'Image source not specified.',
        'image.path_missing': 'Image path not specified.',
        'image.invalid_source': 'Invalid or unsupported image source.',
        'image.invalid_output': 'Invalid image path.',
        'image.restricted_output': 'Image destination restricted for security reasons.',
        'image.started': 'Forensic image creation started.',
        'image.completed': 'Forensic image completed.',
    },
    'pt-PT': {
        'common.busy': 'Aguarde que a operação atual termine.',
        'common.invalid_request': 'Pedido inválido.',
        'scan.inactive': 'Nenhuma análise ativa nesse estado.',
        'recover.stale_selection': 'A seleção pertence a outra análise.',
        'sessions.invalid': 'Sessão inválida, indisponível ou incompatível.',
        'sessions.unavailable': 'A origem da sessão ou o ficheiro selecionado mudou. Faça uma nova análise para recuperar.',
        'common.source_destination': 'Escolha um destino fora da origem.',
        'image.incomplete': 'A imagem está incompleta.',
        'common.error_with_message': 'Erro: {message}',
        'common.internal_error': 'Erro interno. Consulte os registos com o código {incident}.',
        'smart.unavailable': 'SMART indisponível. Instale o smartmontools para dados completos.',
        'smart.cache_cleared': 'Cache SMART invalidada.',
        'smart.unavailable_short': 'SMART indisponível',
        'smart.invalid_device_path': 'Caminho do dispositivo inválido.',
        'smart.info_unavailable': 'Informações SMART indisponíveis.',
        'scan.raw_fragments_image': 'A procura de fragmentos requer uma imagem de volume, análise profunda e todos os tipos.',
        'scan.drive_missing': 'Unidade não especificada.',
        'scan.invalid_target': 'Destino de análise inválido ou não suportado.',
        'scan.system_unavailable': 'Sistema de recuperação não inicializado.',
        'scan.starting': 'A iniciar análise...',
        'scan.completed': 'Análise concluída: {count} ficheiro(s) encontrado(s).',
        'scan.started': 'Análise iniciada.',
        'scan.stopped_by_user': 'Análise interrompida pelo utilizador.',
        'scan.stopped': 'Análise interrompida.',
        'scan.stopping': 'A interromper a análise…',
        'scan.paused': 'Análise em pausa.',
        'scan.resumed': 'Análise retomada.',
        'recover.no_scan_results': 'Nenhum resultado de análise disponível.',
        'recover.no_selection': 'Nenhum ficheiro selecionado para recuperação.',
        'recover.invalid_output_dir': 'Diretório de saída inválido.',
        'recover.output_dir_missing': 'O diretório de saída tem de existir.',
        'recover.protected_output_dir': 'O diretório selecionado está protegido pelo sistema. Escolha outro local.',
        'recover.restricted_output_dir': 'Diretório de saída restrito por segurança.',
        'recover.internal_failure': 'Falha interna (STAB-01): {message}',
        'recover.started': 'Recuperação iniciada: {count} ficheiro(s).',
        'estimate.drive_missing': 'Unidade não especificada.',
        'logs.invalid_filename': 'Nome de ficheiro inválido.',
        'logs.not_found': 'Registo não encontrado.',
        'export.no_scan': 'Nenhuma análise disponível para exportação.',
        'export.unsupported_format': 'O formato "{format}" não é suportado.',
        'export.csv.offset': 'Deslocamento',
        'export.csv.size': 'Tamanho',
        'export.csv.type': 'Tipo',
        'export.csv.extension': 'Extensão',
        'export.csv.confidence': 'Confiança',
        'browse.unavailable': 'Seletor de pastas indisponível. Introduza o caminho no campo.',
        'browse.dialog_title': 'Selecione a pasta para analisar',
        'download.invalid_filename': 'Nome de ficheiro inválido.',
        'download.not_found': 'Ficheiro não encontrado.',
        'image.source_missing': 'Origem da imagem não especificada.',
        'image.path_missing': 'Caminho da imagem não especificado.',
        'image.invalid_source': 'Origem inválida ou não suportada.',
        'image.invalid_output': 'Caminho da imagem inválido.',
        'image.restricted_output': 'Destino da imagem restrito por segurança.',
        'image.started': 'Criação da imagem forense iniciada.',
        'image.completed': 'Imagem forense concluída.',
    },
    'es': {
        'common.busy': 'Espere a que termine la operación actual.',
        'common.invalid_request': 'Solicitud no válida.',
        'scan.inactive': 'No hay un análisis activo en ese estado.',
        'recover.stale_selection': 'La selección pertenece a otro análisis.',
        'sessions.invalid': 'La sesión no es válida, no está disponible o es incompatible.',
        'sessions.unavailable': 'El origen de la sesión o el archivo seleccionado cambió. Vuelve a escanear para recuperarlo.',
        'common.source_destination': 'Elija un destino fuera del origen.',
        'image.incomplete': 'La imagen está incompleta.',
        'common.error_with_message': 'Error: {message}',
        'common.internal_error': 'Error interno. Revise los registros con el código {incident}.',
        'smart.unavailable': 'SMART no disponible. Instale smartmontools para obtener todos los datos.',
        'smart.cache_cleared': 'Caché SMART invalidada.',
        'smart.unavailable_short': 'SMART no disponible',
        'smart.invalid_device_path': 'Ruta de dispositivo no válida.',
        'smart.info_unavailable': 'Información SMART no disponible.',
        'scan.raw_fragments_image': 'La búsqueda de fragmentos requiere una imagen de volumen, análisis profundo y todos los tipos.',
        'scan.drive_missing': 'Unidad no especificada.',
        'scan.invalid_target': 'Destino de escaneo no válido o no compatible.',
        'scan.system_unavailable': 'Sistema de recuperación no inicializado.',
        'scan.starting': 'Iniciando escaneo...',
        'scan.completed': 'Escaneo completado: {count} archivo(s) encontrado(s).',
        'scan.started': 'Escaneo iniciado.',
        'scan.stopped_by_user': 'Escaneo detenido por el usuario.',
        'scan.stopped': 'Escaneo detenido.',
        'scan.stopping': 'Deteniendo el escaneo…',
        'scan.paused': 'Escaneo en pausa.',
        'scan.resumed': 'Escaneo reanudado.',
        'recover.no_scan_results': 'No hay resultados de escaneo disponibles.',
        'recover.no_selection': 'No se seleccionaron archivos para recuperar.',
        'recover.invalid_output_dir': 'Directorio de salida no válido.',
        'recover.output_dir_missing': 'El directorio de salida debe existir.',
        'recover.protected_output_dir': 'El directorio seleccionado está protegido por el sistema. Elija otra ubicación.',
        'recover.restricted_output_dir': 'Directorio de salida restringido por seguridad.',
        'recover.internal_failure': 'Fallo interno (STAB-01): {message}',
        'recover.started': 'Recuperación iniciada: {count} archivo(s).',
        'estimate.drive_missing': 'Unidad no especificada.',
        'logs.invalid_filename': 'Nombre de archivo no válido.',
        'logs.not_found': 'Registro no encontrado.',
        'export.no_scan': 'No hay un escaneo disponible para exportar.',
        'export.unsupported_format': 'El formato "{format}" no es compatible.',
        'export.csv.offset': 'Desplazamiento',
        'export.csv.size': 'Tamaño',
        'export.csv.type': 'Tipo',
        'export.csv.extension': 'Extensión',
        'export.csv.confidence': 'Confianza',
        'browse.unavailable': 'Selector de carpetas no disponible. Escribe la ruta en el campo.',
        'browse.dialog_title': 'Seleccione la carpeta para escanear',
        'download.invalid_filename': 'Nombre de archivo no válido.',
        'download.not_found': 'Archivo no encontrado.',
        'image.source_missing': 'Origen de imagen no especificado.',
        'image.path_missing': 'Ruta de imagen no especificada.',
        'image.invalid_source': 'Origen de imagen inválido o no compatible.',
        'image.invalid_output': 'Ruta de imagen no válida.',
        'image.restricted_output': 'Destino de imagen restringido por seguridad.',
        'image.started': 'Creación de imagen forense iniciada.',
        'image.completed': 'Imagen forense completada.',
    },
}

_FOUND_PATTERNS = (
    r'(\d+)\s+encontrados?',
    r'(\d+)\s+found',
    r'(\d+)\s+ficheiro(?:s)?\s+encontrado(?:s)?',
    r'(\d+)\s+archivo(?:s)?\s+encontrado(?:s)?',
)

_CATEGORY_PATTERNS = {
    'image': (
        r'Imagens:\s*(\d+)',
        r'Images:\s*(\d+)',
        r'Imágenes:\s*(\d+)',
    ),
    'video': (
        r'Vídeos:\s*(\d+)',
        r'Videos:\s*(\d+)',
        r'V[ií]deos:\s*(\d+)',
    ),
    'audio': (
        r'Áudios:\s*(\d+)',
        r'Audio:\s*(\d+)',
        r'Áudio:\s*(\d+)',
    ),
    'document': (
        r'Docs:\s*(\d+)',
        r'Documents:\s*(\d+)',
        r'Documentos:\s*(\d+)',
        r'Documentos?:\s*(\d+)',
    ),
    'archive': (
        r'Arquivos:\s*(\d+)',
        r'Archives:\s*(\d+)',
        r'Archivos:\s*(\d+)',
    ),
}


def init_managers() -> None:
    """Inicializa gerenciadores de recuperação e monitoramento."""
    global recovery_manager, smart_monitor
    recovery_manager = get_recovery_manager()
    smart_monitor = get_smart_monitor()
    logger.info("Gerenciadores inicializados com sucesso.")


def _get_request_lang() -> str:
    raw = (request.headers.get('X-RevivaX-Lang')
           or request.headers.get('Accept-Language')
           or '').strip()
    raw = raw.split(',')[0].strip()
    if raw.startswith('pt-PT'):
        return 'pt-PT'
    if raw.startswith('pt'):
        return 'pt-BR'
    if raw.startswith('es'):
        return 'es'
    if raw.startswith('en'):
        return 'en'
    return 'pt-BR'


def _api_t(key: str, lang: Optional[str] = None, **params) -> str:
    active_lang = lang or _get_request_lang()
    catalog = API_TRANSLATIONS.get(active_lang, API_TRANSLATIONS['pt-BR'])
    template = catalog.get(key) or API_TRANSLATIONS['pt-BR'].get(key) or key
    return template.format(**params)


def _json_response(payload: dict, status_code: int = 200, no_store: bool = False):
    response = jsonify(payload)
    response.status_code = status_code
    if no_store:
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    return response


def _internal_error_response(log_message: str, exc: Exception, *, no_store: bool = False):
    incident = datetime.now().strftime('%Y%m%d%H%M%S%f')[-10:]
    logger.exception("%s [incident=%s]", log_message, incident)
    return _json_response(
        {'success': False, 'error': _api_t('common.internal_error', incident=incident)},
        500,
        no_store=no_store,
    )


def _resolve_path_safe(path: Path) -> Path:
    try:
        raw_path = os.fspath(path)
        normalized = os.path.normpath(os.path.abspath(os.path.expanduser(raw_path)))
        return Path(normalized)
    except (RuntimeError, OSError, ValueError) as exc:
        raise ValueError("invalid path") from exc


def _safe_child_str_path(root: Path, leaf_name: str) -> Optional[str]:
    if not leaf_name or leaf_name in {'.', '..'} or any(char in leaf_name for char in '/\\\x00'):
        return None
    if Path(leaf_name).name != leaf_name:
        return None
    try:
        root_resolved = _resolve_path_safe(root)
        return safe_join(os.fspath(root_resolved), leaf_name)
    except (ValueError, RuntimeError, OSError):
        return None


def _windows_local_roots() -> tuple[str, ...]:
    from ctypes import windll

    kernel = windll.kernel32
    available = kernel.GetLogicalDrives()
    roots = (f'{letter}:\\' for index, letter in enumerate(ascii_uppercase) if available & (1 << index))
    # Removable, fixed, optical and RAM drives. GetDriveTypeW identifies mapped shares separately.
    local = tuple(root for root in roots if kernel.GetDriveTypeW(root) in (2, 3, 5, 6))
    return local + tuple(root.lower() for root in local)


def _windows_physical_devices() -> set[str]:
    from ctypes import create_unicode_buffer, get_last_error, WinDLL

    kernel = WinDLL('kernel32', use_last_error=True)
    for size in (16384, 65536, 262144):
        buffer = create_unicode_buffer(size)
        count = kernel.QueryDosDeviceW(None, buffer, size)
        if count:
            return {
                '\\\\.\\' + device.upper()
                for device in buffer[:count].split('\0')
                if re.fullmatch(r'PhysicalDrive[0-9]+', device, re.IGNORECASE)
            }
        if get_last_error() != 122:  # ERROR_INSUFFICIENT_BUFFER
            break
    return set()


def _path_input(value: object) -> str:
    if not isinstance(value, str) or '\0' in value or not value.strip():
        raise ValueError("a local path is required")
    return value.strip()


def _windows_path_has_special_components(path: str) -> bool:
    is_reserved = getattr(os.path, 'isreserved', None)
    return any(
        part.endswith((' ', '.')) or re.search(r'[<>:"|?*\x00-\x1f]', part)
        or (is_reserved(part) if is_reserved else PureWindowsPath(part).is_reserved())
        for part in path[3:].split('\\')
        if part not in ('', '.', '..')
    )


def _normalize_local_path(value: object) -> str:
    candidate = _path_input(value)
    try:
        if os.name == 'nt':
            candidate = candidate.replace('/', '\\')
            local_roots = _windows_local_roots()
            if not candidate.startswith(local_roots) or _windows_path_has_special_components(candidate):
                raise ValueError("path must be on a local Windows volume")
            # Resolve aliases and links before authorizing the location actually used.
            resolved = os.path.realpath(candidate)
            if resolved.startswith(local_roots) and not _windows_path_has_special_components(resolved):
                return resolved
        else:
            if not candidate.startswith('/'):
                raise ValueError("path must be absolute")
            resolved = os.path.realpath(candidate)
            if resolved.startswith('/'):
                return resolved
    except (OSError, RuntimeError) as exc:
        raise ValueError("unable to resolve path") from exc
    raise ValueError("path must remain on a local volume")


def _normalize_scan_target_input(raw_path: object) -> str:
    candidate = _path_input(raw_path)
    if os.name == 'nt':
        windows_path = candidate.replace('/', '\\')
        if WINDOWS_RAW_DEVICE_RE.fullmatch(windows_path):
            for device in _windows_physical_devices():
                if windows_path.upper() == device:
                    return device
            raise ValueError("physical drive is unavailable")
        if WINDOWS_DRIVE_RE.fullmatch(windows_path):
            for root in _windows_local_roots():
                if windows_path[:2].upper() == root[:2]:
                    return root[:2]
            raise ValueError("volume is unavailable")
    disk = native_disk(candidate)
    if disk:
        return disk.path
    resolved = _normalize_local_path(candidate)
    if os.name != 'nt' and not (os.path.isdir(resolved) or os.path.isfile(resolved)):
        raise ValueError("scan target must be a mounted directory or a regular file")
    return resolved


def _reset_progress() -> None:
    global scan_progress
    with _progress_lock:
        scan_progress = {**_PROGRESS_EMPTY, 'file_counts': dict(_PROGRESS_EMPTY['file_counts'])}


def _reset_image_progress() -> None:
    global image_progress
    with _progress_lock:
        image_progress = {**_IMAGE_PROGRESS_EMPTY}


def _extract_progress_metrics(message: str) -> Dict[str, int]:
    metrics: Dict[str, int] = {}
    for pattern in _FOUND_PATTERNS:
        match = re.search(pattern, message, re.IGNORECASE)
        if match:
            metrics['files_found'] = int(match.group(1))
            break

    for category, patterns in _CATEGORY_PATTERNS.items():
        for pattern in patterns:
            match = re.search(pattern, message, re.IGNORECASE)
            if match:
                metrics[category] = int(match.group(1))
                break

    return metrics


def _is_restricted_output_dir(path: Path) -> bool:

    if os.name == 'nt':
        protected_roots = []
        for env_name in ('WINDIR', 'SYSTEMROOT', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMDATA'):
            value = os.environ.get(env_name)
            if value:
                protected_roots.append(Path(value))

        system_root = os.environ.get('WINDIR') or os.environ.get('SYSTEMROOT')
        if system_root:
            protected_roots.append(Path(system_root) / 'System32')

        appdata = os.environ.get('APPDATA')
        if appdata:
            protected_roots.extend([
                Path(appdata) / 'Microsoft',
                Path(appdata) / 'Programs',
            ])

        localappdata = os.environ.get('LOCALAPPDATA')
        if localappdata:
            protected_roots.extend([
                Path(localappdata) / 'Microsoft',
                Path(localappdata) / 'Packages',
            ])

        return any(path.is_relative_to(Path(os.path.realpath(root))) for root in protected_roots)

    protected = ('/etc', '/bin', '/usr', '/dev')
    if sys.platform == 'darwin':
        protected += ('/System', '/Library', '/private/var/db', '/private/var/root')
    else:
        protected += ('/var', '/boot', '/root', '/proc', '/sys')
    return (
        path == Path('/')
        or any(
            path.is_relative_to(Path(os.path.realpath(root)))
            for root in protected
        )
    )


def _destination_is_source(source: str, destination: Path, *, raw_volume: bool = False) -> bool:
    disk = native_disk(source)
    if disk:
        return destination_is_on_disk(disk, destination)
    source_path = Path(source)
    if destination.is_relative_to(source_path):
        if os.name == 'nt' or not source_path.is_dir():
            return True
        # Folder scans stay on the source filesystem. A separate mount can live
        # inside that directory tree, including beneath '/' on Linux and macOS.
        try:
            ancestor = next(path for path in (destination, *destination.parents) if path.exists())
            return ancestor.stat().st_dev == source_path.stat().st_dev
        except (OSError, StopIteration):
            return True
    if os.name != 'nt':
        return False

    target_drive = destination.drive
    physical_disk = WINDOWS_RAW_DEVICE_RE.fullmatch(source)
    if physical_disk:
        if not WINDOWS_DRIVE_RE.fullmatch(target_drive):
            return True
        command = f"(Get-Partition -DriveLetter '{target_drive[0]}' -ErrorAction Stop).DiskNumber"
        try:
            output = sp.check_output(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                text=True, timeout=15,
            )
            disks = {int(line) for line in output.splitlines() if line.strip()}
        except (OSError, ValueError, sp.SubprocessError):
            return True
        return not disks or int(source.rsplit('DRIVE', 1)[1]) in disks

    if raw_volume or WINDOWS_DRIVE_RE.fullmatch(source):
        source_drive = Path(source).drive if raw_volume else source[:2]
        return source_drive.casefold() == target_drive.casefold()
    return False


def progress_callback(current: int, total: int, message: str) -> None:
    """Atualiza estado de progresso de forma thread-safe."""
    global scan_progress
    metrics = _extract_progress_metrics(message)
    with _progress_lock:
        scan_progress['current'] = current
        scan_progress['total']   = total
        scan_progress['message'] = message
        if 'files_found' in metrics:
            scan_progress['files_found'] = metrics['files_found']
        for cat in ('image', 'video', 'audio', 'document', 'archive'):
            if cat in metrics:
                scan_progress['file_counts'][cat] = metrics[cat]
    logger.debug("Progresso: %d/%d — %s", current, total, message)


def _start_operation(name, target):
    global _operation_worker
    _operation_worker = threading.Thread(target=target, name=f'revivax-{name}', daemon=True)
    _operation_worker.start()


def _operation_active():
    return _operation_worker is not None and _operation_worker.is_alive()


def _serialized_operation(*, require_idle=True):
    def decorate(endpoint):
        @wraps(endpoint)
        def wrapped(*args, **kwargs):
            with _operation_lock:
                if require_idle and _operation_active():
                    return _json_response({'success': False, 'error': _api_t('common.busy')}, 409, no_store=True)
                return endpoint(*args, **kwargs)
        return wrapped
    return decorate


def image_progress_callback(current: int, total: int, message: str) -> None:
    with _progress_lock:
        image_progress['current'] = current
        image_progress['total'] = total
        image_progress['message'] = message


# ── Rota principal ─────────────────────────────────────────────────────────────
@app.route('/')
def index():
    return render_template('index.html', version=__version__, windows_paths=os.name == 'nt',
                           folder_picker=_folder_picker_available())


# ── API: Drives ────────────────────────────────────────────────────────────────
@app.route('/api/drives')
def get_drives():
    """Lista drives disponíveis no sistema."""
    try:
        drives = recovery_manager.get_drives() if recovery_manager else []
        return jsonify({'success': True, 'drives': drives})
    except Exception as exc:
        return _internal_error_response("Erro ao listar drives", exc)


# ── API: Tipos de arquivo ──────────────────────────────────────────────────────
@app.route('/api/file-types')
def get_file_types():
    """Retorna tipos de arquivo suportados, agrupados por categoria."""
    try:
        types      = recovery_manager.get_supported_file_types() if recovery_manager else []
        categories: Dict[str, list] = {}
        for ft in types:
            categories.setdefault(ft['category'], []).append(ft)
        return jsonify({'success': True, 'categories': categories, 'total': len(types)})
    except Exception as exc:
        return _internal_error_response("Erro ao obter tipos de arquivo", exc)


# ── API: SMART ─────────────────────────────────────────────────────────────────
@app.route('/api/smart')
def get_smart_info():
    """Retorna resumo SMART de todos os drives, com cache TTL de 60 s."""
    try:
        now = time.monotonic()
        if _smart_cache_state['data'] is not None and (now - _smart_cache_state['time']) < _SMART_CACHE_TTL_SECS:
            return jsonify({'success': True, 'available': True, 'data': _smart_cache_state['data'],
                            'cached': True})

        if smart_monitor and smart_monitor.is_available():
            summary = smart_monitor.get_health_summary()
            _smart_cache_state['data'] = summary
            _smart_cache_state['time'] = now
            return jsonify({'success': True, 'available': True, 'data': summary})
        else:
            return jsonify({
                'success': True, 'available': False,
                'message': _api_t('smart.unavailable'),
            })
    except Exception as exc:
        return _internal_error_response("Erro ao obter informações SMART", exc)


@app.route('/api/smart/refresh', methods=['POST'])
def refresh_smart():
    """Invalida o cache SMART e força nova leitura."""
    _smart_cache_state['data'] = None
    _smart_cache_state['time'] = 0.0
    return jsonify({'success': True, 'message': _api_t('smart.cache_cleared')})


@app.route('/api/smart/status')
def get_smart_tool_status():
    path = getattr(smart_monitor, 'smartctl_path', None)
    if path:
        engine = 'bundled' if Path(path) == SMARTCTL_BUNDLED else 'system'
    elif smart_monitor and smart_monitor.is_available():
        engine = 'windows'
    else:
        engine = 'unavailable'
    return _json_response({'success': True, 'engine': engine}, no_store=True)


@app.route('/api/smart/<device>')
def get_smart_device(device: str):
    """Retorna informações SMART de um dispositivo específico."""
    try:
        if not (smart_monitor and smart_monitor.is_available()):
            return jsonify({'success': False, 'error': _api_t('smart.unavailable_short')}), 503

        device_path = device.replace('|', '/')

        # Sanitização estrita: previne path traversal e injeção de argumentos
        if not re.match(
            r'^(?:[A-Za-z]:\\|/dev/[\w/]+|\\\\\\.\\PHYSICALDRIVE\d+)$',
            device_path, re.IGNORECASE,
        ):
            logger.warning("Caminho de dispositivo rejeitado: %s", device_path)
            return jsonify({'success': False, 'error': _api_t('smart.invalid_device_path')}), 400

        info = smart_monitor.get_smart_info(device_path)
        if info:
            return jsonify({'success': True, 'data': info.to_dict()})
        return jsonify({'success': False, 'error': _api_t('smart.info_unavailable')}), 404

    except Exception as exc:
        return _internal_error_response(f"Erro ao obter SMART do dispositivo {device}", exc)


# ── API: Imagem forense ───────────────────────────────────────────────────────
@app.route('/api/image/create', methods=['POST'])
@_serialized_operation()
def create_forensic_image():
    """Cria uma imagem .img read-only da origem informada."""
    global _image_control
    try:
        data = request.get_json(force=True, silent=True) or {}
        source = data.get('source') or data.get('drive')
        image_path_raw = data.get('image_path')
        image_lang = _get_request_lang()
        image_job_id = datetime.now().strftime("img_%Y%m%d_%H%M%S_%f")

        if not source:
            return _json_response({'success': False, 'error': _api_t('image.source_missing', lang=image_lang)}, 400, no_store=True)
        if not image_path_raw:
            return _json_response({'success': False, 'error': _api_t('image.path_missing', lang=image_lang)}, 400, no_store=True)

        try:
            source = _normalize_scan_target_input(source)
        except ValueError:
            return _json_response({'success': False, 'error': _api_t('image.invalid_source', lang=image_lang)}, 400, no_store=True)
        is_windows_device = os.name == 'nt' and (
            WINDOWS_DRIVE_RE.fullmatch(source) or WINDOWS_RAW_DEVICE_RE.fullmatch(source)
        )
        if not is_windows_device and os.path.isdir(source):
            return _json_response({'success': False, 'error': _api_t('image.invalid_source', lang=image_lang)}, 400, no_store=True)

        try:
            image_path = Path(_normalize_local_path(image_path_raw))
        except ValueError:
            return _json_response({'success': False, 'error': _api_t('image.invalid_output', lang=image_lang)}, 400, no_store=True)

        if _is_restricted_output_dir(image_path.parent):
            return _json_response({'success': False, 'error': _api_t('image.restricted_output', lang=image_lang)}, 403, no_store=True)
        if _destination_is_source(source, image_path.parent):
            return _json_response({'success': False, 'error': _api_t('common.source_destination')}, 400, no_store=True)

        try:
            block_size = int(data.get('block_size') or DEFAULT_IMAGE_BLOCK_SIZE)
        except (TypeError, ValueError):
            block_size = DEFAULT_IMAGE_BLOCK_SIZE
        block_size = max(512, min(block_size, 64 * 1024 * 1024))

        _reset_image_progress()
        control = ImageControl()
        _image_control = control
        manifest_path = ForensicImager.manifest_path_for(image_path)
        with _progress_lock:
            image_progress['status'] = 'imaging'
            image_progress['message'] = _api_t('image.started', lang=image_lang)
            image_progress['job_id'] = image_job_id
            image_progress['image_path'] = str(image_path)
            image_progress['manifest_path'] = str(manifest_path)

        def _do_image():
            try:
                imager = ForensicImager(block_size=block_size)
                manifest = imager.create_image(
                    source,
                    image_path,
                    progress_callback=image_progress_callback,
                    resume=bool(data.get('resume', True)),
                    control=control,
                )
                with _progress_lock:
                    stopped = image_progress['status'] == 'stopping'
                    image_progress['status'] = 'stopped' if stopped else ('completed' if manifest.completed else 'error')
                    message = 'scan.stopped' if stopped else ('image.completed' if manifest.completed else 'image.incomplete')
                    image_progress['message'] = _api_t(message, lang=image_lang)
                    image_progress['current'] = manifest.bytes_copied
                    image_progress['total'] = manifest.bytes_total
                    image_progress['image_path'] = manifest.image_path
                    image_progress['manifest_path'] = manifest.manifest_path
                    image_progress['sha256'] = manifest.sha256
                    image_progress['bad_blocks'] = len(manifest.bad_blocks)
                logger.info("Imagem forense concluída: %s", manifest.image_path)
            except Exception as exc:
                logger.error("Erro ao criar imagem forense: %s", exc)
                with _progress_lock:
                    image_progress['status'] = 'error'
                    image_progress['message'] = _api_t('common.error_with_message', lang=image_lang, message=exc)

        _start_operation('imaging', _do_image)
        return _json_response({
            'success': True,
            'message': _api_t('image.started', lang=image_lang),
            'job_id': image_job_id,
            'image_path': str(image_path),
            'manifest_path': str(manifest_path),
            'block_size': block_size,
        }, no_store=True)

    except Exception as exc:
        return _internal_error_response("Erro ao iniciar imagem forense", exc, no_store=True)


@app.route('/api/image/progress')
def get_image_progress():
    """Retorna progresso da criação de imagem forense."""
    with _progress_lock:
        snapshot = dict(image_progress)
    worker = _operation_worker
    pending = worker is not None and worker.name == 'revivax-imaging' and worker.is_alive()
    return _json_response({'success': True, 'pending': pending, 'progress': snapshot}, no_store=True)


@app.route('/api/image/<any(pause,resume,stop):action>', methods=['POST'])
@_serialized_operation(require_idle=False)
def control_forensic_image(action):
    transitions = {
        'pause': ({'imaging'}, 'paused'),
        'resume': ({'paused'}, 'imaging'),
        'stop': ({'imaging', 'paused'}, 'stopping'),
    }
    allowed, new_status = transitions[action]
    data = request.get_json(silent=True) or {}
    with _progress_lock:
        if (_image_control is None or data.get('job_id') != image_progress['job_id']
                or image_progress['status'] not in allowed or not _operation_active()):
            return _json_response({'success': False, 'error': _api_t('scan.inactive')}, 409, no_store=True)
        getattr(_image_control, action)()
        image_progress['status'] = new_status
    return _json_response({'success': True, 'status': new_status}, no_store=True)


# ── API: Varredura ─────────────────────────────────────────────────────────────
@app.route('/api/scan/start', methods=['POST'])
@_serialized_operation()
def start_scan():
    """Inicia varredura de disco em uma thread dedicada."""
    try:
        data       = request.get_json(force=True, silent=True) or {}
        drive_path = data.get('drive')
        requested_mode = data.get('mode', 'quick')
        file_types = data.get('file_types') or None
        include_raw_fragments = data.get('include_raw_fragments', False)
        scan_lang  = _get_request_lang()
        scan_job_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

        if not drive_path:
            return _json_response({'success': False, 'error': _api_t('scan.drive_missing', lang=scan_lang)}, 400, no_store=True)
        try:
            drive_path = _normalize_scan_target_input(drive_path)
            scan_mode = ScanMode(requested_mode)
        except (TypeError, ValueError):
            return _json_response({'success': False, 'error': _api_t('scan.invalid_target', lang=scan_lang)}, 400, no_store=True)
        if file_types is not None and (not isinstance(file_types, list) or not all(isinstance(item, str) for item in file_types)):
            return _json_response({'success': False, 'error': _api_t('common.invalid_request')}, 400, no_store=True)
        if type(include_raw_fragments) is not bool:
            return _json_response({'success': False, 'error': _api_t('common.invalid_request')}, 400, no_store=True)
        if include_raw_fragments and (scan_mode != ScanMode.DEEP or file_types or not os.path.isfile(drive_path)):
            return _json_response({'success': False, 'error': _api_t('scan.raw_fragments_image')}, 400, no_store=True)

        if not recovery_manager:
            return _json_response({'success': False, 'error': _api_t('scan.system_unavailable', lang=scan_lang)}, 503, no_store=True)

        scan_context = recovery_manager.get_scan_target_context(drive_path, scan_mode)
        _reset_progress()
        with _progress_lock:
            scan_progress['status']  = 'scanning'
            scan_progress['message'] = _api_t('scan.starting', lang=scan_lang)
            scan_progress['total']   = 100
            scan_progress['job_id']  = scan_job_id

        # Limpa apenas o job ativo em memória para que o novo scan não herde
        # resultados antigos. O ponteiro persistido em disco é preservado aqui
        # para auditoria e só é removido num reset explícito do usuário.
        recovery_manager.reset_current_job(clear_persisted_state=False)

        recovery_manager.scanner.prepare_scan()
        recovery_manager.set_callbacks(progress_callback)

        def _do_scan():
            try:
                options = {'include_raw_fragments': True} if include_raw_fragments else {}
                job = recovery_manager.start_scan_only(
                    drive_path, scan_mode, file_types, job_id=scan_job_id, prepared=True, **options
                )
                n   = len(job.scan_results)
                with _operation_lock, _progress_lock:
                    scan_progress['files_found'] = n
                    if recovery_manager.scanner.was_stopped():
                        scan_progress['status'] = 'stopped'
                        scan_progress['message'] = _api_t('scan.stopped_by_user', lang=scan_lang)
                        return
                    completed_units = scan_progress['total']
                    if completed_units <= 0:
                        completed_units = scan_progress['current']
                    scan_progress['status']      = 'completed'
                    scan_progress['message']     = _api_t('scan.completed', lang=scan_lang, count=n)
                    scan_progress['current']     = completed_units
                    scan_progress['total']       = completed_units
                logger.info("Varredura concluída: %d arquivo(s).", n)
            except Exception as exc:
                logger.error("Erro na varredura: %s", exc)
                with _progress_lock:
                    scan_progress['status']  = 'error'
                    scan_progress['message'] = _api_t('common.error_with_message', lang=scan_lang, message=exc)

        _start_operation('scan', _do_scan)
        return _json_response({
            'success': True,
            'message': _api_t('scan.started', lang=scan_lang),
            'job_id': scan_job_id,
            'requested_mode': requested_mode,
            'effective_mode': scan_context.get('effective_mode'),
            'source_kind': scan_context.get('source_kind'),
            'filesystem': scan_context.get('filesystem'),
            'supports_deep_folder_scan': scan_context.get('supports_deep_folder_scan'),
            'scan_strategy': scan_context.get('strategy'),
            'scan_note_code': scan_context.get('note_code'),
        }, no_store=True)

    except Exception as exc:
        return _internal_error_response("Erro ao iniciar varredura", exc, no_store=True)


@app.route('/api/scan/progress')
def get_scan_progress():
    """Retorna progresso atual da varredura."""
    with _progress_lock:
        snapshot = {**scan_progress, 'file_counts': dict(scan_progress.get('file_counts', {}))}
    return _json_response({'success': True, 'progress': snapshot}, no_store=True)


@app.route('/api/scan/reset', methods=['POST'])
@_serialized_operation()
def reset_scan():
    """Limpa o estado da última varredura para iniciar um novo ciclo limpo."""
    try:
        if recovery_manager:
            recovery_manager.reset_current_job(clear_persisted_state=True)
        _reset_progress()
        return _json_response({'success': True}, no_store=True)
    except Exception as exc:
        return _internal_error_response("Erro ao limpar estado da varredura", exc, no_store=True)


@app.route('/api/scan/progress/stream')
def get_scan_progress_stream():
    """Streaming de eventos Server-Sent Events (SSE) do progresso."""
    expected_job_id = (request.args.get('job_id') or '').strip()

    def generate():
        while True:
            with _progress_lock:
                snapshot = {**scan_progress, 'file_counts': dict(scan_progress.get('file_counts', {}))}

            snapshot_job_id = snapshot.get('job_id')
            if expected_job_id and snapshot_job_id != expected_job_id:
                break
            
            data = json.dumps({'success': True, 'progress': snapshot})
            yield f"data: {data}\n\n"
            
            # Interrompe o stream quando finalizado
            if snapshot.get('status') in ('idle', 'completed', 'error', 'stopped', 'paused'):
                break
            
            # Rate limit de 500ms por frame para SSE
            time.sleep(_SSE_POLL_INTERVAL_SECS)

    return Response(
        generate(),
        mimetype='text/event-stream',
        headers={
            'Cache-Control': 'no-store, no-cache, must-revalidate, max-age=0',
            'Pragma': 'no-cache',
            'Expires': '0',
            'X-Accel-Buffering': 'no',
        },
    )


@app.route('/api/scan/results')
def get_scan_results():
    """Retorna lista de arquivos encontrados na última varredura."""
    try:
        expected_job_id = (request.args.get('job_id') or '').strip()
        job = recovery_manager.get_current_job() if recovery_manager else None
        if expected_job_id and (not job or job.id != expected_job_id):
            return _json_response({
                'success': True,
                'results': [],
                'total': 0,
                'job_id': expected_job_id,
                'pending': True,
            }, no_store=True)

        if not job:
            return _json_response({'success': True, 'results': [], 'total': 0, 'job_id': job.id if job else None}, no_store=True)

        results = []
        for index, r in enumerate(job.scan_results):
            metadata = r.metadata or {}
            results.append({
                'index':             index,
                'filename':          (r.metadata or {}).get('filename') or re.split(r'[\\/]', (r.metadata or {}).get('original_path') or '')[-1],
                'original_path':     (r.metadata or {}).get('original_path') or '',
                'modified_at':       (r.metadata or {}).get('modified_at') or '',
                'modified_source':   (r.metadata or {}).get('modified_source') or '',
                'deleted':           (r.metadata or {}).get('deleted'),
                'file_state':       ('deleted' if metadata.get('deleted') is True else
                                     'active' if metadata.get('deleted') is False else
                                     'other' if metadata.get('fragment_kind') else 'unknown'),
                'discovery':         (r.metadata or {}).get('discovery_method') or '',
                'offset':            r.offset,
                'size':              r.size,
                'size_formatted':    _fmt_bytes(r.size),
                'file_type':         r.file_type,
                'extension':         r.extension,
                'category':          get_extension_category(r.extension),
                'confidence':        r.confidence,
                'confidence_percent': int(r.confidence * 100),
                'signature_matched': r.signature_matched,
                'is_fragmented':     r.is_fragmented,
                'filesystem':        (r.metadata or {}).get('filesystem'),
                'validation_status': ((r.metadata or {}).get('format_validation') or {}).get('status'),
                'allocated_evidence': ((r.metadata or {}).get('recoverability') or {}).get('components', {}).get('cluster_bitmap'),
                'fragment_kind':     (r.metadata or {}).get('fragment_kind'),
                'heuristic_reconstruction': bool((r.metadata or {}).get('fragment_hypothesis')),
                'alternative_count': len((r.metadata or {}).get('alternate_fragment_hypotheses') or []),
            })
        results.sort(key=lambda x: x['confidence'], reverse=True)

        stats = job.stats or {}
        scan_context = stats.get('scan_context')
        if not scan_context and job.session_access == 'live':
            scan_context = recovery_manager.get_scan_target_context(job.drive_path, job.mode)
        scan_context = scan_context or {}

        return _json_response({
            'success': True,
            'results': results,
            'total':   len(results),
            'job_id':  job.id,
            'drive':   job.drive_path,
            'mode':    job.mode.value,
            'source_kind': scan_context.get('source_kind') or '',
            'scan_context': scan_context,
            'status': job.scan_status or job.status.value,
            'session_readable': recovery_manager.can_read_session(job),
            'created_at': job.created_at.isoformat(),
        }, no_store=True)
    except Exception as exc:
        return _internal_error_response("Erro ao obter resultados de varredura", exc, no_store=True)


@app.route('/api/scan/preview', methods=['POST'])
@_serialized_operation()
def preview_scan_result():
    data = request.get_json(silent=True) or {}
    job = recovery_manager.get_current_job() if recovery_manager else None
    if not job or data.get('job_id') != job.id:
        return _json_response({'success': False, 'error': _api_t('recover.stale_selection')}, 409, no_store=True)
    index = data.get('index')
    if type(index) is not int or not 0 <= index < len(job.scan_results):
        return _json_response({'success': False, 'error': _api_t('recover.no_selection')}, 400, no_store=True)
    result = job.scan_results[index]
    if not recovery_manager.can_read_session(job, [result]):
        return _json_response({'success': True, 'preview': {'kind': 'metadata', 'reason': 'sessionUnavailable'}}, no_store=True)
    try:
        preview = build_preview(recovery_manager.carver, job.drive_path, result)
    except (OSError, ValueError, OverflowError):
        preview = {'kind': 'metadata', 'reason': 'unreadable'}
    return _json_response({'success': True, 'preview': preview}, no_store=True)


@app.route('/api/sessions')
def scan_sessions():
    if 'page' in request.args:
        items, page, total = recovery_manager.describe_scan_sessions(request.args.get('page', 1, type=int), 12)
        return _json_response({'success': True, 'sessions': items, 'page': page,
                               'total': total, 'page_size': 12}, no_store=True)
    return _json_response({'success': True, 'sessions': recovery_manager.list_scan_sessions()}, no_store=True)


@app.route('/api/sessions/open', methods=['POST'])
@_serialized_operation()
def open_saved_scan():
    identifier = (request.get_json(silent=True) or {}).get('id')
    if not isinstance(identifier, str):
        return _json_response({'success': False, 'error': _api_t('sessions.invalid')}, 400, no_store=True)
    try:
        job = recovery_manager.open_scan_session(identifier)
    except (OSError, ValueError, TypeError, RecursionError):
        return _json_response({'success': False, 'error': _api_t('sessions.invalid')}, 400, no_store=True)
    _reset_progress()
    return _json_response({'success': True, 'job_id': job.id}, no_store=True)


@app.route('/api/sessions/import', methods=['POST'])
@_serialized_operation()
def import_scan_session():
    try:
        data = portable_session(decode_session(request.get_data()))
        if request.args.get('save') == '1':
            identifier = recovery_manager.save_imported_session(data)
            return _json_response({'success': True, 'job_id': identifier}, no_store=True)
        job = recovery_manager.use_scan_session(data)
    except (OSError, ValueError, TypeError, RecursionError):
        return _json_response({'success': False, 'error': _api_t('sessions.invalid')}, 400, no_store=True)
    _reset_progress()
    return _json_response({'success': True, 'job_id': job.id}, no_store=True)


@app.route('/api/sessions/export', methods=['POST'])
@_serialized_operation()
def export_scan_session():
    body = request.get_json(silent=True) or {}
    if 'id' in body:
        try:
            document = portable_session(recovery_manager.get_saved_scan_session(body['id']))
        except (OSError, TypeError, ValueError, RecursionError):
            return _json_response({'success': False, 'error': _api_t('sessions.invalid')}, 400, no_store=True)
        return _json_response({'success': True, 'session': document}, no_store=True)
    job = recovery_manager.get_current_job()
    if not job or body.get('job_id') != job.id or (job.scan_status or job.status.value) not in TERMINAL_SCAN:
        return _json_response({'success': False, 'error': _api_t('sessions.invalid')}, 409, no_store=True)
    try:
        document = portable_session(recovery_manager.scan_session_document(job))
    except (TypeError, ValueError):
        return _json_response({'success': False, 'error': _api_t('sessions.invalid')}, 400, no_store=True)
    return _json_response({'success': True, 'session': document}, no_store=True)


@app.route('/api/sessions/delete', methods=['POST'])
@_serialized_operation()
def delete_saved_scan():
    try:
        recovery_manager.delete_scan_session((request.get_json(silent=True) or {}).get('id'))
    except (OSError, ValueError):
        return _json_response({'success': False, 'error': _api_t('sessions.invalid')}, 400, no_store=True)
    return _json_response({'success': True}, no_store=True)


@app.route('/api/scan/stop', methods=['POST'])
@_serialized_operation(require_idle=False)
def stop_scan():
    """Interrompe a varredura em andamento."""
    try:
        with _progress_lock:
            if not recovery_manager or scan_progress['status'] not in ('scanning', 'paused'):
                return _json_response({'success': False, 'error': _api_t('scan.inactive')}, 409)
            recovery_manager.scanner.stop()
            scan_progress['status']  = 'stopping'
            scan_progress['message'] = _api_t('scan.stopping')
            snapshot = {**scan_progress, 'file_counts': dict(scan_progress['file_counts'])}
        return jsonify({'success': True, 'message': _api_t('scan.stopping'), 'progress': snapshot})
    except Exception as exc:
        return _internal_error_response("Erro ao interromper varredura", exc)


@app.route('/api/scan/pause', methods=['POST'])
@_serialized_operation(require_idle=False)
def pause_scan():
    """Pausa a varredura em andamento."""
    try:
        with _progress_lock:
            if not recovery_manager or scan_progress['status'] != 'scanning':
                return _json_response({'success': False, 'error': _api_t('scan.inactive')}, 409)
            recovery_manager.scanner.pause()
            scan_progress['status'] = 'paused'
            snapshot = {**scan_progress, 'file_counts': dict(scan_progress['file_counts'])}
        return jsonify({'success': True, 'message': _api_t('scan.paused'), 'progress': snapshot})
    except Exception as exc:
        return _internal_error_response("Erro ao pausar varredura", exc)


@app.route('/api/scan/resume', methods=['POST'])
@_serialized_operation(require_idle=False)
def resume_scan():
    """Retoma a varredura pausada."""
    try:
        with _progress_lock:
            if not recovery_manager or scan_progress['status'] != 'paused':
                return _json_response({'success': False, 'error': _api_t('scan.inactive')}, 409)
            recovery_manager.scanner.resume()
            scan_progress['status'] = 'scanning'
            snapshot = {**scan_progress, 'file_counts': dict(scan_progress['file_counts'])}
        return jsonify({'success': True, 'message': _api_t('scan.resumed'), 'progress': snapshot})
    except Exception as exc:
        return _internal_error_response("Erro ao retomar varredura", exc)


# ── API: Recuperação ───────────────────────────────────────────────────────────
@app.route('/api/recover/start', methods=['POST'])
@_serialized_operation()
def start_recovery():
    """Inicia recuperação dos arquivos selecionados."""
    try:
        data       = request.get_json(force=True, silent=True) or {}
        indices    = data.get('indices')
        output_dir = data.get('output_dir')
        options = {key: True for key in ('attempt_repair', 'export_alternatives') if data.get(key) is True}
        recover_lang = _get_request_lang()

        job = recovery_manager.get_current_job() if recovery_manager else None
        if not job or not job.scan_results:
            return jsonify({'success': False, 'error': _api_t('recover.no_scan_results', lang=recover_lang)}), 400

        if data.get('job_id', job.id) != job.id:
            return _json_response({'success': False, 'error': _api_t('recover.stale_selection')}, 409)
        if not isinstance(indices, list) or not indices or any(
            type(i) is not int or not 0 <= i < len(job.scan_results) for i in indices
        ):
            return jsonify({'success': False, 'error': _api_t('recover.no_selection', lang=recover_lang)}), 400
        selected = [job.scan_results[i] for i in dict.fromkeys(indices)]
        if not recovery_manager.can_read_session(job, selected):
            return _json_response({'success': False, 'error': _api_t('sessions.unavailable')}, 409, no_store=True)
        previous_output = recovery_manager.carver.output_dir
        try:
            out = Path(_normalize_local_path(str(previous_output) if output_dir is None else output_dir))
        except ValueError:
            return jsonify({'success': False, 'error': _api_t('recover.invalid_output_dir', lang=recover_lang)}), 400

        if _is_restricted_output_dir(out):
            error_key = 'recover.protected_output_dir' if os.name == 'nt' else 'recover.restricted_output_dir'
            return jsonify({'success': False, 'error': _api_t(error_key, lang=recover_lang)}), 403

        raw_volume = (job.stats or {}).get('scan_context', {}).get('strategy') == 'ntfs_mft'
        try:
            source = _normalize_scan_target_input(job.drive_path)
        except ValueError:
            return _json_response({'success': False, 'error': _api_t('scan.invalid_target')}, 400)
        if _destination_is_source(source, out, raw_volume=raw_volume):
            return _json_response({'success': False, 'error': _api_t('common.source_destination')}, 400)

        recovery_manager.set_callbacks(None)
        job.carve_results = []
        job.status = RecoveryStatus.CARVING
        job.updated_at = datetime.now()

        def _do_recovery():
            recovery_manager.carver.output_dir = out
            try:
                results = recovery_manager.carve_selected(source, selected, **options)
                job.carve_results = results
                n = len([r for r in results if r.success])
                logger.info("Recuperação concluída: %d arquivo(s) recuperado(s).", n)
            except Exception as exc:
                logger.error("Erro FATAL na thread de recuperação: %s", exc)
                # Fallback STAB-01: Evita hangs do front-end forçando resultados de erro
                job.carve_results = [
                    CarveResult(
                        success=False,
                        source_offset=s.offset,
                        recovered_path=None,
                        original_size=s.size,
                        recovered_size=0,
                        hash_md5=None,
                        hash_sha256=None,
                        error_message=_api_t('recover.internal_failure', lang=recover_lang, message=exc)
                    ) for s in selected
                ]
            finally:
                recovery_manager.carver.output_dir = previous_output
                job.status = RecoveryStatus.COMPLETED if any(r.success for r in job.carve_results) else RecoveryStatus.ERROR
                job.updated_at = datetime.now()

        _start_operation('recovery', _do_recovery)
        return jsonify({'success': True, 'message': _api_t('recover.started', lang=recover_lang, count=len(selected))})

    except Exception as exc:
        return _internal_error_response("Erro ao iniciar recuperação", exc)


@app.route('/api/recover/results')
def get_recovery_results():
    """Retorna resultados da última operação de recuperação."""
    try:
        job = recovery_manager.get_current_job() if recovery_manager else None
        if job and job.status == RecoveryStatus.CARVING:
            return jsonify({'success': True, 'results': [], 'total': 0, 'successful': 0, 'pending': True})
        if not job or not job.carve_results:
            return jsonify({'success': True, 'results': [], 'total': 0, 'successful': 0})

        results = [{
            'success':                  r.success,
            'source_offset':            r.source_offset,
            'recovered_path':           r.recovered_path,
            'original_size':            r.original_size,
            'original_size_formatted':  _fmt_bytes(r.original_size),
            'recovered_size':           r.recovered_size,
            'recovered_size_formatted': _fmt_bytes(r.recovered_size),
            'hash_md5':                 r.hash_md5,
            'hash_sha256':              r.hash_sha256,
            'verification_status':      r.verification_status,
            'error_message':            r.error_message,
            'repair':                   r.repair,
            'reconstruction':           r.reconstruction,
            'alternative_reconstructions': r.alternative_reconstructions,
        } for r in job.carve_results]

        return jsonify({
            'success':    True,
            'results':    results,
            'total':      len(results),
            'successful': sum(1 for r in results if r['success']),
        })
    except Exception as exc:
        return _internal_error_response("Erro ao obter resultados de recuperação", exc)


# ── API: Estimativa ────────────────────────────────────────────────────────────
@app.route('/api/estimate', methods=['POST'])
def get_recovery_estimate():
    """Calcula estimativa de recuperabilidade para um drive."""
    try:
        data       = request.get_json(force=True, silent=True) or {}
        drive_path = data.get('drive')
        if not drive_path:
            return jsonify({'success': False, 'error': _api_t('estimate.drive_missing')}), 400
        try:
            drive_path = _normalize_scan_target_input(drive_path)
        except ValueError:
            return jsonify({'success': False, 'error': _api_t('scan.invalid_target')}), 400
        estimate = recovery_manager.get_recovery_estimate(drive_path) if recovery_manager else {}
        return jsonify({'success': True, 'estimate': estimate})
    except Exception as exc:
        return _internal_error_response("Erro ao calcular estimativa", exc)


# ── API: Logs ──────────────────────────────────────────────────────────────────
LOG_PAGE_SIZE = 50
LOG_REPORT_NAME = re.compile(r'(?:job_\d{8}_\d{6}_\d{6}\.json|(?:export|forensic)_\d{8}_\d{6}_[0-9a-f]{12}\.(?:json|csv))')
LOG_REPORT_LINE = re.compile(r'^\d{4}-\d{2}-\d{2} .*? - (?:core\.recovery|web\.app) - INFO - Relatório salvo: (.+)$')


def _managed_log_reports(logs_dir: Path):
    for report in logs_dir.glob('*'):
        if LOG_REPORT_NAME.fullmatch(report.name) and not report.is_symlink() and report.is_file():
            yield report


def _log_report_reference(reports: dict[str, Path], line: str) -> dict | None:
    match = LOG_REPORT_LINE.fullmatch(line)
    if not match:
        return None
    logged = Path(match[1])
    report = reports.get(logged.name)
    if report is None or not logged.is_absolute() or logged != report:
        return None
    return {'filename': report.name, 'path': str(report), 'folder': str(report.parent)}


def _log_lines_newest_first(path):
    with path.open('rb') as stream:
        position = stream.seek(0, os.SEEK_END)
        carry = b''
        while position:
            size = min(position, 64 * 1024)
            position -= size
            stream.seek(position)
            carry, *lines = (stream.read(size) + carry).split(b'\n')
            for line in reversed(lines):
                if line.strip():
                    yield line
        carry = carry.removeprefix(BOM_UTF8)
        if carry.strip():
            yield carry


def _get_log_page(logs_dir, page):
    first = (page - 1) * LOG_PAGE_SIZE
    last = first + LOG_PAGE_SIZE
    visible = []
    tail = deque(maxlen=LOG_PAGE_SIZE)
    total = 0
    for path in sorted(logs_dir.glob('*.log'), reverse=True):
        if not _safe_child_str_path(logs_dir, path.name):
            continue
        try:
            for line in _log_lines_newest_first(path):
                entry = (path.name, line)
                tail.append(entry)
                if first <= total < last:
                    visible.append(entry)
                total += 1
        except OSError as exc:
            logger.debug("Falha ao ler log %s: %s", path.name, exc)

    if total and first >= total:
        page = (total + LOG_PAGE_SIZE - 1) // LOG_PAGE_SIZE
        visible = list(tail)[-((total - 1) % LOG_PAGE_SIZE + 1):]
    logs = {}
    for filename, line in visible:
        logs.setdefault(filename, []).append(line.decode('utf-8', errors='replace').rstrip('\r'))
    managed_reports = {path.name: path for path in _managed_log_reports(logs_dir.resolve())} if logs else {}
    items = []
    for name, lines in logs.items():
        item = {'filename': name, 'lines': lines}
        reports = {
            index: report for index, line in enumerate(lines)
            if (report := _log_report_reference(managed_reports, line)) is not None
        }
        if reports:
            item['reports'] = reports
        items.append(item)
    return {
        'success': True,
        'logs': items,
        'page': page if total else 1,
        'page_size': LOG_PAGE_SIZE,
        'total': total,
    }


@app.route('/api/logs')
def get_logs():
    """Return a page of log lines or the existing recent-log response."""
    try:
        logs_dir = recovery_manager.logs_dir if recovery_manager else get_logs_dir()
        if 'page' in request.args:
            page = max(1, request.args.get('page', 1, type=int))
            return jsonify(_get_log_page(logs_dir, page))
        logs     = []
        if logs_dir.exists():
            for log_file in sorted(logs_dir.glob('*.log'), reverse=True)[:5]:
                try:
                    content = log_file.read_text(encoding='utf-8', errors='replace')
                    logs.append({
                        'filename': log_file.name,
                        'content':  content[-5000:] if len(content) > 5000 else content,
                    })
                except OSError as exc:
                    logger.debug("Falha ao ler log %s: %s", log_file.name, exc)
        return jsonify({'success': True, 'logs': logs})
    except Exception as exc:
        return _internal_error_response("Erro ao ler logs", exc)


@app.route('/api/logs/reveal', methods=['POST'])
def reveal_log_report():
    data = request.get_json(silent=True) or {}
    filename = data.get('filename')
    if not isinstance(filename, str) or not LOG_REPORT_NAME.fullmatch(filename):
        return _json_response({'success': False, 'error': _api_t('download.invalid_filename')}, 400)
    logs_dir = recovery_manager.logs_dir if recovery_manager else get_logs_dir()
    try:
        report = next((path for path in _managed_log_reports(logs_dir.resolve()) if path.name == filename), None)
        if report is None:
            return _json_response({'success': False, 'error': _api_t('download.not_found')}, 404)
        if os.name == 'nt':
            command = [str(Path(os.environ.get('WINDIR', r'C:\Windows')) / 'explorer.exe'), '/select,', str(report)]
        elif sys.platform == 'darwin':
            command = ['/usr/bin/open', '-R', str(report)]
        else:
            command = ['xdg-open', str(report.parent)]
        sp.Popen(command, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        return _json_response({'success': True})
    except OSError as exc:
        return _internal_error_response("Erro ao abrir pasta do relatório", exc)


@app.route('/api/logs/delete', methods=['POST'])
def delete_log():
    """Exclui um arquivo de log específico."""
    try:
        data     = request.get_json(force=True, silent=True) or {}
        filename = (data.get('filename') or '').strip()
        logs_dir = recovery_manager.logs_dir if recovery_manager else get_logs_dir()
        safe_log_path = _safe_child_str_path(logs_dir, filename)
        if safe_log_path is None:
            return jsonify({'success': False, 'error': _api_t('logs.invalid_filename')}), 400
        if not os.path.isfile(safe_log_path):
            return jsonify({'success': False, 'error': _api_t('logs.not_found')}), 404
        _remove_log_file(Path(safe_log_path))
        return jsonify({'success': True})
    except Exception as exc:
        return _internal_error_response("Erro ao excluir log", exc)


def _remove_log_file(path: Path) -> None:
    handlers = logging.getLogger().handlers + logging.getLogger('core.recovery').handlers
    with ExitStack() as locks:
        for handler in handlers:
            if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename) == path:
                locks.enter_context(handler.lock)
                if handler.stream is not None:
                    handler.stream.close()
                    handler.stream = None
        path.unlink()


@app.route('/api/logs/clear', methods=['POST'])
def clear_logs():
    """Exclui todos os arquivos de log (.log e .json de export)."""
    try:
        logs_dir = recovery_manager.logs_dir if recovery_manager else get_logs_dir()
        deleted  = 0
        if logs_dir.exists():
            for f in logs_dir.glob('*'):
                if f.suffix in ('.log', '.json', '.csv') and f.is_file():
                    try:
                        _remove_log_file(f)
                        deleted += 1
                    except Exception as e:
                        logger.warning("Falha ao limpar %s: %s", f.name, e)
        return jsonify({'success': True, 'deleted': deleted})
    except Exception as exc:
        return _internal_error_response("Erro ao limpar logs", exc)


# ── API: Exportação ────────────────────────────────────────────────────────────
@app.route('/api/export/results', methods=['POST'])
def export_results():
    """Exporta resultados da varredura em JSON ou CSV."""
    try:
        data        = request.get_json(force=True, silent=True) or {}
        fmt         = str(data.get('format', 'json')).lower()
        job         = recovery_manager.get_current_job() if recovery_manager else None

        if not job:
            return jsonify({'success': False, 'error': _api_t('export.no_scan')}), 400
        if data.get('job_id', job.id) != job.id:
            return _json_response({'success': False, 'error': _api_t('recover.stale_selection')}, 409)

        export_dir = recovery_manager.logs_dir if recovery_manager else get_logs_dir()
        export_dir.mkdir(exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:12]

        if fmt == 'forensic':
            filename = f'forensic_{ts}.json'
            filepath = export_dir / filename
            evidence_keys = (
                'discovery_method', 'filesystem', 'filename', 'original_path', 'deleted',
                'partition_number', 'partition_offset', 'partition_scheme', 'extents', 'source_extents',
                'inode', 'deleted_timestamp',
                'recoverability', 'format_validation', 'fragment_hypothesis', 'alternate_fragment_hypotheses',
                'ntfs_cluster_usage', 'exfat_cluster_usage', 'entry_checksum_valid',
            )
            payload = {
                'schema_version': 1,
                'revivax_version': __version__,
                'job_id': job.id,
                'created_at': job.created_at.isoformat(),
                'source': job.drive_path,
                'mode': job.mode.value,
                'status': job.status.value,
                'scan_context': (job.stats or {}).get('scan_context'),
                'scan_results': [
                    {
                        'index': index, 'offset': row.offset, 'size': row.size,
                        'extension': row.extension, 'file_type': row.file_type,
                        'confidence': row.confidence, 'signature': row.signature_matched,
                        'evidence': {key: value for key, value in (row.metadata or {}).items() if key in evidence_keys},
                    }
                    for index, row in enumerate(job.scan_results)
                ],
                'recovery_results': [asdict(result) for result in job.carve_results],
            }
            with filepath.open('x', encoding='utf-8') as report:
                json.dump(payload, report, indent=2, ensure_ascii=False)

        elif fmt == 'json':
            filename = f'export_{ts}.json'
            filepath = export_dir / filename
            payload  = {
                'job_id':  job.id, 'drive': job.drive_path, 'mode': job.mode.value,
                'scan_results': [
                    {'offset': r.offset, 'size': r.size, 'type': r.file_type,
                     'extension': r.extension, 'confidence': r.confidence}
                    for r in job.scan_results
                ],
            }
            filepath.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding='utf-8')

        elif fmt == 'csv':
            filename = f'export_{ts}.csv'
            filepath = export_dir / filename
            with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
                w = csv.writer(f)
                w.writerow([
                    _api_t('export.csv.offset'),
                    _api_t('export.csv.size'),
                    _api_t('export.csv.type'),
                    _api_t('export.csv.extension'),
                    _api_t('export.csv.confidence'),
                ])
                for r in job.scan_results:
                    w.writerow([r.offset, r.size, r.file_type, r.extension, f'{r.confidence:.2f}'])
        else:
            return jsonify({'success': False, 'error': _api_t('export.unsupported_format', format=fmt)}), 400

        logger.info("Relatório salvo: %s", filepath)
        return jsonify({'success': True, 'filename': filename, 'download_url': f'/api/download/{filename}'})

    except Exception as exc:
        return _internal_error_response("Erro ao exportar resultados", exc)


@app.route('/api/browse-folder', methods=['POST'])
def browse_folder():
    """Open the folder picker in a separate GUI process."""
    try:
        if not _folder_picker_available():
            return jsonify({'success': False, 'error': _api_t('browse.unavailable')}), 400

        browse_title = _api_t('browse.dialog_title')
        
        child_env = os.environ.copy()
        child_env['REVIVAX_BROWSE_TITLE'] = browse_title
        child_env['PYTHONIOENCODING'] = 'utf-8'
        if getattr(sys, 'frozen', False):
            child_env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
            with tempfile.TemporaryDirectory(prefix='revivax-folder-') as directory:
                result_path = Path(directory) / 'folder.txt'
                sp.run(
                    [sys.executable, '--choose-folder', '--folder-result', str(result_path)],
                    check=True,
                    timeout=120,
                    env=child_env,
                )
                out = result_path.read_text(encoding='utf-8')
        else:
            launcher = Path(__file__).resolve().parents[1] / 'main.py'
            out = sp.check_output(
                [sys.executable, str(launcher), '--choose-folder'],
                encoding='utf-8',
                timeout=120,
                env=child_env,
                creationflags=sp.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            ).rstrip('\r\n')

        if out:
            return jsonify({'success': True, 'path': out})
        else:
            return jsonify({'success': False, 'cancelled': True})
    except (sp.CalledProcessError, sp.TimeoutExpired):
        return jsonify({'success': False, 'error': _api_t('browse.unavailable')}), 503
    except Exception as exc:
        return _internal_error_response("Erro ao abrir seletor de pasta", exc)


def _folder_picker_available():
    if sys.platform.startswith('linux') and not os.environ.get('DISPLAY'):
        return False
    return find_spec('tkinter') is not None


def choose_folder():
    import tkinter as tk
    from tkinter.filedialog import askdirectory

    root = tk.Tk()
    try:
        root.withdraw()
        root.attributes('-topmost', True)
        title = os.environ.get('REVIVAX_BROWSE_TITLE', 'Select a folder')
        return askdirectory(parent=root, title=title)
    finally:
        root.destroy()


@app.route('/api/download/<filename>')
def download_file(filename: str):
    """Faz download de um arquivo exportado."""
    try:
        # Sanitização: apenas nome de arquivo, sem diretórios
        logs_dir = recovery_manager.logs_dir if recovery_manager else get_logs_dir()
        safe_filename = filename.strip()
        safe_log_path = _safe_child_str_path(logs_dir, safe_filename)
        if safe_log_path is None:
            return jsonify({'success': False, 'error': _api_t('download.invalid_filename')}), 400
        if not os.path.isfile(safe_log_path):
            return jsonify({'success': False, 'error': _api_t('download.not_found')}), 404
        return send_from_directory(
            os.fspath(_resolve_path_safe(logs_dir)),
            safe_filename,
            as_attachment=True,
        )
    except Exception as exc:
        return _internal_error_response("Erro no download de arquivo", exc)


# ── Utilitários ────────────────────────────────────────────────────────────────
def _fmt_bytes(b: int) -> str:
    for u in ('B', 'KB', 'MB', 'GB', 'TB'):
        if b < 1024:
            return f'{b:.2f} {u}'
        b /= 1024
    return f'{b:.2f} PB'


@app.after_request
def _apply_security_headers(response):
    response.headers.setdefault('Content-Security-Policy', _CSP_POLICY)
    response.headers.setdefault('Referrer-Policy', 'no-referrer')
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Cross-Origin-Opener-Policy', 'same-origin')
    return response


# ── Inicialização lazy ─────────────────────────────────────────────────────────
@app.before_request
def _ensure_managers():
    """Garante que os gerenciadores estejam inicializados antes da primeira requisição."""
    global recovery_manager, smart_monitor
    if request.method == 'POST' and request.path.startswith('/api/'):
        if request.path == '/api/sessions/import':
            request.max_content_length = SESSION_LIMIT
        origin = request.headers.get('Origin')
        if origin and origin not in LOCAL_ALLOWED_ORIGINS and origin != request.host_url.rstrip('/'):
            return _json_response({'success': False, 'error': _api_t('common.invalid_request')}, 403)
        if request.get_data() and (not request.is_json or not isinstance(request.get_json(silent=True), dict)):
            return _json_response({'success': False, 'error': _api_t('common.invalid_request')}, 400)
    if recovery_manager is None:
        init_managers()


# ── Execução direta (desenvolvimento) ─────────────────────────────────────────
if __name__ == '__main__':
    init_managers()
    print('=' * 60)
    print('  RevivaX — Sistema de Recuperação de Arquivos')
    print('  Acesse: http://127.0.0.1:5000')
    print('  Pressione Ctrl+C para encerrar')
    print('=' * 60)
    app.run(host='127.0.0.1', port=5000, debug=False, threaded=True)
