"""Reporting / Dashboard KPI — aggregate KPI metrics with filters (Task 25.1).

Implements the aggregate-metrics slice of the **Reporting / Dashboard KPI**
component (design.md §17, Kebutuhan 20):

- :func:`compute_kpi` builds the aggregate :class:`DashboardKpi` over the
  Contract_Documents that match the active :class:`KpiFilters` — the review
  status breakdown with a count per status (Kebutuhan 20.1), the aggregate risk
  distribution with a count *and* percentage per Red/Yellow/Green totalling 100%
  (Kebutuhan 20.2), the average turnaround in hours from upload to the Selesai
  timestamp over completed documents (Kebutuhan 20.3), and the open compliance
  issues — every unresolved Red_Flag / Yellow_Flag Finding identified by its
  Contract_Document and Clause (Kebutuhan 20.4).

Filtering (Kebutuhan 20.5, 20.8)
--------------------------------
Every metric is computed *only* over the Contract_Documents matching the active
filters (date range on ``upload_timestamp``, Document_Category, review status).
Applying a filter therefore recomputes the whole metric set over the matching
subset (Property 19). When no Contract_Document matches the active filters the
result carries :attr:`DashboardKpi.has_data` ``False`` and *no* numeric metric
values — the Dashboard states "tidak ada data" rather than showing zeros
(Kebutuhan 20.8).

Risk distribution totals 100% (Kebutuhan 20.2 / Property 18)
------------------------------------------------------------
The per-flag Clause counts are a partition of exactly the evaluated Clauses
(those carrying a Finding) across the matching documents, so the three counts
sum to the evaluated total. The percentages are computed with a largest-
remainder rounding so they are each rounded to the configured precision *and*
sum to exactly 100.0 whenever at least one Clause was evaluated.

Traceability (Kebutuhan 20.7)
-----------------------------
Every metric is derived from the analysis records (Contract_Document review
status + timestamps, and per-Clause Findings) rather than any precomputed or
cached figure, so each displayed value can be traced back to the source rows it
was aggregated from. :func:`compute_kpi` optionally records the computation to
the append-only Audit_Log (the query that produced the metrics), giving an
Audit_Log trace of the Dashboard read (Kebutuhan 20.7, 22).

Environment note
----------------
PostgreSQL is not available in this environment, so the Contract_Documents (with
their Clauses and Findings) are read through an injectable :class:`KpiFetcher`
seam (defaulting to a session-backed query). Tests pass a fake fetcher so the
whole aggregation + filter + rounding contract runs offline — mirroring the
repository-seam style used across the other services.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import ReviewStatus, RiskClassification, UserRole
from app.services.audit_log import Actor, AuditLogEntry, append

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Dashboard_KPI"

#: Audit event emitted when the Dashboard KPI metrics are computed (Kebutuhan 20.7).
EVENT_KPI_COMPUTED = "dashboard.kpi_computed"

#: Default number of decimal places for the risk-distribution percentages.
#: The largest-remainder rounding keeps the displayed percentages at this
#: precision while still summing to exactly 100.0 (Kebutuhan 20.2 / Property 18).
DEFAULT_PERCENT_PRECISION = 2

#: The three review-status buckets, in display order (Kebutuhan 20.1). Every
#: Contract_Document falls in exactly one, so the counts partition the matching
#: documents.
REVIEW_STATUSES: tuple[ReviewStatus, ...] = (
    ReviewStatus.BELUM_DIMULAI,
    ReviewStatus.SEDANG_BERJALAN,
    ReviewStatus.SELESAI,
)

#: The three Risk_Classification flags, in display order (Kebutuhan 20.2).
RISK_FLAGS: tuple[RiskClassification, ...] = (
    RiskClassification.RED_FLAG,
    RiskClassification.YELLOW_FLAG,
    RiskClassification.GREEN_FLAG,
)

#: Risk_Classification values that are an *open* (unresolved) compliance issue
#: when their Finding is not yet validated (Kebutuhan 20.4).
_OPEN_ISSUE_FLAGS: frozenset[RiskClassification] = frozenset(
    {RiskClassification.RED_FLAG, RiskClassification.YELLOW_FLAG}
)

#: Seconds in an hour — turnaround is reported in hours (Kebutuhan 20.3).
_SECONDS_PER_HOUR = 3600.0


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KpiFilters:
    """The active Dashboard filters (Kebutuhan 20.5).

    - ``date_from`` / ``date_to`` — inclusive bounds on a Contract_Document's
      ``upload_timestamp``; either may be omitted for an open-ended range.
    - ``document_category`` — restrict to a single Document_Category.
    - ``review_status`` — restrict to a single review status.

    An all-``None`` instance (:meth:`empty`) matches every Contract_Document, so
    the unfiltered Dashboard aggregates over the whole corpus.
    """

    date_from: datetime.datetime | None = None
    date_to: datetime.datetime | None = None
    document_category: str | None = None
    review_status: ReviewStatus | None = None

    @classmethod
    def empty(cls) -> KpiFilters:
        """Return the no-op filter set that matches every Contract_Document."""
        return cls()

    def matches(self, contract: ContractDocument) -> bool:
        """True iff ``contract`` satisfies every active filter (Kebutuhan 20.5)."""
        upload = contract.upload_timestamp
        if self.date_from is not None and upload is not None:
            if _as_aware(upload) < _as_aware(self.date_from):
                return False
        if self.date_to is not None and upload is not None:
            if _as_aware(upload) > _as_aware(self.date_to):
                return False
        if self.document_category is not None:
            if contract.document_category != self.document_category:
                return False
        if self.review_status is not None:
            if str(contract.review_status) != self.review_status.value:
                return False
        return True


def _as_aware(value: datetime.datetime) -> datetime.datetime:
    """Normalise a datetime to UTC-aware for safe comparison.

    A naive datetime (no tzinfo) is assumed to be GMT+7 (Asia/Jakarta), the
    application display timezone, as that is what a user typing a date means. This lets the date-range
    filter compare stored (tz-aware) ``upload_timestamp`` values against either
    aware or naive filter bounds without raising.
    """
    if value.tzinfo is None:
        from app.timezone import DISPLAY_TIMEZONE

        return value.replace(tzinfo=DISPLAY_TIMEZONE).astimezone(datetime.UTC)
    return value.astimezone(datetime.UTC)


# ---------------------------------------------------------------------------
# Result DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StatusCount:
    """The Contract_Document count for one review status (Kebutuhan 20.1)."""

    status: ReviewStatus
    count: int


@dataclass(frozen=True, slots=True)
class RiskDistributionItem:
    """The Clause count and percentage for one risk flag (Kebutuhan 20.2).

    ``percentage`` is the share of evaluated Clauses carrying this flag, rounded
    so the three items sum to exactly 100.0 (Property 18).
    """

    risk_classification: RiskClassification
    count: int
    percentage: float


@dataclass(frozen=True, slots=True)
class OpenComplianceIssue:
    """An unresolved Red_Flag / Yellow_Flag issue (Kebutuhan 20.4).

    Identifies the Contract_Document and the Clause the issue concerns so the
    Dashboard can list and navigate to each open compliance issue.
    """

    contract_id: uuid.UUID
    contract_name: str
    clause_id: uuid.UUID
    clause_order_index: int
    clause_node_path: str
    risk_classification: RiskClassification
    finding_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class DashboardKpi:
    """The aggregate Dashboard KPI result (Kebutuhan 20.1–20.5, 20.7, 20.8).

    When :attr:`has_data` is ``False`` no Contract_Document matched the active
    filters: the metric fields are empty / ``None`` and the Dashboard states
    "tidak ada data" instead of showing numeric values (Kebutuhan 20.8).

    - ``matched_document_count`` — number of Contract_Documents the metrics were
      computed over (the filtered subset).
    - ``status_counts`` — the per-status Contract_Document counts (Kebutuhan 20.1).
    - ``risk_distribution`` — the per-flag Clause counts + percentages summing to
      100% (Kebutuhan 20.2).
    - ``evaluated_clause_count`` — the number of evaluated Clauses the risk
      distribution partitions.
    - ``average_turnaround_hours`` — mean upload→Selesai hours over completed
      documents, or ``None`` when none have completed (Kebutuhan 20.3).
    - ``completed_document_count`` — how many completed documents contributed to
      the turnaround average.
    - ``open_compliance_issues`` — the unresolved Red/Yellow issues (Kebutuhan 20.4).
    """

    filters: KpiFilters
    has_data: bool
    matched_document_count: int = 0
    status_counts: list[StatusCount] = field(default_factory=list)
    risk_distribution: list[RiskDistributionItem] = field(default_factory=list)
    evaluated_clause_count: int = 0
    average_turnaround_hours: float | None = None
    completed_document_count: int = 0
    open_compliance_issues: list[OpenComplianceIssue] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Lookup seam (injectable so the service stays fake-session friendly)
# ---------------------------------------------------------------------------


class KpiFetcher(Protocol):
    """Resolves the Contract_Documents (with Clauses + Findings) the KPI reads."""

    def all_contracts(self) -> Sequence[ContractDocument]: ...


class SessionKpiFetcher:
    """Default :class:`KpiFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def all_contracts(self) -> Sequence[ContractDocument]:
        return self._session.query(ContractDocument).all()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_validated(finding: object) -> bool:
    """True iff a Finding has been validated by a User (not an open issue).

    An open compliance issue is a Red/Yellow Finding that is *unresolved* — its
    ``validation_status`` is still ``none``. Any accepted / rejected /
    needs-revision Finding has been acted on and is no longer open
    (Kebutuhan 20.4).
    """
    from app.models.enums import FindingValidationStatus

    return str(getattr(finding, "validation_status", "")) != (
        FindingValidationStatus.NONE.value
    )


def _finding_of(clause: Clause) -> object | None:
    """Return the Clause's single Finding (or ``None`` when not yet evaluated)."""
    return getattr(clause, "finding", None)


def _percentages(counts: Sequence[int], *, precision: int) -> list[float]:
    """Round each share of ``counts`` so the percentages sum to exactly 100.0.

    Uses the largest-remainder (Hamilton) method: each value is rounded down to
    ``precision`` decimals, then the leftover needed to reach 100.0 is handed to
    the entries with the largest fractional remainders. With a non-zero total
    the result always sums to exactly 100.0 at the given precision
    (Kebutuhan 20.2 / Property 18). An all-zero total yields all-zero shares.
    """
    total = sum(counts)
    if total <= 0:
        return [0.0 for _ in counts]

    scale = 10**precision
    # Exact percentage * scale for each bucket (as a float share of 100).
    raw = [c / total * 100 * scale for c in counts]
    floored = [int(r) for r in raw]
    remainder = round(100 * scale) - sum(floored)

    # Distribute the remaining units to the largest fractional parts.
    order = sorted(
        range(len(counts)),
        key=lambda i: (raw[i] - floored[i], counts[i]),
        reverse=True,
    )
    for k in range(remainder):
        floored[order[k % len(order)]] += 1

    return [v / scale for v in floored]


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build the Audit_Log :class:`Actor` for the KPI computation (Kebutuhan 20.7)."""
    if user is None:
        return Actor(component=_ACTOR_COMPONENT)

    user_uuid: uuid.UUID | None = None
    if user.user_id is not None:
        try:
            user_uuid = uuid.UUID(str(user.user_id))
        except (ValueError, TypeError):
            user_uuid = None
    role: UserRole | None = next(iter(user.roles), None)
    return Actor(user_id=user_uuid, role=role, component=_ACTOR_COMPONENT)


def _filters_snapshot(filters: KpiFilters) -> dict[str, object | None]:
    """A JSON-serialisable snapshot of the active filters for the Audit_Log."""
    return {
        "date_from": filters.date_from.isoformat() if filters.date_from else None,
        "date_to": filters.date_to.isoformat() if filters.date_to else None,
        "document_category": filters.document_category,
        "review_status": (
            filters.review_status.value if filters.review_status else None
        ),
    }


# ---------------------------------------------------------------------------
# Compute the aggregate KPI metrics
# ---------------------------------------------------------------------------


def compute_kpi(
    session: Session | None,
    *,
    filters: KpiFilters | None = None,
    fetcher: KpiFetcher | None = None,
    user: AuthenticatedUser | None = None,
    audit: bool = True,
    percent_precision: int = DEFAULT_PERCENT_PRECISION,
) -> DashboardKpi:
    """Compute the aggregate Dashboard KPI metrics (Kebutuhan 20.1–20.5, 20.7, 20.8).

    Loads every Contract_Document (with its Clauses and Findings), restricts to
    those matching the active ``filters`` (Kebutuhan 20.5), and aggregates:

    - **status_counts** — Contract_Document count per review status (20.1);
    - **risk_distribution** — Clause count + percentage per Red/Yellow/Green,
      the percentages summing to exactly 100.0 (20.2 / Property 18);
    - **average_turnaround_hours** — mean upload→Selesai hours over completed
      documents, ``None`` when none completed (20.3);
    - **open_compliance_issues** — every unresolved Red/Yellow Finding,
      identified by its Contract_Document and Clause (20.4).

    When no Contract_Document matches the filters the result carries
    ``has_data=False`` and *no* numeric values, so the Dashboard shows "tidak ada
    data" (Kebutuhan 20.8).

    Every value is derived from the analysis records (review status, turnaround
    timestamps, per-Clause Findings), so each is traceable to its source; when
    ``audit`` is true the computation is recorded to the append-only Audit_Log
    with the active filter snapshot and the resulting counts (Kebutuhan 20.7).
    """
    filters = filters or KpiFilters.empty()
    fetcher = fetcher or SessionKpiFetcher(session)  # type: ignore[arg-type]

    matched = [c for c in fetcher.all_contracts() if filters.matches(c)]

    # No matching document → state "tidak ada data" with no numeric values (20.8).
    if not matched:
        result = DashboardKpi(filters=filters, has_data=False)
        if audit and session is not None:
            _record_computation(session, filters=filters, result=result, user=user)
        return result

    status_counts = _status_counts(matched)
    risk_counts, evaluated = _risk_counts(matched)
    risk_distribution = _risk_distribution(risk_counts, precision=percent_precision)
    avg_turnaround, completed = _turnaround(matched)
    open_issues = _open_compliance_issues(matched)

    result = DashboardKpi(
        filters=filters,
        has_data=True,
        matched_document_count=len(matched),
        status_counts=status_counts,
        risk_distribution=risk_distribution,
        evaluated_clause_count=evaluated,
        average_turnaround_hours=avg_turnaround,
        completed_document_count=completed,
        open_compliance_issues=open_issues,
    )

    if audit and session is not None:
        _record_computation(session, filters=filters, result=result, user=user)

    return result


def _status_counts(contracts: Iterable[ContractDocument]) -> list[StatusCount]:
    """Count Contract_Documents per review status (Kebutuhan 20.1).

    Every document falls in exactly one status bucket, so the counts partition
    the matching documents. Statuses with no documents are reported as 0 so the
    three canonical buckets are always present.
    """
    tally: dict[ReviewStatus, int] = dict.fromkeys(REVIEW_STATUSES, 0)
    for contract in contracts:
        try:
            status = ReviewStatus(str(contract.review_status))
        except ValueError:
            continue
        tally[status] += 1
    return [StatusCount(status=s, count=tally[s]) for s in REVIEW_STATUSES]


def _risk_counts(
    contracts: Iterable[ContractDocument],
) -> tuple[dict[RiskClassification, int], int]:
    """Count evaluated Clauses per risk flag across the matching documents.

    Only Clauses carrying a Finding are evaluated; each contributes to exactly
    one flag bucket, so the three counts partition the evaluated Clauses
    (Property 18). Returns ``(counts, evaluated_total)``.
    """
    tally: dict[RiskClassification, int] = dict.fromkeys(RISK_FLAGS, 0)
    evaluated = 0
    for contract in contracts:
        for clause in contract.clauses:
            finding = _finding_of(clause)
            if finding is None:
                continue
            try:
                flag = RiskClassification(str(finding.risk_classification))
            except ValueError:
                continue
            tally[flag] += 1
            evaluated += 1
    return tally, evaluated


def _risk_distribution(
    counts: dict[RiskClassification, int], *, precision: int
) -> list[RiskDistributionItem]:
    """Build the per-flag distribution with percentages summing to 100 (20.2)."""
    ordered = [counts[f] for f in RISK_FLAGS]
    percentages = _percentages(ordered, precision=precision)
    return [
        RiskDistributionItem(
            risk_classification=flag,
            count=counts[flag],
            percentage=percentages[i],
        )
        for i, flag in enumerate(RISK_FLAGS)
    ]


def _turnaround(
    contracts: Iterable[ContractDocument],
) -> tuple[float | None, int]:
    """Average upload→Selesai turnaround in hours over completed documents (20.3).

    A document contributes only when it has completed — its ``review_status`` is
    Selesai *and* it carries both an ``upload_timestamp`` and a
    ``completed_timestamp``. Returns ``(average_hours, contributing_count)``;
    the average is ``None`` when no document has completed.
    """
    durations: list[float] = []
    for contract in contracts:
        if str(contract.review_status) != ReviewStatus.SELESAI.value:
            continue
        upload = contract.upload_timestamp
        completed = contract.completed_timestamp
        if upload is None or completed is None:
            continue
        delta = _as_aware(completed) - _as_aware(upload)
        durations.append(delta.total_seconds() / _SECONDS_PER_HOUR)

    if not durations:
        return None, 0
    return sum(durations) / len(durations), len(durations)


def _open_compliance_issues(
    contracts: Iterable[ContractDocument],
) -> list[OpenComplianceIssue]:
    """List every unresolved Red/Yellow Finding by document + Clause (20.4)."""
    issues: list[OpenComplianceIssue] = []
    for contract in contracts:
        for clause in sorted(contract.clauses, key=lambda c: c.order_index):
            finding = _finding_of(clause)
            if finding is None:
                continue
            try:
                flag = RiskClassification(str(finding.risk_classification))
            except ValueError:
                continue
            if flag not in _OPEN_ISSUE_FLAGS:
                continue
            if _is_validated(finding):
                continue
            issues.append(
                OpenComplianceIssue(
                    contract_id=contract.id,
                    contract_name=contract.nama_file,
                    clause_id=clause.id,
                    clause_order_index=clause.order_index,
                    clause_node_path=clause.node_path,
                    risk_classification=flag,
                    finding_id=finding.id,
                )
            )
    return issues


def _record_computation(
    session: Session,
    *,
    filters: KpiFilters,
    result: DashboardKpi,
    user: AuthenticatedUser | None,
) -> None:
    """Record the KPI computation to the append-only Audit_Log (Kebutuhan 20.7).

    Captures the active filter snapshot plus the resulting headline counts so
    the Dashboard read — and the subset it aggregated over — is traceable. The
    append flushes within the caller's session; the caller owns the commit.
    """
    append(
        session,
        AuditLogEntry(
            event_type=EVENT_KPI_COMPUTED,
            actor=_actor_for(user),
            resource_ref="dashboard:kpi",
            new_value={
                "filters": _filters_snapshot(filters),
                "has_data": result.has_data,
                "matched_document_count": result.matched_document_count,
                "evaluated_clause_count": result.evaluated_clause_count,
                "open_compliance_issue_count": len(result.open_compliance_issues),
            },
        ),
    )


__all__ = [
    "DEFAULT_PERCENT_PRECISION",
    "EVENT_KPI_COMPUTED",
    "RISK_FLAGS",
    "REVIEW_STATUSES",
    "DashboardKpi",
    "KpiFetcher",
    "KpiFilters",
    "OpenComplianceIssue",
    "RiskDistributionItem",
    "SessionKpiFetcher",
    "StatusCount",
    "compute_kpi",
]
