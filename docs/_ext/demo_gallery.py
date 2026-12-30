"""Draw the demo catalog as a gallery of cards with screenshots.

``demos/index.rst`` lists every demo as a definition: a link to its folder on
GitLab, then a description. That is also what the plain-text docs show, which
coding agents read. In HTML this extension turns each list into cards, and
``_static/js/demo_gallery.js`` adds the filters above them. A card links to the
demo's code, and has a *Try it* button if ``live_demos.py`` knows where the demo
runs.

A demo's screenshot is ``_static/images/gallery/<path with / replaced by __>.png``.
Demos without one, such as those that show nothing special to participants,
get a card with only text, after the others.
"""

import html
import re
from pathlib import Path

from docutils import nodes
from live_demos import code_url, live_button

PAGE = "demos/index"
GALLERY_DIR = Path("_static") / "images" / "gallery"
_DEMO_URL = re.compile(r"/-/tree/master/demos/([^/].*?)/?$")
#: Words that a folder name can't spell with its capitals.
_SPELLING = {
    "3d": "3D",
    "api": "API",
    "gibbs": "Gibbs",
    "html": "HTML",
    "javascript": "JavaScript",
    "js": "JS",
    "jspsych": "jsPsych",
    "mcmcp": "MCMC with people",
    "midi": "MIDI",
    "s3": "S3",
    "sql": "SQL",
    "surveyjs": "SurveyJS",
    "svg": "SVG",
    "unity": "Unity",
}


def demo_path(term):
    """Return the demo that a definition's term links to, or None."""
    link = next(iter(term.findall(nodes.reference)), None)
    match = _DEMO_URL.search(link.get("refuri", "")) if link is not None else None
    return match[1] if match else None


def demo_title(path):
    """Turn ``experiments/create_and_rate/basic`` into ``Create and rate: basic``."""
    parts = [
        " ".join(_SPELLING.get(word, word) for word in part.split("_"))
        for part in path.split("/")[1:]
    ]
    title = ": ".join(parts)
    return (
        title
        if title.split()[0] in _SPELLING.values()
        else title[0].upper() + title[1:]
    )


def _screenshot(app, path):
    """Return the file name of a demo's screenshot, or None."""
    image = path.replace("/", "__") + ".png"
    return image if (Path(app.srcdir) / GALLERY_DIR / image).exists() else None


def _card(app, path, definition):
    image = _screenshot(app, path)
    shot = (
        f'<img src="../_static/images/gallery/{image}" width="390" height="760" '
        'alt="" loading="lazy">'
        if image
        else ""
    )
    title = html.escape(demo_title(path))
    card = nodes.container(classes=["demo"])
    card += nodes.raw(
        "",
        f'<div class="shot{"" if image else " none"}">{shot}</div>'
        f'<p class="name"><a href="{html.escape(code_url(path))}">{title}</a></p>'
        f'<p class="path">{html.escape(path)}</p>',
        format="html",
    )
    card += [child.deepcopy() for child in definition.children]
    card += nodes.raw("", live_button(app, path, demo_title(path)), format="html")
    return card


def _draw_gallery(app, doctree, docname):
    if docname != PAGE or app.builder.format != "html":
        return
    for listing in list(doctree.findall(nodes.definition_list)):
        items = [
            (demo_path(item[0]), item[-1])
            for item in listing.children
            if isinstance(item[0], nodes.term)
        ]
        if not items or any(path is None for path, _ in items):
            continue
        # Text between pictures would leave holes in the rows of the grid.
        items.sort(key=lambda item: _screenshot(app, item[0]) is None)
        grid = nodes.container(classes=["demo-grid"])
        grid += [_card(app, path, definition) for path, definition in items]
        listing.replace_self(grid)


def _note_screenshots(app, env):
    # Redraw the page in incremental builds when a screenshot changes.
    return [PAGE] if PAGE in env.found_docs else []


def setup(app):
    app.connect("doctree-resolved", _draw_gallery)
    app.connect("env-updated", _note_screenshots)
    app.add_css_file("css/demo_gallery.css")
    app.add_js_file("js/demo_gallery.js", defer="defer")
    return {"parallel_read_safe": True, "parallel_write_safe": True}
