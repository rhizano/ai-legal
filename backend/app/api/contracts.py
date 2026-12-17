"""Contract_Parser HTTP router — upload & validation (Task 11.1).

Exposes the Contract_Document endpoints (design.md §5, §6, §13):

- ``POST /contracts`` — upload a ``.docx`` / ``.pdf`` Contract_Document →
  ``{contract_id, parse_status}``.
- ``PATCH /contracts/{id}/category`` — accept/correct the Document_Category.
- ``POST /contracts/{id}/analyze`` — run the Analysis_Engine clause-by-clause
  RAG evaluation → ``{analysis_id, status}`` (design.md §6, Kebutuhan 12).

The endpoint accepts a multipart upload (``file``), validates the format and the
bytes, stores the original via the object-storage abstraction, persists a
``ContractDocument`` with ``parse_status=pending``, writes one Audit_Log entry,
and returns a confirmation identifying the stored record (Kebutuhan 8.5, 8.6).
Layout-aware parsing + OCR are handled separately (Task 11.2) and run against
the stored ``pending`` record.

Error mapping (Kebutuhan 8.5, 8.6)
----------------------------------
- unsupported format → **415** with a message listing the supported formats;
- zero-byte → **400**;
- over-50 MB → **413**;
- password-protected / corrupted → **400** with a message naming the reason.

Each rejection happens before any write, so no record is created.

Authorization (Kebutuhan 21.4/21.5)
-----------------------------------
Uploading a Contract_Document is gated by
``require_authorization(Action.UPLOAD_CONTRACT, ResourceType.CONTRACT_DOCUMENT)``:
an unauthenticated request → **401 "autentikasi diperlukan"**; an authenticated
but unauthorized request → **403 "otorisasi tidak mencukupi"**. Because the
dependency rejects before the handler runs, a denied request never reaches the
service, so no record/file/audit write occurs. Neither rejection reveals content.
"""

from __future__ import annotations

import datetime

import logging
import urllib.parse
import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Path,
    Query,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import delete, select

from app.auth import (
    Action,
    AuthenticatedUser,
    ResourceType,
    require_authorization,
    require_roles,
)
from app.db import get_db, get_session_factory
from app.models.enums import ReviewStatus, UserRole
from app.services import analysis_jobs
from app.services.analysis_engine import (
    ContractNotFoundError as AnalysisContractNotFoundError,
)
from app.services.analysis_engine import (
    ContractNotParsedError,
)
from app.services.review_orchestrator import (
    ContractAlreadyApprovedError,
    analyze_document,
)
from app.services.contract_lifecycle import (
    ContractNotFoundError as DeleteContractNotFoundError,
)
from app.services.contract_lifecycle import delete_contract
from app.services.clause_domain import classify_domain
from app.services.revised_document import (
    ContractNotFoundError as RevisedContractNotFoundError,
)
from app.services.revised_document import (
    ContractNotParsedError as RevisedContractNotParsedError,
)
from app.services.revised_document import (
    ContractNotFinalError,
    build_final_document,
    build_revised_document,
)
from app.services.contract_upload import (
    ContractUploadError,
    CorruptedFileError,
    EmptyFileError,
    FileTooLargeError,
    PasswordProtectedError,
    UnsupportedFormatError,
    upload_contract,
)
from app.services.document_category_service import (
    ContractNotFoundError,
    apply_category_choice,
)
from app.services.document_comparison import (
    DocumentNotReadyError,
    SameDocumentError,
    compare_contracts,
)
from app.services.object_storage import ObjectStorage, get_object_storage
from app.services.review_service import (
    CitationView,
    ClauseReviewRow,
    FindingView,
    RedlineView,
    ReviewView,
    get_review,
)
from app.services.review_service import (
    ContractNotFoundError as ReviewContractNotFoundError,
)
from app.services.contract_parsing import parse_contract
from app.services.clause_segmentation import segment as segment_tree
from app.services.clause_segmentation import trim_stored_pasal_text
from app.services.clause_classification import ClauseType
from app.services.clause_classification import classify_clause
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.finding import Finding

router = APIRouter(prefix="/contracts", tags=["contracts"])
logger = logging.getLogger(__name__)


