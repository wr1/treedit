# Changelog

## Unreleased

- Tree: drag a file or folder onto another folder to move it. Dropping on a file
  moves into that file's folder. A multi-selection moves together, a collapsed
  folder opens if you hold the drag over it, and notes, feedback and unsaved
  drafts follow the new path. The root and an opened folder stay put.

- Editor: `Ctrl/Cmd+X` with no selection cuts the current line — the line and its newline go to the
  clipboard, the caret moves to the start of the next line, and undo restores it. With a selection
  it cuts the selection as before. Works in the main editor and the stacked section editors.

- Tree: right-click a row and choose **Pin subtree** to keep a link to it at the bottom of the tree
  pane. Clicking the link opens the path's ancestors (and the folder itself) and scrolls straight to
  its row; the × unpins it. Pins are kept per root in local storage and survive a reload, and a pin
  whose subtree is deleted goes away on the next refresh. The tree now scrolls inside the pane, so
  the pinned links and the timeline stay put.

- Editor: `Tab` / `Shift+Tab` in a Markdown file now move the block at the caret, not just one
  line. On a bullet, the item and its continuation and child lines move together, so the list keeps
  its shape; on prose, the paragraph (or the heading, blockquote or table row) moves as one block.
  A multi-line selection still indents every line it touches, and inside a fenced code block `Tab`
  remains an ordinary indent.

- Design mode: one Markdown file may hold several graphs. Every ```` ```mermaid ```` state diagram or
  flowchart and every ```` ```d2 ```` block is its own graph, and each block owns the tree sections
  below it, up to the next block. The graph on the canvas follows the editor's caret: moving into a
  block turns Design mode on, and switching blocks switches the graph without taking focus from the
  editor. The **Design** button, Ctrl+Shift+D and **Open in Design mode** act on the block at the
  cursor, and **Start a state graph** writes the new block there. Node positions and folds are kept
  per block in `.treedit-layout.json` (`"2:S1"`, `"2:S1 › item"`); bare keys from older files are read
  as the first block's and rewritten prefixed on the next save. An edit in one block never touches
  another block's lines. [examples/multi-design.md](examples/multi-design.md) holds a state diagram
  and a flowchart side by side, both with an `Idle` node, to see the switch.

## 0.1.1 - 2026-11-09

- Markdown preview: a Mermaid block that does not parse now shows one short line of error text instead
  of Mermaid's full-screen error drawing. The library no longer parks its error picture in the page, and
  any left over from an earlier render is removed.

- Design mode: Minder's mind-map keys (phase1geo/Minder defaults). The mind map now has its own
  keyboard selection: click an item or press `→` on a state to enter it. On an item, `Tab` adds a child,
  `Enter` adds a sibling after it (`Shift+Enter`: before) and `Shift+Tab` adds a parent. `→` / `←` go to
  the child / parent and `↑` / `↓` to the siblings, without wrapping; `h j k l`, `a`, `c`, `m`, `n` / `p`
  and PageUp / PageDown also work. `Alt+↑` / `Alt+↓` reorder, `Alt+←` moves an item out a level, and
  `Alt+→` lifts its children. `Del` / Backspace deletes the branch (`Shift`: only the item, its children
  stay), `f` folds it (`Shift+F`: the whole branch), `e` / `F2` edits it, `Shift+C` / `2` centres it, and
  `Esc` goes back to the state. On a state, `Tab` adds a mind-map item and `Enter` adds a state
  (`Shift+Enter`: a linked one). While typing, `Enter` opens the next sibling, `Tab` a child and
  `Shift+Tab` a parent; `Esc` ends the edit and keeps the text. `0`, `1`, `=` and `-` zoom without
  `Ctrl` (Chrome takes `Ctrl+1` / `Ctrl+2`). `Ctrl+?` toggles the key list, and `Ctrl+Shift+Z` redoes.
  Every change is one undo step and touches only its own lines.
  **Changed keys:** `Enter` on a state used to add a mind-map item (now `Tab`); `Tab` used to move to the
  tree controls; `Tab` / `Shift+Tab` while typing used to indent / outdent; `Esc` while typing used to
  discard the edit.

