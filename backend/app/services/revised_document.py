"""Build a revised Contract_Document with the accepted Redlines as Word Track Changes.

Closes the review loop without leaving the app: for every Clause whose Redline
the User **accepted** (``decision == "accepted"``), the change from the Clause's
original text to the Redline's ``proposed_text`` is written into the ``.docx``
the way Word's Review > Track Changes records an edit:

- removed text stays in the document as a tracked deletion (struck through);
- added text is a tracked insertion, highlighted;
- each revised Clause gets one Word comment over its changes with the risk
  assessment, the issues & suggestions, and the list of Citations.

The reviewer can then Accept/Reject each change in Word. Every other Clause
keeps its original text.

Two output strategies:

1. **Edit the original ``.docx``** (preferred; keeps fonts, headings,
   numbering, tables). Each Clause's lines are located as paragraphs in order;
   a line-level diff decides which paragraphs are modified, inserted or
   deleted, and a word-level diff tracks the change inside a modified one.
2. **Rebuilt ``.docx``** when the original is not a ``.docx`` (e.g. a PDF), its
   bytes are unavailable, or no change could be located. The document is
   rebuilt from the Clause texts and the same tracked changes and comments are
   applied, but without the original formatting.

Read-only with respect to the database: it never mutates Clauses, Findings, or
Redlines. It only reads the stored original file and emits new bytes.
"""

from __future__ import annotations

import difflib
import io
import itertools
import logging
import re
import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import ContractFormat, RedlineDecision, ReviewStatus
from app.models.regulation_document import RegulationDocument
from app.services.docx_track_changes import (
    TrackContext,
    accept_all_revisions,
    add_comment_over,
    normalize_line,
    remove_all_comments,
    strip_orphan_comment_marks,
    track_delete_paragraph,
    track_insert_paragraph,
    track_replace_paragraph,
)
from app.services.object_storage import ObjectStorage, get_object_storage

logger = logging.getLogger(__name__)

_DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
COMMENT_AUTHOR = "Erajaya Legal Review (AI)"
COMMENT_INITIALS = "ELR"

_RISK_LABEL = {
    "Red_Flag": "Red Flag (risiko tinggi: bertentangan dengan ketentuan wajib)",
    "Yellow_Flag": "Yellow Flag (perlu perhatian: ambigu / tidak standar)",
    "Green_Flag": "Green Flag (sesuai)",
}


_VALIDATION_LABEL = {
    "accepted": "DITERIMA (penilaian risiko di atas dibenarkan reviewer)",
    "rejected": "DITOLAK (reviewer tidak sependapat dengan penilaian risiko di atas; amandemen tetap diterima)",
    "needs-revision": "PERLU REVISI",
}


class ContractNotFoundError(Exception):
    """Raised when the Contract_Document to revise does not exist."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(f"Contract_Document {contract_id} tidak ditemukan.")


class ContractNotParsedError(Exception):
    """Raised when the Contract_Document has no segmented Clauses to revise."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(
            f"Contract_Document {contract_id} belum memiliki Clause tersegmentasi."
        )


@dataclass(frozen=True, slots=True)
class RevisedDocument:
    """The assembled revised document and a small summary for the caller."""

    filename: str
    data: bytes
    media_type: str
    clauses_total: int
    clauses_revised: int
    #: True when the original .docx formatting was preserved; False when the
    #: document was rebuilt from the Clause texts (non-docx source, or no
    #: change could be located in the original).
    formatting_preserved: bool


def _accepted_proposed_text(clause: Clause) -> str | None:
    """Return the proposed text of this Clause's accepted Redline, or ``None``."""
    for redline in clause.redlines:
        if str(redline.decision) == RedlineDecision.ACCEPTED.value:
            text = (redline.proposed_text or "").strip()
            if text:
                return text
    return None


def _nonempty_lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


# ---------------------------------------------------------------------------
# Comment content
# ---------------------------------------------------------------------------


def _citation_label(citation, regulations: dict) -> str:
    reg = regulations.get(citation.source_record_id)
    jenis = str(citation.jenis_peraturan or "").strip()
    wilayah = (getattr(reg, "wilayah", None) or "").strip() if reg is not None else ""
    if wilayah and wilayah.lower() not in jenis.lower():
        jenis = f"{jenis} {wilayah}"
    text = f"{jenis} Nomor {citation.nomor} Tahun {citation.tahun}"
    judul = (getattr(reg, "judul", None) or "").strip() if reg is not None else ""
    if judul:
        text += f" tentang {judul}"
    pasal = str(citation.pasal or "").strip()
    if pasal and not pasal.lower().startswith("pasal"):
        pasal = f"Pasal {pasal}"
    text += f", {pasal}"
    if citation.ayat:
        ayat = str(citation.ayat).strip()
        text += f" ayat {ayat if ayat.startswith('(') else f'({ayat})'}"
    if citation.status_flag:
        text += f" [status: {citation.status_flag}]"
    return text


