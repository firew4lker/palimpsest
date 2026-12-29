# PDF Editor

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
.venv/bin/python -m pdfeditor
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

## License

AGPL-3.0-or-later (required by PyMuPDF).
