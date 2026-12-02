"""Citation / Grounding Guardrails — ``enforceCitations`` (Task 16.2).

Implements the *grounding guardrail* half of the **Risk Classification &
Citation/Grounding Guardrails** component (design.md §8). Where Task 16.1
(:mod:`app.services.risk_classification`) decides the single Risk_Classification
and carries the conflicting provision *as judged*, this module is the
anti-hallucination gate: it resolves every candidate legal reference on a Finding
against records that **genuinely exist** in the Knowledge_Base, builds exact
Citations only for references that resolve, and suppresses (never fabricates)
the rest.

Interface (design.md §8)
------------------------
``enforce_citations(finding) -> {finding|suppressed, auditEntry}`` —
:func:`enforce_citations` takes a :class:`FindingDraft` (the provisional Finding
produced by the Analysis_Engine + risk classification) and returns a
:class:`CitationEnforcementResult` carrying the enforced citations, the kept /
suppressed references, and the ``no_legal_basis`` verdict. Any suppressed
reference is also recorded to the append-only Audit_Log (Kebutuhan 14.4).

Requirements covered (Task 16.2)
--------------------------------
- **Kebutuhan 14.1** — a Citation attached to a grounded Finding carries jenis
  peraturan + nomor + tahun + Pasal, plus Ayat *when the grounding text states
  it*. :class:`EnforcedCitation` carries exactly those fields; ``ayat`` is only
  set when the candidate reference supplied it.
- **Kebutuhan 14.2** — when no relevant regulation was found for the Clause, the
  result states "tidak ditemukan dasar hukum" (``no_legal_basis=True``) and
  attaches **no** Citation.
- **Kebutuhan 14.3** — every Citation is restricted to a Regulation_Document or
  Legal_Article that exists in the Knowledge_Base, matched by jenis + nomor +
  tahun + Pasal (+ Ayat when cited). Resolution is delegated to the injected
  :class:`KnowledgeBaseResolver`.
- **Kebutuhan 14.4** — a candidate reference that does not resolve to a
  Knowledge_Base record is **suppressed** (no Citation) and the suppression plus
  the unresolved reference is recorded to the Audit_Log.
- **Kebutuhan 14.5** — a reference that resolves to a record whose Status is
  ``Diubah`` or ``Dicabut`` keeps its Finding/Citation but the Citation is
  **flagged** with that Status (``status_flag``).
- **Kebutuhan 2.5** — a ``Dicabut`` (revoked) Regulation_Document is *excluded
  from new analysis*: such a record does not count as a valid grounding for a
  newly-started analysis, so its reference is suppressed exactly like an
  unresolved one (and audited). The resolver reports revoked matches so this
  layer can apply the rule.
- **Kebutuhan 23.4 / 23.5** — grounding is restricted to the Indonesian
  jurisdiction. A candidate reference whose jurisdiction is not Indonesian is
  never grounded: it is suppressed (and audited) rather than cited, and a Finding
  left with no Indonesian grounding states no legal basis — it is never grounded
  to a non-Indonesian source.

Scope (Task 16.2 only)
----------------------
This module is the citation guardrail only. It does not retrieve, rerank, or
classify (Tasks 15/16.1), and it does not persist Finding/Citation rows — it
returns the enforced citation shapes (and audit entries) that the Analysis_Engine
/ persistence layer writes. Keeping it a pure function over an injected resolver
+ audit sink mirrors the seam pattern used across the services
(:mod:`app.services.pattern_matching`, :mod:`app.services.risk_classification`)
so the whole guardrail runs offline in tests.

Why the resolver is an injected seam
------------------------------------
Resolving a reference to a concrete Regulation_Document / Legal_Article needs a
PostgreSQL query over the Knowledge_Base. To keep the guardrail logic
(exact-field citation, suppression, status flagging, revoked exclusion,
jurisdiction restriction) unit-testable without a live database, resolution is
hidden behind the :class:`KnowledgeBaseResolver` protocol. The production
implementation (:class:`SqlAlchemyKnowledgeBaseResolver`) runs the real query;
tests inject a fake returning controlled resolutions.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.models.enums import (
    CitationSourceType,
    CitationStatusFlag,
    RegulationStatus,
)
from app.models.legal_article import LegalArticle
from app.models.regulation_document import RegulationDocument
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.risk_classification import ProvisionReference

#: The only jurisdiction the Analysis_Engine grounds on (Kebutuhan 23.4). A
#: candidate reference must be Indonesian to be eligible for a Citation; anything
#: else is suppressed rather than grounded (Kebutuhan 23.5).
INDONESIA_JURISDICTION = "ID"

#: Human-readable statement attached when a Finding has no valid Indonesian
#: grounding (Kebutuhan 14.2, 23.5). Mirrors the no-legal-basis wording used by
#: risk classification so the review surface is consistent.
NO_LEGAL_BASIS_NOTE = "tidak ditemukan dasar hukum terkait"

#: Audit event recorded when a candidate reference is suppressed (Kebutuhan
#: 14.4). The entry carries the unresolved/ineligible reference and the reason.
CITATION_SUPPRESSED_EVENT = "citation.suppressed"

#: Component recorded as the Audit_Log actor for guardrail-originated entries.
_ACTOR_COMPONENT = "Citation_Grounding_Guardrails"


# ---------------------------------------------------------------------------
# Reasons a candidate reference is suppressed (audited; Kebutuhan 14.4, 2.5, 23.5)
# ---------------------------------------------------------------------------


class SuppressionReason:
    """Canonical, content-free reasons a candidate reference was suppressed.

    Recorded in the Audit_Log (``new_value.reason``) so a suppression is
    traceable without leaking Clause/contract content. Kept as plain string
    constants (not an enum) so the audit payload is directly JSON-serialisable
    and stable across the audit trail.
    """

    #: The reference does not resolve to any Knowledge_Base record (Kebutuhan 14.4).
    UNRESOLVED = "unresolved_reference"
    #: The reference resolves to a Dicabut (revoked) record, which is excluded
    #: from new analysis (Kebutuhan 2.5).
    REVOKED = "revoked_record_excluded_from_new_analysis"
    #: The reference is outside the Indonesian jurisdiction (Kebutuhan 23.5).
    NON_INDONESIAN_JURISDICTION = "non_indonesian_jurisdiction"


# ---------------------------------------------------------------------------
# Resolver seam (Knowledge_Base lookup — Kebutuhan 14.3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResolvedRecord:
    """A Knowledge_Base record a candidate reference resolved to (Kebutuhan 14.3).

    Returned by :class:`KnowledgeBaseResolver` when a reference matches a record
    that genuinely exists in the Knowledge_Base. Carries just what the guardrail
    needs to build/flag the Citation:

    - ``source_record_type`` — which table the record lives in (Regulation_Document
      or Legal_Article), for ``Citation.source_record_type``.
    - ``source_record_id`` — the matched record's id, for
      ``Citation.source_record_id``.
    - ``status`` — the record's Status (``Aktif``/``Diubah``/``Dicabut``) when it
      has one, else ``None`` (e.g. an article without a status). Drives the
      Diubah/Dicabut flagging (Kebutuhan 14.5) and the revoked exclusion
      (Kebutuhan 2.5).
    - ``jurisdiction`` — the record's jurisdiction; must be Indonesian to be
      grounded (Kebutuhan 23.4). Defaults to :data:`INDONESIA_JURISDICTION`
      because the Knowledge_Base stores Indonesian law.
    """

    source_record_type: CitationSourceType
    source_record_id: uuid.UUID
    status: RegulationStatus | None = None
    jurisdiction: str = INDONESIA_JURISDICTION


@runtime_checkable
class KnowledgeBaseResolver(Protocol):
    """Resolves a candidate legal reference to a Knowledge_Base record (14.3).

    Abstracts the PostgreSQL lookup over Regulation_Document / Legal_Article so
    the guardrail logic is unit-testable without a live database. Returns the
    :class:`ResolvedRecord` for a reference that matches an existing record, or
    ``None`` when no record matches (an unresolved — potentially hallucinated —
    reference, Kebutuhan 14.4). Matching is by the exact citation fields: jenis
    peraturan + nomor + tahun + Pasal, plus Ayat when the reference cites it
    (Kebutuhan 14.3).
    """

    def resolve(self, reference: ProvisionReference) -> ResolvedRecord | None:
        """Return the matching Knowledge_Base record, or ``None`` if none exists."""
        ...


class SqlAlchemyKnowledgeBaseResolver:
    """Default :class:`KnowledgeBaseResolver` over the request ``Session``.

    Resolves a :class:`ProvisionReference` against the Knowledge_Base by the
    exact citation fields (Kebutuhan 14.3): a Regulation_Document is matched on
    ``jenis_peraturan`` + ``nomor`` + ``tahun`` + ``pasal`` and, when the
    reference cites an Ayat, ``ayat``. Regulation_Document is tried first (the
    primary grounding source for Citations — Kebutuhan 4.7 notes Approved_Document
    is never a Citation); a Legal_Article fallback is left as a thin extension
    point and is not matched on the provision fields here because an article does
    not carry Pasal/Ayat locators.

    The ``tahun`` match is exact. ``ayat`` is matched only when the reference
    supplies one; a reference without an Ayat matches a Pasal-level record
    regardless of the record's ``ayat`` so a Pasal-level citation still resolves.

    Needs a live PostgreSQL, so this adapter is exercised against a DB in
    integration; unit tests inject a fake resolver instead.
    """

    def __init__(
        self,
        session: Session,
        *,
        record_filter: Callable[[RegulationDocument], bool] | None = None,
    ) -> None:
        self._session = session
        # Optional applicability rule (e.g. the contract's territorial
        # jurisdiction). Several regions can issue a Perda with the same
        # Nomor/Tahun, so without it the first match could be another region's.
        self._record_filter = record_filter

    def _pick(self, query: Any) -> RegulationDocument | None:
        if self._record_filter is None:
            return query.first()
        for record in query.all():
            if self._record_filter(record):
                return record
        return None

    def resolve(self, reference: ProvisionReference) -> ResolvedRecord | None:
        # The judge may spell the Jenis out ("Peraturan Menteri"); map it onto
        # the stored vocabulary. An unknown Jenis cannot match any record, and
        # must not reach the enum-typed column (that raises a DataError).
        jenis = _canonical_jenis(reference.jenis_peraturan)
        if jenis is None:
            return None
        # Stored Pasal locators use the chunker's "Pasal <N>" form, while a
        # judged reference may carry just "<N>"; accept both spellings.
        raw_pasal = str(reference.pasal or "").strip()
        number = raw_pasal[len("pasal"):].strip() if raw_pasal.lower().startswith("pasal") else raw_pasal
        pasal_forms = {raw_pasal, number.upper(), f"Pasal {number.upper()}"}
        query = self._session.query(RegulationDocument).filter(
            RegulationDocument.jenis_peraturan == jenis,
            RegulationDocument.nomor == _bare_nomor(reference.nomor),
            RegulationDocument.tahun == reference.tahun,
            RegulationDocument.pasal.in_(pasal_forms),
        )
        record = None
        if reference.ayat is None:
            record = self._pick(query)
        else:
            ayat_forms = _ayat_forms(reference.ayat)
            # A record stored at Ayat granularity matches directly.
            record = self._pick(query.filter(RegulationDocument.ayat.in_(ayat_forms)))
            if record is None:
                # A Pasal-level record (ayat NULL, e.g. from Aturan.org) matches
                # only when the cited Ayat really exists among its indexed
                # chunks, so an invented Ayat is still unresolved (14.3, 14.4).
                from app.models.chunk import Chunk

                record = self._pick(
                    query.filter(RegulationDocument.ayat.is_(None))
                    .join(Chunk, Chunk.source_id == RegulationDocument.id)
                    .filter(Chunk.ayat.in_(ayat_forms))
                )
        if record is not None:
            status = RegulationStatus(record.status) if record.status else None
            return ResolvedRecord(
                source_record_type=CitationSourceType.REGULATION_DOCUMENT,
                source_record_id=record.id,
                status=status,
                jurisdiction=INDONESIA_JURISDICTION,
            )

        # Legal_Article fallback: an article has no Pasal/Ayat locators, so it is
        # not matched on the provision fields here. Left as an explicit no-match
        # (returns None) rather than silently grounding to an article that cannot
        # carry the cited Pasal (Kebutuhan 14.3).
        _ = LegalArticle  # referenced for the extension point / import intent
        return None


# ---------------------------------------------------------------------------
# Data shapes (input Finding draft, enforced citation, suppressed ref, result)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EnforcedCitation:
    """An exact, grounded Citation ready to persist (Kebutuhan 14.1, 14.3).

    Mirrors the :class:`~app.models.citation.Citation` fields the persistence
    layer writes. Every instance resolved to a real Knowledge_Base record
    (``source_record_type`` + ``source_record_id``) — the guardrail never
    produces one otherwise (Kebutuhan 14.3, 14.4).

    - ``jenis_peraturan`` / ``nomor`` / ``tahun`` / ``pasal`` — the exact
      reference (Kebutuhan 14.1).
    - ``ayat`` — only set when the grounding reference cited an Ayat (Kebutuhan
      14.1); ``None`` for a Pasal-level citation.
    - ``status_flag`` — set to ``Diubah`` when the underlying record is Diubah so
      the Citation flags it (Kebutuhan 14.5); ``None`` for an Aktif record.
      (A Dicabut record never reaches a Citation — it is suppressed per
      Kebutuhan 2.5.)
    """

    source_record_type: CitationSourceType
    source_record_id: uuid.UUID
    jenis_peraturan: str
    nomor: str
    tahun: int
    pasal: str
    ayat: str | None = None
    status_flag: CitationStatusFlag | None = None


@dataclass(frozen=True, slots=True)
class SuppressedReference:
    """A candidate reference that was suppressed instead of cited (14.4, 2.5, 23.5).

    Carries the unresolved/ineligible reference and the (content-free)
    :class:`SuppressionReason`, so the suppression is both returned to the caller
    and recorded to the Audit_Log.
    """

    reference: ProvisionReference
    reason: str


@dataclass(frozen=True, slots=True)
class FindingDraft:
    """The provisional Finding fed to :func:`enforce_citations` (design.md §8).

    A transport-neutral projection of the Finding produced by the Analysis_Engine
    (Task 15.2) + risk classification (Task 16.1), before citation guardrails run.
    It carries the candidate legal references to resolve — never pre-built
    Citations, because whether a reference becomes a Citation is exactly what this
    guardrail decides.

    - ``clause_id`` — the Clause the Finding belongs to (for the resource_ref in
      any suppression audit entry).
    - ``candidate_references`` — the legal references judged relevant to the
      Clause (e.g. a Red_Flag's conflicting provision from risk classification,
      plus any other grounding references). Each is resolved against the
      Knowledge_Base; resolved ones become Citations, the rest are suppressed.
    - ``no_legal_basis`` — the risk-classification verdict that no relevant
      regulation was retrieved (Kebutuhan 13.5). When already True, the guardrail
      attaches no Citation (Kebutuhan 14.2) regardless of any stray references.
    - ``finding_id`` — optional; included in audit entries when known.
    """

    clause_id: uuid.UUID
    candidate_references: tuple[ProvisionReference, ...] = ()
    no_legal_basis: bool = False
    finding_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class CitationEnforcementResult:
    """Outcome of :func:`enforce_citations` (design.md §8 — ``enforceCitations``).

    - ``citations`` — the exact, grounded Citations to attach to the Finding
      (Kebutuhan 14.1, 14.3). Empty when nothing resolved / no legal basis.
    - ``suppressed`` — the candidate references that were suppressed (Kebutuhan
      14.4, 2.5, 23.5), each with its reason. Also recorded to the Audit_Log.
    - ``no_legal_basis`` — True when the Finding ends up with no valid Indonesian
      grounding: either it came in with ``no_legal_basis`` (Kebutuhan 14.2), or
      every candidate reference was suppressed so nothing grounds it (Kebutuhan
      23.5). A ``no_legal_basis`` result always has empty ``citations``.
    - ``note`` — :data:`NO_LEGAL_BASIS_NOTE` when ``no_legal_basis`` else an empty
      string, for the review surface / Redline.
    """

    citations: list[EnforcedCitation] = field(default_factory=list)
    suppressed: list[SuppressedReference] = field(default_factory=list)
    no_legal_basis: bool = False
    note: str = ""


# ---------------------------------------------------------------------------
# Public API (Task 16.2) — enforce_citations
# ---------------------------------------------------------------------------


def enforce_citations(
    session: Session,
    finding: FindingDraft,
    *,
    resolver: KnowledgeBaseResolver | None = None,
    actor: Actor | None = None,
) -> CitationEnforcementResult:
    """Enforce the Citation / grounding guardrails on a Finding (design.md §8).

    Resolves each candidate legal reference on ``finding`` against the
    Knowledge_Base and decides, per reference, whether it becomes an exact
    Citation or is suppressed:

    1. **No legal basis in** (Kebutuhan 14.2) — if the Finding already carries
       ``no_legal_basis`` (risk classification found no relevant regulation,
       Kebutuhan 13.5), no Citation is attached and the result states no legal
       basis. Any stray candidate references are still suppressed + audited so
       nothing is silently dropped.
    2. **Resolve** each reference via ``resolver`` (Kebutuhan 14.3). A reference
       that does not match an existing Knowledge_Base record is **suppressed**
       and recorded to the Audit_Log (Kebutuhan 14.4).
    3. **Jurisdiction** (Kebutuhan 23.4, 23.5) — a resolved record outside the
       Indonesian jurisdiction is suppressed (never grounded) + audited.
    4. **Revoked exclusion** (Kebutuhan 2.5) — a resolved record whose Status is
       ``Dicabut`` is excluded from new analysis: suppressed + audited, no
       Citation.
    5. **Build Citation** (Kebutuhan 14.1) — a resolved, Indonesian, non-revoked
       record yields an :class:`EnforcedCitation` carrying jenis + nomor + tahun
       + Pasal (+ Ayat when the reference cited one). When the record is
       ``Diubah`` the Citation is flagged with that Status (Kebutuhan 14.5).
    6. **No legal basis out** (Kebutuhan 23.5) — if, after resolution, no
       reference produced a Citation, the Finding has no valid Indonesian
       grounding: the result is marked ``no_legal_basis`` with empty citations
       (never grounded to a non-Indonesian / unresolved source).

    Every suppression is written to the append-only Audit_Log via
    :func:`app.services.audit_log.append` within ``session`` (the caller owns the
    commit boundary, exactly like the Analysis_Engine). ``resolver`` defaults to
    the production :class:`SqlAlchemyKnowledgeBaseResolver` over ``session``;
    tests inject a fake. ``actor`` attributes the audit entries (defaults to the
    guardrail component).
    """
    resolver = resolver or SqlAlchemyKnowledgeBaseResolver(session)
    actor = actor or Actor(component=_ACTOR_COMPONENT)
    resource_ref = _resource_ref(finding)

    citations: list[EnforcedCitation] = []
    suppressed: list[SuppressedReference] = []

    # 1. If risk classification already found no legal basis (Kebutuhan 13.5,
    #    14.2), attach no Citation. Still suppress+audit any stray references so
    #    nothing is dropped without a trace.
    if finding.no_legal_basis:
        for reference in finding.candidate_references:
            suppressed.append(
                _suppress(
                    session,
                    reference,
                    SuppressionReason.UNRESOLVED,
                    actor=actor,
                    resource_ref=resource_ref,
                )
            )
        return CitationEnforcementResult(
            citations=[],
            suppressed=suppressed,
            no_legal_basis=True,
            note=NO_LEGAL_BASIS_NOTE,
        )

    for reference in finding.candidate_references:
        record = resolver.resolve(reference)

        # 2. Unresolved → suppress + audit (anti-hallucination; Kebutuhan 14.4).
        if record is None:
            suppressed.append(
                _suppress(
                    session,
                    reference,
                    SuppressionReason.UNRESOLVED,
                    actor=actor,
                    resource_ref=resource_ref,
                )
            )
            continue

        # 3. Outside Indonesian jurisdiction → never ground (Kebutuhan 23.4, 23.5).
        if record.jurisdiction != INDONESIA_JURISDICTION:
            suppressed.append(
                _suppress(
                    session,
                    reference,
                    SuppressionReason.NON_INDONESIAN_JURISDICTION,
                    actor=actor,
                    resource_ref=resource_ref,
                )
            )
            continue

        # 4. Dicabut (revoked) → excluded from new analysis (Kebutuhan 2.5).
        if record.status is RegulationStatus.DICABUT:
            suppressed.append(
                _suppress(
                    session,
                    reference,
                    SuppressionReason.REVOKED,
                    actor=actor,
                    resource_ref=resource_ref,
                )
            )
            continue

        # 5. Resolved, Indonesian, non-revoked → build the exact Citation
        #    (Kebutuhan 14.1), flagging a Diubah record's Status (Kebutuhan 14.5).
        citations.append(
            EnforcedCitation(
                source_record_type=record.source_record_type,
                source_record_id=record.source_record_id,
                # Store the canonical Jenis ("UU", not "Undang-Undang") so
                # Citations read consistently; the reference already resolved.
                jenis_peraturan=_canonical_jenis(reference.jenis_peraturan)
                or reference.jenis_peraturan,
                nomor=_bare_nomor(reference.nomor) or reference.nomor,
                tahun=reference.tahun,
                pasal=reference.pasal,
                ayat=reference.ayat,
                status_flag=_status_flag_for(record.status),
            )
        )

    # 6. No reference produced a Citation → no valid Indonesian grounding
    #    (Kebutuhan 14.2, 23.5). Never grounded to a non-Indonesian / unresolved
    #    source.
    no_legal_basis = not citations
    return CitationEnforcementResult(
        citations=citations,
        suppressed=suppressed,
        no_legal_basis=no_legal_basis,
        note=NO_LEGAL_BASIS_NOTE if no_legal_basis else "",
    )


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


_BARE_NOMOR_RE = re.compile(
    r"^\s*(?:nomor|no\.?)\s*|\s+tahun\b.*$", re.IGNORECASE | re.DOTALL
)


def _bare_nomor(raw: str | None) -> str:
    """``"Nomor 6 Tahun 2004"`` / ``"27 Tahun 2026"`` → ``"6"`` / ``"27"``."""
    return _BARE_NOMOR_RE.sub("", str(raw or "")).strip()


def _canonical_jenis(raw: str | None) -> str | None:
    """Map a judged Jenis label onto the ``JenisPeraturan`` vocabulary, else ``None``."""
    from app.services.ingestion import resolve_jenis_label

    resolved = resolve_jenis_label(raw)
    if resolved is not None or not raw:
        return resolved
    # The judge sometimes copies the whole identity into the Jenis field, e.g.
    # "UU Nomor 30 Tahun 1999 tentang ..."; keep only the part before "Nomor".
    head = re.split(r"\s+Nomor\s+", str(raw), maxsplit=1, flags=re.IGNORECASE)[0].strip()
    if head and head != str(raw).strip():
        resolved = resolve_jenis_label(head)
        if resolved is not None:
            return resolved
    # The evidence label of a regional regulation carries its region
    # ("Perda Provinsi DKI Jakarta"), and the judge may spell a ministry out
    # ("Peraturan Menteri Perdagangan"): map the leading instrument type.
    from app.services.mcp_grounding import _resolve_jenis

    resolved = _resolve_jenis(None, head)
    if resolved is not None:
        return resolved
    first = head.split()[0] if head.split() else ""
    return resolve_jenis_label(first) if first and first != head else None


def _ayat_forms(ayat: str) -> list[str]:
    """Spellings of an Ayat locator to match stored chunks.

    ``"1"``, ``"(1)"``, ``"ayat (1)"`` -> ``"1"`` / ``"(1)"``. A reference that
    also names a point inside the Ayat (``"1 huruf g"``, ``"(1) huruf g"``,
    ``"ayat 2 angka 3"``) additionally matches its parent Ayat ``"(1)"`` /
    ``"(2)"``: chunks are stored per Ayat, so the point lives inside that Ayat's
    text. The Ayat itself must still exist (Kebutuhan 14.3), so an invented Ayat
    stays unresolved.
    """
    original = str(ayat).strip()
    text = original
    if text.lower().startswith("ayat"):
        text = text[len("ayat"):].strip()
    bare = text.strip("()").strip()
    forms = [original, bare, f"({bare})"]
    parent = _PARENT_AYAT_RE.match(text)
    if parent is not None:
        number = parent.group(1)
        forms.extend([number, f"({number})"])
    return list(dict.fromkeys(f for f in forms if f))


#: Leading Ayat number of a locator such as "1 huruf g" / "(1) huruf g" / "2a angka 3".
_PARENT_AYAT_RE = re.compile(r"^\(?\s*([0-9]+[a-zA-Z]?)\s*\)?(?=\s|$)")


def _status_flag_for(status: RegulationStatus | None) -> CitationStatusFlag | None:
    """Map a resolved record's Status to a Citation ``status_flag`` (Kebutuhan 14.5).

    Only ``Diubah`` reaches a Citation as a flag — an Aktif record needs no flag,
    and a Dicabut record is suppressed upstream (Kebutuhan 2.5) so it never gets
    here. A record with no Status (e.g. an article) carries no flag.
    """
    if status is RegulationStatus.DIUBAH:
        return CitationStatusFlag.DIUBAH
    return None


def _suppress(
    session: Session,
    reference: ProvisionReference,
    reason: str,
    *,
    actor: Actor,
    resource_ref: str,
) -> SuppressedReference:
    """Record a suppressed reference to the Audit_Log and return it (Kebutuhan 14.4).

    Writes one append-only ``citation.suppressed`` entry carrying the unresolved
    / ineligible reference and the content-free ``reason``. The insert is flushed
    (not committed) within ``session`` so a write failure surfaces to the caller,
    who owns the commit boundary (the same append-only contract the Analysis_Engine
    uses).
    """
    append(
        session,
        AuditLogEntry(
            event_type=CITATION_SUPPRESSED_EVENT,
            actor=actor,
            resource_ref=resource_ref,
            new_value={
                "reason": reason,
                "reference": _reference_payload(reference),
            },
        ),
    )
    return SuppressedReference(reference=reference, reason=reason)


def _reference_payload(reference: ProvisionReference) -> dict[str, object]:
    """Serialise a reference for the Audit_Log (content-free legal locators only)."""
    return {
        "jenis_peraturan": reference.jenis_peraturan,
        "nomor": reference.nomor,
        "tahun": reference.tahun,
        "pasal": reference.pasal,
        "ayat": reference.ayat,
        "chunk_ref": reference.chunk_ref,
    }


def _resource_ref(finding: FindingDraft) -> str:
    """Build the Audit_Log ``resource_ref`` for a suppression on this Finding.

    Prefers the Finding id when known, falling back to the Clause id so the
    suppression is always traceable to a resource.
    """
    if finding.finding_id is not None:
        return f"finding:{finding.finding_id}"
    return f"clause:{finding.clause_id}"


def references_from_result(
    *references: ProvisionReference | None,
) -> tuple[ProvisionReference, ...]:
    """Collect non-``None`` provision references into the FindingDraft tuple.

    Convenience for the Analysis_Engine: a Red_Flag carries a single
    ``conflicting_provision`` (Task 16.1) that may be ``None`` for Yellow/Green;
    this drops the ``None``s so :class:`FindingDraft.candidate_references` only
    ever holds real references.
    """
    return tuple(ref for ref in references if ref is not None)


def iter_citation_models(
    result: CitationEnforcementResult,
) -> Iterable[dict[str, object]]:
    """Yield persistence-ready kwargs for each enforced Citation.

    A thin adapter so the Analysis_Engine / persistence layer can build
    :class:`~app.models.citation.Citation` rows from the enforced citations
    without this module importing the ORM write path. Each dict maps directly to
    the Citation column names.
    """
    for citation in result.citations:
        yield {
            "source_record_type": citation.source_record_type.value,
            "source_record_id": citation.source_record_id,
            "jenis_peraturan": citation.jenis_peraturan,
            "nomor": citation.nomor,
            "tahun": citation.tahun,
            "pasal": citation.pasal,
            "ayat": citation.ayat,
            "status_flag": (
                citation.status_flag.value
                if citation.status_flag is not None
                else None
            ),
        }


__all__ = [
    "CITATION_SUPPRESSED_EVENT",
    "INDONESIA_JURISDICTION",
    "NO_LEGAL_BASIS_NOTE",
    "CitationEnforcementResult",
    "EnforcedCitation",
    "FindingDraft",
    "KnowledgeBaseResolver",
    "ResolvedRecord",
    "SqlAlchemyKnowledgeBaseResolver",
    "SuppressedReference",
    "SuppressionReason",
    "enforce_citations",
    "iter_citation_models",
    "references_from_result",
]
