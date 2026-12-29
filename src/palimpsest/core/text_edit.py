"""In-place text editing: replace the text of one line, keeping everything else.

How an edit works (see PLAN.md §4.5):

1. Compare old and new text. The unchanged start of the line is left untouched; from
   the first changed character to the end of the line, the glyphs are removed with the
   content filter (by origin, so overlapping text, images and shapes survive).
2. The new characters and the unchanged rest of the line are written back:
   - in the font the line already uses when it can draw them (pixel-identical, and the
     rest of the line keeps its exact glyph positions, shifted by the change in width);
   - otherwise in a fallback font (`fonts.fallback_font`), for those characters only.
   Size, colour, opacity, direction, character spacing and horizontal scaling are taken
   from the original glyphs.
3. The new text goes into the content stream where the old glyphs were (after the text
   block holding the preceding glyph), so reading order and stacking order are kept.
4. Optionally, a line that got longer is shrunk or condensed back to its old width.

Everything happens inside one ``session.edit``: one undo step, rolled back on error.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from enum import Enum

import pymupdf

from palimpsest.core import content_stream as cs
from palimpsest.core import objects as O
from palimpsest.core import fonts
from palimpsest.core.content_filter import PointSet, filter_page, pdf_to_page
from palimpsest.core.fonts import FontEncoder, FontError
from palimpsest.core.objects import Kind, PageObject
from palimpsest.core.session import DocumentSession

logging.getLogger("fontTools").setLevel(logging.ERROR)  # subsetting chatter

MIN_FIT = 0.5          # never shrink/condense below half
SIZE_MATCH = 0.03      # glyph-box size within 3% of the span size: use the span size


class TextEditError(Exception):
    """The text can't be edited (nothing was changed)."""


class Fit(Enum):
    KEEP = "keep"          # longer text runs past the old end of the line
    SHRINK = "shrink"      # reduce the font size of the changed part to fit
    CONDENSE = "condense"  # squeeze the changed part horizontally to fit


# ================================================================== line model

@dataclass
class Style:
    """One span of the original line."""
    font_name: str
    font_xref: int
    flags: int
    size: float            # vertical font size
    color: int
    alpha: int
    hscale: float = 1.0    # horizontal scaling (Tz / 100)
    spacing: float = 0.0   # extra space after each glyph (Tc), in points
    word_spacing: float = 0.0  # extra space after a space (Tw), in points
    encoder: FontEncoder | None = None
    problem: str = ""      # why this font can't be written with


@dataclass
class Glyph:
    ch: str
    t: float               # distance along the line from its first glyph's origin
    n: float               # offset across the line (superscripts)
    style: int             # index into Line.styles
    width: float           # advance as drawn, in points
    origin: tuple[float, float]


@dataclass
class Line:
    page: int
    origin: pymupdf.Point  # first glyph origin, unrotated page coordinates
    direction: pymupdf.Point  # unit vector along the baseline (PyMuPDF coordinates)
    glyphs: list[Glyph]
    styles: list[Style]
    all_origins: list[tuple[float, float]]   # every character, whitespace too
    ascent: float = 0.9    # of the first span, as a fraction of the font size
    descent: float = 0.25  # positive, below the baseline

    @property
    def text(self) -> str:
        return "".join(g.ch for g in self.glyphs)

    def end(self) -> float:
        last = self.glyphs[-1]
        return last.t + last.width

    def point(self, t: float, n: float) -> pymupdf.Point:
        d = self.direction
        return self.origin + d * t + pymupdf.Point(-d.y, d.x) * n


@dataclass
class Plan:
    """What an edit would do; shown to the user while typing."""
    substitutes: list[str] = field(default_factory=list)  # fallback font names used
    overflow: float = 0.0          # points past the old end of the line (KEEP)
    fit_factor: float = 1.0        # applied with SHRINK / CONDENSE

    @property
    def substituted(self) -> bool:
        return bool(self.substitutes)


# ===================================================================== reading

