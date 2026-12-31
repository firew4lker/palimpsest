"""Fonts for text editing: encode text in a page's existing font, or find a fallback.

The best replacement for edited text is the font the text already uses: drawing new
characters with the same font resource is pixel-identical and adds nothing to the file.
``font_encoder`` works out how to write characters in an existing PDF font (its encoding,
ToUnicode map and glyph widths) and which characters it can actually draw (a subset
font only contains the glyphs the original text needed).

When the font can't draw some character, ``fallback_font`` picks a replacement: one of
the standard 14 PDF fonts (nothing to embed) when it covers the text and resembles the
original, otherwise the closest installed font found through fontconfig (on Windows,
``windows_fonts``), embedded as a small subset containing just the characters needed.
"""

from __future__ import annotations

import functools
import io
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field

import pymupdf

# PyMuPDF codes of the standard 14 fonts.
BASE14 = {
    "Helvetica": "helv", "Helvetica-Bold": "hebo", "Helvetica-Oblique": "heit",
    "Helvetica-BoldOblique": "hebi", "Times-Roman": "tiro", "Times-Bold": "tibo",
    "Times-Italic": "tiit", "Times-BoldItalic": "tibi", "Courier": "cour",
    "Courier-Bold": "cobo", "Courier-Oblique": "coit", "Courier-BoldOblique": "cobi",
    "Symbol": "symb", "ZapfDingbats": "zadb",
}
_BASE14_FAMILIES = {
    "sans": ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique"),
    "serif": ("Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"),
    "mono": ("Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique"),
}
_BASE14_NAMES = {"helvetica", "times", "courier", "timesroman"}
# Families that the standard fonts reproduce closely (same metrics).
_FAMILY_ALIASES = {
    "helvetica": "sans", "arial": "sans", "arimo": "sans", "liberationsans": "sans",
    "nimbussans": "sans", "times": "serif", "timesnewroman": "serif", "tinos": "serif",
    "liberationserif": "serif", "nimbusroman": "serif", "courier": "mono",
    "couriernew": "mono", "cousine": "mono", "liberationmono": "mono", "nimbusmono": "mono",
}
_LIGATURES = {"ff": "ﬀ", "fi": "ﬁ", "fl": "ﬂ", "ffi": "ﬃ", "ffl": "ﬄ"}
FALLBACK_CANDIDATES = 12   # fontconfig matches tried for character coverage
# Private key on fonts this editor adds: the name of the font they stand in for, so
# later edits can prefer the original again.
STAND_IN_KEY = "PDFEditorStandInFor"   # (from the app's first name; kept so files
                                       # edited before the rename still work)


class FontError(Exception):
    """Text in this font can't be edited."""


@dataclass
class FontEncoder:
    """How to write characters in one PDF font."""
    xref: int
    name: str                   # BaseFont without subset prefix
    code_length: int            # bytes per character code (1 simple, 2 Identity-H)
    to_code: dict[str, bytes]   # character -> code
    widths: dict[bytes, float]  # code -> advance in 1/1000 text-space units
    default_width: float = 0.0
    available: set[str] | None = None   # None: every character in to_code can be drawn
    embedded: bool = False
    substitute: bool = False    # a fallback font we added, not the original
    stand_in_for: str = ""      # for fonts we added: the font they stand in for

    def can_draw(self, ch: str) -> bool:
        code = self.to_code.get(ch)
        if code is None:
            return False
        if self.widths.get(code, self.default_width) <= 0 and not ch.isspace() \
                and unicodedata.category(ch) != "Mn":
            return False  # an unused code: producers give those zero width
        return self.available is None or ch in self.available or ch.isspace()

    def covers(self, text: str) -> bool:
        return all(self.can_draw(ch) for ch in text if ch != " " or " " in self.to_code)

    def code(self, ch: str) -> bytes | None:
        return self.to_code.get(ch) if self.can_draw(ch) else None

    def advance(self, ch: str) -> float | None:
        """Advance of ``ch`` for font size 1, or None if the font can't draw it."""
        code = self.to_code.get(ch)
        if code is None:
            return None
        return self.widths.get(code, self.default_width) / 1000


