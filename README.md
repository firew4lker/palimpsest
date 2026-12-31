# Palimpsest

[![Build](https://github.com/firew4lker/palimpsest/actions/workflows/build.yml/badge.svg)](https://github.com/firew4lker/palimpsest/actions/workflows/build.yml)

A focused, open-source PDF editor for Linux and Windows: edit and format existing text in place,
insert images and draw shapes, delete images and pages, and remove watermarks. Built
with Python, PySide6 (Qt 6) and PyMuPDF.

![Palimpsest with a two-page document: an arrow and a rounded rectangle drawn on the
page, the rectangle selected with its handles and its style on the Shapes toolbar](docs/screenshots/main.png)

## Why "Palimpsest"?

A **palimpsest** (from the Greek *palímpsēstos*, "scraped again") is a manuscript page
that was scraped clean and written over. Parchment was expensive, so medieval scribes
rubbed out old texts and wrote new ones on the same page. The erasing was never perfect:
the earlier writing often survives faintly underneath, and scholars have recovered lost
works from under later texts, such as the Archimedes Palimpsest, a prayer book written
over a copy of Archimedes' treatises.

Palimpsest does to PDF files what those scribes did to parchment: it **changes what is
written on an existing page instead of making a new one**.

- **The page stays the same page.** Your PDF is never converted to another format and
  back. Palimpsest removes exactly the glyphs, images or shapes you choose from the
  page's own content and writes the new text in their place; everything else stays as
  it was.
- **The original hand is kept.** Edited text is written in the font the document already
  uses, at the same size, colour and spacing. Only characters that font lacks come from
  a similar installed font.
- **Scraping clean.** Deleted images, text, pages and watermarks really leave the file
  when you save.
- **What lies beneath.** While you edit, the editor is slightly see-through, so the
  original text shows faintly underneath, like the old writing on a palimpsest page.

## Screenshots

**Editing a paragraph:** the text is re-wrapped as you type, in the document's own font,
and the formatting bar makes a selection bold, italic, underlined, another font, size or
colour.

![Editing a paragraph of a newsletter, with one word made bold and the formatting bar
above the editor](docs/screenshots/edit-paragraph.png)

**Removing watermarks:** Palimpsest finds watermarks (repeated, rotated, transparent
text and images, watermark layers and stamps) and shows each page before and after,
so you decide what goes.

![The Remove Watermarks dialog: a "DRAFT" watermark found on both pages, with the page
shown before and after removal](docs/screenshots/watermarks.png)

## Features

- Edit text in place, a line or a whole paragraph (re-wrapped, alignment and styles kept)
- Format selected text: bold, italic, font, size, colour, underline, strikethrough
- Add new text: a line where you click or a wrapping box you drag, in any font, size,
  colour and alignment; plain text pasted from other applications too
- Select, delete, move, cut, copy and paste text, images and shapes
- Insert images; resize them, change their opacity and bring them forward or back
- Draw lines, arrows, rectangles, rounded rectangles and ellipses, with outline and fill
  colours, line width and dashes; restyle and resize them later
- Delete, rotate, reorder, insert and extract pages
- Detect and remove watermarks, with a review before anything is removed
- Undo for everything; safe saving that keeps encryption

**[User guide](docs/user-guide.md)**: usage, dependencies, shortcuts, troubleshooting.
[PLAN.md](PLAN.md) describes the design and how each feature works.

## Download

Get the AppImage from the [Releases](https://github.com/firew4lker/palimpsest/releases)
page, or the latest build from [Actions](https://github.com/firew4lker/palimpsest/actions/workflows/build.yml)
(open a run, then *Palimpsest-AppImage* under Artifacts). Then:

```bash
chmod +x Palimpsest-*-x86_64.AppImage
./Palimpsest-*-x86_64.AppImage
```

It is built on Ubuntu 22.04 and runs on that and newer distributions.

### Arch Linux

The repository has two PKGBUILDs; install one of them (they conflict). First:

```bash
git clone https://github.com/firew4lker/palimpsest.git
```

**`palimpsest-bin`** installs the AppImage of the latest release, unpacked into
`/opt/palimpsest` (no FUSE needed). It has its own libraries, so it isn't affected by
the FreeType bug below:

```bash
cd palimpsest/packaging/arch-bin
makepkg -si
```

**`palimpsest-git`** builds the latest source with Arch's own Python packages and runs
the tests. Run it again to update to the latest source:

```bash
cd palimpsest/packaging/arch
makepkg -si
```

Start Palimpsest from your application menu, or with `palimpsest file.pdf`.

FreeType 2.15.0, which Arch currently ships, has a bug that makes MuPDF draw text
rotated near 45°, 135°, 225° or 315° (such as diagonal watermarks) as large black
shapes. `palimpsest-git` shows it on screen until Arch's `freetype2` has the fix
(upstream commit 05f343a). Saved files are not affected, and `palimpsest-bin` and the
AppImage, which have their own FreeType, draw the text correctly.

### Windows

Releases include `Palimpsest-<version>-x86_64.exe`, one file with everything inside: no
installation and no Python needed, just run it (it unpacks itself to a temporary folder,
so it takes a few seconds to start). It isn't code-signed, so Windows SmartScreen may
warn about an unknown publisher: **More info ▸ Run anyway**. The latest build is also on
[Actions](https://github.com/firew4lker/palimpsest/actions/workflows/build.yml), as
*Palimpsest-Windows* under Artifacts.

From source, with Python 3.12 or newer installed, in PowerShell in the project folder:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e .
.venv\Scripts\palimpsest.exe
```

`palimpsest.exe` opens no console window, so you can make a shortcut to it, or pass it a
PDF to open. To build an app that runs on PCs without Python:

```powershell
.venv\Scripts\python -m pip install -e ".[package]"
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

This writes `dist\Palimpsest-<version>-x86_64.exe`, a single file to copy anywhere, and
the folder `dist\Palimpsest`, which starts faster but must be kept together.

Run the tests with `pip install -e ".[dev]"` and `python -m pytest`. The
sections below are for Linux.

## Setup (from source)

```bash
python -m venv .venv --system-site-packages
.venv/bin/pip install -e ".[dev]"
```

## Run

```bash
.venv/bin/python -m palimpsest
```

## Test

```bash
.venv/bin/python -m pytest
```

Test PDFs are generated on the fly. To write them to `tests/fixtures/generated/` for
manual inspection:

```bash
.venv/bin/python tests/fixtures/make_fixtures.py
```

## Build the AppImage

```bash
.venv/bin/pip install -e ".[package]"
./packaging/build_appimage.sh
```

This writes `dist/Palimpsest-<version>-x86_64.AppImage`. The first build downloads
`appimagetool` and the AppImage runtime from the official AppImage GitHub releases into
`build/tools/`. The AppImage bundles the system's Qt and Python libraries, so it runs on
distributions at least as new as the one it was built on (build on an older distribution
for wider compatibility). Check a build with:

```bash
./dist/Palimpsest-0.2.0-x86_64.AppImage --self-test
```

## Troubleshooting

Unexpected errors are shown in a dialog with a report to copy, and logged to
`~/.local/state/palimpsest/Palimpsest/palimpsest.log`, on Windows
`%LOCALAPPDATA%\palimpsest\Palimpsest\State\palimpsest.log` (Help ▸ Open Log Folder).

## License

Palimpsest is free software under the [GNU Affero General Public License v3.0 or
later](LICENSE) (AGPL-3.0-or-later). The AGPL is required by PyMuPDF, which Palimpsest is
built on; it lets you use, study, change and share the program, as long as changed
versions you distribute or offer over a network are shared under the same terms.
