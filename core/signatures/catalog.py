"""Load the built-in catalog of binary signatures."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Iterable


@dataclass
class FileSignature:
    name: str
    extension: str
    mime_type: str
    signatures: list[bytes]
    footers: list[bytes] = field(default_factory=list)
    max_size: int = 100 * 1024 * 1024
    min_size: int = 0
    offset: int = 0
    require_header: bool = False
    container: str | None = None
    category: str = "other"
    alias_for: str | None = None
    metadata_family: str | None = None
    text: bool = False
    basenames: list[str] = field(default_factory=list)
    identify_header: bool = False


def _category_for_mime(mime_type):
    kind = mime_type.split("/", 1)[0]
    return {"text": "document", "image": "image", "audio": "audio", "video": "video"}.get(kind, "other")


@dataclass
class SignatureCatalog:
    signatures: list[FileSignature]
    identification: dict = field(default_factory=dict)
    identification_span: int = 0

    @classmethod
    def from_signatures(cls, signatures: Iterable[FileSignature]) -> SignatureCatalog:
        return cls(list(signatures))

    @classmethod
    def load_builtin(cls) -> SignatureCatalog:
        path = Path(__file__).with_name("builtin.json")
        records = json.loads(path.read_text(encoding="utf-8"))
        signatures = []
        for record in records:
            for key in ("signatures", "footers"):
                record[key] = [bytes.fromhex(value) for value in record.get(key, [])]
            signature = FileSignature(**record)
            if not 0 <= signature.min_size <= signature.max_size or signature.offset < 0:
                raise ValueError(f"Invalid signature bounds for {signature.extension}")
            if any(not pattern for pattern in signature.signatures + signature.footers):
                raise ValueError(f"Empty pattern for {signature.extension}")
            if not re.fullmatch(r"[a-z0-9]{1,16}", signature.extension):
                raise ValueError(f"Invalid catalog extension: {signature.extension}")
            signatures.append(signature)
        by_extension = {signature.extension: signature for signature in signatures}
        if len(by_extension) != len(signatures):
            raise ValueError("Duplicate catalog extensions")
        for signature in signatures:
            family = signature.alias_for or signature.container
            if family and (family not in by_extension or not by_extension[family].signatures):
                raise ValueError(f"Unrecognized signature family: {family}")
        snapshot = json.loads(path.with_name("pronom.json").read_text(encoding="utf-8"))
        by_offset = {}
        span = 0
        for item in snapshot["formats"]:
            extension = item["extension"]
            signature = by_extension.get(extension)
            if signature is None:
                signature = FileSignature(**item, signatures=[], category=_category_for_mime(item["mime_type"]))
                by_extension[extension] = signature
                signatures.append(signature)
            signature.identify_header = True
        for offset, literal, extensions in snapshot["rules"]:
            magic = bytes.fromhex(literal)
            span = max(span, offset + len(magic))
            rules = by_offset.setdefault(offset, {}).setdefault(magic[:2], [])
            rules.append((magic, tuple(by_extension[ext] for ext in extensions)))
        return cls(signatures, by_offset, span)

    def identify_file_header(self, header: bytes, preferred: str = "") -> FileSignature | None:
        """Use the strongest exact header and require a unique result or name match."""
        matches = {}
        longest = 0
        for offset, index in self.identification.items():
            for magic, choices in index.get(header[offset:offset + 2], ()):
                if len(magic) < longest or not header.startswith(magic, offset):
                    continue
                if len(magic) > longest:
                    longest = len(magic)
                    matches.clear()
                matches.update((item.extension, item) for item in choices)
        if preferred in matches:
            return matches[preferred]
        if len(matches) == 1:
            return next(iter(matches.values()))
        return None

    def all(self) -> list[FileSignature]:
        return list(self.signatures)

    def filter_extensions(self, extensions: Iterable[str] | None) -> list[FileSignature]:
        if not extensions:
            return self.all()
        wanted = {extension.lower().lstrip(".") for extension in extensions}
        wanted.update(
            signature.alias_for
            for signature in self.signatures
            if signature.extension in wanted and signature.alias_for
        )
        return [
            signature for signature in self.signatures
            if signature.extension in wanted or signature.alias_for in wanted
        ]

    def by_extension(self, extension: str) -> list[FileSignature]:
        normalized = (extension or "").lower().lstrip(".")
        return [signature for signature in self.signatures if signature.extension == normalized]