# ================================================================ PDF objects

@dataclass(frozen=True)
class _Ref:
    xref: int


_TOKEN = re.compile(rb"\s*(?:(\d+)\s+(\d+)\s+R\b|(/[^\s/\[\]<>()]*)|"
                    rb"([-+]?(?:\d+\.?\d*|\.\d+))|(\[)|(\])|(<<)|(>>)|<([0-9A-Fa-f\s]*)>|"
                    rb"\(((?:\\.|[^\\)])*)\)|(true|false|null))")


def _parse(text: str):
    """Parse a PDF array or scalar from PyMuPDF's object source (dicts not needed)."""
    data = text.encode("latin-1")
    stack: list[list] = [[]]
    pos = 0
    while pos < len(data):
        m = _TOKEN.match(data, pos)
        if not m:
            if data[pos:pos + 1].isspace():
                pos += 1
                continue
            raise FontError(f"unexpected PDF syntax near {data[pos:pos + 20]!r}")
        pos = m.end()
        ref_num, _gen, name, num, open_, close, open_d, close_d, hexs, lit, word = m.groups()
        if ref_num is not None:
            stack[-1].append(_Ref(int(ref_num)))
        elif name is not None:
            stack[-1].append(name.decode("latin-1"))
        elif num is not None:
            stack[-1].append(float(num))
        elif open_ or open_d:
            stack.append([])
        elif close or close_d:
            inner = stack.pop()
            stack[-1].append(inner)
        elif hexs is not None:
            stack[-1].append(bytes.fromhex(hexs.decode().replace(" ", "")))
        elif lit is not None:
            stack[-1].append(lit)
        elif word is not None:
            stack[-1].append(None if word == b"null" else word == b"true")
    values = stack[0]
    return values[0] if len(values) == 1 else values


def _get(doc: pymupdf.Document, xref: int, path: str) -> tuple[str, str]:
    """(type, raw) at ``path`` (keys separated by /); PyMuPDF follows references."""
    return doc.xref_get_key(xref, path)


def _value(doc: pymupdf.Document, xref: int, path: str):
    kind, raw = _get(doc, xref, path)
    if kind == "null":
        return None
    if kind == "xref":
        target = int(raw.split()[0])
        if doc.xref_is_stream(target):
            return _Ref(target)
        return _parse(doc.xref_object(target, compressed=True))
    if kind == "name":
        return raw
    return _parse(raw)


def _xref_of(doc: pymupdf.Document, xref: int, path: str) -> int | None:
    kind, raw = _get(doc, xref, path)
    return int(raw.split()[0]) if kind == "xref" else None


def _numbers(doc: pymupdf.Document, value) -> list:
    """Resolve references inside an array of numbers/arrays."""
    if isinstance(value, _Ref):
        value = _parse(doc.xref_object(value.xref, compressed=True))
    if isinstance(value, list):
        return [_numbers(doc, v) if isinstance(v, (list, _Ref)) else v for v in value]
    return value


# ============================================================ encodings

def _single_byte(codec: str) -> dict[int, str]:
    table = {}
    for code in range(32, 256):
        try:
            ch = bytes([code]).decode(codec)
        except UnicodeDecodeError:
            continue
        if ch.isprintable() or ch == "\xa0":
            table[code] = ch
    return table


@functools.cache
def _base_encoding(name: str) -> dict[int, str]:
    if name == "/WinAnsiEncoding":
        table = _single_byte("cp1252")
    elif name == "/MacRomanEncoding":
        table = _single_byte("mac_roman")
    else:  # StandardEncoding (ASCII part; quotes differ)
        table = {c: chr(c) for c in range(32, 127)}
        table[0x27], table[0x60] = "’", "‘"
    return table


def glyph_unicode(name: str) -> str | None:
    """Unicode text of a glyph name (Adobe Glyph List rules: uniXXXX, uXXXX, ligatures)."""
    from fontTools import agl
    name = name.lstrip("/")
    if name in _LIGATURES:
        return _LIGATURES[name]
    text = agl.toUnicode(name)
    if not text and "." in name:
        text = agl.toUnicode(name.split(".")[0])
    return text or None


