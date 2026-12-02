"""ORM model for Audit_Log Entry (Kebutuhan 22).

An append-only, immutable record of User and system actions (design.md Data
Models — Audit_Log Entry). Every material action across both the knowledge and
review flows writes one entry (Kebutuhan 22.1–22.3).

Data model (design.md):

| Field          | Tipe                          | Keterangan                       |
|----------------|-------------------------------|----------------------------------|
| entry_id       | UUID                          | Identifier unik entri            |
| event_type     | string                        | Tipe event                       |
| actor          | {user_id?, role?, component?} | User atau komponen yang bertindak|
| resource_ref   | string                        | Resource terdampak               |
| previous_value | json?                         | Nilai sebelumnya (bila relevan)  |
| new_value      | json?                         | Nilai baru (bila relevan)        |
| timestamp      | timestamp(ms)                 | Presisi milidetik                |

Modelling choices:

- ``entry_id`` is the UUID primary key (reusing :class:`UUIDPrimaryKeyMixin`,
  which emits a unique, server-generated ``gen_random_uuid()``).
- The composite ``actor`` is flattened into three nullable columns
  (``actor_user_id``, ``actor_role``, ``actor_component``) rather than a single
  JSONB blob. Flat columns keep the actor queryable/indexable (the KPI and
  audit-report features in later tasks read the Audit_Log by actor) and make
  the "user or component" distinction explicit: a User action sets
  ``actor_user_id`` (+ optional ``actor_role``); a system/component action sets
  ``actor_component`` (e.g. "Analysis_Engine", "Legal_Knowledge_API").
- ``previous_value`` / ``new_value`` are nullable ``JSONB`` so structured
  before/after snapshots can be stored when relevant (Kebutuhan 22.3) without
  imposing a schema.
- ``timestamp`` is ``TIMESTAMP(timezone=True, precision=3)`` — millisecond
  precision as required by Kebutuhan 22.1/22.2/22.3, matching the convention
  used by Contract_Document timestamps.

Storage properties (enforced elsewhere in this module and in migration 0004):

- **Append-only / immutable** (Kebutuhan 22.4, 22.5): UPDATE and DELETE are
  rejected. Defence in depth — SQLAlchemy ``before_update`` / ``before_delete``
  event listeners raise :class:`AuditLogImmutableError` at the application
  layer, and a PL/pgSQL trigger raises an exception at the database layer.
- **Write-failure contract** (Kebutuhan 22.6): writing an entry is done via the
  repository's ``append`` (app/services/audit_log.py), which raises on failure
  so the originating transaction can be rolled back and the originating event
  rejected. See that module for the full contract.
- **Retention** (Kebutuhan 22.7): entries are retained for at least
  ``AUDIT_LOG_MIN_RETENTION_DAYS`` (2555) days. This is a *minimum-retention
  schema policy*: the Audit_Log is append-only, so the system never deletes
  entries. No purge job exists or should exist.
"""

from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import String
from sqlalchemy import event as sa_event
from sqlalchemy import func as sa_func
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.config import get_settings
from app.db import Base
from app.models.enums import USER_ROLE_ENUM
from app.models.mixins import UUIDPrimaryKeyMixin

#: Minimum retention period for every Audit_Log entry (Kebutuhan 22.7).
#:
#: This is a schema/configuration *policy constant*, not an eviction schedule.
#: The Audit_Log is append-only — entries are never deleted — so the minimum
#: retention is satisfied trivially by never purging. The value mirrors
#: ``settings.audit_log_retention_days`` (default 2555) and is surfaced here as
#: a named constant so callers and reviewers can assert the policy.
AUDIT_LOG_MIN_RETENTION_DAYS = 2555


def get_audit_log_retention_days() -> int:
    """Return the configured minimum Audit_Log retention in days (≥2555).

    Reads ``settings.audit_log_retention_days`` and never returns a value below
    :data:`AUDIT_LOG_MIN_RETENTION_DAYS`, so the Kebutuhan 22.7 floor holds even
    if configuration is lowered.
    """
    configured = get_settings().audit_log_retention_days
    return max(configured, AUDIT_LOG_MIN_RETENTION_DAYS)


