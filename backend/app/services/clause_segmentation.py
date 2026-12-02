"""Clause segmentation / partitioning over a parsed :class:`DocumentTree` (Task 12.1).

This module implements the *segmentation* slice of the Contract_Parser component
(design.md §5). Task 11.2 (``app.services.contract_parser``) produced a
hierarchical :class:`~app.services.document_tree.DocumentTree` from an uploaded
Contract_Document — Judul / Pasal / poin berhuruf / Tabel nodes preserving the
source order and parent/child nesting (Kebutuhan 9.1). This module turns that
tree into a *partition* of the document into clause-sized segments, one per
Pasal (Kebutuhan 9.2).

Scope boundary (Task 12.1 vs Task 12.2)
---------------------------------------
Task 12.1 is responsible for **segmentation / partitioning only**: deciding
*which* spans of the document become *which* clause, in order, with no source
text dropped or duplicated. Assigning a ``clause_type`` to each segment
(classification) is Task 12.2. The segments produced here are therefore a
lightweight, DB-free data structure (:class:`ClauseSegment`) carrying only the
information segmentation determines — ``order_index``, merged ``text``, and the
hierarchical ``node_path`` — not an ORM ``Clause`` and not a ``clause_type``.
Task 12.2 consumes these segments, classifies each, and materialises the ORM
``Clause`` rows (the ``Clause`` model's ``clause_type`` column is filled there).

Requirements covered (Task 12.1)
--------------------------------
- **Kebutuhan 9.1** — the input representation keeps the source order and
  parent/child nesting of Judul / Pasal / poin berhuruf / Tabel nodes; this
  module *walks that structure in source order* so the emitted segments preserve
  that order and each Pasal's subordinate text stays with it.
- **Kebutuhan 9.2** — each Pasal together with its subordinate lettered points
  (and any tables nested under the Pasal / its points) maps to **exactly one**
  Clause, with **no source text ignored** and **no source text duplicated**
  across the produced clauses (the partition invariant).
- **Kebutuhan 9.6** — if the tree has no Pasal-level structure (no PASAL node),
  **stop** segmentation, return **no** partial clause set, and return an error
  result indicating the document structure could not be parsed.

Partition decision for pre-Pasal text (Kebutuhan 9.2)
-----------------------------------------------------
A Contract_Document typically opens with a Judul (title) and other preamble text
that appears *before* the first Pasal. For the partition invariant to hold —
*union of all clause texts == all source node text, with no overlap* — that
leading text cannot simply be dropped (it would be "ignored" source text) nor
attached to the first Pasal (it is not part of that Pasal and attaching it would
make the first clause's text differ from its Pasal span).

**Decision:** any structural nodes appearing before the first Pasal are gathered
into a single dedicated *preamble* segment placed at ``order_index == 0``, ahead
of the per-Pasal segments. This keeps every source node's text in exactly one
segment (partition holds) while keeping each Pasal clause equal to its own Pasal
span. When there is no pre-Pasal text, no preamble segment is emitted and the
first Pasal becomes ``order_index == 0``. The preamble segment is marked via
:attr:`ClauseSegment.is_preamble` so Task 12.2 can treat it appropriately (it is
a structural carrier, not a recognised clause category, so it will classify as
``Unclassified``).

Text model
----------
Each node contributes its own ``text`` (``DocumentNode.text`` excludes
descendants' text, matching :meth:`DocumentTree.full_text`). A segment's ``text``
is the newline-join of its nodes' non-empty texts **in source (pre-order)
order**, so the concatenation of all segment texts reproduces
``tree.full_text()`` exactly — the machine-checkable form of the partition
invariant (see :func:`segment` and the property test).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.services.document_tree import DocumentNode, DocumentTree, NodeKind


class SegmentationError(Exception):
    """Raised when a :class:`DocumentTree` cannot be segmented into clauses.

    Signals Kebutuhan 9.6: the document has no Pasal-level structure, so
    segmentation must stop without producing any (partial) clause. Callers that
    prefer an error-bearing result object over an exception use
    :func:`segment` and branch on :attr:`SegmentationResult.error`; callers that
    prefer exception flow use :func:`segment_or_raise`.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or (
                "Struktur dokumen tidak dapat di-parse: tidak ditemukan "
                "struktur tingkat Pasal untuk disegmentasi."
            )
        )


@dataclass(frozen=True, slots=True)
class ClauseSegment:
    """One segmented clause-span of a Contract_Document (Kebutuhan 9.2).

    A lightweight, DB-free segmentation result (not an ORM ``Clause`` — see the
    module docstring). It carries only what segmentation determines:

    - ``order_index`` — zero-based sequential position in the document, matching
      the source order of the Pasal (and the leading preamble, when present).
    - ``text`` — the merged text of this span: the Pasal's own text followed by
      the text of its subordinate poin / tabel nodes, in source (pre-order)
      order. For the preamble segment, the text of all pre-Pasal nodes.
    - ``node_path`` — a ``>``-joined trail of the source nodes' locators that
      make up this segment (e.g. ``"Pasal 1 > a > b"``), recording the hierarchy
      the segment was drawn from.
    - ``is_preamble`` — ``True`` only for the synthetic leading segment that
      carries pre-Pasal text (title/preamble); ``False`` for real Pasal clauses.
    """

    order_index: int
    text: str
    node_path: str
    is_preamble: bool = False


