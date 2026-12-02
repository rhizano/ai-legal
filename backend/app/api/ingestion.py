"""Ingestion_Engine HTTP router (Kebutuhan 1).

Exposes the manual ingestion endpoints that back the Task 5.1 slice of the
Ingestion_Engine (design §2):

- ``POST /ingestion/regulations`` — upload a regulation file → ``{regulation_id,
  status, missing_fields[]}``.
- ``POST /ingestion/articles`` — upload a legal-article file → ``{article_id,
  status, missing_fields[]}``.

Each endpoint accepts a multipart upload (``file``) plus the basic legal
metadata as form fields, validates format & size, stores the original via the
object-storage abstraction, persists the record, writes one Audit_Log entry, and
returns a confirmation identifying the stored record (Kebutuhan 1.1–1.3). An
unsupported format is rejected with **415** and a message listing the supported
formats, *without creating any record* (Kebutuhan 1.4); an empty or over-limit
file is rejected with **413 / 400**.

Authorization
-------------
Manual ingestion is a knowledge-curation action performed by a Compliance
Officer (Kebutuhan 1). There is no dedicated ingestion :class:`Action` in the
authorization matrix yet, so — per the design's RBAC — these endpoints are gated
by role via :func:`require_roles` to the roles that curate the Knowledge_Base:
Legal Officer, Legal Counsel, and Legal. This stays consistent with the
matrix (those roles already hold the curation/upload actions) without inventing
a new action; a dedicated ingestion action can replace this later without
changing the service.
"""

from __future__ import annotations

from typing import Annotated, Literal
import io
import logging
import re
import urllib.parse
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import AuthenticatedUser, get_current_user, require_roles
from app.db import get_db
from app.models.enums import ContractFormat, IndexSourceType, UserRole
from app.models.chunk import Chunk
from app.models.legal_article import LegalArticle
from app.services.audit_log import Actor
from app.services.ingestion import (
    ArticleMetadataInput,
    EmptyFileError,
    FileTooLargeError,
    IngestionResult,
    InvalidStatusError,
    RegulationMetadataInput,
    UnsupportedFormatError,
    ingest_article,
    ingest_regulation,
)
from app.services.indexer import index_document
from app.services.object_storage import ObjectStorage, get_object_storage
from app.services.contract_parser import LocalDocumentParser

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ingestion", tags=["ingestion"])

# Roles permitted to curate (ingest into) the Knowledge_Base (Kebutuhan 1).
_ingestion_roles = require_roles(
    UserRole.LEGAL_OFFICER,
    UserRole.LEGAL_COUNSEL,
    UserRole.LEGAL_REVIEWER,
)


class RegulationIngestionResponse(BaseModel):
    """Confirmation for a Regulation_Document ingestion (Kebutuhan 1.1, 1.3, 1.5)."""

    regulation_id: str = Field(
        ...,
        description=(
            "Id of the stored Regulation_Document; for a duplicate this is the "
            "id of the existing record that was kept unchanged (Kebutuhan 1.5)."
        ),
    )
    status: Literal["stored", "stored_incomplete", "duplicate"] = Field(
        ...,
        description=(
            "'stored' when all required metadata was captured; "
            "'stored_incomplete' when the record needs metadata completion; "
            "'duplicate' when the upload duplicated an existing record "
            "(no second record created)."
        ),
    )
    metadata_incomplete: bool
    missing_fields: list[str]
    file_ref: str


class ArticleIngestionResponse(BaseModel):
    """Confirmation for a stored Legal_Article (Kebutuhan 1.2, 1.3)."""

    article_id: str = Field(..., description="Id of the stored Legal_Article.")
    status: Literal["stored", "stored_incomplete"]
    metadata_incomplete: bool
    missing_fields: list[str]
    file_ref: str


def _status_label(
    result: IngestionResult,
) -> Literal["stored", "stored_incomplete", "duplicate"]:
    if result.duplicate:
        return "duplicate"
    return "stored_incomplete" if result.metadata_incomplete else "stored"