def _to_unicode(doc: pymupdf.Document, xref: int | None) -> dict[bytes, str]:
    if not xref:
        return {}
    try:
        data = doc.xref_stream(xref).decode("latin-1")
    except Exception:
        return {}
    result: dict[bytes, str] = {}
    hexs = r"<([0-9A-Fa-f]*)>"

    def raw(h: str) -> bytes | None:
        return bytes.fromhex(h) if len(h) % 2 == 0 else None

    def text(h: str) -> str:
        data = raw(h)
        try:
            return data.decode("utf-16-be") if data else ""
        except UnicodeDecodeError:
            return ""

    for section in re.findall(r"beginbfchar(.*?)endbfchar", data, re.S):
        for src, dst in re.findall(hexs + r"\s*" + hexs, section):
            code = raw(src)
            if code:
                result[code] = text(dst)
    for section in re.findall(r"beginbfrange(.*?)endbfrange", data, re.S):
        for lo, hi, dst in re.findall(hexs + r"\s*" + hexs + r"\s*(<[0-9A-Fa-f]*>|\[[^\]]*\])",
                                      section):
            lo_b = raw(lo)
            if not lo_b or not hi:
                continue
            start, end = int.from_bytes(lo_b, "big"), int(hi, 16)
            if not 0 <= end - start <= 0xFFFF:
                continue
            if dst.startswith("["):
                for i, item in enumerate(re.findall(hexs, dst)):
                    result[(start + i).to_bytes(len(lo_b), "big")] = text(item)
            else:
                base = text(dst[1:-1])
                if not base:
                    continue
                for i in range(end - start + 1):
                    last = ord(base[-1]) + i
                    if last > 0x10FFFF:
                        break
                    result[(start + i).to_bytes(len(lo_b), "big")] = base[:-1] + chr(last)
    return result


# ============================================================ font encoders

def clean_name(base_font: str) -> str:
    name = base_font.lstrip("/").replace("#20", " ")
    return name[7:] if re.match(r"[A-Z]{6}\+", name) else name


def is_subset(base_font: str) -> bool:
    return bool(re.match(r"/?[A-Z]{6}\+", base_font))


def font_kind(doc: pymupdf.Document, xref: int) -> str:
    kind, value = doc.xref_get_key(xref, "Subtype")
    return value.lstrip("/") if kind == "name" else ""


def font_encoder(doc: pymupdf.Document, xref: int, seen: str = "") -> FontEncoder:
    """Encoder for an existing font. ``seen``: characters known to be drawn with it.

    Raises FontError for fonts we can't write with (Type3, unusual CMaps, no Unicode).
    """
    subtype = font_kind(doc, xref)
    base = str(_value(doc, xref, "BaseFont") or "")
    name = clean_name(base)
    if subtype == "Type3":
        raise FontError("uses a Type3 (drawn) font")
    if subtype == "Type0":
        enc = _encoder_type0(doc, xref, name)
    elif subtype in ("Type1", "TrueType", "MMType1"):
        enc = _encoder_simple(doc, xref, name, base)
    else:
        raise FontError(f"uses an unsupported font type ({subtype or 'unknown'})")
    if is_subset(base) and enc.available is not None:
        enc.available |= set(seen)
    kind, value = doc.xref_get_key(xref, STAND_IN_KEY)
    if kind == "name":
        enc.stand_in_for = value[1:].replace("#20", " ")
        enc.substitute = True
    return enc


def _descriptor_file(doc: pymupdf.Document, desc: int | None) -> tuple[str, int | None]:
    if not desc:
        return "", None
    for key in ("FontFile2", "FontFile3", "FontFile"):
        ref = _xref_of(doc, desc, key)
        if ref:
            return key, ref
    return "", None