class AuditLogImmutableError(Exception):
    """Raised when an UPDATE or DELETE is attempted on an Audit_Log entry.

    The Audit_Log is append-only (Kebutuhan 22.4). Any attempt to modify or
    delete an existing entry MUST be rejected with an immutability error while
    leaving the entry unchanged (Kebutuhan 22.5). This is raised by the
    application-layer SQLAlchemy event listeners below; the database trigger
    created in migration 0004 raises the equivalent error as defence in depth.
    """


class AuditLog(UUIDPrimaryKeyMixin, Base):
    """An append-only Audit_Log entry (Kebutuhan 22).

    The inherited ``id`` column is the entry's unique identifier (``entry_id``
    in the design's Data Models table).
    """

    __tablename__ = "audit_log"

    # -- Event -------------------------------------------------------------
    event_type: Mapped[str] = mapped_column(String, nullable=False)

    # -- Actor (flattened {user_id?, role?, component?}) -------------------
    # A User action sets actor_user_id (and optionally actor_role); a
    # system/component action sets actor_component. All three are nullable so
    # either kind of actor can be represented.
    actor_user_id: Mapped[Any] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    actor_role: Mapped[str | None] = mapped_column(USER_ROLE_ENUM, nullable=True)
    actor_component: Mapped[str | None] = mapped_column(String, nullable=True)

    # -- Resource ----------------------------------------------------------
    resource_ref: Mapped[str] = mapped_column(String, nullable=False)

    # -- Before/after values (optional structured snapshots) ---------------
    previous_value: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any | None] = mapped_column(JSONB, nullable=True)

    # -- Timestamp (millisecond precision; Kebutuhan 22.1/22.2/22.3) -------
    timestamp: Mapped[datetime.datetime] = mapped_column(
        TIMESTAMP(timezone=True, precision=3),
        nullable=False,
        server_default=sa_func.now(),
    )


# ---------------------------------------------------------------------------
# Application-layer immutability enforcement (Kebutuhan 22.4, 22.5)
#
# SQLAlchemy mapper event listeners reject any flush that would UPDATE or
# DELETE an existing Audit_Log row. This is the first line of defence; the
# PL/pgSQL trigger in migration 0004 is the second (and protects against writes
# that bypass the ORM). Both raise an immutability error and leave the row
# unchanged.
# ---------------------------------------------------------------------------


def _reject_update(mapper: Any, connection: Any, target: AuditLog) -> None:
    raise AuditLogImmutableError(
        "Audit_Log entries are append-only and cannot be modified "
        f"(attempted UPDATE on entry {target.id!r})."
    )


def _reject_delete(mapper: Any, connection: Any, target: AuditLog) -> None:
    raise AuditLogImmutableError(
        "Audit_Log entries are append-only and cannot be deleted "
        f"(attempted DELETE on entry {target.id!r})."
    )


sa_event.listen(AuditLog, "before_update", _reject_update)
sa_event.listen(AuditLog, "before_delete", _reject_delete)


def _reject_bulk_delete(*args: Any, **kwargs: Any) -> None:
    """Reject ORM-level bulk DELETE on the Audit_Log (``Query.delete()``).

    Per-instance ``before_delete`` does not fire for bulk ``Query.delete()`` /
    ``Session.execute(delete(AuditLog))``, so block it explicitly too.
    """
    raise AuditLogImmutableError(
        "Audit_Log entries are append-only and cannot be bulk-deleted."
    )


def _reject_bulk_update(*args: Any, **kwargs: Any) -> None:
    """Reject ORM-level bulk UPDATE on the Audit_Log (``Query.update()``)."""
    raise AuditLogImmutableError(
        "Audit_Log entries are append-only and cannot be bulk-updated."
    )


@sa_event.listens_for(Session, "do_orm_execute")
def _block_bulk_audit_log_mutations(orm_execute_state: Any) -> None:
    """Block bulk UPDATE/DELETE statements targeting the Audit_Log.

    Covers ``session.execute(update(AuditLog)...)`` /
    ``session.execute(delete(AuditLog)...)`` and the legacy
    ``Query.update()`` / ``Query.delete()`` paths, which do not emit the
    per-instance ``before_update`` / ``before_delete`` events.
    """
    if not (orm_execute_state.is_update or orm_execute_state.is_delete):
        return
    for mapper in orm_execute_state.all_mappers:
        if mapper.class_ is AuditLog:
            if orm_execute_state.is_delete:
                _reject_bulk_delete()
            else:
                _reject_bulk_update()
