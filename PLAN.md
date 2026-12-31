# Palimpsest — Project Plan

A focused, open-source (AGPL-3.0) PDF editor for Linux and Windows, inspired by Master PDF Editor 4,
covering only the editing features that matter for this project.

**The name.** A palimpsest is a manuscript page scraped clean and written over, with the
earlier writing still faintly visible. The app does the same to PDF pages: it rewrites
what is on the page, in the document's own fonts, and leaves the rest untouched. Until
2026-12-29 it was called "PDF Editor". The private keys it writes into PDFs keep the old
`PDFEditor…` prefix, so files edited before the rename keep working.

**Repository:** https://github.com/firew4lker/palimpsest (public since 2026-12-30). CI
builds the AppImage, and tags `v*` publish it as a GitHub release (§4.8).

## 1. Goals

| # | Feature | Priority |
|---|---------|----------|
| G1 | View PDFs: page canvas, zoom, scroll, thumbnail sidebar | Must |
| G2 | Page operations: delete, reorder (drag & drop), rotate, extract/insert from another PDF | Must |
| G3 | Select and delete images (this page / every page where the same image appears) | Must |
| G4 | Detect and remove watermarks | Must |
| G5 | Edit existing text in place: words and single lines | Must |
| G6 | Select and delete vector graphics and text blocks | Should |
| G7 | Multi-line / paragraph editing with re-wrap | Could |
| G8 | Undo/redo for every operation; Save / Save As | Must |
| G9 | Move selected objects (mouse, arrow keys); cut / copy / paste them | Should |
| G10 | Format selected text: bold, italic, font, size, colour, underline | Could |
| G11 | Images: import, resize, stacking order (front/back), transparency | Could |
| G12 | Draw simple shapes: lines, arrows, rectangles, rounded rectangles, ellipses, with colours, line width and fill | Could |
| G13 | Add new text: a line, or a box that wraps, with font, size, colour, styles and alignment | Could |

### Non-goals
Form creation/filling, form JavaScript, digital signatures, OCR, annotation authoring
(an inserted image is page content, not a stamp annotation),
and printing beyond what Qt provides out of the box. The architecture should not *prevent*
adding them later, but no work goes into them now.

## 2. Technology stack

| Layer | Choice | Why |
|-------|--------|-----|
| Language | Python 3 (3.12+) | Fast development; all needed libraries have bindings |
| GUI | PySide6 (Qt 6) | Native-looking Linux desktop UI, QGraphicsView for the page canvas |
| PDF engine | PyMuPDF (`pymupdf`) | Rendering, text extraction with font/position info, MuPDF's content filter (precise object removal), text insertion, font handling, page ops |
| Low-level PDF | pikepdf (qpdf) | Precise content-stream parsing/rewriting (watermark removal), repair of broken files |
| Font matching | fontconfig (`fc-match`); on Windows `core/windows_fonts.py` | Pick a system font that resembles a missing/subsetted font |
| Font files | fontTools | Subset fallback fonts before embedding; Adobe Glyph List; built-in Type1/CFF encodings |
| Tests | pytest | Core logic is Qt-free and testable headlessly |
| Packaging | PyInstaller + appimagetool → AppImage | Single-file distribution on Linux |

**License:** AGPL-3.0 (required by PyMuPDF; fine for a personal/open-source project).

**Alternative considered (2026-12-29):** Rust + egui + pdfium-render. Rejected because
in-place text editing (the core feature) is much better supported by PyMuPDF, and Python
isn't the performance bottleneck (rendering and parsing run in MuPDF's C code). Rust's
main advantage, a small single-binary distribution, doesn't outweigh that here.

### Environment status (checked 2026-12-30)
- Python 3.14.10, PySide6 6.12.1 (system), PyMuPDF 2.3, pikepdf 10.18.4,
  fontTools 4.69.1, in `.venv` (`python -m venv .venv --system-site-packages`, then
  `pip install -e .` plus pytest and pyflakes). PyMuPDF has wheels for Python 3.14.
- The venv's PyMuPDF is the PyPI wheel (its own MuPDF and FreeType). Arch's
  `python-pymupdf` 2.3, installed system-wide for `palimpsest-git`, links the system's
  `libmupdf` 1.28.7 and FreeType 2.15.0 instead (see the FreeType note in §4.8).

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
- Digitally signed PDFs (`DocumentSession.is_signed`: a signature field with a value):
  saving rewrites the whole file, so any change invalidates the signature. Opening one
  shows a notice bar above the page (`ui/notice.py`, with a "Save a Copy…" button for
  Save As); the first save asks, with Cancel as the default. Incremental saving, which
  would keep earlier signatures valid, is not supported.

### Folder layout
```
PDF Editor/                     # the repository folder
├── PLAN.md
├── README.md                  # the name, screenshots, features, downloads, setup
├── LICENSE                    # AGPL-3.0 text
├── pyproject.toml
├── .github/workflows/build.yml  # CI: tests, AppImage, releases (§4.8)
├── docs/user-guide.md         # usage, dependencies, shortcuts, troubleshooting
├── docs/screenshots/          # README screenshots and make_screenshots.py, which
│                              # makes them from a generated demo document
├── src/palimpsest/
│   ├── __main__.py            # `python -m palimpsest file.pdf`
│   ├── app.py                 # QApplication setup, --version, --self-test
│   ├── resources/palimpsest.svg  # app icon (manuscript page, drop-cap P, quill)
│   ├── core/
│   │   ├── session.py         # DocumentSession, commands, undo/redo
│   │   ├── pages.py           # delete / move / rotate / insert pages
│   │   ├── objects.py         # page objects, hit-testing, delete / delete everywhere
│   │   ├── content_filter.py  # precise glyph/image/path removal via MuPDF's filter
│   │   ├── text_edit.py       # in-place line editing: layout, rewrite, verify
│   │   ├── paragraph.py       # paragraph detection, re-wrapping, rewrite
│   │   ├── fonts.py           # font encoders, glyph coverage, fallback fonts,
│   │   │                      # installed faces (bold/italic variants)
│   │   ├── formatting.py      # per-character formats, deriving styled variants
│   │   ├── watermarks.py      # watermark detectors, removal, previews
│   │   ├── placement.py       # move / resize / cut / copy / paste objects, insert
│   │   │                      # images, opacity, stacking order, previews
│   │   ├── shapes.py          # shape geometry, PDF operators, hit-testing, records
│   │   ├── drawing.py         # draw / restyle / resize shapes (their forms)
│   │   ├── content_stream.py  # pikepdf operator editing: marked content, Do,
│   │   │                      # drawing-order insertion points
│   │   └── selftest.py        # end-to-end check of a build (--self-test)
│   └── ui/
│       ├── main_window.py
│       ├── page_view.py       # QGraphicsView canvas, zoom, selection overlays
│       ├── thumbnails.py      # sidebar with drag & drop reordering
│       ├── text_overlay.py    # inline line / paragraph editors over the PDF text
│       ├── format_bar.py      # font, size, B/I/U/S, colour bar over the editors
│       ├── shape_tools.py     # tool icons, shape preview, colour buttons, style
│       │                      # controls and the Shape Style dialog
│       ├── preferences.py     # Preferences (QSettings) and its dialog
│       ├── shortcuts.py       # shortcut overrides, conflicts, shortcuts dialog
│       ├── errors.py          # log file, error dialog, crash detection
│       ├── notice.py          # notice bar above the page (signed documents)
│       └── dialogs/           # watermarks.py (review dialog), image.py (Size,
│                              # Opacity)
├── packaging/                 # .desktop, AppStream metadata, PyInstaller spec,
│   │                          # build_appimage.sh
│   ├── arch/                  # PKGBUILD for palimpsest-git (from source)
│   └── arch-bin/              # PKGBUILD for palimpsest-bin (from the release AppImage)
└── tests/
    ├── fixtures/make_fixtures.py   # generates test PDFs programmatically
    └── test_*.py
```

> A copy of the proprietary Master PDF Editor 4 (`master-pdf-editor-4/`) served only as a
> **UX reference** during development. None of its files (fonts, stamps, templates,
> translations) went into this project or into git, and the copy was deleted on
> 31 December 2026.

## 4. Key technical approaches

### 4.1 Rendering and the page canvas
- `page.get_pixmap(matrix=zoom × devicePixelRatio)` → `QImage` → `QGraphicsPixmapItem`.
- Render only visible pages plus one page ahead and behind; LRU cache of rendered pages.
- Start with rendering on the UI thread (simple); move it to a worker thread with its own
  `fitz.Document` handle if large files feel slow (PyMuPDF documents are not thread-safe).
- PDF coordinates ↔ screen coordinates go through one transform helper (handles zoom and
  page rotation) so hit-testing and overlays always line up.

### 4.2 Object model and selection (`objects.py`)
For each page, a cached list of selectable objects (recomputed after every change):
- **Text lines** from `page.get_text("rawdict")`: text, per-character boxes (for hit-testing)
  and per-glyph **origins** (for deletion).
- **Images** from `page.get_image_info(xrefs=True)`: box, xref (0 = inline image), pixel size.
  MuPDF also lists images drawn by annotations and form fields (e.g. a signature's
  visible stamp). They are not page content and can't be moved or deleted, so on pages
  with annotations only the images that a copy of the page without annotations also
  shows are listed (matched by box and pixel size).
- **Vector drawings** from `page.get_drawings()`: box, fill/stroke type, colours, width.

