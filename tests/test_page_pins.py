"""Pinned subtrees in the tree pane: label, toggle and pruning (page.html, run in node)."""

import json
import shutil
import subprocess
from importlib import resources

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


def js_function(src: str, name: str) -> str:
    i = src.index(f"function {name}(")
    depth = 0
    for k in range(src.index("{", i), len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i : k + 1]
    raise ValueError(name)


@pytest.fixture(scope="module")
def lib():
    src = (resources.files("treedit") / "page.html").read_text("utf-8")
    return "\n".join(js_function(src, n) for n in ("pinLabel", "pinToggle", "livePins"))


def run(lib: str, expr: str):
    prog = lib + f"\nprocess.stdout.write(JSON.stringify({expr}));"
    return json.loads(subprocess.run([NODE, "-e", prog], capture_output=True, text=True, check=True).stdout)


def test_pin_label_shows_the_last_two_segments(lib):
    assert run(lib, "pinLabel('packages/ui/src', 'repo')") == "ui/src"
    assert run(lib, "pinLabel('src', 'repo')") == "src"
    assert run(lib, "pinLabel('', 'repo')") == "repo"


def test_pin_toggle_appends_and_removes(lib):
    assert run(lib, "pinToggle([], 'a')") == ["a"]
    assert run(lib, "pinToggle(['a'], 'b')") == ["a", "b"]
    assert run(lib, "pinToggle(['a', 'b'], 'a')") == ["b"]
    assert run(lib, "pinToggle(['a'], 'a')") == []


def test_live_pins_drops_paths_that_are_gone(lib):
    assert run(lib, "livePins(['a', 'b', 'gone'], ['a', 'b', 'c'])") == ["a", "b"]
    assert run(lib, "livePins(['a'], ['a'])") == ["a"]
    assert run(lib, "livePins('not a list', ['a'])") == []
    assert run(lib, "livePins([1, 'a'], ['a'])") == ["a"]
