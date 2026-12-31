# PyInstaller spec for the AppImage build (see packaging/build_appimage.sh) and the
# Windows build (see packaging/build_windows.ps1).
# Build: pyinstaller --noconfirm --distpath build/dist --workpath build/pyinstaller \
#            packaging/palimpsest.spec
import re
import subprocess
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"
WINDOWS = sys.platform == "win32"

# fontTools imports its table modules lazily, by name.
hidden = (collect_submodules("fontTools.ttLib.tables")
          + ["fontTools.subset", "fontTools.cffLib", "fontTools.agl", "fontTools.misc.eexec"])

# Qt modules the app doesn't use (keeps the AppImage much smaller).
unused_qt = ["Qt3DAnimation", "Qt3DCore", "Qt3DExtras", "Qt3DInput", "Qt3DLogic",
             "Qt3DRender", "QtBluetooth", "QtCharts", "QtDataVisualization", "QtDesigner",
             "QtGraphs", "QtHelp", "QtLocation", "QtMultimedia", "QtMultimediaWidgets",
             "QtNetworkAuth", "QtNfc", "QtOpenGL", "QtOpenGLWidgets", "QtPdf", "QtPdfWidgets",
             "QtPositioning", "QtQml", "QtQuick", "QtQuick3D", "QtQuickControls2",
             "QtQuickWidgets", "QtRemoteObjects", "QtScxml", "QtSensors", "QtSerialBus",
             "QtSerialPort", "QtSpatialAudio", "QtSql", "QtStateMachine", "QtTest",
             "QtTextToSpeech", "QtUiTools", "QtWebChannel", "QtWebEngineCore",
             "QtWebEngineQuick", "QtWebEngineWidgets", "QtWebSockets", "QtWebView",
             "QtHttpServer", "QtCanvasPainter"]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(SRC)],
    datas=[(str(SRC / "palimpsest" / "resources"), "palimpsest/resources")],
    hiddenimports=hidden,
    # Optional imports of the libraries (found because the venv sees system
    # site-packages); none are used by the editor.
    excludes=["tkinter", "pytest", "numpy", "PIL", "matplotlib", "IPython", "scipy",
              "pandas", "sphinx", "alabaster", "babel", "docutils", "jinja2", "Cython",
              "sqlalchemy", "greenlet", "yaml", "psutil", "cryptography", "bcrypt",
              "brotlicffi", "cchardet", "certifi", "sympy", "pygments", "jaraco",
              "setuptools", "pkg_resources", "lxml.html", "lxml.isoschematron",
              *[f"PySide6.{m}" for m in unused_qt]],
    noarchive=False,
)

# Qt plugins: keep what a desktop editor needs (X11/Wayland, SVG/JPEG icons, input
# methods for typing other scripts); drop the host's KDE/GTK integration (it pulls in
# the whole KDE Frameworks) and image formats the editor never reads.
KEEP_PLUGINS = {
    "platforms": {"libqxcb.so", "libqwayland.so", "libqoffscreen.so", "libqminimal.so"},
    "imageformats": {"libqsvg.so", "libqjpeg.so", "libqgif.so", "libqico.so",
                     "libqwebp.so"},   # (WebP images to insert: MuPDF lacks it)
    "iconengines": {"libqsvgicon.so"},
    "platforminputcontexts": {"libcomposeplatforminputcontextplugin.so",
                              "libibusplatforminputcontextplugin.so"},
    "xcbglintegrations": None, "wayland-shell-integration": None,
    "wayland-decoration-client": None, "wayland-graphics-integration-client": None,
}


if WINDOWS:
    KEEP_PLUGINS = {
        "platforms": {"qwindows.dll", "qoffscreen.dll"}, "styles": None,
        "imageformats": {"qsvg.dll", "qjpeg.dll", "qgif.dll", "qico.dll", "qwebp.dll"},
        "iconengines": {"qsvgicon.dll"},
    }
# Libraries that only dropped Windows plugins use, and the software OpenGL (not used).
UNUSED_DLLS = re.compile(r"PySide6/(opengl32sw|Qt6(Qml|Quick|Pdf|VirtualKeyboard|OpenGL)\w*)"
                         r"\.dll", re.I)
# PyMuPDF's layout analysis models and C++ development files: large, never used here.
UNUSED_PYMUPDF = ("pymupdf/layout/resources/", "pymupdf/mupdf-devel/")


def wanted(entry):
    dest = entry[0].replace("\\", "/")
    if WINDOWS and (UNUSED_DLLS.fullmatch(dest) or dest.startswith(UNUSED_PYMUPDF)):
        return False
    marker = "PySide6/plugins/" if WINDOWS else "PySide6/Qt/plugins/"
    if marker not in dest:
        return True
    group, _, name = dest.split(marker, 1)[1].partition("/")
    if group not in KEEP_PLUGINS:
        return False
    keep = KEEP_PLUGINS[group]
    return keep is None or name in keep


def needed(path):
    """Shared libraries an ELF file links against (DT_NEEDED)."""
    out = subprocess.run(["readelf", "-d", path], capture_output=True, text=True).stdout
    return re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out)


def prune_libraries(binaries):
    """Drop top-level shared libraries that only the dropped plugins needed."""
    top = {b[0]: b for b in binaries if "/" not in b[0].replace("\\", "/")}
    roots = [b for b in binaries if b[0] not in top or b[0].startswith("libpython")]
    keep, todo = set(), [b[1] for b in roots]
    while todo:
        for lib in needed(todo.pop()):
            if lib in top and lib not in keep:
                keep.add(lib)
                todo.append(top[lib][1])
    return [b for b in binaries if b[0] not in top or b[0] in keep
            or b[0].startswith("libpython")]


# Fontconfig and FreeType come from the host system (as the AppImage project's
# exclude list recommends): fontconfig must be the system's own to read the system's
# font configuration (an older bundled one misreads newer config files), and the
# system's fontconfig needs a FreeType at least as new as itself. Only Qt uses them,
# for the interface; MuPDF has its own FreeType built in for drawing pages.
# The libraries the host's fontconfig uses must not be older bundled copies either: the
# bundle comes first on the library path, and fontconfig 2.19 fails to load with the
# expat of the build system (Ubuntu 22.04: "undefined symbol XML_GetCurrentLineNumber64").
# The host's zlib, bzip2 and brotli users work with the bundled copies (checked in CI on
# current Arch and Fedora).
HOST_LIBRARIES = {"libfontconfig.so.1", "libfreetype.so.6", "libexpat.so.1"}


def bundled(entry):
    return entry[0].replace("\\", "/").rsplit("/", 1)[-1] not in HOST_LIBRARIES


a.binaries = [b for b in a.binaries if wanted(b) and bundled(b)]
if not WINDOWS:
    a.binaries = prune_libraries(a.binaries)
a.datas = [d for d in a.datas if wanted(d)]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="palimpsest",
          console=False, strip=False, upx=False,
          icon=str(ROOT / "build" / "palimpsest.ico") if WINDOWS else None)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="palimpsest")
if WINDOWS:
    # Also everything in one file, which unpacks itself to a temporary folder when run.
    version = re.search(r'__version__ = "(.+?)"',
                        (SRC / "palimpsest" / "__init__.py").read_text("utf-8"))[1]
    EXE(pyz, a.scripts, a.binaries, a.datas, [], name=f"Palimpsest-{version}-x86_64",
        console=False, strip=False, upx=False,
        icon=str(ROOT / "build" / "palimpsest.ico"))