Each object has its box in unrotated page coordinates (to find it in the content) and in
displayed coordinates (for the page view).

Clicking empty page space where something is drawn on top of the page
(`objects.overlay_at`: a signature stamp, another form field, or an annotation other than
links and popups) explains what it is and why it can't be selected, in a tooltip and the
status bar.

Selection:
- Hover shows a dashed outline. A click selects the best candidate: text first, then the
  smallest object. Unfilled outlines only count near their edges.
- Clicking the same spot again cycles through overlapping objects.
- Ctrl/Shift-click adds or removes; a rubber-band drag on empty space selects everything
  fully inside it; Ctrl+A selects all on the page; Esc deselects.
- Selection is drawn as overlay rectangles that are children of the page item.

### 4.3 Deleting text, images and drawings (`content_filter.py`)
Deletion runs **MuPDF's content-stream filter** (`pdf_filter_page_contents` with a sanitize
filter, the machinery behind its redaction) with Python callbacks that decide per drawing
operation whether to drop it:
- **Glyphs** are matched by their exact origin point (tolerance 0.05 pt), so text that
  overlaps the target is never removed. Removed glyphs are replaced by positioning
  adjustments, so the rest of the line keeps its exact position.
- **Images** are matched by box (0.5 pt); **paths** by box, allowing for half the stroke
  width (1 pt).
- Nested Form XObjects are filtered too. A form shared with other pages is copied first
  (`instance_forms`), so edits stay on the page being edited.
- Unused resources are dropped, so after a save with garbage collection a deleted image's
  data is really gone from the file.
- If any selected object can't be located, the edit raises and is rolled back: nothing is
  ever partially deleted.

**Delete on all pages** (Shift+Del) finds identical objects on every page (images by xref;
text by same string and position within 2 pt; drawings by type, position, colours and
width) and deletes them in one undo step.

Redaction (`apply_redactions`) was tried and **rejected** (2026-12-29): it removes every
character whose box overlaps the redaction area, even a tiny one. Deleting a big rotated
watermark word also deleted the body text underneath.

### 4.4 Deleting pages and other page operations
Directly with PyMuPDF: `delete_page(s)`, `move_page`, `set_rotation`, `insert_pdf` (from
another file), `select` (bulk reorder). The thumbnail panel supports multi-select, Delete
key, and drag-and-drop reordering.

### 4.5 In-place text editing (`text_edit.py`, `fonts.py`)
**Flow (UI):** double-click a text line (or select it and press F2). An inline editor
(`text_overlay.py`, a single-line rich-text QTextEdit in a QGraphicsProxyWidget on the
page, with a format bar above it, §4.5 "Formatting") appears over the line, rotated to its direction, in the closest Qt font at the same size, colour, spacing
and horizontal scale; its slightly see-through background shows the original faintly.
A label above it says "Original font" or "⚠ Font substituted: …" and how much longer
the line got. Enter or a click elsewhere applies; Esc cancels. Open edits are applied
before save, undo, close. Edit ▸ When Edited Text Is Longer: Keep Length / Shrink Font to
Fit / Condense to Fit (remembered). Each edit is one undo step, "Edit text".

**Reading the line:** from `rawdict`, per span: the font resource (matched by name:
exact, then prefix, then any font that can encode the text), the vertical size (from
glyph-box heights), and horizontal scale, character spacing and word spacing (a robust
line fit of glyph gaps against the font's widths; kerning pairs are outliers).

**Applying an edit:**
1. Diff old and new text. The unchanged start stays in the page untouched; from the
   first changed character to the end of the line, glyphs are removed with the content
   filter (§4.3, by origin).
2. Glyphs are rewritten: the new characters advance by the font's widths plus the
   measured spacing; the unchanged end keeps its exact original positions, shifted by
   the change in width (TJ adjustments; spacing written as `Tc`/`Tw` so extraction sees
   words). Colour, opacity (ExtGState), size, `Tz` and direction (`Tm`) are kept.
3. **Font per character** (`fonts.py`):
   - The line's own font when it can draw the character: `font_encoder` reads the
     encoding (Identity-H + ToUnicode; simple fonts: base encoding, Differences,
     ToUnicode, or the embedded Type1/CFF font's built-in encoding) and which glyphs a
     subset really contains (TrueType `glyf`, Type1 CharStrings, CFF charset; codes with
     zero width count as missing). Pixel-identical, adds nothing to the file.
   - Else another font on the line of the same family *and* weight/slant.
   - Else a fallback: a standard PDF font when the original is Helvetica/Times/Courier;
     the installed font of the same family (fontconfig), embedded as a fontTools subset of
     the needed glyphs; a metric-compatible standard font (Arial → Helvetica…); finally
     any installed font that has the characters (searched by charset). Fonts we add carry
     a private `/PDFEditorStandInFor` key naming the original, so later edits go back to
     the original font when it can draw the text.
4. **Placement:** the new text goes into the content stream right after the glyph that
   preceded the removed ones (counted during filtering): inside its text object when
   the next text operator repositions anyway (the line matrix is restored), else after
   the text object. Reading order and stacking order are kept. CTM at that point is
   undone with an inverse `cm`.
5. **Fit:** if the line got longer and Shrink/Condense is chosen, the whole line is
   rewritten and scaled evenly (size or `Tz`) back to its old width, at least 50%.
6. **Verify:** the page is read back along the line's baseline; if the visible
   characters aren't exactly the new text, the edit is rolled back with an error. This
   catches encodings read differently from MuPDF.

**Refused, with an explanation:** Type3 fonts, fonts whose glyphs have no known
characters (no ToUnicode and unknown glyph names), vertical text, and text whose
characters MuPDF reports as unknown.

**Known limitations:**
- The editor shows each character's style, but in an installed Qt font that looks like
  the document's, so spacing in the editor is approximate.
- Retyped characters are not kerned; producers that kern (groff, LibreOffice) shift
  the rest of the line by up to ~0.25 pt.
- Substituted characters depend on installed fonts.

**Paragraph editing (G7, `paragraph.py`):** Edit ▸ Edit Paragraph (Shift+F2, or
Ctrl+double-click) opens a multi-line editor (`ParagraphOverlay`, a rich-text
QTextEdit) over the paragraph. It wraps at the paragraph's width, with the same
alignment, first-line indent and fixed line height (QPlainTextEdit ignores those). Enter
starts a new paragraph; Ctrl+Enter or a click elsewhere applies; Esc cancels. The label
shows the font and any change in the line count. Each edit is one undo step, "Edit
paragraph".
1. **Finding the paragraph** works on cheap line geometry from one `rawdict` extraction.
   From the chosen line, neighbours above and below join while they:
   - run in the same direction, with sizes within 15%;
   - sit one line pitch apart (0.9–2.2 font sizes, and within 15% of the pitch so far);
   - overlap along the line;
   - share the left edge (the first line may be indented up to 6 em), the right edge
     (all but the last line) or the centre.

   A line that ends early, with room for the next line's first word, ends a paragraph.
   Alignment: left edges plus right edges with stretched word spacing means justified;
   otherwise left, then centred, then right.
2. **The text** is the lines joined by spaces. A word broken across lines with a
   hyphen ("sen-" / "tences") becomes one word again; other hyphens at a line end are
   kept, with no space.
3. **Styles:** a character-level diff (`difflib`) of the old and new text gives each
   character the style of the glyph it came from; inserted characters take the style of
   the text before them.
4. **Wrapping:**
   - It is greedy, using the font's widths plus the measured spacing (as in line
     editing), and breaks after spaces and hyphens.
   - Lines keep their old baselines and starts; extra lines continue at the pitch.
   - Justified lines get the remaining space spread over their spaces; the last line of
     each paragraph keeps natural spacing.
   - Centred and right-aligned lines are placed against the centre or the right edge.
5. **Writing:**
   - Lines whose glyphs come out exactly as before stay in the page untouched.
   - The others are removed (content filter, by origin) and written in one block where
     the first one was. This uses line editing's writer and per-character font fallback.
   - Each written line is read back and verified, as in line editing.
6. **Width:** a PDF doesn't record a paragraph's width, so it is the longest line. The
   width of each paragraph we wrap is stored on the page (`/PDFEditorParagraphs`, a JSON
   string: anchor point, direction, width), so a later edit keeps it even when the
   longest line got shorter. Since Phase 8 the entry also lists where each written line
   starts, so the lines stay one paragraph even when a larger word changed their
   spacing; for centred text only the line starts matter.

**Known limitations (paragraphs):**
- A paragraph that grows adds lines below and may overlap what follows; nothing is
  pushed down.
- Shrink/Condense to Fit apply to single lines only.
- Detection relies on regular geometry: lists, drop caps, text in columns with no gap,
  or a paragraph whose last line happens to be full may group wrongly. The editor then
  shows other lines too, and Esc leaves everything as it was.

**Formatting (G10, `formatting.py`, `format_bar.py`):** both editors keep a `Format`
per character (family, bold, italic, size, colour, underline, strike), read from the
text's styles when they open. The format bar and the Format menu (Ctrl+B / Ctrl+I /
Ctrl+U) change the selection, or what is typed next. The editors trigger the menu's
actions themselves: they sit in graphics proxies, which window shortcuts don't reach.
Pressing a bar button doesn't count as clicking away. The bar ignores transformations
(level and unscaled on screen) while the editor turns with its line, so it is placed above
the top-left of the editor and its note *as shown on screen*; anchoring it in the editor's
own rotated frame put it across slanted lines and lines on rotated pages. On apply, the formats go to
`replace_text` / `replace_paragraph` (`formats=`), and changed characters only are
rewritten; an unchanged text with new formats is the undo step "Format text" /
"Format paragraph".
1. **Styles:** `Deriver.derive(style, format)` makes a variant Style of the line (cached
   per line). The face comes from a font on the page with that family and face, then the
   installed face (`fonts.variant_font`, fc-list, exact face) or the base14 face for the
   Helvetica/Times/Courier families, else the nearest face with the rest simulated:
   bold as fill+stroke (`2 Tr`, `w` = 0.03 × size, stroke in the fill colour), italic as
   a slanted text matrix (0.2126). A family that isn't installed falls back to the
   closest installed one. The editor label names the face ("… (installed)", "… (standard
   font)", "bold simulated").
