"""Shared enumerations for Knowledge_Base ORM models.

These Python enums back SQLAlchemy ``Enum`` columns. The string values are the
canonical labels used across requirements.md / design.md (Indonesian domain
vocabulary) and are what gets persisted as native PostgreSQL ``ENUM`` types.
"""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import Enum as SAEnum


class JenisPeraturan(StrEnum):
    """Jenis Peraturan — type of an Indonesian regulation (Kebutuhan 2.1).

    Restricted to the four recognised instrument types.
    """

    UU = "UU"
    PP = "PP"
    PERMEN = "Permen"
    PERDA = "Perda"
    # Added by migration 0007 (types returned by Aturan.org MCP).
    PERPPU = "Perppu"
    PERPRES = "Perpres"
    KEPPRES = "Keppres"
    POJK = "POJK"
    PBI = "PBI"
    # Added by migration 0014: Kitab Undang-Undang Hukum Perdata (Burgerlijk
    # Wetboek, Staatsblad 1847 Nomor 23), when Aturan.org provides it.
    KUHPERDATA = "KUHPerdata"


class RegulationStatus(StrEnum):
    """Status of a Regulation_Document (Kebutuhan 2.2).

    The System MUST constrain Status to exactly one of these values and reject
    any other value with an error.
    """

    AKTIF = "Aktif"
    DIUBAH = "Diubah"
    DICABUT = "Dicabut"


class RecordSource(StrEnum):
    """Origin of a Knowledge_Base record (design Data Models: ``source``).

    ``manual`` for operator uploads (Kebutuhan 1), ``legal_knowledge_api`` for
    records obtained via the external Legal_Knowledge_API (Kebutuhan 3).
    """

    MANUAL = "manual"
    LEGAL_KNOWLEDGE_API = "legal_knowledge_api"


# ---------------------------------------------------------------------------
# Review-flow enumerations (Task 2.3 — Kebutuhan 8, 9, 12, 13, 14, 15, 18)
# ---------------------------------------------------------------------------


class ContractFormat(StrEnum):
    """Accepted Contract_Document upload formats (design Data Models — Contract_Document).

    Restricted to the two supported office/portable document formats.
    """

    DOCX = "docx"
    PDF = "pdf"


class ParseStatus(StrEnum):
    """Parsing lifecycle of a Contract_Document (Kebutuhan 8).

    ``pending`` before parsing completes, ``parsed`` on success, ``failed`` when
    no text could be extracted / no Pasal structure was found (Kebutuhan 8.7, 9.6).
    """

    PENDING = "pending"
    PARSED = "parsed"
    FAILED = "failed"


class ReviewStatus(StrEnum):
    """Review lifecycle of a Contract_Document (design Data Models — Contract_Document)."""

    BELUM_DIMULAI = "Belum Dimulai"
    SEDANG_BERJALAN = "Sedang Berjalan"
    SELESAI = "Selesai"


class DocumentValidationStatus(StrEnum):
    """Aggregate validation status of a Contract_Document (Kebutuhan 18.6).

    Reflects how much of the document's findings have been validated by Users:
    ``menunggu`` (none yet), ``sebagian`` (some), ``penuh`` (all).
    """

    MENUNGGU = "menunggu"
    SEBAGIAN = "sebagian"
    PENUH = "penuh"


class ClauseType(StrEnum):
    """Clause classification label (Kebutuhan 9.3, 9.4, 9.5).

    Exactly one is assigned per Clause; clauses that cannot be recognised fall
    back to ``Unclassified`` and are retained in the output (Kebutuhan 9.5).
    """

    CONFIDENTIALITY = "Confidentiality"
    LIMITATION_OF_LIABILITY = "Limitation of Liability"
    RIGHTS_AND_OBLIGATIONS = "Rights and Obligations"
    TERMINATION = "Termination"
    DISPUTE_RESOLUTION = "Dispute Resolution"
    UNCLASSIFIED = "Unclassified"


