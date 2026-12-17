"""Contract_Parser — layout-aware parsing + OCR (Task 11.2).

This module implements the *parsing* slice of the Contract_Parser component
(design.md §5). Task 11.1 (``app.services.contract_upload``) accepted, validated
and stored an uploaded Contract_Document as ``parse_status=pending``; this module
turns those stored bytes into a hierarchical :class:`DocumentTree`
(``app.services.document_tree``) that preserves the document hierarchy, applying
OCR to pages that lack an embedded text layer. Clause segmentation and
classification over the resulting tree are a separate concern (Task 12).

Requirements covered (Task 11.2)
--------------------------------
- **Kebutuhan 8.1 / 8.2** — parse ``.docx`` / ``.pdf`` into machine-readable
  text that preserves the document hierarchy, targeting ≤60 s. The target is
  modelled as a ``deadline_seconds`` passed to the provider (configurable via
  ``settings.llm.parse_timeout_seconds``); actual latency is validated in
  Task 26, so no real timer is implemented here.
- **Kebutuhan 8.3** — for a ``.pdf`` page with no embedded text layer, apply OCR
  to extract the page's text. "Has a text layer" is modelled per page via the
  :class:`ParsedPage` seam so it is fakeable without a real PDF.
- **Kebutuhan 8.4** — when a page's OCR confidence is **strictly below** the
  threshold (``settings.llm.ocr_confidence_threshold``, default 80 %), flag that
  page as low-confidence in the result (and, via the orchestration, on
  ``ContractDocument.low_confidence_pages``).
- **Kebutuhan 8.7** — if **no** text is extracted from the document, discard any
  partial output and return a parsing *failure* identifying the affected
  Contract_Document; the orchestration sets ``parse_status=failed``.

Provider abstraction & testability
-----------------------------------
The optional parser/OCR backend is a multimodal model (Gemini on Vertex AI —
design.md Tech Stack). It requires network access, so the parse is hidden
behind the :class:`DocumentParser` protocol, mirroring the embedding-provider
seam (``app.services.embeddings``):

- :class:`VertexAIDocumentParser` — on-cloud provider; a placeholder whose
  :meth:`parse` raises :class:`ParserError` until the real client is wired, so
  it can never be used *accidentally* without network access.
- :class:`LocalDocumentParser` — the default; reads the embedded text layer.
- :class:`DeterministicDocumentParser` — a dependency-free, deterministic parser
  used by tests and offline runs. It is constructed from an explicit list of
  :class:`ParsedPage` objects (modelling each source page's text, whether it had
  a text layer, and its OCR confidence) and builds a :class:`DocumentTree` from
  them without touching the network.

:func:`get_document_parser` selects the provider from
``multimodal_parser_enabled``; tests pass an explicit parser (or monkeypatch
the getter) so **no real network call happens in tests**.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from app.config import Settings, get_settings
from app.models.enums import ContractFormat
from app.services.document_tree import DocumentNode, DocumentTree, NodeKind

#: Default OCR confidence threshold (percent); a page strictly below this is
#: flagged low-confidence (Kebutuhan 8.4). Overridable via settings.
DEFAULT_OCR_CONFIDENCE_THRESHOLD = 80.0


class ParserError(RuntimeError):
    """Raised when a :class:`DocumentParser` cannot parse a document.

    Distinct from :class:`ParsingFailure` (a *returned*, expected result object
    describing "no text extracted"). :class:`ParserError` signals that the
    provider itself failed / is unavailable (e.g. an unwired network provider),
    which the orchestration surfaces as a parse failure for the document.
    """


# ---------------------------------------------------------------------------
# Page model (the OCR / text-layer seam)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParsedPage:
    """One source page's extracted text plus its provenance (the OCR seam).

    - ``number`` — 1-based page number.
    - ``text`` — the text extracted from the page (possibly empty).
    - ``has_text_layer`` — whether the source page had an embedded text layer.
      A ``.pdf`` page with ``has_text_layer=False`` is parsed via OCR
      (Kebutuhan 8.3); a ``.docx`` is always text-layer bearing.
    - ``ocr_confidence`` — OCR confidence in percent (0–100) for pages that went
      through OCR; ``None`` for pages read directly from a text layer. A page
      with ``ocr_confidence`` strictly below the threshold is low-confidence
      (Kebutuhan 8.4).
    - ``heading_lines`` — 0-based indexes into ``text.splitlines()`` of lines the
      extractor knows are top-level section headings although their text carries
      no "Pasal N" marker, e.g. an upper-case heading numbered by Word's list
      numbering (the number is not part of the paragraph text). Only used for a
      document without "Pasal N" headings (see :func:`build_tree_from_pages`).
    """

    number: int
    text: str
    has_text_layer: bool = True
    ocr_confidence: float | None = None
    heading_lines: frozenset[int] = frozenset()

    @property
    def used_ocr(self) -> bool:
        """True when this page's text came from OCR (no text layer)."""
        return not self.has_text_layer


