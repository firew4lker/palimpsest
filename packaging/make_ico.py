"""Write the application icon as a Windows .ico file: make_ico.py OUTPUT"""

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QGuiApplication, QIcon

SVG = Path(__file__).resolve().parents[1] / "src/palimpsest/resources/palimpsest.svg"
SIZES = (16, 24, 32, 48, 64, 128, 256)

app = QGuiApplication(["make_ico", "-platform", "offscreen"])
images = []
for size in SIZES:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    QIcon(str(SVG)).pixmap(size, size).save(buffer, "PNG")
    images.append(bytes(data))
header, offset = struct.pack("<HHH", 0, 1, len(SIZES)), 6 + 16 * len(SIZES)
for size, png in zip(SIZES, images):
    header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset)
    offset += len(png)
Path(sys.argv[1]).write_bytes(header + b"".join(images))
