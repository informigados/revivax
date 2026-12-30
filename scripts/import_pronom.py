"""Import fixed beginning-of-file identification rules from a DROID snapshot."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET


NAMESPACE = "{http://www.nationalarchives.gov.uk/pronom/SignatureFile}"
SEQUENCE = re.compile(r"(?:[0-9A-Fa-f]{2}){6,300}")
EXTENSION = re.compile(r"[a-z0-9]{1,16}")
RESERVED = re.compile(r"(?:con|aux|nul|prn|com[0-9]|lpt[0-9])")
ALLOWED_SEQUENCE_CHILDREN = {NAMESPACE + tag for tag in ("Sequence", "DefaultShift", "Shift")}


def _fixed_header(signature):
    if len(signature) != 1:
        return None
    sequence = signature[0]
    if sequence.tag != NAMESPACE + "ByteSequence" or sequence.get("Reference") != "BOFoffset" or len(sequence) != 1:
        return None
    subsequence = sequence[0]
    if (subsequence.tag != NAMESPACE + "SubSequence" or subsequence.get("MinFragLength", "0") != "0"
            or {child.tag for child in subsequence} - ALLOWED_SEQUENCE_CHILDREN):
        return None
    value = subsequence.findtext(NAMESPACE + "Sequence", default="")
    offset = subsequence.get("SubSeqMinOffset", "")
    if not SEQUENCE.fullmatch(value) or not offset.isascii() or not offset.isdecimal():
        return None
    if len(offset) > 5 or offset != subsequence.get("SubSeqMaxOffset") or int(offset) + len(value) // 2 > 65536:
        return None
    return int(offset), value.upper()


def import_snapshot(source: Path) -> dict:
    root = ET.parse(source).getroot()
    if root.tag != NAMESPACE + "FFSignatureFile":
        raise ValueError("Expected a PRONOM binary signature snapshot")
    patterns = {}
    for item in root.findall(f".//{NAMESPACE}InternalSignature"):
        if rule := _fixed_header(item):
            patterns[item.attrib["ID"]] = rule
    rules = defaultdict(set)
    formats = {}
    for item in root.findall(f".//{NAMESPACE}FileFormat"):
        extensions = {(entry.text or "").lower() for entry in item.findall(NAMESPACE + "Extension")}
        extensions = {ext for ext in extensions if EXTENSION.fullmatch(ext) and not RESERVED.fullmatch(ext)}
        matches = [patterns[ref.text] for ref in item.findall(NAMESPACE + "InternalSignatureID") if ref.text in patterns]
        if not matches or not extensions:
            continue
        for rule in matches:
            rules[rule].update(extensions)
        for extension in extensions:
            formats.setdefault(extension, {
                "extension": extension,
                "name": item.attrib["Name"],
                "mime_type": item.get("MIMEType") or "application/octet-stream",
            })
    return {
        "version": root.attrib["Version"],
        "source": "https://pronom.nationalarchives.gov.uk/signature-list",
        "attribution": "The National Archives (UK), PRONOM. Open Government Licence v3.0.",
        "licence": "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/",
        "formats": [formats[ext] for ext in sorted(formats)],
        "rules": [[offset, value, sorted(extensions)] for (offset, value), extensions in sorted(rules.items())],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(import_snapshot(args.snapshot), ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
