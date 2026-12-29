# PDF Editor — Project Plan

A focused, open-source (AGPL-3.0) PDF editor for Linux, inspired by Master PDF Editor 4,
covering only the editing features that matter for this project.

## 1. Goals

| # | Feature | Priority |
|---|---------|----------|
| G1 | View PDFs: page canvas, zoom, scroll, thumbnail sidebar | Must |
| G2 | Page operations: delete, reorder (drag & drop), rotate, extract/insert from another PDF | Must |
| G3 | Select and delete images (this page / every page where the same image appears) | Must |
| G4 | Detect and remove watermarks | Must |
| G5 | Edit existing text in place: words and single lines | Must |
| G6 | Select and delete vector graphics and text blocks | Should |
| G7 | Multi-line / paragraph editing with re-wrap | Could (later) |
| G8 | Undo/redo for every operation; Save / Save As | Must |

### Non-goals
Form creation/filling, form JavaScript, digital signatures, OCR, annotation authoring,
and printing beyond what Qt provides out of the box. The architecture should not *prevent*
adding them later, but no work goes into them now.

## 2. Technology stack

| Layer | Choice | Why |
|-------|--------|-----|
| Language | Python 3 (3.12+) | Fast development; all needed libraries have bindings |
| GUI | PySide6 (Qt 6) | Native-looking Linux desktop UI, QGraphicsView for the page canvas |
| PDF engine | PyMuPDF (`pymupdf`) | Rendering, text extraction with font/position info, redaction, text insertion, font handling, page ops |
| Low-level PDF | pikepdf (qpdf) | Precise content-stream parsing/rewriting (watermark removal), repair of broken files |
| Font matching | fontconfig (`fc-match`) | Pick a system font that resembles a missing/subsetted font |
| Tests | pytest | Core logic is Qt-free and testable headlessly |
| Packaging (later) | AppImage or Flatpak | Single-file distribution on Linux |

**License:** AGPL-3.0 (required by PyMuPDF; fine for a personal/open-source project).

**Alternative considered (2026-12-29):** Rust + egui + pdfium-render. Rejected because
in-place text editing (the core feature) is much better supported by PyMuPDF, and Python
isn't the performance bottleneck (rendering and parsing run in MuPDF's C code). Rust's
main advantage, a small single-binary distribution, doesn't outweigh that here.

### Environment status (checked 2026-12-29)
- Python 3.14.10 ✔
- PySide6 6.12.1 ✔ (already installed)
- PyMuPDF ✘ not installed
- pikepdf: to be installed

Setup: a virtualenv (`python -m venv .venv --system-site-packages` to reuse the system
PySide6), then `pip install pymupdf pikepdf pytest`. Confirm PyMuPDF wheels exist for
Python 3.14; otherwise use Arch's `python-pymupdf` package.

## 3. Architecture

Two strictly separated layers:

```
┌─────────────────────────── ui/ (PySide6) ───────────────────────────┐
│ MainWindow ─ Toolbar/Menus ─ ThumbnailPanel ─ PageView (canvas)     │
│            ─ InlineTextEditor (overlay) ─ WatermarkDialog            │
└───────────────────────────────┬─────────────────────────────────────┘
                                │ calls commands, observes changes
┌───────────────────────────── core/ (no Qt) ─────────────────────────┐
│ DocumentSession: open / save / snapshot undo-redo / modified state   │
│ PageOps · ObjectModel (hit-testing) · ImageOps · TextEditor          │
│ FontResolver · WatermarkDetector/Remover · ContentStream (pikepdf)   │
└──────────────────────────────────────────────────────────────────────┘
```