def read_line(session: DocumentSession, obj: PageObject, raw: dict | None = None) -> Line:
    """The line behind a TEXT object, with per-glyph styles. Raises TextEditError.

    ``raw``: the page's ``objects.raw_text``, when reading several lines of a page."""
    if obj.kind is not Kind.TEXT:
        raise TextEditError("Only text can be edited.")
    page = session.doc[obj.page]
    raw_line = _find_raw_line(page, obj, raw)
    if raw_line.get("wmode", 0):
        raise TextEditError("Vertical text can't be edited.")

    fonts_on_page = page.get_fonts(full=True)
    styles: list[Style] = []
    chars: list[tuple[dict, int]] = []
    for span in raw_line["spans"]:
        index = len(styles)
        styles.append(_style(session, page, span, fonts_on_page))
        chars += [(c, index) for c in span["chars"]]
    all_origins = [tuple(c["origin"]) for c, _ in chars]
    while chars and chars[0][0]["c"].isspace():
        chars.pop(0)
    while chars and chars[-1][0]["c"].isspace():
        chars.pop()
    if not chars:
        raise TextEditError("This line has no text.")
    if any(c["c"] == "�" for c, _ in chars):
        raise TextEditError("This text uses a font without a usable character map, so "
                            "its characters are unknown.")

    cos, sin = raw_line["dir"]
    direction = pymupdf.Point(cos, sin)
    origin = pymupdf.Point(chars[0][0]["origin"])
    normal = pymupdf.Point(-sin, cos)
    glyphs = []
    for c, style in chars:
        delta = pymupdf.Point(c["origin"]) - origin
        t = delta.x * direction.x + delta.y * direction.y
        n = delta.x * normal.x + delta.y * normal.y
        box = pymupdf.Rect(c["bbox"])
        glyphs.append(Glyph(c["c"], t, n, style, 0.0, tuple(c["origin"])))
        glyphs[-1].width = _box_advance(box, direction)
    first = raw_line["spans"][chars[0][1]]
    line = Line(obj.page, origin, direction, glyphs, styles, all_origins,
                ascent=first.get("ascender", 0.9), descent=-first.get("descender", -0.25))
    _measure(line, raw_line)
    return line


def cursor_index(line: Line, point: pymupdf.Point) -> int:
    """Character position nearest to ``point`` (unrotated page coordinates)."""
    delta = point - line.origin
    t = delta.x * line.direction.x + delta.y * line.direction.y
    for i, g in enumerate(line.glyphs):
        if t < g.t + g.width / 2:
            return i
    return len(line.glyphs)


def _find_raw_line(page: pymupdf.Page, obj: PageObject, raw: dict | None = None) -> dict:
    """The rawdict line for ``obj`` (same enumeration as objects._list_text)."""
    index = 0
    for block in (raw or O.raw_text(page))["blocks"]:
        for line in block.get("lines", []):
            chars = [c for span in line["spans"] for c in span["chars"]]
            if not any(not c["c"].isspace() for c in chars):
                continue
            if index == obj.index:
                if not _close(tuple(line["bbox"]), obj.bbox):
                    break
                return line
            index += 1
    raise TextEditError("The text has changed; select it again.")


def _close(a, b, tol=0.5) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _box_advance(box: pymupdf.Rect, d: pymupdf.Point) -> float:
    return abs(box.width * d.x) + abs(box.height * d.y)