def _map_validation_error(exc: Exception) -> HTTPException:
    """Translate an ingestion validation error into an HTTPException.

    - Unsupported format → **415** with a message listing supported formats
      (Kebutuhan 1.4).
    - Over-limit file → **413**.
    - Empty file → **400**.
    """
    if isinstance(exc, UnsupportedFormatError):
        return HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=str(exc),
        )
    if isinstance(exc, FileTooLargeError):
        # 413 Content Too Large. Use the numeric literal rather than a Starlette
        # constant whose name changed across versions (REQUEST_ENTITY_TOO_LARGE
        # → CONTENT_TOO_LARGE) to stay version-agnostic.
        return HTTPException(status_code=413, detail=str(exc))
    if isinstance(exc, EmptyFileError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )
    if isinstance(exc, InvalidStatusError):
        # A supplied Status outside {Aktif, Diubah, Dicabut} is an invalid input
        # → 422, with a message naming the offending value and allowed set
        # (Kebutuhan 2.2). No record is created. Use the numeric literal rather
        # than a Starlette constant whose name changed across versions
        # (UNPROCESSABLE_ENTITY → UNPROCESSABLE_CONTENT) to stay version-agnostic.
        return HTTPException(status_code=422, detail=str(exc))
    # Unknown ingestion error — surface as a 400 rather than a 500 leak.
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _extract_text_from_file(data: bytes, filename: str) -> str | None:
    """Extract text from regulation file (PDF/DOCX/TXT).
    
    Returns the extracted text, or None if extraction fails.
    Non-fatal: used only for indexing, which must not break ingestion.
    """
    try:
        # Determine format from filename
        filename_lower = filename.lower()
        if filename_lower.endswith('.pdf'):
            fmt = ContractFormat.PDF
        elif filename_lower.endswith('.docx'):
            fmt = ContractFormat.DOCX
        elif filename_lower.endswith('.txt'):
            # For .txt files, just decode as UTF-8
            try:
                return data.decode('utf-8', errors='replace')
            except Exception as e:
                logger.warning(f"Failed to decode .txt file: {e}")
                return None
        elif filename_lower.endswith('.html'):
            # For .html files, just decode as UTF-8 (simple extraction)
            try:
                return data.decode('utf-8', errors='replace')
            except Exception as e:
                logger.warning(f"Failed to decode .html file: {e}")
                return None
        else:
            # Unknown format, skip extraction
            return None
        
        # Use LocalDocumentParser to extract text from PDF/DOCX
        parser = LocalDocumentParser()
        parse_result = parser.parse(data, fmt)
        
        if parse_result.ok and parse_result.document_tree:
            # Use full_text() method to get all text
            text = parse_result.document_tree.full_text()
            return text if text else None
        else:
            logger.warning(f"Parsing failed for {filename}: {parse_result.error}")
            return None
            
    except Exception as e:
        logger.warning(f"Text extraction failed for {filename}: {e}")
        return None


def _actor_for(user: AuthenticatedUser | None) -> Actor:
    """Build an Audit_Log Actor from a User (or a default for system actions)."""
    if user is None:
        return Actor(component="Ingestion")
    return Actor(user_id=user.user_id, user_email=user.email)


