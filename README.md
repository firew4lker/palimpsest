# Palimpsest

A focused, open-source PDF editor for Linux: edit and format existing text in place,
delete images and pages, and remove watermarks. Built with Python, PySide6 (Qt 6) and PyMuPDF.

A *palimpsest* is a manuscript page that was scraped clean and written over, with the
earlier writing still faintly visible underneath. Palimpsest does the same to PDF pages:
it rewrites what is already on the page, in the document's own fonts, and leaves
everything else exactly as it was.

- Edit text in place, a line or a whole paragraph (re-wrapped, alignment and styles kept)
- Format selected text: bold, italic, font, size, colour, underline, strikethrough
- Select, delete, move, cut, copy and paste text, images and shapes
- Insert images; resize them, change their opacity and bring them forward or back
- Draw lines, arrows, rectangles, rounded rectangles and ellipses, with outline and fill
  colours, line width and dashes; restyle and resize them later
- Delete, rotate, reorder, insert and extract pages
- Detect and remove watermarks, with a review before anything is removed
- Undo for everything; safe saving that keeps encryption

**[User guide](docs/user-guide.md)**: usage, dependencies, shortcuts, troubleshooting.
[PLAN.md](PLAN.md) describes the design and how each feature works.

## Setup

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
./dist/Palimpsest-0.1.0-x86_64.AppImage --self-test
```

## Troubleshooting

Unexpected errors are shown in a dialog with a report to copy, and logged to
`~/.local/state/palimpsest/Palimpsest/palimpsest.log` (Help ▸ Open Log Folder).

## License

AGPL-3.0-or-later (required by PyMuPDF).