# ---------------------------------------------------------------------------
# Parse result + returned failure
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParseResult:
    """A successful parse of a Contract_Document (Kebutuhan 8.1–8.4).

    - ``document_tree`` — the hierarchical representation (Kebutuhan 9.1 node
      kinds), consumed by segmentation (Task 12).
    - ``text`` — the flat text of the whole document (convenience).
    - ``pages`` — number of source pages parsed.
    - ``low_confidence_pages`` — sorted 1-based page numbers whose OCR confidence
      was below the threshold (Kebutuhan 8.4).
    - ``ocr_pages`` — sorted 1-based page numbers that required OCR
      (Kebutuhan 8.3), for observability.
    """

    document_tree: DocumentTree
    text: str
    pages: int
    low_confidence_pages: list[int] = field(default_factory=list)
    ocr_pages: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """A :class:`ParseResult` always represents a successful parse."""
        return True


@dataclass(frozen=True, slots=True)
class ParsingFailure:
    """A returned parsing failure — no text could be extracted (Kebutuhan 8.7).

    Carries a human-readable ``error`` message identifying the affected document
    (the orchestration fills in the Contract_Document id). It is *returned*
    rather than raised so callers branch on the result without exception flow.
    """

    error: str

    @property
    def ok(self) -> bool:
        return False


#: A parse either succeeds (:class:`ParseResult`) or fails (:class:`ParsingFailure`).
ParseOutcome = ParseResult | ParsingFailure


# ---------------------------------------------------------------------------
# DocumentParser protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class DocumentParser(Protocol):
    """Parses raw Contract_Document bytes into a :class:`ParseOutcome`.

    Implementations parse the bytes of a ``.docx`` / ``.pdf`` into a
    hierarchical :class:`DocumentTree` and report which pages required OCR and
    which were low-confidence. They either return a :class:`ParseResult` (text
    extracted) or a :class:`ParsingFailure` (no text — Kebutuhan 8.7). A provider
    that is unavailable raises :class:`ParserError`.

    ``deadline_seconds`` expresses the ≤60 s target (Kebutuhan 8.1/8.2); a
    provider may use it to bound its own work. It is advisory here — no real
    timer is enforced in this task.
    """

    def parse(
        self,
        data: bytes,
        fmt: ContractFormat,
        *,
        deadline_seconds: float | None = None,
    ) -> ParseOutcome:
        """Parse ``data`` of format ``fmt`` into a :class:`ParseOutcome`."""
        ...


# ---------------------------------------------------------------------------
# Tree building shared by all parsers
# ---------------------------------------------------------------------------

