"""
PDF parser with conservative EOF/startxref validation.
"""

from __future__ import annotations

import re
import zlib
from typing import Optional

from .base import FormatParser, FormatValidation


PDF_HEADER = b"%PDF-"
PDF_EOF = b"%%EOF"
PDF_XREF_END = re.compile(rb"(?m)^startxref[ \t]*\r?\n(\d{1,12})[ \t]*\r?\n(?:%%EOF)?[\x00\t\n\f\r ]*\Z")
PDF_XREF_SECTION = re.compile(rb"(\d{1,7})[ \t]+(\d{1,7})[ \t]*\r?\n")
PDF_XREF_ENTRY = re.compile(rb"(\d{10}) (\d{5}) ([fn]) ?\r?\n")
PDF_INDIRECT_OBJECT = re.compile(rb"(\d{1,7})[ \t]+(\d{1,5})[ \t]+obj\b")


def classic_index_matches(data: bytes) -> bool:
    """Check every active entry and the trailer root against plain PDF objects."""
    marker = PDF_XREF_END.search(data)
    if not marker:
        return False
    cursor = int(marker[1])
    xref_start = cursor
    if not 0 < cursor < marker.start() or not data.startswith((b"xref\n", b"xref\r\n"), cursor):
        return False
    cursor = data.index(b"\n", cursor) + 1
    present = {}
    numbers = set()
    while subsection := PDF_XREF_SECTION.match(data, cursor):
        first, count = map(int, subsection.groups())
        if first + count > 100_001 or not count:
            return False
        cursor = subsection.end()
        for number in range(first, first + count):
            entry = PDF_XREF_ENTRY.match(data, cursor)
            if not entry or number in numbers or entry.end() > marker.start():
                return False
            numbers.add(number)
            cursor = entry.end()
            if entry[3] == b"n":
                position, generation = int(entry[1]), int(entry[2])
                obj = PDF_INDIRECT_OBJECT.match(data, position)
                if not 0 < position < xref_start or not obj or tuple(map(int, obj.groups())) != (number, generation):
                    return False
                present[number] = (generation, obj.end())
    trailer = data[cursor:marker.start()]
    if not re.fullmatch(rb"trailer\s*<<.*>>\s*", trailer, re.DOTALL) or re.search(
        rb"/(?:Encrypt|Prev|XRefStm)\b|#[\da-fA-F]{2}", trailer
    ):
        return False
    root = re.search(rb"/Root\s+(\d{1,7})\s+(\d{1,5})\s+R\b", trailer)
    size = re.search(rb"/Size\s+(\d{1,7})\b", trailer)
    if not root or not size or not numbers or int(size[1]) <= max(numbers):
        return False
    root_number, root_generation = map(int, root.groups())
    if root_number not in present or present[root_number][0] != root_generation:
        return False
    body = data[present[root_number][1]:xref_start].split(b"endobj", 1)[0]
    return bool(re.search(rb"/Type\s*/Catalog\b", body))