def _encoder_type0(doc: pymupdf.Document, xref: int, name: str) -> FontEncoder:
    encoding = _value(doc, xref, "Encoding")
    if encoding not in ("/Identity-H",):
        raise FontError("uses a font with an unsupported encoding")
    descendants = _value(doc, xref, "DescendantFonts")
    if not descendants or not isinstance(descendants[0], _Ref):
        raise FontError("uses a malformed font")
    cid = descendants[0].xref
    tounicode = _to_unicode(doc, _xref_of(doc, xref, "ToUnicode"))
    if not tounicode:
        raise FontError("uses a font without a Unicode mapping")

    to_code: dict[str, bytes] = {}
    for code, text in sorted(tounicode.items()):
        if len(text) == 1 and len(code) == 2:
            to_code.setdefault(text, code)

    default = float(_value(doc, cid, "DW") or 1000)
    widths: dict[bytes, float] = {}
    w = _numbers(doc, _value(doc, cid, "W") or [])
    i = 0
    while i < len(w):
        first = int(w[i])
        if i + 1 < len(w) and isinstance(w[i + 1], list):
            for k, width in enumerate(w[i + 1]):
                widths[(first + k).to_bytes(2, "big")] = float(width)
            i += 2
        elif i + 2 < len(w):
            for c in range(first, int(w[i + 1]) + 1):
                widths[c.to_bytes(2, "big")] = float(w[i + 2])
            i += 3
        else:
            break

    desc = _xref_of(doc, cid, "FontDescriptor")
    file_key, file_xref = _descriptor_file(doc, desc)
    available = None
    if file_xref and is_subset(str(_value(doc, xref, "BaseFont"))):
        gids = _gid_map(doc, cid)
        glyphs = _present_glyphs(doc, file_key, file_xref)
        if glyphs is not None:
            available = {ch for ch, code in to_code.items()
                         if gids(int.from_bytes(code, "big")) in glyphs}
    return FontEncoder(xref, name, 2, to_code, widths, default, available,
                       embedded=file_xref is not None)


def _gid_map(doc: pymupdf.Document, cid_font: int):
    kind, value = doc.xref_get_key(cid_font, "CIDToGIDMap")
    if kind == "xref":
        data = doc.xref_stream(int(value.split()[0]))
        return lambda cid: (int.from_bytes(data[2 * cid:2 * cid + 2], "big")
                            if 2 * cid + 2 <= len(data) else 0)
    return lambda cid: cid


def _present_glyphs(doc: pymupdf.Document, file_key: str, file_xref: int) -> set[int] | None:
    """Glyph ids with an outline in an embedded TrueType font (None if unknown)."""
    if file_key != "FontFile2":
        return None
    try:
        from fontTools.ttLib import TTFont
        font = TTFont(io.BytesIO(doc.xref_stream(file_xref)), lazy=True)
        glyf = font["glyf"]
        order = font.getGlyphOrder()
        present = set()
        for gid, gname in enumerate(order):
            glyph = glyf[gname]
            if getattr(glyph, "numberOfContours", 0) != 0:
                present.add(gid)
        return present
    except Exception:
        return None


