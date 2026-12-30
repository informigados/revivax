"""Bound decoded images before validating their pixel data."""

import io

from PIL import Image


def image_decodes(data: bytes, format_name: str) -> bool:
    try:
        with Image.open(io.BytesIO(data), formats=[format_name]) as image:
            if image.width * image.height > 16_000_000:
                return False
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError):
        return False
    return True