def comment_paragraphs(clause: Clause, regulations: dict) -> list[str]:
    """The comment body for a revised Clause: risk, assessment, issues, Citations."""
    finding = clause.finding
    lines = ["Usulan amandemen AI (diterima reviewer)."]
    if finding is None:
        return lines
    risk = str(finding.risk_classification or "")
    lines.append(f"Risk assessment: {_RISK_LABEL.get(risk, risk)}")
    if finding.no_legal_basis:
        lines.append("Catatan: tidak ditemukan dasar hukum yang terverifikasi.")
    if finding.rationale:
        lines.append(f"Penilaian: {finding.rationale.strip()}")
    issues = [i.strip() for i in (finding.issues or []) if i and i.strip()]
    if issues:
        lines.append("Issues & suggestions:")
        lines.extend(f"• {issue}" for issue in issues)
    seen: set[tuple] = set()
    citations = []
    for c in finding.citations or []:
        key = (c.jenis_peraturan, c.nomor, c.tahun, str(c.pasal), c.ayat)
        if key not in seen:
            seen.add(key)
            citations.append(c)
    if citations:
        lines.append("Dasar hukum (citation):")
        lines.extend(f"• {_citation_label(c, regulations)}" for c in citations)
    else:
        lines.append("Dasar hukum (citation): -")
    status = str(getattr(finding, "validation_status", "") or "")
    if status in _VALIDATION_LABEL:
        lines.append(f"Validasi reviewer atas risiko: {_VALIDATION_LABEL[status]}")
    if finding.validation_reason:
        lines.append(f"Catatan reviewer: {finding.validation_reason.strip()}")
    return lines


def _load_regulations(session: Session, clauses: list[Clause]) -> dict:
    ids = {
        c.source_record_id
        for clause in clauses
        if clause.finding is not None
        for c in (clause.finding.citations or [])
    }
    if not ids:
        return {}
    try:
        return {
            r.id: r
            for r in session.query(RegulationDocument)
            .filter(RegulationDocument.id.in_(ids))
            .all()
        }
    except Exception:  # noqa: BLE001 - titles are a nicety, never fatal
        logger.warning("Gagal memuat judul regulasi untuk komentar", exc_info=True)
        return {}


# ---------------------------------------------------------------------------
# Applying one Clause's change as tracked changes
# ---------------------------------------------------------------------------

_PASAL_HEADING_RE = re.compile(r"^Pasal\s+\d+[A-Za-z]?$", re.IGNORECASE)


def _all_paragraphs(document) -> list:  # noqa: ANN001 - docx type
    """Every paragraph in document order, including those inside table cells.

    ``document.paragraphs`` skips tables, but contracts such as bilingual drafts
    keep the whole agreement in a layout table; without the cell paragraphs no
    clause can be located and the original formatting would be lost.
    """
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph

    body = document.element.body
    return [Paragraph(p, document._body) for p in body.iter(qn("w:p"))]  # noqa: SLF001


def _heading_sample(document):  # noqa: ANN001 - docx type
    for paragraph in _all_paragraphs(document):
        if _PASAL_HEADING_RE.match(paragraph.text.strip()) and paragraph.runs:
            return paragraph
    return None


_LIST_MARKER_RE = re.compile(r"^\s*(\(\s*[0-9]+[a-z]?\s*\)|\(?[a-z]\)|[0-9]+(\.[0-9]+)*[.)]|[a-z][.)])\s+")


def _strip_list_marker(line: str, original_lines: list[str]) -> str:
    """Remove a leading list marker when no original line starts with one."""
    match = _LIST_MARKER_RE.match(line)
    if match is None:
        return line
    if any(_LIST_MARKER_RE.match(o) for o in original_lines):
        return line
    stripped = line[match.end():].strip()
    return stripped or line


def _locate_lines(paragraphs, lines: list[str], used: set[int], start: int) -> list:
    """Map each clause line to a paragraph index (in order), or ``None``."""
    found: list[int | None] = []
    cursor = start
    for line in lines:
        key = normalize_line(line)
        hit = None
        # Prefer the paragraphs after the previous match (clause order), then
        # wrap around so an out-of-order Clause can still be located.
        for idx in itertools.chain(range(cursor, len(paragraphs)), range(0, cursor)):
            if idx not in used and normalize_line(paragraphs[idx].text) == key:
                hit = idx
                break
        found.append(hit)
        if hit is not None:
            cursor = hit + 1
    return found