def _style(session: DocumentSession, page: pymupdf.Page, span: dict, fonts_on_page) -> Style:
    name = span["font"]
    style = Style(font_name=name, font_xref=0, flags=span["flags"], size=span["size"],
                  color=span.get("color", 0), alpha=span.get("alpha", 255))
    seen = "".join(c["c"] for c in span["chars"])
    # Exact names first, then prefixes (MuPDF may use the font file's internal
    # name), then any font that can encode the text (edits are verified anyway).
    tiers = [[f for f in fonts_on_page if _name_match(fonts.clean_name(f[3]), name) == rank]
             for rank in (2, 1)]
    candidates = tiers[0] + tiers[1]
    if not candidates and name.startswith("Type3"):
        style.problem = "This text uses a Type3 (drawn) font, which can't be edited."
        return style
    if not candidates:
        candidates = [f for f in fonts_on_page if f[2] != "Type3"]
        style.problem = f"Font “{name}” was not found on the page."
        return style
    problems = []
    for xref, _ext, ftype, *_rest in candidates:
        if ftype == "Type3":
            problems.append("This text uses a Type3 (drawn) font, which can't be edited.")
            continue
        try:
            enc = session.cached(("font", xref, seen),
                                 lambda: fonts.font_encoder(session.doc, xref, seen))
        except FontError as exc:
            problems.append(f"This text {exc}, which can't be edited.")
            continue
        if all(ch in enc.to_code or ch.isspace() for ch in seen):
            style.font_xref, style.encoder = xref, enc
            return style
        problems.append(f"The font “{name}” doesn't say which characters its glyphs are, "
                        "so this text can't be edited safely.")
    style.problem = problems[0]
    return style


def _name_match(base: str, span_font: str) -> int:
    """2: same name, 1: one is a prefix of the other, 0: different."""
    norm = lambda s: "".join(ch for ch in s.lower() if ch.isalnum())  # noqa: E731
    a, b = norm(base), norm(span_font)
    if not a or not b:
        return 0
    if a == b:
        return 2
    return 1 if a.startswith(b) or b.startswith(a) else 0


