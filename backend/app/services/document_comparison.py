"""Document Comparison — compare exactly two Contract_Documents (Task 18.1).

Implements the comparison slice of the **Document Comparison** component
(design.md §10, Kebutuhan 11): compare exactly two Contract_Documents that are
both already segmented into Clauses, within ≤60 s, producing

- a per-Clause **diff** that classifies every differing Clause as exactly one of
  ``Ditambahkan`` (added — only in doc_b), ``Dihapus`` (deleted — only in doc_a)
  or ``Diubah`` (changed — paired Clauses whose text is not identical)
  (Kebutuhan 11.2);
- the **missing standard-clause categories** for each document — for each of the
  five recognised categories {Confidentiality, Limitation of Liability, Rights
  and Obligations, Termination, Dispute Resolution}, whether it is unrepresented
  by any Clause in a document, reporting the missing category together with the
  Contract_Document it is missing from (Kebutuhan 11.3);
- a **side-by-side** alignment where paired Clauses sit on the same row and an
  Added / Deleted Clause is shown without a counterpart on the opposite side
  (Kebutuhan 11.5).

Internal inconsistency detection
---------------------------------
``detect_inconsistencies`` (``detectInconsistencies`` in design.md §10 — Kebutuhan
11.4) analyses a *single* already-segmented Contract_Document and reports two
kinds of internal inconsistency, each identifying the Clause(s) involved:

- **Conflicting defined terms** — every pair of Clauses that define the *same*
  term (e.g. ``"Informasi Rahasia" berarti …`` / ``"Confidential Information"
  means …``) with definition bodies that are not identical.
- **Dangling cross-references** — every Clause whose text refers to another
  Clause (``Pasal N`` / ``Section N`` / ``Clause N`` / ``Article N``) that does
  not exist in the document.

It is pure in-memory work over the Clauses (regex/heuristic term and
cross-reference extraction) and needs no DB access, so it takes a loaded
Contract_Document (or its Clauses) directly.

Readiness guard (Kebutuhan 11.6)
--------------------------------
If one or both Contract_Documents has not been parsed/segmented into Clauses the
comparison is rejected with :class:`DocumentNotReadyError` **before any diff is
produced** — no partial result — and the error identifies every document that is
not ready. A document is "ready" when it is present, its ``parse_status`` is
``parsed`` and it has at least one segmented Clause.

Audit (Kebutuhan 11.7)
----------------------
When the comparison *starts* (immediately after the readiness guard passes) one
Audit_Log entry is appended recording a unique entry id (the Audit_Log stamps
it), the event type, the acting User, the identifiers of **both** compared
Contract_Documents, and a millisecond-precision timestamp (the Audit_Log server
default). The audit write is committed as the comparison starts; a failed audit
write rejects the comparison (the exception propagates) so no comparison runs
without the start being recorded (Kebutuhan 22.6).

Pairing / diff algorithm
------------------------
Clauses carry no stable cross-document identity, so pairing is derived from the
Clause **text** using a longest-matching-subsequence alignment
(:class:`difflib.SequenceMatcher`) over a normalised form of each Clause's text:

- an ``equal`` block pairs Clauses with identical normalised text — not a diff
  (they align side-by-side with no change);
- a ``replace`` block pairs the overlapping Clauses positionally and marks them
  ``Diubah`` (their text differs); any surplus doc_a Clauses in the block are
  ``Dihapus`` and any surplus doc_b Clauses are ``Ditambahkan``;
- a ``delete`` block yields ``Dihapus`` (only in doc_a);
- an ``insert`` block yields ``Ditambahkan`` (only in doc_b).

Every differing Clause is therefore classified exactly one of the three
operations (Kebutuhan 11.2), and the side-by-side rows follow the same alignment
so paired Clauses share a row and Added/Deleted rows have one empty side
(Kebutuhan 11.5).

Environment note
----------------
PostgreSQL is not available in this environment. The service reads the two
Contract_Documents through an injectable :class:`ContractFetcher` seam (defaulting
to ``session.get``) and writes the start audit via the shared append-only
Audit_Log, mirroring the fake-session style used across the other services. The
comparison itself is pure in-memory work over the loaded Clauses.
"""

from __future__ import annotations

