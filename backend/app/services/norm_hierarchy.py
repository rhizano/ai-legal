"""Norm hierarchy (lex superior) for conflicting retrieved regulations.

Pure logic, no ORM / network. Ranks ``JenisPeraturan`` values by authority
(lower int = higher authority) so that, when retrieved provisions conflict on
the same obligation, the higher-ranking regulation governs.

Tiers (highest first):
    1: UU, Perppu (co-highest)
    2: PP
    3: Perpres, Keppres (presidential level)
    4: Permen, POJK, PBI (ministerial / agency level)
    5: Perda (regional)

Limitation: the enum has a single ``Perda`` value, so Perda Provinsi vs
Kabupaten/Kota is NOT distinguished; all Perda share the lowest tier.

CAVEAT: this is lex superior (hierarchy) ONLY. It does NOT implement lex
specialis or lex posterior, and it does NOT decide jurisdictional applicability
(whether a given Perda even applies). The system remains advisory /
Human-in-the-Loop; results are not legal conclusions.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # typing only; avoids an import cycle
    from app.services.risk_classification import ProvisionReference

TIERS: dict[str, int] = {
    "UU": 1,
    "Perppu": 1,
    "PP": 2,
    "Perpres": 3,
    "Keppres": 3,
    "Permen": 4,
    "POJK": 4,
    "PBI": 4,
    "Perda": 5,
    # KUHPerdata is a statute (Staatsblad 1847 No. 23) at Undang-Undang level.
    "KUHPerdata": 1,
}

#: Rank of an unrecognised type: lowest authority so it never "wins".
UNKNOWN_RANK = 99

#: Explicit ordering injected into the judge prompts (Indonesian).
HIERARCHY_ORDERING_ID = (
    "UU/Perppu/KUHPerdata > PP > Perpres/Keppres > Permen/POJK/PBI > Perda"
)


def rank(jenis_peraturan: str) -> int:
    """Return the tier of a regulation type (lower = higher authority)."""
    if jenis_peraturan in TIERS:
        return TIERS[jenis_peraturan]
    from app.services.ingestion import resolve_jenis_label

    try:
        canonical = resolve_jenis_label(jenis_peraturan)
    except Exception:
        canonical = None
    if canonical is not None and canonical in TIERS:
        return TIERS[canonical]
    return UNKNOWN_RANK


def outranks(a: str, b: str) -> bool:
    """True when type ``a`` is strictly higher authority than type ``b``."""
    return rank(a) < rank(b)


def governing(refs: Iterable["ProvisionReference"]) -> "ProvisionReference | None":
    """Return the highest-authority reference (ties: first in input order)."""
    best = None
    best_rank = UNKNOWN_RANK + 1
    for ref in refs:
        r = rank(ref.jenis_peraturan)
        if r < best_rank:
            best, best_rank = ref, r
    return best
