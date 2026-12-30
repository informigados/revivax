"""Bounded structural reconstruction across aligned physical gaps."""

import io
import math
import struct
import zipfile
import zlib
from collections import Counter
from dataclasses import asdict, dataclass

from .formats.png import PNG_SIGNATURE
from .formats import JPEGParser, MP4MOVParser, PDFParser, ZIPOpenXMLParser
from .formats.pdf import classic_index_matches
from .image_validation import image_decodes
from .io import BytesMediaReader


MAX_PNG_BYTES = 8 * 1024 * 1024
MAX_PNG_PIXELS = 16_000_000
MAX_GAP_SECTORS = 128
MAX_CHUNKS = 4096
MAX_INSIDE_CHUNK_TRIALS = 32
MAX_ALIGNED_TRIALS = 16


@dataclass(frozen=True)
class Fragment:
    offset: int
    length: int
    entropy: float
    probable_type: str
    gap_bytes: int
    structural_score: float
    gap_occupied: bool = False

    def to_metadata(self):
        return asdict(self)


def _fragment(offset, data, gap, score, extension="png", occupied=False):
    sample = data[:4096]
    entropy = -sum((count / len(sample)) * math.log2(count / len(sample))
                   for count in Counter(sample).values())
    return Fragment(offset, len(data), round(entropy, 4), extension, gap, score, occupied)


def _rank(candidates):
    if not candidates:
        return None
    candidates.sort(key=lambda parts: parts[1].structural_score, reverse=True)
    if len(candidates) > 1 and candidates[0][1].structural_score == candidates[1][1].structural_score:
        return None
    return candidates[0], candidates[1:]


def _chunks(data, cursor):
    count = 0
    while cursor + 12 <= len(data) and count < MAX_CHUNKS:
        size, kind = struct.unpack_from(">I4s", data, cursor)
        end = cursor + 12 + size
        if end > len(data) or not kind.isalpha() or not kind[2:3].isupper():
            break
        crc, = struct.unpack_from(">I", data, end - 4)
        if zlib.crc32(memoryview(data)[cursor + 4:end - 4]) != crc:
            break
        yield kind, cursor, end
        if kind == b"IEND":
            break
        cursor = end
        count += 1


def _idat_parts(data, chunks):
    return [data[start + 8:end - 4] for kind, start, end in chunks if kind == b"IDAT"]


def _png_stream_complete(parts, limit):
    decompressor = zlib.decompressobj()
    try:
        for part in parts:
            decoded = decompressor.decompress(part, limit + 1)
            limit -= len(decoded)
            if limit < 0 or decompressor.unused_data or decompressor.unconsumed_tail:
                return None
    except zlib.error:
        return None
    return decompressor.eof


