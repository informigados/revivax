"""
Common recovery candidate models.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass(frozen=True)
class Extent:
    """A contiguous byte range in the source media."""

    offset: int
    length: int
    lcn: Optional[int] = None
    sparse: bool = False


@dataclass
class RecoveryCandidate:
    """Internal evidence model before conversion to legacy ScanResult."""

    source_id: str
    offset: int
    size: Optional[int]
    filesystem: Optional[str]
    file_type: str
    extension: str
    discovery_method: str
    signature_matched: str
    extents: List[Extent] = field(default_factory=list)
    metadata: Dict = field(default_factory=dict)
    validation: Optional[object] = None
    score: Optional[object] = None

    def metadata_with_analysis(self) -> Dict:
        metadata = dict(self.metadata)
        if self.validation is not None and hasattr(self.validation, "to_metadata"):
            metadata["format_validation"] = self.validation.to_metadata()
        if self.score is not None and hasattr(self.score, "to_metadata"):
            metadata["recoverability"] = self.score.to_metadata()
        if self.extents:
            metadata["extents"] = [
                {
                    "offset": extent.offset,
                    "length": extent.length,
                    "lcn": extent.lcn,
                    "sparse": extent.sparse,
                }
                for extent in self.extents
            ]
        metadata.setdefault("discovery_method", self.discovery_method)
        return metadata
