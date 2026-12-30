"""
Forensic image creation for RevivaX.

The imager copies a source into a raw ``.img`` file without writing to the
source. A JSON manifest is written next to the image with progress, hashing and
read-error evidence.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from threading import Condition
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .devices import destination_is_on_disk, native_disk, open_native_disk


DEFAULT_IMAGE_BLOCK_SIZE = 4 * 1024 * 1024


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ImageControl:
    def __init__(self):
        self._condition = Condition()
        self._paused = False
        self._stopped = False

    def pause(self):
        with self._condition:
            self._paused = True

    def resume(self):
        with self._condition:
            self._paused = False
            self._condition.notify_all()

    def stop(self):
        with self._condition:
            self._stopped = True
            self._condition.notify_all()

    def wait(self):
        with self._condition:
            self._condition.wait_for(lambda: not self._paused or self._stopped)
            return not self._stopped


@dataclass
class BadBlock:
    offset: int
    length: int
    error: str

    def to_dict(self) -> Dict:
        return {
            "offset": self.offset,
            "length": self.length,
            "error": self.error,
        }


@dataclass
class ImageManifest:
    source: str
    image_path: str
    manifest_path: str
    bytes_total: int
    bytes_copied: int
    block_size: int
    sha256: Optional[str] = None
    prefix_sha256: Optional[str] = None
    bad_blocks: List[BadBlock] = field(default_factory=list)
    created_at: str = field(default_factory=_utc_now)
    updated_at: str = field(default_factory=_utc_now)
    completed: bool = False
    resumed: bool = False

    def to_dict(self) -> Dict:
        return {
            "source": self.source,
            "image_path": self.image_path,
            "manifest_path": self.manifest_path,
            "bytes_total": self.bytes_total,
            "bytes_copied": self.bytes_copied,
            "block_size": self.block_size,
            "sha256": self.sha256,
            "prefix_sha256": self.prefix_sha256,
            "bad_blocks": [block.to_dict() for block in self.bad_blocks],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "completed": self.completed,
            "resumed": self.resumed,
        }

    @classmethod
    def from_dict(cls, data: Dict) -> "ImageManifest":
        return cls(
            source=data["source"],
            image_path=data["image_path"],
            manifest_path=data["manifest_path"],
            bytes_total=int(data.get("bytes_total") or 0),
            bytes_copied=int(data.get("bytes_copied") or 0),
            block_size=int(data.get("block_size") or DEFAULT_IMAGE_BLOCK_SIZE),
            sha256=data.get("sha256"),
            prefix_sha256=data.get("prefix_sha256"),
            bad_blocks=[BadBlock(**block) for block in data.get("bad_blocks", [])],
            created_at=data.get("created_at") or _utc_now(),
            updated_at=data.get("updated_at") or _utc_now(),
            completed=bool(data.get("completed")),
            resumed=bool(data.get("resumed")),
        )


class ForensicImager:
    """Create raw forensic images with manifest and SHA-256 verification."""

    def __init__(self, block_size: int = DEFAULT_IMAGE_BLOCK_SIZE):
        if block_size <= 0:
            raise ValueError("block_size must be positive")
        self.block_size = block_size

    @staticmethod
    def manifest_path_for(image_path: str | os.PathLike[str]) -> Path:
        image = Path(image_path)
        return image.with_name(f"{image.name}.revivax-image.json")

    @staticmethod
    def _resolve_file_path(path_value: str | os.PathLike[str]) -> Path:
        return Path(path_value).expanduser().resolve()

    @staticmethod
    def _same_regular_file(source: str, image_path: Path) -> bool:
        try:
            source_path = Path(source).expanduser().resolve()
            return source_path.exists() and image_path.exists() and source_path.samefile(image_path)
        except (OSError, ValueError):
            return False

    @staticmethod
    def _open_source(source: str):
        if os.name == "nt":
            normalized = source.replace("/", "\\")
            if normalized.startswith(r"\\.\PHYSICALDRIVE") or (
                len(normalized) in (2, 3)
                and normalized[1] == ":"
                and (len(normalized) == 2 or normalized[2] == "\\")
            ):
                from ..scanner import DiskScanner

                if len(normalized) == 2 and normalized[1] == ":":
                    normalized = r"\\." + "\\" + normalized
                elif len(normalized) == 3 and normalized[1] == ":" and normalized[2] == "\\":
                    normalized = r"\\." + "\\" + normalized[:2]
                return DiskScanner._open_windows_drive(normalized)

        disk = native_disk(source)
        if disk:
            return open_native_disk(disk)
        if not os.path.isfile(source):
            raise ValueError("A origem da imagem deve ser um arquivo regular ou um volume compatível.")
        handle = open(source, "rb")
        try:
            size = os.fstat(handle.fileno()).st_size
        except OSError:
            handle.close()
            raise
        return handle, size

    @staticmethod
    def _load_manifest(manifest_path: Path) -> Optional[ImageManifest]:
        if not manifest_path.exists():
            return None
        with open(manifest_path, "r", encoding="utf-8") as manifest_file:
            return ImageManifest.from_dict(json.load(manifest_file))

    @staticmethod
    def _write_manifest(manifest: ImageManifest) -> None:
        manifest.updated_at = _utc_now()
        manifest_path = Path(manifest.manifest_path)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=manifest_path.parent, delete=False
        ) as manifest_file:
            temp_path = Path(manifest_file.name)
            try:
                json.dump(manifest.to_dict(), manifest_file, indent=2, ensure_ascii=False)
                manifest_file.close()
                temp_path.replace(manifest_path)
            finally:
                manifest_file.close()
                temp_path.unlink(missing_ok=True)

    def create_image(
        self,
        source: str,
        image_path: str | os.PathLike[str],
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        resume: bool = True,
        control: ImageControl | None = None,
    ) -> ImageManifest:
        image = self._resolve_file_path(image_path)
        manifest_path = self.manifest_path_for(image)
        if self._same_regular_file(source, image) or self._same_regular_file(source, manifest_path):
            raise ValueError("source and image path must be different")
        disk = native_disk(source)
        if disk and destination_is_on_disk(disk, image.parent):
            raise ValueError("destination must be on a verified separate disk")

        source_handle, source_size = open_native_disk(disk) if disk else self._open_source(source)
        try:
            sector_size = getattr(source_handle, "revivax_sector_size", 1)
            block_size = max(sector_size, (self.block_size // sector_size) * sector_size)
            image.parent.mkdir(parents=True, exist_ok=True)
            manifest = self._load_manifest(manifest_path) if resume and image.is_file() else None
            start_offset = 0
            bad_blocks: List[BadBlock] = []
            created_at = _utc_now()
            resumed = False

            if image.exists() or manifest_path.exists():
                if not (
                    manifest and not manifest.completed and Path(manifest.image_path) == image
                    and manifest.source == source and manifest.bytes_total == source_size
                    and 0 <= manifest.bytes_copied <= min(image.stat().st_size, source_size)
                ):
                    raise FileExistsError("image or manifest already exists")
                start_offset = manifest.bytes_copied
                bad_blocks = list(manifest.bad_blocks)
                created_at = manifest.created_at
                resumed = True

            digest = hashlib.sha256()
            if start_offset > 0:
                remaining = start_offset
                with open(image, "rb") as existing:
                    while remaining > 0:
                        chunk = existing.read(min(block_size, remaining))
                        if not chunk:
                            raise OSError("partial image ended before its checkpoint")
                        digest.update(chunk)
                        remaining -= len(chunk)
                if manifest.prefix_sha256 and manifest.prefix_sha256 != digest.hexdigest():
                    raise ValueError("partial image does not match its checkpoint")

            active_manifest = ImageManifest(
                source=source,
                image_path=str(image),
                manifest_path=str(manifest_path),
                bytes_total=source_size,
                bytes_copied=start_offset,
                block_size=block_size,
                prefix_sha256=digest.hexdigest(),
                bad_blocks=bad_blocks,
                created_at=created_at,
                completed=False,
                resumed=resumed,
            )
            mode = "r+b" if resumed else "xb"
            with open(image, mode) as output:
                output.seek(start_offset)
                output.truncate()
                self._write_manifest(active_manifest)
                copied = start_offset
                last_manifest_write = time.monotonic()

                while copied < source_size:
                    if control is not None and not control.wait():
                        break
                    to_read = min(block_size, source_size - copied)
                    try:
                        source_handle.seek(copied)
                        chunk = source_handle.read(to_read)
                    except OSError as exc:
                        chunk = b"\x00" * to_read
                        active_manifest.bad_blocks.append(BadBlock(copied, to_read, str(exc)))

                    if len(chunk) < to_read:
                        active_manifest.bad_blocks.append(
                            BadBlock(copied + len(chunk), to_read - len(chunk), "short read")
                        )
                        chunk += b"\x00" * (to_read - len(chunk))

                    output.write(chunk)
                    digest.update(chunk)
                    copied += len(chunk)
                    active_manifest.bytes_copied = copied

                    if progress_callback:
                        progress_callback(copied, source_size, f"Criando imagem forense: {copied}/{source_size} bytes")

                    now = time.monotonic()
                    if now - last_manifest_write >= 1.0:
                        output.flush()
                        os.fsync(output.fileno())
                        active_manifest.prefix_sha256 = digest.hexdigest()
                        self._write_manifest(active_manifest)
                        last_manifest_write = now
                output.flush()
                os.fsync(output.fileno())

            active_manifest.bytes_copied = min(active_manifest.bytes_copied, source_size)
            active_manifest.completed = active_manifest.bytes_copied == source_size
            active_manifest.sha256 = digest.hexdigest() if active_manifest.completed else None
            active_manifest.prefix_sha256 = digest.hexdigest()
            self._write_manifest(active_manifest)
            return active_manifest
        finally:
            source_handle.close()
