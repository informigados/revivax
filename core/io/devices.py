"""Read-only Linux and macOS disk access and destination identification."""

from __future__ import annotations

import os
import plistlib
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DEV_ROOT = Path("/dev")
LINUX_DEVICES = Path("/sys/dev/block")
LINUX_BLOCK_CLASS = Path("/sys/class/block")
MAC_DISK = re.compile(r"(?:r)?(disk[0-9]+(?:s[0-9]+)*)\Z")


@dataclass(frozen=True)
class NativeDisk:
    path: str
    size: int
    sector_size: int
    device_id: int
    label: str


def _diskutil(*args):
    payload = subprocess.check_output(
        ["/usr/sbin/diskutil", *args], timeout=8, stderr=subprocess.DEVNULL,
    )
    return plistlib.loads(payload)


def _linux_sysfs(device_id):
    entry = LINUX_DEVICES / f"{os.major(device_id)}:{os.minor(device_id)}"
    return entry.resolve(strict=True)


def _linux_geometry(device_id):
    node = _linux_sysfs(device_id)
    disk = node.parent if (node / "partition").is_file() else node
    size = int((node / "size").read_text()) * 512
    sector = int((disk / "queue" / "logical_block_size").read_text())
    name_file = disk / "device" / "model"
    name = name_file.read_text().strip() if name_file.is_file() else node.name
    return size, sector, name


def _mac_geometry(path):
    info = _diskutil("info", "-plist", path)
    return (
        int(info.get("TotalSize") or info.get("Size") or 0),
        int(info.get("DeviceBlockSize") or 0),
        str(info.get("MediaName") or info.get("VolumeName") or Path(path).name),
    )


def _device_entry(path) -> Path | None:
    parts = Path(path).relative_to(DEV_ROOT).parts
    if not parts or ".." in parts:
        return None
    candidate = DEV_ROOT
    for part in parts:
        if candidate.is_symlink():
            return None
        candidate = next((entry for entry in candidate.iterdir() if entry.name == part), None)
        if candidate is None:
            return None
    resolved = candidate.resolve(strict=True)
    return resolved if resolved.is_relative_to(DEV_ROOT) else None


def native_disk(path) -> NativeDisk | None:
    """Resolve an OS-backed disk path, rejecting unrelated special files."""
    if not (sys.platform.startswith("linux") or sys.platform == "darwin"):
        return None
    try:
        candidate = _device_entry(path)
        if candidate is None:
            return None
        if sys.platform == "darwin":
            match = MAC_DISK.fullmatch(candidate.name)
            if not match or candidate.parent != DEV_ROOT:
                return None
            candidate = candidate.with_name(match[1])
        info = candidate.stat()
        if not stat.S_ISBLK(info.st_mode):
            return None
        geometry = _mac_geometry(str(candidate)) if sys.platform == "darwin" else _linux_geometry(info.st_rdev)
        size, sector, label = geometry
        if not 128 <= sector <= 65536 or size <= 0 or size % sector:
            return None
        return NativeDisk(str(candidate), size, sector, info.st_rdev, label)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, plistlib.InvalidFileException):
        return None


def available_native_disks() -> list[NativeDisk]:
    if sys.platform.startswith("linux"):
        try:
            devices = ["/dev/" + entry.name for entry in LINUX_BLOCK_CLASS.iterdir()]
        except OSError:
            return []
    elif sys.platform == "darwin":
        try:
            devices = ["/dev/" + name for name in _diskutil("list", "-plist").get("AllDisks", [])
                       if isinstance(name, str) and MAC_DISK.fullmatch(name)]
        except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
            return []
    else:
        return []
    return [disk for path in sorted(devices) if (disk := native_disk(path)) is not None]


