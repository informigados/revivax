"""Conservative segmentation of nonzero data in known-free image clusters."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
import math

READ_LIMIT = 256 * 1024 * 1024
ADDRESS_LIMIT = 8 * 1024 * 1024 * 1024
FRAGMENT_LIMIT = 4096
BLOCK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class FreeFragment:
    offset: int
    size: int
    kind: str
    entropy: float


class FreeClusterWindow:
    """Expose only a contiguous run of eligible clusters already read."""

    def __init__(self, source_id, offset, data, cluster_size):
        self.source_id = source_id
        self.offset = offset
        self.size = offset + len(data)
        self._sector_size = cluster_size
        self.data = data

    def read_at(self, offset, length):
        if offset < self.offset or length <= 0:
            return b""
        start = offset - self.offset
        return self.data[start:start + length]


def _classify(data: bytes) -> tuple[str, float]:
    sample = data[:65536]
    frequencies = Counter(sample)
    entropy = -sum((count / len(sample)) * math.log2(count / len(sample))
                   for count in frequencies.values())
    encoding = "utf-16" if sample.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        trim_at = len(sample.rstrip(b'\0'))
        if encoding == "utf-16":
            trim_at += trim_at % 2
        decoded = sample[:trim_at].decode(encoding)
        if len(decoded) >= 24 and all(char.isprintable() or char in "\t\r\n" for char in decoded):
            return "text", round(entropy, 3)
    except UnicodeError:
        pass
    return "binary", round(entropy, 3)


def find_free_fragments(reader, *, cluster_size, sector_size, start, count, is_free, extents,
                        checkpoint, progress, visit=None) -> tuple[list[FreeFragment], str, int]:
    """Visit confirmed-free, unclaimed clusters and split at empty sectors."""
    if cluster_size < sector_size or cluster_size % sector_size:
        return [], "unavailable", 0

    claimed = []
    for first, end in sorted(extents):
        if claimed and first <= claimed[-1][1]:
            claimed[-1] = (claimed[-1][0], max(end, claimed[-1][1]))
        else:
            claimed.append((first, end))
    claimed_starts = [first for first, _ in claimed]
    scan_count = min(count, ADDRESS_LIMIT // cluster_size)
    max_clusters = max(1, BLOCK_SIZE // cluster_size)
    fragments = []
    read = 0
    index = 0
    unreadable = False
    empty = bytes(sector_size)

    def eligible(number):
        offset = start + number * cluster_size
        previous = bisect_right(claimed_starts, offset + cluster_size - 1) - 1
        return (previous < 0 or claimed[previous][1] <= offset) and is_free(number) is True

    while index < scan_count and read + cluster_size <= READ_LIMIT and len(fragments) < FRAGMENT_LIMIT:
        if not checkpoint():
            return fragments, "stopped", read
        block_start = index
        while index < scan_count and eligible(index):
            index += 1
            if index - block_start >= min(max_clusters, (READ_LIMIT - read) // cluster_size):
                break
        if index == block_start:
            stop = min(index + 1024, scan_count)
            while index < stop and not eligible(index):
                index += 1
            progress(index, scan_count)
            continue
        offset = start + block_start * cluster_size
        requested = (index - block_start) * cluster_size
        data = reader.read_at(offset, requested)
        read += requested
        if len(data) != requested:
            unreadable = True
            continue

        reconstructed = visit(FreeClusterWindow(reader.source_id, offset, data, cluster_size)) if visit else []
        reconstructed_index = 0

        segment = None
        for pos in range(0, requested + sector_size, sector_size):
            at = offset + pos
            while reconstructed_index < len(reconstructed) and reconstructed[reconstructed_index][1] <= at:
                reconstructed_index += 1
            covered = (
                reconstructed_index < len(reconstructed)
                and reconstructed[reconstructed_index][0] < at + sector_size
            )
            nonzero = pos < requested and not covered and data[pos:pos + sector_size] != empty
            if nonzero:
                if segment is None:
                    segment = pos
            elif segment is not None:
                kind, entropy = _classify(data[segment:pos])
                fragments.append(FreeFragment(offset + segment, pos - segment, kind, entropy))
                if len(fragments) >= FRAGMENT_LIMIT:
                    return fragments, "limited", read
                segment = None
        progress(index, scan_count)

    limited = index < count
    return fragments, "limited" if limited else "incomplete" if unreadable else "complete", read
