"""Generate the test PDFs used by the test suite.

Every fixture is built programmatically so tests are reproducible and no binary
files need to be committed. Run directly to write them to ``generated/`` for
manual inspection:

    python tests/fixtures/make_fixtures.py [output_dir]
"""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pikepdf
import pymupdf

ENCRYPTED_USER_PW = "user"
ENCRYPTED_OWNER_PW = "owner"
MANY_PAGES_COUNT = 500
TEN_PAGES_COUNT = 10
WATERMARK_PAGES = 4

LINES = [
    "The quick brown fox jumps over the lazy dog.",
    "Pack my box with five dozen liquor jugs.",
    "Sphinx of black quartz, judge my vow.",
    "How vexingly quick daft zebras jump!",
    "Invoice total: 1,234.56 EUR — due 2027-01-31.",
]


# --------------------------------------------------------------------------- helpers


def _write_lines(page: pymupdf.Page, lines: list[str], *, top: float = 72,
                 fontsize: float = 12, **font) -> None:
    y = top
    for line in lines:
        page.insert_text((72, y), line, fontsize=fontsize, **font)
        y += fontsize * 1.6


def _text_doc(pages: int) -> pymupdf.Document:
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page()
        page.insert_text((72, 50), f"Page {n + 1}", fontsize=10, fontname="hebo")
        _write_lines(page, LINES)
    return doc


