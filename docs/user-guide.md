# Palimpsest — User Guide

## What is a palimpsest?

A **palimpsest** (from the Greek *palímpsēstos*, "scraped again") is a manuscript page
that was scraped or washed clean and written over. Parchment was expensive, so medieval
scribes reused it: they rubbed out the old text with pumice or milk and wrote a new text
on the same page. The erasing was never perfect. The earlier writing often survives
faintly underneath the new one, and with ultraviolet light and multispectral imaging
scholars have recovered lost works from under later texts. The best-known example is the
Archimedes Palimpsest, a prayer book written over a copy of Archimedes' treatises.

The word has come to mean anything that has been reworked while traces of its earlier
form remain.

### Why the name fits

Palimpsest does to PDF files what scribes did to parchment: it **changes what is written
on an existing page, instead of making a new one**.

- **The page stays the same page.** Palimpsest doesn't convert your PDF into another format
  and back. It removes exactly the glyphs, images or shapes you choose from the page's own
  content and writes the new text in their place. Everything you didn't touch stays
  exactly as it was, byte for byte where possible.
- **The original hand is kept.** When you edit text, Palimpsest writes it in the font the
  document already uses whenever that font can draw the characters, at the same size,
  colour and spacing. Only characters the original font doesn't have come from a similar
  installed font.
- **Scraping clean.** You can remove images, drawings, text, whole pages and watermarks
  without leaving anything behind in the file: deleted images and fonts really disappear
  when you save.
- **What lies beneath.** While you edit a line or a paragraph, the editor is slightly
  see-through, so the original text shows faintly underneath, much like the old writing
  on a palimpsest page. The app icon shows a page whose paragraph opens with a large
  drop-cap "P", with older writing faintly visible under the new lines and a quill
  finishing the last one.

## Contents

