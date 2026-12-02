"""Tests for the Audit_Log model, immutability enforcement, and repository.

Task 3.1 scope. These tests run without a live PostgreSQL instance:

- The application-layer immutability guards (SQLAlchemy ``before_update`` /
  ``before_delete`` listeners and the bulk ``do_orm_execute`` guard) are
  exercised by invoking the guard callables directly and asserting they raise
  :class:`AuditLogImmutableError` (Kebutuhan 22.4, 22.5). The DB-layer trigger
  that backs these guards is verified separately via the Alembic offline SQL
  (see migration 0004; requires PostgreSQL to execute).
- The repository :func:`append` is exercised with a fake Session that records
  ``add`` / ``flush``, asserting it writes exactly one row with the mapped
  fields and returns ``{"entry_id": ...}`` (Kebutuhan 22.1–22.3), and that a
  flush failure propagates so the caller can reject the originating event
  (Kebutuhan 22.6).
- The retention policy accessor enforces the ≥2555-day floor (Kebutuhan 22.7).
"""

from __future__ import annotations

import uuid

import pytest

from app.models.audit_log import (
    AUDIT_LOG_MIN_RETENTION_DAYS,
    AuditLog,
    AuditLogImmutableError,
    _reject_delete,
    _reject_update,
    get_audit_log_retention_days,
)
from app.services.audit_log import Actor, AuditLogEntry, append

# ---------------------------------------------------------------------------
# Application-layer immutability (Kebutuhan 22.4, 22.5)
# ---------------------------------------------------------------------------


def test_before_update_listener_rejects_modification():
    target = AuditLog(event_type="x", resource_ref="r")
    target.id = uuid.uuid4()
    with pytest.raises(AuditLogImmutableError):
        _reject_update(mapper=None, connection=None, target=target)


def test_before_delete_listener_rejects_deletion():
    target = AuditLog(event_type="x", resource_ref="r")
    target.id = uuid.uuid4()
    with pytest.raises(AuditLogImmutableError):
        _reject_delete(mapper=None, connection=None, target=target)


class _FakeORMExecuteState:
    """Minimal stand-in for SQLAlchemy's ORMExecuteState."""

    def __init__(self, *, is_update=False, is_delete=False, mappers=()):
        self.is_update = is_update
        self.is_delete = is_delete
        self.all_mappers = list(mappers)


class _FakeMapper:
    def __init__(self, cls):
        self.class_ = cls


def _bulk_guard(state):
    # Import inside to grab the module-level listener function under test.
    from app.models.audit_log import _block_bulk_audit_log_mutations

    return _block_bulk_audit_log_mutations(state)


def test_bulk_delete_on_audit_log_is_blocked():
    state = _FakeORMExecuteState(is_delete=True, mappers=[_FakeMapper(AuditLog)])
    with pytest.raises(AuditLogImmutableError):
        _bulk_guard(state)


def test_bulk_update_on_audit_log_is_blocked():
    state = _FakeORMExecuteState(is_update=True, mappers=[_FakeMapper(AuditLog)])
    with pytest.raises(AuditLogImmutableError):
        _bulk_guard(state)


def test_bulk_mutation_on_other_model_is_allowed():
    class _Other:
        pass

    state = _FakeORMExecuteState(is_delete=True, mappers=[_FakeMapper(_Other)])
    # No exception: the guard only targets AuditLog.
    assert _bulk_guard(state) is None


def test_non_mutating_statement_is_ignored():
    state = _FakeORMExecuteState(mappers=[_FakeMapper(AuditLog)])
    assert _bulk_guard(state) is None


# ---------------------------------------------------------------------------
# Repository append (Kebutuhan 22.1–22.3, 22.6)
# ---------------------------------------------------------------------------


class _FakeSession:
    """Records add/flush and simulates the server-generated id on flush."""

    def __init__(self, *, fail_on_flush: bool = False):
        self.added: list[object] = []
        self.flushed = 0
        self._fail_on_flush = fail_on_flush

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        self.flushed += 1
        if self._fail_on_flush:
            raise RuntimeError("simulated write failure")
        # Emulate the DB server default populating the PK on flush.
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()


def test_append_writes_one_entry_and_returns_entry_id():
    session = _FakeSession()
    user_id = uuid.uuid4()
    result = append(
        session,
        AuditLogEntry(
            event_type="contract.uploaded",
            actor=Actor(user_id=user_id),
            resource_ref=f"contract_document:{uuid.uuid4()}",
            previous_value=None,
            new_value={"review_status": "Sedang Berjalan"},
        ),
    )

    assert session.flushed == 1
    assert len(session.added) == 1
    record = session.added[0]
    assert isinstance(record, AuditLog)
    assert record.event_type == "contract.uploaded"
    assert record.actor_user_id == user_id
    assert record.actor_component is None
    assert record.new_value == {"review_status": "Sedang Berjalan"}
    assert result == {"entry_id": record.id}


def test_append_maps_component_actor_and_role():
    from app.models.enums import UserRole

    session = _FakeSession()
    append(
        session,
        AuditLogEntry(
            event_type="analysis.completed",
            actor=Actor(component="Analysis_Engine"),
            resource_ref="contract_document:abc",
        ),
    )
    record = session.added[0]
    assert record.actor_component == "Analysis_Engine"
    assert record.actor_user_id is None
    assert record.actor_role is None

    session2 = _FakeSession()
    append(
        session2,
        AuditLogEntry(
            event_type="finding.validated",
            actor=Actor(user_id=uuid.uuid4(), role=UserRole.LEGAL_REVIEWER),
            resource_ref="finding:1",
        ),
    )
    assert session2.added[0].actor_role == UserRole.LEGAL_REVIEWER.value


def test_append_propagates_write_failure_for_event_rejection():
    # Kebutuhan 22.6: a failed Audit_Log write must surface so the caller can
    # roll back and reject the originating event.
    session = _FakeSession(fail_on_flush=True)
    with pytest.raises(RuntimeError):
        append(
            session,
            AuditLogEntry(
                event_type="contract.uploaded",
                actor=Actor(user_id=uuid.uuid4()),
                resource_ref="contract_document:x",
            ),
        )


# ---------------------------------------------------------------------------
# Retention policy (Kebutuhan 22.7)
# ---------------------------------------------------------------------------


def test_retention_floor_constant():
    assert AUDIT_LOG_MIN_RETENTION_DAYS == 2555


def test_retention_accessor_enforces_floor(monkeypatch):
    from app import config

    # Lowering configuration must never drop below the 2555-day floor.
    monkeypatch.setattr(
        config,
        "get_settings",
        lambda: config.Settings(audit_log_retention_days=10),
    )
    # app.models.audit_log imported get_settings by name; patch there too.
    import app.models.audit_log as audit_log_mod

    monkeypatch.setattr(
        audit_log_mod,
        "get_settings",
        lambda: config.Settings(audit_log_retention_days=10),
    )
    assert get_audit_log_retention_days() >= AUDIT_LOG_MIN_RETENTION_DAYS


def test_retention_accessor_returns_configured_when_above_floor(monkeypatch):
    import app.models.audit_log as audit_log_mod
    from app import config

    monkeypatch.setattr(
        audit_log_mod,
        "get_settings",
        lambda: config.Settings(audit_log_retention_days=4000),
    )
    assert get_audit_log_retention_days() == 4000