class ClauseDomain(StrEnum):
    """Review domain of a Clause: the team (Legal / Finance / Tax) it concerns.

    Stored as a plain string column (migration 0015). ``Unclassified`` clauses
    are always ``Legal``. A label only; it does not restrict validation.
    """

    LEGAL = "Legal"
    FINANCE = "Finance"
    TAX = "Tax"


class RiskClassification(StrEnum):
    """Risk_Classification of a Finding (Kebutuhan 13.1).

    Exactly one is assigned per Clause; when Red_Flag and Yellow_Flag conditions
    both hold the result is Red_Flag (Kebutuhan 13.6).
    """

    RED_FLAG = "Red_Flag"
    YELLOW_FLAG = "Yellow_Flag"
    GREEN_FLAG = "Green_Flag"


class FindingValidationStatus(StrEnum):
    """Per-Finding validation status set only by User action (Kebutuhan 18.2).

    ``none`` until a User validates; Analysis_Engine never sets these transitions
    automatically.
    """

    NONE = "none"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    NEEDS_REVISION = "needs-revision"


class CitationStatusFlag(StrEnum):
    """Optional Status marker carried on a Citation (Kebutuhan 14.5).

    Mirrors the regulation Status so a Citation can flag that its underlying
    Regulation_Document is Diubah/Dicabut. Reuses the same label set as
    :class:`RegulationStatus` but is modelled as its own enum because it is an
    independent, optional per-Citation marker.
    """

    AKTIF = "Aktif"
    DIUBAH = "Diubah"
    DICABUT = "Dicabut"


class CitationSourceType(StrEnum):
    """Which Knowledge_Base table a Citation.source_record_id points at.

    A Citation grounds to a record that genuinely exists in the Knowledge_Base
    (Kebutuhan 14.3). Because that record may be either a Regulation_Document or
    a Legal_Article, the reference is modelled as a (source_record_type,
    source_record_id) pair rather than two nullable foreign keys.
    """

    REGULATION_DOCUMENT = "regulation_document"
    LEGAL_ARTICLE = "legal_article"


class RedlineDecision(StrEnum):
    """User validation decision on a Redline (Kebutuhan 18.3).

    ``none`` until a User decides; set only by User action.
    """

    NONE = "none"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class IndexSourceType(StrEnum):
    """Which Knowledge_Base entity a Hybrid_Search_Index chunk was derived from.

    A chunk in the Hybrid_Search_Index (Kebutuhan 5.5) may originate from a
    Regulation_Document (the Task 6 scope), an Approved_Document indexed as a
    distinguished ``approved_pattern`` entry (Kebutuhan 4.4), or a standard
    clause stored in the reusable clause library (Kebutuhan 6.4). The source is
    modelled as a (source_type, source_id) pair so the single chunk table can
    serve all of them without one nullable foreign key per entity.

    ``STANDARD_CLAUSE`` mirrors the ``standard_clause`` discriminator the
    repository search (``app.services.knowledge_search``) already keys on, so a
    stored standard clause is retrievable on subsequent searches *and*
    identifiable as a standard-clause result (Kebutuhan 6.4, 6.1).

    ``LEGAL_ARTICLE`` marks chunks of a manually uploaded Legal_Article. They are
    supporting evidence for the risk judge only and are never a Citation.
    """

    REGULATION_DOCUMENT = "regulation_document"
    APPROVED_DOCUMENT = "approved_document"
    STANDARD_CLAUSE = "standard_clause"
    LEGAL_ARTICLE = "legal_article"


class LkaAuthMethod(StrEnum):
    """Authentication method for the Legal_Knowledge_API (Aturan.org MCP) config.

    The Aturan.org MCP server authenticates with an API Key sent as
    ``Authorization: Bearer <API_KEY>`` (Kebutuhan 3.2). ``api_key`` is the only
    supported method today; modelling it as an enum leaves room for future
    methods without widening the column type.
    """

    API_KEY = "api_key"