def _encoder_simple(doc: pymupdf.Document, xref: int, name: str, base: str) -> FontEncoder:
    desc = _xref_of(doc, xref, "FontDescriptor")
    file_key, file_xref = _descriptor_file(doc, desc)
    std = BASE14.get(name)

    code_to_text: dict[int, str] = {}
    code_to_glyph: dict[int, str] = {}
    encoding = _value(doc, xref, "Encoding")
    differences = None
    if isinstance(encoding, str):
        base_name = encoding
    else:
        base_name = str(_value(doc, xref, "Encoding/BaseEncoding") or "")
        differences = _value(doc, xref, "Encoding/Differences")
    symbolic = name in ("Symbol", "ZapfDingbats")
    builtin, glyph_names = _embedded_type1_info(doc, file_key, file_xref)
    if not base_name and builtin:
        # No base encoding given: an embedded Type1 font uses its own.
        for code, gname in builtin.items():
            text = glyph_unicode(gname)
            if text:
                code_to_text[code] = text
                code_to_glyph[code] = gname
    elif not symbolic:
        code_to_text.update(_base_encoding(base_name or "/StandardEncoding"))
    diff_chars: set[str] = set()
    if isinstance(differences, list):
        code = 0
        for item in differences:
            if isinstance(item, float):
                code = int(item)
            elif isinstance(item, str):
                text = glyph_unicode(item)
                code_to_glyph[code] = item.lstrip("/")
                if text:
                    code_to_text[code] = text
                    diff_chars.add(text)
                else:
                    code_to_text.pop(code, None)
                code += 1
    tounicode = _to_unicode(doc, _xref_of(doc, xref, "ToUnicode"))
    for raw, text in tounicode.items():
        if len(raw) == 1:
            if text:
                code_to_text[raw[0]] = text
            else:
                code_to_text.pop(raw[0], None)
    if symbolic and not tounicode:
        raise FontError("uses a symbol font")

    to_code: dict[str, bytes] = {}
    for code, text in sorted(code_to_text.items()):
        if len(text) == 1:
            to_code.setdefault(text, bytes([code]))
    if " " not in to_code and "\xa0" in to_code:
        to_code[" "] = to_code["\xa0"]

    widths: dict[bytes, float] = {}
    first = _value(doc, xref, "FirstChar")
    array = _numbers(doc, _value(doc, xref, "Widths") or [])
    if isinstance(first, float) and isinstance(array, list):
        for i, width in enumerate(array):
            if isinstance(width, float):
                widths[bytes([int(first) + i])] = width
    missing = float(_value(doc, desc, "MissingWidth") or 0) if desc else 0.0
    if std and not widths:
        metrics = base14_font(name)
        for text, code in to_code.items():
            widths[code] = metrics.glyph_advance(ord(text)) * 1000

    available = None
    if file_xref and is_subset(base):
        available = {c for c in diff_chars} | {
            t for raw, t in tounicode.items() if len(raw) == 1 and len(t) == 1}
        glyphs = _simple_present(doc, file_key, file_xref)
        if glyphs is not None:
            available |= {t for t, code in to_code.items() if code[0] in glyphs}
    if glyph_names is not None:
        # We know exactly which glyphs the embedded font has.
        def has(text: str, code: bytes) -> bool:
            gname = code_to_glyph.get(code[0]) or _standard_glyph_name(text)
            return gname in glyph_names
        drawable = {t for t, code in to_code.items() if has(t, code)}
        available = drawable if available is None else (available & drawable) | (
            drawable if not is_subset(base) else set())
        if is_subset(base):
            available = drawable
    return FontEncoder(xref, name, 1, to_code, widths, missing, available,
                       embedded=file_xref is not None)


def _standard_glyph_name(text: str) -> str:
    from fontTools import agl
    return agl.UV2AGL.get(ord(text), "") if len(text) == 1 else ""


def _embedded_type1_info(doc: pymupdf.Document, file_key: str, file_xref: int | None
                         ) -> tuple[dict[int, str], set[str] | None]:
    """(built-in encoding code -> glyph name, glyph names present) of an embedded
    Type1 (FontFile) or CFF (FontFile3) font; empty/None when unknown."""
    if not file_xref:
        return {}, None
    try:
        data = doc.xref_stream(file_xref)
    except Exception:
        return {}, None
    if file_key == "FontFile":
        return _type1_info(data)
    if file_key == "FontFile3":
        return _cff_info(data)
    return {}, None


def _type1_info(data: bytes) -> tuple[dict[int, str], set[str] | None]:
    encoding: dict[int, str] = {}
    marker = data.find(b"eexec")
    clear = data[:marker if marker > 0 else len(data)].decode("latin-1", "replace")
    if "/Encoding StandardEncoding" not in clear:
        for code, gname in re.findall(r"dup\s+(\d+)\s*/([^\s/\[\]{}()<>]+)\s+put", clear):
            if int(code) < 256:
                encoding[int(code)] = gname
    names = None
    if marker > 0:
        try:
            from fontTools.misc.eexec import decrypt
            body = data[marker + 5:].lstrip(b"\r\n\t ")
            if all(chr(b) in "0123456789abcdefABCDEF\r\n\t " for b in body[:64]):
                body = bytes.fromhex(re.sub(rb"[^0-9A-Fa-f]", b"", body).decode())
            plain, _r = decrypt(body, 55665)
            section = plain[plain.find(b"/CharStrings"):]
            names = {m.decode("latin-1") for m in
                     re.findall(rb"/([^\s/\[\]{}()<>]+)\s+\d+\s+(?:RD|-\|)\s", section)}
            names = names or None
        except Exception:
            names = None
    return encoding, names


