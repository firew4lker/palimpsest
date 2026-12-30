"""Paragraph editing: edit a block of wrapped lines as one text and wrap it again.

How it works (see PLAN.md §4.5, “Paragraph editing”):

1. **Finding the paragraph.** Starting from a line, neighbouring lines join it while
   they run in the same direction, at a similar size, one line pitch apart, and share
   the left edge (the first line may be indented), the right edge or the centre. A
   line that ends early, with room for the next line's first word, ends a paragraph.
2. **The text** is the lines joined by spaces. A word broken across two lines with a
   hyphen ("sen-" / "tences") becomes one word again; other hyphens at a line end are
   kept, with no space after them. Hard line breaks (``\\n``) typed by the user start new paragraphs.
3. **Styles.** The old and new text are compared character by character; each
   character keeps the style (font, size, colour…) of the character it came from, and
   inserted ones take the style of the character before them.
4. **Wrapping** is greedy, using the font's glyph widths and the measured spacing, to
   the paragraph's width; lines break after spaces and hyphens. Lines keep their
   baselines, and new lines continue at the line pitch. The alignment (left, right,
   centred, justified) and the first-line indent are kept.
5. **Writing.** Lines that come out exactly as before stay in the page untouched; the
   others are removed and written again in one block where the first one was (via
   ``text_edit``'s writer, font fallbacks included), then read back and verified.
"""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass, field
from enum import Enum

import pymupdf

from palimpsest.core import objects as O
from palimpsest.core import text_edit as TE
from palimpsest.core.fonts import FontError
from palimpsest.core.objects import PageObject
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import Glyph, Line, TextEditError, _Out

SIZE_RATIO = 0.15          # lines of one paragraph differ in size by at most 15%
PITCH_RANGE = (0.9, 2.2)   # baseline distance, in font sizes
PITCH_TOLERANCE = 0.15     # of the paragraph's pitch
EDGE_TOLERANCE = 1.0       # points: shared left/right edges or centres
MAX_INDENT = 6.0           # font sizes: a first line indented more is something else
WRAP_SLACK = 0.5           # points a line may run past the paragraph's width
WIDTH_KEY = "PDFEditorParagraphs"   # page key: widths of paragraphs we wrapped


class Align(Enum):
    LEFT = "left"
    RIGHT = "right"
    CENTER = "center"
    JUSTIFY = "justify"