2. **Reading styles back:** render modes from MuPDF's texttrace (`rawdict` doesn't report
   stroking without extra flags), slant from glyph boxes widened by the slant times the
   box height (per glyph: MuPDF merges slanted and upright text of one font into one
   span). So the fakes other programs write (stroked bold, slanted italic, invisible OCR
   text) are recognised and kept on edit.
3. **Underline and strikethrough** are filled bars (offset and thickness relative to the
   size). `objects.find_decorations` finds bars of any producer geometrically: a thin
   axis-aligned rectangle or line under or through a text line, not much longer than
   the text it covers (so table rules aren't taken). Found bars are attached to their
   TEXT object (`PageObject.decorations`) and move, copy and delete with it; they aren't
   listed as drawings. A rewrite removes them and draws them again from the styles.
4. **Size:** a line keeps its baseline; in a paragraph a larger size moves its line and
   the following ones down by what the taller letters need beyond the line gap.

### 4.6 Watermark detection and removal (`watermarks.py`)
Tools ▸ Remove Watermarks (Ctrl+Shift+W) scans the document (progress bar, cancellable) and
opens a **review dialog**: a list of candidates with checkboxes and reasons, plus a
before/after preview of the first affected page with the watermark outlined. Nothing is
removed until the user confirms; removal is one undo step.

"On many pages" means at least half the pages and at least 2.

| Kind | Detection | Ticked by default | Removal |
|------|-----------|-------------------|---------|
| Annotations | Watermark-type; Stamp or FreeText repeated on many pages | Watermark-type and repeated stamps; text boxes unticked | `page.delete_annot` |
| Tagged artifacts | Marked content `/Artifact` with `/Subtype /Watermark`, inline or via a named `/Properties` resource | Yes | Drop the `BDC … EMC` block |
| Layers | OCGs named like watermark / draft / confidential / sample / copy / stamp | Yes | Drop the layer's `/OC` blocks and `Do`s of XObjects with that `/OC` |
| Shared Form XObject | The same form reachable on many pages (outermost shared one reported) | If rotated or semi-transparent inside | Drop page-level `Do`s that only invoke it (through per-page wrapper forms) |
| Repeated text | Same string within 2 pt on many pages | If rotated, large (≥ 30 pt and ≥ 1.8× median), light or transparent; plain header/footer (top/bottom 8%) unticked | Content filter (§4.3) |
| Rotated + large text | On any page, also single-page documents | Yes | Content filter |
| Repeated image | Same xref at the same place on many pages | If transparent, or large (≥ 25%) and centred; logos unticked | Content filter |
| Pixels inside a scanned image | — | — | **Not supported** (would need image inpainting) |

Text and images that a structural candidate removes anyway (letters inside a watermark
layer or form) are not listed twice: each content candidate is checked against a scratch
copy with the structural removals applied. Previews also use a scratch copy, so the real
document is never touched until the user confirms.

Manual fallback (built in Phase 3): select any object, then Edit ▸ Delete on All Pages.

**Content-stream editing** (`content_stream.py`) handles what the content filter can't see:
marked-content blocks and XObject invocations. Page contents are parsed with pikepdf
(`parse_content_stream`); inside a removed range painting is dropped but graphics-state
operators (`q`/`Q`, `cm`, colours, text state outside text objects) are kept, so content
after the range is drawn exactly as before. The result is written back with PyMuPDF (new
contents stream, then `page.clean_contents(sanitize=True)` to drop unused resources).

**Known limitations:**
- After removing layer content, the empty layer stays listed in `/OCProperties`.
- A shared form drawn from inside other content (not via a pure wrapper) is left in place,
  and the report says on which pages.

### 4.7 Moving, cutting, copying and pasting objects (`placement.py`)
**Moving** works on the content itself, so moved objects stay real PDF content. They can
still be edited, deleted and moved again, at full quality.
1. On a temporary full copy of the page, everything except the targets is filtered out
   (the glyph/image/path tests of §4.3 inverted, shadings dropped, clip paths kept).
2. The targets are deleted from the real page (§4.3).
3. The copy's content and resources become a Form XObject. Its `/BBox` reaches far
   around the page (±14400 pt, `FORM_REACH`): a form clips what it draws to its BBox,
   and with the page box, the part of an object that was off the page when it was
   placed stayed cut off after moving it back (found in Phase 9; older forms are widened
   whenever their page is changed again). Its `/Matrix` is `ctm · Translate(dx, dy) · ctm⁻¹`, where `ctm` is MuPDF's
   page transform (`pdf_page_transform`). That transform handles rotation and crop-box
   offsets, which `page.transformation_matrix` gets wrong on rotated, cropped pages.
4. **Stacking order:** a dry run counts the drawing events (glyphs, images, paths,
   shadings) before the first target. `content_stream.drawing_insertion_point` maps that
   count to an operator boundary outside any text object, at the page's base `q` depth.
   The form is invoked there, after an inverse `cm` and a reset to the initial graphics
   state (colours, line and text state, an ExtGState with `CA/ca 1`, `BM Normal`,
   `SMask None`). If the counts don't add up (content that can't be counted), the form
   goes on top.
5. Forms carry a `/PDFEditorPlaced` marker. Moving the same objects again only changes
   that form's `/Matrix`, so forms never nest. Forms left drawing nothing after a move or
   delete are dropped.
- A move is one undo step. Several pages in one move are handled page by page.
- `placement.preview` renders the page without the targets, and the targets alone on a
  transparent background, for the live drag preview. The document is not changed.

**UI:**
- Drag selected objects, or press on an unselected object and drag it. Shift keeps the
  move horizontal or vertical; Esc cancels. The move is applied on release.
- Arrow keys nudge the selection by 5 pt, Shift+arrow by 0.5 pt (Preferences ▸ Editing).
  Nudges add up and are applied 0.7 s after the last key. Any command applies a pending
  nudge first, and Undo stays enabled while one is pending.

**Cut / copy / paste:**
- A `Fragment` is a one-page PDF holding only the isolated objects, plus the page size,
  the object boxes and their text.
- The clipboard gets three things: the fragment (`application/x-palimpsest-objects`), so
  pastes work across windows; the plain text; and a PNG of the objects at 150 dpi, for
  other applications.
- Paste inserts the fragment's page and places it with the same form mechanism.
  - On the page it came from, each paste steps 12 pt aside.
  - From the context menu, it is centred on the clicked point.
  - It is always kept on the page.
- An image from another application is pasted at 96 dpi, fitted to 90% of the page.

**Images, resizing, opacity, stacking order (Phase 9):**
- **Insert Image** (`placement.insert_image`, shared with pasting an image):
  `page.insert_image` with the file's bytes, so JPEG stays DCT data byte for byte, PNG
  alpha becomes an `/SMask` and MuPDF reuses the image object for the same data. What
  MuPDF can't read (WebP…) the UI converts to PNG with Qt first. Dropped image files are
  inserted at the drop point, 16 pt apart.
- **Transform:** `transform_objects(session, targets, matrix)` is the move with any
  displayed-coordinate matrix: `_place` uses `src_ctm · M · dst_ctm⁻¹`, `_relocate`
  multiplies our form's `/Matrix` by `ctm · M · ctm⁻¹`. `move_objects` is a translation,
  `resize_objects` maps the old box onto the new one (`resize_matrix`). The image data is
  never touched.
- **Opacity:** our form becomes a transparency group (`/Group /S /Transparency`) drawn
  under an ExtGState with `/ca` and `/CA`. Group compositing makes several objects fade as
  one and multiplies with transparency already inside. The value is kept in the form's
  `/PDFEditorPlaced` info; at 100% the group and ExtGState go again, which gives back the
  page exactly. `opacity_preview` applies the same to a one-page copy for the dialog's
  live preview.
- **Arrange:** the objects are put into one of our forms (an identity move if they aren't
  in one yet), so they draw as one contiguous run of drawing events. Its invocation
  (`q <state> /PEdN Do Q`) is cut out of the page content and inserted again with
  `drawing_insertion_point` after another count of events. MuPDF's event list (content
  filter dry run) is matched against the objects overlapping the selection: Forward goes
  just past the last event of the next overlapping object, Backward just before the
  first event of the previous one, Front/Back to the end/start. `arrange_options` says
  which moves would change anything (greyed-out menu entries).
- `content_stream.set_page_ops` drops the empty `q Q` that MuPDF's content clean-up
  appended on every call (they had been piling up since Phase 3).

**Known limitations:**
- Copy and cut take objects from one page at a time.
- During a drag or resize, the objects are drawn above everything; their real depth
  shows after the drop.
- Handles resize a single image; other objects and rotation aren't offered yet (the
  matrix would allow both).