def _parse_and_segment(
    db: Session,
    contract: ContractDocument,
    storage: ObjectStorage,
    *,
    replace: bool = False,
) -> int:
    """Parse a pending Contract_Document and persist its segmented Clauses.

    With ``replace=True`` the existing Clauses (and, by cascade, their Findings
    and Redlines) are deleted and rebuilt from the original file. This happens
    only after parsing and segmentation succeeded, so a missing file or a parse
    failure leaves the current Clauses untouched.

    Runs the local parse → segment → classify pipeline so a freshly uploaded
    Contract_Document becomes analyzable without a manual step. Returns the
    number of Clauses created. Raises HTTPException on an unrecoverable error
    (file bytes missing, parse failed, or no Pasal structure found).

    This bridges the gap until an asynchronous post-upload parse job exists:
    the analyze endpoint calls it on demand when a contract has no Clauses yet.
    """
    # Retrieve the original bytes from object storage.
    try:
        file_bytes = storage.get(contract.file_ref)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"File asli Contract_Document {contract.id} tidak lagi tersedia "
                "di object storage (byte hilang, mis. setelah restart server "
                "pada penyimpanan in-memory). Unggah ulang dokumen."
            ),
        ) from exc

    # Parse the stored bytes into a hierarchical DocumentTree.
    parse_result = parse_contract(db, contract, data=file_bytes)
    if not parse_result.ok or parse_result.document_tree is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Parsing Contract_Document {contract.id} gagal: "
                f"{parse_result.error or 'tidak ada teks yang dapat diekstraksi'}. "
                "Untuk PDF hasil pemindaian (tanpa text layer) diperlukan OCR / "
                "parser multimodal yang belum dikonfigurasi."
            ),
        )

    # Segment the tree into Clauses.
    seg_result = segment_tree(parse_result.document_tree)
    if not seg_result.ok:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Segmentasi Contract_Document {contract.id} gagal: "
                f"{seg_result.error}"
            ),
        )

    # Signature blocks, attachments, chapter headings and a non-legal preamble
    # are not clauses: they stay out of the stored Clauses so retrieval and the
    # judge only see the text of each Pasal.
    skipped = seg_result.skipped_segments
    if skipped:
        logger.info(
            "Contract %s: %d non-clause segment(s) left out of analysis: %s",
            contract.id,
            len(skipped),
            ", ".join(f"{s.skip_reason} ({len(s.text)} chars)" for s in skipped),
        )

    if replace:
        for stale in list(db.query(Clause).filter(Clause.contract_id == contract.id)):
            db.delete(stale)
        db.flush()

    # Persist one Clause per analyzable segment, classifying each by clause-type.
    created = 0
    for seg in seg_result.analyzable_segments:
        clause_type = classify_clause(seg.text)
        db.add(
            Clause(
                contract_id=contract.id,
                order_index=seg.order_index,
                clause_type=clause_type.value,
                domain=classify_domain(seg.text, clause_type).value,
                text=seg.text,
                node_path=seg.node_path,
            )
        )
        created += 1
    db.commit()

    # Guard: segmentation yielded an empty partition (no error but no segments).
    # Without Clauses the subsequent analysis has nothing to evaluate, so make
    # the reason explicit here instead of surfacing the generic "no Clauses".
    if created == 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Contract_Document {contract.id} berhasil di-parse tetapi tidak "
                "menghasilkan Clause (tidak ada struktur 'Pasal' yang dikenali). "
                "Pastikan dokumen memuat penanda Pasal, atau konfigurasikan "
                "parser multimodal untuk dokumen tanpa struktur eksplisit."
            ),
        )

    # Drop any cached state so a subsequent load (e.g. analyze_contract's
    # session.get + contract.clauses) sees the freshly committed Clauses rather
    # than a stale, empty relationship from the identity map.
    db.expire_all()
    return created

# Authorization dependency for uploading a Contract_Document (Kebutuhan 21.4).
_require_upload = require_authorization(
    Action.UPLOAD_CONTRACT,
    ResourceType.CONTRACT_DOCUMENT,
)

# Authorization dependency for initiating clause-by-clause analysis. Analysis
# access is gated by READ_ANALYSIS — the review-team roles (Legal/Finance/Tax)
# plus the operational reviewers that may trigger and read an analysis
# (Kebutuhan 21.4/21.5). A denied request never reaches the Analysis_Engine.
_require_analyze = require_authorization(
    Action.READ_ANALYSIS,
    ResourceType.ANALYSIS_RESULT,
)

# Authorization dependency for comparing two Contract_Documents. Gated by the
# COMPARE_CONTRACTS action (Kebutuhan 21.4/21.5); a denied request never reaches
# the comparison service, so no Audit_Log start entry is written.
_require_compare = require_authorization(
    Action.COMPARE_CONTRACTS,
    ResourceType.CONTRACT_DOCUMENT,
)

# Authorization dependency for the side-by-side review view (Kebutuhan 16.1).
# Gated by REVIEW_DOCUMENT; a denied request never reaches the review service,
# so no content is revealed (Kebutuhan 21.4/21.5).
_require_review = require_authorization(
    Action.REVIEW_DOCUMENT,
    ResourceType.CONTRACT_DOCUMENT,
)

# Deleting a Contract_Document is a destructive, cascade-removing action, so it
# is gated by the dedicated DELETE_CONTRACT action granted only to the roles
# that own the contract corpus (Legal, Legal Officer, Legal Counsel).
_require_delete = require_authorization(
    Action.DELETE_CONTRACT,
    ResourceType.CONTRACT_DOCUMENT,
)

# Roles permitted to review a Contract_Document and accept/correct its
# recommended Document_Category / storage location (Kebutuhan 10.5). Mirrors the
# knowledge-curation roles used elsewhere: Legal Officer, Legal Counsel,
# and Legal review the classification and set the final category.
_require_category_review = require_roles(
    UserRole.LEGAL_OFFICER,
    UserRole.LEGAL_COUNSEL,
    UserRole.LEGAL_REVIEWER,
)


class ContractUploadResponse(BaseModel):
    """Confirmation for a stored Contract_Document (Kebutuhan 8.5, 8.6)."""

    contract_id: str = Field(..., description="Id of the stored Contract_Document.")
    parse_status: str = Field(
        ...,
        description="Parsing lifecycle; 'pending' immediately after upload.",
    )
    format: str = Field(..., description="Resolved format: 'docx' or 'pdf'.")
    file_ref: str = Field(..., description="Object-storage reference of the original.")


