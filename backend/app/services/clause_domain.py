"""Clause domain: which review team (Legal / Finance / Tax) a Clause belongs to.

The domain is a label shown next to the clause type on the review and
approval pages. It does not restrict who may validate a Clause.

Rules (keyword-based, on the clause text; Tax is checked before Finance):

1. ``Unclassified`` clauses are always ``Legal``.
2. A tax term (pajak, PPh, PPN, NPWP, bea meterai, ...) or finance term (harga,
   pembayaran, gaji/upah, tunjangan, invoice/tagihan, denda, deposit, bunga,
   termin, biaya, Rp amounts, ...) in the clause **heading** (first line)
   decides the domain.
3. Otherwise the body decides only when the topic is dense: at least
   :data:`MIN_BODY_HITS` hits and one hit per :data:`WORDS_PER_HIT` words. A
   long clause that mentions a payment in passing (definitions, force
   majeure, miscellaneous) stays ``Legal``.
4. Otherwise → ``Legal``.

The text after the contract-context marker (if any) is ignored, so the
domain reflects only the clause itself.
"""

from __future__ import annotations

import re

from app.models.enums import ClauseDomain, ClauseType

#: Literal prefix of ``analysis_engine.CONTEXT_MARKER`` (kept local to avoid an
#: import cycle); text after it is background, not part of the clause.
_CONTEXT_MARKER_PREFIX = "=== KONTEKS KONTRAK"

_TAX_RE = re.compile(
    r"\bpajak\b|\bperpajakan\b|\bpph\b|\bppn\b|\bppnbm\b|\bnpwp\b|\bpkp\b"
    r"|\bbea\s+m[ae]t[ae]rai\b|\bwithholding\s+tax\b|\bvat\b|\btax\b",
    re.IGNORECASE,
)

_FINANCE_RE = re.compile(
    r"\bharga\b|\bpembayaran\b|\bmembayar\b|\bdibayar(?:kan)?\b|\bbayar\b"
    r"|\bgaji\b|\bupah\b|\btunjangan\b|\bhonorarium\b|\bpesangon\b"
    r"|\binvoice\b|\btagihan\b|\bfaktur\b|\bkuitansi\b"
    r"|\bdenda\b|\bganti\s+rugi\b|\bdeposit\b|\buang\s+jaminan\b|\bjaminan\s+pelaksanaan\b"
    r"|\bbunga\b|\btermin\b|\bbiaya\b|\btarif\b|\buang\s+muka\b|\bdown\s+payment\b"
    r"|\brekening\b|\brupiah\b|\bidr\b|\brp\.?\s?\d",
    re.IGNORECASE,
)


#: A body (without a matching heading) needs at least this many hits ...
MIN_BODY_HITS = 2
#: ... and at least one hit per this many words, so a long clause that only
#: mentions a payment in passing (definitions, force majeure) stays Legal.
WORDS_PER_HIT = 40


def _clause_only(text: str | None) -> str:
    body = text or ""
    cut = body.find(_CONTEXT_MARKER_PREFIX)
    return body[:cut] if cut >= 0 else body


def _split_heading(body: str) -> tuple[str, str]:
    lines = body.strip().splitlines()
    if not lines:
        return "", ""
    return lines[0], "\n".join(lines[1:])


def _dense(pattern: re.Pattern[str], text: str) -> bool:
    hits = len(pattern.findall(text))
    words = max(len(text.split()), 1)
    return hits >= MIN_BODY_HITS and hits * WORDS_PER_HIT >= words


def classify_domain(text: str | None, clause_type: str | ClauseType | None) -> ClauseDomain:
    """Return the review domain for a Clause (see module docstring for the rules)."""
    if str(clause_type or "") == ClauseType.UNCLASSIFIED.value:
        return ClauseDomain.LEGAL
    heading, rest = _split_heading(_clause_only(text))
    # A heading term is decisive ("Pasal 3 - Gaji dan Tunjangan").
    if _TAX_RE.search(heading):
        return ClauseDomain.TAX
    if _FINANCE_RE.search(heading):
        return ClauseDomain.FINANCE
    # Otherwise the body must be about the topic, not mention it in passing.
    if _dense(_TAX_RE, rest):
        return ClauseDomain.TAX
    if _dense(_FINANCE_RE, rest):
        return ClauseDomain.FINANCE
    return ClauseDomain.LEGAL


def clause_domain_of(clause: object) -> str:
    """Stored domain of a Clause, or the computed one when not stored yet."""
    stored = getattr(clause, "domain", None)
    if stored:
        return str(stored)
    return classify_domain(
        getattr(clause, "text", None), getattr(clause, "clause_type", None)
    ).value


__all__ = ["classify_domain", "clause_domain_of"]
