"""ORM models package for the Knowledge_Base and review flow.

Importing this package imports every model module for its side effect of
registering the corresponding table on ``app.db.Base.metadata``. Alembic's
``env.py`` imports ``app.models`` so autogenerate and offline SQL generation
see the full schema.

- Task 2.2 scope: the *core Knowledge_Base* entities (Regulation_Document,
  Legal_Article, Precedent, Approved_Document, Document_Category).
- Task 2.3 scope: the *review-flow* entities (Contract_Document, Clause,
  Finding, Citation, Redline, Legal_Knowledge_API Config, User & Role).
- Task 3.1 scope: the append-only *Audit_Log* entry (AuditLog) plus its
  application-layer immutability enforcement.
"""

from __future__ import annotations

from app.models.approved_document import (
    APPROVED_PATTERN_INDEX_TYPE,
    ApprovedDocument,
)
from app.models.audit_log import (
    AUDIT_LOG_MIN_RETENTION_DAYS,
    AuditLog,
    AuditLogImmutableError,
    get_audit_log_retention_days,
)
from app.models.chunk import Chunk
from app.models.citation import Citation
from app.models.clause import Clause
from app.models.contract_document import ContractDocument
from app.models.document_category import DocumentCategory
from app.models.enums import (
    CitationSourceType,
    CitationStatusFlag,
    ClauseType,
    ContractFormat,
    DocumentValidationStatus,
    FindingValidationStatus,
    IndexSourceType,
    JenisPeraturan,
    ParseStatus,
    RecordSource,
    RedlineDecision,
    RegulationStatus,
    ReviewStatus,
    RiskClassification,
    UserRole,
)
from app.models.finding import (
    FEEDBACK_MAX_LEN,
    VALIDATION_REASON_MAX_LEN,
    Finding,
)
from app.models.legal_article import LegalArticle
from app.models.legal_knowledge_api_config import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_RATE_LIMIT_RPS,
    DEFAULT_TIMEOUT_SECONDS,
    LegalKnowledgeApiConfig,
)
from app.models.llm_token_usage import LlmTokenUsage
from app.models.mcp_discovery_cache import MCPDiscoveryCache
from app.models.mcp_read_cache import MCPReadCache
from app.models.precedent import Precedent
from app.models.redline import Redline
from app.models.regulation_document import RegulationDocument
from app.models.standard_clause import StandardClause
from app.models.user import RoleAssignment, User, UserRoleAssignment

__all__ = [
    "APPROVED_PATTERN_INDEX_TYPE",
    "AUDIT_LOG_MIN_RETENTION_DAYS",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_RATE_LIMIT_RPS",
    "DEFAULT_TIMEOUT_SECONDS",
    "FEEDBACK_MAX_LEN",
    "VALIDATION_REASON_MAX_LEN",
    "ApprovedDocument",
    "AuditLog",
    "AuditLogImmutableError",
    "Chunk",
    "Citation",
    "CitationSourceType",
    "CitationStatusFlag",
    "Clause",
    "ClauseType",
    "ContractDocument",
    "ContractFormat",
    "DocumentCategory",
    "DocumentValidationStatus",
    "Finding",
    "FindingValidationStatus",
    "IndexSourceType",
    "JenisPeraturan",
    "LegalArticle",
    "LegalKnowledgeApiConfig",
    "LlmTokenUsage",
    "MCPDiscoveryCache",
    "MCPReadCache",
    "ParseStatus",
    "Precedent",
    "RecordSource",
    "Redline",
    "RedlineDecision",
    "RegulationDocument",
    "RegulationStatus",
    "ReviewStatus",
    "RiskClassification",
    "RoleAssignment",
    "StandardClause",
    "User",
    "UserRole",
    "UserRoleAssignment",
    "get_audit_log_retention_days",
]
