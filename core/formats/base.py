"""
Base contracts for real file-format parsers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class FormatValidation:
    status: str
    parser: str
    structural_score: float
    size_estimate: Optional[int]
    found_header: bool
    found_footer: bool
    details: Dict = field(default_factory=dict)
    issues: List[str] = field(default_factory=list)

    def to_metadata(self) -> Dict:
        return {
            "status": self.status,
            "parser": self.parser,
            "structural_score": self.structural_score,
            "size_estimate": self.size_estimate,
            "found_header": self.found_header,
            "found_footer": self.found_footer,
            "details": dict(self.details),
            "issues": list(self.issues),
        }


class FormatParser:
    """Minimal parser interface for format-specific validation."""

    name = "generic"
    extensions: tuple[str, ...] = ()

    def match_header(self, data: bytes, offset: int = 0) -> bool:
        raise NotImplementedError

    def estimate_size(self, reader, offset: int) -> Optional[int]:
        raise NotImplementedError

    def validate(self, reader, offset: int, size: Optional[int] = None) -> FormatValidation:
        raise NotImplementedError
