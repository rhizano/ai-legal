"""Contract_Document lifecycle operations beyond upload/analyze — deletion.

Deleting a Contract_Document removes the uploaded contract and **all** data
derived from it: its Clauses, each Clause's Finding, the Findings' Citations,
the Clauses' Redlines (and their Citations), and any role assignments scoped to
the contract. Every one of those foreign keys is declared ``ON DELETE CASCADE``
(see the models / migration 0003), so a single ``DELETE`` of the
``contract_documents`` row cascades to all of them in one transaction.

The original uploaded file lives in object storage (``file_ref``), outside the
database, so it is removed separately on a best-effort basis — a storage miss
never blocks the record deletion.

An ``contract.deleted`` Audit_Log entry is appended **before** the row is
removed (the audit trail is retained independently — ``audit_log.resource_ref``
is a plain string with no FK, Kebutuhan 22.7), capturing what was removed.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.enums import UserRole
from app.models.finding import Finding
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.object_storage import ObjectStorage, get_object_storage

_ACTOR_COMPONENT = "Contract_Lifecycle"
EVENT_CONTRACT_DELETED = "contract.deleted"


class ContractNotFoundError(Exception):
    """Raised when the Contract_Document to delete does not exist."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        self.contract_id = contract_id
        super().__init__(f"Contract_Document {contract_id} tidak ditemukan.")


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log actor for the deletion (User when known, else component)."""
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


def delete_contract(
    session: Session,
    *,
    contract_id: uuid.UUID,
    user: AuthenticatedUser | None = None,
    storage: ObjectStorage | None = None,
) -> dict[str, int]:
    """Delete a Contract_Document and all data derived from it (cascade).

    Steps, in order:

    1. Load the contract; raise :class:`ContractNotFoundError` (→ 404) if absent.
    2. Count the dependent rows (Clauses / Findings) for the audit snapshot and
       the caller's confirmation message.
    3. Append a ``contract.deleted`` Audit_Log entry describing what is removed.
    4. Delete the ``contract_documents`` row; the ``ON DELETE CASCADE`` foreign
       keys remove the Clauses, Findings, Citations, Redlines, and scoped role
       assignments in the same transaction.
    5. Commit, then best-effort remove the original file from object storage.

    Returns a small summary (``clauses`` / ``findings`` removed) for the caller.
    The whole DB mutation + audit entry commit atomically; if any step before
    the commit raises, nothing is deleted.
    """
    contract = session.get(ContractDocument, contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    clause_count = int(
        session.execute(
            select(func.count())
            .select_from(Clause)
            .where(Clause.contract_id == contract_id)
        ).scalar_one()
    )
    finding_count = int(
        session.execute(
            select(func.count())
            .select_from(Finding)
            .join(Clause, Finding.clause_id == Clause.id)
            .where(Clause.contract_id == contract_id)
        ).scalar_one()
    )
    file_ref = contract.file_ref
    nama_file = contract.nama_file

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_CONTRACT_DELETED,
            actor=_actor_for(user),
            resource_ref=f"contract_document:{contract_id}",
            previous_value={
                "nama_file": nama_file,
                "clauses": clause_count,
                "findings": finding_count,
            },
        ),
    )

    session.delete(contract)
    session.commit()

    # The DB rows (and their cascades) are gone; now free the original file.
    # A miss or failure here is non-fatal — the document is already deleted.
    active_storage = storage if storage is not None else get_object_storage()
    if file_ref:
        try:
            active_storage.delete(file_ref)
        except Exception:  # noqa: BLE001 - storage cleanup never blocks deletion
            pass

    return {"clauses": clause_count, "findings": finding_count}


__all__ = [
    "EVENT_CONTRACT_DELETED",
    "ContractNotFoundError",
    "delete_contract",
]
