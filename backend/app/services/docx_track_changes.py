"""Word "Track Changes" + comments for a ``.docx`` (python-docx / raw OOXML).

Used by the revised-document download so an accepted Redline shows up exactly
like an edit made with Word's Review > Track Changes:

- removed text is kept as a tracked deletion (``w:del``; Word shows it struck
  through and the reviewer can Accept/Reject it);
- added text is a tracked insertion (``w:ins``) and is also highlighted yellow;
- a whole removed line also marks its paragraph mark as deleted, a whole added
  line marks its new paragraph mark as inserted, so Accept/Reject leaves no
  stray empty paragraphs;
- a Word comment can be anchored over a range of changed content.

Edits are computed per paragraph with a word-level diff, and the original run
formatting (bold, italic, font, ...) of unchanged and deleted text is kept.
"""

from __future__ import annotations

import copy
import datetime
import difflib
import itertools
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from docx.enum.text import WD_COLOR_INDEX
from docx.shared import RGBColor
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from docx.text.run import Run

#: Run children a paragraph can be rebuilt from without losing content.
_SIMPLE_RUN_CHILDREN = {
    qn("w:rPr"),
    qn("w:t"),
    qn("w:tab"),
    qn("w:br"),
    qn("w:cr"),
    qn("w:lastRenderedPageBreak"),
}
_TOKEN_RE = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)
#: Below this word-level similarity a paragraph is tracked as one deletion of the
#: old text plus one insertion of the new text instead of a word-by-word diff.
REWRITE_SIMILARITY = 0.4


def word_now() -> str:
    """Current time as the ``w:date`` value, written in GMT+7 (Asia/Jakarta).

    Word reads ``w:date`` as the author's local clock time and ignores the zone
    designator (it writes local time followed by "Z" itself). Writing the UTC
    clock would therefore show reviewers a time 7 hours behind, so the Jakarta
    wall-clock time is written.
    """
    from app.timezone import get_display_now

    return get_display_now().replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def normalize_line(text: str) -> str:
    """Whitespace-insensitive key used to match a clause line to a paragraph."""
    return " ".join((text or "").split())


@dataclass
class TrackContext:
    """Author/date/id source shared by every tracked change of one document."""

    author: str = "Erajaya Legal Review (AI)"
    date: str = field(default_factory=lambda: word_now())
    _ids: itertools.count = field(default_factory=lambda: itertools.count(9000))

    def mark(self, tag: str):
        """A new ``w:ins`` / ``w:del`` element with id, author and date."""
        el = OxmlElement(tag)
        el.set(qn("w:id"), str(next(self._ids)))
        el.set(qn("w:author"), self.author)
        el.set(qn("w:date"), self.date)
        return el


# ---------------------------------------------------------------------------
# Run construction
# ---------------------------------------------------------------------------


def _append_text(r, text: str, *, deleted: bool) -> None:
    """Append ``text`` to run ``r`` as w:t / w:delText, tabs and breaks as elements."""
    for piece in re.split(r"(\t|\n)", text):
        if not piece:
            continue
        if piece == "\t":
            r.append(OxmlElement("w:tab"))
        elif piece == "\n":
            r.append(OxmlElement("w:br"))
        else:
            t = OxmlElement("w:delText" if deleted else "w:t")
            t.text = piece
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            r.append(t)


#: Explicit look of tracked text, so it reads the same in every viewer:
#: deletions struck through in red, insertions black on a yellow highlight.
DELETED_COLOR = RGBColor(0xFF, 0x00, 0x00)
INSERTED_COLOR = RGBColor(0x00, 0x00, 0x00)


def _style_deleted(r) -> None:
    font = Run(r, None).font
    font.strike = True
    font.color.rgb = DELETED_COLOR


def _style_inserted(r) -> None:
    font = Run(r, None).font
    font.highlight_color = WD_COLOR_INDEX.YELLOW
    font.color.rgb = INSERTED_COLOR


def _make_run(rpr, text: str, *, deleted: bool = False, highlight: bool = False):
    r = OxmlElement("w:r")
    if rpr is not None:
        r.append(copy.deepcopy(rpr))
    if deleted:
        _style_deleted(r)
    if highlight:
        _style_inserted(r)
    _append_text(r, text, deleted=deleted)
    return r


def _wrap(ctx: TrackContext, tag: str, runs: Iterable) -> object:
    wrapper = ctx.mark(tag)
    for r in runs:
        wrapper.append(r)
    return wrapper


def _mark_paragraph(ctx: TrackContext, p, tag: str) -> None:
    """Track the paragraph mark itself as inserted (``w:ins``) or deleted (``w:del``)."""
    ppr = p.get_or_add_pPr()
    rpr = ppr.find(qn("w:rPr"))
    if rpr is None:
        rpr = OxmlElement("w:rPr")
        anchor = ppr.find(qn("w:sectPr"))
        if anchor is None:
            anchor = ppr.find(qn("w:pPrChange"))
        if anchor is not None:
            anchor.addprevious(rpr)
        else:
            ppr.append(rpr)
    for old in rpr.findall(qn("w:ins")) + rpr.findall(qn("w:del")):
        rpr.remove(old)
    rpr.insert(0, ctx.mark(tag))