class UserRole(StrEnum):
    """Roles a User may hold (design Data Models — User & Role; Kebutuhan 18, 21).

    Covers the review teams (Legal, Finance, Tax) plus operational roles. A User
    may hold several roles; assignments are scoped to a Contract_Document or a
    Finding via the assignment table.
    """

    LEGAL_OFFICER = "Legal Officer"
    LEGAL_REVIEWER = "Legal Reviewer"
    LEGAL_COUNSEL = "Legal Counsel"
    FINANCE_REVIEWER = "Finance Reviewer"
    TAX_REVIEWER = "Tax Reviewer"
    BUSINESS_PROCUREMENT = "Business/Procurement"


def _values(enum_cls: type[StrEnum]) -> list[str]:
    """Return the canonical string values of a StrEnum for native PG ENUMs."""
    return [member.value for member in enum_cls]


# Shared SQLAlchemy Enum type instances.
#
# Defining each native PostgreSQL ``ENUM`` type once and reusing the same
# instance across models keeps a single ``CREATE TYPE`` per enum in the
# generated DDL (``create_type`` defaults to emitting it once). Models that
# reference the same type reuse these instances rather than constructing a new
# ``Enum`` with the same ``name`` (which would try to create the type twice).
JENIS_PERATURAN_ENUM = SAEnum(
    JenisPeraturan,
    name="jenis_peraturan_enum",
    create_constraint=True,
    values_callable=_values,
)

REGULATION_STATUS_ENUM = SAEnum(
    RegulationStatus,
    name="regulation_status_enum",
    create_constraint=True,
    values_callable=_values,
)

RECORD_SOURCE_ENUM = SAEnum(
    RecordSource,
    name="record_source_enum",
    create_constraint=True,
    values_callable=_values,
)

# -- Review-flow native PG ENUM instances (Task 2.3) ------------------------

CONTRACT_FORMAT_ENUM = SAEnum(
    ContractFormat,
    name="contract_format_enum",
    create_constraint=True,
    values_callable=_values,
)

PARSE_STATUS_ENUM = SAEnum(
    ParseStatus,
    name="parse_status_enum",
    create_constraint=True,
    values_callable=_values,
)

REVIEW_STATUS_ENUM = SAEnum(
    ReviewStatus,
    name="review_status_enum",
    create_constraint=True,
    values_callable=_values,
)

DOCUMENT_VALIDATION_STATUS_ENUM = SAEnum(
    DocumentValidationStatus,
    name="document_validation_status_enum",
    create_constraint=True,
    values_callable=_values,
)

CLAUSE_TYPE_ENUM = SAEnum(
    ClauseType,
    name="clause_type_enum",
    create_constraint=True,
    values_callable=_values,
)

RISK_CLASSIFICATION_ENUM = SAEnum(
    RiskClassification,
    name="risk_classification_enum",
    create_constraint=True,
    values_callable=_values,
)

FINDING_VALIDATION_STATUS_ENUM = SAEnum(
    FindingValidationStatus,
    name="finding_validation_status_enum",
    create_constraint=True,
    values_callable=_values,
)

CITATION_STATUS_FLAG_ENUM = SAEnum(
    CitationStatusFlag,
    name="citation_status_flag_enum",
    create_constraint=True,
    values_callable=_values,
)

CITATION_SOURCE_TYPE_ENUM = SAEnum(
    CitationSourceType,
    name="citation_source_type_enum",
    create_constraint=True,
    values_callable=_values,
)

REDLINE_DECISION_ENUM = SAEnum(
    RedlineDecision,
    name="redline_decision_enum",
    create_constraint=True,
    values_callable=_values,
)

USER_ROLE_ENUM = SAEnum(
    UserRole,
    name="user_role_enum",
    create_constraint=True,
    values_callable=_values,
)

LKA_AUTH_METHOD_ENUM = SAEnum(
    LkaAuthMethod,
    name="lka_auth_method_enum",
    create_constraint=True,
    values_callable=_values,
)

INDEX_SOURCE_TYPE_ENUM = SAEnum(
    IndexSourceType,
    name="index_source_type_enum",
    create_constraint=True,
    values_callable=_values,
)
