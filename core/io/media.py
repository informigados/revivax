"""
RevivaX media reader abstraction.

This is the first low-level IO layer used by format parsers and future forensic
imaging code. It intentionally starts with regular files/images; Windows raw
device handles remain in the existing scanner path until the imaging phase.
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import BinaryIO, Optional


class MediaReader(ABC):
    """Read-only random access interface for files, images and devices."""

    source_id: str
    size: int

    @abstractmethod
    def read_at(self, offset: int, size: int) -> bytes:
        """Read up to ``size`` bytes starting at ``offset``."""

    @abstractmethod
    def close(self) -> None:
        """Release the underlying handle."""

    def __enter__(self) -> "MediaReader":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class FileMediaReader(MediaReader):
    """Read-only random access reader for normal files and raw image files."""

    def __init__(self, path: str | os.PathLike[str], handle: Optional[BinaryIO] = None):
        self.path = Path(path).resolve()
        self.source_id = str(self.path)
        self._handle = handle or open(self.path, "rb")
        current = self._handle.tell()
        self._handle.seek(0, os.SEEK_END)
        self.size = self._handle.tell()
        self._handle.seek(current, os.SEEK_SET)

    def read_at(self, offset: int, size: int) -> bytes:
        if offset < 0 or size <= 0:
            return b""
        self._handle.seek(offset, os.SEEK_SET)
        return self._handle.read(size)

    def close(self) -> None:
        self._handle.close()


class BytesMediaReader(MediaReader):
    """Read-only random access reader backed by bytes."""

    def __init__(self, data: bytes, source_id: str = "memory"):
        self._data = bytes(data)
        self.source_id = source_id
        self.size = len(self._data)

    def read_at(self, offset: int, size: int) -> bytes:
        if offset < 0 or size <= 0:
            return b""
        return self._data[offset:offset + size]

    def close(self) -> None:
        return None


def open_media_reader(source: str | os.PathLike[str]) -> MediaReader:
    """Open a regular file or disk image through the media abstraction."""

    return FileMediaReader(source)
