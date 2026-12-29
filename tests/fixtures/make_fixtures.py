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
