# treedit

[![ci](https://github.com/wr1/treedit/actions/workflows/ci.yml/badge.svg)](https://github.com/wr1/treedit/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/wr1/treedit/graph/badge.svg)](https://codecov.io/gh/wr1/treedit)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fwr1%2Ftreedit%2Fmaster%2Fpyproject.toml)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit&logoColor=white)](https://github.com/pre-commit/pre-commit)

Review a directory tree with an agent: edit files, annotate paths, leave feedback, and let the agent answer from the CLI. A [treeparse](https://github.com/wr1/treeparse) toolbox with a native Tauri window.

![Agents on the tree, a live merge into unsaved edits, several files open, change bars fading](docs/treedit.png)

## Install

```sh
uv tool install treedit      # or: pipx install treedit (Python 3.12+, Linux/macOS)
make install                 # from a checkout: CLI plus the native window (needs Rust; make app-deps)
```

Without `treedit-app`, `treedit open` uses the web browser.

## Open

```sh
treedit open .                    # this folder
treedit open . --agent claude     # agent in the right pane
treedit open PATH -r HOST         # PATH on another machine, over ssh
treedit open A B                  # several folders in one window
```

## Window

- **Tree.** Files and folders, coloured by size. Filter in the header; Enter searches file contents. Drag a row onto a folder to move it. Right-click to pin, copy, or delete. Notes and feedback follow a rename.
- **Editor.** Text files, Markdown preview (Mermaid, and D2 if `d2` is installed), plots, and Typst (`Compile PDF`). `Ctrl/Cmd+S` saves. The tree refreshes when the disk changes.
- **Agent pane.** A shell or agent (`--agent`). Right-click a Makefile to run a target. The pane folds to a thin strip.
- **Roll queue.** Saved edits, drafts, annotation changes, and open feedback since the last roll, sent as one message.

## Agent

Annotations are your standing comments on files and folders. Feedback is a request on a path, on lines, or on the tree. Both live in `.treenotes.json` (or `notes/.treenotes.json`).

```sh
treedit skill install     # teach Claude Code / Hermes the review loop
treedit fb ls             # open feedback
treedit annotation ls     # standing comments
treedit context           # what the window has selected
```

On another machine, **Sync** (and `treedit sync`) commits your edits, pulls the agent's commits, and merges notes changed on both sides.

## Design mode

A Markdown file with a Mermaid or D2 graph, plus one bullet tree per node, opens as a graph with foldable mind maps. See [examples/door-design.md](examples/door-design.md) and [examples/multi-design.md](examples/multi-design.md). **Design**, `Ctrl+Shift+D`, or the tree menu opens the block at the cursor. Press `?` on the canvas for the keys.

## CLI

```sh
treedit -h                # command tree
treedit -j                # JSON schema
treedit print             # annotated tree
```

## Development

```sh
make help
```

Release: bump the version in `pyproject.toml` and `src/treedit/__init__.py`, update `CHANGELOG.md`, then push a `vX.Y.Z` tag.

## License

MIT, see [LICENSE](LICENSE). Bundled libraries and their licenses are in `src/treedit/vendor/`.
