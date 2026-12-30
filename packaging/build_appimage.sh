#!/usr/bin/env bash
# Build Palimpsest-<version>-x86_64.AppImage in dist/.
#
# Needs: the project's venv with PyInstaller (pip install -e ".[package]"), and
# appimagetool + the type2 AppImage runtime. Those two are downloaded once into
# build/tools/ from the official AppImage GitHub releases (or put them there yourself).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
TOOLS="$ROOT/build/tools"
APPDIR="$ROOT/build/AppDir"
VERSION="$("$PYTHON" -c 'import sys; sys.path.insert(0, "src"); import palimpsest; print(palimpsest.__version__)')"
ARCH="$(uname -m)"
OUT="$ROOT/dist/Palimpsest-$VERSION-$ARCH.AppImage"

cd "$ROOT"
mkdir -p "$TOOLS" dist
for tool in "appimagetool-$ARCH.AppImage:https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-$ARCH.AppImage" \
            "runtime-$ARCH:https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-$ARCH"; do
    name="${tool%%:*}"; url="${tool#*:}"
    if [[ ! -s "$TOOLS/$name" ]]; then
        echo "Downloading $name…"
        curl -fL --retry 3 -o "$TOOLS/$name" "$url"
    fi
done
chmod +x "$TOOLS/appimagetool-$ARCH.AppImage"

echo "Freezing with PyInstaller…"
"$PYTHON" -m PyInstaller --noconfirm --log-level WARN \
    --distpath build/dist --workpath build/pyinstaller packaging/palimpsest.spec

echo "Assembling AppDir…"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/lib" "$APPDIR/usr/share/applications" \
         "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
         "$APPDIR/usr/share/icons/hicolor/256x256/apps" "$APPDIR/usr/share/metainfo"
cp -a build/dist/palimpsest "$APPDIR/usr/lib/palimpsest"
cp packaging/palimpsest.desktop "$APPDIR/palimpsest.desktop"
cp packaging/palimpsest.desktop "$APPDIR/usr/share/applications/"
cp src/palimpsest/resources/palimpsest.svg "$APPDIR/usr/share/icons/hicolor/scalable/apps/"
# The AppImage's own icon (.DirIcon) must be a PNG: file managers and thumbnailers
# can't be expected to read SVG. Rendered from the SVG with Qt (no extra tools).
QT_QPA_PLATFORM=offscreen "$PYTHON" - "$APPDIR/palimpsest.png" <<'RENDER'
import sys
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
app = QGuiApplication(sys.argv[:1])
image = QImage(256, 256, QImage.Format.Format_ARGB32)
image.fill(Qt.GlobalColor.transparent)
painter = QPainter(image)
painter.setRenderHint(QPainter.RenderHint.Antialiasing)
QSvgRenderer("src/palimpsest/resources/palimpsest.svg").render(painter)
painter.end()
if not image.save(sys.argv[1], "PNG"):
    sys.exit("could not write the PNG icon")
RENDER
cp "$APPDIR/palimpsest.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/palimpsest.png"
cp packaging/palimpsest.metainfo.xml "$APPDIR/usr/share/metainfo/palimpsest.appdata.xml"
ln -s palimpsest.png "$APPDIR/.DirIcon"
cat > "$APPDIR/AppRun" <<'APPRUN'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/lib/palimpsest/palimpsest" "$@"
APPRUN
chmod +x "$APPDIR/AppRun"

echo "Packing $OUT…"
rm -f "$OUT"
ARCH="$ARCH" APPIMAGE_EXTRACT_AND_RUN=1 "$TOOLS/appimagetool-$ARCH.AppImage" --no-appstream \
    --runtime-file "$TOOLS/runtime-$ARCH" "$APPDIR" "$OUT"
echo "Built $OUT ($(du -h "$OUT" | cut -f1))"
