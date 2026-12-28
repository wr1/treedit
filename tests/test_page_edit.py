"""Cut the current line with Ctrl/Cmd+X (page.html, run in node)."""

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
    return js_function(src, "lineCutRange")


def run(lib: str, expr: str):
    prog = lib + f"\nprocess.stdout.write(JSON.stringify({expr}));"
    return json.loads(subprocess.run([NODE, "-e", prog], capture_output=True, text=True, check=True).stdout)


def test_cut_takes_the_line_and_its_newline(lib):
    assert run(lib, "lineCutRange('one\\ntwo\\nthree', 5)") == [4, 8]  # "two\n"
    assert run(lib, "lineCutRange('one\\ntwo\\nthree', 0)") == [0, 4]  # "one\n"
    assert run(lib, "lineCutRange('one\\ntwo\\nthree', 13)") == [8, 13]  # the last line, no newline


def test_a_caret_anywhere_in_the_line_takes_the_whole_line(lib):
    assert run(lib, "lineCutRange('one\\ntwo', 4)") == [4, 7]
    assert run(lib, "lineCutRange('one\\ntwo', 6)") == [4, 7]


def test_an_empty_last_line_takes_the_newline_before_it(lib):
    assert run(lib, "lineCutRange('one\\n', 4)") == [3, 4]
    assert run(lib, "lineCutRange('one\\n\\n', 5)") == [4, 5]


def test_an_empty_document_cuts_nothing(lib):
    assert run(lib, "lineCutRange('', 0)") == [0, 0]
