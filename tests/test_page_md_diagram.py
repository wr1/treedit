"""Mermaid failures in the Markdown preview stay a line of text, not a full-screen drawing."""

from importlib import resources

import pytest


@pytest.fixture(scope="module")
def page():
    return (resources.files("treedit") / "page.html").read_text("utf-8")


def test_initialize_turns_off_mermaid_error_drawings(page):
    assert "suppressErrorRendering: true" in page


def test_parse_errors_are_caught_before_render(page):
    start = page.index("async function renderDiagram(")
    body = page[start : page.index("\n}", start)]
    assert "await m.parse(source)" in body
    assert body.index("await m.parse(source)") < body.index("m.render(")


def test_error_pictures_left_in_the_body_are_removed(page):
    start = page.index("async function renderDiagram(")
    body = page[start : page.index("\n}", start)]
    assert "querySelectorAll('[id^=\"dmmd-\"]')" in body
    assert ".forEach(n => n.remove())" in body