def stream_index_matches(data: bytes) -> bool:
    """Validate a self-contained PDF xref stream with direct object entries."""
    marker = PDF_XREF_END.search(data)
    if not marker:
        return False
    position = int(marker[1])
    if not 0 < position < marker.start():
        return False
    owner = PDF_INDIRECT_OBJECT.match(data, position)
    if not owner:
        return False
    anchor = re.match(rb"\s*<<(.*?)>>\s*stream(?:\r?\n)", data[owner.end():owner.end() + 8192], re.DOTALL)
    if not anchor:
        return False
    dictionary = anchor[1]
    if (not re.search(rb"/Type\s*/XRef\b", dictionary)
            or re.search(rb"/(?:Prev|Encrypt|XRefStm|DecodeParms)\b|#[0-9a-fA-F]{2}", dictionary)):
        return False
    widths = re.search(rb"/W\s*\[\s*([0-8])\s+([0-8])\s+([0-8])\s*\]", dictionary)
    size = re.search(rb"/Size\s+(\d{1,6})\b", dictionary)
    length = re.search(rb"/Length\s+(\d{1,8})\b(?!\s+\d+\s+R\b)", dictionary)
    root = re.search(rb"/Root\s+(\d{1,7})\s+(\d{1,5})\s+R\b", dictionary)
    if not widths or not size or not length or not root:
        return False
    kind_size, offset_size, gen_size = map(int, widths.groups())
    stride = kind_size + offset_size + gen_size
    size = int(size[1])
    if not stride or not 1 <= size <= 100_000:
        return False
    ranges = re.search(rb"/Index\s*\[([\d\s]+)\]", dictionary)
    if b"/Index" in dictionary and not ranges:
        return False
    indices = ranges[1].split() if ranges else [b"0", str(size).encode()]
    if not indices or len(indices) % 2 or any(len(value) > 6 for value in indices):
        return False
    starts = list(zip(map(int, indices[0::2]), map(int, indices[1::2])))
    previous_end = 0
    for first, count in starts:
        if not count or first < previous_end or first + count > size:
            return False
        previous_end = first + count
    decoded_size = sum(count for _, count in starts) * stride
    start = owner.end() + anchor.end()
    end = start + int(length[1])
    if end > marker.start() or not re.fullmatch(
        rb"(?:\r?\n)?endstream\s+endobj\s*", data[end:marker.start()],
    ):
        return False
    content = data[start:end]
    if re.search(rb"/Filter\b", dictionary):
        if not re.search(rb"/Filter\s*/FlateDecode\b", dictionary):
            return False
        try:
            inflater = zlib.decompressobj()
            content = inflater.decompress(content, decoded_size + 1)
        except zlib.error:
            return False
        if not inflater.eof or inflater.unused_data:
            return False
    if len(content) != decoded_size:
        return False
    owner_ref = tuple(map(int, owner.groups()))
    root_ref = tuple(map(int, root.groups()))
    found_root = found_owner = False
    cursor = 0
    for first, count in starts:
        for obj_id in range(first, first + count):
            kind = int.from_bytes(content[cursor:cursor + kind_size], "big") if kind_size else 1
            at = int.from_bytes(content[cursor + kind_size:cursor + kind_size + offset_size], "big")
            generation = int.from_bytes(content[cursor + kind_size + offset_size:cursor + stride], "big")
            cursor += stride
            if kind == 0:
                continue
            if kind != 1 or not 0 < at <= position:
                return False
            match = PDF_INDIRECT_OBJECT.match(data, at)
            ref = obj_id, generation
            if not match or tuple(map(int, match.groups())) != ref:
                return False
            found_owner |= ref == owner_ref and at == position
            if ref == root_ref and at < position:
                terminator = data.find(b"endobj", match.end(), min(position, match.end() + 8192))
                found_root = terminator > 0 and bool(re.search(rb"/Type\s*/Catalog\b", data[match.end():terminator]))
    return found_root and found_owner


class PDFParser(FormatParser):
    name = "pdf"
    extensions = ("pdf",)

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        return data[offset:offset + len(PDF_HEADER)] == PDF_HEADER

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        validation = self.validate(reader, offset)
        return validation.size_estimate

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        issues = []
        header = reader.read_at(offset, 16)
        found_header = self.match_header(header)
        if not found_header:
            return FormatValidation(
                status="corrupt",
                parser=self.name,
                structural_score=0.0,
                size_estimate=None,
                found_header=False,
                found_footer=False,
                issues=["PDF header not found"],
            )

        max_end = min(reader.size, offset + size) if size and size > 0 else reader.size
        scan_size = max(max_end - offset, 0)
        data = reader.read_at(offset, scan_size)
        eof_pos = data.rfind(PDF_EOF)
        found_footer = eof_pos >= 0
        version_match = re.match(rb"%PDF-(\d\.\d)", data[:16])
        version = version_match.group(1).decode("ascii") if version_match else None
        object_count = len(re.findall(rb"\n?\d+\s+\d+\s+obj\b", data))
        has_xref = b"\nxref" in data or data.startswith(b"xref")
        has_trailer = b"trailer" in data
        has_startxref = b"startxref" in data
        has_stream_index = (
            not has_xref and has_startxref and stream_index_matches(data[:eof_pos + len(PDF_EOF)] if found_footer else data)
        )
        has_xref = has_xref or has_stream_index
        has_trailer = has_trailer or has_stream_index

        if not version:
            issues.append("PDF version not parsed")
        if not found_footer:
            issues.append("%%EOF not found")
        if not has_startxref:
            issues.append("startxref not found")
        if not has_xref:
            issues.append("xref table not found")
        if not has_trailer:
            issues.append("trailer not found")

        score = 0.25
        if version:
            score += 0.15
        if object_count:
            score += min(0.2, object_count * 0.05)
        if has_xref:
            score += 0.15
        if has_trailer:
            score += 0.1
        if has_startxref:
            score += 0.1
        if found_footer:
            score += 0.15
        structural_score = min(1.0, score)

        if found_footer and has_startxref and (has_xref or object_count):
            status = "valid" if not issues else "partial"
        elif object_count or has_startxref:
            status = "partial"
        else:
            status = "corrupt"

        return FormatValidation(
            status=status,
            parser=self.name,
            structural_score=structural_score,
            size_estimate=(eof_pos + len(PDF_EOF)) if found_footer else None,
            found_header=found_header,
            found_footer=found_footer,
            details={
                "version": version,
                "object_count": object_count,
                "has_xref": has_xref,
                "has_xref_stream": has_stream_index,
                "has_trailer": has_trailer,
                "has_startxref": has_startxref,
            },
            issues=issues,
        )