class _NativeReadStream:
    """Seek in byte units while keeping physical reads sector-aligned."""

    def __init__(self, handle, disk):
        self._file = handle
        self.size = disk.size
        self.revivax_sector_size = disk.sector_size
        self._position = 0

    def seek(self, offset, whence=os.SEEK_SET):
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self.size}[whence]
        position = base + offset
        if position < 0:
            raise ValueError("negative seek position")
        self._position = position
        return position

    def tell(self):
        return self._position

    def read(self, length=-1):
        start = self._position
        end = self.size if length < 0 else min(start + length, self.size)
        if start >= end:
            return b""
        sector = self.revivax_sector_size
        aligned = start - start % sector
        amount = ((end + sector - 1) // sector) * sector - aligned
        self._file.seek(aligned)
        data = self._file.read(amount)[start - aligned:end - aligned]
        self._position += len(data)
        return data

    def close(self):
        self._file.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def open_native_disk(disk: NativeDisk):
    # Match the descriptor to the verified device rather than trusting the path
    # after the OS may have disconnected or replaced the device node.
    fd = os.open(disk.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISBLK(info.st_mode) or info.st_rdev != disk.device_id:
            raise OSError("disk changed before it could be opened")
        geometry = _mac_geometry(disk.path) if sys.platform == "darwin" else _linux_geometry(info.st_rdev)
        if geometry[:2] != (disk.size, disk.sector_size):
            raise OSError("disk geometry changed before it could be opened")
        handle = os.fdopen(fd, "rb", buffering=0)
    except BaseException:
        os.close(fd)
        raise
    return _NativeReadStream(handle, disk), disk.size


def _linux_backing_devices(node, active=frozenset()):
    if node in active:
        raise ValueError("cyclic block device topology")
    active = active | {node}
    if (node / "partition").is_file():
        return _linux_backing_devices(node.parent, active)
    slaves = tuple((node / "slaves").iterdir())
    if slaves:
        return frozenset().union(*(_linux_backing_devices(slave.resolve(strict=True), active) for slave in slaves))
    if node.name.startswith("loop"):
        path = (node / "loop" / "backing_file").read_text().strip()
        if not path.startswith("/"):
            raise ValueError("unknown backing file")
        return _linux_backing_devices(_linux_sysfs(os.stat(path).st_dev), active)
    if "/virtual/" in node.as_posix():
        raise ValueError("unresolved virtual block device")
    return frozenset({node})


def _mac_apfs_stores(containers):
    mapping = {}
    for item in containers:
        stores = [store.get("DeviceIdentifier") for store in item.get("PhysicalStores", [])]
        stores = [store for store in stores if isinstance(store, str) and MAC_DISK.fullmatch(store)]
        if stores:
            mapping[item.get("ContainerReference")] = stores
            for volume in item.get("Volumes", []):
                mapping[volume.get("DeviceIdentifier")] = stores
    return mapping


def _mac_backing_devices(identifier, stores, active=frozenset()):
    if identifier in active or not isinstance(identifier, str) or not MAC_DISK.fullmatch(identifier):
        raise ValueError("invalid disk topology")
    active = active | {identifier}
    if identifier in stores:
        return frozenset().union(*(_mac_backing_devices(store, stores, active) for store in stores[identifier]))
    info = _diskutil("info", "-plist", identifier)
    whole = info.get("ParentWholeDisk") or info.get("PartOfWhole")
    if whole and whole != identifier:
        return _mac_backing_devices(whole, stores, active)
    if info.get("VirtualOrPhysical") != "Physical":
        raise ValueError("unresolved macOS backing disk")
    return frozenset({identifier})


def _mac_destination_identifier(path):
    import psutil

    device_id = path.stat().st_dev
    for part in psutil.disk_partitions(all=True):
        mount = Path(part.mountpoint)
        if path.is_relative_to(mount) and mount.stat().st_dev == device_id:
            match = MAC_DISK.fullmatch(Path(part.device).name)
            if match:
                return match[1]
    raise ValueError("destination mount is unknown")


def destination_is_on_disk(disk: NativeDisk, destination: Path) -> bool:
    """Refuse writes if the destination shares any backing disk or is unknown."""
    try:
        path = destination.resolve()
        existing = next(item for item in (path, *path.parents) if item.exists())
        if sys.platform == "darwin":
            try:
                apfs = _diskutil("apfs", "list", "-plist")
            except subprocess.CalledProcessError:
                apfs = {}
            stores = _mac_apfs_stores(apfs.get("Containers") or [])
            source = _mac_backing_devices(Path(disk.path).name, stores)
            target = _mac_backing_devices(_mac_destination_identifier(existing), stores)
        else:
            source = _linux_backing_devices(_linux_sysfs(disk.device_id))
            target = _linux_backing_devices(_linux_sysfs(existing.stat().st_dev))
        return bool(source & target)
    except (OSError, ValueError, TypeError, StopIteration, subprocess.SubprocessError, plistlib.InvalidFileException):
        return True
