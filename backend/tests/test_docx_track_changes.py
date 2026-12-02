

def test_strip_orphan_comment_marks_prevents_stale_comment_anchor():
    """Leftover comment anchors in the source must not capture a new comment's id."""
    import docx
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    from app.services.docx_track_changes import (
        add_comment_over,
        strip_orphan_comment_marks,
    )

    document = docx.Document()
    old = document.add_paragraph("Pasal lama")
    document.add_paragraph("Pasal baru")
    for tag in ("w:commentRangeStart", "w:commentRangeEnd"):
        el = OxmlElement(tag)
        el.set(qn("w:id"), "0")
        old._p.append(el)

    assert strip_orphan_comment_marks(document) == 2
    target = document.paragraphs[1]
    run = target.runs[0]._r
    assert add_comment_over(document, [run], ["catatan"], author="A", initials="A")

    starts = list(document.element.body.iter(qn("w:commentRangeStart")))
    assert len(starts) == 1
    assert "Pasal baru" in "".join(starts[0].getparent().itertext())


def test_word_now_is_gmt7_wall_clock():
    import datetime

    from app.services.docx_track_changes import word_now

    value = word_now()
    assert value.endswith("Z")
    stamp = datetime.datetime.fromisoformat(value[:-1])
    utc_now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    assert abs((stamp - utc_now) - datetime.timedelta(hours=7)) < datetime.timedelta(minutes=1)


def test_comment_and_tracked_change_dates_use_gmt7():
    import docx
    from docx.oxml.ns import qn

    from app.services.docx_track_changes import (
        TrackContext,
        add_comment_over,
        track_replace_paragraph,
    )

    document = docx.Document()
    paragraph = document.add_paragraph("lama")
    ctx = TrackContext()
    changed = track_replace_paragraph(ctx, paragraph, "baru")
    add_comment_over(document, changed, ["x"], author="A", initials="A", date=ctx.date)
    body = document.element.body
    dates = {e.get(qn("w:date")) for e in body.iter() if e.get(qn("w:date"))}
    assert dates == {ctx.date}
    assert [c.timestamp for c in document.comments]