1. [Installing](#installing)
2. [Dependencies](#dependencies)
3. [Opening and viewing documents](#opening-and-viewing-documents)
4. [Working with pages](#working-with-pages)
5. [Selecting objects](#selecting-objects)
6. [Deleting objects](#deleting-objects)
7. [Moving objects](#moving-objects)
8. [Cut, copy and paste](#cut-copy-and-paste)
9. [Images: insert, resize, opacity, order](#images-insert-resize-opacity-order)
10. [Drawing shapes](#drawing-shapes)
11. [Adding text](#adding-text)
12. [Editing text](#editing-text)
13. [Editing paragraphs](#editing-paragraphs)
14. [Formatting text](#formatting-text)
15. [Removing watermarks](#removing-watermarks)
16. [Undo, saving and encrypted files](#undo-saving-and-encrypted-files)
17. [Preferences](#preferences)
18. [Keyboard shortcuts](#keyboard-shortcuts)
19. [Command line](#command-line)
20. [Troubleshooting](#troubleshooting)
21. [Limitations](#limitations)
22. [License](#license)

## Installing

### AppImage (recommended)

The AppImage is a single file that contains Palimpsest and every library it needs.
Download it from the project's [Releases](https://github.com/firew4lker/palimpsest/releases)
page (or the latest build from its
[Actions](https://github.com/firew4lker/palimpsest/actions/workflows/build.yml) page,
under Artifacts). Make it executable and run it:

```bash
chmod +x Palimpsest-0.2.0-x86_64.AppImage
./Palimpsest-0.2.0-x86_64.AppImage
```

You can pass a PDF to open: `./Palimpsest-0.2.0-x86_64.AppImage report.pdf`.

The AppImage needs a glibc at least as new as the system it was built on; the published
builds are made on Ubuntu 22.04. If it doesn't start on an older distribution, build it
there yourself (see below), or run from source.

### Arch Linux

The repository has two PKGBUILDs. Install one of them; they replace each other.

```bash
git clone https://github.com/firew4lker/palimpsest.git
```

- **`palimpsest-bin`** installs the AppImage of the latest release, unpacked into
  `/opt/palimpsest`, so it needs no FUSE. It carries its own PDF libraries.

  ```bash
  cd palimpsest/packaging/arch-bin && makepkg -si
  ```

- **`palimpsest-git`** builds the latest source with Arch's own Python packages and runs
  the tests. Run it again to update.

  ```bash
  cd palimpsest/packaging/arch && makepkg -si
  ```

  With Arch's FreeType 2.15.0 it draws some rotated text wrongly on screen; see
  [Troubleshooting](#troubleshooting).

Either way, `palimpsest` is then in your application menu and on the command line.

### From source

```bash
git clone https://github.com/firew4lker/palimpsest.git
cd palimpsest
python -m venv .venv --system-site-packages
.venv/bin/pip install -e ".[dev]"
.venv/bin/palimpsest            # or: .venv/bin/python -m palimpsest
```

`--system-site-packages` lets the venv use libraries your distribution already provides
(PySide6, pikepdf and fontTools on Arch, for example); pip installs only what's missing.

### Windows

Download `Palimpsest-0.2.0-x86_64.exe` from the
[Releases](https://github.com/firew4lker/palimpsest/releases) page and run it: it is one
file with everything inside, so nothing needs installing. It unpacks itself to a
temporary folder each time, so it takes a few seconds to start. It isn't code-signed, so
Windows SmartScreen may warn about an unknown publisher: choose **More info ▸ Run
anyway**.

From source, with Python 3.12 or newer, in PowerShell in the project folder:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e .
.venv\Scripts\palimpsest.exe
```

fontconfig isn't needed: Palimpsest finds the fonts installed in Windows itself.

### Building the AppImage

```bash
.venv/bin/pip install -e ".[package]"
./packaging/build_appimage.sh
```

The result is `dist/Palimpsest-<version>-x86_64.AppImage` (about 130–140 MB). The first build
downloads `appimagetool` and the AppImage runtime from the AppImage project's GitHub
releases into `build/tools/`. Check a build with:

```bash
./dist/Palimpsest-0.2.0-x86_64.AppImage --self-test
```

## Dependencies

### To run

| Dependency | Version | What it's used for |
|---|---|---|
| Python | 3.12 or newer | the application itself |
| [PyMuPDF](https://pymupdf.readthedocs.io/) | 1.26 or newer | rendering pages, reading text, removing content precisely, saving |
| [pikepdf](https://pikepdf.readthedocs.io/) | 9 or newer | editing page content streams (watermark layers, moved objects) |
| [fontTools](https://fonttools.readthedocs.io/) | 4.40 or newer | reading embedded fonts, embedding subsets of fallback fonts |
| [PySide6](https://doc.qt.io/qtforpython-6/) (Qt 6) | 6.6 or newer | the user interface |

Optional:

- **fontconfig** (`fc-match`) and **installed fonts** (DejaVu, Liberation, Noto…). When
  edited text contains a character the document's font doesn't have, Palimpsest uses
  fontconfig to find the closest installed font. Without it, only the document's own
  fonts and the 14 standard PDF fonts (Helvetica, Times, Courier…) are available.
  (Not needed on Windows.)

The AppImage bundles Python, Qt and all the libraries above. From the system it needs
glibc, the fontconfig, FreeType and expat libraries (part of every desktop; it uses the
system's own, so the interface follows your font settings), and, optionally,
fontconfig's `fc-match` and `fc-list` tools and installed fonts.

### To develop and test

| Dependency | What it's used for |
|---|---|
| pytest 8 or newer | the test suite (`.venv/bin/python -m pytest`) |
| qpdf | tests check saved files with `qpdf --check` (without it, with pikepdf) |
| LibreOffice (optional) | one paragraph test converts a document with it; skipped if missing |

### To build the AppImage

| Dependency | What it's used for |
|---|---|
| PyInstaller 6.10 or newer | freezes the application and its libraries |
| readelf (binutils) | finds and drops bundled libraries that nothing uses |
| appimagetool, AppImage runtime | pack the AppImage (downloaded by the build script) |

## Opening and viewing documents

- **Open a file** with File ▸ Open (Ctrl+O), by passing it on the command line, or by
  dragging a PDF onto the window. File ▸ Open Recent lists the last 10 files.
- **Scroll** through all pages continuously. The page box in the toolbar shows the current
  page; type a number to jump there, or use Go ▸ Go to Page (Ctrl+G), First Page
  (Ctrl+Home) and Last Page (Ctrl+End).
- **Zoom** with Ctrl+mouse wheel, Ctrl++ and Ctrl+-, Actual Size (Ctrl+0), Fit Width
  (Ctrl+1) and Fit Page (Ctrl+2), or the zoom box in the toolbar.
- **Thumbnails** of every page are shown in the side panel (View ▸ Thumbnails, F4). They
  are also where you work with pages (next section).

Only the pages you can see (plus one before and after) are rendered, so even documents
with hundreds of pages open and scroll quickly.

## Working with pages

Select pages in the thumbnail panel (Ctrl- and Shift-click select several), then:

| Task | How |
|---|---|
| Delete pages | Pages ▸ Delete Pages, or Del in the thumbnail panel |
| Rotate | Pages ▸ Rotate Left (Ctrl+Left), Rotate Right (Ctrl+Right), Rotate 180° |
| Reorder | drag thumbnails to a new place, or Pages ▸ Move Up / Move Down (Ctrl+Shift+Up/Down) |
| Insert pages from another PDF | Pages ▸ Insert Pages from File (Ctrl+Shift+I), or drag PDF files onto the thumbnail panel where they should go |
| Extract pages to a new PDF | Pages ▸ Extract Pages (Ctrl+Shift+E) |

The last page of a document can't be deleted (a PDF needs at least one page).

## Selecting objects

Everything on a page is made of **objects**: lines of text, images and vector shapes.
Palimpsest lets you select them directly on the page.

- **Hover** over the page: the object under the mouse gets a dashed outline.
- **Click** to select it. If objects overlap, click the same spot again to cycle through
  them.
- **Ctrl+click** or **Shift+click** adds an object to the selection, or removes it.
- **Drag on empty space** to draw a rectangle; everything fully inside it is selected.
- **Ctrl+A** (Edit ▸ Select All on Page) selects everything on the current page.
- **Esc** deselects.

The status bar describes the selection, for example `Image 300×200 px` or the text of a
line.

## Deleting objects

Select objects and press **Del** (Edit ▸ Delete). Only the selected objects disappear:
text that overlaps an image, or an image under text, is left exactly as it was. The rest
of a line keeps its position when some of its characters are removed.

**Delete on All Pages** (Shift+Del) deletes the selected objects and every identical
object on the other pages: the same image, the same text at the same position, or the same
shape. This is the quickest way to remove a repeated logo, header or stamp.

When you save, deleted images and fonts that nothing uses any more are removed from the
file, so the file gets smaller and the data is really gone.

Which key does what depends on where you are: Del deletes **objects** when the page has
the focus, and **pages** when the thumbnail panel has it.

## Moving objects

- **With the mouse:** press on a selected object and drag. Pressing on an unselected object
  selects it, so you can drag it straight away. While you drag, the objects follow the
  mouse as a live preview; the document only changes when you release the button.
  Hold **Shift** to keep the move horizontal or vertical, and press **Esc** to cancel.
- **With the keyboard:** the **arrow keys** move the selection by 5 pt, and
  **Shift+arrow** by 0.5 pt for fine adjustment. Both steps can be changed in Preferences
  ▸ Editing. Several key presses in a row become one move, applied about 0.7 seconds after
  the last one (or as soon as you do anything else).

Each move is one undo step. Moved objects stay real PDF content: they can be edited,
deleted and moved again at full quality, and they keep their place in the stacking order
(something that was behind another object stays behind it).

Objects may hang over the edge of the page. The part outside isn't shown or printed, but
it is kept: move the object back onto the page and it is whole again. (Files changed with
versions before 2026-12-30 could keep such a part cut off; the next change to that page
brings it back.)

## Cut, copy and paste

Edit ▸ Cut (Ctrl+X), Copy (Ctrl+C) and Paste (Ctrl+V), also in the right-click menu.

- **Copy and paste** objects within a document, between pages, or into another Palimpsest
  window. Pasting on the page the objects came from steps each copy slightly aside;
  **Paste** from the right-click menu puts them where you clicked. Pasted objects are
  selected, ready to move.
- **To other applications:** copying also puts the text and a picture (PNG) of the
  objects on the clipboard, so you can paste into a word processor or an image editor.
- **From other applications:** paste an image you copied elsewhere (a screenshot, a
  picture from a browser) and it is added to the page. Paste plain text and it is added
  as new text (see [Adding text](#adding-text)).

Copy and cut work on objects from one page at a time.

## Images: insert, resize, opacity, order

**Insert an image** with Insert ▸ **Insert Image…** (also in the right-click menu, which
puts it where you clicked), or drag image files from your file manager onto the page.
PNG, JPEG, TIFF, BMP and GIF go in as they are; other formats Qt can read, such as WebP,
are converted to PNG. JPEG photos are embedded without re-compressing, transparent PNGs
stay transparent, and the same picture inserted twice is stored once. The image comes in
at 96 dpi (shrunk to fit 90% of the page if it is bigger) and is selected, ready to
move.

**Resize** a selected image with the eight handles around it:

- drag a corner to scale it, keeping its proportions; hold **Shift** to stretch freely;
- drag an edge to make it wider or taller;
- hold **Alt** to resize about the centre;
- **Esc** cancels; the status bar shows the size while you drag.

Format ▸ **Size…** sets an exact width and height in pt, mm or inches, with the
proportions locked unless you untick the box. Resizing only changes how the image is
drawn, never its pixels, so shrinking and enlarging again loses nothing.

**Opacity:** Format ▸ **Opacity…** (also in the right-click menu) sets how opaque the
selection is, from 100% (as it is) to 0% (invisible). The page shows the result while
you move the slider. It works on text and shapes too. Several selected objects fade as
one, so where they overlap each other they don't show through. Transparency an image
already has is kept: 50% makes a half-transparent image half as visible again. Setting
100% gives back exactly what was there.

**Stacking order:** the **Arrange** menu (also in the right-click menu) moves the
selection above or below other things on the page:

| Command | Shortcut | |
|---|---|---|
| Bring to Front | Ctrl+Shift+] | above everything it overlaps |
| Bring Forward | Ctrl+] | one step up: above the next object that overlaps it |
| Send Backward | Ctrl+[ | one step down |
| Send to Back | Ctrl+Shift+[ | below everything, even a full-page background |

Each step changes what you see, because only objects that overlap the selection count.
Commands that would change nothing are greyed out. Text keeps its reading order, so
copying or searching it works as before. Annotations (stamps, form fields, comments) are
always drawn above the page, so nothing can be brought above them.

## Drawing shapes

The **Shapes** toolbar (the second toolbar row) and Insert ▸ **Shape** have five tools:
**Line**, **Arrow**, **Rectangle**, **Rounded Rectangle** and **Ellipse**. Pick one and
drag on the page; the shape follows the mouse.

- **Shift** makes a square or a circle, or keeps a line at 15° steps.
- **Alt** draws from the centre out.
- **Esc** cancels the shape you are drawing; pressed again, it puts the tool away.
- A click without dragging makes a shape of 1 inch (72 pt) where you clicked.

The new shape is selected and the toolbar goes back to the arrow (Select). To draw
several shapes in a row, **double-click** a tool: it stays until you press Esc or pick
another one.

**Style.** The rest of the Shapes toolbar sets how shapes look:

- **Outline** and **Fill**: a palette of common colours, your recent colours, **None**
  and **More…** for any colour. Lines always have an outline; only closed shapes have a
  fill.
- the line width (0.25 to 20 pt) and the line style: solid, dashed or dotted;
- **Radius**: the corner radius of rounded rectangles;
- arrowheads for lines and arrows: none, at the end, at the start or at both ends.

With shapes selected, the controls show the style of the first one and a change
restyles all of them (one undo step). With no shape selected they set the style of the
next shape you draw, which Palimpsest remembers. Format ▸ **Shape Style…** offers the
same settings in a dialog; with several shapes selected it changes only what you
change there, so their other differences stay.

**Changing a shape.** A drawn shape is ordinary page content: it can be moved, copied,
pasted, deleted, faded (Format ▸ Opacity) and brought forward or sent back, like
anything else. An arrow and its arrowheads, or an outline and its fill, are one object.
A selected rectangle, rounded rectangle or ellipse has the eight handles of an image,
and Format ▸ Size… works on it too; the shape is drawn again at the new size, so the
outline keeps its width. A line or arrow has a handle at each end instead (Shift keeps
15° steps). Clicking selects a shape only on what is drawn: on a line, an outline, or a
filled area.

## Adding text

Insert ▸ **Text** (**Ctrl+Shift+T**), or the **T** button next to the arrow on the second
toolbar row, adds new text to the page:

- **Click** where the text should start, for text in lines as you type them;
- or **drag** a box: the text wraps at its width, and the box grows downwards as you
  type.

Or right-click on the page and choose **Add Text Here**: the editor opens at that point,
as after a click with the tool.

An editor opens there with the [format bar](#formatting-text), in the style you used
last (Palimpsest remembers it, also after a restart; at first Helvetica 12 pt, black).
**Enter** starts a new line; **Ctrl+Enter** or a click elsewhere adds the text, and
**Esc** cancels without adding anything. Above the editor, a label tells you how many
lines the text will have and which fonts stand in for characters the chosen font
doesn't have.

The format bar of new text has two extras:

- **Alignment:** left, centre, right or justified (each paragraph's last line stays
  left-aligned). In a box, lines are aligned within its width; without one, within
  the longest line.
- **The font list** has three groups: the fonts of this page that new text can use, then
  the standard PDF fonts **Helvetica**, **Times** and **Courier**, then your installed
  fonts. Fonts the document holds only part of (subsets) are not offered from the page,
  as they lack most letters; pick the installed font of that name instead.

The standard fonts need nothing embedded but cover only Western European letters; for
Greek, ✓, arrows and the like Palimpsest embeds just those characters from an installed
font that has them, as when editing.

The new text is selected afterwards and the toolbar goes back to the arrow (Select);
**double-click** the T button to add several texts in a row. The text is written into
the page like any other, so every PDF reader shows, prints and finds it, and Palimpsest
can edit (F2, Shift+F2), format, move, copy and delete it like the rest of the page's
text.

**Pasting text.** Text copied in another application (with no image) is pasted as new
text in the style you used last: on the point you right-clicked for **Paste**, otherwise
in the middle of what you see of the page. Lines too long for the page wrap at 80% of
its width. Undo calls this **Paste text**.

## Editing text

Double-click a line of text, or select it and press **F2** (Edit ▸ Edit Text). An editor
opens right over the line, with the cursor where you clicked, in a font as close as
possible to the document's.

- Type your changes, then press **Enter** or click elsewhere to apply them. **Esc**
  cancels.
- The label above the editor tells you what will happen: **Original font**, or
  **⚠ Font substituted: …** when some characters need another font, and how much longer
  the line got.
- Edit ▸ **When Edited Text Is Longer** chooses what happens when the new text is longer
  than the old: **Keep Length (May Run Over)**, **Shrink Font to Fit**, or **Condense to
  Fit** (squeeze horizontally). The choice is remembered.

How it works: the changed part of the line is removed and written again in the same font,
size, colour, spacing and direction. The unchanged start of the line isn't touched at
all. After the edit, Palimpsest reads the line back from the page, and if it doesn't say
exactly what you typed, the edit is undone and you get an explanation. A wrong character
is never left silently in your document.

Some text can't be edited, and Palimpsest tells you why: text in Type3 (drawn) fonts,
fonts that don't say which characters their glyphs are, and vertical text.

## Editing paragraphs

To change more than one line, select a line of a paragraph and press **Shift+F2** (Edit ▸
Edit Paragraph, also in the right-click menu), or **Ctrl+double-click** it.

- The whole paragraph opens in a multi-line editor that wraps at the paragraph's width,
  with its alignment, first-line indent and line spacing.
- Type freely; **Enter** starts a new paragraph. Apply with **Ctrl+Enter** or by clicking
  elsewhere; **Esc** cancels.
- The label above the editor shows the font and when the number of lines changes, for
  example `5 lines (was 4)`.

When you apply, the text is wrapped again with the font's real character widths:

- Left-aligned, right-aligned, centred and justified paragraphs keep their alignment;
  justified lines are stretched to the margin again, except the last.
- Every character keeps its own style, so a bold or italic word stays bold or italic
  wherever it ends up.
- Lines that come out exactly as before are left untouched.
- A word that was hyphenated across two lines ("sen-" / "tences") becomes one word again.

Palimpsest finds a paragraph by its shape: lines in the same direction and size, evenly
spaced, sharing a left or right edge or a centre line. A line that ends early, with room
for the next line's first word, ends a paragraph. If the editor shows more or fewer lines
than you expected, press Esc; nothing changes.

## Formatting text

While a line or paragraph editor is open, a small format bar sits above it: the font, the
size, **B** (bold), *I* (italic), U (underline), S (strikethrough) and the text colour. It
shows the format of the text at the cursor, including the styles the document already
has. It always stays level, also when the line is slanted or the page is shown rotated,
and sits above the editor as you see it, so it never covers the text.

- Select some text and click a button, or use the **Format** menu: Bold (**Ctrl+B**),
  Italic (**Ctrl+I**), Underline (**Ctrl+U**), Strikethrough and Text Colour. With
  nothing selected, the change applies to what you type next. Clicking the bar doesn't
  end the edit; the cursor stays in the text, so you can keep typing.
- Pick a font from the list (the fonts of this page come first, then the installed ones;
  for [new text](#adding-text), the standard fonts in between) or type a size and press
  Enter. Text you type continues the format of the character
  before it.
- Apply as usual (Enter, Ctrl+Enter in a paragraph, or a click elsewhere). The undo step
  is called **Format text** or **Format paragraph** when only the format changed.

Which font a style uses, in this order:

1. a font already on the page with that family and face, such as the document's own
   Helvetica-Bold;
2. the installed face (the label says **DejaVu Sans Bold (installed)**) or, for
   Helvetica, Times and Courier, the standard PDF face (**Times-Bold (standard font)**);
3. if neither exists, the nearest face with the missing part **simulated**: bold as an
   outline drawn around the letters, italic as slanted letters. The label says so.

A font that isn't installed at all is replaced by the closest installed one, and the
label tells you which. Underlines and strikethroughs are drawn as thin bars in the
text's colour; they belong to their text, so they move, copy and delete with it.

Palimpsest also recognises styles that other programs fake the same way: outlined
"bold", slanted "italic", underline bars under a word and invisible text (the text layer
of a scan). Editing such text keeps them. A long rule under a table cell isn't mistaken
for an underline.

## Removing watermarks

Tools ▸ **Remove Watermarks** (Ctrl+Shift+W) scans the document and shows what it found in
a review dialog: each candidate with a reason, a checkbox, and a before/after preview. Only
the ticked candidates are removed, and only when you confirm; the removal is one undo
step.

It finds watermarks made in all the usual ways:

| Kind | Example |
|---|---|
| Watermark and stamp annotations | a "DRAFT" stamp added by a PDF tool |
| Tagged watermark content | watermarks added by Acrobat ("Artifact / Watermark") |
| Layers named like watermarks | a layer called "Watermark", "Draft", "Confidential"… |
| A form repeated on every page | a page stamped onto every page by a print tool |
| Repeated text | the same large, rotated or light text on many pages |
| Large rotated text | a diagonal "CONFIDENTIAL" on a single page |
| Repeated images | the same transparent or large centred image on many pages |

Candidates that look like ordinary headers, footers or logos are listed but not ticked.
Watermarks that are part of a scanned image's pixels can't be removed.

For anything the scan misses, select it on the page and use **Delete on All Pages**
(Shift+Del).

## Undo, saving and encrypted files

- **Undo** (Ctrl+Z) and **Redo** (Ctrl+Y or Ctrl+Shift+Z) work for every change. The Edit
  menu names the step, for example "Undo Move image". By default the last 100 steps are
  kept, within 1 GB of memory (Preferences ▸ Memory).
- **Save** (Ctrl+S) writes the file safely: to a temporary file first, which then replaces
  the original, so a failed save never damages your file. Undo history is kept after
  saving.
- **Save As** (Ctrl+Shift+S) saves to a new file.
- When you close a window or quit with unsaved changes, you're asked whether to save.
- An open text or paragraph edit is applied before saving, undoing or closing.
- **Encrypted PDFs** ask for their password when opened. Saving keeps the original
  encryption and passwords.
- **Digitally signed PDFs** (for example declarations signed through gov.gr) can be
  opened and edited, but saving any change makes the signature invalid: the document no
  longer verifies as signed. A yellow bar above the page says so when such a document is
  opened (its **Save a Copy…** button is Save As), and Palimpsest asks before the first
  save. A signature's visible stamp is part of the signature, not of the page, so it
  can't be selected, moved or deleted; clicking it explains this. Clicking a form field or
  an annotation (a comment or stamp added on top of the page) says what it is, too.

## Preferences

Edit ▸ Preferences (Ctrl+,):

| Tab | Setting | Default |
|---|---|---|
| View | Zoom when opening a file | Fit Width |
| | Show the page thumbnails at start | on |
| | Background around pages | dark grey |
| Editing | When edited text is longer | Keep length |
| | Show font and length information above the text editor | on |
| | Arrow keys move objects by | 5 pt |
| | Shift+arrow keys move them by | 0.5 pt |
| Memory | Undo history, at most | 100 steps |
| | Memory for undo history | 1024 MB |
| | Memory for rendered pages | 256 MB |
| Saving | Keep the previous version as "name.pdf.bak" | on |
| | Compress and remove duplicate objects | on |

Settings are stored in `~/.config/palimpsest/Palimpsest.conf` (on Windows, in the
registry under `HKEY_CURRENT_USER\Software\palimpsest`).

## Keyboard shortcuts

Every shortcut can be changed in Edit ▸ **Keyboard Shortcuts** (also in the Help menu).
Select a command and press the new keys. A shortcut that clashes with another one is shown
in red and must be changed before you can save. Shortcuts you give the Format commands
work inside the text editors too.

| Command | Default |
|---|---|
| **File** | |
| Open | Ctrl+O |
| Save | Ctrl+S |
| Save As | Ctrl+Shift+S |
| Close | Ctrl+F4 |
| Quit | Ctrl+Q |
| **Edit** | |
| Undo / Redo | Ctrl+Z / Ctrl+Y |
| Cut / Copy / Paste | Ctrl+X / Ctrl+C / Ctrl+V |
| Edit Text | F2 (or double-click) |
| Edit Paragraph | Shift+F2 (or Ctrl+double-click) |
| Bold / Italic / Underline (while editing text) | Ctrl+B / Ctrl+I / Ctrl+U |
| Delete | Del |
| Delete on All Pages | Shift+Del |
| Select All on Page | Ctrl+A |
| Deselect | Esc |
| Preferences | Ctrl+, |
| **Moving objects** | |
| Move by 5 pt / 0.5 pt | Arrow keys / Shift+arrow keys |
| Keep a drag straight | Shift while dragging |
| Cancel a drag, move or resize | Esc |
| Resize freely / about the centre | Shift / Alt while dragging a handle |
| **Adding text** | |
| Text tool | Ctrl+Shift+T |
| New line / add the text / cancel | Enter / Ctrl+Enter / Esc |
| Keep the tool for several texts | double-click the T button |
| **Drawing shapes** | |
| Square, circle, 15° steps / from the centre | Shift / Alt while drawing |
| Cancel the shape, then put the tool away | Esc |
| Keep a tool for several shapes | double-click the tool |
| **Arrange** | |
| Bring to Front / Bring Forward | Ctrl+Shift+] / Ctrl+] |
| Send Backward / Send to Back | Ctrl+[ / Ctrl+Shift+[ |
| **Pages** (thumbnail panel) | |
| Delete Pages | Del |
| Rotate Left / Right | Ctrl+Left / Ctrl+Right |
| Move Up / Down | Ctrl+Shift+Up / Ctrl+Shift+Down |
| Insert Pages from File | Ctrl+Shift+I |
| Extract Pages | Ctrl+Shift+E |
| **Tools** | |
| Remove Watermarks | Ctrl+Shift+W |
| **View** | |
| Zoom In / Out | Ctrl++ / Ctrl+- (or Ctrl+wheel) |
| Actual Size | Ctrl+0 |
| Fit Width / Fit Page | Ctrl+1 / Ctrl+2 |
| Thumbnails | F4 |
| **Go** | |
| First / Last Page | Ctrl+Home / Ctrl+End |
| Go to Page | Ctrl+G |

The shape tools have no default shortcut; you can give them one (Insert ▸ Shape ▸ …).

In the text editors, the usual editing keys work on the text (Ctrl+A selects the text,
Ctrl+Z undoes typing, Del deletes characters) rather than on the document.

## Command line

```text
palimpsest [file.pdf]     open the application, optionally with a file
palimpsest --version      print the version
palimpsest --self-test    check that the installation works, without opening a window
```

The self-test creates a small PDF, checks that installed fonts can be found, edits its
text in the original font and in a fallback font, makes part of it bold and underlined,
inserts an image and resizes, fades and reorders it, draws an arrow and a rounded
rectangle and restyles and resizes it, adds two lines of new text with Greek letters and
a ✓, deletes an image and a page, saves, reopens it and checks the result. It prints one
line per step and ends with `self-test passed` (exit code 0) or the step that failed.

## Troubleshooting

- **Something went wrong:** unexpected errors are shown in a dialog that says the document
  is still open, with **Show Details**, **Copy Report** (paste it into a bug report) and
  **Open Log Folder**.
- **Log files** are in `~/.local/state/palimpsest/Palimpsest/`, on Windows in
  `%LOCALAPPDATA%\palimpsest\Palimpsest\State\` (Help ▸ Open Log Folder).
  `palimpsest.log` records each start with the versions of all libraries, and any errors.
  If Palimpsest crashed hard, `crash.log` is shown once on the next start.
- **Help ▸ About** lists the versions of Python, Qt, PyMuPDF, pikepdf and fontTools.
- **"Font substituted" when you didn't expect it:** the document's font is a subset that
  only contains the characters it originally used. The new characters come from an
  installed font of the same family when there is one, so installing that font family
  gives the best match.
- **"bold simulated" or "italic simulated"** in the editor label: neither the page nor
  your system has that face of the font, so it is drawn as an outline or slanted.
  Installing the font family's bold or italic face gives the real one next time.
- **Rotated text shows as large black shapes** (only text at about 45°, 135°, 225° or
  315°, such as diagonal watermarks): FreeType 2.15.0 has a bug, fixed upstream but not
  released yet, that makes MuPDF draw such text this way. It affects Palimpsest only
  where it uses the system's PDF libraries, such as the `palimpsest-git` package on Arch.
  Only the screen is affected; saved files are fine. The AppImage and `palimpsest-bin`
  have their own FreeType and draw the text correctly.
- **No installed fonts found / "No installed font can draw…"** in the AppImage: check
  that fontconfig's tools are installed (`fc-list` should list fonts). AppImage 0.1.1
  had a bug that caused this on newer distributions; update to the latest release.
- **The app icon looks outdated** after an update: desktops cache icons; logging out and
  in again refreshes them.
- **Settings from before the rename:** earlier versions were called "PDF Editor". On its
  first start Palimpsest copies settings saved under the old name, once.

## Limitations

Palimpsest is focused on editing what's already in a PDF. It doesn't create forms, fill
them, run form JavaScript, sign documents, recognise text in scans (OCR) or add
annotations.

Text editing:

- The editors show each character's font, size, colour and style, but in an installed
  font that looks like the document's, so spacing in the editor is approximate.
- Underlines are recognised by their shape (a thin bar under the text); an underline drawn
  some other way, for example as a dashed line, isn't, and stays where it is when the text
  moves.
- Retyped characters are not kerned, so in documents that use kerning (LibreOffice,
  groff) the rest of an edited line may shift by up to about a quarter of a point.
- Which fallback fonts are available depends on the fonts installed.

New text:

- Text runs left to right on the page as you see it; there is no right-to-left text
  (Arabic, Hebrew), no shaped scripts (such as Devanagari) and no vertical writing.
- Lines are 1.2 × the largest size on them apart; there is no setting for line spacing.
- Text added by clicking, without a box, doesn't wrap: lines run on past the edge of
  the page if you make them that long.

Paragraphs:

- A PDF doesn't record how wide a paragraph is, so Palimpsest uses its longest line (and
  remembers the width and the lines of paragraphs it has wrapped itself).
- A paragraph that grows adds lines below it, which may overlap what follows; nothing is
  pushed down.
- Shrink/Condense to Fit apply to single-line edits only.
- Lists, drop caps, and columns with no gap between them may be grouped wrongly.

Objects and watermarks:

- Copy and cut take objects from one page at a time.
- While dragging or resizing, the objects are drawn above everything else; their real
  stacking order shows after the drop.
- Resize handles appear on a single selected image or drawn shape; other objects can't
  be resized yet, and images and shapes can't be rotated.
- The style controls change only shapes drawn with Palimpsest; lines and boxes that were
  already in the PDF can be moved, faded and deleted, but not restyled.
- There is no freehand drawing, no polygons and no text inside shapes.
- After a watermark layer is removed, the empty layer stays listed in the document's layer
  list.
- Watermarks inside the pixels of a scanned image can't be removed.

Files you edit with Palimpsest may contain a few private entries (named `PDFEditor…`, from
the app's first name) that help later edits: which font stands in for which, where moved
objects came from and what opacity they were given, which drawings are shapes you drew
(and their style), and how wide a re-wrapped paragraph is. Other PDF software ignores
them.

## License

Palimpsest is free software under the **GNU Affero General Public License v3.0 or later**
(AGPL-3.0-or-later), as required by PyMuPDF, which it is built on.