# ---------------------------------------------------------------------------
# Paragraph-level edits
# ---------------------------------------------------------------------------


def _direct_runs(p) -> list:
    return list(p.iterchildren(qn("w:r")))


def _is_simple(p, runs: Sequence) -> bool:
    if any(child.tag not in _SIMPLE_RUN_CHILDREN for r in runs for child in r):
        return False
    return "".join(Run(r, None).text for r in runs) == Paragraph(p, None).text


def _rpr_of(r):
    return r.find(qn("w:rPr"))


def _segments(chars: list, start: int, end: int):
    """Group chars[start:end] into (rpr, text) by originating run."""
    out: list[tuple[object, str]] = []
    for ch, run in chars[start:end]:
        if out and out[-1][0] is run:
            out[-1] = (run, out[-1][1] + ch)
        else:
            out.append((run, ch))
    return [(_rpr_of(run) if run is not None else None, text) for run, text in out]


def track_replace_paragraph(ctx: TrackContext, paragraph: Paragraph, new_text: str) -> list:
    """Turn ``paragraph`` into ``new_text`` as tracked changes; return changed elements.

    Unchanged words stay plain runs with their original formatting; removed
    words go into ``w:del`` and added words into highlighted ``w:ins``.
    """
    p = paragraph._p  # noqa: SLF001 - python-docx idiom
    runs = _direct_runs(p)
    old_text = paragraph.text
    lead = old_text[: len(old_text) - len(old_text.lstrip())]
    trail = old_text[len(old_text.rstrip()) :]
    target = f"{lead}{new_text.strip()}{trail}"
    if target == old_text:
        return []

    if not runs or not _is_simple(p, runs):
        return _track_replace_complex(ctx, p, new_text)

    chars = [(ch, r) for r in runs for ch in Run(r, None).text]
    a_tokens = _TOKEN_RE.findall(old_text)
    b_tokens = _TOKEN_RE.findall(target)
    a_pos = list(itertools.accumulate((len(t) for t in a_tokens), initial=0))
    b_pos = list(itertools.accumulate((len(t) for t in b_tokens), initial=0))

    new_children: list = []
    changed: list = []
    matcher = difflib.SequenceMatcher(None, a_tokens, b_tokens, autojunk=False)
    opcodes = matcher.get_opcodes()
    words = difflib.SequenceMatcher(
        None,
        [t for t in a_tokens if not t.isspace()],
        [t for t in b_tokens if not t.isspace()],
        autojunk=False,
    )
    if words.ratio() < REWRITE_SIMILARITY:
        # A sentence rewritten end to end reads better as one deletion followed
        # by one insertion than as interleaved word fragments.
        opcodes = [("replace", 0, len(a_tokens), 0, len(b_tokens))]
    for op, i1, i2, j1, j2 in opcodes:
        a1, a2 = a_pos[i1], a_pos[i2]
        if op == "equal":
            new_children.extend(_make_run(rpr, t) for rpr, t in _segments(chars, a1, a2))
            continue
        if op in ("delete", "replace"):
            el = _wrap(
                ctx,
                "w:del",
                (_make_run(rpr, t, deleted=True) for rpr, t in _segments(chars, a1, a2)),
            )
            new_children.append(el)
            changed.append(el)
        if op in ("insert", "replace"):
            # Inserted words take the formatting of the neighbouring original text.
            if a1 > 0:
                source = chars[a1 - 1][1]
            elif chars:
                source = chars[min(a1, len(chars) - 1)][1]
            else:
                source = None
            text = target[b_pos[j1] : b_pos[j2]]
            el = _wrap(
                ctx,
                "w:ins",
                [_make_run(_rpr_of(source) if source is not None else None, text, highlight=True)],
            )
            new_children.append(el)
            changed.append(el)

    position = list(p).index(runs[0])
    for r in runs:
        p.remove(r)
    for offset, child in enumerate(new_children):
        p.insert(position + offset, child)
    return changed


def _track_replace_complex(ctx: TrackContext, p, new_text: str) -> list:
    """Fallback for paragraphs with fields/hyperlinks: delete all text, insert new."""
    changed = _track_delete_runs(ctx, p)
    rpr = None
    first = next(iter(p.iter(qn("w:r"))), None)
    if first is not None:
        rpr = _rpr_of(first)
    el = _wrap(ctx, "w:ins", [_make_run(rpr, new_text.strip(), highlight=True)])
    p.append(el)
    changed.append(el)
    return changed


def _track_delete_runs(ctx: TrackContext, p) -> list:
    """Wrap every not-yet-tracked run of ``p`` (incl. inside hyperlinks) in ``w:del``."""
    changed: list = []
    for r in list(p.iter(qn("w:r"))):
        parent = r.getparent()
        if parent.tag in (qn("w:del"), qn("w:ins")):
            continue
        for t in r.findall(qn("w:t")):
            t.tag = qn("w:delText")
        for instr in r.findall(qn("w:instrText")):
            instr.tag = qn("w:delInstrText")
        _style_deleted(r)
        wrapper = ctx.mark("w:del")
        r.addprevious(wrapper)
        wrapper.append(r)
        changed.append(wrapper)
    return changed


