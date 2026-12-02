"""Tests for the Contract_Document parse orchestration (Task 11.2).

Covers ``app.services.contract_parsing``: running the parser over a stored
``ContractDocument`` record, updating ``parse_status`` / ``low_confidence_pages``,
recording the outcome to the Audit_Log, and the no-text failure contract.

Requirements under test (Task 11.2 → Kebutuhan 8.3, 8.4, 8.7)
-------------------------------------------------------------
- **8.4** — low-confidence pages reported by the parser are stored on
  ``ContractDocument.low_confidence_pages`` and ``parse_status`` becomes ``parsed``.
- **8.7** — no text extracted (a returned failure, or a raising provider) →
  partial output discarded, ``parse_status=failed``, failure result identifying
  the Contract_Document.

Environment note
----------------
No PostgreSQL and no network. ``ContractDocument`` uses PostgreSQL-specific
column types, so the orchestration is driven with a lightweight fake ``Session``
(the same approach as ``tests/test_contract_upload.py`` / ``tests/test_indexer.py``),
and an explicit deterministic/raising parser stands in for the multimodal
provider.
"""

from __future__ import annotations

import uuid

from app.models.audit_log import AuditLog
from app.models.contract_document import ContractDocument
from app.models.enums import ContractFormat, ParseStatus
from app.services.contract_parser import (
    DeterministicDocumentParser,
    ParsedPage,
    ParseOutcome,
    ParserError,
)
from app.services.contract_parsing import (
    EVENT_CONTRACT_PARSE_FAILED,
    EVENT_CONTRACT_PARSED,
    parse_contract,
)
from app.services.document_tree import NodeKind

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class FakeSession:
    """Records add/flush/commit and simulates server-generated UUID ids."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushed = 0
        self.committed = 0

    def add(self, obj: object) -> None:
        if obj not in self.added:
            self.added.append(obj)

    def flush(self) -> None:
        self.flushed += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self) -> None:
        self.committed += 1

    @property
    def audit_entries(self) -> list[AuditLog]:
        return [o for o in self.added if isinstance(o, AuditLog)]


class RaisingParser:
    """A parser whose :meth:`parse` always raises :class:`ParserError`.

    Models an unwired / unavailable multimodal provider, which the orchestration
    must treat as a parse failure (Kebutuhan 8.7).
    """

    def parse(self, data: bytes, fmt: ContractFormat, *, deadline_seconds=None) -> ParseOutcome:  # noqa: ARG002
        raise ParserError("provider unavailable offline")


def _pending_record(fmt: ContractFormat = ContractFormat.PDF) -> ContractDocument:
    record = ContractDocument(
        nama_file="kontrak.pdf" if fmt is ContractFormat.PDF else "kontrak.docx",
        format=fmt.value,
        file_ref="contracts/abc",
        parse_status=ParseStatus.PENDING.value,
    )
    record.id = uuid.uuid4()
    return record


# A scanned PDF with one low-confidence OCR page (page 2, 60% < 80%).
SCANNED_PAGES = [
    ParsedPage(number=1, has_text_layer=True, text="Pasal 1\nKetentuan umum."),
    ParsedPage(number=2, has_text_layer=False, ocr_confidence=60.0, text="Pasal 2\nIsi."),
]


# ===========================================================================
# Success → parsed, hierarchy preserved, low-confidence stored (Kebutuhan 8.4)
# ===========================================================================


def test_successful_parse_sets_parsed_and_stores_low_confidence_pages() -> None:
    session = FakeSession()
    record = _pending_record(ContractFormat.PDF)
    parser = DeterministicDocumentParser(SCANNED_PAGES, confidence_threshold=80.0)

    result = parse_contract(session, record, data=b"%PDF", parser=parser)

    assert result.ok
    assert result.parse_status == ParseStatus.PARSED.value
    assert record.parse_status == ParseStatus.PARSED.value
    # Low-confidence page 2 is persisted on the record (Kebutuhan 8.4).
    assert record.low_confidence_pages == [2]
    assert result.low_confidence_pages == [2]
    # The hierarchical tree is returned for segmentation (Task 12).
    assert result.document_tree is not None
    pasal = [n for n in result.document_tree.nodes() if n.kind is NodeKind.PASAL]
    assert {n.identifier for n in pasal} == {"Pasal 1", "Pasal 2"}
    # A success audit entry was committed atomically.
    assert session.committed == 1
    assert len(session.audit_entries) == 1
    assert session.audit_entries[0].event_type == EVENT_CONTRACT_PARSED


def test_successful_parse_with_text_layer_has_no_low_confidence() -> None:
    session = FakeSession()
    record = _pending_record(ContractFormat.DOCX)
    pages = [ParsedPage(number=1, has_text_layer=True, text="Pasal 1\nIsi klausa.")]
    parser = DeterministicDocumentParser(pages, confidence_threshold=80.0)

    result = parse_contract(session, record, data=b"PK\x03\x04", parser=parser)

    assert result.ok
    assert record.parse_status == ParseStatus.PARSED.value
    assert record.low_confidence_pages == []


# ===========================================================================
# Failure → failed, partial output discarded, document identified (Kebutuhan 8.7)
# ===========================================================================


def test_no_text_marks_failed_and_discards_partial_output() -> None:
    session = FakeSession()
    record = _pending_record(ContractFormat.PDF)
    blank = [ParsedPage(number=1, has_text_layer=False, ocr_confidence=30.0, text="  ")]
    parser = DeterministicDocumentParser(blank, confidence_threshold=80.0)

    result = parse_contract(session, record, data=b"%PDF", parser=parser)

    assert not result.ok
    assert result.parse_status == ParseStatus.FAILED.value
    assert record.parse_status == ParseStatus.FAILED.value
    # Partial output discarded: no tree, no low-confidence pages (Kebutuhan 8.7).
    assert result.document_tree is None
    assert record.low_confidence_pages == []
    # The failure identifies the affected Contract_Document.
    assert result.contract_id == record.id
    assert result.error
    # A failure audit entry was committed.
    assert session.committed == 1
    assert len(session.audit_entries) == 1
    assert session.audit_entries[0].event_type == EVENT_CONTRACT_PARSE_FAILED


def test_raising_provider_is_treated_as_parse_failure() -> None:
    session = FakeSession()
    record = _pending_record(ContractFormat.PDF)

    result = parse_contract(session, record, data=b"%PDF", parser=RaisingParser())

    assert not result.ok
    assert record.parse_status == ParseStatus.FAILED.value
    assert result.contract_id == record.id
    assert len(session.audit_entries) == 1
    assert session.audit_entries[0].event_type == EVENT_CONTRACT_PARSE_FAILED
