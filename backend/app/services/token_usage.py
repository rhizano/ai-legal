"""LLM token usage metering (Dashboard input/output token totals).

Connectors call :func:`record_llm_usage` after every successful cloud LLM or
embedding call with the provider-reported token counts:

- Vertex AI ``generateContent``: ``usageMetadata.promptTokenCount`` (input) and
  ``candidatesTokenCount + thoughtsTokenCount`` (output).
- Vertex AI embeddings ``predict``: ``statistics.token_count`` (input only).

Each record is written in its **own** short database session and transaction,
so metering never joins, flushes or rolls back the caller's request session,
and a metering failure never breaks an analysis (it is logged and dropped).

:func:`summarize_token_usage` aggregates the rows for the Dashboard, optionally
bounded by a ``created_at`` range.

Tests replace the database writer with :func:`set_usage_recorder` (see
``tests/conftest.py``) so no test writes to a real database.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class UsageRecord:
    """Token counts reported by one LLM / embedding call."""

    provider: str
    model: str
    operation: str
    input_tokens: int
    output_tokens: int


UsageRecorder = Callable[[UsageRecord], None]


def _db_recorder(record: UsageRecord) -> None:
    """Persist ``record`` in its own session/transaction."""
    from app.db import get_session_factory
    from app.models.llm_token_usage import LlmTokenUsage

    session = get_session_factory()()
    try:
        session.add(
            LlmTokenUsage(
                provider=record.provider[:32],
                model=record.model[:128],
                operation=record.operation[:32],
                input_tokens=record.input_tokens,
                output_tokens=record.output_tokens,
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


_recorder: UsageRecorder = _db_recorder


def set_usage_recorder(recorder: UsageRecorder | None) -> UsageRecorder:
    """Install ``recorder`` (``None`` restores the database writer); return the previous one."""
    global _recorder
    previous = _recorder
    _recorder = recorder if recorder is not None else _db_recorder
    return previous


def record_llm_usage(
    *,
    provider: str,
    model: str,
    operation: str,
    input_tokens: int,
    output_tokens: int,
) -> None:
    """Record one call's token usage; never raises.

    Calls that report no tokens at all (e.g. a provider that omits usage, or a
    failed call) are skipped so they do not add empty rows.
    """
    in_tok = max(int(input_tokens or 0), 0)
    out_tok = max(int(output_tokens or 0), 0)
    if in_tok == 0 and out_tok == 0:
        return
    try:
        _recorder(
            UsageRecord(
                provider=provider,
                model=model,
                operation=operation,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )
        )
    except Exception as exc:  # noqa: BLE001 - metering never breaks a call
        logger.warning("token usage not recorded: %s", type(exc).__name__)


# ---------------------------------------------------------------------------
# Aggregation for the Dashboard
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ModelUsage:
    """Token totals for one provider + model."""

    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    call_count: int


@dataclass(frozen=True, slots=True)
class TokenUsageSummary:
    """Accumulated token usage over the selected range."""

    input_tokens: int
    output_tokens: int
    call_count: int
    by_model: tuple[ModelUsage, ...]

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def _fetch_grouped(
    session: Session,
    date_from: datetime.datetime | None,
    date_to: datetime.datetime | None,
) -> list[ModelUsage]:
    from app.models.llm_token_usage import LlmTokenUsage as T

    stmt = select(
        T.provider,
        T.model,
        func.coalesce(func.sum(T.input_tokens), 0),
        func.coalesce(func.sum(T.output_tokens), 0),
        func.count(),
    ).group_by(T.provider, T.model)
    if date_from is not None:
        stmt = stmt.where(T.created_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(T.created_at <= date_to)
    return [
        ModelUsage(
            provider=row[0],
            model=row[1],
            input_tokens=int(row[2]),
            output_tokens=int(row[3]),
            call_count=int(row[4]),
        )
        for row in session.execute(stmt).all()
    ]


def summarize_token_usage(
    session: Session,
    *,
    date_from: datetime.datetime | None = None,
    date_to: datetime.datetime | None = None,
    fetcher: Callable[..., list[ModelUsage]] | None = None,
) -> TokenUsageSummary:
    """Sum recorded token usage, optionally bounded by an inclusive ``created_at`` range.

    ``fetcher`` lets tests supply grouped rows without a database.
    """
    rows = (fetcher or _fetch_grouped)(session, date_from, date_to)
    rows = sorted(rows, key=lambda r: (-(r.input_tokens + r.output_tokens), r.provider, r.model))
    return TokenUsageSummary(
        input_tokens=sum(r.input_tokens for r in rows),
        output_tokens=sum(r.output_tokens for r in rows),
        call_count=sum(r.call_count for r in rows),
        by_model=tuple(rows),
    )


__all__ = [
    "ModelUsage",
    "TokenUsageSummary",
    "UsageRecord",
    "record_llm_usage",
    "set_usage_recorder",
    "summarize_token_usage",
]
