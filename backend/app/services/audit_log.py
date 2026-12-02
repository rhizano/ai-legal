"""Audit_Log repository — the append-only write path (Kebutuhan 22).

This module is the single, convenient entry point every other component
(Ingestion_Engine, Analysis_Engine, Legal_Knowledge_API client, Dashboard,
Approval, Export, ...) uses to record a material action to the Audit_Log.

Public surface:

- :class:`AuditLogEntry` — a lightweight, typed input DTO describing one entry
  (event_type, actor, resource_ref, optional previous/new values).
- :func:`append` — persist exactly one append-only entry and return
  ``{"entry_id": <uuid>}``.

Immutability (Kebutuhan 22.4, 22.5)
-----------------------------------
This repository only ever INSERTs. Modification/deletion of existing entries is
rejected by the application-layer event listeners and the database trigger (see
``app.models.audit_log`` and migration 0004); there is deliberately no update or
delete function here.

Write-failure contract (Kebutuhan 22.6)
---------------------------------------
``append`` writes within the caller's session and **flushes** so any write
failure surfaces immediately as an exception rather than being deferred to a
later commit. On failure it does NOT swallow the error: the exception
propagates so the caller can roll back its transaction and **reject the
originating event**, preserving the pre-event state. The recommended pattern is
to perform the domain mutation and the ``append`` in the *same* transaction:

    def upload_contract(session, ...):
        contract = ContractDocument(...)
        session.add(contract)
        session.flush()  # obtain contract.id
        append(
            session,
            AuditLogEntry(
                event_type="contract.uploaded",
                actor=Actor(user_id=user.id, role=UserRole.LEGAL_REVIEWER),
                resource_ref=f"contract_document:{contract.id}",
            ),
        )
        session.commit()   # both the contract and the log entry, atomically

    # If append() raised, the enclosing transaction is rolled back and neither
    # the contract nor the log entry is persisted — the originating event is
    # rejected and pre-event state is preserved (Kebutuhan 22.6).

Retention (Kebutuhan 22.7)
--------------------------
Entries are retained for at least 2555 days. Because the log is append-only,
this is satisfied by never deleting; see ``app.models.audit_log`` for the policy
constant. This module provides no purge/eviction function by design.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.enums import UserRole


@dataclass(frozen=True, slots=True)
class Actor:
    """The actor of an audited action — a User, a system component, or both.

    Mirrors the design's ``actor {user_id?, role?, component?}``. Provide
    ``user_id`` (optionally with ``role``) for a User-originated action, or
    ``component`` (e.g. ``"Analysis_Engine"``) for a system-originated action.
    At least one of ``user_id`` / ``component`` should be set so the actor is
    identifiable, but all fields are optional to match the data model.
    """

    user_id: uuid.UUID | None = None
    role: UserRole | None = None
    component: str | None = None


@dataclass(frozen=True, slots=True)
class AuditLogEntry:
    """Input DTO for :func:`append` — one append-only Audit_Log entry.

    - ``event_type`` — the kind of event, e.g. ``"contract.uploaded"``,
      ``"analysis.completed"``, ``"regulation.status_changed"``.
    - ``actor`` — who/what performed the action (:class:`Actor`).
    - ``resource_ref`` — the affected resource, e.g.
      ``"contract_document:<uuid>"``.
    - ``previous_value`` / ``new_value`` — optional structured before/after
      snapshots (Kebutuhan 22.3); any JSON-serialisable value.
    """

    event_type: str
    actor: Actor
    resource_ref: str
    previous_value: Any | None = field(default=None)
    new_value: Any | None = field(default=None)


def append(session: Session, entry: AuditLogEntry) -> dict[str, uuid.UUID]:
    """Append one immutable entry to the Audit_Log and return its id.

    Writes exactly one row with a unique ``entry_id``, the given ``event_type``,
    actor, ``resource_ref``, optional previous/new values, and a
    millisecond-precision ``timestamp`` (server default ``now()``)
    (Kebutuhan 22.1–22.3).

    The insert is flushed within the caller's ``session`` so a write failure is
    raised immediately (Kebutuhan 22.6). The function does NOT commit — the
    caller commits so the audited domain change and its log entry succeed or
    fail together. If the flush raises, the exception propagates unchanged so
    the caller can roll back and reject the originating event.

    Returns ``{"entry_id": <uuid>}`` for the newly created entry.
    """
    role_value = entry.actor.role.value if entry.actor.role is not None else None

    record = AuditLog(
        event_type=entry.event_type,
        actor_user_id=entry.actor.user_id,
        actor_role=role_value,
        actor_component=entry.actor.component,
        resource_ref=entry.resource_ref,
        previous_value=entry.previous_value,
        new_value=entry.new_value,
    )
    session.add(record)
    # Flush (not commit) so the INSERT is sent now: a failure surfaces here and
    # populates the server-generated id. The caller owns the commit boundary.
    session.flush()
    return {"entry_id": record.id}
