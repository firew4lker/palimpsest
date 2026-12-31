"""Formatting selected text: bold, italic, font, size, colour, underline, strikethrough.

The editors describe each character with a :class:`Format`. Characters whose format
differs from their style get a new style (a variant of the old one, appended to the
line's styles), and the normal text writer rewrites them (see PLAN.md, Phase 8):

* **colour, size**: the style's fill colour and size;
* **bold / italic, font**: in order, the document's own font of that family and face
  (any font on the page), the installed one (``fonts.variant_font``), or the nearest
  of those with the missing bold/italic simulated: bold as fill + stroke (render mode
  2), italic as a slanted text matrix;
* **underline, strikethrough**: a bar drawn under or through the glyphs, which
  belongs to the line from then on (``objects.find_decorations``).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from palimpsest.core import fonts
from palimpsest.core import text_edit as TE
from palimpsest.core.fonts import FontError
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import Deco, Line, Style

UNDERLINE = (0.12, 0.055)     # centre below the baseline, thickness: in font sizes
STRIKE = (-0.27, 0.055)       # centre above the baseline (negative), thickness
BOLD_FLAG, ITALIC_FLAG = 16, 2   # MuPDF span flags


@dataclass(frozen=True)
class Format:
    """How a character looks, as the editors show and change it."""
    family: str
    bold: bool = False
    italic: bool = False
    size: float = 12.0          # points
    color: int = 0              # 0xRRGGBB
    underline: bool = False
    strike: bool = False


def describe(style: Style) -> Format:
    name = TE._original_name(style)
    look = fonts.style_of(name, style.flags)
    return Format(family=fonts.family_of(name),
                  bold=look.bold or style.render == 2,
                  italic=look.italic or style.slant > TE.SLANT_MIN,
                  size=round(style.size, 2), color=style.color,
                  underline=style.underline is not None, strike=style.strike is not None)


def line_formats(line: Line) -> list[Format]:
    """The format of each character of ``line.text``."""
    return [describe(line.styles[g.style]) for g in line.glyphs]


def paragraph_formats(para) -> list[Format]:
    """The format of each character of ``para.text`` (a joining space: as the
    character before it)."""
    glyphs, styles = para.merged.glyphs, para.merged.styles
    out: list[Format] = []
    for src in para.sources:
        if src is None:
            out.append(out[-1] if out else describe(styles[glyphs[0].style]))
        else:
            out.append(describe(styles[glyphs[src].style]))
    return out


def document_families(session: DocumentSession, index: int) -> list[str]:
    """Families of the fonts on page ``index`` (for the font list: these come first)."""
    names = []
    for _xref, _ext, ftype, base, *_rest in session.doc[index].get_fonts(full=True):
        if ftype == "Type3" or not base:
            continue
        family = fonts.family_of(fonts.clean_name(base))
        if family not in names:
            names.append(family)
    return sorted(names, key=str.lower)


NEW_TEXT_STANDARD = ["Helvetica", "Times", "Courier"]   # standard 14 families for text


def new_text_families(session: DocumentSession, index: int) -> list[str]:
    """Families of the fonts on page ``index`` that new text can be written in: complete
    fonts (not subsets, which lack most glyphs), not Type 3, not our own fallback
    fonts (subsets too). For the font list of new text: these come first, then the
    standard fonts (``NEW_TEXT_STANDARD``), then the installed ones."""
    doc = session.doc
    names = []
    for xref, _ext, ftype, base, *_rest in doc[index].get_fonts(full=True):
        if ftype == "Type3" or not base or fonts.is_subset(base):
            continue
        if doc.xref_get_key(xref, fonts.STAND_IN_KEY)[0] != "null":
            continue
        family = fonts.family_of(fonts.clean_name(base))
        if family not in names:
            names.append(family)
    return sorted(names, key=str.lower)


class Deriver:
    """Makes (once) the style variants for formatted characters of one line."""

    def __init__(self, session: DocumentSession, line: Line) -> None:
        self.session = session
        self.line = line
        self.cache: dict = line.__dict__.setdefault("_derived", {})
        self._faces = None

    def derive(self, base: int, fmt: Format) -> int:
        st = self.line.styles[base]
        current = describe(st)
        if fmt == current:
            return base
        key = (base, fmt)
        if key not in self.cache:
            self.cache[key] = len(self.line.styles)
            self.line.styles.append(self._variant(st, current, fmt))
        return self.cache[key]

    # ---------------------------------------------------------------- variant

    def _variant(self, st: Style, current: Format, fmt: Format) -> Style:
        changes: dict = {"note": ""}
        if fmt.color != current.color:
            changes["color"] = fmt.color
        size = st.size
        if abs(fmt.size - current.size) > 0.005:
            changes["size"] = size = max(0.5, fmt.size)
        for kind, (offset, thickness) in (("underline", UNDERLINE), ("strike", STRIKE)):
            want, have = getattr(fmt, kind), getattr(st, kind)
            if want and have is None:
                changes[kind] = Deco(round(offset * size, 4), round(thickness * size, 4),
                                     fmt.color)
            elif not want and have is not None:
                changes[kind] = None
            elif have is not None and have.color == st.color and fmt.color != st.color:
                changes[kind] = dataclasses.replace(have, color=fmt.color)
        if (fonts._key(fmt.family), fmt.bold, fmt.italic) != \
                (fonts._key(current.family), current.bold, current.italic):
            changes.update(self._face(st, fmt, size))
        return dataclasses.replace(st, **changes)

    def _face(self, st: Style, fmt: Format, size: float) -> dict:
        """Font changes for the family and face of ``fmt``."""
        family = fmt.family
        candidates = sorted({(b, i) for b in {False, fmt.bold} for i in {False, fmt.italic}},
                            key=lambda f: (-(f[0] + f[1]), not f[0]))
        for bold, italic in candidates:
            found = self._find(st, family, bold, italic)
            if found is None:
                continue
            fake_bold = fmt.bold and not bold
            fake_italic = fmt.italic and not italic
            notes = [found.pop("note", "")] if found.get("note") else []
            if fake_bold:
                notes.append("bold simulated")
            if fake_italic:
                notes.append("italic simulated")
            found["render"] = 2 if fake_bold else (st.render if st.render not in (0, 2)
                                                   else 0)
            found["stroke_width"] = (st.stroke_width if st.render == 2 and fake_bold
                                     else round(TE.STROKE_BOLD * size, 4)
                                     if fake_bold else 0.0)
            found["slant"] = (st.slant if st.slant > TE.SLANT_MIN else TE.SLANT_ITALIC) \
                if fake_italic else 0.0
            found["note"] = ", ".join(n for n in notes if n)
            found.setdefault("intended", "")
            return found
        # The family isn't available at all: the closest installed font.
        fb = fonts.fallback_font(_name(family, fmt.bold, fmt.italic),
                                 _flags(st.flags, fmt.bold, fmt.italic), "a")
        changes = self._installed(family, fmt.bold, fmt.italic, st)
        if fb is not None:
            changes["intended"] = fb.display
            changes["note"] = f"{family} isn't installed: {fb.display}"
        return changes

    def _find(self, st: Style, family: str, bold: bool, italic: bool) -> dict | None:
        """The style's own font, a font on the page, or an installed font of this
        family and face (as Style changes); None if there's none."""
        key = fonts._key(family)
        name = TE._original_name(st)
        look = fonts.style_of(name, st.flags)
        if st.encoder is not None and (fonts._key(fonts.family_of(name)), look.bold,
                                       look.italic) == (key, bold, italic):
            return {"font_name": st.font_name, "font_xref": st.font_xref,
                    "encoder": st.encoder, "flags": st.flags, "problem": ""}
        for face_key, b, i, xref, base in self._page_faces():
            if (face_key, b, i) != (key, bold, italic):
                continue
            try:
                enc = self.session.cached(("font", xref, ""), lambda xref=xref:
                                          fonts.font_encoder(self.session.doc, xref, ""))
            except FontError:
                continue
            if enc.substitute or enc.stand_in_for:
                continue
            return {"font_name": base, "font_xref": xref, "encoder": enc,
                    "flags": _flags(st.flags, bold, italic), "problem": ""}
        fb = fonts.variant_font(family, bold, italic)
        if fb is None:
            return None
        changes = self._installed(family, bold, italic, st)
        changes["intended"] = fb.display
        changes["note"] = f"{fb.display} (standard font)" if fb.base14 \
            else f"{fb.display} (installed)"
        return changes

    @staticmethod
    def _installed(family: str, bold: bool, italic: bool, st: Style) -> dict:
        """A style without an encoder: every character goes through font fallback, which
        finds the installed font for this name and face."""
        return {"font_name": _name(family, bold, italic), "font_xref": 0, "encoder": None,
                "flags": _flags(st.flags, bold, italic), "problem": ""}

    def _page_faces(self):
        if self._faces is None:
            page = self.session.doc[self.line.page]
            faces = []
            for xref, _ext, ftype, base, *_rest in page.get_fonts(full=True):
                if ftype == "Type3" or not base:
                    continue
                clean = fonts.clean_name(base)
                look = fonts.style_of(clean, 0)
                faces.append((fonts._key(fonts.family_of(clean)), look.bold, look.italic,
                              xref, clean))
            self._faces = faces
        return self._faces


def _name(family: str, bold: bool, italic: bool) -> str:
    face = ("Bold" if bold else "") + ("Italic" if italic else "")
    return family + (f"-{face}" if face else "")


def _flags(flags: int, bold: bool, italic: bool) -> int:
    flags &= ~(BOLD_FLAG | ITALIC_FLAG)
    return flags | (BOLD_FLAG if bold else 0) | (ITALIC_FLAG if italic else 0)
