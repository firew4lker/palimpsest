"""Finding installed fonts on Windows, which has no fontconfig.

Does the job of ``fc-match`` and ``fc-list`` for :mod:`palimpsest.core.fonts`: lists the
installed families and ranks the faces that best match a family, style and characters.
Fonts come from the registry and the two font folders (for all users, and for the
current user); fontTools reads their names. The index is built once, on first use (one
or two seconds with a few hundred fonts), so the application starts it in the background.
"""

from __future__ import annotations

import functools
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

FONT_SUFFIXES = (".ttf", ".otf", ".ttc")
_REGISTRY_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"

# The first family is the default: what an unknown family name matches.
_SANS = ("Arial", "Segoe UI", "Tahoma", "Verdana", "Calibri")
_SERIF = ("Times New Roman", "Cambria", "Georgia")
_MONO = ("Courier New", "Consolas", "Lucida Console")
# Tried next when characters are asked for, before every other installed font: symbols,
# then the usual fonts for Chinese, Japanese and Korean.
_BROAD = ("Segoe UI Symbol", "Cambria Math", "Microsoft YaHei", "Yu Gothic", "Meiryo",
          "Malgun Gothic", "Microsoft JhengHei", "MS Gothic", "SimSun")
_GENERIC = {"sans": _SANS, "sansserif": _SANS, "serif": _SERIF, "monospace": _MONO}
# Families Windows doesn't have, and its own fonts with the same metrics.
_ALIASES = {
    "helvetica": "Arial", "arimo": "Arial", "liberationsans": "Arial",
    "nimbussans": "Arial", "times": "Times New Roman", "tinos": "Times New Roman",
    "liberationserif": "Times New Roman", "nimbusroman": "Times New Roman",
    "courier": "Courier New", "cousine": "Courier New", "liberationmono": "Courier New",
    "nimbusmono": "Courier New", "carlito": "Calibri", "caladea": "Cambria",
}


@dataclass(frozen=True)
class Face:
    family: str
    style: str
    path: str
    index: int                  # face number in a collection (.ttc)
    weight: int                 # 400 regular, 700 bold
    width: int                  # 5 normal
    italic: bool
    keys: frozenset[str]        # every name the family goes by, see _key

    def distance(self, bold: bool, italic: bool) -> tuple:
        """How far this face is from the wanted style (smaller is closer)."""
        return (self.italic != italic, (self.weight >= 600) != bold,
                abs(self.weight - (700 if bold else 400)), abs(self.width - 5),
                self.index, self.path)


def _key(name: str) -> str:
    return "".join(ch for ch in name.casefold() if ch.isalnum())


def _font_files() -> Iterator[str]:
    """Installed font files: those in the registry (some are outside the font
    folders), then any others in the font folders."""
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    folders = [system]
    if os.environ.get("LOCALAPPDATA"):
        folders.append(Path(os.environ["LOCALAPPDATA"], "Microsoft", "Windows", "Fonts"))
    found = [system / name for name in _registered_fonts()]   # (absolute names stay so)
    for folder in folders:
        try:
            found += sorted(folder.iterdir())
        except OSError:
            continue
    seen = set()
    for path in found:
        name = os.path.normcase(path)
        if name.endswith(FONT_SUFFIXES) and name not in seen and path.is_file():
            seen.add(name)
            yield str(path)


def _registered_fonts() -> Iterator[str]:
    try:
        import winreg
    except ImportError:         # not on Windows
        return
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, _REGISTRY_KEY) as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    value = winreg.EnumValue(key, i)[1]
                    if isinstance(value, str):
                        yield value
        except OSError:
            continue


def _read_faces(path: str) -> list[Face]:
    from fontTools.ttLib import TTCollection, TTFont

    faces = []
    if path.lower().endswith(".ttc"):
        opened = TTCollection(path, lazy=True)
        fonts = opened.fonts
    else:
        opened = TTFont(path, lazy=True)
        fonts = [opened]
    with opened:
        for index, font in enumerate(fonts):
            names = font["name"]
            family = names.getBestFamilyName()
            if not family:
                continue
            style = names.getBestSubFamilyName() or "Regular"
            os2 = font["OS/2"] if "OS/2" in font else None
            aliases = {_key(record.toUnicode(errors="replace"))
                       for record in names.names if record.nameID in (1, 16)}
            faces.append(Face(
                family=family, style="Regular" if style == "Normal" else style,
                path=path, index=index,
                weight=os2.usWeightClass if os2 else 400,
                width=os2.usWidthClass if os2 else 5,
                italic=bool(font["head"].macStyle & 2)
                or any(word in style.lower() for word in ("italic", "oblique")),
                keys=frozenset(aliases | {_key(family)}) - {""}))
    return faces


_index: tuple[Face, ...] | None = None
_index_lock = threading.Lock()


def installed_faces() -> tuple[Face, ...]:
    global _index
    with _index_lock:           # (the background indexing may still be running)
        if _index is None:
            faces: list[Face] = []
            for path in _font_files():
                try:
                    faces += _read_faces(path)
                except Exception:  # noqa: BLE001 - a damaged font file: do without it
                    continue
            _index = tuple(faces)
    return _index


def index_in_background() -> None:
    """Build the font index now, so the first text edit doesn't wait for it."""
    threading.Thread(target=installed_faces, name="font-index", daemon=True).start()


def families() -> set[str]:
    return {face.family for face in installed_faces()}


@functools.cache
def _coverage(path: str) -> bytes:
    """The characters a font file has, as a bitmap (much smaller than a set). Symbol
    fonts such as Wingdings, which map their own pictures to letters, have none."""
    from fontTools.ttLib import TTFont

    try:
        with TTFont(path, lazy=True, fontNumber=0) as font:
            cmap = font.getBestCmap() or {}
    except Exception:  # noqa: BLE001 - a damaged font file
        return b""
    bits = bytearray(max(cmap, default=0) // 8 + 1)
    for code in cmap:
        bits[code >> 3] |= 1 << (code & 7)
    return bytes(bits)


def _has_characters(face: Face, text: str) -> bool:
    if face.index:
        return False            # PyMuPDF opens only the first face of a collection
    bits = _coverage(face.path)
    return all(ord(ch) >> 3 < len(bits) and bits[ord(ch) >> 3] >> (ord(ch) & 7) & 1
               for ch in text)


def match(family: str, bold: bool, italic: bool, charset: str = "",
          limit: int = 12) -> list[Face]:
    """Installed faces, best match first, like ``fc-match -s``: those of ``family`` (or
    its metric-compatible twin), then of the default family. With ``charset``, only
    faces that have all those characters, looked for in every installed font."""
    key = _key(family)
    wanted = [*_GENERIC.get(key, (family, _ALIASES.get(key, ""))), _SANS[0]]
    if charset:
        wanted += [*_SANS, *_BROAD]
    faces = sorted(installed_faces(), key=lambda face: face.distance(bold, italic))
    result: list[Face] = []

    def add(candidates) -> bool:
        for face in candidates:
            if face not in result and (not charset or _has_characters(face, charset)):
                result.append(face)
                if len(result) >= limit:
                    return True
        return False

    for name in dict.fromkeys(map(_key, wanted)):
        if name and add(face for face in faces if name in face.keys):
            return result
    if charset and not result:
        # Rare characters: the first other font that has them will do.
        add(next(([face] for face in faces if _has_characters(face, charset)), []))
    return result
