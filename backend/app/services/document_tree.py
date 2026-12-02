"""Hierarchical ``DocumentTree`` representation of a parsed Contract_Document.

This module defines the layout-aware, hierarchical representation that the
Contract_Parser produces (design.md §5, Kebutuhan 9.1). The parser (Task 11.2)
turns an uploaded ``.docx`` / ``.pdf`` into a :class:`DocumentTree` that
preserves the document's structure — Judul (titles), Pasal (articles),
poin berhuruf (lettered points), and Tabel (tables) — along with the original
sequential order and parent/child nesting of those elements.

Scope boundary (Task 11.2 vs Task 12)
-------------------------------------
Task 11.2 is responsible for *producing the hierarchical text representation*
from a file (parsing + OCR). It is **not** responsible for clause segmentation
or classification: turning a :class:`DocumentTree` into segmented, classified
``Clause`` objects is Task 12 (``segment(tree) -> Clause[]``). This module
therefore models structure and text only; it carries no clause-type or
risk information.

Design notes
------------
- The tree is deliberately a plain, serialisable data structure (no ORM, no
  database dependency) so it can be built offline, passed between the parser and
  the segmenter (Task 12), and asserted on in tests.
- :class:`NodeKind` enumerates the node kinds called out by Kebutuhan 9.1.
- Each node records the 1-based source ``page`` it was extracted from (when
  known) so downstream consumers can relate a node to the low-confidence page
  set surfaced by the parser (Kebutuhan 8.4).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class NodeKind(StrEnum):
    """Kind of a :class:`DocumentNode` (Kebutuhan 9.1).

    The four structural kinds named by the requirement, plus a ``ROOT`` sentinel
    for the tree root which owns the top-level nodes but is not itself a source
    element.
    """

    ROOT = "root"
    JUDUL = "judul"  # title / heading
    PASAL = "pasal"  # article
    POIN = "poin"  # lettered point (poin berhuruf), e.g. "a.", "b."
    TABEL = "tabel"  # table


@dataclass(slots=True)
class DocumentNode:
    """One node in a :class:`DocumentTree`.

    - ``kind`` — the structural kind (:class:`NodeKind`).
    - ``text`` — the node's own text (excluding descendants' text).
    - ``identifier`` — an optional canonical locator, e.g. ``"Pasal 1"`` for a
      Pasal or ``"a"`` for a lettered point. ``None`` for untitled nodes.
    - ``page`` — the 1-based source page the node was extracted from, when known.
    - ``children`` — ordered child nodes, preserving the source nesting and the
      original sequential order (Kebutuhan 9.1).
    """

    kind: NodeKind
    text: str = ""
    identifier: str | None = None
    page: int | None = None
    children: list[DocumentNode] = field(default_factory=list)

    def add(self, child: DocumentNode) -> DocumentNode:
        """Append ``child`` as the next child and return it (for chaining)."""
        self.children.append(child)
        return child

    def iter_preorder(self) -> list[DocumentNode]:
        """Return all nodes in this subtree in pre-order (self then children)."""
        nodes: list[DocumentNode] = [self]
        for child in self.children:
            nodes.extend(child.iter_preorder())
        return nodes


@dataclass(slots=True)
class DocumentTree:
    """A parsed Contract_Document's hierarchical structure (Kebutuhan 9.1).

    ``root`` is a :data:`NodeKind.ROOT` node owning the top-level structural
    nodes in source order. The tree is empty (no children under ``root``) only
    when the parser extracted no structural text — a condition the parser treats
    as a parsing failure (Kebutuhan 8.7).
    """

    root: DocumentNode = field(
        default_factory=lambda: DocumentNode(kind=NodeKind.ROOT)
    )

    def nodes(self) -> list[DocumentNode]:
        """All nodes except the root sentinel, in pre-order."""
        return [n for n in self.root.iter_preorder() if n.kind is not NodeKind.ROOT]

    @property
    def is_empty(self) -> bool:
        """True when the tree holds no structural nodes (no extracted text)."""
        return not self.root.children

    def full_text(self) -> str:
        """Concatenate every node's text in source order.

        Used by the parser to decide whether *any* text was extracted
        (Kebutuhan 8.7) and by downstream consumers that want the flat text.
        """
        parts = [n.text for n in self.nodes() if n.text]
        return "\n".join(parts)


__all__ = ["DocumentNode", "DocumentTree", "NodeKind"]