- **core/** knows nothing about Qt. Every edit runs inside `DocumentSession.edit(label)`,
  which records one undo step (and rolls back if the edit raises).
- **ui/** renders pages and turns mouse/keyboard input into core operations. After an
  operation, undo or redo, the main window tells the page view and thumbnails to reload.

### Undo/redo
**Snapshot-based**, for every operation. Before each edit the whole document is serialized
with `doc.tobytes(encryption=PDF_ENCRYPT_KEEP)` and pushed onto the undo stack. Undo and redo
swap the live document for a snapshot (reopened from bytes and re-authenticated).
- Cost: about 0.1 s for a 500-page text PDF and 0.16 s for a 130 MB image PDF, because streams
  are copied as they are. Reopening from bytes takes about 1 ms.
- Limits: at most 100 steps and 1 GB of snapshots in total; the oldest steps are dropped
  first, and the most recent step is always kept.
- "Modified" is tracked by state ids, so undoing back to the saved state clears the `*`.
- Operations that go through pikepdf (content-stream edits) use the same mechanism.

PyMuPDF's built-in journalling was tried and **rejected** (2026-12-29): while it is
enabled, some read-only calls modify the document internally and fail outside a journal
operation. For example, `get_text()` on a rotated page raises "Can't alter an object
other than in an operation", and later phases depend on text extraction.

### Saving
- **Save:** full rewrite with garbage collection and compression (`garbage=3, deflate=True`)
  so that deleted images and fonts are really gone from the file, not just hidden.
  The file is written to a temporary file next to the target and renamed into place, so a
  failed save never damages the original; file permissions are kept. Afterwards the live
  document is reopened from the saved file, and undo history is kept.
- **Save As:** same, to a new path.
- Encrypted PDFs: prompt for the password on open; saving keeps the original encryption
  and passwords (`PDF_ENCRYPT_KEEP`). An option to remove encryption may come later.

### Folder layout
```
PDF Editor/
├── PLAN.md
├── pyproject.toml
├── src/pdfeditor/
│   ├── __main__.py            # `python -m pdfeditor file.pdf`
│   ├── app.py                 # QApplication setup
│   ├── core/
│   │   ├── session.py         # DocumentSession, commands, undo/redo
│   │   ├── pages.py           # delete / move / rotate / insert pages
│   │   ├── objects.py         # page object model + hit-testing (text, images, drawings)
│   │   ├── images.py          # image deletion
│   │   ├── text_edit.py       # in-place text replacement
│   │   ├── fonts.py           # embedded-font extraction, glyph coverage, fallback matching
│   │   ├── watermarks.py      # detection strategies + removal
│   │   └── content_stream.py  # pikepdf-based operator-level editing
│   └── ui/
│       ├── main_window.py
│       ├── page_view.py       # QGraphicsView canvas, zoom, selection overlays
│       ├── thumbnails.py      # sidebar with drag & drop reordering
│       ├── text_overlay.py    # inline editor positioned over the PDF text
│       └── dialogs/           # watermark review, password, preferences
└── tests/
    ├── fixtures/make_fixtures.py   # generates test PDFs programmatically
    └── test_*.py
```

> The existing `master-pdf-editor-4/` folder is a proprietary binary distribution. It's
> used only as a **UX reference**. None of its files (fonts, stamps, templates,
> translations) go into this project, and it will be excluded from git (`.gitignore`).

## 4. Key technical approaches

### 4.1 Rendering and the page canvas
- `page.get_pixmap(matrix=zoom × devicePixelRatio)` → `QImage` → `QGraphicsPixmapItem`.
- Render only visible pages plus one page ahead and behind; LRU cache of rendered pages.
- Start with rendering on the UI thread (simple); move it to a worker thread with its own
  `fitz.Document` handle if large files feel slow (PyMuPDF documents are not thread-safe).
- PDF coordinates ↔ screen coordinates go through one transform helper (handles zoom and
  page rotation) so hit-testing and overlays always line up.

### 4.2 Object model and selection
For the current page, build a list of selectable objects:
- **Text:** spans/lines from `page.get_text("rawdict")` (font name, size, flags, colour,
  origin/baseline, bbox, per-character boxes).
- **Images:** `page.get_image_info(xrefs=True)` (bbox, xref, transform).
- **Vector drawings:** `page.get_drawings()` (paths with bounding rects).

Click → topmost object under the cursor; Tab cycles through overlapping objects; a
rubber-band drag selects several. Selection is drawn as overlay rectangles.

### 4.3 Deleting images
- Redaction restricted to images: `add_redact_annot(bbox)` then
  `apply_redactions(images=REMOVE, graphics=NONE, text=NONE)`. Text and graphics under the
  image are untouched.
- When the same image xref appears on several pages (logos, background images), offer
  "delete on all N pages".
- Full save with garbage collection removes the image data from the file.

### 4.4 Deleting pages and other page operations
Directly with PyMuPDF: `delete_page(s)`, `move_page`, `set_rotation`, `insert_pdf` (from
another file), `select` (bulk reorder). The thumbnail panel supports multi-select, Delete
key, and drag-and-drop reordering.

### 4.5 In-place text editing (core feature)
**Flow:**
1. The user double-clicks text. The containing **line** is selected; the span under the
   cursor sets the style.
2. An inline editor (`text_overlay.py`) appears exactly over the line, styled to match:
   same size, colour, and the closest font available to Qt. A faint render of the original
   stays visible for alignment.
3. On commit:
   a. **Remove original glyphs:** a redaction over the line's (slightly shrunk) bbox with
      `text=REMOVE, images=NONE, graphics=NONE`, so backgrounds, lines and images survive.
   b. **Pick a font** (`fonts.py`):
      - Extract the embedded font (`doc.extract_font(xref)`).
      - If it isn't a subset, or the subset contains every glyph the new text needs
        (`Font.has_glyph`), reuse it, which is pixel-identical.
      - Otherwise fall back to a system font matched by family name and bold/italic/serif
        flags through `fc-match`, and show a small "font substituted" indicator.
   c. **Write the new text** with `page.insert_text` at the original baseline origin,
      same size, colour, and rotation (taken from the line direction).
   d. **Fit option:** if the new text is wider than the original, offer
      keep-overflow / shrink-to-fit / condense (character spacing).
4. The whole thing is one undo step.

**Known hard cases (detect and warn, don't silently mangle):**
- Redaction removes *every* character whose box overlaps the rectangle. Use tight
  per-character boxes and verify afterwards (re-extract and compare) that neighbouring
  text survived.
- Type3 fonts and fonts without a usable Unicode mapping: editing is disabled for those
  spans, with an explanation.
- Rotated or skewed text: supported for 90° multiples first; arbitrary angles later.
- Kerning, ligatures (ﬁ, ﬂ), right-to-left and CJK scripts: best-effort; check with fixtures.

**Later (G7) — paragraph editing:** group lines into blocks (shared left edge, line pitch,
font), edit the block in a multi-line editor, re-wrap with `page.insert_htmlbox` or our
own line breaker using the font's glyph widths.

### 4.6 Watermark detection and removal
`watermarks.py` runs several detectors and shows the results in a **review dialog** with
thumbnails and before/after previews. Nothing is removed until the user confirms.

| Kind | Detection | Removal |
|------|-----------|---------|
| Watermark/Stamp annotations | `page.annots()` of type Watermark, Stamp, or FreeText repeated on many pages | `page.delete_annot` |
| Tagged artifacts | Content-stream marked content `/Artifact <</Subtype /Watermark>>` (pikepdf) | Drop the `BDC … EMC` block from the stream |
| Optional content (layers) | OCGs named like "Watermark" | Remove the layer's content, or just turn it off |
| Shared Form XObject | Same XObject drawn on ≥ 50% of pages, often semi-transparent or rotated | Remove its `Do` operator on each page |
| Repeated text | Same string at roughly the same position on ≥ 50% of pages, often large/rotated/light | Text redaction per page (as in 4.5a) |
| Repeated image | Same image xref at the same bbox on many pages | Image deletion (4.3) |
| Pixels inside a scanned image | — | **Not supported** (would need image inpainting) |

Manual fallback: select any object, then "Delete on all pages where it appears" (matched
by xref, or by text + position).

Content-stream editing (`content_stream.py`): save the fitz document to bytes → open in
pikepdf → `parse_content_stream` / edit operators / `unparse_content_stream` → write back
→ reload into fitz. Undo works through the same snapshots as every other edit (see §3).

## 5. Phases and acceptance criteria

### Phase 0 — Project setup ✔ done
- venv, `pyproject.toml`, package skeleton, `.gitignore`, git repo, pytest running.
- Fixture generator creating test PDFs: plain text, subset fonts, images, shared logo
  images, every watermark type in §4.6, rotated pages, an encrypted file.
- ✅ `pytest` passes; `python -m pdfeditor` opens an empty window.

### Phase 1 — Viewer (G1) ✔ done
- Open file (dialog, command line, drag & drop), continuous scroll, zoom (fit width, fit
  page, Ctrl+wheel), page number box, thumbnail sidebar, recent files.
- ✅ A 500-page PDF opens and scrolls smoothly; thumbnails load lazily.

### Phase 2 — Page operations + save + undo (G2, G8) ✔ done
- Delete / rotate / reorder / insert pages from another PDF; undo/redo; Save / Save As;
  unsaved-changes prompt.
- ✅ Every page op can be undone and redone; the saved file opens correctly in other viewers.

### Phase 3 — Selection and deleting images and graphics (G3, G6)
- Object model + hit-testing; selection overlays; Delete key; "delete on all pages".
- ✅ Deleting an image leaves text and graphics intact; file size drops after save.

### Phase 4 — Watermarks (G4)
- All detectors in §4.6; review dialog with preview; manual "delete everywhere".
- ✅ Every watermark fixture is detected and removed with no collateral damage
  (render comparison of non-watermark regions).

### Phase 5 — In-place text editing (G5)
- Inline editor, font reuse/fallback, fit options, warnings for unsupported fonts.
- ✅ Editing a word in each text fixture gives the expected extracted text; unchanged
  neighbouring text is preserved; original font reused whenever glyphs allow.

### Phase 6 — Polish and packaging
- Preferences, keyboard shortcuts, error reporting, AppImage/Flatpak build.

### Phase 7 (optional) — Paragraph editing (G7)

## 6. Testing strategy
- **Unit tests** on `core/` against generated fixtures, with no GUI.
- **Text round-trip checks:** after an edit, `get_text()` returns the expected string.
- **Render diffs:** render the page before and after an operation; pixels outside the
  edited region must stay (nearly) identical. This catches collateral redaction damage.
- **Real-world corpus:** a local, git-ignored folder of your own PDFs for manual checks
  (scanned docs, Word/LibreOffice exports, LaTeX output, browser "Print to PDF").
- **Validity:** every saved output opens with `qpdf --check` with no errors.

## 7. Risks

| Risk | Impact | Mitigation |
|------|--------|-----------|
| Subset fonts lack glyphs for new text | Substituted font looks slightly different | Reuse when possible, good fc-match fallback, visible indicator |
| Redaction removes overlapping neighbouring text | Collateral damage | Tight boxes, post-edit verification, render-diff tests |
| Watermark heuristics: false positives | Real content removed | Mandatory review dialog with preview; undo |
| Mixing fitz and pikepdf (round-trips) | Slow on large files | Round-trip only for content-stream ops |
| Snapshot undo memory on huge files | High RAM use | 1 GB budget, oldest steps dropped first |
| PyMuPDF API changes between versions | Breakage | Pin a minimum version; wrap PyMuPDF calls inside `core/` |
| Python 3.14 wheel availability | Setup friction | Fall back to the Arch system package |