def _map_validation_error(exc: ContractUploadError) -> HTTPException:
    """Translate an upload validation error into an HTTPException (Kebutuhan 8.5, 8.6).

    - Unsupported format → **415** listing the supported formats.
    - Over-limit file → **413**.
    - Empty / password-protected / corrupted → **400** naming the reason.
    """
    if isinstance(exc, UnsupportedFormatError):
        return HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=str(exc),
        )
    if isinstance(exc, FileTooLargeError):
        # 413 Content Too Large. Use the numeric literal rather than a Starlette
        # constant whose name changed across versions to stay version-agnostic.
        return HTTPException(status_code=413, detail=str(exc))
    # Empty, password-protected, and corrupted are all bad-request inputs that
    # identify their reason in the message (Kebutuhan 8.6).
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "",
    response_model=ContractUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a Contract_Document (.docx) for review",
)
async def upload_contract_endpoint(
    file: Annotated[UploadFile, File(description="Contract file (.docx, ≤50 MB)")],
    user: AuthenticatedUser = Depends(_require_upload),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> ContractUploadResponse:
    """Validate, store, and record a Contract_Document upload (Kebutuhan 8.5, 8.6).

    The authorization dependency guarantees an authorised caller; an
    unauthorised request is rejected with **401/403** before any write. On a
    validation failure no record is created and the reason is returned
    (415/413/400). On success the record is stored with ``parse_status=pending``
    and a confirmation ``{contract_id, parse_status}`` is returned.
    """
    data = await file.read()
    try:
        result = upload_contract(
            db,
            data=data,
            filename=file.filename or "",
            content_type=file.content_type,
            storage=storage,
            user=user,
        )
    except (
        UnsupportedFormatError,
        FileTooLargeError,
        EmptyFileError,
        PasswordProtectedError,
        CorruptedFileError,
    ) as exc:
        # No record is created on a validation failure (Kebutuhan 8.5, 8.6).
        raise _map_validation_error(exc) from exc

    return ContractUploadResponse(
        contract_id=str(result.contract_id),
        parse_status=result.parse_status,
        format=result.format,
        file_ref=result.file_ref,
    )


class CategoryChoiceRequest(BaseModel):
    """Body for a User's accept/correct of the recommended category (Kebutuhan 10.5).

    Both fields are optional so a caller can set either the Document_Category,
    the storage location, or both. A blank/absent value is treated as an
    explicit clear (``None``) by the service.
    """

    document_category: str | None = Field(
        default=None,
        description="Document_Category the User accepts/corrects to (Kebutuhan 10.5).",
    )
    storage_location: str | None = Field(
        default=None,
        description="Library storage location the User accepts/corrects to.",
    )


class CategoryChoiceResponse(BaseModel):
    """Confirmation of an applied category choice (Kebutuhan 10.5, 10.6)."""

    contract_id: str
    previous_category: str | None
    previous_storage_location: str | None
    document_category: str | None
    storage_location: str | None
    needs_manual_review: bool


@router.patch(
    "/{contract_id}/category",
    response_model=CategoryChoiceResponse,
    summary="Accept/correct a Contract_Document's Document_Category & storage location",
)
def apply_category_endpoint(
    body: CategoryChoiceRequest,
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_category_review),
    db: Session = Depends(get_db),
) -> CategoryChoiceResponse:
    """Set the User-chosen category/location and record it to the Audit_Log (10.5, 10.6).

    The authorization dependency guarantees an authorised reviewer; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any write. When the Contract_Document does not exist → **404**. On success
    the chosen values are set, ``needs_manual_review`` is cleared when a category
    is explicitly set, and one Audit_Log entry records the acting User, previous
    value, new value, and timestamp (Kebutuhan 10.6).
    """
    try:
        result = apply_category_choice(
            db,
            contract_id=contract_id,
            document_category=body.document_category,
            storage_location=body.storage_location,
            user=user,
        )
    except ContractNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return CategoryChoiceResponse(
        contract_id=str(result.contract_id),
        previous_category=result.previous_category,
        previous_storage_location=result.previous_storage_location,
        document_category=result.document_category,
        storage_location=result.storage_location,
        needs_manual_review=result.needs_manual_review,
    )


class AnalyzeResponse(BaseModel):
    """Confirmation returned by ``POST /contracts/{id}/analyze`` (design.md §6).

    Mirrors the design's ``{analysis_id, status}`` contract, extended with the
    per-Clause counts so the caller can see how many Clauses were evaluated and
    how many produced an error Finding (Kebutuhan 12.4) without a second call.
    """

    analysis_id: str = Field(..., description="Unique id of this analysis run.")
    status: str = Field(..., description="Run status; 'completed' when done.")
    contract_id: str = Field(..., description="The analyzed Contract_Document id.")
    clauses_total: int = Field(
        ..., description="Total Clauses in the document (one Finding each)."
    )
    clauses_failed: int = Field(
        ...,
        description=(
            "Clauses that produced an error Finding in this run (Kebutuhan 12.4)."
        ),
    )
    clauses_evaluated: int = Field(
        default=0,
        description="Clauses evaluated in this run (no Finding yet, or error Finding).",
    )
    clauses_skipped: int = Field(
        default=0,
        description="Clauses already successful and left untouched in this run.",
    )
    finding_ids: list[str] = Field(
        default_factory=list,
        description="Persisted Finding ids, one per Clause, in Clause order.",
    )
    mode: str = Field(
        default="retry_failed",
        description="'retry_failed' (only failed/missing Clauses) or 'full_rerun' (all, data cleaned).",
    )


