"""Adding new text to a page (G13; PLAN.md §4.7b and Phase 11).

New text is page content, not an annotation: every reader shows, prints and searches
it. It is written by the same writer as edits (``text_edit._write``), on top of the
page, so it is ordinary text from then on: it can be edited, formatted, moved, copied
and deleted like any other.

* **Fonts:** each character's :class:`~palimpsest.core.formatting.Format` becomes a
  style as when formatting (``formatting.Deriver``): the document's own font of that
  family and face, else the standard or installed one. Characters that font lacks fall
  back to an installed font (``fonts.fallback_fonts``), embedded once as a subset, as in
  edits; the others stay in the chosen font (an edit's fallback only gets the missing
  characters, so it may put them all in one font, but here every character comes in).
* **Layout:** the text's own lines (``\\n``), each wrapped at ``width`` points if given
  (greedy, between words; a word wider than the box is broken), aligned left, centre,
  right or justified, with a line pitch of 1.2 × the largest size on each line.
* **Writing:** one made-up :class:`~palimpsest.core.text_edit.Line` holds all of it:
  ``t`` along the first baseline, ``n`` across it (each line's baseline offset). The
  edit writer's pieces turn it into operators (``_add_fallbacks``, ``_content``), which
  go into a placed form of their own on top of the page (``/PDFEditorPlaced``, as pasted
  content: PDF page coordinates, identity ``/Matrix``, its own font resources). Its info
  records the lines' boxes, so moving the text transforms this form, plus the box width
  and alignment. Each line is then checked as edits are (``_verify``).
* **Placing:** ``at`` is the top-left corner of the text. Fonts' ascenders differ, so the
  text is first written with its first baseline at ``at``; then the form's ``/Matrix``
  moves it down by as much as the first line reaches above its baseline.

Coordinates are displayed page coordinates (what the view shows), so rotated and cropped
pages need nothing special.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import pymupdf

from palimpsest.core import fonts
from palimpsest.core import objects as O
from palimpsest.core import placement as P
from palimpsest.core import text_edit as TE
from palimpsest.core.content_filter import pdf_to_page
from palimpsest.core.fonts import FontError
from palimpsest.core.formatting import Deriver, Format
from palimpsest.core.objects import Kind, PageObject
from palimpsest.core.paragraph import Align
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import Line, Style, TextEditError

DEFAULT_FORMAT = Format(family="Helvetica", size=12.0)
LINE_PITCH = 1.2           # baseline to baseline, in sizes of the line's largest text
FIND_TOLERANCE = 0.6       # points: finding the written lines again
PASTE_FIT = 0.8            # pasted text wider than this much of the page wraps there
MAX_PASTE = 20_000         # characters: more is refused (pasting is not importing)
PASTE_LINE = 1.4           # sizes: the height of one line, room for any font


@dataclass
class AddPlan:
    """What adding the text would do; shown while typing."""
    lines: list[str] = field(default_factory=list)   # as wrapped
    substitutes: list[str] = field(default_factory=list)  # fallback fonts used
    notes: list[str] = field(default_factory=list)   # fonts chosen, styles simulated
    width: float = 0.0          # of the widest line (the box width when justified)
    height: float = 0.0         # first baseline to the last line's baseline


@dataclass
class _Char:
    ch: str
    style: int
    encoder: object             # FontEncoder, or None: a fallback font draws it
    width: float


@dataclass
class _Layout:
    line: Line                  # every glyph, from the first baseline's left end
    out: list[TE._Out]
    fallbacks: dict[int, str]   # style -> characters needing a fallback font
    rows: list[tuple[float, float, str]]   # each line: (t of its start, n, its text)
    plan: AddPlan


def plan_text(session: DocumentSession, index: int, text: str,
              formats: Sequence[Format] | None = None, *, width: float | None = None,
              align: Align = Align.LEFT) -> AddPlan:
    """How ``text`` would be laid out and which fonts it would use. Raises
    TextEditError when some character can't be drawn by any font."""
    layout = _layout(session, index, (0.0, 0.0), text, formats, width, align)
    if layout is None:
        return AddPlan()
    try:
        _resolve(layout.line, layout.fallbacks, layout.plan.substitutes)
    except FontError as exc:
        raise TextEditError(str(exc)) from exc
    return layout.plan