import difflib
import re
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import ClauseType, ParseStatus, UserRole
from app.services.audit_log import Actor, AuditLogEntry, append

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Document_Comparison"

#: Audit event emitted when a comparison starts (Kebutuhan 11.7, 22).
EVENT_COMPARISON_STARTED = "contract.comparison_started"

#: The five recognised standard clause categories whose presence is checked per
#: document (Kebutuhan 11.3). ``Unclassified`` is deliberately excluded — it is
#: not a standard category, so it is never reported as "missing".
STANDARD_CLAUSE_CATEGORIES: tuple[ClauseType, ...] = (
    ClauseType.CONFIDENTIALITY,
    ClauseType.LIMITATION_OF_LIABILITY,
    ClauseType.RIGHTS_AND_OBLIGATIONS,
    ClauseType.TERMINATION,
    ClauseType.DISPUTE_RESOLUTION,
)


class DiffOp(StrEnum):
    """The per-Clause diff classification (Kebutuhan 11.2).

    Exactly one is assigned to every differing Clause:

    - :attr:`DITAMBAHKAN` — the Clause exists only in the second document.
    - :attr:`DIHAPUS` — the Clause exists only in the first document.
    - :attr:`DIUBAH` — a Clause paired across the two documents whose text is
      not identical.
    """

    DITAMBAHKAN = "Ditambahkan"
    DIHAPUS = "Dihapus"
    DIUBAH = "Diubah"


class DocumentSide(StrEnum):
    """Identifies which compared document a value refers to.

    ``doc_a`` is the first ("previous") document and ``doc_b`` the second
    ("new") one — the orientation Added/Deleted are defined against
    (Kebutuhan 11.2).
    """

    DOC_A = "doc_a"
    DOC_B = "doc_b"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class DocumentComparisonError(RuntimeError):
    """Base error for the Task 18.1 Document Comparison service."""


class DocumentNotReadyError(DocumentComparisonError):
    """Raised when one or both documents are not parsed/segmented (Kebutuhan 11.6).

    Identifies every Contract_Document that is not ready to be compared so the
    caller can name them in the rejection; no partial comparison result is
    produced because the error is raised before any diff work begins.
    """

    def __init__(self, not_ready: list[uuid.UUID]) -> None:
        self.not_ready = list(not_ready)
        joined = ", ".join(str(cid) for cid in self.not_ready)
        super().__init__(
            "Perbandingan ditolak: Contract_Document berikut belum di-parse/"
            f"dipisahkan menjadi Clause: {joined}"
        )


class SameDocumentError(DocumentComparisonError):
    """Raised when the two selected Contract_Documents are the same document.

    A comparison is between *exactly two* Contract_Documents (design.md §10); the
    same document on both sides is a caller error rather than a trivially-empty
    diff.
    """

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(
            "Perbandingan memerlukan dua Contract_Document berbeda; id yang sama "
            f"diberikan untuk kedua sisi: {contract_id}"
        )


# ---------------------------------------------------------------------------
# Result DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClauseRef:
    """A lightweight reference to one Clause used in the comparison output.

    Carries just enough to identify and display a Clause on a side without
    leaking the whole ORM row: its ``clause_id``, sequential ``order_index``,
    ``clause_type`` label, hierarchical ``node_path`` and its text.
    """

    clause_id: uuid.UUID
    order_index: int
    clause_type: str
    node_path: str
    text: str


@dataclass(frozen=True, slots=True)
class ClauseDiff:
    """One per-Clause difference between the two documents (Kebutuhan 11.2).

    Exactly one ``op`` of {Ditambahkan, Dihapus, Diubah}:

    - ``Ditambahkan`` → ``clause_b`` set, ``clause_a`` ``None``.
    - ``Dihapus`` → ``clause_a`` set, ``clause_b`` ``None``.
    - ``Diubah`` → both ``clause_a`` and ``clause_b`` set (paired, text differs).
    """

    op: DiffOp
    clause_a: ClauseRef | None = None
    clause_b: ClauseRef | None = None


