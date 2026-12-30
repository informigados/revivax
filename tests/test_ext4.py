import os
import stat
import struct
from pathlib import Path

import pytest

from core.carver import FileCarver
from core.scanner import DiskScanner, ScanMode


def ext4_image(allocated_deleted_block=False, reused_inode=False):
    block = 1024
    image = bytearray(64 * block)
    superblock = block
    for offset, value in {
        0: 16, 4: 64, 20: 1, 32: 63, 40: 16, 96: 0x42,
    }.items():
        struct.pack_into("<I", image, superblock + offset, value)
    struct.pack_into("<H", image, superblock + 56, 0xEF53)
    struct.pack_into("<H", image, superblock + 88, 128)
    struct.pack_into("<III", image, block * 2, 3, 4, 5)
    image[block * 4] = 0b111 | (0b1000 if reused_inode else 0)
    if allocated_deleted_block:
        index = 22 - 1
        image[block * 3 + index // 8] |= 1 << (index % 8)

    for number, mode, size, links, dtime, extents in (
        (2, stat.S_IFDIR, block, 2, 0, [(0, 1, 20)]),
        (3, stat.S_IFREG, 4, 1, 0, [(0, 1, 21)]),
        (4, stat.S_IFREG, block * 2 + 4, 0, 12, [(0, 1, 22), (2, 1, 24)]),
    ):
        start = 5 * block + (number - 1) * 128
        struct.pack_into("<H", image, start, mode)
        struct.pack_into("<I", image, start + 4, size)
        struct.pack_into("<I", image, start + 20, dtime)
        struct.pack_into("<H", image, start + 26, links)
        struct.pack_into("<I", image, start + 32, 0x80000)
        struct.pack_into("<HHHHI", image, start + 40, 0xF30A, len(extents), 4, 0, 0)
        for index, (logical, count, physical) in enumerate(extents):
            struct.pack_into("<IHHI", image, start + 52 + index * 12, logical, count, 0, physical)

    for offset, inode, length, kind, name in (
        (0, 2, 12, 2, b"."), (12, 2, 12, 2, b".."),
        (24, 3, 1000, 1, b"live.txt"), (40, 4, 16, 1, b"lost.txt"),
    ):
        start = 20 * block + offset
        struct.pack_into("<IHBB", image, start, inode, length, len(name), kind)
        image[start + 8:start + 8 + len(name)] = name
    image[21 * block:21 * block + 4] = b"live"
    image[22 * block:23 * block] = b"D" * block
    image[23 * block:24 * block] = b"X" * block
    image[24 * block:24 * block + 4] = b"tail"
    return image


@pytest.mark.parametrize("partition_lba", [0, 2048], ids=["volume", "mbr-disk"])
def test_ext4_recovers_a_deleted_file_with_a_sparse_region(tmp_path, partition_lba):
    volume = tmp_path / "ext4.img"
    data = ext4_image()
    partition_offset = partition_lba * 512
    if partition_lba:
        disk_header = bytearray(partition_offset)
        disk_header[450] = 0x83
        struct.pack_into("<II", disk_header, 454, partition_lba, len(data) // 512)
        disk_header[510:512] = b"\x55\xAA"
        data = disk_header + data
    volume.write_bytes(data)
    scanner = DiskScanner()
    rows = scanner.scan_drive(str(volume), ScanMode.DEEP, ["txt"])
    context = scanner.get_last_scan_context()
    if partition_lba:
        assert context["strategy"] == "partition_table_scan"
        context, = context["partitions"]
    assert context["strategy"] == "ext4_directory"
    assert [(item.metadata["filename"], item.metadata["deleted"]) for item in rows] == [
        ("live.txt", False), ("lost.txt", True),
    ]
    candidate = rows[1]
    assert candidate.offset == partition_offset + 22 * 1024
    recovered, = FileCarver(str(tmp_path / "out")).carve_multiple(str(volume), [candidate])
    assert recovered.success
    assert Path(recovered.recovered_path).read_bytes() == b"D" * 1024 + bytes(1024) + b"tail"
    assert volume.read_bytes() == data


def test_ext4_does_not_recover_reused_storage_as_deleted(tmp_path):
    volume = tmp_path / "ext4.img"
    for image in (ext4_image(allocated_deleted_block=True), ext4_image(reused_inode=True)):
        volume.write_bytes(image)
        rows = DiskScanner().scan_drive(str(volume), ScanMode.DEEP, ["txt"])
        assert [item.metadata["filename"] for item in rows] == ["live.txt"]


@pytest.mark.skipif(not os.environ.get("REVIVAX_MKFS_EXT4_TEST_IMAGE"), reason="native Linux mkfs.ext4 fixture")
def test_native_mkfs_ext4_image(tmp_path):
    path = os.environ["REVIVAX_MKFS_EXT4_TEST_IMAGE"]
    row, = DiskScanner().scan_drive(path, ScanMode.DEEP, ["txt"])
    assert row.metadata["original_path"] == "/sample.txt"
    assert row.metadata["filesystem"] == "ext4"
    recovered = FileCarver(str(tmp_path / "out")).carve_file(path, row)
    assert Path(recovered.recovered_path).read_bytes() == b"RevivaX ext4 fixture\n"