class AnalyzeAcceptedResponse(BaseModel):
    """Returned with ``202`` when ``POST /contracts/{id}/analyze`` starts a run."""

    contract_id: str = Field(..., description="The Contract_Document being analyzed.")
    status: str = Field(default="running", description="Always 'running' on acceptance.")


class AnalysisStatusResponse(BaseModel):
    """Background run state returned by ``GET /contracts/{id}/analysis-status``."""

    running: bool = Field(..., description="True while a background analysis run is active.")
    started_at: datetime.datetime | None = Field(default=None)
    finished_at: datetime.datetime | None = Field(default=None)
    last_result: AnalyzeResponse | None = Field(
        default=None,
        description="Summary of the last successful run (None if none finished OK).",
    )
    last_error: str | None = Field(
        default=None, description="Error message of the last run that failed."
    )


def _trim_stored_clauses(session: Session, contract: ContractDocument) -> int:
    """Strip signature, attachment and heading text from stored Pasal clauses.

    Fallback for a full re-run whose original file is gone: the stored text is
    the only copy, so the same boundary rules are applied to it. Preamble and
    other non-Pasal clauses are left alone. Returns the number of clauses changed.
    """
    pasal = sorted(
        (c for c in contract.clauses if c.node_path.startswith("Pasal")),
        key=lambda c: c.order_index,
    )
    if not pasal:
        return 0
    last_id = pasal[-1].id
    changed = 0
    for clause in pasal:
        trimmed = trim_stored_pasal_text(clause.text, is_last=clause.id == last_id)
        if trimmed == clause.text:
            continue
        clause.text = trimmed
        clause.domain = classify_domain(trimmed, ClauseType(clause.clause_type)).value
        session.add(clause)
        changed += 1
    session.flush()
    return changed


def _all_clauses_analyzed(session: Session, contract: ContractDocument) -> bool:
    """True when every Clause has a Finding that is not an error (full re-run)."""
    clauses = list(contract.clauses)
    if not clauses:
        return False
    for clause in clauses:
        finding = (
            session.query(Finding).filter(Finding.clause_id == clause.id).one_or_none()
        )
        if finding is None or bool(finding.evaluation_error):
            return False
    return True


def get_analysis_session_factory() -> Callable[[], Session]:
    """Dependency supplying the session factory for background analysis jobs.

    The request-scoped ``get_db`` session is closed when the response is sent,
    so the job opens its own session. Tests override this dependency.
    """
    return get_session_factory()


def _run_analysis_job(
    contract_id: uuid.UUID,
    user: AuthenticatedUser,
    storage: ObjectStorage,
    session_factory: Callable[[], Session],
) -> None:
    """Run parse (if needed) and clause-by-clause analysis outside the request.

    Runs after the ``202`` response has been sent. Outcome goes to the in-process
    job registry (``analysis_jobs``), which the frontend polls.
    """
    session = session_factory()
    try:
        # Bridge the missing async parse step: a contract with no Clauses yet is
        # parsed and segmented here so analysis has something to evaluate.
        contract = session.get(ContractDocument, contract_id)
        if contract is not None and not list(contract.clauses):
            _parse_and_segment(session, contract, storage)
        elif (
            contract is not None
            and contract.review_status != ReviewStatus.SELESAI.value
            and _all_clauses_analyzed(session, contract)
        ):
            # A full re-run wipes every Finding anyway, so rebuild the Clauses from
            # the original file too: stored Clauses keep the segmentation they were
            # created with and would not pick up later segmentation fixes. If the
            # file cannot be re-read or parsed, the current Clauses stay and the
            # re-run goes on with them.
            try:
                _parse_and_segment(session, contract, storage, replace=True)
            except HTTPException as exc:
                session.rollback()
                logger.warning(
                    "Contract %s: re-segmentation skipped, trimming stored Clauses instead: %s",
                    contract_id,
                    exc.detail,
                )
                _trim_stored_clauses(session, contract)
                session.commit()

        # analyze → Citation guardrail → Redline, one transaction per Clause
        # (review_orchestrator; Kebutuhan 12, 14, 15).
        result = analyze_document(session, contract_id=contract_id, user=user)
    except AnalysisContractNotFoundError as exc:
        session.rollback()
        analysis_jobs.finish(contract_id, error=str(exc))
    except ContractAlreadyApprovedError as exc:
        session.rollback()
        analysis_jobs.finish(contract_id, error=str(exc))
    except ContractNotParsedError as exc:
        session.rollback()
        analysis_jobs.finish(
            contract_id,
            error=(
                f"{exc} (parsing dijalankan tetapi tidak ada Clause yang "
                "dihasilkan — periksa apakah dokumen memuat struktur 'Pasal', "
                "atau unggah ulang jika file aslinya tidak lagi tersedia)."
            ),
        )
    except HTTPException as exc:
        session.rollback()
        analysis_jobs.finish(contract_id, error=str(exc.detail))
    except Exception:
        session.rollback()
        logger.exception("Background analysis failed for contract %s", contract_id)
        analysis_jobs.finish(
            contract_id,
            error="Analisis gagal karena kesalahan internal. Periksa log server.",
        )
    else:
        summary = AnalyzeResponse(
            analysis_id=str(result.analysis_id),
            status=result.status,
            contract_id=str(result.contract_id),
            clauses_total=result.clauses_total,
            clauses_failed=result.clauses_failed,
            clauses_evaluated=result.clauses_evaluated,
            clauses_skipped=result.clauses_skipped,
            finding_ids=[str(fid) for fid in result.finding_ids],
            mode=result.mode,
        )
        analysis_jobs.finish(contract_id, result=summary.model_dump())
    finally:
        session.close()