- Design mode: the bar of keys under the canvas is now a small `?` button in the canvas corner. The full
  list appears on hover, on keyboard focus, or with `?` while the graph has focus, and Esc hides it.
  Clicking `?` leaves focus where it was, and typing in a name or item box never opens the list. The
  drawing gets the space back: at 1366×768 the canvas is 495 px tall instead of 220. The DESIGN and
  LINK badges are smaller.

- Design mode now has two layout levels. **States** are laid out as a fixed tidy tree: one row per rank,
  each parent over its children, and no edge crossings in the sample graphs. Saved positions are kept;
  Layout gives the same picture every time. Each state's bullet tree is drawn as a **mind map**
  branching to the right of the state, in Minder's style: even branch and sibling spacing, and a `−`/`+`
  on each branch to fold it (`f` folds the active state's map). An unfolded map reserves its own space,
  so it never covers another state, map or edge. Other states move only as far as needed, and folding
  gives the space back. Fold state is saved as `"folded"` in `.treedit-layout.json`.
- Design mode: the view no longer shrinks the graph to fit (this replaces the "shrink to fit" entry
  below). It opens at actual size, and on an edit it pans only as far as needed to show the node, with
  a 200 ms ease. Ctrl+0 is actual size, Ctrl+1 fits, and Shift+C centres. A new node goes to the
  nearest free spot by its source, and a rename that makes a node wider moves only that node. Neither
  pushes other states.
- Design mode: fixed the name box losing focus right after `n`/`a` in Chrome. A redraw from the resize
  observer blurred the input and committed the default name, so the next keys went to the canvas.

- Design mode: click an edge to label it (state `A --> B : x`, flowchart `A -->|x| B`, d2 `a -> b: x`;
  empty removes it), and a new link opens its label box so the next typing labels it. **Start a
  state graph** writes skill-style front matter (`name` from the file name, a `description`
  placeholder, `treedit: design`); `treedit: design` lights the Design button and opens the file in
  Design mode unless you left it, and the parser never reads front matter as a node tree.
- Design UX: visible node/link controls, background pan, zoom and Fit, tree-aware layout spacing, separate return-edge labels and visible self-loop labels. Keyboard users can cycle all nodes with `[` / `]`, link with Enter, and Tab to editable tree items.
- Design mode: the key strip below the graph is one line, with **all keys** opening the full list over the graph. It no longer grows or shrinks with the pane, so resizing the window does not change the canvas height and re-centre the graph.

- Design mode: drag nodes with the mouse (the view stays put after a drop; Layout or a resize
  re-centres it), and edit the node trees on the canvas: double-click an item to edit it (empty
  deletes it with its children), Enter writes it and opens the next item, Tab / Shift+Tab indent and
  outdent, Esc cancels; Enter on a node or its `+` adds an item, and a node with no tree gets a new
  section. Double-click a node (or `e` / F2) to rename it in place: the id changes in the graph
  lines (edges, declarations, `state "…" as`) and the tree heading, never in labels or prose, and its
  position moves with it. Each write is one undo step of the editor.
- Design mode: **Layout** and a file's first layout shrink the graph to fit the pane, counting each
  node's tree overlay (an estimate from its rows), and the view centres on the nodes with their trees.
- Design mode: the arrow keys walk the graph instead of moving the node: each goes along an edge (in
  or out) to the neighbour lying most in that direction, selecting it and showing its section in the
  editor. Nodes move by dragging.
- Design mode: dragging a node moves the nodes under it too (its descendants in a breadth-first tree
  from `[*]` and the nodes nothing points to, so back edges never drag the whole graph); Shift+drag
  moves only the node.
- Design mode: `n` adds a node linked from the active node (one undo step; the new edge line declares
  it), `a` adds a loose node; either opens the new node's name box, so the next typing names it.
- Design mode: clicking a node selects its section in the editor beside the graph and scrolls it in
  (its tree, else the first graph line naming it); clicking a tree item does the same for its line.
  The graph keeps keyboard focus.
- Design mode on any Markdown file: the **Design** button shows for every `.md` (lit when a graph is
  found), Ctrl+Shift+D toggles it, and the tree's right-click menu has **Open in Design mode**. A
  file without a graph gets **Start a state graph** (or `n`), which inserts an empty mermaid
  `stateDiagram-v2` block after the title and intro as one undo step. The mode is remembered per
  file, so a design file reopens in it.
- Design mode for design Markdown files (a mermaid `stateDiagram`/`flowchart`/`graph` or a d2 graph
  block, plus one bullet tree per node): a **Design** toggle beside Preview shows the graph with
  transparent, foldable tree overlays, a force layout (on load and from **Layout**), a
  mode badge, a link-mode badge, a key strip and a "what changed" line
  (`added node S1 · line 16`). Keys act only while the graph has focus: `n`/`a` add a node, `l`
  link mode then click a target, arrows (Shift: ×5) move, Delete/Backspace delete a node with its
  edges and tree, Esc cancels linking, Ctrl+Z / Ctrl+Y undo and redo. The Markdown stays the
  source: `designCore()` parses it and serializes edits as minimal splices (untouched lines,
  comments, prose and node order stay byte-for-byte), applied to the editor buffer as one undo step
  each, so drafts, change bars, save, merge, history and `treedit edits` work unchanged. Node
  positions live in a `.treedit-layout.json` sidecar at the root (one line per file; `GET`/`PUT
  /api/layout`), so moving nodes never touches the Markdown diff. Sample: `examples/door-design.md`.
- Typst: a **Compile PDF** button in the file bar saves the `.typ` file, compiles it with
  `typst compile` beside it, and opens the PDF in the viewer. The PDF stays visible in the tree even
  when `.gitignore` hides it, so the viewer can find it.
- A Roll queue at the bottom of the window, minimized by default: your saved edits, unsaved drafts,
  changed annotations and open feedback since the last roll, each one tickable to hold it back.
  Roll sends the ticked list to the chosen agent-pane terminal and records it, so the next queue
  starts empty; held items wait for a later roll. The record lives in the treedit state dir, keyed
  by the root's first commit, so it survives a reload and resets for a new repository.
- Images in the plot viewer zoom with the scroll wheel around the pointer and pan when you drag
  them (with pointer capture, so the drag can leave the pane); no modifier key is needed.
- A GitHub Dark theme (`github dark` in the theme menu), following github.com's dark palette.
- Makefiles: right-click a Makefile (or a `*.mk`) in the tree and choose **Make targets…** to see
  its targets (with `##` descriptions) and run one. The command is typed into a shell that is
  already at its prompt (the one you are in when it qualifies, else the latest free one), so no new
  terminal is opened when one can take it; only when no shell is free does it start a session. It
  runs from the Makefile's folder either way, so output streams live and the shell stays open after
  it finishes. The default target is preselected; the list can be filtered.
- Sync with the remote: the header's Sync button (and `treedit sync`) commits your edits, pulls with
  rebase, pushes, and merges a conflicting `.treenotes.json` entry by entry, so annotations and
  feedback travel between a treedit here and an agent working in a clone. Notes on both sides
  survive; a new feedback id is renumbered, never dropped. A conflict in any other file is committed
  with its markers and pushed by default, so the remote agent resolves it (the Sync dot then shows
  "conflict pushed"); `treedit sync --no-push-conflict` aborts and lists the files instead.
  `treedit sync --no-commit` is the remote side's half: push what is committed, pull the rest. A dot
  on the Sync button (and `/api/sync` / `treedit sync`) detects unresolved conflict markers directly
  in tracked files (`conflicts: [...]`, `state: "conflict"`), so the warning stays active across
  later commits on other files until the markers are resolved.
- Markdown preview: `$…$`, `$$…$$`, `\(…\)` and `\[…\]` render with KaTeX, loaded only when a
  preview has math. Math is cut out of the Markdown before marked parses it, so TeX escapes
  (`\%`, `\_`, `\\`) survive, `*` and `_` inside a formula are not read as emphasis, and code
  blocks keep their dollar signs. The table renderer then displays formulas in headers and cells;
  KaTeX ships as a vendored library with woff2 fonts.
- Markdown preview: GFM pipe tables render in their own scroll box at their natural column width,
  with the delimiter row's alignment, a header band and zebra rows. A wide table (a DEL sweep with
  a column per load case) scrolls sideways inside the preview instead of squeezing its headers into
  one word per line or pushing the whole pane sideways.
