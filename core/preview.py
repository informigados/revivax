"""Bounded previews from recovery candidates, with inert output for the UI."""

import base64
import codecs
from io import BytesIO
import unicodedata
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageOps, UnidentifiedImageError

from .scanner import SIGNATURES_BY_EXTENSION


TEXT_LIMIT = 64 * 1024
IMAGE_LIMIT = 16 * 1024 * 1024
ZIP_LIMIT = 4 * 1024 * 1024
IMAGE_PIXELS = 24_000_000
IMAGE_FORMATS = ('JPEG', 'PNG', 'GIF', 'BMP', 'WEBP', 'TIFF', 'ICO')
IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'jpe', 'png', 'gif', 'bmp', 'webp', 'tif', 'tiff', 'ico'}
TEXT_EXTENSIONS = {'svg', 'ini', 'log', 'csv', 'json', 'xml', 'md', 'yaml', 'yml', 'toml'}


def build_preview(carver, source, candidate):
    """Describe a candidate or render a small, safe representation of its contents."""
    if candidate.size <= 0:
        return {'kind': 'metadata', 'reason': 'empty'}
    extension = candidate.extension.lower()
    signature = SIGNATURES_BY_EXTENSION.get(extension)
    if extension in IMAGE_EXTENSIONS:
        return _image_preview(carver, source, candidate)
    if extension == 'zip' or (signature and signature.container == 'zip'):
        return _zip_preview(carver, source, candidate)
    if extension in TEXT_EXTENSIONS or (signature and signature.text) or candidate.metadata.get('fragment_kind') == 'text':
        return _text_preview(carver, source, candidate)
    return {'kind': 'metadata', 'reason': 'unsupported'}


def _text_preview(carver, source, candidate):
    data = carver.read_candidate_prefix(source, candidate, TEXT_LIMIT)
    if not data:
        return {'kind': 'metadata', 'reason': 'unreadable'}
    encoding = 'utf-8-sig'
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encoding = 'utf-32'
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = 'utf-16'
    truncated = len(data) < candidate.size
    try:
        text = codecs.getincrementaldecoder(encoding)().decode(data, final=not truncated)
    except UnicodeError:
        if encoding != 'utf-8-sig':
            return {'kind': 'metadata', 'reason': 'unreadable'}
        text = data.decode('cp1252', errors='replace')

    # Do not render terminal escape codes or direction overrides from a recovered log.
    visible = ''.join(
        char for char in text
        if char in '\n\r\t' or unicodedata.category(char) not in {'Cc', 'Cf', 'Cs'}
    )
    if not visible or len(visible) < len(text) * 0.95 or '\x00' in text:
        return {'kind': 'metadata', 'reason': 'unreadable'}
    lines = visible.splitlines(keepends=True)
    return {'kind': 'text', 'text': ''.join(lines[:120]), 'truncated': truncated or len(lines) > 120}


def _image_preview(carver, source, candidate):
    if candidate.size > IMAGE_LIMIT:
        return {'kind': 'metadata', 'reason': 'limit'}
    data = carver.read_candidate_prefix(source, candidate, IMAGE_LIMIT)
    try:
        with Image.open(BytesIO(data), formats=IMAGE_FORMATS) as image:
            width, height = image.size
            if width * height > IMAGE_PIXELS:
                return {'kind': 'metadata', 'reason': 'limit'}
            image.draft('RGB', (720, 720))
            oriented = ImageOps.exif_transpose(image)
            oriented.thumbnail((720, 720))
            # A new image constructed from pixels drops the original container and metadata.
            converted = oriented.convert('RGBA')
            raster = Image.new('RGBA', converted.size)
            raster.paste(converted)
            output = BytesIO()
            raster.save(output, 'PNG')
    except Image.DecompressionBombError:
        return {'kind': 'metadata', 'reason': 'limit'}
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        return {'kind': 'metadata', 'reason': 'unreadable'}
    return {
        'kind': 'image', 'width': width, 'height': height,
        'png_base64': base64.b64encode(output.getvalue()).decode('ascii'),
    }


def _zip_preview(carver, source, candidate):
    if candidate.size > ZIP_LIMIT:
        return {'kind': 'metadata', 'reason': 'limit'}
    data = carver.read_candidate_prefix(source, candidate, ZIP_LIMIT)
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            return {
                'kind': 'archive', 'total': len(entries),
                'entries': [{'name': entry.filename[:300], 'size': entry.file_size} for entry in entries[:50]],
            }
    except (BadZipFile, OSError, ValueError):
        return {'kind': 'metadata', 'reason': 'unreadable'}