def _measure(line: Line, raw_line: dict) -> None:
    """Size, horizontal scale and spacing of each span from its glyph positions."""
    spans = raw_line["spans"]
    for index, style in enumerate(line.styles):
        span = spans[index]
        glyphs = [g for g in line.glyphs if g.style == index]
        # Vertical size from glyph box heights (differs from MuPDF's size under Tz).
        height = span.get("ascender", 1) - span.get("descender", 0)
        axis_aligned = min(abs(line.direction.x), abs(line.direction.y)) < 1e-3
        if height > 0 and axis_aligned:  # boxes of diagonal glyphs don't show their size
            sizes = sorted(_box_height(pymupdf.Rect(c["bbox"]), line.direction) / height
                           for c in span["chars"] if not c["c"].isspace())
            if sizes:
                measured = sizes[len(sizes) // 2]
                if abs(measured - style.size) > SIZE_MATCH * style.size:
                    style.size = measured
        enc = style.encoder
        if enc is None or len(glyphs) < 2:
            continue
        pairs = []
        spaces = []
        for a, b in zip(glyphs, glyphs[1:]):
            adv = enc.advance(a.ch)
            if adv is None or (adv <= 0 and not a.ch.isspace()) or not enc.can_draw(a.ch) \
                    and a.ch != " ":
                continue  # not drawn with this font (e.g. a same-named stand-in)
            gap = b.t - a.t
            (spaces if a.ch == " " else pairs).append((adv * style.size, gap))
        if len(pairs) >= 3:
            r, c = _fit_line(pairs)
        else:
            r, c = 1.0, 0.0
        if not 0.3 <= r <= 3:
            r = 1.0
        if abs(r - 1) < 0.015:
            r = 1.0
        # Kerning makes outliers: take the typical extra space, not the mean.
        c = _median([g - r * a for a, g in pairs]) if pairs else 0.0
        if abs(c) < 0.01:
            c = 0.0
        style.hscale, style.spacing = r, c
        if spaces:
            extra = _median([g - (r * a + c) for a, g in spaces])
            style.word_spacing = extra if abs(extra) >= 0.01 else 0.0
        # Advances as drawn, from the font where possible.
        for g in glyphs:
            adv = enc.advance(g.ch)
            if adv is not None and (enc.can_draw(g.ch) or g.ch == " "):
                g.width = r * adv * style.size + c + (style.word_spacing if g.ch == " " else 0)


def _box_height(box: pymupdf.Rect, d: pymupdf.Point) -> float:
    return abs(box.height * d.x) + abs(box.width * d.y)


def _median(values: list[float]) -> float:
    values = sorted(values)
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _fit_line(pairs: list[tuple[float, float]]) -> tuple[float, float]:
    n = len(pairs)
    mx = sum(a for a, _ in pairs) / n
    my = sum(g for _, g in pairs) / n
    var = sum((a - mx) ** 2 for a, _ in pairs)
    if var < 1e-9:
        return 1.0, my - mx
    r = sum((a - mx) * (g - my) for a, g in pairs) / var
    c = my - r * mx
    residuals = [abs(g - (r * a + c)) for a, g in pairs]
    limit = max(3 * _median(residuals), 0.05)
    kept = [pair for pair, res in zip(pairs, residuals) if res <= limit]
    if 3 <= len(kept) < len(pairs):
        return _fit_line(kept)
    return r, c


# ================================================================ edit checks

def check_editable(session: DocumentSession, obj: PageObject) -> str | None:
    """Why ``obj`` can't be edited, or None if it can."""
    try:
        line = read_line(session, obj)
    except TextEditError as exc:
        return str(exc)
    for style in {g.style for g in line.glyphs}:
        if line.styles[style].problem:
            return line.styles[style].problem
    return None


# ==================================================================== editing

@dataclass
class _Out:
    """A glyph to write."""
    ch: str
    t: float
    n: float
    style: int
    encoder: FontEncoder | None   # None: fallback, resolved when writing
    size: float
    hscale: float


def plan_edit(session: DocumentSession, obj: PageObject, new_text: str,
              fit: Fit = Fit.KEEP) -> Plan:
    """What replacing the text would do (fonts, overflow), without changing anything."""
    line = read_line(session, obj)
    _refuse_problems(line)
    _out, plan, _fallbacks, _removed = _layout(line, new_text, fit)
    return plan


def _refuse_problems(line: Line) -> None:
    for index in sorted({g.style for g in line.glyphs}):
        if line.styles[index].problem:
            raise TextEditError(line.styles[index].problem)


def replace_text(session: DocumentSession, obj: PageObject, new_text: str,
                 fit: Fit = Fit.KEEP) -> Plan:
    """Replace the line's text as one undo step. Raises TextEditError."""
    new_text = new_text.strip()
    line = read_line(session, obj)
    _refuse_problems(line)
    if new_text == line.text:
        return Plan()
    if not new_text and not line.text:
        return Plan()
    try:
        with session.edit("Edit text") as doc:
            page = doc[obj.page]
            out, plan, fallbacks, removed = _layout(line, new_text, fit)
            before = _remove(page, removed)
            _write(doc, page, line, out, fallbacks, before)
            _verify(page, line, new_text)
    except FontError as exc:
        raise TextEditError(str(exc)) from exc
    return plan


def _layout(line: Line, new_text: str, fit: Fit, keep_start: bool = True):
    """Glyphs to write for ``new_text``.

    With ``keep_start`` the unchanged start of the line stays in the page as it is;
    otherwise it is rewritten too (at its exact positions), so that a fit can
    rescale the whole line evenly.
    """
    old = line.text
    new = new_text.strip()
    p = 0
    while p < min(len(old), len(new)) and old[p] == new[p]:
        p += 1
    kept = p          # glyphs left in the page
    if not keep_start:
        kept = 0
    s = 0
    while s < min(len(old), len(new)) - p and old[-1 - s] == new[-1 - s]:
        s += 1
    old_mid_end = len(old) - s
    new_mid = new[p:len(new) - s]

    glyphs = line.glyphs
    if p < len(glyphs):
        t0, n0 = glyphs[p].t, glyphs[p].n
    else:
        t0, n0 = line.end(), glyphs[-1].n
    style_index = (glyphs[p].style if p < old_mid_end else
                   glyphs[p - 1].style if p > 0 else glyphs[0].style)
    style = line.styles[style_index]

    plan = Plan()
    fallbacks: dict[int, str] = {}   # style -> characters needing a fallback font
    out: list[_Out] = []
    for g in glyphs[kept:p]:  # the unchanged start, when rewritten
        st = line.styles[g.style]
        enc = st.encoder if st.encoder is not None and (
            st.encoder.can_draw(g.ch) or g.ch == " ") else None
        if enc is None:
            fallbacks[g.style] = fallbacks.get(g.style, "") + g.ch
        out.append(_Out(g.ch, g.t, g.n, g.style, enc, st.size, st.hscale))
    family = _family(style)
    relatives = [st.encoder for st in line.styles
                 if st.encoder is not None and st is not style and _family(st) == family]
    relatives.sort(key=lambda e: e.substitute)   # originals first
    own_is_stand_in = style.encoder is not None and style.encoder.substitute
    t = t0
    for ch in new_mid:
        enc = style.encoder
        if own_is_stand_in:
            enc = next((r for r in relatives if not r.substitute and r.can_draw(ch)), enc)
        if enc is None or not enc.can_draw(ch):
            enc = next((r for r in relatives if r.can_draw(ch)), enc)
        drawable = enc is not None and (enc.can_draw(ch) or ch == " ")
        if not drawable:
            fallbacks[style_index] = fallbacks.get(style_index, "") + ch
        adv = enc.advance(ch) if drawable else None
        if adv is None:
            adv = _fallback_advance(style, ch)
        width = style.hscale * adv * style.size + style.spacing
        if ch == " ":
            width += style.word_spacing
        out.append(_Out(ch, t, n0, style_index, enc if drawable else None, style.size,
                        style.hscale))
        t += width
    old_mid_width = (glyphs[old_mid_end].t if old_mid_end < len(glyphs) else line.end()) - t0
    delta = (t - t0) - old_mid_width
    for g in glyphs[old_mid_end:]:
        st = line.styles[g.style]
        enc = st.encoder
        if enc is None or not enc.can_draw(g.ch) and g.ch != " ":
            if st.problem and enc is None:
                raise FontError(st.problem)
            fallbacks[g.style] = fallbacks.get(g.style, "") + g.ch
            enc = None
        out.append(_Out(g.ch, g.t + delta, g.n, g.style, enc, st.size, st.hscale))

    old_end = line.end()
    new_end = old_end + delta
    if delta > 0.5 and fit is not Fit.KEEP and keep_start and kept > 0:
        return _layout(line, new_text, fit, keep_start=False)
    if delta > 0.5:
        if fit is Fit.KEEP:
            plan.overflow = delta
        else:
            t0 = glyphs[0].t if not keep_start else t0
            factor = max(MIN_FIT, (old_end - t0) / (new_end - t0))
            plan.fit_factor = factor
            for o in out:
                o.t = t0 + (o.t - t0) * factor
                if fit is Fit.SHRINK:
                    o.size *= factor
                else:
                    o.hscale *= factor
            if factor == MIN_FIT:
                plan.overflow = t0 + (new_end - t0) * factor - old_end

    resolved = _resolve_fallbacks(line, fallbacks, plan.substitutes)
    removed = line.all_origins[_origin_index(line, kept):]
    return out, plan, resolved, removed


def _resolve_fallbacks(line: Line, fallbacks: dict[int, str],
                       substitutes: list[str]) -> dict[int, dict[str, fonts.Fallback]]:
    """The fallback font for each character, per style; names used go to substitutes."""
    resolved: dict[int, dict[str, fonts.Fallback]] = {}
    for index, chars in fallbacks.items():
        st = line.styles[index]
        choice = fonts.fallback_fonts(_original_name(st), st.flags, chars)
        missing = "".join(ch for ch, fb in choice.items() if fb is None)
        if missing:
            raise TextEditError(f"No installed font can draw “{missing}”.")
        resolved[index] = choice
        for fb in choice.values():
            if fb.display not in substitutes:
                substitutes.append(fb.display)
    return resolved


def _encoder_for(line: Line, style_index: int, ch: str) -> FontEncoder | None:
    """The font of the line that draws ``ch`` in this style (its own, or one of the
    same family and weight), or None if a fallback font is needed."""
    style = line.styles[style_index]
    family = _family(style)
    relatives = [st.encoder for st in line.styles
                 if st.encoder is not None and st is not style and _family(st) == family]
    relatives.sort(key=lambda e: e.substitute)   # originals first
    enc = style.encoder
    if enc is not None and enc.substitute:
        enc = next((r for r in relatives if not r.substitute and r.can_draw(ch)), enc)
    if enc is None or not enc.can_draw(ch):
        enc = next((r for r in relatives if r.can_draw(ch)), enc)
    if enc is not None and (enc.can_draw(ch) or ch == " "):
        return enc
    return None


def _natural_advance(line: Line, style_index: int, enc: FontEncoder | None,
                     ch: str) -> float:
    """Advance of ``ch`` in the style, with its character spacing (no word spacing)."""
    style = line.styles[style_index]
    adv = enc.advance(ch) if enc is not None else None
    if adv is None:
        adv = _fallback_advance(style, ch)
    return style.hscale * adv * style.size + style.spacing


def _family(style: Style) -> tuple[str, bool, bool]:
    """Family and weight/slant: fonts that may stand in for each other's glyphs."""
    name = _original_name(style)
    look = fonts.style_of(name, 0)
    return fonts._key(fonts.family_of(name)), look.bold, look.italic


def _original_name(style: Style) -> str:
    """The font a style really stands for (looking through our stand-ins)."""
    if style.encoder is not None and style.encoder.stand_in_for:
        return style.encoder.stand_in_for
    return style.font_name


def _origin_index(line: Line, p: int) -> int:
    """Index into all_origins of trimmed glyph ``p`` (end of line if p is past it)."""
    if p >= len(line.glyphs):
        return len(line.all_origins)
    target = line.glyphs[p].origin
    for i, origin in enumerate(line.all_origins):
        if origin == target:
            return i
    return len(line.all_origins)


def _fallback_advance(style: Style, ch: str) -> float:
    fb = fonts.fallback_font(style.font_name, style.flags, ch)
    if fb is not None:
        if fb.base14:
            return fonts.base14_font(fb.base14).glyph_advance(ord(ch))
        font = fonts._font_file(fb.path, fb.index)
        if font is not None:
            return font.glyph_advance(ord(ch))
    return 0.5


def _verify(page: pymupdf.Page, line: Line, expected: str) -> None:
    """The page must now show ``expected`` on the line's baseline; else roll back.

    Catches fonts whose encoding we read differently from MuPDF, which would
    otherwise draw the wrong glyphs. Compares visible characters only (MuPDF
    infers spaces from gaps).
    """
    d = line.direction
    size = max(st.size for st in line.styles)
    chars = []
    per_line = []      # the same, per extracted line (tells overlapping text apart)
    for block in O.raw_text(page)["blocks"]:
        for raw in block.get("lines", []):
            own = []
            for span in raw["spans"]:
                for c in span["chars"]:
                    delta = pymupdf.Point(c["origin"]) - line.origin
                    t = delta.x * d.x + delta.y * d.y
                    n = -delta.x * d.y + delta.y * d.x
                    if abs(n) < 0.3 * size and t > -0.5 * size:
                        own.append((t, c["c"]))
            chars += own
            per_line.append(own)

    def visible(items) -> str:
        return "".join(ch for _t, ch in sorted(items) if not ch.isspace())

    wanted = "".join(ch for ch in expected if not ch.isspace())
    if wanted not in visible(chars) and not any(wanted in visible(own)
                                                 for own in per_line):
        raise TextEditError("The edited text could not be reproduced faithfully in "
                            "this font, so nothing was changed.")


def _remove(page: pymupdf.Page, origins: list[tuple[float, float]]) -> int | None:
    """Remove glyphs at ``origins``; returns how many glyphs come before them in the
    content (to put the new text in the same place), or None if unknown."""
    if not origins:
        return None
    targets = PointSet(origins)
    seen = 0
    first: list[int] = []

    def glyph(origin: pymupdf.Point) -> bool:
        nonlocal seen
        hit = (origin.x, origin.y) in targets
        if hit and not first:
            first.append(seen)
        seen += 1
        return hit

    result = filter_page(page, glyph=glyph)
    visible = sum(1 for o in origins)  # whitespace may be implied by MuPDF, not drawn
    if result.glyphs == 0 and visible:
        raise TextEditError("The text could not be located in the page content, so "
                            "nothing was changed.")
    return first[0] if first else None


def _write(doc: pymupdf.Document, page: pymupdf.Page, line: Line, out: list[_Out],
           fallbacks: dict[int, dict[str, fonts.Fallback]], before: int | None) -> None:
    if not out:
        return
    # Add each fallback font once, with the characters it will draw.
    needed: dict[fonts.Fallback, str] = {}
    originals: dict[fonts.Fallback, str] = {}
    for index, choice in fallbacks.items():
        for ch, fb in choice.items():
            needed[fb] = needed.get(fb, "") + ch
            originals.setdefault(fb, _original_name(line.styles[index]))
    added = {fb: fonts.add_fallback(doc, page, fb, chars, originals[fb])
             for fb, chars in needed.items()}
    for o in out:
        if o.encoder is None:
            choice = fallbacks.get(o.style, {})
            fb = choice.get(o.ch) or next(iter(choice.values()), None)
            if fb is None:  # a space in a font without one: position only
                o.encoder = next(iter(added.values()), None) or _space_less(line, o)
            else:
                o.encoder = added[fb]

    # Use the page's own name for a font when it has one; otherwise add one.
    names: dict[int, str] = {xref: name for xref, _e, _t, _b, name, _enc, referencer
                             in page.get_fonts(full=True) if referencer == 0}
    for o in out:
        if o.encoder.xref not in names:
            names[o.encoder.xref] = _add_resource(doc, page, "Font", f"FEd{o.encoder.xref}",
                                                  o.encoder.xref)
    content = _content(doc, page, line, out, names)

    ops = cs.page_ops(page)
    where = cs.text_insertion_point(doc, page, ops, before) if before is not None else None
    if where is None:
        where = cs.InsertionPoint(len(ops), _end_ctm(ops))
    prefix = b""
    if not _is_identity(where.ctm):
        inv = ~where.ctm
        prefix = (" ".join(_num(v) for v in tuple(inv)) + " cm\n").encode()
    data = b"q\n" + prefix + content + b"Q\n"
    if where.reopen is not None:
        # Inside a text object: close it, draw, reopen it at the same line position.
        tlm = " ".join(_num(v) for v in tuple(where.reopen))
        data = b"ET\n" + data + f"BT\n{tlm} Tm\n".encode()
    block = cs.parse(data)
    cs.set_page_ops(page, ops[:where.index] + block + ops[where.index:])


def _content(doc: pymupdf.Document, page: pymupdf.Page, line: Line, out: list[_Out],
             names: dict[int, str]) -> bytes:
    to_pdf = ~pdf_to_page(page)
    d = line.direction
    a = (line.origin + d) * to_pdf
    b = line.origin * to_pdf
    ux, uy = a.x - b.x, a.y - b.y
    norm = math.hypot(ux, uy) or 1.0
    ux, uy = ux / norm, uy / norm
    vx, vy = -uy, ux       # PDF space: y up, so "up" is +90°

    # Group consecutive glyphs that share font, size, scale, colour and opacity.
    runs: list[list[_Out]] = []
    for o in out:
        st = line.styles[o.style]
        key = (o.encoder.xref, round(o.size, 4), round(o.hscale, 4), st.color, st.alpha,
               round(st.spacing, 4), round(st.word_spacing, 4), round(o.n, 2))
        if runs and runs[-1][0]._key == key:  # type: ignore[attr-defined]
            runs[-1].append(o)
        else:
            runs.append([o])
        o._key = key  # type: ignore[attr-defined]

    parts: list[str] = []
    for run in runs:
        first = run[0]
        st = line.styles[first.style]
        drawn = [o for o in run if o.encoder.code(o.ch) is not None]
        if not drawn:
            continue
        r, g, bl = (st.color >> 16) & 255, (st.color >> 8) & 255, st.color & 255
        parts.append("q")
        if st.alpha < 255:
            gs = _alpha_state(doc, page, st.alpha)
            parts.append(f"/{gs} gs")
        origin = line.point(drawn[0].t, drawn[0].n) * to_pdf
        parts.append("BT")
        parts.append(f"/{names[first.encoder.xref]} {_num(first.size)} Tf")
        parts.append(f"{_num(first.hscale * 100)} Tz")
        # Spacing as text state, so text extraction sees words, not spaced letters.
        tc = st.spacing / st.hscale
        simple_space = first.encoder.code_length == 1
        tw = st.word_spacing / st.hscale if simple_space else 0.0
        parts.append(f"{_num(tc)} Tc {_num(tw)} Tw")
        parts.append(f"{_num(r / 255)} {_num(g / 255)} {_num(bl / 255)} rg")
        parts.append(f"{_num(ux)} {_num(uy)} {_num(vx)} {_num(vy)} "
                     f"{_num(origin.x)} {_num(origin.y)} Tm")
        items: list[str] = []
        for i, o in enumerate(drawn):
            items.append("<" + o.encoder.code(o.ch).hex() + ">")
            if i + 1 < len(drawn):
                natural = ((o.encoder.advance(o.ch) or 0) * o.size + tc
                           + (tw if o.encoder.code(o.ch) == b" " else 0)) * o.hscale
                gap = drawn[i + 1].t - o.t
                adjust = (natural - gap) * 1000 / (o.size * o.hscale)
                if abs(adjust) > 0.01:
                    items.append(_num(adjust))
        parts.append("[" + " ".join(items) + "] TJ")
        parts.append("ET")
        parts.append("Q")
    return ("\n".join(parts) + "\n").encode("latin-1")


def _space_less(line: Line, o: _Out) -> FontEncoder:
    """Any encoder of the line, for a space we only need to skip over."""
    return next(st.encoder for st in line.styles if st.encoder is not None)


def _alpha_state(doc: pymupdf.Document, page: pymupdf.Page, alpha: int) -> str:
    xref = doc.get_new_xref()
    doc.update_object(xref, f"<</Type/ExtGState/ca {_num(alpha / 255)}>>")
    return _add_resource(doc, page, "ExtGState", f"GSEd{xref}", xref)


def _add_resource(doc: pymupdf.Document, page: pymupdf.Page, category: str, name: str,
                  xref: int) -> str:
    """Add ``/Resources/<category>/<name> xref 0 R`` to the page, wherever its
    resources live (inline, a separate object, or inherited from a parent)."""
    kind, value = doc.xref_get_key(page.xref, "Resources")
    if kind == "null":
        inherited = _inherited_resources(doc, page.xref)
        doc.xref_set_key(page.xref, "Resources", inherited or "<<>>")
        kind, value = doc.xref_get_key(page.xref, "Resources")
    owner, prefix = (int(value.split()[0]), "") if kind == "xref" else (page.xref, "Resources/")
    kind, value = doc.xref_get_key(owner, prefix + category)
    if kind == "xref":
        owner, key = int(value.split()[0]), name
    else:
        if kind == "null":
            doc.xref_set_key(owner, prefix + category, "<<>>")
        key = f"{prefix}{category}/{name}"
    doc.xref_set_key(owner, key, f"{xref} 0 R")
    return name


def _inherited_resources(doc: pymupdf.Document, xref: int) -> str | None:
    node = xref
    for _ in range(64):
        kind, parent = doc.xref_get_key(node, "Parent")
        if kind != "xref":
            return None
        node = int(parent.split()[0])
        kind, value = doc.xref_get_key(node, "Resources")
        if kind == "xref":
            return value
        if kind == "dict":
            return value
    return None


def _end_ctm(ops) -> pymupdf.Matrix:
    ctm = pymupdf.Matrix(pymupdf.Identity)
    stack = []
    for item in ops:
        op = cs.operator(item)
        if op == "q":
            stack.append(ctm)
        elif op == "Q" and stack:
            ctm = stack.pop()
        elif op == "cm" and len(item.operands) == 6:
            ctm = pymupdf.Matrix(*(float(v) for v in item.operands)) * ctm
    return ctm


def _is_identity(m: pymupdf.Matrix) -> bool:
    return all(abs(a - b) < 1e-9 for a, b in zip(tuple(m), (1, 0, 0, 1, 0, 0)))


def _num(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"
