"""``palimpsest --self-test``: check that a build (e.g. the AppImage) works end to end.

Creates a small PDF, then opens it, checks that installed fonts can be found, edits text
in the original and in a fallback font, formats it, inserts, resizes, fades and reorders
an image, draws, restyles and resizes shapes, adds new text (with fallback characters),
deletes an image and a page, saves, and reads the result back. Prints one line per check;
returns 0 if all pass. Uses no Qt, so it shows what the PDF/font stack can do on its own.
"""

from __future__ import annotations

import os
import sys
import tempfile
import traceback
from collections.abc import Callable
from pathlib import Path

import pymupdf

from palimpsest.core import fonts, objects, pages, text_edit
from palimpsest.core.session import DocumentSession


def _make_pdf(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Self test line", fontsize=14, fontname="helv")
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
    pix.set_rect(pix.irect, (200, 40, 40))
    page.insert_image(pymupdf.Rect(72, 150, 136, 214), pixmap=pix)
    doc.new_page().insert_text((72, 100), "Second page", fontsize=14)
    doc.save(path)


def run(folder: Path | None = None, out: Callable[[str], None] = print) -> int:
    folder = Path(folder or tempfile.mkdtemp(prefix="palimpsest-selftest-"))
    source, saved = folder / "selftest.pdf", folder / "selftest-edited.pdf"
    failures = 0
    state: dict = {}

    def check(name: str, step: Callable[[], object]) -> None:
        nonlocal failures
        try:
            detail = step()
            out(f"ok    {name}" + (f" ({detail})" if detail else ""))
        except Exception:  # noqa: BLE001 - report every failure and keep going
            failures += 1
            out(f"FAIL  {name}\n" + traceback.format_exc())

    def find(session, text):
        return next(o for o in objects.text_objects(session, 0) if o.text == text)

    def open_doc():
        _make_pdf(source)
        state["s"] = DocumentSession.open(source)
        return f"{state['s'].page_count} pages"

    def edit_same_font():
        s = state["s"]
        text_edit.replace_text(s, find(s, "Self test line"), "Self test passed")
        assert "Self test passed" in s.doc[0].get_text()

    def edit_fallback():
        s = state["s"]
        plan = text_edit.replace_text(s, find(s, "Self test passed"), "Self test ΑΒΓ ✓")
        assert "Self test ΑΒΓ ✓" in s.doc[0].get_text(), s.doc[0].get_text()
        return "fallback: " + ", ".join(plan.substitutes)

    def format_text():
        import dataclasses
        from palimpsest.core import formatting
        s = state["s"]
        obj = find(s, "Self test ΑΒΓ ✓")
        line = text_edit.read_line(s, obj)
        formats = [dataclasses.replace(f, bold=True, underline=True) if i < 4 else f
                   for i, f in enumerate(formatting.line_formats(line))]
        plan = text_edit.replace_text(s, obj, line.text, formats=formats)
        again = formatting.line_formats(text_edit.read_line(s, find(s, line.text)))
        assert again[0].bold and again[0].underline and not again[-1].bold, again
        return ", ".join(plan.notes) or "bold"

    def image_tools():
        from palimpsest.core import placement
        s = state["s"]
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 32, 16), False)
        pix.set_rect(pix.irect, (40, 120, 200))
        jpeg = pix.tobytes("jpeg")
        [image] = placement.insert_image(s, 0, jpeg, (110, 95))     # over the text
        assert s.doc.xref_stream_raw(image.xref) == jpeg
        x0, y0, x1, y1 = image.display_bbox
        [image] = placement.resize_objects(s, [image], (x0, y0, x1 + 24, y1 + 12))
        [image] = placement.set_opacity(s, [image], 0.5)
        [image] = placement.arrange(s, [image], placement.Arrange.BACK)
        assert placement.opacity_of(s, [image]) == 0.5
        for _ in range(4):
            s.undo()
        assert len(s.doc[0].get_images()) == 1
        return "insert, resize, opacity, send to back"

    def shape_tools():
        from palimpsest.core import drawing, shapes
        s = state["s"]
        style = shapes.Style(stroke=(0.8, 0.1, 0.1), width=2, heads="end")
        [arrow] = drawing.draw_shape(s, 0, shapes.Shape(shapes.LINE, (72, 300), (200, 340),
                                                        style))
        [box] = drawing.draw_shape(s, 0, shapes.Shape(
            shapes.ROUNDED, (250, 280), (380, 360),
            shapes.Style(stroke=(0, 0, 0), fill=(1, 0.9, 0.3), width=3, dash="dash")))
        [box] = drawing.restyle(s, [box], fill=(0.6, 0.8, 1.0))
        [box] = drawing.resize_shape(s, box, (250, 280, 450, 400))
        assert box.shape.style.width == 3 and len(arrow.parts) == 1
        listed = [o for o in objects.page_objects(s, 0) if o.shape is not None]
        assert len(listed) == 2, listed
        s.undo()
        s.undo()
        return "arrow, rounded rectangle, restyle, resize"

    def add_text():
        from palimpsest.core import new_text
        s = state["s"]
        added = new_text.insert_text(s, 0, (72, 450), "Added text ΑΒΓ ✓\nsecond line")
        assert [o.text for o in added] == ["Added text ΑΒΓ ✓", "second line"], added
        x0, y0, _x1, _y1 = added[0].display_bbox
        assert abs(x0 - 72) < 0.5 and abs(y0 - 450) < 0.5, added[0].display_bbox
        return "two lines, Helvetica with fallback"

    def delete_image():
        s = state["s"]
        image = objects.image_objects(s, 0)[0]
        objects.delete_objects(s, [image])
        assert not s.doc[0].get_images()

    def delete_page():
        pages.delete_pages(state["s"], [1])
        assert state["s"].page_count == 1

    def save_and_reopen():
        state["s"].save(saved)
        state["s"].save()                 # over the open file, which Windows may refuse
        state["s"].close()
        with pymupdf.open(saved) as doc:
            assert doc.page_count == 1
            assert "Self test ΑΒΓ ✓" in doc[0].get_text()
            assert "Added text ΑΒΓ ✓\nsecond line" in doc[0].get_text()
            doc[0].get_pixmap(dpi=72)
        return str(saved)

    def system_fonts():
        # The frozen build must not hand its own libraries to fc-match and fc-list.
        bundle = getattr(sys, "_MEIPASS", None)
        if bundle:
            path = os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep)
            assert os.path.normpath(bundle) not in map(os.path.normpath, filter(None, path)), \
                "the bundle's libraries are on LD_LIBRARY_PATH for child processes"
        # The standard PDF families are always listed; count only the installed ones.
        families = set(fonts.installed_families()) - fonts.STANDARD_FAMILIES
        assert families, "no installed fonts found" + (
            "" if sys.platform == "win32" else " (is fontconfig installed?)")
        return f"{len(families)} font families"

    for name, step in [("open", open_doc), ("installed fonts", system_fonts),
                       ("edit text, same font", edit_same_font),
                       ("edit text, fallback font", edit_fallback),
                       ("format text", format_text), ("image tools", image_tools),
                       ("shape tools", shape_tools), ("add text", add_text),
                       ("delete image", delete_image), ("delete page", delete_page),
                       ("save and reopen", save_and_reopen)]:
        check(name, step)
        if failures and name == "open":
            break
    out("self-test passed" if not failures else f"self-test FAILED ({failures})")
    return 1 if failures else 0
