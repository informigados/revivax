"""Local scan history and portable, evidence-only session documents."""

from datetime import datetime
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile


SESSION_VERSION = 1
SESSION_LIMIT = 64 * 1024 * 1024
SESSION_ID = re.compile(r'\d{8}_\d{6}_\d{6}')
TERMINAL_SCAN = {'completed', 'cancelled'}


def file_identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def source_identity(source):
    """Record local identity and geometry for regular images or folder roots."""
    source = os.fspath(source)
    if os.name == 'nt' and (re.fullmatch(r'[A-Za-z]:[\\/]?', source) or source.startswith('\\\\.\\')):
        return None
    try:
        path = Path(source)
        info = path.stat()
        if stat.S_ISDIR(info.st_mode):
            return {'kind': 'folder', 'identity': [info.st_dev, info.st_ino]}
        if stat.S_ISREG(info.st_mode):
            digest = sha256()
            block = 64 * 1024
            last = max(0, info.st_size - block)
            with path.open('rb') as stream:
                for offset in sorted({0, last // 2, last}):
                    stream.seek(offset)
                    digest.update(stream.read(block))
                if file_identity(os.fstat(stream.fileno())) != file_identity(info):
                    return None
            return {'kind': 'image', 'identity': file_identity(info), 'sample_sha256': digest.hexdigest()}
    except OSError:
        pass
    return None


def folder_file_matches(source, metadata):
    filename = metadata.get('original_path')
    if not filename:
        return False
    try:
        path = Path(filename)
        resolved = path.resolve(strict=True)
        root = Path(source).resolve(strict=True)
        info = path.stat()
        return (not path.is_symlink() and resolved.is_relative_to(root) and stat.S_ISREG(info.st_mode)
                and file_identity(info) == metadata.get('source_file_identity'))
    except (OSError, RuntimeError):
        return False


def read_session(path):
    with path.open('rb') as stream:
        raw = stream.read(SESSION_LIMIT + 1)
    return decode_session(raw)


def session_summary(path):
    """Read only the metadata preceding the result rows, including 2.0 sessions."""
    with path.open('rb') as stream:
        prefix, separator, _ = stream.read(128 * 1024).partition(b',"rows":')
    if not separator:
        raise ValueError('Session header is missing')
    data = json.loads(prefix + b'}')
    if data.get('version') != SESSION_VERSION or data.get('id') != path.stem:
        raise ValueError('Invalid session header')
    return {key: data.get(key) for key in ('id', 'source', 'created_at', 'status', 'mode', 'row_count', 'review_only')}


def decode_session(raw):
    if len(raw) > SESSION_LIMIT:
        raise ValueError('Session too large')
    data = json.loads(raw)
    if (not isinstance(data, dict) or type(data.get('version')) is not int
            or data['version'] != SESSION_VERSION or not isinstance(data.get('rows'), list)
            or data.get('status') not in ('completed', 'cancelled')
            or data.get('mode') not in ('quick', 'deep') or not isinstance(data.get('id'), str)
            or not SESSION_ID.fullmatch(data['id']) or not isinstance(data.get('created_at'), str)
            or not isinstance(data.get('source'), str)):
        raise ValueError('Invalid session')
    datetime.fromisoformat(data['created_at'])
    return data


def portable_session(data):
    """Copy only display fields. Imported files cannot provide executable recovery metadata."""
    def label(value, limit=256):
        return value[:limit].encode('utf-8', 'replace').decode('utf-8') if isinstance(value, str) else ''

    rows = []
    if len(data['rows']) > 250_000:
        raise ValueError('Too many session results')
    for row in data['rows']:
        if not isinstance(row, dict):
            raise ValueError('Invalid session result')
        offset, size = row.get('offset'), row.get('size')
        confidence = row.get('confidence')
        if (type(offset) is not int or type(size) is not int or not 0 <= offset < 2**63
                or not 0 <= size < 2**63 or type(confidence) not in (int, float)
                or not 0 <= confidence <= 1 or not math.isfinite(confidence)):
            raise ValueError('Invalid result geometry')
        metadata = row.get('metadata') or {}
        if not isinstance(metadata, dict):
            raise ValueError('Invalid result metadata')
        status = metadata.get('deleted')
        rows.append({
            'offset': offset, 'size': size, 'confidence': confidence,
            'file_type': label(row.get('file_type')), 'extension': label(row.get('extension'), 48),
            'signature_matched': label(row.get('signature_matched')),
            'is_fragmented': row.get('is_fragmented') is True,
            'metadata': {
                'filename': label(metadata.get('filename'), 512),
                'original_path': label(metadata.get('original_path'), 4096),
                'modified_at': label(metadata.get('modified_at'), 64),
                'modified_source': label(metadata.get('modified_source'), 16),
                'filesystem': label(metadata.get('filesystem'), 48),
                'discovery_method': label(metadata.get('discovery_method'), 48),
                'deleted': status if isinstance(status, bool) else None,
                'fragment_kind': label(metadata.get('fragment_kind'), 16),
            },
        })
    context = data.get('context') or {}
    if not isinstance(context, dict):
        raise ValueError('Invalid scan context')
    return {
        'version': data['version'], 'id': data['id'], 'created_at': data['created_at'],
        'status': data['status'], 'mode': data['mode'], 'source': label(data['source'], 4096),
        'context': {'filesystem': label(context.get('filesystem'), 48),
                    'source_kind': label(context.get('source_kind'), 16)}, 'rows': rows,
    }


def atomic_session(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as temporary:
        staging = Path(temporary.name)
        try:
            json.dump(data, temporary, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            temporary.flush()
            os.fsync(temporary.fileno())
            if staging.stat().st_size > SESSION_LIMIT:
                raise ValueError('Session too large')
            temporary.close()
            staging.replace(path)
        finally:
            temporary.close()
            staging.unlink(missing_ok=True)
