"""Turn the text that the notebooks generate into HTML outputs.

MyST renders a `text/markdown` cell output as plain text: `**bold**`, `*Table 3.1 – ...*` and `` `code` ``
would show up literally, in a monospace block. The helpers of the three `report_data.py` modules therefore
convert their Markdown to HTML here and display that instead.

Links to another chapter (`references.md`, `../milestone1/statistics.ipynb`) are rewritten to the URL of that
page on the built site, so they work from the generated text too.
"""

import html
import os
import re
from pathlib import Path

import markdown as _markdown
from IPython.display import HTML, display

ROOT = Path(__file__).resolve().parent
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")


def _page_slugs():
    """{'milestone2/statistics': 'statistics-1', ...}: the URL of every page, in the order of myst.yml.

    MyST names a page after its file; a name already taken gets -1, -2, ... in table-of-contents order.
    The first page (intro.md) is the site root.
    """
    files = re.findall(r"^\s*-\s*file:\s*(\S+)", (ROOT / "myst.yml").read_text(encoding="utf-8"), re.M)
    slugs, used = {}, {}
    for position, file in enumerate(files):
        page = str(Path(file).with_suffix("")).replace("\\", "/")
        if position == 0:
            slugs[page] = ""
            continue
        stem = Path(file).stem.lower()
        count = used.get(stem, 0)
        used[stem] = count + 1
        slugs[page] = stem if count == 0 else f"{stem}-{count}"
    return slugs


SLUGS = _page_slugs()


def _rewrite_link(target, folder):
    """`references.md#x` written in `milestone2/` → `<BASE_URL>/references-1#x`; other links unchanged."""
    path, _, anchor = target.partition("#")
    if not path.endswith((".md", ".ipynb")) or "://" in path:
        return target
    page = os.path.normpath(os.path.join(folder, path)).replace("\\", "/")
    page = str(Path(page).with_suffix("")).replace("\\", "/")
    if page not in SLUGS:
        return target
    url = f"{BASE_URL}/{SLUGS[page]}"
    return url + (f"#{anchor}" if anchor else "")


def to_html(text, folder):
    """Markdown (paragraphs, lists, bold, italics, code, links) → HTML, with chapter links resolved."""
    text = re.sub(r"\]\(([^)\s]+)\)", lambda m: f"]({_rewrite_link(m.group(1), folder)})", text)
    return _markdown.markdown(text, extensions=["sane_lists"])


def inline_html(value):
    """One table cell: `code`, **bold** and *italics* as HTML, everything else escaped."""
    if not isinstance(value, str):
        return value
    text = html.escape(value, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![*\w])\*([^*]+)\*(?![*\w])", r"<em>\1</em>", text)
    return text


def md(text, folder):
    display(HTML(to_html(text, folder)))


def caption(text, folder):
    """The caption of a table (above it) or of a figure (below it), in italics.

    A caption that starts with "Table 3.2" or "Figure 3.2" gets the anchor `table-3-2` / `figure-3-2`, so other
    pages can link to it (`statistics.ipynb#table-3-2`).
    """
    body = to_html(text, folder).removeprefix("<p>").removesuffix("</p>")
    number = re.match(r"\s*(Table|Figure)\s+(\d+(?:\.\d+)*)", text)
    anchor = f' id="{number.group(1).lower()}-{number.group(2).replace(".", "-")}"' if number else ""
    display(HTML(f'<p class="caption"{anchor} style="font-style:italic;color:#55534e;margin:0.4em 0;">'
                 f"{body}</p>"))


def table(frame, caption_text, folder, formats=None, index=False):
    """A DataFrame with its caption above, thousands separators and optional number formats.

    Text cells may hold Markdown (`ok`, **all kinds**); it is converted so it does not show literally.
    """
    caption(caption_text, folder)
    frame = frame.copy()
    def has_text(values):   # object or (pandas 3) str dtype holding at least one string
        return any(isinstance(v, str) for v in values)

    for column in frame.columns:
        if has_text(frame[column]):
            frame[column] = frame[column].map(inline_html).astype(object)
    if index and has_text(frame.index):
        frame.index = frame.index.map(inline_html)
    renamed = {c: inline_html(c) for c in frame.columns if isinstance(c, str) and inline_html(c) != c}
    frame = frame.rename(columns=renamed)
    formats = {renamed.get(c, c): f for c, f in (formats or {}).items()}
    styler = frame.style.format(formats, thousands=",", na_rep="–")
    display(styler if index else styler.hide(axis="index"))
