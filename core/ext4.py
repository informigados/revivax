"""Read extent-based ext4 files and surviving deleted directory entries."""

from dataclasses import dataclass
from functools import lru_cache
import stat
import struct

from .candidates import Extent


SUPPORTED_INCOMPAT = 0x2 | 0x4 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x2000 | 0x4000 | 0x8000 | 0x10000
MAX_DIRECTORY_BYTES = 64 * 1024 * 1024
MAX_DELETED_BLOCKS = 65536
MAX_EXTENTS = 8192


def _u16(data, offset):
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


@dataclass(frozen=True)
class Ext4Inode:
    number: int
    mode: int
    size: int
    deleted_at: int
    links: int
    tree: bytes
    allocated: bool | None


@dataclass(frozen=True)
class Ext4File:
    path: str
    name: str
    inode: Ext4Inode
    extents: tuple[Extent, ...]
    deleted: bool


class Ext4Volume:
    def __init__(self, reader):
        self.reader = reader
        data = reader.read_at(1024, 1024)
        if len(data) != 1024 or _u16(data, 56) != 0xEF53:
            raise ValueError("ext4 superblock not found")
        log_block_size = _u32(data, 24)
        features = _u32(data, 96)
        if log_block_size > 5 or not features & 0x40 or features & ~SUPPORTED_INCOMPAT or _u32(data, 100) & 0x200:
            raise ValueError("unsupported ext4 layout")
        self.block_size = 1024 << log_block_size
        self.first_block = _u32(data, 20)
        self.blocks = _u32(data, 4)
        self.descriptor_size = 32
        if features & 0x80:
            self.blocks |= _u32(data, 336) << 32
            self.descriptor_size = _u16(data, 254)
        self.blocks_per_group = _u32(data, 32)
        self.inodes_per_group = _u32(data, 40)
        self.inode_count = _u32(data, 0)
        self.inode_size = _u16(data, 88)
        if (self.first_block != int(self.block_size == 1024)
                or not self.first_block + 2 < self.blocks <= reader.size // self.block_size
                or not 1 <= self.blocks_per_group <= self.block_size * 8
                or not 1 <= self.inodes_per_group <= self.block_size * 8
                or not 128 <= self.inode_size <= self.block_size or self.block_size % self.inode_size
                or not 32 <= self.descriptor_size <= self.block_size or self.descriptor_size % 8
                or (features & 0x80 and self.descriptor_size < 64)
                or self.inode_count < 2):
            raise ValueError("ext4 geometry is inconsistent")
        self.groups = (self.blocks - self.first_block + self.blocks_per_group - 1) // self.blocks_per_group
        if self.inode_count > self.groups * self.inodes_per_group:
            raise ValueError("ext4 inode count exceeds the group layout")
        self.descriptors = (self.first_block + 1) * self.block_size
        if self.descriptors + self.groups * self.descriptor_size > self.blocks * self.block_size:
            raise ValueError("ext4 group descriptors exceed the volume")
        self._group = lru_cache(maxsize=128)(self._read_group)
        self._bitmap = lru_cache(maxsize=128)(self._read_bitmap)

    def _read_group(self, index):
        if not 0 <= index < self.groups:
            return None
        data = self.reader.read_at(self.descriptors + index * self.descriptor_size, self.descriptor_size)
        if len(data) != self.descriptor_size:
            return None
        bitmap, inode_map, table = struct.unpack_from("<III", data)
        if self.descriptor_size >= 64:
            bitmap |= _u32(data, 32) << 32
            inode_map |= _u32(data, 36) << 32
            table |= _u32(data, 40) << 32
        table_end = table * self.block_size + self.inodes_per_group * self.inode_size
        if min(bitmap, inode_map, table) <= self.first_block + 1 or max(bitmap, inode_map) >= self.blocks:
            return None
        if table_end > self.blocks * self.block_size:
            return None
        return bitmap, inode_map, table, _u16(data, 18)

    def _read_bitmap(self, block):
        data = self.reader.read_at(block * self.block_size, self.block_size)
        return data if len(data) == self.block_size else None

    @staticmethod
    def _bit(data, index):
        return None if data is None else bool(data[index // 8] & (1 << (index % 8)))

    def inode(self, number):
        if not 2 <= number <= self.inode_count:
            return None
        group, index = divmod(number - 1, self.inodes_per_group)
        locations = self._group(group)
        if not locations:
            return None
        _, bitmap, table, flags = locations
        entry = self.reader.read_at(table * self.block_size + index * self.inode_size, self.inode_size)
        if len(entry) != self.inode_size:
            return None
        mode = _u16(entry, 0)
        inode_flags = _u32(entry, 32)
        if (not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)) or not inode_flags & 0x80000
                or inode_flags & (0x4 | 0x800 | 0x100000 | 0x10000000)):
            return None
        size = _u32(entry, 4) | _u32(entry, 108) << 32
        allocated = None if flags & 1 else self._bit(self._bitmap(bitmap), index)
        if not 0 < size <= self.blocks * self.block_size:
            return None
        return Ext4Inode(number, mode, size, _u32(entry, 20), _u16(entry, 26), entry[40:100], allocated)

    def _extent_leaves(self, data, depth=None, visited=None):
        if len(data) < 12:
            raise ValueError("truncated ext4 extent header")
        magic, count, capacity, level = struct.unpack_from("<HHHH", data)
        if (magic != 0xF30A or not 0 < count <= capacity <= (len(data) - 12) // 12
                or level > 5 or (depth is not None and level != depth)):
            raise ValueError("invalid ext4 extent header")
        if visited is None:
            visited = set()
        for offset in range(12, 12 + count * 12, 12):
            logical, = struct.unpack_from("<I", data, offset)
            if not level:
                encoded_count, high, low = struct.unpack_from("<HHI", data, offset + 4)
                sparse = encoded_count > 0x8000
                blocks = encoded_count - 0x8000 if sparse else encoded_count
                physical = low | high << 32
                if not blocks or not self.first_block < physical < self.blocks or physical + blocks > self.blocks:
                    raise ValueError("ext4 extent exceeds the volume")
                yield logical, blocks, physical, sparse
                continue
            low, high = struct.unpack_from("<IH", data, offset + 4)
            block = low | high << 32
            if not self.first_block < block < self.blocks or block in visited or len(visited) >= MAX_EXTENTS:
                raise ValueError("invalid ext4 extent index")
            visited.add(block)
            yield from self._extent_leaves(self.reader.read_at(block * self.block_size, self.block_size),
                                           level - 1, visited)

    def extents(self, inode):
        result = []
        logical_offset = 0
        try:
            for index, (logical, blocks, physical, sparse) in enumerate(self._extent_leaves(inode.tree)):
                offset = logical * self.block_size
                if index >= MAX_EXTENTS or offset < logical_offset:
                    return ()
                if offset >= inode.size:
                    break
                if offset > logical_offset:
                    result.append(Extent(0, offset - logical_offset, sparse=True))
                length = min(blocks * self.block_size, inode.size - offset)
                result.append(Extent(0 if sparse else physical * self.block_size, length,
                                     lcn=None if sparse else physical, sparse=sparse))
                logical_offset = offset + length
            if logical_offset < inode.size:
                result.append(Extent(0, inode.size - logical_offset, sparse=True))
        except ValueError:
            return ()
        return tuple(result)

    def _blocks_are_free(self, extents):
        count = 0
        for extent in extents:
            if extent.sparse:
                continue
            blocks = (extent.length + self.block_size - 1) // self.block_size
            count += blocks
            if count > MAX_DELETED_BLOCKS:
                return False
            for block in range(extent.lcn, extent.lcn + blocks):
                group, index = divmod(block - self.first_block, self.blocks_per_group)
                data = self._group(group)
                if not data or data[3] & 2 or self._bit(self._bitmap(data[0]), index) is not False:
                    return False
        return count > 0

    def _directory_record(self, data, at, limit):
        number, length, name_len, kind = struct.unpack_from("<IHBB", data, at)
        if length < 8 or length % 4 or at + length > limit or name_len > length - 8:
            return None
        raw = data[at + 8:at + 8 + name_len]
        name = raw.decode("utf-8", errors="replace") if raw and b"/" not in raw and b"\0" not in raw else ""
        return number, length, name_len, kind, name

    def _directory(self, inode):
        for extent in self.extents(inode):
            if extent.sparse:
                continue
            for offset in range(0, extent.length, self.block_size):
                block = self.reader.read_at(extent.offset + offset, min(self.block_size, extent.length - offset))
                cursor = 0
                while cursor + 8 <= len(block):
                    item = self._directory_record(block, cursor, len(block))
                    if item is None:
                        break
                    number, length, name_len, kind, name = item
                    if number and name and name not in (".", ".."):
                        yield number, name, False
                    used = (8 + name_len + 3) & ~3
                    slack = cursor + used
                    if not number or kind == 0xDE:
                        cursor += length
                        continue
                    while slack + 8 <= cursor + length:
                        candidate = self._directory_record(block, slack, cursor + length)
                        if not candidate or candidate[3] != 1 or not candidate[4] or not candidate[0]:
                            break
                        yield candidate[0], candidate[4], True
                        slack += candidate[1]
                    cursor += length

    def files(self, checkpoint):
        root = self.inode(2)
        if not root or not stat.S_ISDIR(root.mode):
            return
        seen = {2}
        budget = MAX_DIRECTORY_BYTES
        stack = [(root, "", 0)]
        emitted = set()
        while stack and budget > 0 and checkpoint():
            directory, prefix, depth = stack.pop()
            if directory.size > budget:
                continue
            budget -= directory.size
            for number, name, deleted in self._directory(directory):
                if not checkpoint():
                    return
                if name in (".", ".."):
                    continue
                inode = self.inode(number)
                if inode is None:
                    continue
                path = f"{prefix}/{name}"
                if stat.S_ISDIR(inode.mode):
                    if not deleted and inode.allocated is True and number not in seen and depth < 64:
                        seen.add(number)
                        stack.append((inode, path, depth + 1))
                    continue
                if deleted:
                    if inode.allocated is not False or inode.links or not inode.deleted_at:
                        continue
                elif inode.allocated is not True or not inode.links or inode.deleted_at:
                    continue
                if (path, number) in emitted:
                    continue
                extents = self.extents(inode)
                if not extents or (deleted and not self._blocks_are_free(extents)):
                    continue
                emitted.add((path, number))
                yield Ext4File(path, name, inode, extents, deleted)
