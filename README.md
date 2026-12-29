# Palimpsest

A focused, open-source PDF editor for Linux: edit existing text in place, delete
images and pages, and remove watermarks. Built with Python, PySide6 (Qt 6) and PyMuPDF.

See [PLAN.md](PLAN.md) for the design and roadmap.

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
