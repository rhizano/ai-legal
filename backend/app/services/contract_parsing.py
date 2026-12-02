"""Parse orchestration for a stored Contract_Document (Task 11.2).

Ties the parser-provider seam (``app.services.contract_parser``) to the
persisted ``ContractDocument`` record created by the upload slice (Task 11.1):
given a stored ``pending`` record and its original bytes, it runs the parser,
updates the record's ``parse_status`` / ``low_confidence_pages``, records the
outcome to the Audit_Log, and returns the parse outcome for the segmenter
(Task 12) to consume.

Requirements covered (Task 11.2)
--------------------------------
- **Kebutuhan 8.1–8.4** — delegates layout-aware parsing + OCR to the provider,
  passing the configurable ≤60 s deadline, and persists the low-confidence pages
  the provider reports (Kebutuhan 8.4) onto ``ContractDocument.low_confidence_pages``.
- **Kebutuhan 8.7** — when no text is extracted (the provider returns a
  :class:`~app.services.contract_parser.ParsingFailure`, or the provider raises),
  the partial output is discarded, ``parse_status`` is set to ``failed``, and a
  failure result identifying the Contract_Document is returned.
- On success, ``parse_status`` is set to ``parsed`` and the low-confidence pages
  are stored.

Transaction & audit contract
-----------------------------
Mirrors the upload slice: the record mutation and the single Audit_Log entry are
flushed and committed together, so the status change and its audit entry succeed
or fail atomically. The caller may pass a fake ``Session`` (tests) and an
explicit parser (tests / offline), so this runs without PostgreSQL or network.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.contract_document import ContractDocument
from app.models.enums import ContractFormat, ParseStatus
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.contract_parser import (
    DocumentParser,
    ParserError,
    ParseResult,
    ParsingFailure,
    get_document_parser,
)
from app.services.document_tree import DocumentTree

#: Component recorded as the Audit_Log actor for parser-originated events.
_ACTOR_COMPONENT = "Contract_Parser"

#: Audit event types recorded by the parsing orchestration.
EVENT_CONTRACT_PARSED = "contract.parsed"
EVENT_CONTRACT_PARSE_FAILED = "contract.parse_failed"


@dataclass(frozen=True, slots=True)
class ContractParseResult:
    """Outcome of :func:`parse_contract` for the caller / segmenter (Task 12).

    - ``contract_id`` — the affected Contract_Document (Kebutuhan 8.7 identifies it).
    - ``parse_status`` — ``parsed`` on success, ``failed`` when no text extracted.
    - ``document_tree`` — the hierarchical tree on success; ``None`` on failure
      (partial output is discarded, Kebutuhan 8.7).
    - ``low_confidence_pages`` — pages flagged low-confidence (Kebutuhan 8.4).
    - ``error`` — the failure reason on failure; ``None`` on success.
    """

    contract_id: object
    parse_status: str
    document_tree: DocumentTree | None = None
    low_confidence_pages: list[int] | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        """True when parsing succeeded (``parse_status == parsed``)."""
        return self.parse_status == ParseStatus.PARSED.value


def parse_contract(
    session: Session,
    record: ContractDocument,
    *,
    data: bytes,
    parser: DocumentParser | None = None,
    deadline_seconds: float | None = None,
    actor: Actor | None = None,
) -> ContractParseResult:
    """Parse a stored Contract_Document and update its record (Kebutuhan 8.1–8.4, 8.7).

    Steps:

    1. Resolve the parser provider (``parser`` arg, else the one selected by
       :func:`~app.services.contract_parser.get_document_parser` for the active
       deployment mode) and the deadline (``deadline_seconds`` arg, else
       ``settings.llm.parse_timeout_seconds``).
    2. Run ``parser.parse(data, fmt, deadline_seconds=...)``. A provider that
       raises :class:`ParserError` (e.g. an unwired network provider) is treated
       as "no text extracted" (Kebutuhan 8.7).
    3. On a :class:`ParsingFailure` (or raise): discard any partial output, set
       ``parse_status=failed``, append a failure Audit_Log entry, commit, and
       return a failed :class:`ContractParseResult` identifying the document.
    4. On a :class:`ParseResult`: set ``parse_status=parsed``, store
       ``low_confidence_pages`` (Kebutuhan 8.4), append a success Audit_Log entry,
       commit, and return the tree for the segmenter (Task 12).

    The record mutation and the audit entry are committed atomically.
    """
    provider = parser if parser is not None else get_document_parser()
    if deadline_seconds is None:
        deadline_seconds = float(get_settings().llm.parse_timeout_seconds)
    actor = actor if actor is not None else Actor(component=_ACTOR_COMPONENT)
    fmt = ContractFormat(record.format)
    resource_ref = f"contract_document:{record.id}"

    try:
        outcome = provider.parse(data, fmt, deadline_seconds=deadline_seconds)
    except ParserError as exc:
        # An unavailable provider is a parse failure (Kebutuhan 8.7).
        outcome = ParsingFailure(error=str(exc))

    if isinstance(outcome, ParsingFailure):
        return _fail(session, record, resource_ref, actor, outcome.error)

    assert isinstance(outcome, ParseResult)  # noqa: S101 - narrow for type checkers
    return _succeed(session, record, resource_ref, actor, outcome)


def _succeed(
    session: Session,
    record: ContractDocument,
    resource_ref: str,
    actor: Actor,
    outcome: ParseResult,
) -> ContractParseResult:
    """Persist a successful parse and record it (Kebutuhan 8.1–8.4)."""
    record.parse_status = ParseStatus.PARSED.value
    record.low_confidence_pages = list(outcome.low_confidence_pages)
    session.add(record)
    session.flush()

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_CONTRACT_PARSED,
            actor=actor,
            resource_ref=resource_ref,
            previous_value={"parse_status": ParseStatus.PENDING.value},
            new_value={
                "parse_status": record.parse_status,
                "pages": outcome.pages,
                "low_confidence_pages": list(outcome.low_confidence_pages),
                "ocr_pages": list(outcome.ocr_pages),
            },
        ),
    )
    session.commit()

    return ContractParseResult(
        contract_id=record.id,
        parse_status=record.parse_status,
        document_tree=outcome.document_tree,
        low_confidence_pages=list(outcome.low_confidence_pages),
    )


def _fail(
    session: Session,
    record: ContractDocument,
    resource_ref: str,
    actor: Actor,
    error: str,
) -> ContractParseResult:
    """Discard partial output and mark the Contract_Document failed (Kebutuhan 8.7)."""
    record.parse_status = ParseStatus.FAILED.value
    # Discard any partial parsing artefacts: no tree is returned and no
    # low-confidence pages are stored for a failed parse.
    record.low_confidence_pages = []
    session.add(record)
    session.flush()

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_CONTRACT_PARSE_FAILED,
            actor=actor,
            resource_ref=resource_ref,
            previous_value={"parse_status": ParseStatus.PENDING.value},
            new_value={"parse_status": record.parse_status, "error": error},
        ),
    )
    session.commit()

    return ContractParseResult(
        contract_id=record.id,
        parse_status=record.parse_status,
        document_tree=None,
        low_confidence_pages=None,
        error=error,
    )


__all__ = [
    "EVENT_CONTRACT_PARSED",
    "EVENT_CONTRACT_PARSE_FAILED",
    "ContractParseResult",
    "parse_contract",
]
