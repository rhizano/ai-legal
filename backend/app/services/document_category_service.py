"""Apply a User's category choice + configure the taxonomy (Task 13.2).

This module implements the *write* slice of the *Document Classification &
Storage Recommendation* component (design.md §13, Kebutuhan 10) that was left
out of Task 13.1's pure recommender:

- :func:`apply_category_choice` — a User accepts or corrects the recommended
  Document_Category / storage location; the chosen values are set on the
  Contract_Document and the change (acting User, previous value, new value,
  timestamp) is recorded to the append-only Audit_Log (Kebutuhan 10.5, 10.6).
- :func:`create_category` / :func:`update_category` / :func:`delete_category` —
  an authorised User configures the Document_Category taxonomy (add / modify /
  remove), with each change audited and the ``name`` uniqueness and
  non-``editable`` protections enforced (Kebutuhan 10.7).

Authorisation is enforced at the HTTP layer (``app.api.contracts`` for the
category PATCH, ``app.api.taxonomy`` for the taxonomy endpoints); these services
assume an already-authorised caller and focus on the mutation + audit contract.

Transaction & audit contract
----------------------------
Every mutation and its Audit_Log entry are written within the caller's session
and committed atomically — mirroring the Ingestion_Engine (Task 5.2) and
Approved_Document (Task 9.1) contracts. If any step raises (including the audit
``append`` or a uniqueness violation surfaced on flush), the caller's
transaction is rolled back and nothing is persisted; the originating event is
rejected and pre-event state is preserved (Kebutuhan 22.6).

Scope / validation notes
------------------------
- **Category validation on PATCH (Kebutuhan 10.5):** the User's chosen
  Document_Category is accepted as-is (free-form) for the MVP so a correction is
  never blocked by taxonomy drift; when a non-empty category is set explicitly
  the document's ``needs_manual_review`` flag is cleared, because the User has
  now determined the category (the condition that set the flag in Task 13.1 no
  longer holds — Kebutuhan 10.4/10.5). A caller MAY first validate the name
  against the configured taxonomy; that is a UI concern and is intentionally not
  enforced here.
- **Non-editable categories (Kebutuhan 10.7):** a DocumentCategory with
  ``editable=False`` is treated as a protected/system entry; attempts to modify
  or delete it are rejected with :class:`CategoryNotEditableError` so the
  configured taxonomy keeps its protected members. Creating and modifying
  *editable* categories is unrestricted for authorised users.

Environment note
----------------
PostgreSQL is not available in this environment. These services are exercised
with a lightweight fake ``Session`` plus the shared
:func:`app.services.audit_log.append` write path (the Task 9.1 / 10.2 style); a
fake lookup seam (:class:`ContractFetcher` / :class:`CategoryFetcher`) injects
the by-id reads so no live database is needed. The production
``session.get(...)`` / ``session.flush()`` path is written but only exercised
against a live database in integration.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import Session

from app.auth.authorization import AuthenticatedUser
from app.models.contract_document import ContractDocument
from app.models.document_category import DocumentCategory
from app.models.enums import UserRole
from app.services.audit_log import Actor, AuditLogEntry, append

#: Component recorded as the Audit_Log actor when no User is attributable.
_ACTOR_COMPONENT = "Document_Classification"

#: Audit event types (Kebutuhan 10.6, 10.7).
EVENT_CATEGORY_APPLIED = "contract.category_applied"
EVENT_TAXONOMY_CATEGORY_CREATED = "taxonomy.category_created"
EVENT_TAXONOMY_CATEGORY_UPDATED = "taxonomy.category_updated"
EVENT_TAXONOMY_CATEGORY_DELETED = "taxonomy.category_deleted"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class DocumentCategoryServiceError(RuntimeError):
    """Base error for the Task 13.2 category/taxonomy write services."""


class ContractNotFoundError(DocumentCategoryServiceError):
    """Raised when a category PATCH targets a non-existent Contract_Document."""

    def __init__(self, contract_id: uuid.UUID) -> None:
        super().__init__(f"Contract_Document tidak ditemukan: {contract_id}")
        self.contract_id = contract_id


class CategoryNotFoundError(DocumentCategoryServiceError):
    """Raised when a taxonomy update/delete targets a non-existent category."""

    def __init__(self, category_id: uuid.UUID) -> None:
        super().__init__(f"Document_Category tidak ditemukan: {category_id}")
        self.category_id = category_id


class CategoryNotEditableError(DocumentCategoryServiceError):
    """Raised when modifying/removing a protected (``editable=False``) category."""

    def __init__(self, category_id: uuid.UUID) -> None:
        super().__init__(
            f"Document_Category tidak dapat diubah/dihapus (editable=False): "
            f"{category_id}"
        )
        self.category_id = category_id


class CategoryNameConflictError(DocumentCategoryServiceError):
    """Raised when a create/update would duplicate an existing category ``name``.

    ``name`` is unique on :class:`~app.models.document_category.DocumentCategory`
    (Kebutuhan 10 — taxonomy). The services pre-check the name so the conflict
    surfaces as a clean domain error (mapped to HTTP 409) rather than a raw DB
    IntegrityError, and so no partial write/audit occurs.
    """

    def __init__(self, name: str) -> None:
        super().__init__(f"Nama Document_Category sudah digunakan: {name!r}")
        self.name = name


# ---------------------------------------------------------------------------
# Result DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CategoryChoiceResult:
    """Confirmation returned by :func:`apply_category_choice` (Kebutuhan 10.5, 10.6)."""

    contract_id: uuid.UUID
    previous_category: str | None
    previous_storage_location: str | None
    document_category: str | None
    storage_location: str | None
    needs_manual_review: bool


@dataclass(frozen=True, slots=True)
class TaxonomyCategoryResult:
    """Confirmation returned by the taxonomy create/update/delete services (Kebutuhan 10.7)."""

    category_id: uuid.UUID
    name: str
    storage_location_mapping: str
    editable: bool


# ---------------------------------------------------------------------------
# Lookup seams (injectable so the services stay fake-session friendly)
# ---------------------------------------------------------------------------


class ContractFetcher(Protocol):
    """Resolves a Contract_Document by id (Kebutuhan 10.5)."""

    def get(self, contract_id: uuid.UUID) -> ContractDocument | None: ...


class SessionContractFetcher:
    """Default :class:`ContractFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, contract_id: uuid.UUID) -> ContractDocument | None:
        return self._session.get(ContractDocument, contract_id)


class CategoryFetcher(Protocol):
    """Resolves Document_Category rows by id and by name (Kebutuhan 10.7)."""

    def get(self, category_id: uuid.UUID) -> DocumentCategory | None: ...

    def get_by_name(self, name: str) -> DocumentCategory | None: ...

    def list_all(self) -> list[DocumentCategory]: ...


class SessionCategoryFetcher:
    """Default :class:`CategoryFetcher` backed by the caller's DB session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, category_id: uuid.UUID) -> DocumentCategory | None:
        return self._session.get(DocumentCategory, category_id)

    def get_by_name(self, name: str) -> DocumentCategory | None:
        # A simple equality lookup on the unique ``name`` column.
        return (
            self._session.query(DocumentCategory)
            .filter(DocumentCategory.name == name)
            .one_or_none()
        )

    def list_all(self) -> list[DocumentCategory]:
        return (
            self._session.query(DocumentCategory)
            .order_by(DocumentCategory.name)
            .all()
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _clean_str(raw: str | None) -> str | None:
    """Return a trimmed non-empty string, or ``None`` when absent/blank."""
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log :class:`Actor` from the acting user (Kebutuhan 10.6, 10.7).

    Uses the user's id (when parseable as a UUID) and first held role; falls
    back to the ``Document_Classification`` component so the event is always
    attributable.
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
    return Actor(user_id=user_uuid, role=role)


# ---------------------------------------------------------------------------
# Kebutuhan 10.5, 10.6 — apply a User's accept/correct choice
# ---------------------------------------------------------------------------


def apply_category_choice(
    session: Session,
    *,
    contract_id: uuid.UUID,
    document_category: str | None,
    storage_location: str | None,
    user: AuthenticatedUser | None = None,
    fetcher: ContractFetcher | None = None,
) -> CategoryChoiceResult:
    """Set the User-chosen Document_Category / storage location and audit it (10.5, 10.6).

    Steps, in order:

    1. Fetch the target Contract_Document; raise :class:`ContractNotFoundError`
       when it does not exist (mapped to **404**).
    2. Capture the previous ``document_category`` / ``storage_location`` for the
       audit before/after snapshot (Kebutuhan 10.6).
    3. Set the chosen values on the Contract_Document (Kebutuhan 10.5). When a
       non-empty ``document_category`` is set explicitly, clear
       ``needs_manual_review`` — the User has now determined the category, so the
       low-confidence manual-review flag from Task 13.1 no longer applies
       (Kebutuhan 10.4/10.5). Setting the category to ``None`` leaves the flag
       unchanged (nothing was determined).
    4. Append one Audit_Log entry recording the acting User, previous value, new
       value, and timestamp (the Audit_Log stamps a millisecond-precision
       timestamp) (Kebutuhan 10.6), then commit the mutation and the audit entry
       atomically.

    ``document_category`` / ``storage_location`` are trimmed; a blank/absent
    value is treated as ``None`` (an explicit clear). ``fetcher`` injects the
    by-id lookup; when omitted a :class:`SessionContractFetcher` over
    ``session`` is used. If any step raises the transaction is rolled back.
    """
    active_fetcher = fetcher or SessionContractFetcher(session)
    contract = active_fetcher.get(contract_id)
    if contract is None:
        raise ContractNotFoundError(contract_id)

    chosen_category = _clean_str(document_category)
    chosen_storage = _clean_str(storage_location)

    previous_category = contract.document_category
    previous_storage = contract.storage_location

    contract.document_category = chosen_category
    contract.storage_location = chosen_storage
    # A User explicitly determining the category resolves the manual-review
    # condition (Kebutuhan 10.4/10.5). Clearing it only on an explicit category
    # keeps a "cleared category" correction from silently marking the doc done.
    if chosen_category is not None:
        contract.needs_manual_review = False
    session.add(contract)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_CATEGORY_APPLIED,
            actor=_actor_for(user),
            resource_ref=f"contract_document:{contract_id}",
            previous_value={
                "document_category": previous_category,
                "storage_location": previous_storage,
            },
            new_value={
                "document_category": chosen_category,
                "storage_location": chosen_storage,
                "needs_manual_review": contract.needs_manual_review,
            },
        ),
    )
    session.commit()

    return CategoryChoiceResult(
        contract_id=contract_id,
        previous_category=previous_category,
        previous_storage_location=previous_storage,
        document_category=chosen_category,
        storage_location=chosen_storage,
        needs_manual_review=contract.needs_manual_review,
    )


# ---------------------------------------------------------------------------
# Kebutuhan 10.7 — configure the Document_Category taxonomy
# ---------------------------------------------------------------------------


def create_category(
    session: Session,
    *,
    name: str,
    storage_location_mapping: str,
    editable: bool = True,
    user: AuthenticatedUser | None = None,
    fetcher: CategoryFetcher | None = None,
) -> TaxonomyCategoryResult:
    """Add a Document_Category to the taxonomy and audit it (Kebutuhan 10.7).

    Validates that ``name`` and ``storage_location_mapping`` are non-blank and
    that ``name`` is not already in use (raising
    :class:`CategoryNameConflictError`, mapped to **409**), persists the new
    :class:`~app.models.document_category.DocumentCategory`, appends one
    Audit_Log entry, and commits atomically. ``fetcher`` injects the uniqueness
    lookup; when omitted a :class:`SessionCategoryFetcher` is used.
    """
    active_fetcher = fetcher or SessionCategoryFetcher(session)

    clean_name = _clean_str(name)
    clean_storage = _clean_str(storage_location_mapping)
    if clean_name is None:
        raise DocumentCategoryServiceError("name wajib diisi")
    if clean_storage is None:
        raise DocumentCategoryServiceError("storage_location_mapping wajib diisi")

    if active_fetcher.get_by_name(clean_name) is not None:
        raise CategoryNameConflictError(clean_name)

    record = DocumentCategory(
        name=clean_name,
        storage_location_mapping=clean_storage,
        editable=editable,
    )
    session.add(record)
    session.flush()  # obtain record.id (and surface any DB uniqueness race)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_TAXONOMY_CATEGORY_CREATED,
            actor=_actor_for(user),
            resource_ref=f"taxonomy:{record.id}",
            new_value={
                "name": record.name,
                "storage_location_mapping": record.storage_location_mapping,
                "editable": record.editable,
            },
        ),
    )
    session.commit()

    return TaxonomyCategoryResult(
        category_id=record.id,
        name=record.name,
        storage_location_mapping=record.storage_location_mapping,
        editable=record.editable,
    )


def update_category(
    session: Session,
    *,
    category_id: uuid.UUID,
    name: str | None = None,
    storage_location_mapping: str | None = None,
    editable: bool | None = None,
    user: AuthenticatedUser | None = None,
    fetcher: CategoryFetcher | None = None,
) -> TaxonomyCategoryResult:
    """Modify an existing Document_Category and audit the change (Kebutuhan 10.7).

    Steps, in order:

    1. Fetch the target category; raise :class:`CategoryNotFoundError` when
       absent (**404**).
    2. Reject modifying a protected (``editable=False``) category with
       :class:`CategoryNotEditableError` (**409**) so the configured taxonomy
       keeps its protected members.
    3. Apply the supplied fields (only the non-``None`` arguments change). A new
       ``name`` is checked for uniqueness against *other* rows, raising
       :class:`CategoryNameConflictError` (**409**) on a clash.
    4. Append one Audit_Log entry with the before/after snapshot (Kebutuhan
       10.7) and commit atomically.

    ``fetcher`` injects the lookups; when omitted a
    :class:`SessionCategoryFetcher` is used.
    """
    active_fetcher = fetcher or SessionCategoryFetcher(session)
    record = active_fetcher.get(category_id)
    if record is None:
        raise CategoryNotFoundError(category_id)
    if not record.editable:
        raise CategoryNotEditableError(category_id)

    previous = {
        "name": record.name,
        "storage_location_mapping": record.storage_location_mapping,
        "editable": record.editable,
    }

    new_name = _clean_str(name)
    if new_name is not None and new_name != record.name:
        existing = active_fetcher.get_by_name(new_name)
        if existing is not None and getattr(existing, "id", None) != record.id:
            raise CategoryNameConflictError(new_name)
        record.name = new_name

    new_storage = _clean_str(storage_location_mapping)
    if new_storage is not None:
        record.storage_location_mapping = new_storage

    if editable is not None:
        record.editable = editable

    session.add(record)
    session.flush()

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_TAXONOMY_CATEGORY_UPDATED,
            actor=_actor_for(user),
            resource_ref=f"taxonomy:{record.id}",
            previous_value=previous,
            new_value={
                "name": record.name,
                "storage_location_mapping": record.storage_location_mapping,
                "editable": record.editable,
            },
        ),
    )
    session.commit()

    return TaxonomyCategoryResult(
        category_id=record.id,
        name=record.name,
        storage_location_mapping=record.storage_location_mapping,
        editable=record.editable,
    )


def delete_category(
    session: Session,
    *,
    category_id: uuid.UUID,
    user: AuthenticatedUser | None = None,
    fetcher: CategoryFetcher | None = None,
) -> TaxonomyCategoryResult:
    """Remove a Document_Category from the taxonomy and audit it (Kebutuhan 10.7).

    Fetches the target (``404`` when absent), rejects removing a protected
    (``editable=False``) category with :class:`CategoryNotEditableError`
    (**409**), deletes the row, appends one Audit_Log entry recording the
    removed value, and commits atomically. ``fetcher`` injects the lookup; when
    omitted a :class:`SessionCategoryFetcher` is used.

    Returns a :class:`TaxonomyCategoryResult` describing the removed category.
    """
    active_fetcher = fetcher or SessionCategoryFetcher(session)
    record = active_fetcher.get(category_id)
    if record is None:
        raise CategoryNotFoundError(category_id)
    if not record.editable:
        raise CategoryNotEditableError(category_id)

    removed = TaxonomyCategoryResult(
        category_id=record.id,
        name=record.name,
        storage_location_mapping=record.storage_location_mapping,
        editable=record.editable,
    )

    session.delete(record)

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_TAXONOMY_CATEGORY_DELETED,
            actor=_actor_for(user),
            resource_ref=f"taxonomy:{category_id}",
            previous_value={
                "name": removed.name,
                "storage_location_mapping": removed.storage_location_mapping,
                "editable": removed.editable,
            },
        ),
    )
    session.commit()

    return removed


def list_categories(
    session: Session,
    *,
    fetcher: CategoryFetcher | None = None,
) -> list[TaxonomyCategoryResult]:
    """Return all configured Document_Category entries (Kebutuhan 10.7).

    Read-only: lists the taxonomy for a configuration UI / API. ``fetcher``
    injects the lookup; when omitted a :class:`SessionCategoryFetcher` is used.
    Results are ordered by name.
    """
    active_fetcher = fetcher or SessionCategoryFetcher(session)
    return [
        TaxonomyCategoryResult(
            category_id=row.id,
            name=row.name,
            storage_location_mapping=row.storage_location_mapping,
            editable=row.editable,
        )
        for row in active_fetcher.list_all()
    ]


__all__ = [
    "EVENT_CATEGORY_APPLIED",
    "EVENT_TAXONOMY_CATEGORY_CREATED",
    "EVENT_TAXONOMY_CATEGORY_DELETED",
    "EVENT_TAXONOMY_CATEGORY_UPDATED",
    "CategoryChoiceResult",
    "CategoryFetcher",
    "CategoryNameConflictError",
    "CategoryNotEditableError",
    "CategoryNotFoundError",
    "ContractFetcher",
    "ContractNotFoundError",
    "DocumentCategoryServiceError",
    "SessionCategoryFetcher",
    "SessionContractFetcher",
    "TaxonomyCategoryResult",
    "apply_category_choice",
    "create_category",
    "list_categories",
    "delete_category",
    "update_category",
]