### 4.7a Drawing shapes (`shapes.py`, `drawing.py`)

- **A shape** is a kind (line, rectangle, rounded rectangle, ellipse; an arrow is a line
  with arrowheads), two points in displayed page coordinates and a style (outline and
  fill colour or none, width, dash style, corner radius, arrowheads). `shapes.paths`
  turns it into path segments; the PDF operators and the Qt preview are both made from
  them, so what is previewed is what is drawn.
- **Its own form:** each new shape is a placed form (`/PDFEditorPlaced`) whose content is
  in displayed coordinates; its `/Matrix` is the inverse of MuPDF's page transform, so
  rotated and cropped pages need nothing special. Moving it alone changes the `/Matrix`
  only; opacity and arrange work on it as on any object.
- **Records:** the form's info records the shape (kind, points, style, and the boxes of
  its drawings) in the form's own coordinates, so they follow the `/Matrix`. When a shape
  is isolated with other objects (a move together, a copy), the new form records it in
  turn and the old form forgets it; a copied fragment carries the records to the paste.
  `objects` matches the records of forms drawn by the page against MuPDF's drawings by
  box, type, colours and width, and lists a shape as **one** drawing object with its
  arrowheads as parts (like a text line's underlines). The underline detector skips
  shapes.
- **MuPDF boxes:** with miter joins MuPDF's content filter reports a stroked path's box
  widened by the miter limit, and a path of several subpaths in pieces. So shapes use
  round joins (plain rectangles, `re`, keep sharp corners, which MuPDF handles exactly),
  and an arrowhead is a filled triangle of its own (no outline), with the line ending
  inside it.
- **Changing a shape** rewrites its form's content from the changed shape (a shape that
  shares a form is first isolated where it is, keeping its stacking order); the form's
  transparency group and opacity are kept. Resizing redraws the shape at the new size,
  so the line width and arrowheads keep their size.
- **Hit-testing** follows the geometry: near a line or outline (tolerance plus half the
  width), inside a fill or an arrowhead.

### 4.7b Adding text (G13, `new_text.py`) ✔ done
- **Page content, not an annotation:** new text is written into the page, so every
  reader shows and prints it and it can be searched and copied. (A FreeText annotation
  would be the alternative; annotation authoring is a non-goal.)
- **Its own form,** as pasted content: a placed form (`/PDFEditorPlaced`) on top of the
  page with its own font resources, its content in PDF page coordinates (identity
  `/Matrix`; `at` and the layout are in displayed coordinates, so rotated and cropped
  pages need nothing special). Its info records the lines' boxes (so a move transforms
  this form rather than making another) and `"text": {"width", "align"}` (width None for
  lines as typed).
- **Placing:** `at` is the text's top-left corner. Ascenders differ between fonts, so
  the text is written with its first baseline at `at`, then the form's `/Matrix` moves it
  down by as much as the first line reaches above its baseline: exact for any font.
- **Afterwards it is ordinary text.** Text in placed forms is already found, edited,
  formatted, moved, copied and deleted (`test_moved_text_can_be_edited_and_deleted`,
  `test_pasted_objects_can_be_moved_and_edited`), so new text needs nothing of its own
  after it is placed.
