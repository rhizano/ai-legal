"""Admin endpoints for maintenance tasks (internal use only).

Exposes administrative operations for knowledge base and system maintenance:

- ``POST /admin/reindex-regulations`` — manually reindex all or specific
  regulation(s) to create/update chunks in the Hybrid_Search_Index.

Authorization
-------------
Admin endpoints are restricted to internal/operations use only. Gated by
require_roles to compliance/curation roles (Legal Officer, Legal Counsel, Legal).
These are not user-facing features.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth import AuthenticatedUser, require_roles
from app.db import get_db
from app.models.enums import IndexSourceType, UserRole
from app.models.regulation_document import RegulationDocument
from app.services.audit_log import Actor
from app.services.contract_parser import LocalDocumentParser
from app.services.indexer import index_document
from app.services.object_storage import ObjectStorage, get_object_storage
from app.models.enums import ContractFormat

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

# Admin endpoints are restricted to curation roles (same as ingestion)
_admin_roles = require_roles(
    UserRole.LEGAL_OFFICER,
    UserRole.LEGAL_COUNSEL,
    UserRole.LEGAL_REVIEWER,
)


class ReindexRequest(BaseModel):
    """Request body for reindex operation."""

    regulation_id: uuid.UUID | None = Field(
        default=None,
        description="Optional: specific regulation to reindex. If omitted, reindex all.",
    )
    force: bool = Field(
        default=False,
        description="If true, reindex even if chunks already exist.",
    )


class ReindexResponse(BaseModel):
    """Response for reindex operation."""

    status: Literal["completed", "running"]
    total_regulations: int
    indexed: int
    failed: int
    errors: list[str] = Field(default_factory=list)
    message: str


def _extract_text_from_regulation(data: bytes, filename: str) -> str | None:
    """Extract text from regulation file."""
    try:
        filename_lower = filename.lower()
        
        # Handle text files
        if filename_lower.endswith(('.txt', '.html')):
            return data.decode('utf-8', errors='replace')
        
        # Handle PDF/DOCX
        if filename_lower.endswith(('.pdf', '.docx')):
            fmt = ContractFormat.PDF if filename_lower.endswith('.pdf') else ContractFormat.DOCX
            parser = LocalDocumentParser()
            parse_result = parser.parse(data, fmt)
            
            if parse_result.ok and parse_result.document_tree:
                text = parse_result.document_tree.full_text()
                return text if text else None
        
        return None
    except Exception as e:
        logger.warning(f"Text extraction failed for {filename}: {e}")
        return None


@router.post(
    "/reindex-regulations",
    response_model=ReindexResponse,
    summary="Manually reindex regulation(s) for retrieval",
)
def reindex_regulations(
    request: ReindexRequest,
    user: AuthenticatedUser = Depends(_admin_roles),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_object_storage),
) -> ReindexResponse:
    """Manually reindex all or specific regulation(s).

    Extracts text, chunks, embeds, and persists chunks for retrieval.
    Useful for:
    - Indexing regulations uploaded before indexing was implemented
    - Reindexing with different embedding model
    - Testing/recovery operations

    Returns immediate response with counts; actual indexing may continue
    in background depending on embedding provider latency.
    """
    actor = Actor(user_id=user.user_id)
    
    # Determine which regulations to reindex
    query = db.query(RegulationDocument)
    if request.regulation_id:
        query = query.filter_by(id=request.regulation_id)
    
    regulations = query.all()
    
    if not regulations:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No regulations found to reindex",
        )
    
    indexed_count = 0
    failed_count = 0
    errors: list[str] = []
    
    logger.info(f"Starting reindex of {len(regulations)} regulation(s)")
    
    for reg in regulations:
        try:
            logger.info(f"Reindexing: {reg.jenis_peraturan} No. {reg.nomor} Tahun {reg.tahun}")
            
            # Check if already has chunks (unless force=true)
            if not request.force:
                existing_chunks = db.execute(
                    text("SELECT COUNT(*) FROM chunks WHERE source_id = :reg_id"),
                    {"reg_id": reg.id}
                ).scalar()
                
                if existing_chunks > 0:
                    logger.info(f"  Skipping (already has {existing_chunks} chunks)")
                    continue
            
            # Retrieve file from storage
            try:
                file_bytes = storage.get(reg.file_ref)
            except Exception as e:
                error_msg = f"Failed to retrieve file for {reg.id}: {e}"
                logger.error(error_msg)
                errors.append(error_msg)
                failed_count += 1
                continue
            
            # Extract text
            text = _extract_text_from_regulation(file_bytes, reg.file_ref)
            
            if not text or not text.strip():
                error_msg = f"No text extracted from {reg.file_ref}"
                logger.warning(error_msg)
                errors.append(error_msg)
                failed_count += 1
                continue
            
            # Index
            try:
                index_result = index_document(
                    db,
                    text=text,
                    source_id=reg.id,
                    source_type=IndexSourceType.REGULATION_DOCUMENT,
                    actor=actor,
                )
                
                db.commit()
                
                if index_result.ok:
                    logger.info(f"  ✓ Indexed: {index_result.chunks_added} chunks")
                    indexed_count += 1
                else:
                    error_msg = f"Indexing had errors: {[e.message for e in index_result.errors]}"
                    logger.warning(f"  {error_msg}")
                    errors.append(error_msg)
                    failed_count += 1
            
            except Exception as e:
                error_msg = f"Indexing failed for {reg.id}: {e}"
                logger.error(error_msg)
                errors.append(error_msg)
                failed_count += 1
        
        except Exception as e:
            error_msg = f"Unexpected error processing {reg.id}: {e}"
            logger.error(error_msg)
            errors.append(error_msg)
            failed_count += 1
    
    # Verify total chunks created
    total_chunks = db.execute(text("SELECT COUNT(*) FROM chunks")).scalar()
    
    return ReindexResponse(
        status="completed",
        total_regulations=len(regulations),
        indexed=indexed_count,
        failed=failed_count,
        errors=errors,
        message=f"Reindexed {indexed_count}/{len(regulations)} regulations. Total chunks in DB: {total_chunks}",
    )


__all__ = ["router"]



# Debug endpoint to list finding validation statuses (temp, for troubleshooting)
@router.get(
    "/debug/contract/{contract_id}/findings",
    summary="DEBUG: List all findings and their validation status",
)
def debug_contract_findings(
    contract_id: uuid.UUID,
    user: AuthenticatedUser = Depends(_admin_roles),
    db: Session = Depends(get_db),
):
    """DEBUG ENDPOINT - List all findings for a contract with their validation status.
    
    Used to troubleshoot approval blocking issues.
    """
    from app.models.contract_document import ContractDocument
    
    contract = db.query(ContractDocument).filter(ContractDocument.contract_id == contract_id).first()
    if not contract:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Contract not found",
        )
    
    findings_data = []
    pending_count = 0
    
    for clause in contract.clauses:
        if not clause.finding:
            continue
        
        f = clause.finding
        is_pending = (
            f.risk_classification != "Green_Flag" and
            f.validation_status not in ["accepted", "rejected"]
        )
        
        if is_pending:
            pending_count += 1
        
        findings_data.append({
            "clause_path": clause.node_path,
            "clause_order": clause.order_index,
            "finding_id": str(f.id)[:8],
            "risk": f.risk_classification,
            "validation_status": f.validation_status,
            "is_pending": is_pending,
        })
    
    return {
        "contract_id": str(contract_id),
        "contract_name": contract.nama_file,
        "total_clauses_with_findings": len(findings_data),
        "pending_findings": pending_count,
        "findings": findings_data,
    }