# A Pasal heading: the word "Pasal" followed by a number (optional letter
# suffix), as the first token on a line. Mirrors the chunker's Pasal rule so the
# parser and the regulation chunker agree on what a Pasal heading looks like.
# "Pasal 7", "Pasal 7A" or a Roman numeral ("PASAL VII"). The numeral is matched
# case-sensitively so prose such as "Pasal di atas" is not read as a heading.
_PASAL_RE = re.compile(r"^\s*Pasal\s+(\d+[A-Za-z]?|(?-i:[IVXLCDM]+))\b", re.IGNORECASE)
# A lettered point ("poin berhuruf"): "a." / "b)" as the first token on a line.
_POIN_RE = re.compile(r"^\s*([a-z])[.)]\s+(.*\S)?\s*$", re.IGNORECASE)
# A table row heuristic: a line containing a pipe-delimited cell structure.
_TABLE_RE = re.compile(r"^\s*\|.*\|\s*$")

# Section headings of a document without "Pasal N" (e.g. an English contract):
#   "Article 3", "Section 4. Payment", "CLAUSE II - TERM"   (keyword + number)
#   "3. PAYMENT TERMS", "3 PAYMENT TERMS"                     (number + upper case)
# They are read as Pasal so the rest of the pipeline (segmentation, analysis)
# needs no second structure. Used only when the document has no Pasal markers.
_SECTION_EN_RE = re.compile(
    r"^\s*(?i:article|section|clause)\s+(\d{1,3}[A-Za-z]?|(?-i:[IVXLCDM]{1,6}))\b(?!\.\d)(.*)$"
)
_NUMBERED_CAPS_RE = re.compile(r"^\s*(\d{1,2})[.)]?\s+([A-Z][A-Z0-9 ,&/'’()\-]{2,})\s*$")
# Upper-case words that start an attachment, never a clause heading.
_ATTACHMENT_WORDS = frozenset(
    {"LAMPIRAN", "ATTACHMENT", "ANNEX", "ANNEXURE", "APPENDIX", "SCHEDULE", "EXHIBIT"}
)


def _section_heading_number(line: str) -> str | None:
    """Section number of an English-style heading line, else ``None``.

    Returns the number as written (``"3"``, ``"II"``). A keyword heading such as
    "Section 5 shall apply ..." is a sentence, not a heading, and is rejected.
    """
    text = line.strip()
    if not text or len(text) > 90 or text.endswith((";", ",")):
        return None
    m = _SECTION_EN_RE.match(text)
    if m is not None:
        rest = m.group(2).strip(" .:-–—)")
        if rest == "" or rest.isupper():
            return m.group(1).upper()
        if len(rest.split()) <= 8 and rest[0].isupper() and not rest.endswith("."):
            return m.group(1).upper()
        return None
    m = _NUMBERED_CAPS_RE.match(text)
    if m is not None and not text.endswith(".") and m.group(2).split()[0] not in _ATTACHMENT_WORDS:
        return m.group(1)
    return None


def _is_caps_heading_text(text: str) -> bool:
    """A short upper-case line that can serve as a section heading."""
    text = text.strip()
    if not 3 <= len(text) <= 80 or len(text.split()) > 10:
        return False
    if not text.isupper() or text.endswith((".", ";", ",", ":")):
        return False
    return text.split()[0] not in _ATTACHMENT_WORDS