def insert_text(session: DocumentSession, index: int, at: tuple[float, float], text: str,
                formats: Sequence[Format] | None = None, *, width: float | None = None,
                align: Align = Align.LEFT, label: str = "Add text") -> list[PageObject]:
    """Add ``text`` on top of page ``index`` as one undo step, ``label``.

    ``at``: the top-left corner of the text, in displayed page coordinates.
    ``formats``: one per character of ``text`` (default: Helvetica 12 pt, black).
    ``width``: wrap the lines at this many points (None: each line as typed); also the
    box the alignment works in (without it, the widest line). Text with nothing visible
    adds nothing. Returns the new text lines, top to bottom. Raises TextEditError.
    """
    layout = _layout(session, index, at, text, formats, width, align)
    if layout is None:
        return []
    try:
        with session.edit(label) as doc:
            page = doc[index]
            resolved = _resolve(layout.line, layout.fallbacks, layout.plan.substitutes)
            xref = _write_form(doc, page, layout, resolved)
            session._cache.clear()      # the page changed: list its objects afresh
            _drop_ascent(session, doc, index, xref, layout, at)
            session._cache.clear()
            for t, n, row in layout.rows:
                if row.strip():
                    TE._verify(page, _row_line(layout.line, t, n), row)
            objs = _find(session, index, layout)
            P._set_info(doc, xref, {
                "matrix": list(P._matrix(doc, xref)),
                "objects": [[o.kind.value, *o.bbox] for o in objs],
                "text": {"width": width, "align": align.value}})
    except FontError as exc:
        raise TextEditError(str(exc)) from exc
    return _find(session, index, layout)


def _write_form(doc: pymupdf.Document, page: pymupdf.Page, layout: _Layout,
                resolved) -> int:
    """Write the laid-out text into a new placed form on top of the page; its xref."""
    TE._add_fallbacks(doc, page, layout.line, layout.out, resolved)
    names = {o.encoder.xref: f"FEd{o.encoder.xref}" for o in layout.out}
    content = TE._content(doc, page, layout.line, layout.out, names)
    font_dict = "".join(f"/{name} {xref} 0 R" for xref, name in names.items())
    xref = doc.get_new_xref()
    doc.update_object(xref, (
        "<</Type/XObject/Subtype/Form"
        f"/BBox{P._reach(page.mediabox)}/Matrix[1 0 0 1 0 0]"
        f"/Resources<</Font<<{font_dict}>>>>>>"))
    doc.update_stream(xref, content)
    P._set_info(doc, xref, {"matrix": [1, 0, 0, 1, 0, 0], "objects": []})
    name = f"PEd{xref}"
    TE._add_resource(doc, page, "XObject", name, xref)
    P._invoke_on_top(doc, page, name)
    return xref


def _drop_ascent(session: DocumentSession, doc: pymupdf.Document, index: int, xref: int,
                 layout: _Layout, at) -> None:
    """Move the written text down so that its first line's top is at ``at``."""
    found = _find(session, index, layout)
    rows = [n for _t, n, row in layout.rows if row.strip()]
    if not found or not rows:
        return
    drop = pymupdf.Point(at).y + rows[0] - found[0].display_bbox[1]
    if abs(drop) < 0.001:
        return
    page = doc[index]
    derot = page.derotation_matrix
    d = pymupdf.Point(0, drop) * derot - pymupdf.Point(0, 0) * derot   # unrotated
    to_page = pdf_to_page(page)
    move = to_page * pymupdf.Matrix(1, 0, 0, 1, d.x, d.y) * ~to_page
    doc.xref_set_key(xref, "Matrix", "[" + " ".join(P._n(v) for v in move) + "]")
    layout.line.origin = layout.line.origin + d


def paste_text(session: DocumentSession, index: int, text: str,
               fmt: Format = DEFAULT_FORMAT, *, align: Align = Align.LEFT,
               centre: tuple[float, float] | None = None) -> list[PageObject]:
    """Paste plain text from another application as new text, one undo step "Paste
    text": all in ``fmt``, centred on ``centre`` (displayed points; default: the page's
    centre) and moved into the page. Lines wider than PASTE_FIT of the page wrap at
    that width. Raises TextEditError (nothing visible, too long, no font)."""
    if len(text) > MAX_PASTE:
        raise TextEditError(f"The text on the clipboard is too long to paste "
                            f"({len(text):,} characters; at most {MAX_PASTE:,}).")
    formats = [fmt] * len(text)
    page_w, page_h = session.page_size(index)
    plan = plan_text(session, index, text, formats, align=align)
    if not plan.lines:
        raise TextEditError("There is no text on the clipboard to paste.")
    width = None
    if plan.width > PASTE_FIT * page_w:
        width = PASTE_FIT * page_w
        plan = plan_text(session, index, text, formats, width=width, align=align)
    box_w = width if width is not None else plan.width
    # First line's top to the last line's bottom: fonts reach up to about 1.1 sizes
    # above their baseline and 0.3 below.
    box_h = plan.height + PASTE_LINE * fmt.size
    cx, cy = centre if centre is not None else (page_w / 2, page_h / 2)
    x = _inside(cx - box_w / 2, box_w, page_w)
    y = _inside(cy - box_h / 2, box_h, page_h)
    return insert_text(session, index, (x, y), text, formats, width=width, align=align,
                       label="Paste text")