@router.post(
    "/{contract_id}/analyze",
    response_model=AnalyzeAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start clause-by-clause analysis over a Contract_Document (background)",
)
def analyze_contract_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    background_tasks: BackgroundTasks,
    user: AuthenticatedUser = Depends(_require_analyze),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
    session_factory: Callable[[], Session] = Depends(get_analysis_session_factory),
) -> AnalyzeAcceptedResponse:
    """Start the clause-by-clause analysis of a Contract_Document in the background.

    Returns ``202 Accepted`` right away, so the HTTP request does not wait for the
    LLM/MCP calls. Poll ``GET /contracts/{id}/analysis-status`` for progress and
    the result. The analysis itself is described in ``analyze_document``: for
    each Clause it retrieves candidates, reranks them, optionally consults the
    Legal_Knowledge_API, and persists **exactly one Finding per Clause**
    (Kebutuhan 12.1, 12.3). A failing Clause yields an error Finding and the run
    continues (Kebutuhan 12.4).

    Mode is chosen server-side: failed or missing Clauses only (``retry_failed``),
    or all Clauses with cleaned data when every Clause already succeeded
    (``full_rerun``).

    Synchronous checks, before any work starts:
    - unknown Contract_Document → **404**
    - approved document (``Selesai``) → **409**, nothing changed
    - a run for this document is already active → **409**

    Parsing into Clauses, when still pending, runs inside the background job; its
    failure is reported through ``last_error`` in the status endpoint.
    """
    contract = db.get(ContractDocument, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contract_Document {contract_id} tidak ditemukan.",
        )
    if contract.review_status == ReviewStatus.SELESAI.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Dokumen sudah disetujui; analisis ulang tidak diizinkan.",
        )
    if not analysis_jobs.try_start(contract_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Analisis untuk dokumen ini sedang berjalan.",
        )

    background_tasks.add_task(_run_analysis_job, contract_id, user, storage, session_factory)
    return AnalyzeAcceptedResponse(contract_id=str(contract_id))


@router.get(
    "/{contract_id}/analysis-status",
    response_model=AnalysisStatusResponse,
    summary="State of the background analysis run for a Contract_Document",
)
def analysis_status_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_analyze),
) -> AnalysisStatusResponse:
    """Report whether an analysis run is active and the outcome of the last run."""
    state = analysis_jobs.get_state(contract_id)
    last_result = state["last_result"]
    return AnalysisStatusResponse(
        running=state["running"],
        started_at=state["started_at"],
        finished_at=state["finished_at"],
        last_result=AnalyzeResponse(**last_result) if last_result is not None else None,
        last_error=state["last_error"],
    )


@router.post(
    "/{contract_id}/parse-trigger",
    response_model=dict,
    summary="Manually run parse + segmentation for a pending Contract_Document",
    include_in_schema=False,
)
def parse_trigger_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_analyze),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> dict:
    """Parse & segment a pending Contract_Document on demand (diagnostics).

    Returns ``{contract_id, parse_status, clauses_created}``. Raises 404 when the
    contract does not exist and 409 when it already has Clauses or when parsing /
    segmentation cannot produce Clauses.
    """
    contract = db.get(ContractDocument, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contract_Document {contract_id} tidak ditemukan.",
        )
    if list(contract.clauses):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Contract_Document {contract_id} sudah memiliki Clause "
                "tersegmentasi; tidak di-parse ulang."
            ),
        )

    created = _parse_and_segment(db, contract, storage)
    return {
        "contract_id": str(contract_id),
        "parse_status": contract.parse_status,
        "clauses_created": created,
    }


# ---------------------------------------------------------------------------
# POST /contracts/compare — compare two Contract_Documents (Task 18.1)
# ---------------------------------------------------------------------------


class CompareRequest(BaseModel):
    """Body for ``POST /contracts/compare`` (design.md §10 — ``{doc_a, doc_b}``).

    Identifies the two Contract_Documents to compare. ``doc_a`` is the first
    ("previous") document and ``doc_b`` the second ("new") one — the orientation
    Added/Deleted are defined against (Kebutuhan 11.2).
    """

    doc_a: uuid.UUID = Field(..., description="First (previous) Contract_Document id.")
    doc_b: uuid.UUID = Field(..., description="Second (new) Contract_Document id.")


class ClauseRefModel(BaseModel):
    """Display-only projection of a Clause used in the comparison output."""

    clause_id: str
    order_index: int
    clause_type: str
    node_path: str
    text: str


class ClauseDiffModel(BaseModel):
    """One per-Clause difference (Kebutuhan 11.2).

    ``op`` is exactly one of ``Ditambahkan`` / ``Dihapus`` / ``Diubah``.
    ``Ditambahkan`` carries ``clause_b`` only; ``Dihapus`` carries ``clause_a``
    only; ``Diubah`` carries both.
    """

    op: str
    clause_a: ClauseRefModel | None = None
    clause_b: ClauseRefModel | None = None


class MissingCategoryModel(BaseModel):
    """A standard category missing from one document (Kebutuhan 11.3)."""

    category: str
    document: str
    contract_id: str


