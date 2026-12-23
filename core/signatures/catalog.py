"""
Signature catalog abstraction.

The built-in signature data is still defined in ``core.scanner`` during this
foundation phase. This wrapper gives the scanner and UI a single catalog API
before the data is moved to a versioned JSON catalog.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional


@dataclass
class SignatureCatalog:
    signatures: List[object]

    @classmethod
    def from_signatures(cls, signatures: Iterable[object]) -> "SignatureCatalog":
        return cls(list(signatures))

    def all(self) -> List[object]:
        return list(self.signatures)

    def filter_extensions(self, extensions: Optional[Iterable[str]]) -> List[object]:
        if not extensions:
            return self.all()
        wanted = {extension.lower().lstrip(".") for extension in extensions}
        return [
            signature
            for signature in self.signatures
            if getattr(signature, "extension", "").lower() in wanted
        ]

    def by_extension(self, extension: str) -> List[object]:
        normalized = (extension or "").lower().lstrip(".")
        return [
            signature
            for signature in self.signatures
            if getattr(signature, "extension", "").lower() == normalized
        ]