def _png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pix.set_rect(pix.irect, rgb)
    # A darker band so the image isn't a flat colour.
    band = pymupdf.IRect(0, height // 3, width, 2 * height // 3)
    pix.set_rect(band, tuple(c // 2 for c in rgb))
    return pix.tobytes("png")


def _find_font(pattern: str) -> str:
    if sys.platform == "win32":
        # No fontconfig, no DejaVu. (Segoe UI, as most other Windows fonts draw the space
        # and the no-break space with one glyph, which PyMuPDF then writes as the latter.)
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
        from palimpsest.core import windows_fonts
        family, _, style = pattern.partition(":style=")
        return windows_fonts.match(family.replace("DejaVu Sans", "Segoe UI"),
                                   style == "Bold", False)[0].path
    result = subprocess.run(["fc-match", "-f", "%{file}", pattern],
                            capture_output=True, text=True, check=True)
    path = result.stdout.strip()
    if not path or not Path(path).is_file():
        raise RuntimeError(f"fc-match found no font file for {pattern!r}")
    return path


def _watermark_center(page: pymupdf.Page) -> pymupdf.Point:
    rect = page.rect
    return pymupdf.Point(rect.x0 + rect.width / 2, rect.y0 + rect.height / 2)


# -------------------------------------------------------------------------- fixtures


def plain_text(path: Path) -> None:
    """Base-14 fonts (not embedded), several lines, two pages."""
    doc = _text_doc(2)
    doc[0].insert_text((72, 300), "Bold line in Helvetica-Bold.", fontsize=14,
                       fontname="hebo")
    doc[0].insert_text((72, 330), "Serif line in Times-Roman.", fontsize=14,
                       fontname="tiro")
    doc.save(path)


def subset_font(path: Path) -> None:
    """Text in an embedded, subsetted TrueType font (DejaVu Sans)."""
    fontfile = _find_font("DejaVu Sans:style=Book")
    doc = pymupdf.open()
    page = doc.new_page()
    _write_lines(page, LINES, fontname="F_dejavu", fontfile=fontfile, fontsize=14)
    doc.subset_fonts()
    doc.save(path, garbage=3, deflate=True)


def images(path: Path) -> None:
    """An image with text drawn over it, a separate image, and a vector rectangle."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 60), "Images page", fontsize=16, fontname="hebo")
    page.insert_image(pymupdf.Rect(72, 100, 372, 300), stream=_png(300, 200, (200, 60, 60)))
    page.insert_text((90, 200), "Text drawn on top of the image.", fontsize=14,
                     color=(1, 1, 1))
    page.insert_image(pymupdf.Rect(72, 340, 222, 440), stream=_png(150, 100, (60, 60, 200)))
    page.draw_rect(pymupdf.Rect(300, 340, 500, 440), color=(0, 0.5, 0), width=2)
    _write_lines(page, LINES, top=480)
    doc.save(path, deflate=True)


def shared_logo(path: Path) -> None:
    """The same image object (one xref) shown on every page, like a logo."""
    doc = _text_doc(5)
    logo = _png(120, 40, (30, 130, 30))
    rect = pymupdf.Rect(420, 30, 540, 70)
    xref = doc[0].insert_image(rect, stream=logo)
    for page in doc.pages(1):
        page.insert_image(rect, xref=xref)
    doc.save(path, deflate=True)


def wm_annotation(path: Path) -> None:
    """Watermark implemented as a Stamp annotation on every page."""
    doc = _text_doc(WATERMARK_PAGES)
    for page in doc:
        annot = page.add_stamp_annot(pymupdf.Rect(150, 350, 450, 450), stamp=0)
        annot.set_info(title="Watermark")
        annot.update()
    doc.save(path)


def wm_artifact(path: Path) -> None:
    """Watermark text wrapped in /Artifact <</Subtype /Watermark>> marked content."""
    data = _text_doc(WATERMARK_PAGES).tobytes()
    stream = (
        b"q\n"
        b"/Artifact <</Type /Pagination /Subtype /Watermark>> BDC\n"
        b"0.75 g\n"
        b"BT /FWm 72 Tf 0.7071 0.7071 -0.7071 0.7071 180 260 Tm (DRAFT) Tj ET\n"
        b"EMC\n"
        b"Q\n"
    )
    _append_raw_content(data, stream, path)


def _append_raw_content(data: bytes, stream: bytes, path: Path) -> None:
    """Append a raw content stream to every page; /FWm is Helvetica in it."""
    with pikepdf.open(io.BytesIO(data)) as pdf:
        font = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name.Helvetica, Encoding=pikepdf.Name.WinAnsiEncoding,
        ))
        for page in pdf.pages:
            if pikepdf.Name.Resources not in page.obj:
                page.obj[pikepdf.Name.Resources] = pikepdf.Dictionary()
            resources = page.obj[pikepdf.Name.Resources]
            if pikepdf.Name.Font not in resources:
                resources[pikepdf.Name.Font] = pikepdf.Dictionary()
            resources[pikepdf.Name.Font][pikepdf.Name.FWm] = font
            page.contents_add(pikepdf.Stream(pdf, stream), prepend=False)
        pdf.save(path)


def wm_ocg(path: Path) -> None:
    """Watermark text placed in an optional content group (layer) named 'Watermark'."""
    doc = _text_doc(WATERMARK_PAGES)
    ocg = doc.add_ocg("Watermark", on=True)
    for page in doc:
        center = _watermark_center(page)
        page.insert_text((center.x - 150, center.y), "WATERMARK", fontsize=60,
                         color=(0.7, 0.7, 0.7), fill_opacity=0.4, oc=ocg,
                         morph=(center, pymupdf.Matrix(45)))
    doc.save(path)


def wm_xobject(path: Path) -> None:
    """Watermark drawn from a Form XObject (another PDF page stamped on every page)."""
    stamp = pymupdf.open()
    spage = stamp.new_page()
    center = _watermark_center(spage)
    spage.insert_text((center.x - 120, center.y), "SAMPLE", fontsize=72,
                      color=(0.8, 0.8, 0.8), morph=(center, pymupdf.Matrix(45)))

    doc = _text_doc(WATERMARK_PAGES)
    for page in doc:
        page.show_pdf_page(page.rect, stamp, 0, overlay=True)
    doc.save(path)


def wm_repeated_text(path: Path) -> None:
    """Watermark as ordinary page text: same large rotated string on every page."""
    doc = _text_doc(WATERMARK_PAGES)
    for page in doc:
        center = _watermark_center(page)
        page.insert_text((center.x - 200, center.y), "CONFIDENTIAL", fontsize=64,
                         color=(0.85, 0.85, 0.85), fill_opacity=0.5,
                         morph=(center, pymupdf.Matrix(45)))
    doc.save(path)


OVERLAP_BODY = [f"Body line {n} sits under the watermark." for n in range(8)]


def overlap(path: Path) -> None:
    """Overlapping content for precise deletion tests (one page):

    * a light filled rectangle (drawing) behind body text;
    * body text lines under a large rotated "CONFIDENTIAL" text watermark;
    * "Hello World" drawn by two separate Tj operators in one text object;
    * a 2x2 inline image (BI ... EI);
    * a stroked line across the page.
    """
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(pymupdf.Rect(50, 300, 545, 560), color=None, fill=(0.93, 0.95, 1.0))
    _write_lines(page, OVERLAP_BODY, top=340, fontsize=11)
    center = _watermark_center(page)
    page.insert_text((center.x - 200, center.y - 100), "CONFIDENTIAL", fontsize=64,
                     color=(0.8, 0.8, 0.8), fill_opacity=0.5,
                     morph=(pymupdf.Point(center.x, center.y - 100), pymupdf.Matrix(30)))
    page.draw_line((50, 600), (545, 600), color=(0.8, 0, 0), width=1.5)
    stream = (
        b"BT /FWm 18 Tf 72 120 Td (Hello ) Tj (World) Tj ET\n"
        b"q 60 0 0 60 400 650 cm\n"
        b"BI /W 2 /H 2 /CS /RGB /BPC 8 ID\n"
        + bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0]) +
        b"\nEI\nQ\n"
    )
    _append_raw_content(doc.tobytes(), stream, path)


def rotated_pages(path: Path) -> None:
    """Four pages with /Rotate 0, 90, 180 and 270."""
    doc = pymupdf.open()
    for rotation in (0, 90, 180, 270):
        page = doc.new_page()
        page.insert_text((72, 72), f"Rotation {rotation}", fontsize=20)
        page.set_rotation(rotation)
    doc.save(path)


def encrypted(path: Path) -> None:
    """AES-256 encrypted; needs ENCRYPTED_USER_PW to open."""
    _text_doc(1).save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                      user_pw=ENCRYPTED_USER_PW, owner_pw=ENCRYPTED_OWNER_PW)


def ten_pages(path: Path) -> None:
    """TEN_PAGES_COUNT pages whose first text line is "Page N", for page operations."""
    _text_doc(TEN_PAGES_COUNT).save(path, garbage=3, deflate=True)


def many_pages(path: Path) -> None:
    """MANY_PAGES_COUNT pages, for viewer performance checks."""
    _text_doc(MANY_PAGES_COUNT).save(path, garbage=3, deflate=True)


# Lines of the text_layout fixture, top to bottom (see text_layout()).
LAYOUT_LINES = [
    "Spaced and condensed text here",       # Tc 1.5, Tz 80
    "Wordspaced kerned line",               # Tw 4 and TJ kerning
    "Matrix sized text",                    # 1 Tf, size 16 in Tm, inside a cm
    "Total due: 1,200 EUR by Friday.",      # regular + bold span
    "Hidden under a box",                   # covered by an opaque rectangle
    "Red half transparent words",           # colour + 50% opacity
    "Diagonal line of text",                # rotated 45 degrees
]
LAYOUT_COVER = (60, 405, 330, 432)          # the opaque box, PyMuPDF coordinates


def _raw_page_pdf(path: Path, content: bytes, fonts: dict, extgstates: dict | None = None,
                  extra=None) -> None:
    """One A4 page with raw ``content`` and the given resources."""
    with pikepdf.new() as pdf:
        font_dict = pikepdf.Dictionary()
        for name, spec in fonts.items():
            font_dict[pikepdf.Name("/" + name)] = pdf.make_indirect(spec(pdf))
        resources = pikepdf.Dictionary(Font=font_dict)
        if extgstates:
            resources.ExtGState = pikepdf.Dictionary(
                {"/" + k: pdf.make_indirect(v) for k, v in extgstates.items()})
        page = pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 595, 842],
                                  Resources=resources,
                                  Contents=pdf.make_stream(content))
        pdf.pages.append(pikepdf.Page(page))
        if extra:
            extra(pdf)
        pdf.save(path)


def _std_font(base: str):
    return lambda pdf: pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                          BaseFont=pikepdf.Name("/" + base),
                                          Encoding=pikepdf.Name.WinAnsiEncoding)


def text_layout(path: Path) -> None:
    """Text drawn in ways an edit must reproduce: spacing, scaling, matrices, mixed
    styles, stacking under a shape, colour/opacity and rotation (LAYOUT_LINES)."""
    content = b"""
BT /TR 12 Tf 1.5 Tc 80 Tz 72 770 Td (Spaced and condensed text here) Tj 0 Tc 100 Tz ET
BT /TR 14 Tf 4 Tw 72 740 Td [(Word) -120 (spaced) 50 ( kerned line)] TJ 0 Tw ET
q 1 0 0 1 50 0 cm BT /TR 1 Tf 16 0 0 16 22 705 Tm (Matrix sized text) Tj ET Q
BT /FH 12 Tf 72 670 Td (Total due: ) Tj /FB 12 Tf (1,200 EUR) Tj /FH 12 Tf ( by Friday.) Tj ET
BT /FH 12 Tf 72 420 Td (Hidden under a box) Tj ET
0.2 0.4 0.8 rg 60 410 270 27 re f
q /GA gs 0.8 0.1 0.1 rg BT /FH 16 Tf 72 380 Td (Red half transparent words) Tj ET Q
0 g BT /TR 18 Tf 0.7071 0.7071 -0.7071 0.7071 150 150 Tm (Diagonal line of text) Tj ET
"""
    _raw_page_pdf(path, content,
                  {"TR": _std_font("Times-Roman"), "FH": _std_font("Helvetica"),
                   "FB": _std_font("Helvetica-Bold")},
                  {"GA": pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, ca=0.5)})


def text_type3(path: Path) -> None:
    """A line in a Type3 font (glyphs drawn as boxes, with a ToUnicode map) above
    a normal line. Type3 text can't be edited."""
    def type3(pdf):
        box = pdf.make_stream(b"600 0 0 0 500 700 d1 0 0 500 700 re f")
        tounicode = pdf.make_stream(
            b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            b"1 begincodespacerange <00> <FF> endcodespacerange\n"
            b"1 beginbfrange <61> <7A> <0061> endbfrange\n"
            b"endcmap CMapName currentdict /CMap defineresource pop end end")
        return pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type3,
            FontBBox=[0, 0, 500, 700], FontMatrix=[0.001, 0, 0, 0.001, 0, 0],
            CharProcs=pikepdf.Dictionary(box=box),
            Encoding=pikepdf.Dictionary(Type=pikepdf.Name.Encoding,
                                        Differences=[97] + [pikepdf.Name.box] * 26),
            FirstChar=97, LastChar=122, Widths=[600] * 26, ToUnicode=tounicode,
            Resources=pikepdf.Dictionary())
    content = (b"BT /T3 14 Tf 72 770 Td (boxes drawn) Tj ET\n"
               b"BT /FH 12 Tf 72 740 Td (A normal line.) Tj ET")
    _raw_page_pdf(path, content, {"T3": type3, "FH": _std_font("Helvetica")})


def text_no_unicode(path: Path) -> None:
    """A line whose glyph names give no Unicode (and no ToUnicode map), above a
    normal line. Its characters are unknown, so it can't be edited."""
    def unknown(pdf):
        return pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name("/CustomGlyphs"),
            Encoding=pikepdf.Dictionary(
                Type=pikepdf.Name.Encoding,
                Differences=[65] + [pikepdf.Name(f"/zz{i}x") for i in range(26)]))
    content = (b"BT /FX 14 Tf 72 770 Td (ABCDEF) Tj ET\n"
               b"BT /FH 12 Tf 72 740 Td (A normal line.) Tj ET")
    _raw_page_pdf(path, content, {"FX": unknown, "FH": _std_font("Helvetica")})


def text_shared_block(path: Path) -> None:
    """Two lines in one text object (as cairo writes them): an edit of the first line
    must go between them, not after both, to keep the reading order."""
    content = (b"BT /FH 12 Tf 72 770 Td (First line in a block) Tj "
               b"0 -20 Td (Second line in a block) Tj ET")
    _raw_page_pdf(path, content, {"FH": _std_font("Helvetica")})


CUSTOM_ENCODING_TEXT = "a bad cab"


def text_custom_encoding(path: Path) -> None:
    """Times-Roman with a Differences encoding covering only the glyphs it uses and
    zero widths for every other code (as groff writes fonts)."""
    def custom(pdf):
        used = {32: "space", 97: "a", 98: "b", 99: "c", 100: "d"}
        widths = [{32: 250, 97: 444, 98: 500, 99: 444, 100: 500}.get(c, 0)
                  for c in range(32, 101)]
        differences = []
        for code, gname in used.items():
            differences += [code, pikepdf.Name("/" + gname)]
        return pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name("/Times-Roman"), FirstChar=32, LastChar=100,
            Widths=widths,
            Encoding=pikepdf.Dictionary(Type=pikepdf.Name.Encoding, Differences=differences))
    content = f"BT /FC 14 Tf 72 770 Td ({CUSTOM_ENCODING_TEXT}) Tj ET".encode()
    _raw_page_pdf(path, content, {"FC": custom})


