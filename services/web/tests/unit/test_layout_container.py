"""The page grids answer to the page's width, not the window's (PD-25, chat-ui.md, "Sharp edge").

A docked chat panel takes about 424px from the page without changing the viewport, so a `.split`
row switched by a viewport query would lay out two columns in a page too narrow for them. Each
grid's breakpoint is the content width `.page` had at the window breakpoint it replaced (window
minus two 3vw gutters), so without the panel every layout switches where it did before.
"""

import re
from pathlib import Path

_LAYOUT_CSS = Path(__file__).resolve().parents[2] / "src" / "web" / "static" / "layout.css"
_WEB_CSS = _LAYOUT_CSS.with_name("web.css")
_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)

# Grid selector -> content width (px) at which it lays out two columns.
_CONTENT_BREAKPOINTS = {
    ".split": 1391,  # was a 1480px window
    ".split-account": 1165,  # was 1240px
    ".split-overview": 921,  # was 980px
    ".split-labs": 1504,  # was 1600px
    ".split-form": 1034,  # was 1100px
    ".split-form-start": 1034,
}


def _css(path: Path) -> str:
    return _COMMENT.sub("", path.read_text())


def _container_blocks(css: str) -> list[tuple[int, str]]:
    """(min-width, body) for each `@container (min-width: Npx)` block; a body is everything up
    to the brace that closes the block."""
    blocks = []
    for match in re.finditer(r"@container\s*\(min-width:\s*(\d+)px\)\s*\{", css):
        depth, end = 1, match.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        blocks.append((int(match.group(1)), css[match.end() : end - 1]))
    return blocks


def test_the_page_is_an_inline_size_container():
    rules = re.findall(r"(?:^|\})\s*\.page\s*\{([^}]*)\}", _css(_WEB_CSS))
    assert any(re.search(r"container-type\s*:\s*inline-size", body) for body in rules)


def test_layout_css_has_no_viewport_width_queries():
    """A width query on the window is exactly what the panel breaks; height stays a media query,
    since a container query can't read the viewport's height."""
    assert not re.search(r"@media[^{]*width", _css(_LAYOUT_CSS))


def test_each_grid_switches_at_its_content_width():
    blocks = _container_blocks(_css(_LAYOUT_CSS))
    for selector, width in _CONTENT_BREAKPOINTS.items():
        pattern = re.compile(re.escape(selector) + r"\s*\{[^}]*grid-template-columns")
        found = [w for w, body in blocks if pattern.search(body)]
        assert found == [width], f"{selector} switches at {found}, expected [{width}]"


def test_sticky_columns_need_both_the_content_width_and_a_tall_window():
    css = _css(_LAYOUT_CSS)
    for match in re.finditer(r"@media\s*\(min-height:\s*640px\)\s*\{", css):
        assert re.match(r"\s*@container", css[match.end() :])
    sticky = {w for w, body in _container_blocks(css) if "position: sticky" in body}
    assert sticky == {1391, 1165, 1034}
