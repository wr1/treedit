# treedit

[![ci](https://github.com/wr1/treedit/actions/workflows/ci.yml/badge.svg)](https://github.com/wr1/treedit/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/wr1/treedit/graph/badge.svg)](https://codecov.io/gh/wr1/treedit)
[![PyPI](https://img.shields.io/pypi/v/treedit.svg)](https://pypi.org/project/treedit/)
[![Python](https://img.shields.io/pypi/pyversions/treedit.svg)](https://pypi.org/project/treedit/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit&logoColor=white)](https://github.com/pre-commit/pre-commit)

Editor and annotator aimed at agent assisted editing of skill trees.
Review a directory tree with an agent collaborator: annotate files and folders, leave feedback on
files, lines or the structure, and let the agent answer it from the CLI.
A [treeparse](https://github.com/wr1/treeparse) toolbox with a native (Tauri) window.

Working with an agent in a clone on another machine: Sync (and `treedit sync`) commits your edits,
pulls its commits, pushes yours, and merges annotations and feedback changed on both sides. A
work-file conflict is committed with its markers and pushed for the agent to resolve, by default.

In a deep tree, right-click a folder or file and choose **Pin subtree**: a link to it stays at the
bottom of the tree pane, and clicking that link opens the path's ancestors and scrolls straight to
it. Pins are kept per root and survive a reload. Drag a row onto a folder to move it; notes,
feedback and unsaved drafts follow.

Markdown files preview with Mermaid diagrams, and with D2 diagrams through the installed `d2` CLI.
A design Markdown file — a ```` ```mermaid ```` state diagram or flowchart, or a ```` ```d2 ````
graph, plus one bullet tree per node under a heading or a top bullet named after the node — opens as
a graph with each node's tree as a transparent, foldable overlay. See
[examples/door-design.md](examples/door-design.md) and
[examples/multi-design.md](examples/multi-design.md), which holds two graphs in one file. One file
may hold several graphs: each block owns the tree sections
below it up to the next block, and the graph shown follows the editor's caret — moving into a block
turns Design mode on, or switches to that block while it is on. Any Markdown file can go into Design
mode: the **Design** button (lit when the file already holds a graph), Ctrl+Shift+D, or **Open in
Design mode** on the tree's right-click menu; each takes the block at the cursor. A spot with no
graph block offers **Start a state graph** (or press `n`), which adds a mermaid block there and opens
the first node’s name field; the file reopens in Design mode until you leave it. With the
graph focused, `n` adds a node linked from the active one, `a` a loose node (either way the next
typing names it), `l` then a click links the active node to another, dragging moves it with the
nodes under it (Shift+drag: only it), the arrows walk the graph (to the node along an edge that lies
most that way), `[` / `]` cycle through every node, including loose nodes. Tab reaches tree controls; Enter or Space edits a focused item. Delete removes it with its edges and tree, Esc cancels linking, Ctrl+Z undoes. The
trees edit in place: double-click an item to change it (empty deletes it with its children), Enter
writes it and opens the next, Tab / Shift+Tab indent and outdent; press Enter on a node or click `+`
to add an item (a node without a tree gets one). Double-click a node (or `e` / F2) to rename it: the
id changes in the graph lines and its tree heading, while edge labels and prose stay as they are.
Clicking a node shows its section in the editor beside the graph (its tree, else its first graph
line), and clicking a tree item shows that item's line; the keys stay with the graph. Every edit is
one small splice of the Markdown in the editor beside it (change bars, drafts, save and undo as for
typing); node positions and folds go to `.treedit-layout.json`, never into the Markdown, one set
per graph block.
Click an edge to label it with its event or condition (empty removes the label); after a link, the
next typing labels the new edge. **Start a state graph** also writes skill-style front matter
(`name`, a `description` to fill in, `treedit: design`), so a prompt built from the file says what
the system is; a file marked `treedit: design` opens in Design mode until you leave it.
The graph toolbar also offers Add node, Loose node and Link. Drag the background to pan, scroll or use +/− to zoom, and choose Fit to see the whole graph. Layout separates nodes and their trees before fitting them. In Link mode, select a target with `[` / `]` and press Enter, or click it.

The agent pane folds to a thin coloured strip on the right, one segment per running agent.
Right-click a Makefile (or a `*.mk`) in the tree and choose **Make targets…** to pick a target and
run it: the command goes into a shell that is already at its prompt (or into a new session if none
is free), from the Makefile's folder, so output streams live and the shell stays open afterwards.

The Roll queue at the bottom starts minimized. Expand it to see your saved edits, unsaved drafts,
changed annotations and open feedback since the last roll; untick anything that should wait, pick a
terminal, and **Roll** sends the list as one message. Images zoom with the scroll wheel and pan when
you drag them. A `.typ` file gets a **Compile PDF** button in its file bar: it saves the file, runs
`typst compile`, and opens the resulting PDF in the viewer (even when the output is gitignored).

![Agents on the tree, a live merge into unsaved edits, several files open, change bars fading](docs/treedit.png)

## Install

```sh
uv tool install treedit      # or: pipx install treedit (Python 3.12+, Linux/macOS)
make install                 # from a checkout: the CLI plus the native window (needs Rust; make app-deps)
```

Without the `treedit-app` window, `treedit open` uses your web browser.

## Discover

```sh
treedit -h                   # command tree
treedit -j                   # machine-readable JSON schema
treedit <cmd> -h             # one branch
```

## Development

```sh
make help
```

Releases: bump the version in `pyproject.toml` and `src/treedit/__init__.py`, update `CHANGELOG.md`, then
push a `vX.Y.Z` tag; the release workflow tests, publishes to PyPI and creates the GitHub release.

## License

MIT, see [LICENSE](LICENSE). Bundles [xterm.js](https://github.com/xtermjs/xterm.js) (MIT,
`src/treedit/vendor/LICENSE-xterm.txt`).