@dataclass(frozen=True, slots=True)
class MissingCategory:
    """A standard clause category missing from one document (Kebutuhan 11.3).

    ``category`` is one of :data:`STANDARD_CLAUSE_CATEGORIES`; ``document`` is
    the side (and ``contract_id`` the concrete document) it is unrepresented in.
    """

    category: str
    document: DocumentSide
    contract_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class SideBySideRow:
    """One aligned row of the side-by-side view (Kebutuhan 11.5).

    A paired (equal or ``Diubah``) row carries both ``left`` (doc_a) and
    ``right`` (doc_b); an ``Ditambahkan`` row has ``left=None`` and a ``Dihapus``
    row has ``right=None`` so the added/deleted Clause is shown without a
    counterpart on the opposite side. ``changed`` marks a paired row whose two
    sides differ (``Diubah``).
    """

    left: ClauseRef | None
    right: ClauseRef | None
    changed: bool = False


@dataclass(frozen=True, slots=True)
class ComparisonResult:
    """The full result of comparing two Contract_Documents (design.md §10).

    - ``diffs`` — every differing Clause classified Added/Deleted/Changed
      (Kebutuhan 11.2).
    - ``missing_categories`` — standard categories unrepresented in either
      document (Kebutuhan 11.3).
    - ``side_by_side`` — aligned rows (Kebutuhan 11.5).
    - ``doc_a_id`` / ``doc_b_id`` — the two compared Contract_Documents.
    """

    doc_a_id: uuid.UUID
    doc_b_id: uuid.UUID
    diffs: list[ClauseDiff] = field(default_factory=list)
    missing_categories: list[MissingCategory] = field(default_factory=list)
    side_by_side: list[SideBySideRow] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Lookup seam (injectable so the service stays fake-session friendly)
# ---------------------------------------------------------------------------


class ContractFetcher(Protocol):
    """Resolves a Contract_Document (with its Clauses) by id (Kebutuhan 11.1)."""

    def get(self, contract_id: uuid.UUID) -> ContractDocument | None: ...


class SessionContractFetcher:
    """Default :class:`ContractFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, contract_id: uuid.UUID) -> ContractDocument | None:
        return self._session.get(ContractDocument, contract_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalise(text: str) -> str:
    """Normalise Clause text for pairing/equality (whitespace + case folded).

    Clauses are paired and compared on a normalised form so that incidental
    whitespace/case differences do not spuriously mark an otherwise-identical
    Clause as ``Diubah``. Collapses all runs of whitespace to a single space,
    strips, and case-folds. Two Clauses are "identical" (not a diff) iff their
    normalised text is equal (Kebutuhan 11.2 — ``Diubah`` means *not identical*).
    """
    return re.sub(r"\s+", " ", (text or "").strip()).casefold()


def _clause_ref(clause: Clause) -> ClauseRef:
    """Project an ORM Clause to the display-only :class:`ClauseRef`."""
    return ClauseRef(
        clause_id=clause.id,
        order_index=clause.order_index,
        clause_type=clause.clause_type,
        node_path=clause.node_path,
        text=clause.text,
    )


def _is_ready(contract: ContractDocument | None) -> bool:
    """True iff a Contract_Document is parsed and has ≥1 segmented Clause (11.6).

    Readiness requires the document to exist, be ``parse_status == parsed`` and
    carry at least one Clause (segmentation produced output). A missing, pending,
    failed, or clause-less document is not ready.
    """
    if contract is None:
        return False
    if str(contract.parse_status) != ParseStatus.PARSED.value:
        return False
    return len(list(contract.clauses)) > 0


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user (Kebutuhan 11.7).

    Uses the user's id (when parseable as a UUID) and first held role, falling
    back to the ``Document_Comparison`` component so the start event is always
    attributable. Mirrors the ``_actor_for`` helper used across the services.
    """
    if user is None:
        return Actor(component=_ACTOR_COMPONENT)

    user_uuid: uuid.UUID | None = None
    if user.user_id is not None:
        try:
            user_uuid = uuid.UUID(str(user.user_id))
        except (ValueError, TypeError):
            user_uuid = None

    role: UserRole | None = next(iter(user.roles), None)
    if user_uuid is None and role is None:
        return Actor(component=_ACTOR_COMPONENT)
    return Actor(user_id=user_uuid, role=role, component=_ACTOR_COMPONENT)