class SideBySideRowModel(BaseModel):
    """One aligned side-by-side row (Kebutuhan 11.5).

    A paired row carries both ``left`` and ``right``; an Added row has
    ``left=None`` and a Deleted row has ``right=None``. ``changed`` marks a
    paired row whose two sides differ (``Diubah``).
    """

    left: ClauseRefModel | None = None
    right: ClauseRefModel | None = None
    changed: bool = False


class CompareResponse(BaseModel):
    """Response for ``POST /contracts/compare`` (design.md §10).

    ``{diffs[], missing_categories[], side_by_side}`` plus the two compared ids.
    """

    doc_a_id: str
    doc_b_id: str
    diffs: list[ClauseDiffModel] = Field(default_factory=list)
    missing_categories: list[MissingCategoryModel] = Field(default_factory=list)
    side_by_side: list[SideBySideRowModel] = Field(default_factory=list)


def _clause_ref_model(ref) -> ClauseRefModel | None:  # noqa: ANN001 - service DTO
    """Project a service ``ClauseRef`` (or ``None``) to its response model."""
    if ref is None:
        return None
    return ClauseRefModel(
        clause_id=str(ref.clause_id),
        order_index=ref.order_index,
        clause_type=ref.clause_type,
        node_path=ref.node_path,
        text=ref.text,
    )


@router.post(
    "/compare",
    response_model=CompareResponse,
    status_code=status.HTTP_200_OK,
    summary="Compare two segmented Contract_Documents",
)
def compare_contracts_endpoint(
    body: CompareRequest,
    user: AuthenticatedUser = Depends(_require_compare),
    db: Session = Depends(get_db),
) -> CompareResponse:
    """Compare exactly two segmented Contract_Documents (Kebutuhan 11.1–11.3, 11.5–11.7).

    Produces a per-Clause diff classifying each differing Clause as exactly one
    of Added/Deleted/Changed (Kebutuhan 11.2), the standard clause categories
    missing from either document (Kebutuhan 11.3), and an aligned side-by-side
    view (Kebutuhan 11.5). One Audit_Log entry is recorded when the comparison
    starts (Kebutuhan 11.7).

    The authorization dependency guarantees an authorised caller; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any work (so no Audit_Log start entry is written). If one or both documents
    are not parsed/segmented → **409** naming every not-ready document, with no
    partial result (Kebutuhan 11.6). Passing the same id for both sides → **400**.
    """
    try:
        result = compare_contracts(
            db,
            doc_a_id=body.doc_a,
            doc_b_id=body.doc_b,
            user=user,
        )
    except SameDocumentError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except DocumentNotReadyError as exc:
        # One or both documents are not parsed/segmented: reject without a
        # partial result and identify every not-ready document (Kebutuhan 11.6).
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return CompareResponse(
        doc_a_id=str(result.doc_a_id),
        doc_b_id=str(result.doc_b_id),
        diffs=[
            ClauseDiffModel(
                op=d.op.value,
                clause_a=_clause_ref_model(d.clause_a),
                clause_b=_clause_ref_model(d.clause_b),
            )
            for d in result.diffs
        ],
        missing_categories=[
            MissingCategoryModel(
                category=m.category,
                document=m.document.value,
                contract_id=str(m.contract_id),
            )
            for m in result.missing_categories
        ],
        side_by_side=[
            SideBySideRowModel(
                left=_clause_ref_model(r.left),
                right=_clause_ref_model(r.right),
                changed=r.changed,
            )
            for r in result.side_by_side
        ],
    )


# ---------------------------------------------------------------------------
# GET /contracts/{id}/review — side-by-side review view (Task 21.1, Kebutuhan 16)
# ---------------------------------------------------------------------------


class CitationViewModel(BaseModel):
    """One Citation shown in the review (Kebutuhan 16.3)."""

    citation_id: str
    jenis_peraturan: str
    nomor: str
    tahun: int
    pasal: str
    ayat: str | None = None
    status_flag: str | None = None
    file_ref: str | None = None


class RedlineViewModel(BaseModel):
    """One Redline shown in the review (Kebutuhan 16.4).

    Presents the immutable ``original_text`` beside ``proposed_text`` and, when
    grounded, the supporting ``citations``; ``no_legal_basis`` marks a Redline
    presented without a supporting Citation (Kebutuhan 15.5).
    """

    redline_id: str
    original_text: str
    proposed_text: str
    no_legal_basis: bool
    decision: str
    citations: list[CitationViewModel] = Field(default_factory=list)


class FindingViewModel(BaseModel):
    """The finding shown for a Clause (Kebutuhan 16.3).

    ``no_legal_basis`` True → the view shows the explicit "tidak ada dasar
    hukum" indication and ``citations`` is empty (Kebutuhan 16.3, 14.2).
    """

    finding_id: str
    risk_classification: str
    no_legal_basis: bool
    evaluation_error: bool
    validation_status: str
    validation_reason: str | None = None
    feedback: str | None = None
    citations: list[CitationViewModel] = Field(default_factory=list)
    rationale: str | None = None
    issues: list[str] = Field(default_factory=list)


class ClauseReviewRowModel(BaseModel):
    """One aligned per-Clause row of the side-by-side review (Kebutuhan 16.1)."""

    clause_id: str
    order_index: int
    clause_type: str
    #: Review domain: Legal / Finance / Tax (label only).
    domain: str = "Legal"
    node_path: str
    text: str
    finding: FindingViewModel | None = None
    redlines: list[RedlineViewModel] = Field(default_factory=list)