def build_tree_from_pages(pages: list[ParsedPage]) -> DocumentTree:
    """Build a hierarchical :class:`DocumentTree` from parsed pages.

    The page text is split into lines and classified into structural nodes,
    preserving source order and parent/child nesting (Kebutuhan 9.1):

    - a ``Pasal N`` line opens a new :data:`NodeKind.PASAL` node at the top level;
    - a lettered ``a.`` / ``b)`` line becomes a :data:`NodeKind.POIN` child of the
      current Pasal (or a top-level node when outside any Pasal);
    - a ``| ... |`` line becomes (or extends) a :data:`NodeKind.TABEL` node under
      the current container;
    - any other non-empty line before the first Pasal is a :data:`NodeKind.JUDUL`
      (title/heading) node; other prose lines extend the current node's text.

    The classifier is deliberately small and deterministic so the produced tree
    is predictable for segmentation (Task 12) and assertable in tests. It does
    **not** assign clause types or risk — that is Task 12's job.
    """
    tree = DocumentTree()
    current_pasal: DocumentNode | None = None
    current_poin: DocumentNode | None = None
    current_table: DocumentNode | None = None
    # The node that trailing prose lines should be appended to.
    last_text_node: DocumentNode | None = None

    # A document without "Pasal N" headings (an English contract, for one) takes
    # its section headings from the extractor's hints and from "Article N" /
    # "3. PAYMENT TERMS" lines. Two or more Pasal headings keep the Indonesian
    # behaviour exactly as before.
    pasal_headings = sum(
        1 for page in pages for ln in page.text.splitlines() if _PASAL_RE.match(ln)
    )
    section_mode = pasal_headings < 2
    section_count = 0

    for page in pages:
        for line_index, raw_line in enumerate(page.text.splitlines()):
            line = raw_line.rstrip()
            if not line.strip():
                continue

            table_match = _TABLE_RE.match(line)
            if table_match:
                container = current_poin or current_pasal or tree.root
                if current_table is None or current_table.page != page.number:
                    current_table = container.add(
                        DocumentNode(
                            kind=NodeKind.TABEL, text=line, page=page.number
                        )
                    )
                else:
                    current_table.text = f"{current_table.text}\n{line}"
                last_text_node = current_table
                continue
            # A non-table line ends any open table.
            current_table = None

            pasal_match = _PASAL_RE.match(line)
            section_number: str | None = None
            if pasal_match is None and section_mode:
                if line_index in page.heading_lines:
                    section_number = ""
                else:
                    section_number = _section_heading_number(line)
            if pasal_match or section_number is not None:
                if pasal_match:
                    number = pasal_match.group(1).upper()
                else:
                    section_count += 1
                    number = section_number or str(section_count)
                identifier = f"Pasal {number}"
                current_pasal = tree.root.add(
                    DocumentNode(
                        kind=NodeKind.PASAL,
                        text=line.strip(),
                        identifier=identifier,
                        page=page.number,
                    )
                )
                current_poin = None
                last_text_node = current_pasal
                continue

            poin_match = _POIN_RE.match(line)
            if poin_match and current_pasal is not None:
                letter = poin_match.group(1).lower()
                current_poin = current_pasal.add(
                    DocumentNode(
                        kind=NodeKind.POIN,
                        text=line.strip(),
                        identifier=letter,
                        page=page.number,
                    )
                )
                last_text_node = current_poin
                continue

            # Prose line. Before the first Pasal it is a Judul (title); otherwise
            # it extends the text of the current container node.
            if last_text_node is None:
                node = tree.root.add(
                    DocumentNode(
                        kind=NodeKind.JUDUL, text=line.strip(), page=page.number
                    )
                )
                last_text_node = node
            else:
                last_text_node.text = f"{last_text_node.text}\n{line.strip()}"

    return tree


def _low_confidence_pages(
    pages: list[ParsedPage], threshold: float
) -> list[int]:
    """Return sorted 1-based page numbers below the OCR confidence threshold.

    A page is low-confidence when it went through OCR and its ``ocr_confidence``
    is **strictly** below ``threshold`` (Kebutuhan 8.4). Pages read from a text
    layer (``ocr_confidence is None``) are never low-confidence.
    """
    low = [
        p.number
        for p in pages
        if p.ocr_confidence is not None and p.ocr_confidence < threshold
    ]
    return sorted(set(low))


def _ocr_pages(pages: list[ParsedPage]) -> list[int]:
    """Return sorted 1-based page numbers that required OCR (Kebutuhan 8.3)."""
    return sorted({p.number for p in pages if p.used_ocr})