def _inside(start: float, size: float, limit: float) -> float:
    """``start`` moved so that [start, start + size] lies in [0, limit] if it fits."""
    return max(0.0, min(start, limit - size))


# ===================================================================== layout

def _layout(session: DocumentSession, index: int, at, text: str, formats, width,
            align: Align) -> _Layout | None:
    chars = _normalize(text, formats)
    if not any(not ch.isspace() for ch, _fmt in chars):
        return None
    if width is not None and width <= 0:
        raise TextEditError("The text box has no width.")
    page = session.doc[index]
    derot = page.derotation_matrix
    origin = pymupdf.Point(at) * derot
    direction = pymupdf.Point(1, 0) * derot - pymupdf.Point(0, 0) * derot
    base = Style(font_name=DEFAULT_FORMAT.family, font_xref=0, flags=0,
                 size=DEFAULT_FORMAT.size, color=DEFAULT_FORMAT.color, alpha=255)
    line = Line(page=index, origin=origin, direction=direction, glyphs=[], styles=[base],
                all_origins=[])
    deriver = Deriver(session, line)
    try:
        measured = [ch if ch == "\n" else _measure(line, deriver.derive(0, fmt), ch)
                    for ch, fmt in chars]
    except FontError as exc:
        raise TextEditError(str(exc)) from exc

    paragraphs: list[list[_Char]] = [[]]
    sizes: list[float] = [line.styles[0].size]      # each paragraph's last size so far
    for item in measured:
        if item == "\n":
            paragraphs.append([])
            sizes.append(sizes[-1])
        else:
            paragraphs[-1].append(item)
            sizes[-1] = line.styles[item.style].size
    rows: list[tuple[list[_Char], bool, float]] = []   # chars, last of paragraph, size
    for para, size in zip(paragraphs, sizes):
        wrapped = _wrap(para, width) if para else [[]]
        for i, row in enumerate(wrapped):
            rows.append((row, i == len(wrapped) - 1, size))

    widths = [sum(c.width for c in row) for row, _last, _size in rows]
    box = width if width is not None else max(widths)
    out: list[TE._Out] = []
    fallbacks: dict[int, str] = {}
    placed: list[tuple[float, float, str]] = []
    n = 0.0
    for number, ((row, last, empty_size), row_width) in enumerate(zip(rows, widths)):
        biggest = max((line.styles[c.style].size for c in row), default=empty_size)
        if number:
            n += LINE_PITCH * biggest
        spaces = sum(1 for c in row if c.ch == " ")
        extra = 0.0           # justified: added to each space
        start = 0.0
        if align is Align.CENTER:
            start = (box - row_width) / 2
        elif align is Align.RIGHT:
            start = box - row_width
        elif align is Align.JUSTIFY and not last and spaces and width is not None:
            extra = (box - row_width) / spaces
        t = start
        for c in row:
            st = line.styles[c.style]
            if c.encoder is None:
                fallbacks[c.style] = fallbacks.get(c.style, "") + c.ch
            out.append(TE._Out(c.ch, t, n, c.style, c.encoder, st.size, st.hscale))
            t += c.width + (extra if c.ch == " " else 0.0)
        placed.append((start, n, "".join(c.ch for c in row)))

    plan = AddPlan(lines=[text for _t, _n, text in placed],
                   width=box if align is Align.JUSTIFY else max(widths), height=n)
    plan.notes = TE.style_notes(line, out)
    return _Layout(line, out, fallbacks, placed, plan)


def _normalize(text: str, formats) -> list[tuple[str, Format]]:
    """Characters and their formats: line breaks as "\\n", tabs as a space, other
    control characters dropped."""
    if formats is not None and len(formats) != len(text):
        raise ValueError("one format per character of the text is needed")
    out: list[tuple[str, Format]] = []
    previous = ""
    for i, ch in enumerate(text):
        fmt = formats[i] if formats is not None else DEFAULT_FORMAT
        if ch == "\n" and previous == "\r":
            previous = ch
            continue
        previous = ch
        if ch in "\r\n  \x0b\x0c\x85":
            out.append(("\n", fmt))
        elif ch == "\t":
            out.append((" ", fmt))
        elif ch.isprintable() or ch == " ":
            out.append((ch, fmt))
    return out