def _cff_info(data: bytes) -> tuple[dict[int, str], set[str] | None]:
    try:
        from fontTools.cffLib import CFFFontSet
        cff = CFFFontSet()
        cff.decompile(io.BytesIO(data), None)
        top = cff[cff.fontNames[0]]
        names = set(top.charset) if top.charset else None
        encoding: dict[int, str] = {}
        enc = getattr(top, "Encoding", None)
        if isinstance(enc, list):
            encoding = {code: gname for code, gname in enumerate(enc)
                        if gname and gname != ".notdef"}
        return encoding, names
    except Exception:
        return {}, None


def _simple_present(doc: pymupdf.Document, file_key: str, file_xref: int) -> set[int] | None:
    """Codes with an outline in an embedded simple TrueType font (via its cmap)."""
    if file_key != "FontFile2":
        return None
    try:
        from fontTools.ttLib import TTFont
        font = TTFont(io.BytesIO(doc.xref_stream(file_xref)), lazy=True)
        glyf = font["glyf"]
        present = set()
        for table in font["cmap"].tables:
            for code, gname in table.cmap.items():
                if getattr(glyf[gname], "numberOfContours", 0) != 0:
                    present.add(code & 0xFF)
        return present
    except Exception:
        return None


# =============================================================== fallback

@dataclass(frozen=True)
class Style:
    bold: bool = False
    italic: bool = False
    serif: bool = False
    mono: bool = False


def style_of(name: str, flags: int) -> Style:
    lower = name.lower()
    return Style(
        bold=bool(flags & 16) or any(w in lower for w in ("bold", "black", "heavy", "semibold")),
        italic=bool(flags & 2) or "italic" in lower or "oblique" in lower,
        serif=bool(flags & 4) or "times" in lower or "serif" in lower and "sans" not in lower,
        mono=bool(flags & 8) or "mono" in lower or "courier" in lower,
    )


def family_of(name: str) -> str:
    """Family name for fontconfig: 'TimesNewRomanPS-BoldMT' -> 'Times New Roman'."""
    family = re.split(r"[-,]", clean_name(name))[0]
    family = re.sub(r"(PS|MT|PSMT)$", "", family)
    for word in ("Bold", "Italic", "Oblique", "Regular", "Book", "Medium", "Light"):
        family = re.sub(rf"\s*{word}$", "", family)
    if " " not in family:
        family = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", family)
    return family.strip() or "Sans"


@dataclass(frozen=True)
class Fallback:
    display: str                # e.g. "Helvetica" or "DejaVu Sans Bold"
    base14: str = ""            # standard font BaseFont, or
    path: str = ""              # font file to embed
    index: int = 0


