"""Bounded, copy-only repairs of selected recovery outputs."""

import hashlib
import io
import json
import re
import struct
import zipfile
import zlib
from pathlib import Path
from xml.parsers import expat

from .formats import JPEGParser, MP4MOVParser, PDFParser, ZIPOpenXMLParser
from .formats.pdf import classic_index_matches, stream_index_matches
from .formats.zip_openxml import MAX_REPAIR_BYTES, ZIP_CENTRAL, ZIP_EOCD, ZIP_LOCAL, read_deflate_descriptor
from .io import BytesMediaReader
from .image_validation import image_decodes


MAX_ZIP_ENTRIES = 4096
OFFICE_PARTS = {
    "word/document.xml": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"),
    "xl/workbook.xml": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"),
    "ppt/presentation.xml": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"),
}
CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
PDF_OBJECT = re.compile(rb"(\d{1,7})[ \t]+(\d{1,5})[ \t]+obj\b[ \t]*\r?\n")
PDF_ENDOBJ = re.compile(rb"(?m)^endobj[ \t]*(?:\r?\n|\Z)")
PDF_STREAM = re.compile(rb"(?m)^stream\r?\n")
PDF_REFERENCE = re.compile(rb"(?<![\w.])(\d{1,7})\s+(\d{1,5})\s+R\b")
PDF_SPACE = re.compile(rb"(?:[\x00\t\n\f\r ]+|%[^\r\n]*(?:\r\n?|\n|$))*")
PDF_UNSUPPORTED = re.compile(rb"/(?:Encrypt|Prev|XRefStm|Linearized)\b|#[\da-fA-F]{2}")


def _office_declarations(data):
    if len(data) > 1024 * 1024:
        return {}
    overrides = {}
    depth = 0
    parser = expat.ParserCreate(namespace_separator=" ")

    def reject(*_args):
        raise ValueError("Unsupported XML declaration")

    def start(name, attrs):
        nonlocal depth
        if depth == 0 and name != f"{CONTENT_TYPES} Types":
            reject()
        if depth == 1 and name == f"{CONTENT_TYPES} Override":
            part = attrs["PartName"]
            if part in overrides:
                reject()
            overrides[part] = attrs["ContentType"]
        depth += 1

    def end(_name):
        nonlocal depth
        depth -= 1

    parser.StartDoctypeDeclHandler = reject
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, KeyError, ValueError):
        return {}
    return overrides


def _rebuild_zip(data, extension):
    cursor = 0
    directory = []
    names = set()
    declared_total = 0
    reader = BytesMediaReader(data)
    while data[cursor:cursor + 4] == ZIP_LOCAL:
        if len(directory) >= MAX_ZIP_ENTRIES or len(data) - cursor < 30:
            return None, extension
        version, flags, method, time, date, crc, packed, size, name_len, extra_len = (
            struct.unpack_from("<5H3I2H", data, cursor + 4)
        )
        name_start = cursor + 30
        payload = name_start + name_len + extra_len
        if flags & ~0x80E or method not in (0, 8) or version > 20 or not name_len or payload > len(data):
            return None, extension
        end = payload + packed
        if flags & 8:
            measured = read_deflate_descriptor(reader, payload, len(data), MAX_REPAIR_BYTES - declared_total) if method == 8 else None
            if not measured:
                return None, extension
            end, packed, size, crc = measured
        declared_total += size
        if end > len(data) or declared_total > MAX_REPAIR_BYTES:
            return None, extension
        raw_name = data[name_start:name_start + name_len]
        try:
            name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
        except UnicodeError:
            return None, extension
        if (name in names or "\x00" in name or "\\" in name or ":" in name
                or any(part in {"", ".", ".."} for part in name.removesuffix("/").split("/"))):
            return None, extension
        names.add(name)
        if not flags & 8:
            encoded = data[payload:end]
            if method == 8:
                try:
                    inflater = zlib.decompressobj(-15)
                    decoded = inflater.decompress(encoded, size + 1)
                except zlib.error:
                    return None, extension
                if not inflater.eof or inflater.unused_data:
                    return None, extension
            else:
                decoded = encoded
            if len(decoded) != size or zlib.crc32(decoded) != crc:
                return None, extension
        directory.append(ZIP_CENTRAL + struct.pack(
            "<6H3I5H2I", 20, version, flags, method, time, date, crc, packed, size,
            name_len, 0, 0, 0, 0, 16 if name.endswith("/") else 0, cursor,
        ) + raw_name)
        cursor = end

    tail = data[cursor:]
    if not directory or (tail and any(tail) and
                         not tail.startswith((ZIP_CENTRAL, ZIP_EOCD))):
        return None, extension
    entries = b"".join(directory)
    output = data[:cursor] + entries + ZIP_EOCD + struct.pack(
        "<4H2IH", 0, 0, len(directory), len(directory), len(entries), cursor, 0,
    )
    actual = ZIPOpenXMLParser().validate(BytesMediaReader(output), 0).details.get("extension")
    if not actual or (extension != "zip" and actual != extension):
        return None, extension
    office = [part for part in OFFICE_PARTS if part in names]
    if office:
        if len(office) != 1 or "[Content_Types].xml" not in names:
            return None, extension
        part = office[0]
        with zipfile.ZipFile(io.BytesIO(output)) as archive:
            if archive.getinfo("[Content_Types].xml").file_size > 1024 * 1024:
                return None, extension
            declarations = _office_declarations(archive.read("[Content_Types].xml"))
        if declarations.get("/" + part) != OFFICE_PARTS[part][1]:
            return None, extension
    return output, actual