# ---------------------------------------------------------------------------
# Diff + side-by-side alignment (pure, in-memory)
# ---------------------------------------------------------------------------


def _emit_equal(
    left_block: list[Clause],
    right_block: list[Clause],
    rows: list[SideBySideRow],
) -> None:
    """Pair identical Clauses 1:1 — a side-by-side row, no diff (Kebutuhan 11.5)."""
    # An ``equal`` opcode block always has equal-length sides, so strict zip is
    # correct (and guards the invariant).
    for a_clause, b_clause in zip(left_block, right_block, strict=True):
        rows.append(
            SideBySideRow(
                left=_clause_ref(a_clause),
                right=_clause_ref(b_clause),
                changed=False,
            )
        )


def _emit_deletions(
    left_block: list[Clause],
    diffs: list[ClauseDiff],
    rows: list[SideBySideRow],
) -> None:
    """Emit each doc_a-only Clause as ``Dihapus`` (right side empty) (11.2, 11.5)."""
    for a_clause in left_block:
        ref_a = _clause_ref(a_clause)
        diffs.append(ClauseDiff(op=DiffOp.DIHAPUS, clause_a=ref_a))
        rows.append(SideBySideRow(left=ref_a, right=None, changed=False))


def _emit_additions(
    right_block: list[Clause],
    diffs: list[ClauseDiff],
    rows: list[SideBySideRow],
) -> None:
    """Emit each doc_b-only Clause as ``Ditambahkan`` (left side empty) (11.2, 11.5)."""
    for b_clause in right_block:
        ref_b = _clause_ref(b_clause)
        diffs.append(ClauseDiff(op=DiffOp.DITAMBAHKAN, clause_b=ref_b))
        rows.append(SideBySideRow(left=None, right=ref_b, changed=False))


def _emit_replace(
    left_block: list[Clause],
    right_block: list[Clause],
    diffs: list[ClauseDiff],
    rows: list[SideBySideRow],
) -> None:
    """Pair overlapping Clauses as ``Diubah``; surplus become added/deleted (11.2).

    Positionally paired Clauses (text differs) are ``Diubah``; any extra doc_a
    Clauses in the block are ``Dihapus`` and any extra doc_b Clauses are
    ``Ditambahkan`` so an uneven replace never drops a Clause.
    """
    paired = min(len(left_block), len(right_block))
    # Both sides are truncated to ``paired``, so they are equal-length here.
    for a_clause, b_clause in zip(
        left_block[:paired], right_block[:paired], strict=True
    ):
        ref_a = _clause_ref(a_clause)
        ref_b = _clause_ref(b_clause)
        diffs.append(ClauseDiff(op=DiffOp.DIUBAH, clause_a=ref_a, clause_b=ref_b))
        rows.append(SideBySideRow(left=ref_a, right=ref_b, changed=True))
    _emit_deletions(left_block[paired:], diffs, rows)
    _emit_additions(right_block[paired:], diffs, rows)


def _build_diffs_and_rows(
    clauses_a: list[Clause],
    clauses_b: list[Clause],
) -> tuple[list[ClauseDiff], list[SideBySideRow]]:
    """Align the two Clause lists into diffs + side-by-side rows (11.2, 11.5).

    Uses :class:`difflib.SequenceMatcher` over the normalised Clause texts to
    find the best alignment, then dispatches each opcode to the matching emitter:

    - ``equal`` → :func:`_emit_equal` (pair 1:1, no diff).
    - ``replace`` → :func:`_emit_replace` (``Diubah`` pairs + surplus
      added/deleted).
    - ``delete`` → :func:`_emit_deletions` (``Dihapus``).
    - ``insert`` → :func:`_emit_additions` (``Ditambahkan``).

    Every Clause of both documents is emitted into exactly one row and every
    differing Clause into exactly one diff, so the side-by-side view and the diff
    list stay consistent partitions of the inputs.
    """
    norm_a = [_normalise(c.text) for c in clauses_a]
    norm_b = [_normalise(c.text) for c in clauses_b]

    matcher = difflib.SequenceMatcher(a=norm_a, b=norm_b, autojunk=False)
    diffs: list[ClauseDiff] = []
    rows: list[SideBySideRow] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        left_block = clauses_a[i1:i2]
        right_block = clauses_b[j1:j2]
        if tag == "equal":
            _emit_equal(left_block, right_block, rows)
        elif tag == "replace":
            _emit_replace(left_block, right_block, diffs, rows)
        elif tag == "delete":
            _emit_deletions(left_block, diffs, rows)
        elif tag == "insert":
            _emit_additions(right_block, diffs, rows)

    return diffs, rows