class ReviewResponse(BaseModel):
    """Response for ``GET /contracts/{id}/review`` (Kebutuhan 16.1, 16.2).

    ``is_final`` is True only when the analysis is complete (every Clause has a
    Finding); otherwise ``progress`` carries a human-readable indication so the
    caller never presents incomplete analysis as final (Kebutuhan 16.2).
    """

    contract_id: str
    nama_file: str
    review_status: str
    analysis_state: str
    is_final: bool
    clauses_total: int
    clauses_analyzed: int
    clauses_failed: int = 0
    rows: list[ClauseReviewRowModel] = Field(default_factory=list)
    progress: str | None = None
    analyzed_at: datetime.datetime | None = None


def _citation_view_model(view: CitationView) -> CitationViewModel:
    return CitationViewModel(
        citation_id=str(view.citation_id),
        jenis_peraturan=view.jenis_peraturan,
        nomor=view.nomor,
        tahun=view.tahun,
        pasal=view.pasal,
        ayat=view.ayat,
        status_flag=view.status_flag,
        file_ref=view.file_ref,
    )


def _finding_view_model(view: FindingView | None) -> FindingViewModel | None:
    if view is None:
        return None
    return FindingViewModel(
        finding_id=str(view.finding_id),
        risk_classification=view.risk_classification,
        no_legal_basis=view.no_legal_basis,
        evaluation_error=view.evaluation_error,
        validation_status=view.validation_status,
        validation_reason=view.validation_reason,
        feedback=view.feedback,
        citations=[_citation_view_model(c) for c in view.citations],
        rationale=view.rationale,
        issues=list(view.issues),
    )


def _redline_view_model(view: RedlineView) -> RedlineViewModel:
    return RedlineViewModel(
        redline_id=str(view.redline_id),
        original_text=view.original_text,
        proposed_text=view.proposed_text,
        no_legal_basis=view.no_legal_basis,
        decision=view.decision,
        citations=[_citation_view_model(c) for c in view.citations],
    )


def _clause_review_row_model(row: ClauseReviewRow) -> ClauseReviewRowModel:
    return ClauseReviewRowModel(
        clause_id=str(row.clause_id),
        order_index=row.order_index,
        clause_type=row.clause_type,
        domain=row.domain,
        node_path=row.node_path,
        text=row.text,
        finding=_finding_view_model(row.finding),
        redlines=[_redline_view_model(rl) for rl in row.redlines],
    )


def _review_response(view: ReviewView) -> ReviewResponse:
    return ReviewResponse(
        contract_id=str(view.contract_id),
        nama_file=view.nama_file,
        review_status=view.review_status,
        analysis_state=view.analysis_state,
        is_final=view.is_final,
        clauses_total=view.clauses_total,
        clauses_analyzed=view.clauses_analyzed,
        clauses_failed=view.clauses_failed,
        rows=[_clause_review_row_model(r) for r in view.rows],
        progress=view.progress,
        analyzed_at=view.analyzed_at,
    )


@router.get(
    "/{contract_id}/review",
    response_model=ReviewResponse,
    status_code=status.HTTP_200_OK,
    summary="Side-by-side per-Clause review of a Contract_Document",
)
def get_review_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_review),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    """Assemble the side-by-side per-Clause review of a Contract_Document.

    Returns, aligned per-Clause, each Clause's original text, its
    Risk_Classification, finding, either the attached Citation(s) or the
    explicit "no legal basis" indication, and any Redline (original vs. proposed)
    (Kebutuhan 16.1, 16.3, 16.4). When the analysis is not yet complete the view
    reports a progress indication (``is_final=False``, ``progress`` set) and does
    not present partial results as final (Kebutuhan 16.2).

    The authorization dependency guarantees an authorised caller; an
    unauthenticated request → **401** and an unauthorized one → **403** before
    any read, so no content is revealed. When the Contract_Document does not
    exist → **404**.
    """
    try:
        view = get_review(db, contract_id=contract_id)
    except ReviewContractNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return _review_response(view)


#: Content types for serving the original uploaded file back for download.
_DOWNLOAD_CONTENT_TYPES: dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


@router.get(
    "/{contract_id}/file",
    summary="Download the original uploaded Contract_Document file",
)
def download_contract_file_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_review),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> Response:
    """Return the original uploaded file bytes as a download (Kebutuhan 8).

    Serves the exact bytes stored at upload time under the Contract_Document's
    ``file_ref``, with a ``Content-Disposition: attachment`` so the browser
    downloads it under the original ``nama_file``. Gated by REVIEW_DOCUMENT —
    the same authorisation as reading the document's review. Returns **404**
    when the Contract_Document does not exist, and **404** when the stored file
    is no longer available (e.g. an in-memory store after a restart).
    """
    contract = db.get(ContractDocument, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contract_Document {contract_id} tidak ditemukan.",
        )
    if not contract.file_ref:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File asli tidak tersedia untuk dokumen ini.",
        )
    try:
        data = storage.get(contract.file_ref)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File asli tidak lagi tersimpan di object storage.",
        ) from exc

    media_type = _DOWNLOAD_CONTENT_TYPES.get(
        str(contract.format), "application/octet-stream"
    )
    filename = contract.nama_file or f"contract-{contract_id}"
    return _file_response(data, filename=filename, media_type=media_type)


def _file_response(data: bytes, *, filename: str, media_type: str) -> Response:
    """Build an attachment Response with an RFC 5987 (UTF-8) filename header."""
    ascii_name = filename.encode("ascii", "replace").decode("ascii")
    quoted = urllib.parse.quote(filename)
    disposition = (
        f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}"
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": disposition},
    )


