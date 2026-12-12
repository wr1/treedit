"""Markdown list indent/outdent helpers (page.html, run in node)."""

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
    return "\n".join(js_function(src, n) for n in ("mdIndentUnit", "mdIndentLines", "mdBlockRange"))


@pytest.fixture(scope="module")
def edit_lib():
    src = (resources.files("treedit") / "page.html").read_text("utf-8")
    return (
        "\n".join(js_function(src, n) for n in ("mdIndentUnit", "mdIndentLines", "mdBlockRange", "indentMarkdown"))
        + """
const replaceRange = (ta, a, b, text) => { ta.value = ta.value.slice(0, a) + text + ta.value.slice(b); ta.selectionStart = a + text.length; ta.selectionEnd = a + text.length; };
const ta = (value, a, b) => ({ value, selectionStart: a, selectionEnd: b, setSelectionRange(x, y) { this.selectionStart = x; this.selectionEnd = y; } });
"""
    )


def run(lib: str, expr: str):
    prog = lib + f"\nprocess.stdout.write(JSON.stringify({expr}));"
    return json.loads(subprocess.run([NODE, "-e", prog], capture_output=True, text=True, check=True).stdout)


def unit(lib: str, text: str):
    return run(lib, f"mdIndentUnit({json.dumps(text)})")


def outdent(lib: str, lines, unit_="  "):
    return run(lib, f"mdIndentLines({json.dumps(lines)}, true, {json.dumps(unit_)})")


def indent(lib: str, lines, unit_="  "):
    return run(lib, f"mdIndentLines({json.dumps(lines)}, false, {json.dumps(unit_)})")


def test_default_level_is_two_spaces(lib):
    assert unit(lib, "- a\n- b\n") == "  "


def test_level_follows_the_files_own_nesting(lib):
    assert unit(lib, "- a\n    - b\n") == "    "
    assert unit(lib, "- a\n  - b\n    - c\n") == "  "
    assert unit(lib, "- a\n\t- b\n") == "\t"


def test_outdent_removes_one_level(lib):
    assert outdent(lib, ["    - b"], "    ") == ["- b"]
    assert outdent(lib, ["  - b"], "  ") == ["- b"]
    assert outdent(lib, ["\t- b"], "\t") == ["- b"]


def test_outdent_a_top_level_bullet_removes_the_marker(lib):
    assert outdent(lib, ["- a"]) == ["a"]
    assert outdent(lib, ["* a"]) == ["a"]
    assert outdent(lib, ["1. a"]) == ["a"]
    assert outdent(lib, ["- [ ] a"]) == ["a"]
    assert outdent(lib, ["- [x] a"]) == ["a"]


def test_outdent_leaves_plain_prose_alone(lib):
    assert outdent(lib, ["plain"]) == ["plain"]
    assert outdent(lib, ["  prose"], "  ") == ["prose"]


def test_indent_adds_one_level(lib):
    assert indent(lib, ["- a"], "  ") == ["  - a"]
    assert indent(lib, ["- a", "", "- b"], "    ") == ["    - a", "", "    - b"]


def block(lib: str, md: str, i: int):
    return run(lib, f"mdBlockRange({json.dumps(md.split(chr(10)))}, {i})")


def test_a_bullet_block_is_the_item_and_its_subtree(lib):
    md = "- a\n  - b\n    more\n- c\n"
    assert block(lib, md, 0) == [0, 2]
    assert block(lib, md, 1) == [1, 2]
    assert block(lib, md, 2) == [1, 2]  # a continuation line belongs to its item
    assert block(lib, md, 3) == [3, 3]


def test_a_loose_item_keeps_its_blank_line_but_not_the_next_item(lib):
    md = "- a\n\n  - b\n- c\n"
    assert block(lib, md, 0) == [0, 2]
    assert block(lib, md, 3) == [3, 3]


def test_tabs_and_numbered_items_follow_the_same_rule(lib):
    md = "- a\n\t- b\n\t\tmore\n- c\n"
    assert block(lib, md, 0) == [0, 2]
    assert block(lib, md, 1) == [1, 2]
    numbered = "1. a\n   1. b\n2. c\n"
    assert block(lib, numbered, 0) == [0, 1]
    assert block(lib, numbered, 1) == [1, 1]
    assert block(lib, numbered, 2) == [2, 2]


def test_a_paragraph_block_stops_at_a_blank_line_or_another_block(lib):
    md = "one\ntwo\n\nthree\n- a\n"
    assert block(lib, md, 0) == [0, 1]
    assert block(lib, md, 1) == [0, 1]
    assert block(lib, md, 3) == [3, 3]
    assert block(lib, md, 4) == [4, 4]  # a bullet is its own block, not the paragraph above


def test_a_heading_is_one_block_and_a_blockquote_is_contiguous(lib):
    md = "## Title\n> a\n> b\nprose\n"
    assert block(lib, md, 0) == [0, 0]
    assert block(lib, md, 1) == [1, 2]
    assert block(lib, md, 2) == [1, 2]
    assert block(lib, md, 3) == [3, 3]


def test_a_fence_and_a_blank_line_have_no_block(lib):
    md = "```js\nconst a = 1;\n```\n\nprose\n"
    assert block(lib, md, 0) is None
    assert block(lib, md, 1) is None
    assert block(lib, md, 2) is None
    assert block(lib, md, 3) is None


def edit(lib: str, md: str, at: int, out: bool, end=None):
    sel = at if end is None else end
    return run(
        lib,
        f"(() => {{ const t = ta({json.dumps(md)}, {at}, {sel}); indentMarkdown(t, {str(out).lower()}); return t; }})()",
    )


def test_tab_indents_the_whole_bullet_subtree(edit_lib):
    r = edit(edit_lib, "- a\n  - b\n- c\n", 2, False)
    assert r["value"] == "  - a\n    - b\n- c\n"  # the child moves with its item
    assert r["selectionStart"] == 4


def test_shift_tab_outdents_the_whole_bullet_subtree(edit_lib):
    r = edit(edit_lib, "  - a\n    - b\n- c\n", 4, True)
    assert r["value"] == "- a\n  - b\n- c\n"
    assert r["selectionStart"] == 2


def test_tab_indents_the_current_paragraph_block(edit_lib):
    r = edit(edit_lib, "one\ntwo\n\nthree\n", 1, False)
    assert r["value"] == "  one\n  two\n\nthree\n"  # the paragraph moves as one block
    assert r["selectionStart"] == 3
    assert edit(edit_lib, "one\ntwo\n", 1, True)["value"] == "one\ntwo\n"  # nothing to outdent


def test_a_fence_keeps_tab_as_an_ordinary_indent(edit_lib):
    r = edit(edit_lib, "```js\nx\n```\n", 6, False)
    assert r["value"] == "```js\n  x\n```\n"  # code editing, not a block indent


def test_a_selection_indents_its_lines_and_stays_selected(edit_lib):
    r = edit(edit_lib, "abc\n", 0, False, 2)  # even a partial selection indents its line, and is kept
    assert r["value"] == "  abc\n"
    assert (r["selectionStart"], r["selectionEnd"]) == (0, 5)