- **Layout:** `paragraph._layout` works from the glyphs already on the page, so new text
  gets a small layout of its own: each character's `Format` becomes a style through
  `formatting.Deriver` (the document's own font of that family and face, else the
  standard or installed one, bold/italic simulated if need be), widths from the same
  encoders, the text's own lines (`\n`) each wrapped greedily at the box width (a word
  wider than the box is broken), left / centre / right / justified alignment (justify
  leaves each paragraph's last line), a line pitch of 1.2 × the largest size on the line.
  Characters the chosen font lacks fall back per character (`fonts.fallback_fonts`); the
  rest stay in the chosen font. `plan_text` gives the wrapped lines, fallback fonts and
  notes without writing (for the editor).
- **Writer:** the edit writer is driven from a made-up `Line` (`t` along the first
  baseline, `n` across it for each line), so one write adds each font once: its pieces
  `_add_fallbacks` (split out of `_write`) and `_content` give the operators; only the
  form around them is new. Each line is then checked as edits are (`_verify`).
- **Fonts:** the font menu offers the document's fonts that can draw new text first
  (complete fonts, not subsets, and the standard 14), then the standard 14, then the
  installed fonts (fontconfig, or `windows_fonts` on Windows). The default is the last
  font used, else Helvetica 12 pt black. The standard 14 need nothing embedded but cover
  only Latin-1 (WinAnsi): Greek, ✓ and the like fall back per character to an embedded
  subset of an installed font, as in edits.
- **Limits** (as for editing): horizontal text only (on the displayed page), no
  right-to-left or shaped scripts (Arabic, Indic), no vertical writing.

### 4.8 Preferences, shortcuts, error reporting, packaging
**Preferences** (`ui/preferences.py`, Edit ▸ Preferences…, Ctrl+,): one `Preferences`
dataclass, each field stored in QSettings (`view/zoom`, `edit/fit`, …); values that can't
be read fall back to the defaults, numbers are clamped.
- View: zoom when opening (fit width / fit page / 100%), thumbnails at start, background.
- Editing: the "edited text is longer" mode (shared with the Edit menu), info label on/off,
  arrow-key and Shift+arrow-key move steps.
- Memory: undo steps and undo memory (`DocumentSession.set_undo_limits`, applied at once),
  render cache size.
- Saving: keep `name.pdf.bak` when overwriting (on; a value already saved is
  kept), compact on save (on: `garbage=3`,
  deflate; off: `garbage=1`, streams as they are — unused objects are always removed).

**Keyboard shortcuts** (`ui/shortcuts.py`, Edit or Help ▸ Keyboard Shortcuts…): every
named action is registered with its menu path ("File ▸ Save") and scope (window, or the
page view / thumbnails for panel-local shortcuts). The dialog changes, removes and resets
shortcuts; only differences from the defaults are saved (`shortcuts/<id>`). A key used by a
window-wide command and any other command, or by two commands of the same panel, is a
conflict: shown in red, OK disabled.

**Error reporting** (`ui/errors.py`):
- Log: `~/.local/state/palimpsest/Palimpsest/palimpsest.log`, rotated at 1 MB × 3; the
  start line records all library versions.
- Uncaught exceptions (`sys.excepthook`, `threading.excepthook`; PySide6 routes slot
  exceptions there) are logged and shown in a dialog: the error, a note that the
  document is still open and unsaved, and Show Details / Copy Report / Open Log Folder.
  Busy cursors left by the failed step are restored. Errors from threads are shown on the
  main thread.
- Hard crashes: `faulthandler` writes to `crash.log`; the next start shows it once (the
  file is moved to `crash-previous.log`).
- Help ▸ About lists the versions of every library, for bug reports.

**Settings and the rename:** settings are stored under `palimpsest/Palimpsest`
(`~/.config/palimpsest/Palimpsest.conf`). On start, `app.migrate_settings` copies the
values saved under the old name (`pdfeditor/PDF Editor`), once: only while the new
settings are still empty.

**Icon:** `resources/palimpsest.svg`, a parchment page whose paragraph opens with an
ink-blue drop-cap "P", with faint older writing beneath the lines and a quill at the end of
the last one. It uses no text elements, so it renders the same everywhere (checked with
Qt's SVG renderer and rsvg at 256, 64, 32 and 16 px). The window icon prefers an
installed theme icon named `palimpsest`, then the bundled SVG.

**Documentation:** `docs/user-guide.md` is for users. It explains the name, installing,
dependencies, every feature, preferences, shortcuts, the command line, troubleshooting
and limitations. The README gives the name, a feature list, setup and build, and links to
the guide. This plan describes the design.

**Packaging** (`packaging/`):
- `build_appimage.sh`: PyInstaller (one folder) from `palimpsest.spec`, an AppDir with
  `AppRun`, desktop entry, icon and AppStream metadata, packed by `appimagetool` with the
  type-2 runtime (both downloaded once into `build/tools/`). Output:
  `dist/Palimpsest-<version>-x86_64.AppImage`, about 130–140 MB. The AppImage's own
  icon (`.DirIcon`) must be a PNG: the build renders a 256 px one from the SVG with Qt.
- The spec leaves out unused Qt modules, Qt plugins other than X11/Wayland, SVG/JPEG/GIF/
  ICO, input methods (compose, IBus), and the host's KDE/GTK theme plugins; then drops every
  bundled library that no remaining binary needs (DT_NEEDED closure via `readelf`). Python
  packages visible only through the venv's system site-packages (scipy, pandas, sphinx…)
  are excluded.
- **Libraries from the host:** `libfontconfig.so.1` and `libfreetype.so.6` are not
  bundled (as the AppImage project's exclude list recommends). A bundled fontconfig older
  than the host's misreads the host's config files ("Fontconfig error" lines, other
  interface fonts than the desktop's), and the host's fontconfig needs a FreeType at least
  as new as itself, so both come from the host. Only Qt uses them, for the interface;
  MuPDF has its own FreeType built in, so pages render the same everywhere. `libexpat.so.1`
  comes from the host too: the bundle is first on the library path, and the host's
  fontconfig 2.19 doesn't load with Ubuntu 22.04's expat (undefined symbol
  `XML_GetCurrentLineNumber64`; v0.1.4 didn't start on current Arch). The bundled zlib,
  bzip2 and brotli, which the host's FreeType also uses, work with it (checked in CI).
- **Child processes:** PyInstaller's bootloader puts the bundle first on
  `LD_LIBRARY_PATH`. The loader reads it only at start-up, but programs the app starts
  inherit it: the host's `fc-match`/`fc-list` then loaded the bundle's older libraries
  and failed, so no installed fonts were found (v0.1.1). At start-up the frozen app
  restores the original value (`app.restore_system_library_path`, from
  `LD_LIBRARY_PATH_ORIG`, or without the bundle's entry).
- `palimpsest --self-test` checks a build end to end without Qt: open, find installed
  fonts (and that the bundle isn't on the library path), edit text in the original and a
  fallback font, format it, image and shape tools, delete an image and a page, save,
  reopen.

**CI and releases** (`.github/workflows/build.yml`, GitHub Actions on Ubuntu 22.04, so the
AppImage runs on that and newer distributions):
- On every push and pull request: pyflakes and the test suite (with qpdf and the DejaVu,
  Liberation and Noto fonts), and the AppImage built, self-tested and uploaded as an
  artifact. Actions are on their Node.js 24 versions.
- **Newer distributions** (`newer-distros`): the AppImage is self-tested and its window
  started (it must stay open, with no "Fontconfig error") in containers of the latest
  Arch and Fedora, with only a desktop's basic libraries installed. There the bundled
  libraries are older than the system's, which Ubuntu 22.04 can't show; this job fails
  v0.1.1 (no fonts found) and v0.1.4 (no start), checked locally with podman.
- **Windows** (`windows`, on `windows-latest` with Python 3.14 and qpdf, 30-minute
  limit): the self-test, the test suite (pytest's `faulthandler_timeout`: a test over
  2 minutes prints every thread's stack), the app built with `build_windows.ps1`, the
  built `.exe`'s self-test (by its exit code: a windowed exe prints nothing) and a
  20-second start; the `.exe` is uploaded as the `Palimpsest-Windows` artifact.
- On a tag `v*`: the same, then a GitHub release with the AppImage, the Windows `.exe`
  and generated notes, only if every job passed (Windows included).
- **Making a release:** set the version in `pyproject.toml`, `palimpsest/__init__.py`,
  the AppStream `<releases>` list and the AppImage and `.exe` file names in the README
  and user guide; commit, tag `vX.Y.Z` and push both. When the release is out, set `pkgver` and
  `sha256sums` in `packaging/arch-bin/PKGBUILD` (the checksum is on the release page, or
  `gh api repos/firew4lker/palimpsest/releases/tags/vX.Y.Z`), regenerate `.SRCINFO`
  (`makepkg --printsrcinfo > .SRCINFO`), check with `makepkg` and commit. Only the
  latest release is kept.

**Arch Linux packages** (`packaging/arch*/`; not in the AUR yet). They provide
`palimpsest` and conflict with each other:
- `palimpsest-git` builds a wheel from the latest source with Arch's own Python packages
  (`pyside6`, `python-pymupdf`, `python-pikepdf`, `python-fonttools`) and runs the tests
  in `check()` with `PYTHONPATH=src`. Two render-comparison tests are deselected there:
  see the FreeType note below.
- `palimpsest-bin` installs the release AppImage, checked by SHA-256 and unpacked into
  `/opt/palimpsest` (no FUSE), with `/usr/bin/palimpsest`, the desktop entry, icons and
  metainfo. It depends on `fontconfig` and `freetype2`.

**Known limitations:**
- The AppImage bundles the build machine's libraries, so it needs a glibc at least as new
  as the build system's; build on an older distribution for wider compatibility.
- Font fallback uses the host's `fc-match` and fonts (not bundled); without fontconfig,
  only the original fonts and the standard PDF fonts are used.
- **FreeType 2.15.0** (on Arch since December 2026) has a regression, fixed upstream in commit
  05f343a but not yet released: transforms that combine the PDF's y flip with a rotation
  within about 1–2° of 45°, 135°, 225° or 315° are rejected, and MuPDF linked against it
  draws such text as large black shapes. It affects builds that use the system's MuPDF
  and FreeType (`palimpsest-git`, Arch's `python-pymupdf`), on screen only; saved files
  are fine. The AppImage and the PyPI build of PyMuPDF carry their own FreeType and are
  not affected. Qt's interface text, rotated editors included, draws correctly with it.
- Without the host's KDE/GTK theme plugins, the AppImage uses Qt's own style and file
  dialogs.

## 5. Phases and acceptance criteria

### Phase 0 — Project setup ✔ done
- venv, `pyproject.toml`, package skeleton, `.gitignore`, git repo, pytest running.
- Fixture generator creating test PDFs: plain text, subset fonts, images, shared logo
  images, every watermark type in §4.6, rotated pages, an encrypted file.
- ✅ `pytest` passes; `python -m palimpsest` opens an empty window.

### Phase 1 — Viewer (G1) ✔ done
- Open file (dialog, command line, drag & drop), continuous scroll, zoom (fit width, fit
  page, Ctrl+wheel), page number box, thumbnail sidebar, recent files.
- ✅ A 500-page PDF opens and scrolls smoothly; thumbnails load lazily.

### Phase 2 — Page operations + save + undo (G2, G8) ✔ done
- Delete / rotate / reorder / insert pages from another PDF; undo/redo; Save / Save As;
  unsaved-changes prompt.
- ✅ Every page op can be undone and redone; the saved file opens correctly in other viewers.

### Phase 3 — Selection and deleting images and graphics (G3, G6) ✔ done
- Object model + hit-testing; selection overlays; Delete key; "delete on all pages".
- ✅ Deleting an image leaves text and graphics intact; file size drops after save.
- The Delete key depends on focus: selected objects in the page view, pages in the
  thumbnails.

### Phase 4 — Watermarks (G4) ✔ done
- All detectors in §4.6; review dialog with preview; manual "delete everywhere".
- ✅ Every watermark fixture is detected and removed with no collateral damage
  (render comparison of non-watermark regions).
- After removal, every page matches a clean copy to within 0.05% of pixels; clean
  fixtures produce no ticked candidates.

### Phase 5 — In-place text editing (G5) ✔ done
- Inline editor, font reuse/fallback, fit options, warnings for unsupported fonts.
- ✅ Editing a word in each text fixture gives the expected extracted text; unchanged
  neighbouring text is preserved; original font reused whenever glyphs allow.
- Change-and-revert round trips render pixel-identically on 17 cases (spacing, scaling,
  kerning, matrices, mixed styles, stacking, opacity, 45°, rotated pages, fallback
  fonts). Also tried on LibreOffice, groff and cairo output.

### Phase 6 — Polish and packaging ✔ done
- Preferences, keyboard shortcuts, error reporting, AppImage build (Flatpak dropped for
  now: it needs the KDE runtime and SDK, 1–2 GB, for no gain here).
- ✅ Preferences apply and persist; shortcut changes persist and conflicts are blocked;
  errors in slots and threads are logged and shown; a hard crash is reported on the next
  start. The AppImage passes `--self-test` and opens and renders a PDF under X11.

### Between phases 6 and 7 — Move, cut, copy, paste (G9) ✔ done
- Drag to move with a live preview, arrow / Shift+arrow nudging, cut / copy / paste
  within a document, between windows, and with other applications (text and images out,
  images in). See §4.7.
- ✅ Moving everything on a page shifts its rendering exactly, on all four rotations.
  Move-and-back renders pixel-identically on 7 fixtures, with stacking order kept.
  Twelve repeated moves leave one form. Moved and pasted objects can be edited, moved and
  deleted. Saved files pass `qpdf --check`, and images are not duplicated.

### Phase 7 — Paragraph editing (G7) ✔ done
- Paragraph detection, multi-line editor, re-wrap with the font's glyph widths, keeping
  alignment, indent, line pitch and per-character styles. See §4.5.
- ✅ Left, justified, centred and separate-but-touching paragraphs are found from any of
  their lines. Edit-and-revert renders pixel-identically on four cases, and lines before
  a change stay untouched. Bold words keep their font as they move between lines;
  justified lines reach the margin again; hard line breaks start new indented paragraphs.
  Words hyphenated across lines are joined. Saved files pass `qpdf --check`. Also tried on
  LibreOffice output (justified, bold and italic words) and on groff output.

### After Phase 7 — Name, icon, documentation ✔ done
- Renamed to Palimpsest: display name, package and command, packaging files, settings
  (copied over once), AppImage file name. See the note under the title.
- New app icon; a user guide (`docs/user-guide.md`) and an updated README.
- ✅ 381 tests pass; the rebuilt AppImage passes `--self-test`, shows the new icon and
  name, and starts on Wayland with the old settings carried over.

### After Phase 7 — Signed documents and annotations ✔ done
- Found on a gov.gr declaration: its signature stamp was offered as a selectable image,
  and moving it failed ("could not be located in the page content").
- Images drawn by annotations are no longer page objects; signed documents get the
  notice bar and a warning before the first save; clicks on stamps, fields and
  annotations say what they are (see "Saving" in §3 and §4.2).
- ✅ 386 tests pass (a hand-built PDF with a signed signature field whose stamp is an
  image, next to a content image that still moves). Checked on the real document: no
  image selected on the stamp, the explanation shown, the notice bar visible. The
  rebuilt AppImage passes `--self-test`.

### Phase 8 — Text formatting (G10) ✔ done
Bold, italic, font, size, colour, underline and strikethrough of selected text in the
line and paragraph editors.

- **Editors:** both overlays are rich-text QTextEdits with a per-character `Format`
  (`core/formatting.py`), shown from the text's own styles when they open. A format bar
  above the editor (font, size, B/I/U/S, colour) and a Format menu with Ctrl+B / Ctrl+I /
  Ctrl+U; the editors trigger the menu's actions themselves (they sit in graphics proxies,
  out of reach of window shortcuts), so changed shortcuts work there too. Typed text
  continues the format before it; only changed characters are rewritten.
- **Faces:** `formatting.Deriver` makes variant styles in this order: a font on the page
  with the family and face, the installed face (`fonts.variant_font`, a strict fc-list
  match) or the standard base14 face for Helvetica/Times/Courier, otherwise the nearest
  face with the rest simulated. Simulated bold is fill+stroke (`2 Tr`, line width 0.03 ×
  size), simulated italic a slanted text matrix (0.2126 ≈ 12°). The editor label names
  the face used ("DejaVu Sans Bold (installed)", "bold simulated", …).
- **Size:** a line keeps its baseline; in a paragraph larger text re-wraps and pushes its
  line and the lines after it down by as much as the taller letters need. Paragraph width
  hints now also record where each line starts, so a paragraph with one larger line is
  still found as one paragraph.
- **Underline and strikethrough:** drawn as filled bars in the text's colour (position and
  thickness relative to the size). Underlines are found geometrically
  (`objects.find_decorations`: a thin axis-aligned bar under or through a line's text,
  not much longer than it), not with a marked-content group, so underlines written by
  other programs are found too. They're attached to their TEXT object (`decorations`), so
  they move, copy and delete with it, and aren't listed as drawings. Editing removes them
  and draws them again from the styles, extended over inserted text.
- **Existing fakes are kept:** render modes are read from MuPDF's texttrace (fill+stroke
  bold, invisible OCR layers), slant from widened glyph boxes, glyph by glyph (MuPDF
  merges slanted and upright text of one font into one span). Edited text in such lines
  keeps them; text appended to a line goes right after its last glyph in the content
  stream, so it inherits nothing from later content.
- Fixed on the way: embedded fallback fonts' truncated `/W` widths (e.g. 0.5559999 became
  555, not 556), which left a 0.01 pt drift after a format and revert.

- Found after the first build: the bar's buttons did nothing with the mouse. Pressing
  one moved focus to the bar's proxy, and the line editor applied the edit at once, so
  the click never arrived. Fixed; tests now click in an active window, where focus moves.
- ✅ 425 tests pass (`test_formatting.py`, `test_formatting_ui.py`, a `text_styles`
  fixture with underline and strike bars, fill+stroke and invisible text, a slanted
  matrix, a table rule under a cell and an embedded font no system has). Bold, italic,
  colour, size, underline, strike, font change and all of them together read back
  exactly and revert pixel-identically, on a standard font and on a subset font.
  Simulated bold and italic on the unknown font, the document's own Helvetica-Bold, the
  installed DejaVu Sans Bold and the standard Times-Bold are each chosen where expected.
  Underlines move, copy and delete with their text; faked styles survive edits; the
  paragraph editor formats, re-wraps and pushes lines down. Saved files pass
  `qpdf --check`; the AppImage self-test includes a format step. Checked by hand in the
  app: the bar buttons and Ctrl+B / Ctrl+I work. Committed as 5ca8652.

Limits: text in images (scans) can't be formatted; a document's subset font may lack
characters, so a formatted word may use an installed font instead; underlines drawn some
other way than a bar (a dashed stroke) aren't recognised; the editors show the text in a
similar installed font, so spacing there is approximate.

### Phase 9 — Images: import, resize, stacking order, transparency (G11) ✔ done
Insert an image from a file, then move it, resize it, put it above or below other
objects and give it a transparency from 0 to 100%. Resize, order and transparency also
work on images already in the document. Groundwork that exists:
- `placement.paste_image` already places PNG/JPEG data with `page.insert_image`.
- Moves isolate objects into a placed Form XObject (`/PDFEditorPlaced`) whose `/Matrix`
  is all that changes when they move again (§4.7).
- `content_stream.drawing_insertion_point` puts content at a chosen place in the drawing
  order.
- `text_edit._alpha_state` writes `/ca` ExtGStates.

Steps, in order (each usable on its own):
1. **Insert Image** (Edit ▸ Insert Image…, also in the right-click menu, with the clicked
   point as the centre): a file dialog for PNG, JPEG, TIFF, BMP, GIF and WebP. It goes
   through `paste_image`'s placement:
   - at 96 dpi, fitted to 90% of the page;
   - JPEG data is embedded as is (no re-encoding) and PNG alpha becomes an `/SMask`;
   - the same file inserted twice reuses one image XObject.

   The image is selected afterwards, so it can be moved right away (moving already
   works). Dropping an image file on the page does the same.
2. **Resize:** eight handles on a single selected image (corners keep the aspect ratio,
   Shift frees it; edges stretch one side; Alt resizes about the centre), with the size
   in the status bar. Core: `placement.transform_objects(session, targets, matrix)`
   generalises `move_objects` from a translation to any matrix about a fixed point. An
   object already in a placed form only gets a new `/Matrix`, others are isolated first,
   as in a move. The image data is never resampled. A live preview while dragging, like
   the move preview. Format ▸ Image Size… lets you type the width and height in pt, mm or
   inches, with a lock for the aspect ratio. Undo step: "Resize image".
3. **Transparency:** Format ▸ Opacity… opens a slider and a spin box from 0 to 100%, with
   a live preview, for the selected images. The placed form is drawn under an ExtGState
   with `/ca` (and `/CA`) set to the opacity. This combines with the image's own SMask
   and with transparency already inside it. The dialog opens with the current value: the
   form's own value, or the one read from the image's graphics state. At 100% the
   ExtGState is removed again. Undo step: "Change opacity".
4. **Stacking order:** Bring to Front (Ctrl+Shift+]), Bring Forward (Ctrl+]), Send
   Backward (Ctrl+[), Send to Back (Ctrl+Shift+[), in a new Arrange menu and the
   right-click menu.
   - The selection's placed form invocation is moved to another operator boundary in the
     page content.
   - Forward and backward step past the next object *that overlaps the selection*, so
     every step changes what you see. Front and back go to the end or the start of the
     page content.
   - It works for text and shapes as well as images: the same isolation as a move,
     without the offset.
   - Undo step: "Bring forward" and so on. Shown greyed out when nothing overlaps in
     that direction.

Acceptance criteria:
- An inserted PNG with alpha and a JPEG render as in the source file. The JPEG stream is
  byte-identical in the PDF. The inserted image can be moved, copied, deleted and
  undone.
- A resize and its inverse render pixel-identically to the original (images under 2× are
  checked for no resampling: the image xref and stream are unchanged). Resizing a moved
  image doesn't nest forms.
- Opacity 0%, 50% and 100% render as expected against a coloured background. 100%
  after 50% gives back the original drawing, and an image that already has an SMask
  keeps it.
- Bring Forward over a text line and an overlapping shape puts the image between them,
  then on top. Send to Back puts it under a full-page background. Text outside the
  selection keeps its reading order (extracted text unchanged).
- Saved files pass `qpdf --check`. Every step is one undo step.

- ✅ Done as planned, see §4.7 "Images, resizing, opacity, stacking order". Differences:
  opacity and arrange work on any selection (text and shapes too), not only images; the
  Insert Image entry has no default shortcut. Image Size remembers its unit.
- Found after the first build: an image moved partly off the page and then copied, or
  moved alone after being moved together with something else, was cut off at the old
  page edge (the new form's BBox was the page box). Fixed with a far-reaching BBox;
  forms made before are repaired on the next change to their page. A fuzz run of 60
  random sequences (moves alone and together, resizes, opacity, arrange, copy and paste,
  undo) found 23 such cuts before the fix and none after.
- ✅ 463 tests pass (`test_images.py`, `test_images_ui.py` and a `layers` fixture:
  overlapping background, box, text, a plain and a half-transparent image, a rotated
  page). JPEG data is byte-identical in the PDF; an invisible PNG leaves the page
  unchanged; big images fit 90% of the page; one image inserted twice is stored once.
  Resizing and resizing back renders pixel-identically with the image object untouched,
  also on a rotated page, and repeated moves and resizes keep a single form. 50% blends
  with the background, 0% hides, 100% restores the page exactly; an SMask image fades
  further. Send to Back hides the image under the full-page background; Bring Forward
  steps above the background, then the box, then the text; extracted text is unchanged
  and opacity survives reordering. The opacity preview equals the result. UI: menu,
  right-click and dropped files insert where expected; WebP is converted; handle drags
  keep proportions, Esc cancels; the Image Size and Opacity dialogs; arrange shortcuts
  and greyed-out entries. Saved files pass `qpdf --check`; the self-test has an image
  step.

Limits: annotations (stamps, fields, comments) are always drawn above page content, so
nothing goes above them; rotating images is out of scope for this phase (the matrix
would allow it later); the drag preview shows the objects on top.

### Phase 10 — Drawing shapes (G12) ✔ done
Draw lines, arrows, rectangles, rounded rectangles and ellipses on the page, with an
outline colour, a fill colour (or none) for closed shapes, and a line width. Shapes are
page content, not annotations (annotation authoring stays a non-goal): once drawn they
can be selected, moved, copied, deleted, faded and reordered like any other object.
Groundwork that exists:
- Placed Form XObjects (`/PDFEditorPlaced`) with a JSON info entry, a `/Matrix` that
  moves them, opacity through an ExtGState, and stacking order through
  `_reinvoke` (§4.7).
- `placement.insert_image` places new content on top of a page as one undo step, and
  the page view's move preview, resize handles and `resized_box` (Phase 9).
- `objects.py` finds drawings and groups them into objects; `content_stream` writes
  operators.

Steps, in order (each usable on its own):
1. **Core (`core/shapes.py`):** a `ShapeSpec` (kind, two points in displayed page
   coordinates, outline colour or none, fill colour or none, line width, dash style,
   corner radius, arrowheads at the start and/or end) is turned into path operators:
   - `m l S` for lines; ellipses and rounded corners as cubic Béziers (κ = 0.5523);
   - arrowheads as small filled triangles sized from the line width, with the line
     shortened so its end doesn't poke through the tip;
   - colours as `RG`/`rg`, width `w`, dashes `d`, round joins for rounded rectangles.

   `insert_shape(session, index, spec)` puts the operators in a new placed form on top of
   the page, the spec saved in the form's info. It works on rotated and cropped pages
   (points converted through the page transform). `objects.py` reports such a form as
   **one** object (kind `SHAPE`), so a line with its arrowhead or an outline with its
   fill is selected and moved as a whole. Undo step: "Draw rectangle" and so on.
2. **Drawing tool:** a Shapes toolbar and an Insert ▸ Shape menu (Line, Arrow, Rectangle,
   Rounded Rectangle, Ellipse). Pick one, then drag on the page:
   - a live preview while dragging, in the current style;
   - Shift makes a square or a circle, or keeps a line at 15° steps; Alt draws from the
     centre; Esc cancels;
   - a click without a drag makes a default-sized shape (72 pt) at that point;
   - afterwards the new shape is selected and the tool goes back to Select (double-click
     a tool to keep it for several shapes).
3. **Style:** a style bar (shown while a shape tool or a shape is selected) and Format ▸
   Shape Style…:
   - outline and fill buttons, each with a palette of common colours, "None" and
     "More…" (the Qt colour picker), plus recently used colours;
   - line width (0.25–20 pt), dash style (solid, dashed, dotted), corner radius for
     rounded rectangles, arrowheads (none, end, start, both) for lines and arrows.

   With shapes selected, a change restyles them (the form's content is regenerated from
   its spec; one undo step, "Change shape style"). Without a selection it sets the style
   for the next shape. The last style used is remembered in the settings.
4. **Editing shapes:** the eight resize handles (Phase 9) also work on a single shape.
   For shapes the form is regenerated from the new box, so the line width and arrowheads
   keep their size instead of being scaled. Lines and arrows get a handle at each end
   instead (Shift keeps 15° steps). The size dialog (Format ▸ Size…) works on shapes as
   it does on images. Undo step: "Resize shape".

Acceptance criteria:
- Each shape kind renders as drawn, on a plain and on a rotated, cropped page: outline
  colour and width, fill or none, dashes, corner radius and arrowheads checked by
  rendering (pixel samples inside, on and outside the outline).
- A shape is one object: selecting, moving, copying and pasting, deleting, opacity and
  arrange all act on the whole shape. Text extraction of the page is unchanged.
- Restyling and resizing keep the width: a 2 pt outline is still 2 pt after the shape
  is doubled in size. Restyling to the original style renders pixel-identically.
- Shift and Alt constraints, a click without a drag, Esc and the remembered style work
  in the UI tests. Every step is one undo step; saved files pass `qpdf --check`; the
  self-test gains a shapes step.

Limits planned: the style controls are for shapes drawn in Palimpsest; restyling
drawings already in a PDF is not part of this phase. No freehand drawing, polygons,
connectors or text inside shapes. Shapes are not rotated (see the note on rotation after
Phase 9).

- ✅ Done as planned, see §4.7a. Differences:
  - The tools are in a new **Insert** menu (Insert ▸ Shape), and Insert Image moved
    there from the Edit menu. Format ▸ Image Size is now **Size…**, for shapes too.
  - The style controls sit on the Shapes toolbar (its own row), always shown and
    enabled with a document open, rather than a bar that appears and disappears: with
    no shape selected they set the next shape's style.
  - An arrow is a line with arrowheads (Arrow is a tool, not a separate kind), so a
    line's arrowheads can be switched on and off later.
  - Style changes to selected shapes don't change the style of the next shape.
- Found on the way: a record left on a group form after its shape had been restyled out
  of it described the old style; records are now checked against the drawing's colours
  and width, and isolating a shape removes its record from the form it came from. While
  drawing and resizing, Shift and Alt are also read when the mouse button is released.
- ✅ 511 tests pass (`test_shapes.py`, `test_shapes_ui.py`). Each kind renders as drawn
  on a plain page and on a rotated, cropped one (fill, outline, outside, rounded
  corners, arrowheads); dashes and dots leave gaps; arrowheads at the chosen ends. An
  arrow is one object: moving moves its heads, deleting removes them, opacity 0 hides
  them all; arrange, copy and paste (also through the clipboard format) keep shapes,
  and a pasted shape can be restyled. Text extraction is unchanged; a line under text
  is not taken for an underline; a diagonal line and an outlined ellipse are hit only
  on what is drawn. Restyling changes only what is asked and restyling back renders
  identically; resizing keeps a 2 pt outline 2 pt and arrowheads their size; restyling
  after a move together with text, and opacity after restyling, work; shapes survive
  saving and reopening; invalid shapes are refused. UI: every tool by dragging, Shift
  and Alt, a click, Esc, a double-clicked tool kept, the Insert menu and shortcut
  labels, tools off while editing text, the style remembered for the next shape and
  applied to selected shapes, controls that don't apply greyed, the dialog changing only
  edited fields, the colour palette, More… and recent colours, handle resizes keeping
  the width, line end handles with 15° steps, Esc cancelling, the Size dialog on shapes.
  Saved files pass `qpdf --check`; the self-test has a shapes step.

### Phase 11 — Adding text (G13) ✔ done
Add new text to a page: a single line where you click, or a box that wraps where you
drag, typed in the existing editor with the format bar, written as page content (§4.7b).
Groundwork that exists:
- Placed forms with a `/Matrix` and an info record, and adding one on top of a page as
  one undo step (`shapes`, `placement.insert_image`).
- The rich-text editor overlay with per-character `Format`s and the format bar (Phase 8).
- Fonts: encoders, the standard 14, `fallback_font`, subset embedding (Phases 5, 8), and
  installed fonts on Linux and Windows.
- Text in placed forms can already be edited, formatted, moved, copied and deleted.

Steps, in order (each usable on its own):
1. ✔ **Core (`core/new_text.py`):** `insert_text(session, index, at, text, formats, *,
   width=None, align=LEFT)`: lays out and writes the text in a new placed form, its
   top-left at `at` (displayed page coordinates), wrapping at `width` points if given.
   Works on rotated and cropped pages. Returns the new text objects; undo step "Add text".
   Empty or all-space text adds nothing. Also `plan_text` (the layout without writing).
   Tests: `tests/test_new_text.py` (23: top-left within 0.5 pt at 0/90/180/270° and on
   cropped pages, exact read-back and `qpdf --check`, fonts, sizes, colours and
   underline, fallback per character, wrapping and the four alignments, the form and its
   info, edit / move / delete afterwards, undo / redo, bad input).
2. ✔ **Tool:** Insert ▸ Text (Ctrl+Shift+T) and a toolbar button "T" after Select, in the
   tools group with the shapes:
   - click: a single line at that point; drag: a box of that width that wraps (its height
     grows with the text; a drag narrower than 12 pt counts as a click);
   - the editor (`NewTextOverlay`) opens there with the format bar, in the last-used
     style (remembered for the session; step 3 keeps it); Enter starts a new line,
     Ctrl+Enter or a click outside adds the text, Esc cancels (nothing added); its info
     line shows fallback fonts, the number of lines and "Ctrl+Enter to add";
   - afterwards the new text is selected and the tool goes back to Select (double-click
     the button to keep it, as for shapes).
   Tests: `tests/test_new_text_ui.py` (10).
3. ✔ **Fonts and defaults:** the font menu ordered as in §4.7b, in three groups with
   separators: the page's fonts that new text can use (`formatting.new_text_families`:
   not subsets, not Type 3, not our own fallback fonts), the standard Helvetica, Times
   and Courier not already listed, then the installed fonts. Alignment buttons (left,
   centre, right, justify) on the format bar of the new-text editor only. The style
   the last added text ended in, and its alignment, are kept in the settings
   (`text_style`, JSON, like `shape_style`; broken values fall back to Helvetica 12 pt
   black, left); cancelled or empty text changes nothing.
   Tests: 12 more in `tests/test_new_text_ui.py`.
4. ✔ **Paste plain text:** text on the clipboard from another application (no fragment, no
   image) is pasted as new text in the last-used style and alignment, centred on the
   right-clicked point or on the middle of what the view shows of the page, and moved
   into the page (`new_text.paste_text`, undo step "Paste text"). Lines wider than 80%
   of the page wrap at that width. Whitespace only is nothing to paste; more than
   20,000 characters is refused.
   Tests: 6 more in `tests/test_new_text.py`, 4 in `tests/test_new_text_ui.py`.
5. ✔ **Self-test and docs:** a self-test step "add text" (two lines with ΑΒΓ ✓, placed
   within 0.5 pt, saved and read back: 11 checks now); the user guide's "Adding text"
   section (with pasting, the format bar's extras, shortcuts and limitations); the
   README feature list (its shortcuts are in the guide).

Acceptance criteria:
- Added text reads back exactly (`get_text`), in the chosen font, size and colour, at the
  clicked point (within 0.5 pt), on normal, rotated (90/180/270) and cropped pages.
- A box wraps at its width with the chosen alignment; no line is wider than the box.
- Characters the chosen font lacks (Greek, ✓, €) use an embedded subset of an installed
  font, on Linux and Windows; the file passes `qpdf --check`.
- Added text can then be edited (F2, Shift+F2), formatted, moved, copied, pasted and
  deleted like any text; undo and redo restore exactly.
- Saved files open in other readers with the text selectable and searchable.

Results: all met on Linux (578 tests, 10 skipped); the Windows CI job runs the same
tests and the self-test of the built `.exe`. Added text is checked with `qpdf --check`
and read back with MuPDF; copy and paste of placed-form text was covered before
(`test_pasted_objects_can_be_moved_and_edited`).

### After Phase 10 — Publishing ✔ done
- Public repository on GitHub with the AGPL-3.0 `LICENSE`, a README with the name's
  story and screenshots (`docs/screenshots/make_screenshots.py`), and the CI workflow
  above. Releases v0.1.0 to v0.2.0 (only v0.2.0 is kept):
  - 0.1.1: PNG `.DirIcon`; workflow actions on Node.js 24.
  - 0.1.2: the AppImage finds installed fonts on newer systems (library path restored for
    child processes); self-test step "installed fonts".
  - 0.1.3: fontconfig and FreeType come from the host (no more config warnings).
  - 0.1.4: the format bar stays clear of slanted and rotated lines.
  - 0.1.5: expat comes from the host (0.1.4 didn't start with fontconfig 2.19); CI tests
    the AppImage on the latest Arch and Fedora.
  - 0.1.6: saving over a file keeps `name.pdf.bak` by default.
  - 0.1.7: the self-test fails when no installed fonts are found; Qt is loaded before
    PyMuPDF (on Windows the other order crashed).
  - 0.1.8: Windows: the port (installed fonts, saving over the open file, desktop
    fixes), and the single `.exe` in the release next to the AppImage.
  - 0.1.9: adding text (G13, Phase 11): the Text tool (a line or a wrapping box, with
    the format bar, alignment and the last style remembered), plain text pasted from
    other applications, a self-test check "add text".
  - 0.2.0: Add Text Here in the page's right-click menu; the first release with adding
    text complete (Phase 11), hence the new minor version. Both released files (the
    AppImage and the `.exe`) confirmed working by hand.
- Arch Linux PKGBUILDs `palimpsest-git` and `palimpsest-bin`, and the FreeType 2.15.0
  rotated-text bug tracked down (reproduced with a 1-line page; correct with FreeType
  2.14.3 preloaded; only angles near the diagonals fail).
- ✅ 519 tests pass. CI passes on Ubuntu 22.04, including the AppImage's self-test. On
  Arch, `palimpsest-git`'s `check()` passes (509, 2 deselected), and `palimpsest-bin`
  0.1.4, built from the real release, passes its self-test (304 font families) and opens
  its window with no fontconfig warnings.

### Windows port ✔ done (released in 0.1.8)
First tried on Windows 10 in a VM (`scripts/test-windows.ps1`) and briefly in CI (an
informational `windows-latest` job, removed: it only failed, and its tests hung). Then
ported in a Claude session on that Windows machine, delivered as six patches
(`palimpsest-windows-port.zip`) against `27a22d6`, reviewed and tested on Linux, applied
as six commits on the `windows` branch, tested in the VM and merged.
- **Fonts** (`core/windows_fonts.py`): does what `fc-match` and `fc-list` do, with
  fontTools: faces from the registry and the system and per-user font folders, ranked by
  family (with metric twins, e.g. Liberation Serif → Times New Roman), italic, weight and
  width; characters looked for in common fonts first, then in all. `core/fonts.py` uses
  it when `sys.platform == "win32"`. The index (about 380 files, 0.35–1.5 s) is built in
  the background at start-up.
- **Saving over the open file** (`core/session.py`): MuPDF keeps the file open and
  Windows won't replace an open file ("Access is denied"), so on Windows the PDF is read
  into memory when opened. Saving over a read-only file is a normal save error, with no
  temporary file left. The self-test now also saves over the open file. (This was the
  hang: the failed save opened an error dialog.)
- **Desktop:** no hinting in the text editor (uneven letter gaps), Palimpsest's own
  taskbar button, no false crash report at the next start (`faulthandler` also logs
  errors Windows handles itself), no failure without a console.
- **Import order:** PyMuPDF or onnxruntime imported before Qt makes the Qt import crash
  (access violation), most likely an older `msvcp140.dll` that Qt then uses (not on
  `windows-latest`, which has newer C++ runtimes). `app.py` and `tests/conftest.py`
  import Qt first, and a test checks it.
- **Tests:** test PDFs use Segoe UI and Georgia on Windows, saved files are checked with
  pikepdf when the `qpdf` program is missing, `tests/test_windows.py` (10 tests, skipped
  elsewhere) covers the Windows parts.
- **Build** (`packaging/build_windows.ps1`, the spec's Windows section, `make_ico.py`): a
  single `Palimpsest-<version>-x86_64.exe` (56 MB) and a folder (129 MB), without unused
  Qt libraries and PyMuPDF's layout models; not code-signed, so SmartScreen may warn.
- ✅ Windows 10 VM, branch `windows`: self-test all 10 steps (209 font families), the
  window stays open, 530 tests pass, 3 skipped (two Linux-only, one needs LibreOffice).
  Linux: 523 pass, 10 skipped (the Windows tests); Arch's system Python 521 pass (2
  deselected); an AppImage built from it bundles the same libraries and passes its
  self-test.
- CI: the `windows` job (§4.8) runs the tests and builds the `.exe`.
- Releases include the single `.exe` (from 0.1.8).
- ✅ 0.1.8's released `.exe` works on the Windows 10 VM and on a fresh Windows 10 PC that
  never had Python (nothing to install: its bundled libraries, the C++ runtime included,
  are enough); the AppImage works on Linux.
- ✅ 0.2.0's released `.exe` and AppImage work too (checked by hand).
- **Open:** Windows 11 untested; files locked by other programs (e.g. Acrobat) still
  can't be saved over.

## 6. Testing strategy
- **Unit tests** on `core/` against generated fixtures, with no GUI.
- **Text round-trip checks:** after an edit, `get_text()` returns the expected string.
- **Render diffs:** render the page before and after an operation; pixels outside the
  edited region must stay (nearly) identical. This catches collateral damage.
- **Real-world corpus:** a local, git-ignored folder of your own PDFs for manual checks
  (scanned docs, Word/LibreOffice exports, LaTeX output, browser "Print to PDF").
- **Validity:** every saved output opens with `qpdf --check` with no errors.

## 7. Risks

| Risk | Impact | Mitigation |
|------|--------|-----------|
| Subset fonts lack glyphs for new text | Substituted font looks slightly different | Per-character fallback: same family and style first, subset-embedded; visible indicator |
| Font encoding misread | Wrong glyphs drawn | Every edit is read back and rolled back on mismatch; unmapped fonts refused |
| Deleting removes overlapping content | Collateral damage | Content filter matches glyph origins / exact boxes; roll back if a target isn't found; tests with overlapping fixtures |
| Content filter uses PyMuPDF internals (`_make_PdfFilterOptions`, `_as_pdf_page`) | Breakage on PyMuPDF upgrades | Isolated in `content_filter.py`; covered by tests |
| Delete everywhere on large documents | Slow (≈6 s for text on 500 pages) | Busy cursor; add progress feedback if needed |
| Watermark heuristics: false positives | Real content removed | Review dialog with before/after preview; uncertain items unticked; undo |
| Mixing fitz and pikepdf (round-trips) | Slow on large files | Round-trip only for content-stream ops |
| Snapshot undo memory on huge files | High RAM use | 1 GB budget, oldest steps dropped first |
| PyMuPDF API changes between versions | Breakage | Pin a minimum version; wrap PyMuPDF calls inside `core/` |
| Python 3.14 wheel availability | Setup friction | Fall back to the Arch system package |
| Underlines found by shape | A thin bar under text that isn't an underline moves with it | Only bars close under or through the text and not much longer than it; table rules are excluded; undo |
| Simulated bold/italic | Looks cruder than a real face | Used only when neither the page nor the system has the face; the editor label says so |
| Placed forms clip to their /BBox | Parts of objects cut off at the page edge | Far-reaching BBox (`FORM_REACH`); older forms widened on the next change; regression tests and a fuzz run |
| AppImage built on a rolling distro | Won't start on older distros (glibc) | CI builds on Ubuntu 22.04; `--self-test` to check |
| Bundled libraries reach programs the app starts | Host tools such as `fc-match` fail (no installed fonts) | `LD_LIBRARY_PATH` restored at start-up; self-test step "installed fonts" |
| Bundled fontconfig older than the host's | Config warnings, other interface fonts | fontconfig and FreeType come from the host |
| Bundled libraries older than the host font stack needs | AppImage doesn't start on newer systems | expat from the host; CI tests the AppImage on the latest Arch and Fedora |
| System libraries with rendering bugs (FreeType 2.15.0) | Distribution packages draw some rotated text wrongly | Documented; affected tests deselected in the PKGBUILD; the AppImage is unaffected |