def _missing_categories(
    clauses_a: list[Clause],
    clauses_b: list[Clause],
    doc_a_id: uuid.UUID,
    doc_b_id: uuid.UUID,
) -> list[MissingCategory]:
    """Report standard categories unrepresented in either document (Kebutuhan 11.3).

    For each of the five :data:`STANDARD_CLAUSE_CATEGORIES`, check whether any
    Clause in a document carries that ``clause_type``; if none does, that
    category is missing from that document and is reported together with the
    concrete Contract_Document id. Both documents are checked independently so a
    category missing from both yields two entries (one per side).
    """
    types_a = {str(c.clause_type) for c in clauses_a}
    types_b = {str(c.clause_type) for c in clauses_b}

    missing: list[MissingCategory] = []
    for category in STANDARD_CLAUSE_CATEGORIES:
        if category.value not in types_a:
            missing.append(
                MissingCategory(
                    category=category.value,
                    document=DocumentSide.DOC_A,
                    contract_id=doc_a_id,
                )
            )
        if category.value not in types_b:
            missing.append(
                MissingCategory(
                    category=category.value,
                    document=DocumentSide.DOC_B,
                    contract_id=doc_b_id,
                )
            )
    return missing


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def compare_contracts(
    session: Session,
    *,
    doc_a_id: uuid.UUID,
    doc_b_id: uuid.UUID,
    user: AuthenticatedUser | None = None,
    fetcher: ContractFetcher | None = None,
) -> ComparisonResult:
    """Compare exactly two segmented Contract_Documents (Kebutuhan 11.1–11.3, 11.5–11.7).

    Steps, in order:

    1. **Reject** when the same document is given for both sides
       (:class:`SameDocumentError`).
    2. **Readiness guard (Kebutuhan 11.6):** load both documents and verify each
       is parsed and segmented into Clauses. If one or both are not ready, raise
       :class:`DocumentNotReadyError` naming every not-ready document — *before*
       any diff work, so no partial result is produced.
    3. **Audit the start (Kebutuhan 11.7):** append one Audit_Log entry recording
       the event type, acting User, both compared Contract_Document ids and a
       millisecond-precision timestamp, and commit it. A failed audit write
       propagates and the comparison does not run (Kebutuhan 22.6).
    4. **Diff + side-by-side (Kebutuhan 11.2, 11.5):** align the two Clause lists
       (in ``order_index`` order) into per-Clause diffs and aligned rows.
    5. **Missing categories (Kebutuhan 11.3):** report the standard categories
       unrepresented in either document.

    The comparison body is pure in-memory work over the loaded Clauses, so it
    completes well within the ≤60 s budget (Kebutuhan 11.1); the latency
    *assertion* is the Task 26.4 integration test. ``fetcher`` injects the by-id
    reads; when omitted a :class:`SessionContractFetcher` over ``session`` is
    used.
    """
    if doc_a_id == doc_b_id:
        raise SameDocumentError(doc_a_id)

    active_fetcher = fetcher or SessionContractFetcher(session)
    contract_a = active_fetcher.get(doc_a_id)
    contract_b = active_fetcher.get(doc_b_id)

    # Readiness guard (Kebutuhan 11.6) — reject before any diff, naming every
    # not-ready document. A missing document is also "not ready".
    not_ready: list[uuid.UUID] = []
    if not _is_ready(contract_a):
        not_ready.append(doc_a_id)
    if not _is_ready(contract_b):
        not_ready.append(doc_b_id)
    if not_ready:
        raise DocumentNotReadyError(not_ready)

    # Both are ready past this point.
    assert contract_a is not None and contract_b is not None

    # Record the start of the comparison before producing any result
    # (Kebutuhan 11.7). Committing here means the start is durably recorded even
    # if the (pure) diff that follows is interrupted.
    append(
        session,
        AuditLogEntry(
            event_type=EVENT_COMPARISON_STARTED,
            actor=_actor_for(user),
            resource_ref=f"contract_document:{doc_a_id}",
            new_value={
                "doc_a_id": str(doc_a_id),
                "doc_b_id": str(doc_b_id),
            },
        ),
    )
    session.commit()

    # Clauses in sequential order (the relationship is ordered by order_index).
    clauses_a = list(contract_a.clauses)
    clauses_b = list(contract_b.clauses)

    diffs, side_by_side = _build_diffs_and_rows(clauses_a, clauses_b)
    missing = _missing_categories(clauses_a, clauses_b, doc_a_id, doc_b_id)

    return ComparisonResult(
        doc_a_id=doc_a_id,
        doc_b_id=doc_b_id,
        diffs=diffs,
        missing_categories=missing,
        side_by_side=side_by_side,
    )