def _apply_clause(ctx, document, paragraphs, clause: Clause, proposed: str,
                  used: set[int], start: int, heading) -> tuple[list, int]:
    """Track one Clause's change; return (changed elements, next search start)."""
    original_lines = _nonempty_lines(clause.text)
    proposed_lines = _nonempty_lines(proposed)
    located = _locate_lines(paragraphs, original_lines, used, start)
    used.update(i for i in located if i is not None)
    hits = [i for i in located if i is not None]
    next_start = (max(hits) + 1) if hits else start

    def para(i):
        idx = located[i] if 0 <= i < len(located) else None
        return paragraphs[idx] if idx is not None else None

    def insert_lines(after, before, lines):
        out = []
        for text in lines:
            fmt = heading if heading is not None and _PASAL_HEADING_RE.match(text) else None
            if after is not None:
                after, changed = track_insert_paragraph(ctx, after, text, format_from=fmt)
            elif before is not None:
                after, changed = track_insert_paragraph(ctx, before, text, before=True,
                                                        format_from=fmt)
                before = None
            else:
                return out
            out.extend(changed)
        return out

    # Word list numbering ("(1)", "a.") is not part of a paragraph's text, so the
    # parsed Clause lines lack it while the amendment often writes it out. Drop a
    # leading marker the original line did not have, so it is not tracked as an
    # insertion that duplicates the automatic number.
    proposed_lines = [_strip_list_marker(line, original_lines) for line in proposed_lines]

    changed: list = []
    matcher = difflib.SequenceMatcher(
        None,
        [normalize_line(x) for x in original_lines],
        [normalize_line(x) for x in proposed_lines],
        autojunk=False,
    )
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            continue
        paired = min(i2 - i1, j2 - j1) if op == "replace" else 0
        last_para = para(i1 - 1)
        for k in range(paired):
            p = para(i1 + k)
            if p is not None:
                changed.extend(track_replace_paragraph(ctx, p, proposed_lines[j1 + k]))
                last_para = p
        extra_new = proposed_lines[j1 + paired : j2]
        if extra_new:
            anchor_before = para(i1 + paired) if last_para is None else None
            changed.extend(insert_lines(last_para, anchor_before, extra_new))
        for i in range(i1 + paired, i2):
            p = para(i)
            if p is not None:
                changed.extend(track_delete_paragraph(ctx, p))
    return changed, next_start


def _apply_tracked(
    document,
    clauses: list[Clause],
    regulations: dict,
    *,
    ctx: TrackContext | None = None,
    comments: bool = True,
) -> int:
    """Apply every accepted Clause as tracked changes + a comment; return clauses revised.

    ``comments=False`` skips the review comment (final document).
    """
    ctx = ctx if ctx is not None else TrackContext(author=COMMENT_AUTHOR)
    strip_orphan_comment_marks(document)
    paragraphs = _all_paragraphs(document)
    heading = _heading_sample(document)
    used: set[int] = set()
    start = 0
    revised = 0
    for clause in clauses:
        proposed = _accepted_proposed_text(clause)
        if proposed is None:
            continue
        changed, start = _apply_clause(
            ctx, document, paragraphs, clause, proposed, used, start, heading
        )
        if not changed:
            logger.info("Revisi klausa %s tidak dapat ditempatkan di dokumen", clause.id)
            continue
        revised += 1
        if not comments:
            continue
        add_comment_over(
            document,
            changed,
            comment_paragraphs(clause, regulations),
            author=COMMENT_AUTHOR,
            initials=COMMENT_INITIALS,
            date=ctx.date,
        )
    return revised


