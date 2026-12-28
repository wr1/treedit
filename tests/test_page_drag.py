"""Tree drag-and-drop: which rows move, and where a drop lands (page.html, run in node)."""

import json
import shutil
import subprocess
from importlib import resources

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")
FUNCS = [
    "copyRoots",
    "remapMovedPath",
    "treeDropFolder",
    "treeMountOf",
    "treeDragSources",
    "planTreeDrop",
]


def js_function(src: str, name: str) -> str:
    i = src.index(f"function {name}(")
    depth = 0
    for k in range(src.index("{", i), len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i : k + 1]
    raise ValueError(name)


@pytest.fixture(scope="module")
def page():
    return (resources.files("treedit") / "page.html").read_text("utf-8")


@pytest.fixture(scope="module")
def lib(page):
    return "const parentOf = p => p.split('/').slice(0, -1).join('/');\n" + "\n".join(
        js_function(page, n) for n in FUNCS
    )


def run(lib: str, expr: str):
    prog = lib + f"\nprocess.stdout.write(JSON.stringify({expr}));"
    return json.loads(subprocess.run([NODE, "-e", prog], capture_output=True, text=True, check=True).stdout)


KNOWN = ["", "README.md", "pkg", "pkg/a.py", "pkg/b.py", "docs", "docs/guide.md", "empty"]


def plan(lib, sources, dest, known=None, mounts=None):
    return run(
        lib,
        "planTreeDrop("
        + json.dumps(sources)
        + ", "
        + json.dumps(dest)
        + ", "
        + json.dumps(known if known is not None else KNOWN)
        + ", "
        + json.dumps(mounts if mounts is not None else [])
        + ")",
    )


def test_drop_on_a_file_lands_in_its_folder(lib):
    assert run(lib, "treeDropFolder('pkg/a.py', 'file')") == "pkg"
    assert run(lib, "treeDropFolder('README.md', 'file')") == ""
    assert run(lib, "treeDropFolder('pkg', 'dir')") == "pkg"
    assert run(lib, "treeDropFolder('', 'dir')") == ""


def test_drag_a_selected_row_moves_the_selection_roots(lib):
    assert run(
        lib, "treeDragSources('pkg/a.py', ['pkg', 'pkg/a.py', 'README.md'], ['pkg', 'pkg/a.py', 'README.md'])"
    ) == [
        "pkg",
        "README.md",
    ]
    assert run(lib, "treeDragSources('docs/guide.md', ['pkg'], ['pkg', 'docs/guide.md'])") == ["docs/guide.md"]


def test_move_a_file_into_a_folder(lib):
    assert plan(lib, ["README.md"], "pkg") == {"moves": [{"from": "README.md", "to": "pkg/README.md"}]}


def test_move_onto_the_root(lib):
    assert plan(lib, ["pkg/a.py"], "") == {"moves": [{"from": "pkg/a.py", "to": "a.py"}]}


def test_already_in_that_folder_is_rejected(lib):
    assert plan(lib, ["pkg/a.py"], "pkg") == {"error": "Already in that folder"}


def test_cannot_move_a_folder_into_itself(lib):
    assert plan(lib, ["pkg"], "pkg") == {"error": "Cannot move a folder into itself"}
    known = [*KNOWN, "pkg/sub"]
    assert plan(lib, ["pkg"], "pkg/sub", known) == {"error": "Cannot move a folder into itself"}


def test_name_collision_is_rejected(lib):
    assert plan(lib, ["README.md"], "docs") == {"moves": [{"from": "README.md", "to": "docs/README.md"}]}
    known = [*KNOWN, "docs/README.md"]
    assert plan(lib, ["README.md"], "docs", known) == {"error": "docs/README.md already exists"}


def test_two_sources_with_the_same_name_are_rejected(lib):
    known = [*KNOWN, "other", "other/a.py"]
    assert plan(lib, ["pkg/a.py", "other/a.py"], "empty", known) == {"error": "Two items are named a.py"}


def test_opened_folders_stay_in_their_own_tree(lib):
    known = ["", "proj", "proj/a.py", "other", "other/b.py"]
    mounts = ["proj", "other"]
    assert plan(lib, ["proj/a.py"], "other", known, mounts) == {"error": "A move stays inside one opened folder"}
    assert plan(lib, ["proj"], "other", known, mounts) == {"error": "An opened folder stays where it is"}
    assert plan(lib, ["proj/a.py"], "", known, mounts) == {"error": "Drop into one of the opened folders"}
    assert plan(lib, ["proj/a.py"], "proj", known, mounts) == {"error": "Already in that folder"}
    assert plan(lib, ["other/b.py"], "other", known, mounts) == {"error": "Already in that folder"}
    known2 = [*known, "other/docs"]
    assert plan(lib, ["other/b.py"], "other/docs", known2, mounts) == {
        "moves": [{"from": "other/b.py", "to": "other/docs/b.py"}]
    }


def test_remap_follows_a_moved_folder(lib):
    assert run(lib, "remapMovedPath('pkg/a.py', 'pkg', 'lib')") == "lib/a.py"
    assert run(lib, "remapMovedPath('pkg', 'pkg', 'lib')") == "lib"
    assert run(lib, "remapMovedPath('docs/guide.md', 'pkg', 'lib')") == "docs/guide.md"


def test_page_wires_tree_drag_events(page):
    assert "addEventListener('dragstart'" in page
    assert "addEventListener('drop'" in page
    assert "application/x-treedit-paths" in page
    assert "armTreeRow(r)" in page