def _skip_pdf_space(data, cursor):
    return PDF_SPACE.match(data, cursor).end()


def _rebuild_pdf(data):
    header = re.match(rb"%PDF-1\.[0-7]\r?\n", data)
    if not header:
        return None
    objects = {}
    roots = []
    references = set()
    body_end = header.end()
    cursor = _skip_pdf_space(data, body_end)
    while obj := PDF_OBJECT.match(data, cursor):
        number, generation = map(int, obj.groups())
        if not 0 < number <= 100_000 or generation >= 65535 or number in objects:
            return None
        first_end = PDF_ENDOBJ.search(data, obj.end())
        if not first_end:
            return None
        metadata = data[obj.end():first_end.start()]
        stream = PDF_STREAM.search(metadata)
        if stream:
            dictionary = metadata[:stream.start()]
            sizes = re.findall(rb"/Length\s+(\d{1,9})\b(?!\s+\d+\s+R\b)", dictionary)
            if len(sizes) != 1:
                return None
            stream_end = obj.end() + stream.end() + int(sizes[0])
            ending = re.compile(rb"(?:\r?\n)?endstream[ \t]*\r?\nendobj[ \t]*(?:\r?\n|\Z)")
            first_end = ending.match(data, stream_end)
            if not first_end:
                return None
            metadata = dictionary
        if PDF_UNSUPPORTED.search(metadata) or re.search(
            rb"/Type\s*/(?:ObjStm|XRef)\b|\b(?:obj|endstream)\b", metadata
        ):
            return None
        if re.search(rb"/Type\s*/Catalog\b", metadata):
            pages = re.search(rb"/Pages\s+(\d{1,7})\s+(\d{1,5})\s+R\b", metadata)
            if pages is None:
                return None
            roots.append((number, generation, int(pages[1])))
        references.update(tuple(map(int, match)) for match in PDF_REFERENCE.findall(metadata))
        objects[number] = (cursor, generation, bool(re.search(rb"/Type\s*/Pages\b", metadata)))
        body_end = first_end.end()
        cursor = _skip_pdf_space(data, body_end)
    tail = data[cursor:]
    if (len(roots) != 1 or not objects.get(roots[0][2], (None, None, False))[2]
            or any(n not in objects or objects[n][1] != g for n, g in references)
            or PDF_UNSUPPORTED.search(tail)
            or (tail and not tail.startswith((b"xref", b"trailer", b"startxref")))):
        return None
    prefix = data[:body_end].rstrip(b"\r\n") + b"\n"
    number, generation, _ = roots[0]
    digits = [b"xref\n0 1\n0000000000 65535 f \n"]
    for key, (position, gen, _) in sorted(objects.items()):
        digits.append(f"{key} 1\n{position:010d} {gen:05d} n \n".encode("ascii"))
    digits.append(
        f"trailer\n<< /Size {max(objects) + 1} /Root {number} {generation} R >>\n"
        f"startxref\n{len(prefix)}\n%%EOF\n".encode("ascii")
    )
    return prefix + b"".join(digits)