# ---------------------------------------------------------------------------
# Internal inconsistency detection (Kebutuhan 11.4) — pure, in-memory
# ---------------------------------------------------------------------------


class InconsistencyKind(StrEnum):
    """The kind of internal inconsistency reported (Kebutuhan 11.4).

    - :attr:`CONFLICTING_DEFINED_TERM` — two Clauses define the same term with
      differing definitions.
    - :attr:`DANGLING_CROSS_REFERENCE` — a Clause refers to a Clause that is not
      present in the document.
    """

    CONFLICTING_DEFINED_TERM = "istilah_terdefinisi_bertentangan"
    DANGLING_CROSS_REFERENCE = "rujukan_silang_tak_ada"


@dataclass(frozen=True, slots=True)
class Inconsistency:
    """One internal inconsistency found in a Contract_Document (Kebutuhan 11.4).

    Every inconsistency identifies the Clause(s) involved via ``clauses`` (the
    :class:`ClauseRef` of each participating Clause):

    - a :attr:`InconsistencyKind.CONFLICTING_DEFINED_TERM` carries the two
      Clauses that define ``term`` with conflicting definitions and the two
      conflicting ``definitions`` (same order as ``clauses``);
    - a :attr:`InconsistencyKind.DANGLING_CROSS_REFERENCE` carries the single
      referring Clause and the ``missing_reference`` locator (e.g. ``"Pasal 9"``)
      it points at.
    """

    kind: InconsistencyKind
    clauses: tuple[ClauseRef, ...]
    detail: str
    term: str | None = None
    definitions: tuple[str, ...] = ()
    missing_reference: str | None = None


#: Verbs that introduce a definition body after a quoted defined term, covering
#: both Indonesian (``berarti``/``adalah``/``diartikan sebagai``) and English
#: (``means``/``shall mean``/``refers to``) drafting styles.
_DEFINITION_VERB = (
    r"(?:berarti|adalah|diartikan\s+sebagai|"
    r"shall\s+mean|shall\s+refer\s+to|means|refers\s+to)"
)

#: A defined term appears in quotes immediately followed by a definition verb,
#: e.g. ``"Informasi Rahasia" berarti …`` or ``"Confidential Information" means …``.
#: Straight and typographic quotes are both accepted.
_DEFINED_TERM_RE = re.compile(
    r"[\"\u201c\u2018']\s*(?P<term>[^\"\u201d\u2019'\n]{1,200}?)\s*"
    r"[\"\u201d\u2019']\s*" + _DEFINITION_VERB + r"\s+(?P<definition>.+?)"
    r"(?=(?:\s*[\"\u201c\u2018'][^\"\u201d\u2019'\n]{1,200}?[\"\u201d\u2019']\s*"
    + _DEFINITION_VERB + r")|$)",
    re.IGNORECASE | re.DOTALL,
)

#: A cross-reference to another Clause by its structural locator, e.g.
#: ``Pasal 12``, ``Section 3``, ``Clause 7`` or ``Article 2``. Only the leading
#: number is captured; trailing ``ayat``/sub-item detail is ignored for presence.
_CROSS_REFERENCE_RE = re.compile(
    r"\b(?P<keyword>Pasal|Section|Clause|Article)\s+(?P<number>\d+)",
    re.IGNORECASE,
)