def track_delete_paragraph(ctx: TrackContext, paragraph: Paragraph) -> list:
    """Track the whole paragraph (text + paragraph mark) as deleted."""
    p = paragraph._p  # noqa: SLF001
    changed = _track_delete_runs(ctx, p)
    _mark_paragraph(ctx, p, "w:del")
    return changed


def track_insert_paragraph(
    ctx: TrackContext,
    anchor: Paragraph,
    text: str,
    *,
    before: bool = False,
    format_from: Paragraph | None = None,
) -> tuple[Paragraph, list]:
    """Insert a new tracked paragraph next to ``anchor``; return it and its changes.

    The new paragraph copies ``format_from``'s (default: ``anchor``'s) paragraph
    properties and first-run formatting, so it looks like its neighbours.
    """
    src = (format_from or anchor)._p  # noqa: SLF001
    new_p = OxmlElement("w:p")
    src_ppr = src.find(qn("w:pPr"))
    if src_ppr is not None:
        new_p.append(copy.deepcopy(src_ppr))
    first = next(iter(src.iter(qn("w:r"))), None)
    rpr = _rpr_of(first) if first is not None else None
    el = _wrap(ctx, "w:ins", [_make_run(rpr, text.strip(), highlight=True)])
    new_p.append(el)
    _mark_paragraph(ctx, new_p, "w:ins")
    if before:
        anchor._p.addprevious(new_p)  # noqa: SLF001
    else:
        anchor._p.addnext(new_p)  # noqa: SLF001
    return Paragraph(new_p, anchor._parent), [el]  # noqa: SLF001


# ---------------------------------------------------------------------------
# Comments
# ---------------------------------------------------------------------------


def add_comment_over(document, elements: Sequence, paragraphs: Sequence[str], *, author: str,
                     initials: str, date: str | None = None) -> bool:
    """Anchor a Word comment from the first to the last of ``elements``.

    ``elements`` are paragraph children (``w:ins`` / ``w:del`` / ``w:r``) in any
    order; they are sorted into document order. ``paragraphs`` are the comment
    body lines. Returns False when there is nothing to anchor.
    """
    if not elements or not paragraphs:
        return False
    body = document.element.body
    order = {p: i for i, p in enumerate(body.iter(qn("w:p")))}

    def _key(el):
        p = _owning_paragraph(el)
        if p is None:
            return (len(order), 0)
        return (order.get(p, len(order)), list(p).index(_top_child(el, p)))

    ordered = sorted(elements, key=_key)
    first, last = ordered[0], ordered[-1]

    comment = document.comments.add_comment(text=paragraphs[0], author=author, initials=initials)
    for line in paragraphs[1:]:
        comment.add_paragraph(line)
    comment._comment_elm.set(qn("w:date"), date or word_now())  # noqa: SLF001
    cid = str(comment.comment_id)

    start = OxmlElement("w:commentRangeStart")
    start.set(qn("w:id"), cid)
    end = OxmlElement("w:commentRangeEnd")
    end.set(qn("w:id"), cid)
    ref_run = OxmlElement("w:r")
    ref = OxmlElement("w:commentReference")
    ref.set(qn("w:id"), cid)
    ref_run.append(ref)

    first_top = _top_child(first, _owning_paragraph(first))
    last_top = _top_child(last, _owning_paragraph(last))
    first_top.addprevious(start)
    last_top.addnext(end)
    end.addnext(ref_run)
    return True


def strip_orphan_comment_marks(document) -> int:
    """Remove comment anchors whose comment no longer exists; return how many.

    Source documents often keep ``commentRangeStart/End`` and reference runs after
    their comments were deleted. Such leftovers keep their old ids, so a new
    comment can reuse one (python-docx numbers from the comments part) and Word
    then anchors it at the stale position instead of ours.
    """
    live = {str(c.comment_id) for c in document.comments}
    body = document.element.body
    removed = 0
    for tag in ("w:commentRangeStart", "w:commentRangeEnd"):
        for el in list(body.iter(qn(tag))):
            if el.get(qn("w:id")) not in live:
                el.getparent().remove(el)
                removed += 1
    for ref in list(body.iter(qn("w:commentReference"))):
        if ref.get(qn("w:id")) not in live:
            run = ref.getparent()
            if run is not None and run.getparent() is not None:
                run.getparent().remove(run)
                removed += 1
    return removed


def _owning_paragraph(el):
    p = el
    while p is not None and p.tag != qn("w:p"):
        p = p.getparent()
    return p


def _top_child(el, p):
    """The direct child of paragraph ``p`` that contains ``el``."""
    node = el
    while node.getparent() is not None and node.getparent() is not p:
        node = node.getparent()
    return node


__all__ = [
    "TrackContext",
    "add_comment_over",
    "normalize_line",
    "word_now",
    "strip_orphan_comment_marks",
    "track_delete_paragraph",
    "track_insert_paragraph",
    "track_replace_paragraph",
]