def assemble_result(
    pages: list[ParsedPage], *, confidence_threshold: float
) -> ParseOutcome:
    """Build a :class:`ParseOutcome` from parsed pages (Kebutuhan 8.1–8.4, 8.7).

    Shared by every parser implementation once it has produced per-page text:

    1. Build the :class:`DocumentTree` (preserving hierarchy).
    2. If no text was extracted at all, **discard** the partial tree and return a
       :class:`ParsingFailure` (Kebutuhan 8.7).
    3. Otherwise return a :class:`ParseResult` with the tree, flat text, page
       count, low-confidence pages (Kebutuhan 8.4) and OCR pages (Kebutuhan 8.3).
    """
    tree = build_tree_from_pages(pages)
    text = tree.full_text().strip()
    if not text:
        # Kebutuhan 8.7: no text extracted → discard partial output, fail.
        return ParsingFailure(error="tidak ada teks yang dapat diekstraksi")

    return ParseResult(
        document_tree=tree,
        text=text,
        pages=len(pages),
        low_confidence_pages=_low_confidence_pages(pages, confidence_threshold),
        ocr_pages=_ocr_pages(pages),
    )


# ---------------------------------------------------------------------------
# Deterministic parser (tests / offline)
# ---------------------------------------------------------------------------


class DeterministicDocumentParser:
    """A deterministic, dependency-free :class:`DocumentParser` for tests/offline.

    Rather than decode real ``.docx`` / ``.pdf`` bytes (which would require the
    multimodal provider), it is constructed from an explicit list of
    :class:`ParsedPage` objects that model what the real parser *would* have
    extracted: each page's text, whether it had a text layer, and its OCR
    confidence. :meth:`parse` ignores the raw ``data`` and assembles the outcome
    from those pages, so the whole parsing + OCR + low-confidence + failure
    behaviour is exercisable offline and asserted deterministically.

    This mirrors :class:`~app.services.embeddings.DeterministicEmbeddingProvider`:
    it exists so the pipeline (bytes → tree → low-confidence/failure) runs
    without a live Vertex AI / Ollama endpoint.
    """

    def __init__(
        self,
        pages: list[ParsedPage],
        *,
        confidence_threshold: float | None = None,
    ) -> None:
        self._pages = list(pages)
        self._threshold = (
            confidence_threshold
            if confidence_threshold is not None
            else get_settings().llm.ocr_confidence_threshold
        )

    def parse(
        self,
        data: bytes,  # noqa: ARG002 - deterministic parser ignores raw bytes
        fmt: ContractFormat,  # noqa: ARG002 - pages already model the format
        *,
        deadline_seconds: float | None = None,  # noqa: ARG002 - advisory only
    ) -> ParseOutcome:
        return assemble_result(self._pages, confidence_threshold=self._threshold)


# ---------------------------------------------------------------------------
# On-cloud / on-prem providers (network-backed; wired in a later task)
# ---------------------------------------------------------------------------