PARA_LEFT = ("Paragraph editing lets you change a whole block of text at once. The "
             "words are wrapped again to the same width, so the paragraph keeps its "
             "shape. This one has an important bold word in it.")
PARA_JUSTIFIED = ("Justified text stretches the spaces between words so that every line "
                  "but the last ends at the right margin. The first line of this one is "
                  "indented, like in a book, and the font is Times.")
PARA_CENTERED = "A short centred paragraph that spans more than one line of text here."
PARA_SPLIT = ("The first paragraph ends with a short line.",
              "The second paragraph follows with the same line pitch and no gap at all, "
              "so only the short line tells them apart.")
PARA_WIDTH = 300.0
PARA_HEADING = "Paragraphs"


def _wrap(text: str, font: pymupdf.Font, size: float, width: float,
          first_indent: float = 0.0) -> list[str]:
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}" if current else word
        room = width - (first_indent if not lines else 0)
        if current and font.text_length(trial, size) > room:
            lines.append(current)
            current = word
        else:
            current = trial
    return lines + [current]


def _pdf_str(text: str) -> str:
    return "(" + text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def paragraphs(path: Path) -> None:
    """Wrapped paragraphs: left-aligned with a bold word (Helvetica 11/14), justified
    with a first-line indent (Times 11/13.5), centred (Helvetica 10/13), and two
    paragraphs with no gap between them, under a heading."""
    helv, times = pymupdf.Font("helv"), pymupdf.Font("tiro")
    out = [f"BT /FB 18 Tf 72 790 Td {_pdf_str(PARA_HEADING)} Tj ET"]
    # Left-aligned; the word "important" in bold.
    y = 760.0
    for line in _wrap(PARA_LEFT, helv, 11, PARA_WIDTH):
        if "important" in line:
            a, b = line.split("important", 1)
            out.append(f"BT /FH 11 Tf 72 {y} Td {_pdf_str(a)} Tj /FB 11 Tf (important) Tj "
                       f"/FH 11 Tf {_pdf_str(b)} Tj ET")
        else:
            out.append(f"BT /FH 11 Tf 72 {y} Td {_pdf_str(line)} Tj ET")
        y -= 14
    # Justified, first line indented by 18 pt.
    y = 640.0
    lines = _wrap(PARA_JUSTIFIED, times, 11, PARA_WIDTH, first_indent=18)
    for i, line in enumerate(lines):
        x = 72 + (18 if i == 0 else 0)
        room = PARA_WIDTH - (18 if i == 0 else 0)
        tw = 0.0
        if i + 1 < len(lines) and line.count(" "):
            tw = (room - times.text_length(line, 11)) / line.count(" ")
        out.append(f"BT /TR 11 Tf {tw:.4f} Tw {x} {y} Td {_pdf_str(line)} Tj ET")
        y -= 13.5
    # Centred.
    y = 520.0
    for line in _wrap(PARA_CENTERED, helv, 10, 200):
        x = 72 + (PARA_WIDTH - helv.text_length(line, 10)) / 2
        out.append(f"BT /FH 10 Tf {x:.4f} {y} Td {_pdf_str(line)} Tj ET")
        y -= 13
    # Two paragraphs with the same pitch.
    y = 440.0
    for para in PARA_SPLIT:
        for line in _wrap(para, helv, 11, PARA_WIDTH):
            out.append(f"BT /FH 11 Tf 72 {y} Td {_pdf_str(line)} Tj ET")
            y -= 14
    _raw_page_pdf(path, "\n".join(out).encode("latin-1"),
                  {"FH": _std_font("Helvetica"), "FB": _std_font("Helvetica-Bold"),
                   "TR": _std_font("Times-Roman")})