@router.get(
    "/{contract_id}/revised-document",
    summary="Download a revised document with the accepted Redlines applied",
)
def download_revised_document_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_review),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> Response:
    """Download a revised ``.docx``: accepted Redlines as Word Track Changes + comments.

    For each Clause whose Redline the User accepted, the change to the proposed
    amendment is written as tracked changes (deleted text struck through,
    inserted text highlighted) with one Word comment holding the risk
    assessment, issues & suggestions, and Citations. Every other Clause keeps
    its original text. When the source is a ``.docx`` its formatting is kept;
    otherwise the document is rebuilt from the Clause texts. Read-only: it never
    mutates the Contract_Document, Clauses, Findings, or Redlines.

    Gated by REVIEW_DOCUMENT. Returns **404** when the Contract_Document does
    not exist and **409** when it has no segmented Clauses.
    """
    try:
        revised = build_revised_document(
            db, contract_id=contract_id, storage=storage
        )
    except RevisedContractNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except RevisedContractNotParsedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    response = _file_response(
        revised.data, filename=revised.filename, media_type=revised.media_type
    )
    # Signal whether original formatting was preserved so the UI can warn when
    # the plain-text fallback was used (e.g. a PDF source).
    response.headers["X-Formatting-Preserved"] = (
        "true" if revised.formatting_preserved else "false"
    )
    return response


@router.get(
    "/{contract_id}/final-document",
    summary="Download the final document: accepted Redlines applied, no Track Changes",
)
def download_final_document_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_review),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> Response:
    """Download the final ``.docx`` of a completed review.

    The original document with only the accepted proposed amendments written
    in, every Track Change accepted and every comment removed. Clauses whose
    Redline was not accepted keep their original text. Read-only.

    Gated by REVIEW_DOCUMENT. **404** when the Contract_Document does not exist;
    **409** when its review is not completed (``Selesai``) or it has no Clauses.
    """
    try:
        final = build_final_document(db, contract_id=contract_id, storage=storage)
    except RevisedContractNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ContractNotFinalError, RevisedContractNotParsedError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    response = _file_response(final.data, filename=final.filename, media_type=final.media_type)
    response.headers["X-Formatting-Preserved"] = (
        "true" if final.formatting_preserved else "false"
    )
    return response


# ---------------------------------------------------------------------------
# List contracts by review status
# ---------------------------------------------------------------------------


class ContractListItemModel(BaseModel):
    """A Contract_Document for the list view."""

    contract_id: str
    contract_name: str
    review_status: str
    analyzed_at: datetime.datetime | None = None
    approval_decision: str | None = None


@router.get(
    "",
    response_model=list[ContractListItemModel],
    summary="List Contract_Documents filtered by review status",
)
def list_contracts_endpoint(
    review_status: Annotated[
        str | None,
        Query(description="Filter by review status (Belum Dimulai / Sedang Berjalan / Selesai)"),
    ] = None,
    user: AuthenticatedUser = Depends(require_authorization(
        Action.VIEW_DASHBOARD,
        ResourceType.DASHBOARD,
    )),
    db: Session = Depends(get_db),
) -> list[ContractListItemModel]:
    """List Contract_Documents, optionally filtered by review_status.
    
    Returns a flat list of contracts with their ID, name, and current review status.
    """
    from app.models.enums import ReviewStatus
    from sqlalchemy import select
    
    query = select(ContractDocument).order_by(
        ContractDocument.upload_timestamp.desc()
    )
    
    if review_status:
        try:
            status_enum = ReviewStatus(review_status)
            query = query.where(ContractDocument.review_status == status_enum)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid review_status: {review_status}",
            )
    
    contracts = db.execute(query).scalars().all()
    
    return [
        ContractListItemModel(
            contract_id=str(c.id),
            contract_name=c.nama_file,
            review_status=c.review_status.value,
            analyzed_at=c.analyzed_at,
            approval_decision=c.approval_decision,
        )
        for c in contracts
    ]


class DeleteContractResponse(BaseModel):
    """Confirmation returned by ``DELETE /contracts/{id}``."""

    contract_id: str
    deleted: bool = True
    clauses_removed: int = 0
    findings_removed: int = 0


@router.delete(
    "/{contract_id}",
    response_model=DeleteContractResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete a Contract_Document and all data derived from it",
)
def delete_contract_endpoint(
    contract_id: Annotated[uuid.UUID, Path(description="Contract_Document id")],
    user: AuthenticatedUser = Depends(_require_delete),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> DeleteContractResponse:
    """Permanently delete a Contract_Document and everything derived from it.

    Removes the contract record; its Clauses, Findings, Citations, Redlines, and
    scoped role assignments cascade away in the same transaction, and the
    original uploaded file is removed from object storage (best-effort). The
    deletion is recorded to the append-only Audit_Log (Kebutuhan 22), which is
    retained independently of the deleted record.

    Authorization (DELETE_CONTRACT) rejects an unauthenticated request with
    **401** and an unauthorized one with **403** before any work. An unknown
    Contract_Document → **404**.
    """
    try:
        summary = delete_contract(
            db, contract_id=contract_id, user=user, storage=storage
        )
    except DeleteContractNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return DeleteContractResponse(
        contract_id=str(contract_id),
        deleted=True,
        clauses_removed=summary["clauses"],
        findings_removed=summary["findings"],
    )


__all__ = ["router"]