class VertexAIDocumentParser:
    """On-cloud parser backed by a Gemini / Vertex AI multimodal model.

    The concrete multimodal client call is out of scope for the offline-only
    environment of Task 11.2: constructing the provider is cheap, but
    :meth:`parse` raises :class:`ParserError` until the real client is wired, so
    it can never be used *accidentally* without network access. The orchestration
    selects this provider only in ``on_cloud`` mode.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    def parse(
        self,
        data: bytes,
        fmt: ContractFormat,
        *,
        deadline_seconds: float | None = None,
    ) -> ParseOutcome:  # pragma: no cover - network provider, not wired
        raise ParserError(
            "VertexAIDocumentParser.parse is not yet wired to a live Vertex AI "
            "multimodal endpoint; provide an explicit parser (e.g. "
            "DeterministicDocumentParser) in environments without network access."
        )


class LocalDocumentParser:
    """A dependency-light parser that extracts text from real ``.pdf`` / ``.docx``
    bytes **without** a multimodal network provider.

    Unlike :class:`VertexAIDocumentParser` (which needs a live endpoint) this
    parser reads the embedded text layer directly:

    - ``.pdf`` via :mod:`pypdf` — one :class:`ParsedPage` per PDF page.
    - ``.docx`` via :mod:`docx` (python-docx) — paragraphs and table rows joined
      into a single :class:`ParsedPage` (DOCX has no intrinsic page breaks).

    It then reuses :func:`assemble_result` so the produced :class:`DocumentTree`
    and the "no text extracted" failure behaviour (Kebutuhan 8.7) are identical
    to every other parser. It does **not** perform OCR: a scanned PDF with no
    embedded text layer yields no text and surfaces as a parse failure, which is
    the correct, honest outcome without a multimodal model.

    This makes upload → parse → segment → analyze work end-to-end in local /
    offline development where no Vertex AI / Ollama endpoint is configured.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings if settings is not None else get_settings()

    def parse(
        self,
        data: bytes,
        fmt: ContractFormat,
        *,
        deadline_seconds: float | None = None,  # noqa: ARG002 - advisory only
    ) -> ParseOutcome:
        if fmt is ContractFormat.PDF:
            pages = self._extract_pdf(data)
        elif fmt is ContractFormat.DOCX:
            pages = self._extract_docx(data)
        else:  # pragma: no cover - ContractFormat only has pdf/docx
            raise ParserError(f"Unsupported format for local parsing: {fmt}")

        threshold = self._settings.llm.ocr_confidence_threshold
        return assemble_result(pages, confidence_threshold=threshold)

    @staticmethod
    def _extract_pdf(data: bytes) -> list[ParsedPage]:
        """Extract one :class:`ParsedPage` per PDF page via pypdf."""
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover - dependency present in env
            raise ParserError(
                "pypdf is required for local PDF parsing but is not installed."
            ) from exc

        import io

        try:
            reader = PdfReader(io.BytesIO(data))
        except Exception as exc:
            raise ParserError(f"Gagal membaca PDF: {exc}") from exc

        pages: list[ParsedPage] = []
        for index, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - a bad page yields empty text
                text = ""
            pages.append(
                ParsedPage(number=index, text=text, has_text_layer=True)
            )
        return pages

    @staticmethod
    def _extract_docx(data: bytes) -> list[ParsedPage]:
        """Extract a single :class:`ParsedPage` from a DOCX via python-docx.

        DOCX has no intrinsic page model, so paragraphs and table rows are
        concatenated in document order into one page. Table rows are emitted in
        ``| cell | cell |`` form so the tree builder's table heuristic applies.
        """
        try:
            from docx import Document
        except ImportError as exc:  # pragma: no cover - dependency present in env
            raise ParserError(
                "python-docx is required for local DOCX parsing but is not installed."
            ) from exc

        import io

        try:
            document = Document(io.BytesIO(data))
        except Exception as exc:
            raise ParserError(f"Gagal membaca DOCX: {exc}") from exc

        lines: list[str] = []
        headings: set[int] = set()
        line_count = 0  # lines of "\n".join(lines).splitlines() so far

        # Walk the document body in order, handling paragraphs and tables.
        body = document.element.body
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        for child in body.iterchildren():
            tag = child.tag.split("}")[-1]
            if tag == "p":
                para = Paragraph(child, document)
                text = para.text.strip()
                if text:
                    if _is_section_heading_paragraph(para, text):
                        headings.add(line_count)
                    lines.append(text)
                    line_count += len(text.splitlines())
            elif tag == "tbl":
                table = Table(child, document)
                unwrapped = _unwrap_layout_table(table)
                if unwrapped is not None:
                    lines.extend(unwrapped)
                    line_count += sum(len(x.splitlines()) for x in unwrapped)
                    continue
                for row in table.rows:
                    cells = [cell.text.strip() for cell in row.cells]
                    row_line = "| " + " | ".join(cells) + " |"
                    lines.append(row_line)
                    line_count += len(row_line.splitlines())

        return [
            ParsedPage(
                number=1,
                text="\n".join(lines),
                has_text_layer=True,
                heading_lines=frozenset(headings),
            )
        ]