STYLE_LINES = [
    "A line with an underlined word",          # underline bar (re f) under "underlined"
    "Simulated bold heading",                  # 2 Tr: fill + stroke
    "Invisible OCR text layer",                # 3 Tr
    "Slanted italic words",                    # slanted text matrix
    "A struck out word here",                  # bar through "struck out"
    "Cell text over a border",                 # a long rule under it: not an underline
    "Rare font line here",                     # an embedded font no system has
]


def text_styles(path: Path) -> None:
    """Text styled the way PDF writers fake it (STYLE_LINES): underline and
    strikethrough bars, stroked (bold) and invisible text, a slanted text matrix, a table
    rule under a cell's text, and a line in an embedded font with an unknown family."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 772), STYLE_LINES[6], fontname="zorg",
                     fontfile=_find_font("DejaVu Sans"), fontsize=14)
    for xref, *_rest in page.get_fonts(full=True):
        for key in ("BaseFont",):
            if doc.xref_get_key(xref, key)[0] == "name":
                doc.xref_set_key(xref, key, "/Zorgfont")
        desc = doc.xref_get_key(xref, "DescendantFonts")
        if desc[0] == "array":
            child = int(desc[1].strip("[] ").split()[0])
            doc.xref_set_key(child, "BaseFont", "/Zorgfont")
            fd = doc.xref_get_key(child, "FontDescriptor")
            if fd[0] == "xref":
                doc.xref_set_key(int(fd[1].split()[0]), "FontName", "/Zorgfont")
    data = doc.tobytes()
    doc.close()
    w = pymupdf.Font("helv").text_length
    under_x = 72 + w("A line with an ", 12)
    under_w = w("underlined", 12)
    strike_x = 72 + w("A ", 12)
    strike_w = w("struck out", 12)
    stream = f"""