- Markdown preview: Preview in the file bar opens beside the source instead of covering it, follows
  edits as you type, and scrolls to keep the block under the caret in view. It renders with marked,
  sanitized with DOMPurify. A ```mermaid block
  renders in the window; a ```d2 block renders through the installed d2 CLI and is shown as a
  sandboxed image. Links are followed by clicking: another Markdown file opens in the preview,
  `#section` scrolls to the heading, and web links open in a new tab. In the source editor,
  Ctrl/Cmd/Alt+click a link (the pointer changes over it). Relative images follow the file.
- The agent pane now folds to a thin strip on the right edge (the » chevron at its top left): one
  segment per session, green when it just wrote, amber when connected but idle, red when
  disconnected, grey when ended. Click the strip to unfold; sessions keep running while folded.
- Delete from the tree: the row's right-click menu, the Delete button, or Del on a focused row removes
  the selection. A file git tracks is removed with `git rm`, so it leaves the index too. It asks first
  only when the deletion cannot be undone: an untracked path, or one whose annotation would be dropped.
- Three more window themes: GitHub light, Gruvbox and Evening (a warm dark).
- Markdown lists: Tab/Shift+Tab move a bullet by one of the file's own nesting levels (2 spaces, 4
  spaces or tabs) instead of always 2; Shift+Tab at the left margin drops the bullet/number/task
  marker, so the item leaves the list.