#: The leading structural locator of a Clause's ``node_path`` identifies the
#: Clause itself, e.g. ``"Pasal 1 > a > b"`` → ``Pasal 1``. Used to build the set
#: of Clauses that actually exist in the document so cross-references can be
#: resolved against them.
_NODE_PATH_LOCATOR_RE = re.compile(
    r"^\s*(?P<keyword>Pasal|Section|Clause|Article)\s+(?P<number>\d+)",
    re.IGNORECASE,
)


def _definition_norm(text: str) -> str:
    """Normalise a definition body for conflict comparison (whitespace/case/punct).

    Two definitions of the same term are "conflicting" iff their normalised
    bodies differ. Collapses whitespace, strips trailing sentence punctuation,
    and case-folds so incidental formatting does not read as a conflict
    (mirrors :func:`_normalise` but also drops a trailing period/semicolon).
    """
    norm = _normalise(text)
    return norm.rstrip(" .;,")


def _term_key(term: str) -> str:
    """Canonical key for a defined term (whitespace-collapsed, case-folded)."""
    return re.sub(r"\s+", " ", term.strip()).casefold()


def _extract_definitions(text: str) -> dict[str, str]:
    """Extract ``{term_key: definition_body}`` pairs from one Clause's text.

    Scans for quoted terms immediately followed by a definition verb. When a
    single Clause defines the same term more than once the last occurrence
    wins (a Clause self-consistent by construction); cross-Clause conflicts are
    what Kebutuhan 11.4 reports.
    """
    found: dict[str, str] = {}
    for match in _DEFINED_TERM_RE.finditer(text or ""):
        term = match.group("term").strip()
        definition = match.group("definition").strip()
        if term and definition:
            found[_term_key(term)] = definition
    return found


def _reference_key(keyword: str, number: str) -> str:
    """Canonical key for a Clause locator, e.g. (``Pasal``, ``1``) → ``pasal 1``."""
    return f"{keyword.strip().casefold()} {int(number)}"


def _existing_clause_refs(clauses: list[Clause]) -> set[str]:
    """Build the set of structural locators the document actually contains.

    Each Clause's own locator is the leading token of its ``node_path`` (e.g.
    ``"Pasal 1 > a"`` → ``pasal 1``). A cross-reference resolves iff its locator
    is in this set.
    """
    existing: set[str] = set()
    for clause in clauses:
        match = _NODE_PATH_LOCATOR_RE.match(clause.node_path or "")
        if match is not None:
            existing.add(
                _reference_key(match.group("keyword"), match.group("number"))
            )
    return existing


def _conflicting_definition_inconsistencies(
    clauses: list[Clause],
) -> list[Inconsistency]:
    """Report pairs of Clauses defining the same term with conflicting bodies (11.4).

    Groups the (term, definition) pairs extracted from every Clause by term; for
    each term defined in two or more Clauses, every *pair* whose normalised
    definition bodies differ is reported, identifying both Clauses and carrying
    the two conflicting definitions. Pairs are emitted in a stable order
    (by ``order_index``) so the output is deterministic.
    """
    # term_key -> list of (clause, definition_body) in document order.
    by_term: dict[str, list[tuple[Clause, str]]] = {}
    for clause in clauses:
        for term_key, definition in _extract_definitions(clause.text).items():
            by_term.setdefault(term_key, []).append((clause, definition))

    inconsistencies: list[Inconsistency] = []
    for defs in by_term.values():
        if len(defs) < 2:
            continue
        ordered = sorted(defs, key=lambda cd: cd[0].order_index)
        for i in range(len(ordered)):
            clause_i, def_i = ordered[i]
            for j in range(i + 1, len(ordered)):
                clause_j, def_j = ordered[j]
                if _definition_norm(def_i) == _definition_norm(def_j):
                    continue  # same definition → consistent, not reported
                inconsistencies.append(
                    Inconsistency(
                        kind=InconsistencyKind.CONFLICTING_DEFINED_TERM,
                        clauses=(_clause_ref(clause_i), _clause_ref(clause_j)),
                        detail=(
                            f"Istilah terdefinisi yang sama memiliki definisi "
                            f"bertentangan pada {clause_i.node_path} dan "
                            f"{clause_j.node_path}."
                        ),
                        term=_display_term(clause_i, def_i),
                        definitions=(def_i, def_j),
                    )
                )
    return inconsistencies


