"""
Format parsers used by RevivaX validation and scoring.
"""

from .base import FormatParser, FormatValidation
from .jpeg import JPEGParser
from .mp4_mov import MP4MOVParser
from .mp3 import MP3Parser
from .pdf import PDFParser
from .png import PNGParser
from .sqlite import SQLiteParser
from .wav import WAVParser
from .zip_openxml import ZIPOpenXMLParser

__all__ = [
    "FormatParser",
    "FormatValidation",
    "JPEGParser",
    "MP4MOVParser",
    "MP3Parser",
    "PDFParser",
    "PNGParser",
    "SQLiteParser",
    "WAVParser",
    "ZIPOpenXMLParser",
]