@router.post(
    "/regulations",
    response_model=RegulationIngestionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest a Regulation_Document (manual upload)",
)
async def ingest_regulation_endpoint(
    file: Annotated[UploadFile, File(description="Regulation file (.pdf/.docx/.txt/.html)")],
    jenis: Annotated[str | None, Form()] = None,
    nomor: Annotated[str | None, Form()] = None,
    tahun: Annotated[str | None, Form()] = None,
    judul: Annotated[str | None, Form()] = None,
    regulation_status: Annotated[str | None, Form(alias="status")] = None,
    tanggal_berlaku: Annotated[str | None, Form()] = None,
    bab: Annotated[str | None, Form()] = None,
    pasal: Annotated[str | None, Form()] = None,
    ayat: Annotated[str | None, Form()] = None,
    user: AuthenticatedUser = Depends(_ingestion_roles),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> RegulationIngestionResponse:
    """Validate, store, and record a manual regulation upload (Kebutuhan 1.1–1.5, 2.1–2.3).

    Accepts the full required metadata (Jenis/Nomor/Tahun/Judul/Status/Tanggal
    Berlaku) plus the optional hierarchical locators (Bab/Pasal/Ayat). A
    duplicate (same Jenis+Nomor+Tahun) returns a ``duplicate`` confirmation
    identifying the existing record without creating a second one (Kebutuhan
    1.5). An invalid Status is rejected with **422** (Kebutuhan 2.2).
    
    After successful ingestion (and not a duplicate), the regulation is indexed:
    the file text is extracted, chunked by Pasal/Ayat hierarchy, embedded, and
    stored in the Hybrid_Search_Index so retrieval can find it during clause
    analysis (Kebutuhan 5.5).
    """
    data = await file.read()
    try:
        result = ingest_regulation(
            db,
            data=data,
            filename=file.filename or "",
            content_type=file.content_type,
            metadata=RegulationMetadataInput(
                jenis=jenis,
                nomor=nomor,
                tahun=tahun,
                judul=judul,
                status=regulation_status,
                tanggal_berlaku=tanggal_berlaku,
                bab=bab,
                pasal=pasal,
                ayat=ayat,
            ),
            storage=storage,
            user=user,
        )
    except (
        UnsupportedFormatError,
        FileTooLargeError,
        EmptyFileError,
        InvalidStatusError,
    ) as exc:
        # No record is created on a validation failure (Kebutuhan 1.4, 2.2).
        raise _map_validation_error(exc) from exc

    # Index the regulation for retrieval, unless it's a duplicate (no new record)
    # Indexing failures are non-fatal: logged but don't break the endpoint.
    if not result.duplicate:
        try:
            # Extract text from the uploaded file
            text = _extract_text_from_file(data, file.filename or "")
            if text and text.strip():
                # Index: chunk, embed, persist chunks to Hybrid_Search_Index
                index_result = index_document(
                    db,
                    text=text,
                    source_id=result.record_id,
                    source_type=IndexSourceType.REGULATION_DOCUMENT,
                    actor=_actor_for(user),
                )
                
                # Commit the indexed chunks
                db.commit()
                
                # Log indexing result
                if index_result.ok:
                    logger.info(
                        f"Indexed regulation {result.record_id}: "
                        f"{index_result.chunks_added} chunks, "
                        f"{len(index_result.errors)} errors"
                    )
                else:
                    logger.warning(
                        f"Indexing had errors for regulation {result.record_id}: "
                        f"{[e.message for e in index_result.errors]}"
                    )
            else:
                logger.warning(f"No text extracted from regulation {file.filename}")
        except Exception as e:
            # Indexing failures must not break the ingestion endpoint
            logger.warning(f"Indexing failed for regulation {result.record_id}: {e}")

    return RegulationIngestionResponse(
        regulation_id=str(result.record_id),
        status=_status_label(result),
        metadata_incomplete=result.metadata_incomplete,
        missing_fields=result.missing_fields,
        file_ref=result.file_ref,
    )


@router.post(
    "/articles",
    response_model=ArticleIngestionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest a Legal_Article (manual upload)",
)
async def ingest_article_endpoint(
    file: Annotated[UploadFile, File(description="Legal-article file (.pdf/.docx/.txt/.html)")],
    judul: Annotated[str | None, Form()] = None,
    sumber: Annotated[str | None, Form()] = None,
    tahun: Annotated[str | None, Form()] = None,
    user: AuthenticatedUser = Depends(_ingestion_roles),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> ArticleIngestionResponse:
    """Validate, store, and record a manual legal-article upload (Kebutuhan 1.2, 1.3, 1.4)."""
    data = await file.read()
    try:
        result = ingest_article(
            db,
            data=data,
            filename=file.filename or "",
            content_type=file.content_type,
            metadata=ArticleMetadataInput(judul=judul, sumber=sumber, tahun=tahun),
            storage=storage,
            user=user,
        )
    except (UnsupportedFormatError, FileTooLargeError, EmptyFileError) as exc:
        raise _map_validation_error(exc) from exc

    # Index the article so Run Analysis can use it as supporting evidence (never
    # as a Citation). Non-fatal, like regulation indexing.
    try:
        text = _extract_text_from_file(data, file.filename or "")
        if text and text.strip():
            index_result = index_document(
                db,
                text=text,
                source_id=result.record_id,
                source_type=IndexSourceType.LEGAL_ARTICLE,
                actor=_actor_for(user),
            )
            db.commit()
            logger.info(
                f"Indexed article {result.record_id}: "
                f"{index_result.chunks_added} chunks, {len(index_result.errors)} errors"
            )
        else:
            logger.warning(f"No text extracted from article {file.filename}")
    except Exception as e:
        db.rollback()
        logger.warning(f"Indexing failed for article {result.record_id}: {e}")

    return ArticleIngestionResponse(
        article_id=str(result.record_id),
        status=_status_label(result),
        metadata_incomplete=result.metadata_incomplete,
        missing_fields=result.missing_fields,
        file_ref=result.file_ref,
    )


# ---------------------------------------------------------------------------
# Monitoring endpoints: list + delete regulations and articles (Repository UI)
# ---------------------------------------------------------------------------


class RegulationListItem(BaseModel):
    """A Regulation_Document row for the monitoring table."""

    regulation_id: str
    jenis_peraturan: str
    nomor: str
    tahun: int
    # Each row is one (regulation, Pasal) pair, so the Pasal is part of the
    # record's identity and must be shown alongside Jenis/Nomor/Tahun for the
    # key to align with the single-Pasal file_ref.
    pasal: str | None
    judul: str
    status: str
    tanggal_berlaku: str | None
    source: str
    file_ref: str
    metadata_incomplete: bool
    missing_fields: list[str]


class ArticleListItem(BaseModel):
    """A Legal_Article row for the monitoring table."""

    article_id: str
    judul: str
    sumber: str
    tahun: int | None
    status: str | None
    source: str
    file_ref: str
    metadata_incomplete: bool
    missing_fields: list[str]


@router.get(
    "/regulations-list",
    response_model=list[RegulationListItem],
    summary="List all Regulation_Documents (monitoring)",
)
def list_regulations_endpoint(
    user: AuthenticatedUser = Depends(_ingestion_roles),
    db: Session = Depends(get_db),
) -> list[RegulationListItem]:
    """Return every Regulation_Document, newest first, for the Repository table."""
    from app.models.regulation_document import RegulationDocument

    regulations = (
        db.execute(
            select(RegulationDocument).order_by(
                RegulationDocument.tahun.desc(),
                RegulationDocument.nomor,
                RegulationDocument.pasal,
            )
        )
        .scalars()
        .all()
    )
    return [
        RegulationListItem(
            regulation_id=str(reg.id),
            jenis_peraturan=reg.jenis_peraturan,
            nomor=reg.nomor,
            tahun=reg.tahun,
            pasal=reg.pasal,
            judul=reg.judul,
            status=reg.status,
            tanggal_berlaku=str(reg.tanggal_berlaku) if reg.tanggal_berlaku else None,
            source=reg.source,
            file_ref=reg.file_ref,
            metadata_incomplete=reg.metadata_incomplete,
            missing_fields=reg.missing_fields or [],
        )
        for reg in regulations
    ]


@router.get(
    "/articles-list",
    response_model=list[ArticleListItem],
    summary="List all Legal_Articles (monitoring)",
)
def list_articles_endpoint(
    user: AuthenticatedUser = Depends(_ingestion_roles),
    db: Session = Depends(get_db),
) -> list[ArticleListItem]:
    """Return every Legal_Article, newest first, for the Repository table."""
    articles = (
        db.execute(select(LegalArticle).order_by(LegalArticle.judul))
        .scalars()
        .all()
    )
    return [
        ArticleListItem(
            article_id=str(art.id),
            judul=art.judul,
            sumber=art.sumber,
            tahun=art.tahun,
            status=art.status,
            source=art.source,
            file_ref=art.file_ref,
            metadata_incomplete=art.metadata_incomplete,
            missing_fields=art.missing_fields or [],
        )
        for art in articles
    ]


@router.delete(
    "/regulations/{regulation_id}",
    summary="Delete a single Regulation_Document",
)
def delete_regulation_endpoint(
    regulation_id: Annotated[uuid.UUID, Path(description="Regulation_Document id")],
    user: AuthenticatedUser = Depends(_ingestion_roles),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Delete one Regulation_Document by id."""
    from app.models.regulation_document import RegulationDocument

    regulation = db.get(RegulationDocument, regulation_id)
    if regulation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Regulation {regulation_id} not found",
        )
    db.delete(regulation)
    db.commit()
    return {"deleted_id": str(regulation_id)}


@router.delete(
    "/articles/{article_id}",
    summary="Delete a single Legal_Article",
)
def delete_article_endpoint(
    article_id: Annotated[uuid.UUID, Path(description="Legal_Article id")],
    user: AuthenticatedUser = Depends(_ingestion_roles),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Delete one Legal_Article by id."""
    article = db.get(LegalArticle, article_id)
    if article is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Article {article_id} not found",
        )
    # Chunks have no FK to the article; remove them so a deleted article is no
    # longer used as evidence.
    db.execute(
        sa_delete(Chunk).where(
            Chunk.source_type == IndexSourceType.LEGAL_ARTICLE.value,
            Chunk.source_id == article_id,
        )
    )
    db.delete(article)
    db.commit()
    return {"deleted_id": str(article_id)}


# ---------------------------------------------------------------------------
# Original-file download (Repository UI "File Ref")
# ---------------------------------------------------------------------------

#: Media types keyed by the file extension recovered from a stored ``file_ref``.
#: Only the formats manual ingestion accepts (.pdf/.docx/.txt/.html) are mapped;
#: anything else falls back to the generic binary type.
_DOWNLOAD_CONTENT_TYPES_BY_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
}

#: Characters kept verbatim in a human-friendly download base name; everything
#: else collapses to ``-`` so the attachment name stays filesystem-safe.
_DOWNLOAD_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _trailing_segment(file_ref: str) -> str:
    """Return the ``<uuid>-<safe-filename>`` tail of an object-storage ``file_ref``.

    Both the in-memory (``memory://<cat>/...``) and filesystem
    (``file://<cat>/...``) backends encode the original filename in the final
    path segment, so splitting on ``/`` recovers it regardless of backend.
    """
    return file_ref.rsplit("/", 1)[-1]


def _extension_of(file_ref: str) -> str:
    """Return the lowercased extension (incl. the dot) embedded in ``file_ref``.

    Returns ``""`` when the stored filename carries no extension.
    """
    segment = _trailing_segment(file_ref).lower()
    dot = segment.rfind(".")
    return segment[dot:] if dot != -1 else ""


def _media_type_for(file_ref: str) -> str:
    """Guess the media type from the extension embedded in ``file_ref``."""
    return _DOWNLOAD_CONTENT_TYPES_BY_EXT.get(
        _extension_of(file_ref), "application/octet-stream"
    )


def _download_filename(base: str, file_ref: str) -> str:
    """Build a human-friendly download filename from metadata + ``file_ref``.

    Sanitizes ``base`` (collapsing unsafe characters to ``-``) and appends the
    original extension recovered from ``file_ref``. When ``base`` is empty, falls
    back to the sanitized original filename embedded in the ``file_ref`` tail
    (its ``<uuid>-`` prefix stripped).
    """
    ext = _extension_of(file_ref)
    cleaned = _DOWNLOAD_NAME_RE.sub("-", base.strip()).strip("-._")
    if cleaned:
        return f"{cleaned}{ext}" if ext and not cleaned.lower().endswith(ext) else cleaned
    # Fallback: the sanitized original filename stored in the file_ref tail,
    # with the generated "<uuid>-" prefix removed when present.
    segment = _trailing_segment(file_ref)
    parts = segment.split("-", 5)
    # A generated ref is "<8>-<4>-<4>-<4>-<12>-<name>"; drop the UUID portion.
    if len(parts) == 6:
        segment = parts[5]
    return segment or "file"


def _file_response(data: bytes, *, filename: str, media_type: str) -> Response:
    """Build an attachment Response with an RFC 5987 (UTF-8) filename header.

    Local equivalent of ``app.api.contracts._file_response`` — duplicated rather
    than imported to keep the ingestion router independent of the contracts
    router (avoids a router-import coupling for a ~12-line helper).
    """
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


def _assert_downloadable_ref(file_ref: str) -> None:
    """Reject empty or http(s) ``file_ref``s with a 404.

    Only object-storage-backed records have retrievable bytes here; MCP-sourced
    records carry an http(s) URL (or no file at all) and are linked out to
    directly by the frontend, so there is nothing to download from this service.
    """
    if not file_ref or file_ref.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                "Tidak ada file asli yang tersimpan untuk record ini. "
                "Record bersumber dari URL (MCP) — buka tautannya langsung."
            ),
        )