def _display_term(clause: Clause, definition: str) -> str:
    """Recover the human-readable term as written (first matching occurrence).

    The grouping key is case-folded/whitespace-collapsed; for display we return
    the term exactly as it appears in the defining Clause so the report reads
    naturally. Falls back to the normalised key if the raw form can't be found.
    """
    for match in _DEFINED_TERM_RE.finditer(clause.text or ""):
        if match.group("definition").strip() == definition.strip():
            return match.group("term").strip()
    # Fallback: first defined term in the clause.
    first = _DEFINED_TERM_RE.search(clause.text or "")
    return first.group("term").strip() if first else ""


def _dangling_cross_reference_inconsistencies(
    clauses: list[Clause],
    existing: set[str],
) -> list[Inconsistency]:
    """Report each Clause referencing a Clause not present in the document (11.4).

    For every Clause, scan its text for structural cross-references
    (``Pasal N``/``Section N``/``Clause N``/``Article N``). A reference is
    *dangling* when its locator is not in ``existing`` (the set of Clauses the
    document actually contains) and it is not a self-reference to the referring
    Clause's own locator. Each distinct dangling target in a Clause yields one
    inconsistency identifying the referring Clause and the missing locator.
    """
    inconsistencies: list[Inconsistency] = []
    for clause in clauses:
        own = _NODE_PATH_LOCATOR_RE.match(clause.node_path or "")
        own_key = (
            _reference_key(own.group("keyword"), own.group("number"))
            if own is not None
            else None
        )
        seen: set[str] = set()
        for match in _CROSS_REFERENCE_RE.finditer(clause.text or ""):
            keyword = match.group("keyword")
            number = match.group("number")
            key = _reference_key(keyword, number)
            if key in seen or key == own_key or key in existing:
                continue
            seen.add(key)
            # Present the locator in a canonical, human-readable form.
            display = f"{keyword.strip().capitalize()} {int(number)}"
            inconsistencies.append(
                Inconsistency(
                    kind=InconsistencyKind.DANGLING_CROSS_REFERENCE,
                    clauses=(_clause_ref(clause),),
                    detail=(
                        f"{clause.node_path} merujuk pada {display} yang tidak ada "
                        f"dalam Contract_Document."
                    ),
                    missing_reference=display,
                )
            )
    return inconsistencies


def detect_inconsistencies(doc: ContractDocument) -> list[Inconsistency]:
    """Report internal inconsistencies within one Contract_Document (Kebutuhan 11.4).

    Analyses a single, already-segmented Contract_Document (``detectInconsistencies``
    in design.md §10) and returns every internal inconsistency, each identifying
    the Clause(s) involved:

    1. **Conflicting defined terms** — each pair of Clauses that define the same
       term with definitions that are not identical.
    2. **Dangling cross-references** — each Clause that refers to a Clause
       (``Pasal``/``Section``/``Clause``/``Article`` + number) absent from the
       document.

    Pure in-memory work over ``doc.clauses`` (no DB access); term and
    cross-reference extraction use regex/heuristics over Clause text. Returns an
    empty list when the document is internally consistent. Conflicting-term
    inconsistencies are returned first (document order), then dangling
    cross-references, so the output is deterministic.
    """
    clauses = list(doc.clauses)
    existing = _existing_clause_refs(clauses)

    inconsistencies: list[Inconsistency] = []
    inconsistencies.extend(_conflicting_definition_inconsistencies(clauses))
    inconsistencies.extend(
        _dangling_cross_reference_inconsistencies(clauses, existing)
    )
    return inconsistencies


__all__ = [
    "EVENT_COMPARISON_STARTED",
    "STANDARD_CLAUSE_CATEGORIES",
    "ClauseDiff",
    "ClauseRef",
    "ComparisonResult",
    "ContractFetcher",
    "DiffOp",
    "DocumentComparisonError",
    "DocumentNotReadyError",
    "DocumentSide",
    "Inconsistency",
    "InconsistencyKind",
    "MissingCategory",
    "SameDocumentError",
    "SessionContractFetcher",
    "SideBySideRow",
    "compare_contracts",
    "detect_inconsistencies",
]