- Right-click an SVG row and choose **Open in Inkscape** to edit it in Inkscape on the machine
  running the treedit server (only that one app is allowed; needs Inkscape installed).
- PDF previews rasterise pages server-side with Poppler (`pdfinfo`/`pdftoppm`) and show a page
  counter with ‹ › controls; WebKit/Tauri has no dependable inline PDF viewer. If Poppler is not
  installed the old browser-viewer fallback is used.
- The tree keeps its scroll position when a row is selected, a folder opens, or a live refresh
  rebuilds the rows; it no longer jumps back to the top.
- Keyboard navigation: Ctrl+Shift+Left/Right move focus between the tree, editor and agent panes
  (wrapping around). In the tree pane, Ctrl+Shift+Up/Down or plain Up/Down move the selection and
  Enter opens a file or folds a folder. Ctrl/Cmd+N opens New….
- Window: a New… action creates files or folders at any depth from one multiline box (one path per
  line; an extension picks a file, a trailing / a folder), with missing parents. It creates and logs
  them in one go and selects the first new node, without a dry-run or a post-create dialog.
- `treedit new PATH...`: create files and folders at any depth with every missing parent. The last name
  decides the kind: an extension (`.md`, `.xx`) makes a file, no extension a folder (`v1.0/` asks for a
  dotted folder with a trailing slash). Prints each entry created; existing paths error unless
  `--exist-ok`; `--dry-run` previews. The window's New… follows the same rule instead of offering
  separate New file and New folder actions.
- Every state-changing command prints a confirmation line; `--json` after a command gives machine output
  (`treedit -j` alone still prints the schema). New `annotation rm`.
- Strict validation: `annotation mv` with nothing on SRC, `fb add` on a missing path and out-of-range or
  malformed `--lines` exit non-zero.
- Append-only change log (`.treenotes.log.jsonl`, who/when/before/after) of annotations, feedback and
  `treedit new`; `treedit log`, `treedit undo [SEQ]` and `treedit fb restore ID`. Removed feedback ids are
  not reused. Undoing `new` removes only what it created, while files are still empty and folders empty.

## 0.1.0 - 2026-10-06

First release.

- `treedit open`: edit a directory tree in a native (Tauri) window or the browser, with annotations, feedback
  for the agent (on paths, lines or several paths), live refresh, drafts, change bars, git history and an
  agent terminal pane.
- `treedit print`: the annotated tree, coloured by word count (token estimates in skill trees).
- `treedit annotation`, `treedit fb`, `treedit edits`, `treedit context`: the agent's side, from the CLI.
- `treedit skill install`: the agent skill for Claude Code and Hermes.
- A treedit logo: in the page header, as favicon, as the app window icon, and in window switchers
  (`make desktop` installs the icon and a hidden `treedit-app.desktop`; `make tool` runs it).
- `treedit open A B` (and `print`): several folders in one tree, each with its own notes, feedback,
  gitignore, drafts and history; feedback ids read `name:N`, and `$TREEDIT_ROOTS` lists the folders.
  Feedback on the top level or across folders, and the top-level annotation, go to the folders'
  common parent's `.treenotes.json` (ids `*:N`).
- The editor merges your unsaved edits three-way with changes on disk, so text is never doubled.
