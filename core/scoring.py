"""
Recoverability scoring for RevivaX candidates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class RecoverabilityScore:
    """Explainable score from 0 to 100."""

    total: int
    score_class: str
    reasons: List[str] = field(default_factory=list)
    penalties: List[str] = field(default_factory=list)
    components: Dict[str, int] = field(default_factory=dict)

    def to_confidence(self) -> float:
        return max(0.0, min(1.0, self.total / 100.0))

    def to_metadata(self) -> Dict:
        return {
            "score": self.total,
            "class": self.score_class,
            "reasons": list(self.reasons),
            "penalties": list(self.penalties),
            "components": dict(self.components),
        }


def classify_score(total: int) -> str:
    if total >= 90:
        return "excellent"
    if total >= 75:
        return "high"
    if total >= 55:
        return "medium"
    if total >= 35:
        return "low"
    return "unlikely"


def score_from_validation(
    *,
    validation: Optional[object],
    has_filesystem_metadata: bool,
    has_complete_extents: bool,
    is_fragmented: bool,
    has_generic_size: bool = False,
    cluster_free_ratio: Optional[float] = None,
    has_sparse_extents: bool = False,
    is_compressed: bool = False,
    is_encrypted: bool = False,
) -> RecoverabilityScore:
    """Build the first explainable recoverability score from available evidence."""

    total = 0
    components: Dict[str, int] = {}
    reasons: List[str] = []
    penalties: List[str] = []

    found_header = bool(getattr(validation, "found_header", False))
    found_footer = bool(getattr(validation, "found_footer", False))
    structural_score = float(getattr(validation, "structural_score", 0.0) or 0.0)
    status = getattr(validation, "status", "unknown") if validation is not None else "unknown"

    if found_header:
        components["header"] = 15
        total += 15
        reasons.append("Header valido identificado")
    else:
        components["header"] = 0
        penalties.append("Header nao confirmado")

    if found_footer:
        components["footer"] = 15
        total += 15
        reasons.append("Fim estrutural do arquivo encontrado")
    else:
        components["footer"] = 0
        penalties.append("Footer/fim estrutural ausente")

    parser_points = int(round(max(0.0, min(1.0, structural_score)) * 20))
    components["parser"] = parser_points
    total += parser_points
    if parser_points >= 16:
        reasons.append("Parser validou a estrutura interna")
    elif parser_points:
        reasons.append("Parser encontrou estrutura parcial")

    if status == "valid":
        components["size"] = 10
        total += 10
        reasons.append("Tamanho coerente com a estrutura do formato")
    elif status == "partial":
        components["size"] = 5
        total += 5
        penalties.append("Arquivo parece parcial")
    else:
        components["size"] = 0

    if has_filesystem_metadata:
        components["filesystem_metadata"] = 15
        total += 15
        reasons.append("Metadados do sistema de arquivos disponiveis")
    else:
        components["filesystem_metadata"] = 0

    if has_complete_extents:
        components["extents"] = 15
        total += 15
        reasons.append("Extents/data runs completos disponiveis")
    else:
        components["extents"] = 4
        total += 4
        penalties.append("Extents nao confirmados por metadados")

    if is_fragmented:
        components["fragmentation"] = 4
        total += 4
        penalties.append("Arquivo fragmentado")
    else:
        components["fragmentation"] = 10
        total += 10
        reasons.append("Arquivo aparenta ser contiguo")

    if cluster_free_ratio is not None:
        ratio = max(0.0, min(1.0, float(cluster_free_ratio)))
        if ratio >= 0.95:
            components["cluster_bitmap"] = 10
            total += 10
            reasons.append("Clusters ainda aparecem livres no bitmap")
        elif ratio >= 0.50:
            components["cluster_bitmap"] = 4
            total += 4
            penalties.append("Parte dos clusters ja parece reutilizada")
        else:
            components["cluster_bitmap"] = -10
            total -= 10
            penalties.append("Maioria dos clusters parece reutilizada")
    else:
        components["cluster_bitmap"] = 0

    if has_sparse_extents:
        components["sparse"] = components.get("sparse", 0)
        reasons.append("Stream possui regioes sparse reconstruiveis como zeros")

    if is_compressed:
        total -= 8
        penalties.append("Stream NTFS compactado exige reconstrução/descompressão especializada")

    if is_encrypted:
        total -= 20
        penalties.append("Stream NTFS criptografado tem baixa recuperabilidade sem chaves")

    if has_generic_size:
        total -= 8
        penalties.append("Tamanho depende de fallback generico")

    total = max(0, min(100, total))
    return RecoverabilityScore(
        total=total,
        score_class=classify_score(total),
        reasons=reasons,
        penalties=penalties,
        components=components,
    )