def _measure(line: Line, style_index: int, ch: str) -> _Char:
    """``ch`` in this style: the font that draws it and its advance (as in edits)."""
    style = line.styles[style_index]
    enc = TE._encoder_for(line, style_index, ch)
    if enc is None and ch == " ":
        enc = style.encoder
    drawable = enc is not None and (enc.can_draw(ch) or ch == " ")
    adv = enc.advance(ch) if drawable else None
    if adv is None:
        adv = TE._fallback_advance(style, ch)
    width = style.hscale * adv * style.size + style.spacing
    if ch == " ":
        width += style.word_spacing
    return _Char(ch, style_index, enc if drawable else None, width)


def _wrap(chars: list[_Char], width: float | None) -> list[list[_Char]]:
    """Lines of at most ``width`` points, broken between words (spaces at a break are
    dropped; a word wider than the box is broken between characters). Without a width:
    the one line."""
    if width is None:
        return [_trim_end(chars)]
    words: list[list[_Char]] = []       # each: a word and the spaces after it
    for c in chars:
        if not words or (c.ch != " " and words[-1][-1].ch == " " and
                         any(x.ch != " " for x in words[-1])):
            words.append([c])
        else:
            words[-1].append(c)
    rows: list[list[_Char]] = []
    row: list[_Char] = []
    for word in words:
        if row and _width(row + _trim_end(word)) > width:
            rows.append(_trim_end(row))
            row = _trim_start(word)
        else:
            row += word
        while _width(_trim_end(row)) > width and len(_trim_end(row)) > 1:
            cut = _fit(row, width)
            rows.append(row[:cut])
            row = _trim_start(row[cut:])
    rows.append(_trim_end(row))
    return rows


def _fit(row: list[_Char], width: float) -> int:
    """How many characters of ``row`` fit in ``width`` (at least one)."""
    total = 0.0
    for i, c in enumerate(row):
        total += c.width
        if total > width:
            return max(1, i)
    return len(row)


def _width(row: list[_Char]) -> float:
    return sum(c.width for c in row)


def _trim_end(row: list[_Char]) -> list[_Char]:
    end = len(row)
    while end and row[end - 1].ch == " ":
        end -= 1
    return row[:end]


def _trim_start(row: list[_Char]) -> list[_Char]:
    start = 0
    while start < len(row) and row[start].ch == " ":
        start += 1
    return row[start:]


def _resolve(line: Line, fallbacks: dict[int, str],
             substitutes: list[str]) -> dict[int, dict[str, fonts.Fallback]]:
    """The font for each character a style has no page font for: the style's own
    standard or installed font where it has the character, else the closest fallback.
    Fallback names go to ``substitutes``. Raises TextEditError."""
    resolved: dict[int, dict[str, fonts.Fallback]] = {}
    for index, chars in fallbacks.items():
        st = line.styles[index]
        name = TE._original_name(st)
        own = fonts.fallback_font(name, st.flags, "a")
        choice: dict[str, fonts.Fallback | None] = {}
        rest = ""
        for ch in dict.fromkeys(chars):
            if own is not None and fonts.fallback_covers(own, ch):
                choice[ch] = own
            elif ch != " ":
                rest += ch
        if rest:
            choice.update(fonts.fallback_fonts(name, st.flags, rest))
        missing = "".join(ch for ch, fb in choice.items() if fb is None)
        if missing:
            raise TextEditError(f"No installed font can draw “{missing}”.")
        resolved[index] = choice
        for fb in choice.values():
            if fb != own and fb.display not in substitutes and fb.display != st.intended:
                substitutes.append(fb.display)
    return resolved


# ===================================================================== after writing

def _row_line(line: Line, t: float, n: float) -> Line:
    """A line whose origin is the start of one written row (for checking it)."""
    return Line(page=line.page, origin=line.point(t, n), direction=line.direction,
                glyphs=[], styles=line.styles, all_origins=[])


def _find(session: DocumentSession, index: int, layout: _Layout) -> list[PageObject]:
    """The text objects now on the page that hold the written glyphs, top to bottom."""
    wanted = [layout.line.point(o.t, o.n) for o in layout.out if not o.ch.isspace()]
    found: list[PageObject] = []
    for obj in O.page_objects(session, index):
        if obj.kind is not Kind.TEXT:
            continue
        if any(abs(x - p.x) <= FIND_TOLERANCE and abs(y - p.y) <= FIND_TOLERANCE
               for x, y in obj.origins for p in wanted):
            found.append(obj)
    found.sort(key=lambda o: (o.display_bbox[1], o.display_bbox[0]))
    return found