@router.get(
    "/regulations/{regulation_id}/file",
    summary="Download the original uploaded Regulation_Document file",
)
def download_regulation_file_endpoint(
    regulation_id: Annotated[uuid.UUID, Path(description="Regulation_Document id")],
    user: AuthenticatedUser = Depends(_ingestion_roles),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> Response:
    """Return the original uploaded file bytes of a manually-ingested regulation.

    Serves the exact bytes stored at ingestion time under the record's
    ``file_ref`` as a ``Content-Disposition: attachment`` download, named from
    the legal metadata (e.g. ``UU-11-2008-Pasal-18.pdf``). Gated by the same
    curation roles as the list endpoint. Returns **404** when the record does
    not exist, when its ``file_ref`` is empty or an http(s) URL (MCP-sourced,
    nothing stored here), or when the stored bytes are no longer available.
    """
    from app.models.regulation_document import RegulationDocument

    reg = db.get(RegulationDocument, regulation_id)
    if reg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Regulation {regulation_id} not found",
        )
    _assert_downloadable_ref(reg.file_ref)
    try:
        data = storage.get(reg.file_ref)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File asli tidak lagi tersimpan di object storage.",
        ) from exc

    base = f"{reg.jenis_peraturan}-{reg.nomor}-{reg.tahun}"
    if reg.pasal:
        base += f"-Pasal-{reg.pasal}"
    filename = _download_filename(base, reg.file_ref)
    return _file_response(
        data, filename=filename, media_type=_media_type_for(reg.file_ref)
    )


@router.get(
    "/articles/{article_id}/file",
    summary="Download the original uploaded Legal_Article file",
)
def download_article_file_endpoint(
    article_id: Annotated[uuid.UUID, Path(description="Legal_Article id")],
    user: AuthenticatedUser = Depends(_ingestion_roles),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> Response:
    """Return the original uploaded file bytes of a manually-ingested article.

    Mirrors :func:`download_regulation_file_endpoint` for Legal_Article; the
    download name is derived from the article ``judul``. Returns **404** when
    the record does not exist, when its ``file_ref`` is empty or an http(s) URL,
    or when the stored bytes are gone.
    """
    art = db.get(LegalArticle, article_id)
    if art is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Article {article_id} not found",
        )
    _assert_downloadable_ref(art.file_ref)
    try:
        data = storage.get(art.file_ref)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File asli tidak lagi tersimpan di object storage.",
        ) from exc

    filename = _download_filename(art.judul or "", art.file_ref)
    return _file_response(
        data, filename=filename, media_type=_media_type_for(art.file_ref)
    )


# Re-export the authentication dependency so tests/other modules can reference
# the same symbol used for gating (keeps the import surface explicit).
__all__ = ["router", "get_current_user"]
