"""Make the README screenshots: a made-up two-page newsletter, edited in Palimpsest.

    QT_QPA_PLATFORM=offscreen python docs/screenshots/make_screenshots.py

Writes main.png, edit-paragraph.png and watermarks.png next to this file. The demo
document is generated here; nothing personal goes into it.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

import pymupdf  # noqa: E402
from PySide6.QtCore import QBuffer, QIODevice, QPointF, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

SIZE = (1280, 820)
PARAGRAPHS = [
    "The beds along the south fence are ready for planting. Thanks to everyone who came "
    "on Saturday to move the compost and repair the water butts; the new paths are wide "
    "enough for a wheelbarrow at last.",
    "Seed swap: bring spare seeds in labelled envelopes to the shed on the first Sunday "
    "of the month. Tomatoes, beans and marigolds were the favourites last year, and the "
    "pumpkin patch needs new volunteers.",
    "The tool library is open on Wednesday evenings. Please return forks and spades "
    "clean, and write anything that needs mending on the board by the door.",
]


def _picture() -> bytes:
    image = QImage(480, 300, QImage.Format.Format_RGB32)
    painter = QPainter(image)
    sky = QLinearGradient(0, 0, 0, 300)
    sky.setColorAt(0, QColor("#8ec5ff"))
    sky.setColorAt(1, QColor("#e8f4ff"))
    painter.fillRect(image.rect(), sky)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#ffd34d"))
    painter.drawEllipse(QPointF(380, 70), 38, 38)
    for k, color in enumerate(["#4c9a2a", "#5fb336", "#76c043"]):
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(80 + k * 160, 300), 190, 110)
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data().data())


def make_demo(path: Path) -> None:
    doc = pymupdf.open()
    for number in (1, 2):
        page = doc.new_page()
        if number == 1:
            page.insert_text((60, 90), "Riverside Community Garden", fontsize=24,
                             fontname="hebo", color=(0.15, 0.35, 0.15))
            page.insert_text((60, 116), "Spring newsletter", fontsize=13, fontname="heit",
                             color=(0.35, 0.35, 0.35))
            page.draw_line((60, 130), (535, 130), color=(0.15, 0.35, 0.15), width=1.5)
            y = 160
            for text in PARAGRAPHS:
                box = pymupdf.Rect(60, y, 535, y + 70)
                page.insert_textbox(box, text, fontsize=11, fontname="helv", align=3)
                y += 70
            page.insert_image(pymupdf.Rect(60, 380, 340, 555), stream=_picture())
            page.insert_text((360, 400), "Open days", fontsize=14, fontname="hebo")
            for k, line in enumerate(["Saturday 10:00 to 16:00", "Sunday 10:00 to 13:00",
                                      "Tea and cake in the shed"]):
                page.insert_text((360, 425 + 18 * k), line, fontsize=11, fontname="helv")
        else:
            page.insert_text((60, 90), "Planting calendar", fontsize=20, fontname="hebo",
                             color=(0.15, 0.35, 0.15))
            for k, (month, what) in enumerate([("March", "peas, broad beans, onions"),
                                               ("April", "potatoes, carrots, lettuce"),
                                               ("May", "beans, courgettes, pumpkins")]):
                page.insert_text((60, 130 + 24 * k), month, fontsize=12, fontname="hebo")
                page.insert_text((140, 130 + 24 * k), what, fontsize=12, fontname="helv")
        centre = page.rect.width / 2, page.rect.height / 2
        page.insert_text((centre[0] - 170, centre[1] + 120), "DRAFT", fontsize=150,
                         fontname="hebo", color=(0.85, 0.2, 0.2), fill_opacity=0.18,
                         morph=(pymupdf.Point(*centre), pymupdf.Matrix(35)))
    doc.save(path)


def main() -> None:
    app = QApplication(sys.argv)
    from palimpsest.core import drawing, objects, shapes, watermarks
    from palimpsest.ui.dialogs.watermarks import WatermarkDialog
    from palimpsest.ui.main_window import MainWindow

    folder = Path(tempfile.mkdtemp(prefix="palimpsest-shots-"))
    demo = folder / "newsletter.pdf"
    make_demo(demo)
    window = MainWindow(QSettings(str(folder / "settings.ini"), QSettings.Format.IniFormat))
    window.resize(*SIZE)
    window.show()

    def settle() -> None:
        for _ in range(40):
            app.processEvents()

    window.open_file(demo)
    window.page_view.set_zoom(1.0)
    settle()
    session = window.session

    # 1. Shapes drawn over the page, one selected, with the style controls showing.
    style = shapes.Style(stroke=(0.8, 0.15, 0.1), width=2.5, heads="end")
    drawing.draw_shape(session, 0, shapes.Shape(shapes.LINE, (470, 520), (345, 430), style))
    [box] = drawing.draw_shape(session, 0, shapes.Shape(
        shapes.ROUNDED, (420, 500), (560, 580),
        shapes.Style(stroke=(0.8, 0.15, 0.1), fill=(1.0, 0.95, 0.75), width=2, radius=12)))
    window._after_edit(None)
    window.page_view.set_selection([o for o in objects.page_objects(session, 0)
                                    if o.shape is not None and o.shape.kind == "rounded"])
    window.page_view.set_zoom(0.72)
    settle()
    window.page_view.verticalScrollBar().setValue(0)
    settle()
    window.grab().save(str(HERE / "main.png"))
    window.page_view.set_zoom(1.0)

    # 2. A paragraph being edited, part of it bold, with the formatting bar.
    window.page_view.clear_selection()
    window.page_view.verticalScrollBar().setValue(0)
    settle()
    first = next(o for o in objects.text_objects(session, 0) if o.text.startswith("The beds"))
    window.edit_paragraph(first)
    settle()
    editor = window.page_view.text_overlay.editor
    cursor = editor.textCursor()
    cursor.setPosition(4)
    cursor.setPosition(8, cursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)
    window._format("bold")
    settle()
    window.grab().save(str(HERE / "edit-paragraph.png"))
    window.cancel_text_edit()
    settle()

    # 3. The watermark review dialog.
    candidates = watermarks.detect(session)
    dialog = WatermarkDialog(session, candidates, window)
    dialog.show()
    if dialog.list.count():
        dialog.list.setCurrentRow(0)
    settle()
    dialog.grab().save(str(HERE / "watermarks.png"))
    dialog.close()
    window._ask_save_changes = lambda name: "discard"   # (the demo)
    window.close()
    print("Screenshots in", HERE)


if __name__ == "__main__":
    main()
