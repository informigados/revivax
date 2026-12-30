"""
Format parsers used by RevivaX validation and scoring.
"""

from .base import FormatParser, FormatValidation
from .archive_images import ISO9660Parser, TARParser
from .cab import CABParser
from .jpeg import JPEGParser
from .mp4_mov import MP4MOVParser
from .mp3 import MP3Parser
from .ole import OLEParser
from .pdf import PDFParser
from .png import PNGParser
from .riff import RIFFParser
from .sqlite import SQLiteParser
from .wav import WAVParser
from .zip_openxml import ZIPOpenXMLParser

__all__ = [
    "FormatParser",
    "FormatValidation",
    "CABParser",
    "ISO9660Parser",
    "JPEGParser",
    "MP4MOVParser",
    "MP3Parser",
    "OLEParser",
    "PDFParser",
    "PNGParser",
    "RIFFParser",
    "SQLiteParser",
    "TARParser",
    "WAVParser",
    "ZIPOpenXMLParser",
]