def _inside_idat_gaps(data, chunk_start, sector_size):
    """Find gaps within an incomplete IDAT using its original payload CRC."""
    if data[chunk_start + 4:chunk_start + 8] != b"IDAT":
        return
    payload_start = chunk_start + 8
    size, = struct.unpack_from(">I", data, chunk_start)
    payload_end = payload_start + size
    first_boundary = ((payload_start + sector_size - 1) // sector_size) * sector_size
    empty_sector = bytes(sector_size)
    view = memoryview(data)
    trials = 0
    for split in range(first_boundary, min(payload_end, len(data)), sector_size):
        if not data.startswith(empty_sector, split):
            continue
        if split > first_boundary and data.startswith(empty_sector, split - sector_size):
            continue
        crc_prefix = zlib.crc32(view[chunk_start + 4:split])
        for gap in range(sector_size, (MAX_GAP_SECTORS + 1) * sector_size, sector_size):
            if not data.startswith(empty_sector, split + gap - sector_size):
                break
            crc_position = payload_end + gap
            if crc_position + 4 > len(data) or trials >= MAX_INSIDE_CHUNK_TRIALS:
                return
            trials += 1
            expected, = struct.unpack_from(">I", data, crc_position)
            if zlib.crc32(view[split + gap:crc_position], crc_prefix) == expected:
                yield split, gap


def _verified_png_size(joined, limit):
    chunks = list(_chunks(joined, len(PNG_SIGNATURE)))
    if not chunks or chunks[-1][0] != b"IEND" or chunks[-1][2] - chunks[-1][1] != 12:
        return None
    kinds = [kind for kind, _, _ in chunks]
    if kinds.count(b"IHDR") != 1 or b"IDAT" not in kinds:
        return None
    start = kinds.index(b"IDAT")
    if kinds[start:start + kinds.count(b"IDAT")] != [b"IDAT"] * kinds.count(b"IDAT"):
        return None
    end = chunks[-1][2]
    if not _png_stream_complete(_idat_parts(joined, chunks), limit):
        return None
    if image_decodes(joined[:end], "PNG"):
        return end
    return None


def _png_continuations(data, split, sector):
    if split % sector:
        return
    stop = min(len(data), split + MAX_GAP_SECTORS * sector + 8)
    cursor = split
    occupied = False
    if data[split:split + 4] == b"PK\x03\x04":
        # A directory and per-entry CRCs establish the foreign ZIP boundary.
        parsed = _verified_end("zip", data[split:stop])
        if parsed:
            end = split + parsed.size_estimate
            cursor = ((end + sector - 1) // sector) * sector
            if any(data[end:cursor]):
                return
            occupied = True
    zero = bytes(sector)
    while cursor + 8 <= stop:
        if cursor > split and data[cursor + 4:cursor + 8] == b"IDAT":
            yield split, cursor - split, occupied
            return
        if not data.startswith(zero, cursor):
            return
        cursor += sector


def _png_candidate(data, offset, skips, sector, limit):
    last_end = 0
    regions = []
    for split, gap, _ in skips:
        regions.append((last_end, split))
        last_end = split + gap
    regions.append((last_end, len(data)))
    assembled = b"".join(data[start:end] for start, end in regions)
    length = _verified_png_size(assembled, limit)
    retained_prefix = sum(end - start for start, end in regions[:-1])
    if not length or length <= retained_prefix:
        return None
    regions[-1] = (last_end, last_end + length - retained_prefix)
    distance = sum(gap for _, gap, _ in skips)
    penalty = 0.05 * (len(skips) - 1) + 0.08 * sum(occupied for _, _, occupied in skips)
    score = round(0.9 - penalty - 0.2 * distance / (MAX_GAP_SECTORS * sector), 4)
    preceding = [(0, 0, False), *skips]
    return tuple(
        _fragment(offset + start, data[start:end], gap, score, occupied=occupied)
        for (start, end), (_, gap, occupied) in zip(regions, preceding)
    )


def reconstruct_png(reader, offset, sector_size):
    """Return the best supported hypothesis and its alternate extent evidence."""
    if sector_size <= 0 or offset % sector_size:
        return None
    # A split must occur inside the same compressed pixel stream. An occupied
    # gap is eligible only if it contains a separately verified ZIP archive.
    prefix_probe = reader.read_at(offset, min(MAX_PNG_BYTES, reader.size - offset))
    if not prefix_probe.startswith(PNG_SIGNATURE):
        return None
    chunks = list(_chunks(prefix_probe, len(PNG_SIGNATURE)))
    if not chunks or chunks[0] != (b"IHDR", 8, 33) or chunks[-1][0] == b"IEND":
        return None
    split = chunks[-1][2]
    width, height = struct.unpack_from(">II", prefix_probe, 16)
    if not width or not height or width * height > MAX_PNG_PIXELS:
        return None
    limit = width * height * 8 + height * 8
    prefix_parts = _idat_parts(prefix_probe, chunks)
    if _png_stream_complete(prefix_parts, limit) is not False:
        return None
    inside = [(start, gap, False) for start, gap in _inside_idat_gaps(prefix_probe, split, sector_size)]
    between = list(_png_continuations(prefix_probe, split, sector_size)) if prefix_parts else []
    hypotheses = [(choice,) for choice in inside + between]
    for first in between:
        resume = first[0] + first[1]
        continuation = list(_chunks(prefix_probe, resume))
        if continuation and continuation[-1][0] == b"IDAT":
            hypotheses.extend((first, second) for second in
                              _png_continuations(prefix_probe, continuation[-1][2], sector_size))

    candidates = []
    for skips in hypotheses:
        candidate = _png_candidate(prefix_probe, offset, skips, sector_size, limit)
        if candidate:
            candidates.append(candidate)
    return _rank(candidates)


def _box_ranges(data, start, end):
    cursor = start
    while cursor + 8 <= end:
        length, kind = struct.unpack_from(">I4s", data, cursor)
        if length < 8 or cursor + length > end:
            break
        yield kind, cursor + 8, cursor + length
        cursor += length


def _video_index_matches(data):
    boxes = list(_box_ranges(data, 0, len(data)))
    if not boxes or boxes[-1][2] != len(data):
        return False
    media = [(start, end) for kind, start, end in boxes if kind == b"mdat"]
    track_tables = [(start, end) for kind, start, end in boxes if kind == b"moov"]
    if len(track_tables) != 1 or not media:
        return False
    for box in (b"trak", b"mdia", b"minf", b"stbl"):
        track_tables = [
            (body, limit) for start, end in track_tables
            for kind, body, limit in _box_ranges(data, start, end) if kind == box
        ]
    found = 0
    for start, end in track_tables:
        for kind, body, limit in _box_ranges(data, start, end):
            if kind not in (b"stco", b"co64") or limit - body < 8:
                continue
            count, = struct.unpack_from(">I", data, body + 4)
            entry_format = ">I" if kind == b"stco" else ">Q"
            length = struct.calcsize(entry_format)
            if not count or count > 262_144 or limit - body - 8 != count * length:
                return False
            offsets = struct.iter_unpack(entry_format, memoryview(data)[body + 8:limit])
            if any(not any(start <= value < end for start, end in media) for value, in offsets):
                return False
            found += count
    return bool(found)


def _verified_end(extension, data):
    reader = BytesMediaReader(data)
    if extension == "zip":
        result = ZIPOpenXMLParser().validate(reader, 0, reader.size)
        if result.status != "valid":
            return None
        try:
            with zipfile.ZipFile(io.BytesIO(data[:result.size_estimate])) as archive:
                entries = archive.infolist()
                if (len(entries) > 4096 or sum(item.file_size for item in entries) > 64 * 1024 * 1024
                        or any(item.flag_bits & 1 for item in entries) or archive.testzip() is not None):
                    return None
        except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, zlib.error):
            return None
    elif extension == "pdf":
        result = PDFParser().validate(reader, 0, reader.size)
        if result.status != "valid" or not classic_index_matches(data[:result.size_estimate]):
            return None
    elif extension in ("jpg", "jpeg"):
        result = JPEGParser().validate(reader, 0, reader.size)
        if (result.status != "valid" or not result.details.get("saw_scan")
                or not image_decodes(data[:result.size_estimate], "JPEG")):
            return None
    else:
        result = MP4MOVParser().validate(reader, 0, reader.size)
        if result.status != "valid" or not _video_index_matches(data[:result.size_estimate]):
            return None
    return result


def reconstruct_aligned(reader, offset, sector_size, extension, limit):
    """Test sector gaps against container offsets, markers and payload verification."""
    if limit <= sector_size or sector_size <= 0 or offset % sector_size:
        return None
    probe = reader.read_at(offset, min(MAX_PNG_BYTES, limit))
    zero = bytes(sector_size)
    candidates = []
    validations = {}
    trials = 0
    split = sector_size
    while split + sector_size <= len(probe) and trials < MAX_ALIGNED_TRIALS:
        if not probe.startswith(zero, split):
            split += sector_size
            continue
        resume = split + sector_size
        while probe.startswith(zero, resume):
            resume += sector_size
        gap = resume - split
        # JPEG gets a candidate only when the second extent starts at a marker.
        if (resume < len(probe) and gap <= MAX_GAP_SECTORS * sector_size
                and (extension not in ("jpg", "jpeg") or probe[resume:resume + 1] == b"\xff")):
            trials += 1
            validation = _verified_end(extension, probe[:split] + probe[resume:])
            if validation and validation.size_estimate > split:
                if not candidates and _verified_end(extension, probe):
                    return None
                confidence = 0.72 if extension in ("jpg", "jpeg") else 0.88
                score = round(confidence - 0.2 * gap / (MAX_GAP_SECTORS * sector_size), 4)
                physical_end = validation.size_estimate + gap
                parts = (
                    _fragment(offset, probe[:split], 0, score, extension),
                    _fragment(offset + resume, probe[resume:physical_end], gap, score, extension),
                )
                candidates.append(parts)
                validations[parts] = validation
        split = resume + sector_size
    ranked = _rank(candidates)
    if ranked:
        best, alternatives = ranked
        return best, alternatives, validations[best]