@dataclass(frozen=True, slots=True)
class SegmentationResult:
    """The outcome of segmenting a :class:`DocumentTree`.

    - ``segments`` — the produced :class:`ClauseSegment` list in source order
      (optional leading preamble, then one per Pasal). Empty **only** together
      with an ``error`` (Kebutuhan 9.6: no partial clause set is ever returned
      alongside an error).
    - ``error`` — ``None`` on success; otherwise a short message indicating the
      document structure could not be parsed (Kebutuhan 9.6). When set,
      ``segments`` is always empty so a caller can treat a non-``None`` error as
      "stop, return nothing".
    """

    segments: list[ClauseSegment] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        """True when segmentation succeeded (no error)."""
        return self.error is None


def _node_locator(node: DocumentNode) -> str:
    """Return a short human-readable locator for a node's ``node_path`` trail.

    Prefers the node's ``identifier`` (e.g. ``"Pasal 1"``, ``"a"``); falls back
    to the node kind for nodes without an identifier (Judul/Tabel), so the trail
    is always meaningful.
    """
    return node.identifier if node.identifier else node.kind.value


def _collect_span(nodes: list[DocumentNode]) -> tuple[list[str], list[str]]:
    """Collect the texts and locators of ``nodes`` in given order.

    Each entry in ``nodes`` is expanded in pre-order (node then descendants) so a
    Pasal contributes its own text plus every subordinate poin/tabel text,
    preserving source order and nesting (Kebutuhan 9.1/9.2). Returns a
    ``(texts, locators)`` pair where ``texts`` holds every non-empty node text
    and ``locators`` holds the locator of every node in the span.
    """
    texts: list[str] = []
    locators: list[str] = []
    for top in nodes:
        for node in top.iter_preorder():
            locators.append(_node_locator(node))
            if node.text:
                texts.append(node.text)
    return texts, locators


def segment(tree: DocumentTree) -> SegmentationResult:
    """Segment a parsed :class:`DocumentTree` into a clause partition (Task 12.1).

    Walks the tree's top-level nodes in source order (Kebutuhan 9.1) and maps
    each Pasal, together with its subordinate poin berhuruf and tables, to
    **exactly one** :class:`ClauseSegment` (Kebutuhan 9.2). Any structural nodes
    appearing before the first Pasal (Judul / preamble) are gathered into a
    single leading preamble segment so that **no source text is dropped and none
    is duplicated** — the partition invariant (see module docstring).

    Returns a :class:`SegmentationResult`:

    - on success, ``segments`` holds the ordered clause segments and ``error`` is
      ``None``. ``order_index`` runs ``0..N-1`` in document order.
    - when the tree has **no** Pasal node (Kebutuhan 9.6), segmentation stops and
      the result carries an ``error`` with an **empty** ``segments`` list — never
      a partial clause set.
    """
    top_level = tree.root.children

    # Kebutuhan 9.6: no Pasal-level structure → stop, no partial clauses.
    if not any(node.kind is NodeKind.PASAL for node in top_level):
        return SegmentationResult(
            segments=[],
            error=(
                "Struktur dokumen tidak dapat di-parse: tidak ditemukan "
                "struktur tingkat Pasal untuk disegmentasi."
            ),
        )

    # Partition the top-level nodes into the leading pre-Pasal run (preamble) and
    # a sequence of per-Pasal groups. A Pasal owns its subordinate poin/tabel as
    # *children* (so they travel with it); a top-level non-Pasal node that
    # appears *after* a Pasal is grouped with the most recent Pasal so its text
    # is not dropped. The tree is **not** mutated — grouping is done on a local
    # list of node spans so ``tree.full_text()`` stays the partition reference.
    preamble_nodes: list[DocumentNode] = []
    pasal_spans: list[list[DocumentNode]] = []
    for node in top_level:
        if node.kind is NodeKind.PASAL:
            pasal_spans.append([node])
        elif not pasal_spans:
            # A top-level non-Pasal node before the first Pasal → preamble.
            preamble_nodes.append(node)
        else:
            # A top-level non-Pasal node after a Pasal (not nested under it):
            # append it to the most recent Pasal's span so its text is retained
            # and the partition stays complete.
            pasal_spans[-1].append(node)

    segments: list[ClauseSegment] = []
    order_index = 0

    if preamble_nodes:
        texts, locators = _collect_span(preamble_nodes)
        segments.append(
            ClauseSegment(
                order_index=order_index,
                text="\n".join(texts),
                node_path=" > ".join(locators),
                is_preamble=True,
            )
        )
        order_index += 1

    for span in pasal_spans:
        texts, locators = _collect_span(span)
        segments.append(
            ClauseSegment(
                order_index=order_index,
                text="\n".join(texts),
                node_path=" > ".join(locators),
                is_preamble=False,
            )
        )
        order_index += 1

    return SegmentationResult(segments=segments, error=None)


def segment_or_raise(tree: DocumentTree) -> list[ClauseSegment]:
    """Like :func:`segment` but raise on a tree with no Pasal structure.

    Convenience wrapper for callers that prefer an exception to an error-bearing
    result. Raises :class:`SegmentationError` when no Pasal-level structure is
    present (Kebutuhan 9.6); otherwise returns the ordered clause segments.
    """
    result = segment(tree)
    if result.error is not None:
        raise SegmentationError(result.error)
    return result.segments


__all__ = [
    "ClauseSegment",
    "SegmentationError",
    "SegmentationResult",
    "segment",
    "segment_or_raise",
]