@dataclass
class Paragraph:
    page: int
    objects: list[PageObject]      # the lines, top to bottom
    lines: list[Line]
    merged: Line                   # every glyph, positioned from the first line's origin
    starts: list[float]            # along the baseline, where each line starts
    ends: list[float]
    baselines: list[float]         # across, each line's baseline
    offsets: list[int]             # index in merged.glyphs of each line's first glyph
    align: Align
    left: float                    # body lines' start (the first line may be indented)
    right: float                   # the paragraph's right edge
    indent: float                  # first line start - left
    pitch: float
    text: str                      # the lines joined
    sources: list[int | None]      # for each character of text: its glyph in merged

    @property
    def center(self) -> float:
        mids = sorted((s + e) / 2 for s, e in zip(self.starts, self.ends))
        return mids[len(mids) // 2]


@dataclass
class ParagraphPlan:
    """What an edit would do; shown while typing."""
    substitutes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # formatting: fonts chosen, simulated
    old_lines: int = 0
    new_lines: int = 0
    rewritten: int = 0             # lines removed and written again
    starts: list[tuple[float, float]] = field(default_factory=list)  # each line's start

    @property
    def substituted(self) -> bool:
        return bool(self.substitutes)


# ================================================================== finding

@dataclass
class _Geo:
    """A raw line's position, for grouping (cheap: no fonts are read)."""
    index: int
    direction: pymupdf.Point
    origin: pymupdf.Point
    t0: float                       # start along ``direction`` from the page origin
    t1: float                       # end
    n: float                        # baseline position across
    size: float
    first_word: float               # width of the first word
    space: float                    # width of a space, roughly


def _geometry(raw: dict) -> list[_Geo]:
    """Every text line of the page, in objects.text_objects order."""
    found = []
    for block in raw["blocks"]:
        for line in block.get("lines", []):
            chars = [c for span in line["spans"] for c in span["chars"]]
            if not any(not c["c"].isspace() for c in chars):
                continue
            index = len(found)
            visible = [c for c in chars if not c["c"].isspace()]
            d = pymupdf.Point(line["dir"])
            normal = pymupdf.Point(-d.y, d.x)
            origin = pymupdf.Point(visible[0]["origin"])

            def along(c, d=d):
                return pymupdf.Point(c["origin"]).x * d.x + pymupdf.Point(c["origin"]).y * d.y

            last = visible[-1]
            box = pymupdf.Rect(last["bbox"])
            t1 = along(last) + abs(box.width * d.x) + abs(box.height * d.y)
            # The size most of the line is in (a larger word doesn't make it a heading).
            sizes: dict[float, int] = {}
            for span in line["spans"]:
                count = sum(1 for c in span["chars"] if not c["c"].isspace())
                sizes[round(span["size"], 2)] = sizes.get(round(span["size"], 2), 0) + count
            size = max(sizes, key=lambda k: (sizes[k], k))
            first_word = t1 - along(visible[0])
            started = False
            for c in chars:
                if not c["c"].isspace():
                    started = True
                elif started:
                    first_word = along(c) - along(visible[0])
                    break
            found.append(_Geo(index, d, origin, along(visible[0]), t1,
                              origin.x * normal.x + origin.y * normal.y, size, first_word,
                              0.28 * size))
    return found


def _same_run(a: _Geo, b: _Geo) -> bool:
    return (a.direction.x * b.direction.x + a.direction.y * b.direction.y > 0.9999
            and abs(b.size / a.size - 1) <= SIZE_RATIO)


def _modes(lines: list[_Geo], tol: float) -> set[str]:
    """Edges the lines share: "left" (after the first line), "right", "center"."""
    modes = set()
    body = lines[1:] if len(lines) > 2 else lines[1:]
    if body and max(g.t0 for g in body) - min(g.t0 for g in body) <= tol and (
            lines[0].t0 >= body[0].t0 - tol
            and lines[0].t0 - body[0].t0 <= MAX_INDENT * lines[0].size):
        modes.add("left")
    if max(g.t1 for g in lines[:-1] or lines) - min(g.t1 for g in lines[:-1] or lines) <= tol \
            and len(lines) > 1:
        modes.add("right")       # (all but the last line: also justified text)
    mids = [(g.t0 + g.t1) / 2 for g in lines]
    if max(mids) - min(mids) <= tol:
        modes.add("center")
    return modes


def _accepts(group: list[_Geo], new: _Geo, below: bool) -> bool:
    """Whether ``new`` continues the paragraph ``group`` (above it or below it)."""
    edge = group[-1] if below else group[0]
    if not _same_run(edge, new):
        return False
    dn = (new.n - edge.n) if below else (edge.n - new.n)
    if not PITCH_RANGE[0] * edge.size <= dn <= PITCH_RANGE[1] * edge.size:
        return False
    if len(group) > 1:
        pitch = abs(group[1].n - group[0].n)
        if abs(dn - pitch) > PITCH_TOLERANCE * pitch:
            return False
    if min(edge.t1, new.t1) <= max(edge.t0, new.t0):
        return False                            # no overlap along the line
    lines = group + [new] if below else [new] + group
    tol = EDGE_TOLERANCE + 0.05 * edge.size
    modes = _modes(lines, tol)
    if not modes:
        return False
    if "left" in modes and "center" not in modes:
        # A line that ends early, with room for the next line's first word, ends a
        # paragraph (the word would have fitted).
        right = max(g.t1 for g in lines)
        for a, b in zip(lines, lines[1:]):
            if a.t1 + a.space + b.first_word < right - tol:
                return False
    if not below and len(group) > 1 and group[0].t0 > group[1].t0 + tol:
        return False                            # group[0] is an indented first line
    return True


def find_paragraph(session: DocumentSession, obj: PageObject) -> list[PageObject]:
    """The lines of the paragraph that ``obj`` (a text line) belongs to, top to bottom."""
    page = session.doc[obj.page]
    raw = O.raw_text(page)
    return _group(session, obj, raw)[0]


def _group(session: DocumentSession, obj: PageObject, raw: dict):
    objs = O.text_objects(session, obj.page)
    geos = _geometry(raw)
    if obj.index >= len(geos) or len(geos) != len(objs):
        raise TextEditError("The text has changed; select it again.")
    group = [geos[obj.index]]
    unused = [g for g in geos if g.index != obj.index]
    hints = _width_hints(session.doc, session.doc[obj.page])
    for below in (True, False):
        while True:
            edge = group[-1] if below else group[0]
            candidates = [g for g in unused if _same_run(edge, g)
                          and ((g.n > edge.n) if below else (g.n < edge.n))]
            if not candidates:
                break
            nearest = min(candidates, key=lambda g: (abs(g.n - edge.n), abs(g.t0 - edge.t0)))
            # Several lines on the nearest baseline (columns): the overlapping one.
            same = [g for g in candidates if abs(g.n - nearest.n) < 0.2 * edge.size]
            overlapping = [g for g in same if min(edge.t1, g.t1) > max(edge.t0, g.t0)]
            if not overlapping:
                break
            nearest = min(overlapping, key=lambda g: abs(g.t0 - edge.t0))
            if not (_linked(hints, edge, nearest) or _accepts(group, nearest, below)):
                break
            unused.remove(nearest)
            group = group + [nearest] if below else [nearest] + group
    return [objs[g.index] for g in group], group


# ================================================================== reading

def read_paragraph(session: DocumentSession, obj: PageObject) -> Paragraph:
    """The paragraph ``obj`` belongs to, ready to edit. Raises TextEditError."""
    page = session.doc[obj.page]
    raw = O.raw_text(page)
    members, geos = _group(session, obj, raw)
    lines = [TE.read_line(session, o, raw) for o in members]
    for line in lines:
        TE._refuse_problems(line)
    first = lines[0]
    d = first.direction
    normal = pymupdf.Point(-d.y, d.x)

    def project(p) -> tuple[float, float]:
        delta = pymupdf.Point(p) - first.origin
        return delta.x * d.x + delta.y * d.y, delta.x * normal.x + delta.y * normal.y

    styles, glyphs, all_origins = [], [], []
    starts, ends, baselines, offsets = [], [], [], []
    text, sources = "", []
    for k, line in enumerate(lines):
        base = len(styles)
        styles += line.styles
        t0, n0 = project(line.origin)
        starts.append(t0)
        ends.append(t0 + line.end())
        baselines.append(n0)
        offsets.append(len(glyphs))
        if k:
            prev = lines[k - 1].text
            hyphen = len(prev) > 1 and prev.endswith("-") and prev[-2].isalpha() \
                and line.text[:1].isalpha()
            if hyphen and prev[-2].islower() and line.text[:1].islower():
                # A word broken across the lines ("sen-" "tences"): one word again.
                text = text[:-1]
                sources.pop()
            elif not hyphen:
                text += " "
                sources.append(None)
        for g in line.glyphs:
            t, n = project(g.origin)
            sources.append(len(glyphs))
            text += g.ch
            glyphs.append(Glyph(g.ch, t, n, g.style + base, g.width, g.origin))
        all_origins += line.all_origins
    merged = Line(obj.page, first.origin, d, glyphs, styles, all_origins,
                  ascent=first.ascent, descent=first.descent)
    for k, line in enumerate(lines):
        for deco, i0, i1 in line.decorations:
            merged.decorations.append((deco, i0 + offsets[k], i1 + offsets[k]))

    tol = EDGE_TOLERANCE + 0.05 * geos[0].size
    modes = _modes(geos, tol) if len(geos) > 1 else {"left"}
    if "left" in modes and "right" in modes and len(lines) > 1:
        # Ends line up: justified, if the spaces were stretched to do it.
        stretched = [st.word_spacing for line in lines[:-1] for st in line.styles]
        natural = [st.word_spacing for st in lines[-1].styles]
        align = Align.JUSTIFY if stretched and max(stretched) - min(natural) > 0.2 \
            else Align.LEFT
    elif "left" in modes:
        align = Align.LEFT
    elif "center" in modes:
        align = Align.CENTER
    elif "right" in modes:
        align = Align.RIGHT
    else:
        align = Align.LEFT
    left = starts[0]
    if align in (Align.LEFT, Align.JUSTIFY) and len(starts) > 1:
        left = min(starts[1:])
    pitch = (sorted(b - a for a, b in zip(baselines, baselines[1:]))[(len(lines) - 1) // 2]
             if len(lines) > 1 else 1.2 * max(st.size for st in first.styles))
    right = max(ends)
    if align is not Align.CENTER:
        # A paragraph we wrapped before keeps the width it had then (its longest
        # line may have got shorter since).
        anchor = merged.point(left, baselines[0])
        for hint in _width_hints(session.doc, page):
            x, y, dx, dy, width = hint[:5]
            if abs(x - anchor.x) < 1 and abs(y - anchor.y) < 1 and \
                    abs(dx - d.x) < 1e-3 and abs(dy - d.y) < 1e-3:
                right = max(right, left + width)
    return Paragraph(obj.page, members, lines, merged, starts, ends, baselines, offsets,
                     align, left, right, starts[0] - left if align in (
                         Align.LEFT, Align.JUSTIFY) else 0.0,
                     pitch, text, sources)


def _width_hints(doc: pymupdf.Document, page: pymupdf.Page) -> list[list[float]]:
    kind, value = doc.xref_get_key(page.xref, WIDTH_KEY)
    if kind != "string":
        return []
    try:
        hints = json.loads(value)
        return [h for h in hints if isinstance(h, list) and len(h) in (5, 6)]
    except (ValueError, TypeError):
        return []


def _linked(hints, a: _Geo, b: _Geo) -> bool:
    """Whether lines ``a`` and ``b`` start where we wrote two lines of one paragraph
    (its lines may then differ more than paragraphs usually do: a larger word)."""
    def near(point, geo):
        return abs(point[0] - geo.origin.x) < 0.6 and abs(point[1] - geo.origin.y) < 0.6
    for hint in hints:
        if len(hint) == 6 and isinstance(hint[5], list):
            points = [pt for pt in hint[5] if isinstance(pt, list) and len(pt) == 2]
            if any(near(pt, a) for pt in points) and any(near(pt, b) for pt in points):
                return True
    return False


def _remember_width(doc: pymupdf.Document, page: pymupdf.Page, para: Paragraph,
                    starts=()) -> None:
    """Record the paragraph's width (it keeps it when its longest line gets shorter)
    and where its lines start (it stays one paragraph if their spacing changed)."""
    anchor = para.merged.point(para.left, para.baselines[0])
    d = para.merged.direction
    hints = [h for h in _width_hints(doc, page)
             if not (abs(h[0] - anchor.x) < 1 and abs(h[1] - anchor.y) < 1)]
    hints.append([round(anchor.x, 3), round(anchor.y, 3), round(d.x, 6), round(d.y, 6),
                  round(para.right - para.left, 3),
                  [[round(x, 2), round(y, 2)] for x, y in starts]])
    doc.xref_set_key(page.xref, WIDTH_KEY, pymupdf.get_pdf_str(json.dumps(hints[-200:])))


def check_paragraph(session: DocumentSession, obj: PageObject) -> str | None:
    """Why the paragraph of ``obj`` can't be edited, or None if it can."""
    try:
        read_paragraph(session, obj)
    except TextEditError as exc:
        return str(exc)
    return None


# ================================================================== layout

@dataclass
class _Char:
    ch: str
    style: int
    source: int | None             # glyph in merged it came from (unchanged characters)
    n_offset: float = 0.0          # superscript/subscript offset of the source glyph


@dataclass
class _NewLine:
    chars: list[_Char]
    first: bool                    # first line of a (hard) paragraph
    last: bool                     # last line of a (hard) paragraph


def _map_styles(para: Paragraph, new_text: str) -> list[_Char]:
    old, glyphs = para.text, para.merged.glyphs

    def style_at(i: int) -> int:     # style of old character i (a joining space: before)
        while i > 0 and para.sources[i] is None:
            i -= 1
        src = para.sources[i]
        return glyphs[src].style if src is not None else glyphs[0].style

    def offset(src: int) -> float:
        line = max(k for k, off in enumerate(para.offsets) if off <= src)
        return glyphs[src].n - para.baselines[line]

    chars: list[_Char] = []
    matcher = difflib.SequenceMatcher(None, old, new_text, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            for i, j in zip(range(i1, i2), range(j1, j2)):
                src = para.sources[i]
                chars.append(_Char(new_text[j], style_at(i), src,
                                   offset(src) if src is not None else 0.0))
        elif j2 > j1:
            style = style_at(i1 - 1) if i1 > 0 else style_at(0)
            if op == "replace":
                style = style_at(i1)
            chars += [_Char(new_text[j], style, None) for j in range(j1, j2)]
    return chars


def _wrap(para: Paragraph, chars: list[_Char], widths: list[float]) -> list[_NewLine]:
    """Greedy wrapping of each hard paragraph to the paragraph's width."""
    lines: list[_NewLine] = []
    hard: list[list[int]] = [[]]
    for i, c in enumerate(chars):
        if c.ch == "\n":
            hard.append([])
        else:
            hard[-1].append(i)
    for part in hard:
        # Trim spaces at the ends.
        while part and chars[part[0]].ch == " ":
            part = part[1:]
        while part and chars[part[-1]].ch == " ":
            part = part[:-1]
        first = True
        start = 0
        produced: list[list[int]] = []
        while start < len(part) or (not part and not produced):
            if not part:
                produced.append([])
                break
            room = para.right - (para.left + (para.indent if first and not produced
                                              else 0)) + WRAP_SLACK
            if para.align in (Align.CENTER, Align.RIGHT):
                room = para.right - min(para.starts) + WRAP_SLACK
            width = 0.0
            last_break = None        # index in part after which we may break
            end = start
            while end < len(part):
                c = chars[part[end]]
                visible_width = width + widths[part[end]]
                if c.ch != " " and visible_width > room and end > start:
                    break
                width = visible_width
                if c.ch == " " or (c.ch == "-" and end + 1 < len(part)
                                   and chars[part[end + 1]].ch != " "):
                    last_break = end
                end += 1
            if end < len(part) and last_break is not None and last_break >= start:
                end = last_break + 1
            produced.append(part[start:end])
            start = end
            while start < len(part) and chars[part[start]].ch == " ":
                start += 1
            first = False
        for k, ids in enumerate(produced):
            while ids and chars[ids[-1]].ch == " ":
                ids = ids[:-1]
            lines.append(_NewLine([chars[i] for i in ids], k == 0, k == len(produced) - 1))
    return lines


def _normalize(new_text: str, formats=None):
    """Each hard line stripped; ``formats`` (one per character) kept in step."""
    text = new_text.replace("\r", "")
    if formats is None:
        return "\n".join(part.strip() for part in text.split("\n")), None
    kept = [f for ch, f in zip(new_text, formats) if ch != "\r"]
    out_text, out_formats, start = [], [], 0
    for part in text.split("\n"):
        fmts = kept[start:start + len(part)]
        start += len(part) + 1
        lead = len(part) - len(part.lstrip())
        body = part.strip()
        out_text.append(body)
        out_formats.append(fmts[lead:lead + len(body)])
    flat: list = []
    for k, fmts in enumerate(out_formats):
        if k:
            flat.append(None)       # the line break
        flat += fmts
    return "\n".join(out_text), flat


def _layout(para: Paragraph, new_text: str, formats=None, session=None):
    """(outs, removed origins, fallbacks, plan, written lines for verification, removed
    decoration drawings)."""
    merged = para.merged
    new_text, formats = _normalize(new_text, formats)
    chars = _map_styles(para, new_text)
    if formats is not None and session is not None:
        from palimpsest.core.formatting import Deriver
        deriver = Deriver(session, merged)
        for c, fmt in zip(chars, formats):
            if fmt is not None and c.ch != "\n":
                c.style = deriver.derive(c.style, fmt)
    encoders = [TE._encoder_for(merged, c.style, c.ch) if c.ch != "\n" else None
                for c in chars]
    widths = [TE._natural_advance(merged, c.style, enc, c.ch) if c.ch != "\n" else 0.0
              for c, enc in zip(chars, encoders)]
    justify = para.align is Align.JUSTIFY
    if not justify:
        for i, c in enumerate(chars):
            if c.ch == " ":
                widths[i] += merged.styles[c.style].word_spacing
    index_of = {id(c): i for i, c in enumerate(chars)}
    new_lines = _wrap(para, chars, widths)

    plan = ParagraphPlan(old_lines=len(para.lines), new_lines=len(new_lines))
    fallbacks: dict[int, str] = {}
    outs: list[_Out] = []
    removed: list[tuple[float, float]] = []
    written: list[tuple[Line, str]] = []
    kept_lines = set()
    for k, nl in enumerate(new_lines):
        if k < len(para.lines):
            lo = para.offsets[k]
            hi = para.offsets[k + 1] if k + 1 < len(para.offsets) else len(merged.glyphs)
            if [c.source for c in nl.chars] == list(range(lo, hi)) and \
                    [c.ch for c in nl.chars] == [g.ch for g in merged.glyphs[lo:hi]] and \
                    [c.style for c in nl.chars] == [g.style for g in merged.glyphs[lo:hi]]:
                kept_lines.add(k)
    baselines = _baselines(para, new_lines)
    kept_lines = {k for k in kept_lines if abs(baselines[k] - para.baselines[k]) < 0.01}
    shapes = []
    for k, line in enumerate(para.lines):
        if k not in kept_lines:
            removed += line.all_origins
            shapes += [deco.shape for deco, _i0, _i1 in line.decorations]
    if not removed:
        return [], [], {}, plan, [], []

    for k, nl in enumerate(new_lines):
        if k in kept_lines:
            point = merged.point(para.starts[k], para.baselines[k])
            plan.starts.append((point.x, point.y))
        if k in kept_lines or not nl.chars:
            continue
        plan.rewritten += 1
        ids = [index_of[id(c)] for c in nl.chars]
        natural = sum(widths[i] for i in ids)
        if k < len(para.lines) and nl.first == (k == 0) and para.align in (
                Align.LEFT, Align.JUSTIFY):
            start = para.starts[k]
        elif para.align is Align.RIGHT:
            start = para.right - natural
        elif para.align is Align.CENTER:
            start = para.center - natural / 2
        else:
            start = para.left + (para.indent if nl.first else 0.0)
        extra = 0.0
        if justify and not nl.last:
            spaces = sum(1 for c in nl.chars if c.ch == " ")
            room = para.right - start
            if spaces and natural < room:
                extra = (room - natural) / spaces
        n = baselines[k]
        point = merged.point(start, n)
        plan.starts.append((point.x, point.y))
        t = start
        for c, i in zip(nl.chars, ids):
            enc = encoders[i]
            st = merged.styles[c.style]
            if enc is None:
                fallbacks[c.style] = fallbacks.get(c.style, "") + c.ch
            outs.append(_Out(c.ch, t, n + c.n_offset, c.style, enc, st.size, st.hscale))
            t += widths[i] + (extra if c.ch == " " else 0.0)
        check = Line(para.page, merged.point(start, n), merged.direction, [],
                     [merged.styles[c.style] for c in nl.chars], [])
        written.append((check, "".join(c.ch for c in nl.chars)))
    resolved = TE._resolve_fallbacks(merged, fallbacks, plan.substitutes)
    plan.notes = TE.style_notes(merged, outs)
    return outs, removed, resolved, plan, written, shapes


def _baselines(para: Paragraph, new_lines: list[_NewLine]) -> list[float]:
    """Where each new line goes: the old baselines, then one pitch apart. A line with
    text taller than the paragraph's moves down (with the lines after it) by as much as
    the taller letters don't fit in the space between the lines."""
    merged = para.merged
    styles = merged.styles
    normal = sorted(styles[g.style].size for g in merged.glyphs)[len(merged.glyphs) // 2]
    ascent = max(0.7, min(1.0, merged.ascent))
    slack = max(0.0, para.pitch - (ascent + max(0.2, merged.descent)) * normal)
    result: list[float] = []
    shift = 0.0
    for k, nl in enumerate(new_lines):
        size = max((styles[c.style].size for c in nl.chars), default=normal)
        if k == 0:
            result.append(para.baselines[0])
            continue
        shift += max(0.0, (size - normal) * ascent - slack)
        if k < len(para.baselines):
            result.append(para.baselines[k] + shift)
        else:
            gap = para.pitch + max(0.0, (size - normal) * ascent - slack)
            result.append(result[-1] + gap)
    return result


# ================================================================== editing

def plan_paragraph_edit(para: Paragraph, new_text: str, formats=None,
                        session: DocumentSession | None = None) -> ParagraphPlan:
    """What replacing the paragraph's text would do, without changing anything.

    ``formats``: one ``formatting.Format`` per character of ``new_text`` (None for line
    breaks), applied with ``session``."""
    try:
        return _layout(para, new_text, formats, session)[3]
    except FontError as exc:
        raise TextEditError(str(exc)) from exc


def replace_paragraph(session: DocumentSession, obj: PageObject,
                      new_text: str, formats=None) -> ParagraphPlan:
    """Replace the text of ``obj``'s paragraph and wrap it again, as one undo step.
    Raises TextEditError (nothing changed). ``formats``: as for plan_paragraph_edit."""
    para = read_paragraph(session, obj)
    if formats is None and _normal(new_text) == _normal(para.text):
        return ParagraphPlan(old_lines=len(para.lines), new_lines=len(para.lines))
    try:
        outs, removed, fallbacks, plan, written, shapes = _layout(para, new_text, formats,
                                                                  session)
        if not removed:
            return plan
        label = "Edit paragraph" if _normal(new_text) != _normal(para.text) \
            else "Format paragraph"
        with session.edit(label) as doc:
            page = doc[para.page]
            before = TE._remove(page, removed, shapes)
            TE._write(doc, page, para.merged, outs, fallbacks, before)
            _remember_width(doc, page, para, plan.starts)
            for check, expected in written:
                TE._verify(page, check, expected)
    except FontError as exc:
        raise TextEditError(str(exc)) from exc
    return plan


def _normal(text: str) -> str:
    return "\n".join(part.strip() for part in text.replace("\r", "").split("\n")).strip()


def paragraph_lines(session: DocumentSession, index: int, para: Paragraph,
                    plan: ParagraphPlan) -> list[PageObject]:
    """The text objects now on the page where the edited paragraph is (to select)."""
    first = para.merged
    d = first.direction
    normal = pymupdf.Point(-d.y, d.x)
    last = para.baselines[0] + para.pitch * (max(plan.new_lines, 1) - 1) + 0.5 * para.pitch
    found = []
    for obj in O.text_objects(session, index):
        box = pymupdf.Rect(obj.bbox)
        centre = (box.tl + box.br) / 2 - first.origin
        t = centre.x * d.x + centre.y * d.y
        n = centre.x * normal.x + centre.y * normal.y
        if para.baselines[0] - para.pitch <= n <= last and \
                min(para.starts) - 1 <= t <= para.right + para.pitch * 4:
            found.append(obj)
    return found


def cursor_index(para: Paragraph, point: pymupdf.Point) -> int:
    """Position in ``para.text`` nearest to ``point`` (unrotated page coordinates)."""
    line = para.merged
    d = line.direction
    normal = pymupdf.Point(-d.y, d.x)
    delta = point - line.origin
    t = delta.x * d.x + delta.y * d.y
    n = delta.x * normal.x + delta.y * normal.y
    k = min(range(len(para.baselines)), key=lambda i: abs(para.baselines[i] - n))
    lo = para.offsets[k]
    hi = para.offsets[k + 1] if k + 1 < len(para.offsets) else len(line.glyphs)
    glyph = hi
    for i in range(lo, hi):
        g = line.glyphs[i]
        if t < g.t + g.width / 2:
            glyph = i
            break
    if glyph >= hi:      # after the line's last glyph
        return para.sources.index(hi - 1) + 1
    return para.sources.index(glyph)