def _is_section_heading_paragraph(para, text: str) -> bool:  # noqa: ANN001 - docx type
    """True for a paragraph that is a section heading without a "Pasal N" marker.

    Word keeps list numbering out of the paragraph text, so "1. APPOINTMENT OF
    THE SELLER" reads as just "APPOINTMENT OF THE SELLER". Two signals identify
    such a heading: a Heading 1 style, or an upper-case short line that is an
    item of a numbered list. A hint changes nothing unless the document has no
    Pasal headings.
    """
    if "\n" in text:
        return False
    style = (getattr(getattr(para, "style", None), "name", "") or "").strip().lower()
    if style.startswith("heading 1") and text.split()[0].upper() not in _ATTACHMENT_WORDS:
        return True
    if not _is_caps_heading_text(text):
        return False
    ppr = para._p.pPr  # noqa: SLF001
    num_pr = ppr.numPr if ppr is not None else None
    if num_pr is None:
        return False
    num_id = num_pr.numId.val if num_pr.numId is not None else None
    return num_id not in (None, 0)


def _unique_cells(row) -> list:
    """Return a row's cells without the repeats python-docx emits for merged cells."""
    seen: set[int] = set()
    cells = []
    for cell in row.cells:
        if id(cell._tc) in seen:
            continue
        seen.add(id(cell._tc))
        cells.append(cell)
    return cells


def _cell_lines(cell) -> list[str]:
    """Non-empty text lines of a cell; paragraphs and soft line breaks both split."""
    lines: list[str] = []
    for para in cell.paragraphs:
        for part in para.text.split("\n"):
            part = part.strip()
            if part:
                lines.append(part)
    return lines


def _unwrap_layout_table(table) -> list[str] | None:
    """Unwrap a table that is only a page layout around the contract body.

    Some contracts (e.g. bilingual drafts) put the whole agreement in a table
    whose rows hold the clauses, so every ``Pasal N`` heading ends up inside a
    ``| ... |`` row and the document tree has no Pasal level. When a table
    contains Pasal headings, return its text as plain lines instead.

    For a side-by-side bilingual table only the column holding the most Pasal
    headings (the Indonesian one) is emitted; the other column is a translation
    of the same text and interleaving it would put English text under the
    wrong Pasal. A row whose chosen cell is empty falls back to its other cells.
    Returns ``None`` for tables without Pasal headings (rendered as before).
    """
    try:
        rows = [_unique_cells(row) for row in table.rows]
    except Exception:  # pragma: no cover - defensive against odd table XML
        return None

    heading_counts: dict[int, int] = {}
    for cells in rows:
        for idx, cell in enumerate(cells):
            hits = sum(1 for line in _cell_lines(cell) if _PASAL_RE.match(line))
            if hits:
                heading_counts[idx] = heading_counts.get(idx, 0) + hits
    if not heading_counts:
        return None

    chosen = max(heading_counts, key=lambda idx: heading_counts[idx])
    lines: list[str] = []
    for cells in rows:
        own = _cell_lines(cells[chosen]) if chosen < len(cells) else []
        if own:
            lines.extend(own)
            continue
        for cell in cells:
            lines.extend(_cell_lines(cell))
    return lines


def get_document_parser(settings: Settings | None = None) -> DocumentParser:
    """Return the document parser.

    Dependency getter used by the parsing orchestration. When
    ``multimodal_parser_enabled`` is set the Vertex AI multimodal parser is
    selected; otherwise (the default) the dependency-light
    :class:`LocalDocumentParser` reads the embedded text layer directly so
    parsing works without a live endpoint. Tests and offline runs override the
    choice by passing an explicit parser or by monkeypatching this function, so
    a real network call never happens in tests.
    """
    settings = settings if settings is not None else get_settings()
    if getattr(settings.llm, "multimodal_parser_enabled", False):
        return VertexAIDocumentParser(settings)
    # Default: parse the embedded text layer locally (no network provider).
    return LocalDocumentParser(settings)


__all__ = [
    "DEFAULT_OCR_CONFIDENCE_THRESHOLD",
    "DeterministicDocumentParser",
    "DocumentParser",
    "LocalDocumentParser",
    "ParseOutcome",
    "ParseResult",
    "ParsedPage",
    "ParserError",
    "ParsingFailure",
    "VertexAIDocumentParser",
    "assemble_result",
    "build_tree_from_pages",
    "get_document_parser",
]