def _key(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def fallback_font(original: str, flags: int, text: str) -> Fallback | None:
    """A font resembling ``original`` that can draw every character of ``text``.

    Order: a standard font for families it reproduces (Helvetica, Arial, Times…);
    the installed font fontconfig picks for the family (or a metric-compatible alias);
    a standard font of the same kind; any installed font with the characters.
    """
    style = style_of(original, flags)
    family = family_of(original)
    group = _FAMILY_ALIASES.get(_key(family))
    winansi = _winansi(text)
    if group and winansi and _key(family) in _BASE14_NAMES:
        return _base14(group, style)   # the original is a standard font itself
    matches = _fc_matches(family, style.bold, style.italic)
    default = _default_family()
    for display, path, index in matches:
        fam = _fc_family(display)
        exact = _key(fam) == _key(family)
        if (exact or (fam != default and not group)) and _covers(path, index, text):
            return Fallback(display.replace("\t", " "), path=path, index=index)
        break  # only fontconfig's best match counts as "the same family"
    if group and winansi:
        return _base14(group, style)   # metric-compatible standard font
    if winansi:
        return _base14(group or ("mono" if style.mono else "serif" if style.serif
                                 and "sans" not in original.lower() else "sans"), style)
    generic = "monospace" if style.mono else "serif" if style.serif else "sans-serif"
    needed = "".join(sorted(set(text) - {" "}))
    for name, charset in ((family, ""), (generic, needed)):
        for display, path, index in _fc_matches(name, style.bold, style.italic, charset):
            if _covers(path, index, text):
                return Fallback(display.replace("\t", " "), path=path, index=index)
    return None


def fallback_fonts(original: str, flags: int, text: str) -> dict[str, Fallback | None]:
    """Fallback font per character: one font for everything if possible, else grouped."""
    chars = "".join(dict.fromkeys(ch for ch in text if ch != " "))
    if not chars:
        return {}
    whole = fallback_font(original, flags, chars)
    if whole is not None:
        return {ch: whole for ch in chars}
    # Each character gets the font closest to the original that has it.
    return {ch: fallback_font(original, flags, ch) for ch in chars}


def fallback_covers(fb: Fallback, text: str) -> bool:
    if fb.base14:
        return _winansi(text)
    return _covers(fb.path, fb.index, text)


def _fc_family(display: str) -> str:
    return display.split("\t")[0]


@functools.cache
def _default_family() -> str:
    """The family fontconfig falls back to for an unknown name."""
    matches = _fc_matches("NoSuchFontFamilyXyz", False, False)
    return _fc_family(matches[0][0]) if matches else ""


def _base14(group: str, style: Style) -> Fallback:
    name = _BASE14_FAMILIES[group][style.bold + 2 * style.italic]
    return Fallback(name, base14=name)


@functools.cache
def base14_font(base_font: str) -> pymupdf.Font:
    return pymupdf.Font(BASE14[base_font])


def _winansi(text: str) -> bool:
    try:
        text.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


def _display(family: str, style: str) -> str:
    return family if style in ("Regular", "Book", "Roman") else f"{family}\t{style}"


@functools.cache
def _fc_matches(family: str, bold: bool, italic: bool,
                charset: str = "") -> tuple[tuple[str, str, int], ...]:
    if sys.platform == "win32":
        from palimpsest.core import windows_fonts
        return tuple((_display(face.family, face.style), face.path, face.index)
                     for face in windows_fonts.match(family, bold, italic, charset,
                                                     FALLBACK_CANDIDATES))
    pattern = family + (":bold" if bold else "") + (":italic" if italic else "")
    if charset:
        pattern += ":charset=" + " ".join(f"{ord(ch):x}" for ch in charset)
    try:
        out = subprocess.run(
            ["fc-match", "-s", "-f", "%{family[0]}\t%{style[0]}\t%{file}\t%{index}\n", pattern],
            capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    result = []
    for row in out.splitlines():
        parts = row.split("\t")
        if len(parts) != 4 or not parts[2].lower().endswith((".ttf", ".otf", ".ttc")):
            continue
        fam, sty, path, index = parts
        result.append((_display(fam, sty), path, int(index or 0)))
        if len(result) >= FALLBACK_CANDIDATES:
            break
    return tuple(result)


@functools.lru_cache(maxsize=64)
def _font_file(path: str, index: int) -> pymupdf.Font | None:
    if index:
        return None  # PyMuPDF opens only the first face of a collection
    try:
        return pymupdf.Font(fontfile=path)
    except Exception:
        return None


def _covers(path: str, index: int, text: str) -> bool:
    font = _font_file(path, index)
    return font is not None and all(font.has_glyph(ord(ch)) for ch in set(text) if ch != " ")


# ============================================================ adding fonts

def add_fallback(doc: pymupdf.Document, page: pymupdf.Page, fallback: Fallback,
                 text: str, original: str = "") -> FontEncoder:
    """Add the fallback font to the document and return an encoder for it.

    ``original``: the font it stands in for (recorded in the font dictionary).
    """
    if fallback.base14:
        xref = doc.get_new_xref()
        doc.update_object(xref, f"<</Type/Font/Subtype/Type1/BaseFont/{fallback.base14}"
                                "/Encoding/WinAnsiEncoding>>")
    else:
        buffer = _subset(fallback.path, fallback.index, text)
        name = f"FEdTmp{doc.xref_length()}"
        xref = page.insert_font(fontname=name, fontbuffer=buffer)
    if original:
        safe = re.sub(r"[^A-Za-z0-9+\-_.,]", lambda m: f"#{ord(m.group()):02X}", original)
        doc.xref_set_key(xref, STAND_IN_KEY, "/" + safe)
    enc = font_encoder(doc, xref)
    enc.substitute = True
    enc.name = fallback.display
    return enc


def _subset(path: str, index: int, text: str) -> bytes:
    """A small copy of the font with just the glyphs for ``text``."""
    try:
        from fontTools import subset
        from fontTools.ttLib import TTFont
        font = TTFont(path, fontNumber=index)
        options = subset.Options()
        options.layout_features = []
        options.name_IDs = ["*"]
        options.notdef_outline = True
        options.hinting = True
        subsetter = subset.Subsetter(options)
        subsetter.populate(text=text + " ")
        subsetter.subset(font)
        out = io.BytesIO()
        font.save(out)
        return out.getvalue()
    except Exception:
        with open(path, "rb") as f:
            return f.read()


@dataclass
class FontChoice:
    """Which font will draw a piece of edited text."""
    encoder: FontEncoder | None = None
    fallback: Fallback | None = None
    missing: str = ""           # characters no font could draw
    notes: list[str] = field(default_factory=list)

    @property
    def substituted(self) -> bool:
        return self.fallback is not None


# ============================================================ formatting

def _face_of(style_name: str) -> tuple[bool, bool]:
    lower = style_name.lower()
    return (any(w in lower for w in ("bold", "black", "heavy", "semibold")),
            "italic" in lower or "oblique" in lower)


def variant_font(family: str, bold: bool, italic: bool) -> Fallback | None:
    """The installed (or standard) font of ``family`` in exactly this face, or None.

    Standard families (Helvetica, Times, Courier and their metric twins) always have
    all four faces; other families need fontconfig's best match to be of the family
    (or a metric-compatible alias, such as Carlito for Calibri) and of the face."""
    style = Style(bold=bold, italic=italic)
    key = _key(family)
    group = _FAMILY_ALIASES.get(key)
    if group and key in _BASE14_NAMES:
        return _base14(group, style)
    for display, path, index in _fc_matches(family, bold, italic)[:1]:
        fam, _tab, sty = display.partition("\t")
        same_family = _key(fam) == key or (fam != _default_family() and not group)
        if same_family and _face_of(sty or "Regular") == (bold, italic) \
                and _font_file(path, index) is not None:
            return Fallback(display.replace("\t", " "), path=path, index=index)
    if group:
        return _base14(group, style)      # a metric-compatible standard font
    return None


# The standard PDF font families, which need no installed font.
STANDARD_FAMILIES = frozenset({"Helvetica", "Times", "Courier"})


@functools.cache
def installed_families() -> tuple[str, ...]:
    """Font families installed on the system, sorted; the standard PDF families are
    always included."""
    names = set(STANDARD_FAMILIES)
    if sys.platform == "win32":
        from palimpsest.core import windows_fonts
        return tuple(sorted(names | windows_fonts.families(), key=str.lower))
    try:
        out = subprocess.run(["fc-list", "--format", "%{family[0]}\n", ":scalable=true"],
                             capture_output=True, text=True, timeout=20).stdout
        names |= {line.strip() for line in out.splitlines() if line.strip()}
    except (OSError, subprocess.SubprocessError):
        pass
    return tuple(sorted(names, key=str.lower))