BT /FWm 12 Tf 72 720 Td ({STYLE_LINES[0]}) Tj ET
0 g {under_x:.3f} 717.6 {under_w:.3f} 0.7 re f
q 2 Tr 0.36 w 0 G BT /FWm 16 Tf 72 690 Td ({STYLE_LINES[1]}) Tj ET Q
q BT 3 Tr /FWm 12 Tf 72 660 Td ({STYLE_LINES[2]}) Tj ET Q
BT /FWm 12 Tf 1 0 0.2126 1 72 630 Tm ({STYLE_LINES[3]}) Tj ET
BT /FWm 12 Tf 72 600 Td ({STYLE_LINES[4]}) Tj ET
0.8 0 0 rg {strike_x:.3f} 603.2 {strike_w:.3f} 0.7 re f 0 g
BT /FWm 12 Tf 72 570 Td ({STYLE_LINES[5]}) Tj ET
0.5 w 0 G 66 567 m 400 567 l S
""".encode()
    _append_raw_content(data, stream, path)


LAYER_TEXT = "Overlapping text line"


def _square_png(rgb, alpha=None, size=40) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, size, size), alpha is not None)
    pix.set_rect(pix.irect, (*rgb, alpha) if alpha is not None else rgb)
    return pix.tobytes("png")


def layers(path: Path) -> None:
    """Overlapping objects for stacking order, opacity and resize.

    Page 1 (400 × 300): a full-page background, a green box (60, 60, 200, 160), a text
    line over it, a red image apart at (300, 200, 360, 260) and a half-transparent blue
    image (with an SMask) at (20, 220, 80, 280). Page 2: the same red image on a page
    rotated by 90°."""
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    page.draw_rect((0, 0, 400, 300), color=None, fill=(0.9, 0.95, 1))
    page.draw_rect((60, 60, 200, 160), color=None, fill=(0.1, 0.6, 0.1))
    page.insert_text((70, 120), LAYER_TEXT, fontsize=16)
    page.insert_image((300, 200, 360, 260), stream=_square_png((220, 30, 30)))
    page.insert_image((20, 220, 80, 280), stream=_square_png((30, 60, 220), alpha=128))
    rotated = doc.new_page(width=400, height=300)
    rotated.insert_text((40, 40), "Rotated page", fontsize=12)
    rotated.insert_image((100, 100, 160, 160), stream=_square_png((220, 30, 30)))
    rotated.set_rotation(90)
    doc.save(path)
    doc.close()


FIXTURES = {
    "plain_text": plain_text,
    "subset_font": subset_font,
    "images": images,
    "shared_logo": shared_logo,
    "wm_annotation": wm_annotation,
    "wm_artifact": wm_artifact,
    "wm_ocg": wm_ocg,
    "wm_xobject": wm_xobject,
    "wm_repeated_text": wm_repeated_text,
    "overlap": overlap,
    "rotated_pages": rotated_pages,
    "encrypted": encrypted,
    "ten_pages": ten_pages,
    "many_pages": many_pages,
    "text_layout": text_layout,
    "text_type3": text_type3,
    "text_no_unicode": text_no_unicode,
    "text_shared_block": text_shared_block,
    "text_custom_encoding": text_custom_encoding,
    "paragraphs": paragraphs,
    "text_styles": text_styles,
    "layers": layers,
}


def build_all(outdir: Path) -> dict[str, Path]:
    """Build every fixture into ``outdir``; return {name: path}."""
    outdir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, build in FIXTURES.items():
        path = outdir / f"{name}.pdf"
        build(path)
        paths[name] = path
    return paths


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "generated"
    for name, path in build_all(target).items():
        print(f"{name:18} {path}")