def _validation(parser, data):
    result = parser.validate(BytesMediaReader(data), 0, len(data))
    return {
        "parser": result.parser,
        "status": result.status,
        "structural_score": result.structural_score,
        "issues": result.issues,
    }, result


def repair_recovered_file(path: Path, extension: str):
    """Return an audit record when a new copy or a video diagnosis is produced."""
    parsers = {
        **dict.fromkeys(ZIPOpenXMLParser.extensions, ZIPOpenXMLParser),
        **dict.fromkeys(JPEGParser.extensions, JPEGParser),
        **dict.fromkeys(MP4MOVParser.extensions, MP4MOVParser),
        "pdf": PDFParser,
    }
    parser_type = parsers.get(extension)
    if parser_type is None:
        return None
    with path.open("rb") as handle:
        data = handle.read(MAX_REPAIR_BYTES + 1)
    if not data or len(data) > MAX_REPAIR_BYTES:
        return None
    parser = parser_type()
    before, result = _validation(parser, data)
    after = None
    output = None
    losses = []
    if parser_type is MP4MOVParser:
        if not (result.details.get("has_mdat") and not result.details.get("has_moov")):
            return None
        operation = "missing_video_index"
    elif parser_type is JPEGParser:
        end = result.size_estimate
        if not (result.status == "valid" and result.details.get("saw_scan") and end and end < len(data)):
            return None
        output = data[:end]
        if not image_decodes(output, "JPEG"):
            return None
        before["trailing_bytes"] = len(data) - end
        operation = "trim_after_jpeg_eoi"
        losses = ["bytes_after_eoi"]
    elif result.status != "partial":
        return None
    elif parser_type is ZIPOpenXMLParser:
        output, extension = _rebuild_zip(data, extension)
        operation = "rebuild_zip_directory"
        losses = ["central_directory_only_metadata"]
    else:
        if not result.found_footer and (classic_index_matches(data) or result.details.get("has_xref_stream")):
            output = data.rstrip(b"\x00 \t\r\n") + b"\n%%EOF\n"
            operation = "restore_pdf_eof"
        else:
            output = _rebuild_pdf(data)
            operation = "rebuild_pdf_xref"
            losses = ["trailer_only_metadata"]
        if output is not None and not (classic_index_matches(output) or stream_index_matches(output)):
            return None

    if output is not None:
        after, validation = _validation(parser, output)
        if validation.status != "valid":
            return None
        if parser_type is JPEGParser:
            after["trailing_bytes"] = 0
    elif parser_type is not MP4MOVParser:
        return None

    report_path = path.with_suffix(".repair.json")
    copy_path = path.with_name(f"{path.stem}_repaired.{extension}") if output is not None else None
    record = {
        "operation": operation,
        "original_path": str(path),
        "original_sha256": hashlib.sha256(data).hexdigest(),
        "repaired_path": str(copy_path) if copy_path else None,
        "repaired_sha256": hashlib.sha256(output).hexdigest() if output else None,
        "report_path": str(report_path),
        "possible_losses": losses,
        "validation_before": before,
        "validation_after": after,
    }
    created = []
    try:
        if copy_path:
            with copy_path.open("xb") as handle:
                created.append(copy_path)
                handle.write(output)
        with report_path.open("x", encoding="utf-8") as handle:
            created.append(report_path)
            json.dump(record, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
    except OSError:
        for artifact in reversed(created):
            artifact.unlink(missing_ok=True)
        raise
    return record