def _save(document) -> bytes:  # noqa: ANN001 - docx type
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _rebuilt_document(clauses: list[Clause]):
    """A plain document of every Clause's original lines (one paragraph per line)."""
    import docx

    document = docx.Document()
    for clause in clauses:
        for line in _nonempty_lines(clause.text):
            document.add_paragraph(line)
        document.add_paragraph("")
    return document


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_revised_document(
    session: Session,
    *,
    contract_id: uuid.UUID,
    storage: ObjectStorage | None = None,
) -> RevisedDocument:
    """Assemble the revised document: accepted Redlines as tracked changes + comments.

    Prefers editing the original ``.docx`` so formatting is preserved; rebuilds
    the document from the Clause texts when the source is not a ``.docx``, its
    bytes are unavailable, or no accepted change could be located in it.

    Raises :class:`ContractNotFoundError` (→ 404) when the contract is unknown
    and :class:`ContractNotParsedError` (→ 409) when it has no Clauses.
    """
    import docx

    contract = session.get(ContractDocument, contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    clauses: list[Clause] = sorted(contract.clauses, key=lambda c: c.order_index)
    if not clauses:
        raise ContractNotParsedError(contract_id)

    base_name = (contract.nama_file or f"contract-{contract_id}").rsplit(".", 1)[0]
    filename = f"{base_name} (revised).docx"
    total = len(clauses)
    accepted = sum(1 for c in clauses if _accepted_proposed_text(c) is not None)
    regulations = _load_regulations(session, clauses)

    # --- Strategy 1: track changes in the original .docx --------------------
    active_storage = storage if storage is not None else get_object_storage()
    original: bytes | None = None
    if str(contract.format) == ContractFormat.DOCX.value and contract.file_ref:
        try:
            original = active_storage.get(contract.file_ref)
        except Exception:  # noqa: BLE001 - missing bytes → rebuild
            original = None
    if original is not None:
        try:
            document = docx.Document(io.BytesIO(original))
        except Exception:  # noqa: BLE001 - not a valid docx → rebuild
            document = None
        if document is not None:
            if accepted == 0:
                # Nothing accepted: the download mirrors the source.
                return RevisedDocument(filename, original, _DOCX_MEDIA_TYPE, total, 0, True)
            revised = _apply_tracked(document, clauses, regulations)
            if revised > 0:
                return RevisedDocument(
                    filename, _save(document), _DOCX_MEDIA_TYPE, total, revised, True
                )

    # --- Strategy 2: rebuilt document with the same tracked changes ---------
    document = _rebuilt_document(clauses)
    revised = _apply_tracked(document, clauses, regulations)
    return RevisedDocument(filename, _save(document), _DOCX_MEDIA_TYPE, total, revised, False)


class ContractNotFinalError(Exception):
    """Raised when a final document is requested before the review is completed."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(
            f"Contract_Document {contract_id} belum selesai direview (status bukan "
            "Selesai); dokumen final belum tersedia."
        )


def _clean(document) -> None:  # noqa: ANN001 - docx type
    """Accept every tracked change and drop every comment."""
    accept_all_revisions(document)
    remove_all_comments(document)


def build_final_document(
    session: Session,
    *,
    contract_id: uuid.UUID,
    storage: ObjectStorage | None = None,
) -> RevisedDocument:
    """Assemble the final document: the original with only accepted Redlines applied.

    The accepted amendments are written into the original ``.docx`` the same
    way as :func:`build_revised_document` places them, then every tracked
    change is accepted and every comment removed, so the result has no Track
    Changes and no review comments. Revisions and comments already present in
    the uploaded file are cleaned the same way. Clauses whose Redline was not
    accepted keep their original text.

    Available only for a completed review (``Selesai``). Raises
    :class:`ContractNotFoundError` (404), :class:`ContractNotFinalError` (409)
    and :class:`ContractNotParsedError` (409).
    """
    import docx

    contract = session.get(ContractDocument, contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)
    if str(contract.review_status) != ReviewStatus.SELESAI.value:
        raise ContractNotFinalError(contract_id)

    clauses: list[Clause] = sorted(contract.clauses, key=lambda c: c.order_index)
    if not clauses:
        raise ContractNotParsedError(contract_id)

    base_name = (contract.nama_file or f"contract-{contract_id}").rsplit(".", 1)[0]
    filename = f"{base_name} (final).docx"
    total = len(clauses)
    accepted = sum(1 for c in clauses if _accepted_proposed_text(c) is not None)

    active_storage = storage if storage is not None else get_object_storage()
    original: bytes | None = None
    if str(contract.format) == ContractFormat.DOCX.value and contract.file_ref:
        try:
            original = active_storage.get(contract.file_ref)
        except Exception:  # noqa: BLE001 - missing bytes -> rebuild
            original = None
    if original is not None:
        try:
            document = docx.Document(io.BytesIO(original))
        except Exception:  # noqa: BLE001 - not a valid docx -> rebuild
            document = None
        if document is not None:
            revised = 0
            if accepted:
                ctx = TrackContext(author=COMMENT_AUTHOR, highlight_insertions=False)
                revised = _apply_tracked(document, clauses, {}, ctx=ctx, comments=False)
            if accepted == 0 or revised > 0:
                _clean(document)
                return RevisedDocument(
                    filename, _save(document), _DOCX_MEDIA_TYPE, total, revised, True
                )

    # Fallback: rebuilt from the Clause texts (no original formatting).
    document = _rebuilt_document(clauses)
    ctx = TrackContext(author=COMMENT_AUTHOR, highlight_insertions=False)
    revised = _apply_tracked(document, clauses, {}, ctx=ctx, comments=False)
    _clean(document)
    return RevisedDocument(filename, _save(document), _DOCX_MEDIA_TYPE, total, revised, False)


__all__ = [
    "COMMENT_AUTHOR",
    "ContractNotFinalError",
    "ContractNotFoundError",
    "ContractNotParsedError",
    "RevisedDocument",
    "build_final_document",
    "build_revised_document",
    "comment_paragraphs",
]
