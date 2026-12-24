"""Sphinx directives for the homepage's elements, for use on any docs page.

- ``slides`` holds a row of ``slide`` cards to swipe through. With ``:row:``
  they stand side by side on a computer and are swiped only on a phone.
- ``game`` shows one of the games in ``docs/_extra/games``, to play in the page.
- ``browser-window`` shows a screenshot of a web page in a window.
- ``moving-list`` lets short names drift past, one name per line.
- ``step-animation`` shows an animation of the homepage's timeline. The figure
  that walks along it follows the sections with the class ``study-step``.

``docs/developer/page_blocks.rst`` shows each of them with its source. The
looks are in ``_static/css/page_blocks.css`` and the buttons and dots are added
by ``_static/js/page_blocks.js``, so without JavaScript the row still scrolls.
"""

import html
import posixpath
import re
from pathlib import Path

from docutils import nodes
from docutils.parsers.rst import directives
from sphinx.util.docutils import SphinxDirective

GALLERY = "_static/images/gallery"
GAMES = Path("_extra") / "games"

# The drawings of ``_static/js/study_steps.js``, with what readers see without
# JavaScript and what the plain-text docs say.
STEP_ANIMATIONS = {
    "describe": ("what_its_like/describe.svg", "A request typed to a coding agent"),
    "build": ("what_its_like/build.svg", "A short experiment written in Python"),
    "try": ("gallery/pipelines__simple_rating.png", "A rating page on a phone"),
    "simulate": ("what_its_like/check.svg", "Simulated participants rate chords"),
    "launch": ("what_its_like/launch.svg", "The command that starts the study"),
    "watch": ("what_its_like/watch.svg", "Participants move through the study"),
    "analyse": ("what_its_like/download.svg", "Ratings turn into averages"),
}


def _raw(markup, text=""):
    return [
        nodes.raw("", markup, format="html"),
        nodes.raw("", text, format="text"),
    ]


class Block(SphinxDirective):
    has_content = True

    def url(self, path):
        """The relative address of a file of the built site."""
        here = posixpath.dirname(self.env.docname) or "."
        return html.escape(posixpath.relpath(path, here))

    def box(self, *classes, children=()):
        node = nodes.container("", *children, classes=list(classes))
        self.set_source_info(node)
        return node

    def image(self, path, alt):
        """A picture given as in the ``image`` directive."""
        node = nodes.image(uri=directives.uri(path), alt=alt)
        self.set_source_info(node)
        return node

    def game(self, name):
        """A game's picture with a button that starts the game in its place."""
        page = Path(self.env.srcdir) / GAMES / name / "index.html"
        if not page.is_file():
            raise self.error(f"There is no game {name!r} in docs/{GAMES}.")
        self.env.note_dependency(str(GAMES / name / "index.html"))
        title = re.search(r"<title>(.*?)</title>", page.read_text(encoding="utf-8"))[1]
        address = self.url(f"games/{name}/index.html")
        return _raw(
            f'<div class="game" data-game="{address}" data-title="{title}">'
            f'<img src="{self.url(f"games/img/{name}.webp")}" alt="" loading="lazy">'
            f'<a class="btn" href="{address}" aria-label="Play {title}">Play</a></div>',
            f"[game: {html.unescape(title)}, on the documentation website]\n",
        )


class Slides(Block):
    """A row of cards to swipe through."""

    option_spec = {
        "row": directives.flag,
        "label": directives.unchanged_required,
    }

    def run(self):
        content = nodes.Element()
        self.state.nested_parse(self.content, self.content_offset, content)
        slides = [
            node
            for node in content.children
            if isinstance(node, nodes.container) and "slide" in node["classes"]
        ]
        if len(slides) < 2 or len(slides) != len(content.children):
            raise self.error("Slides hold two or more slide directives, nothing else.")
        classes = ["slides"]
        if "row" in self.options:
            classes += ["slides-row", f"slides-{min(len(slides), 4)}"]
        label = html.escape(self.options.get("label", "Slides"))
        return [
            *_raw(f'<div class="slides-frame" role="group" aria-label="{label}">'),
            self.box(*classes, children=slides),
            *_raw("</div>"),
        ]


class Slide(Block):
    """One card in ``slides``: a picture, a title and any text."""

    optional_arguments = 1
    final_argument_whitespace = True
    option_spec = {
        "eyebrow": directives.unchanged_required,
        "image": directives.unchanged_required,
        "alt": directives.unchanged_required,
        "illustration": directives.unchanged_required,
        "demo": directives.unchanged_required,
        "game": directives.unchanged_required,
    }

    def run(self):
        slide = self.box("slide")
        picture = self._picture()
        if picture:
            slide += picture
        text = self.box("slide-text")
        if "eyebrow" in self.options:
            text += nodes.paragraph(
                "", self.options["eyebrow"], classes=["slide-eyebrow"]
            )
        if self.arguments:
            title, messages = self.state.inline_text(self.arguments[0], self.lineno)
            text += nodes.paragraph("", "", *title, classes=["slide-title"])
            text += messages
        self.state.nested_parse(self.content, self.content_offset, text)
        slide += text
        return [slide]

    def _picture(self):
        chosen = {"image", "illustration", "demo", "game"} & set(self.options)
        if len(chosen) > 1:
            raise self.error("A slide has one picture at most.")
        if "image" in self.options:
            if "alt" not in self.options:
                raise self.error("A slide's image needs an :alt: that describes it.")
            image = self.image(self.options["image"], self.options["alt"])
            return self.box("slide-picture", children=[image])
        if "demo" in self.options:
            demo = self.options["demo"]
            path = f"{GALLERY}/{demo.replace('/', '__')}.png"
            self.env.note_dependency(path)
            if not (Path(self.env.srcdir) / path).is_file():
                raise self.error(f"The demo {demo!r} has no screenshot, {path}.")
            alt = self.options.get("alt", f"What participants see in {demo}")
            image = self.image(f"/{path}", alt)
            return self.box("slide-picture", "slide-phone", children=[image])
        if "game" in self.options:
            return self.box("slide-picture", children=self.game(self.options["game"]))
        if "illustration" in self.options:
            drawing = f".. illustration:: {self.options['illustration']}"
            return self.box("slide-picture", children=self.parse_text_to_nodes(drawing))
        return None


class Game(Block):
    """A game to play in the page."""

    required_arguments = 1
    has_content = False

    def run(self):
        return self.game(self.arguments[0])


class BrowserWindow(Block):
    """A screenshot of a web page, in a window."""

    required_arguments = 1
    has_content = False
    option_spec = {
        "alt": directives.unchanged_required,
        "address": directives.unchanged_required,
    }

    def run(self):
        if "alt" not in self.options:
            raise self.error("A browser window needs an :alt: that describes it.")
        address = html.escape(self.options.get("address", ""))
        return [
            self.box(
                "browser-window",
                children=[
                    *_raw(f'<div class="address" aria-hidden="true">{address}</div>'),
                    self.image(self.arguments[0], self.options["alt"]),
                ],
            )
        ]


class MovingList(Block):
    """Short names that drift past, with a button that stops them."""

    option_spec = {"label": directives.unchanged_required}

    def run(self):
        self.assert_has_content()
        names = [line.strip() for line in self.content if line.strip()]
        items = "".join(f"<li>{html.escape(name)}</li>" for name in names)
        label = html.escape(self.options.get("label", ""))
        # The copy fills the gap that the first list leaves behind.
        return _raw(
            '<div class="moving-list" role="group">'
            f'<div class="head"><span>{label}</span></div>'
            f'<div class="belt"><div class="belt-track"><ul>{items}</ul>'
            f'<ul aria-hidden="true">{items}</ul></div></div></div>',
            f"{self.options.get('label', '')} {', '.join(names)}\n".lstrip(),
        )


class StepAnimation(Block):
    """One of the animations from the homepage's timeline."""

    required_arguments = 1
    has_content = False

    def run(self):
        name = self.arguments[0]
        if name not in STEP_ANIMATIONS:
            raise self.error(
                f"There is no step animation {name!r}, only {', '.join(STEP_ANIMATIONS)}."
            )
        picture, label = STEP_ANIMATIONS[name]
        still = (
            f'<img src="{self.url(f"_static/images/{picture}")}" alt="{label}" '
            'width="250">'
        )
        # Only pages with an animation load the files for it.
        files = ""
        if not self.env.temp_data.get("step_animations"):
            self.env.temp_data["step_animations"] = True
            files = (
                f'<link rel="stylesheet" href="{self.url("_static/css/study_steps.css")}">'
                f'<script defer src="{self.url("_static/js/study_steps.js")}"></script>'
            )
        return _raw(
            f'{files}<div class="vis" data-vis="{name}">{still}</div>',
            f"[animation: {label}]\n",
        )


def setup(app):
    app.add_directive("slides", Slides)
    app.add_directive("slide", Slide)
    app.add_directive("game", Game)
    app.add_directive("browser-window", BrowserWindow)
    app.add_directive("moving-list", MovingList)
    app.add_directive("step-animation", StepAnimation)
    app.add_css_file("css/page_blocks.css")
    app.add_js_file("js/page_blocks.js", loading_method="defer")
    return {"parallel_read_safe": True, "parallel_write_safe": True}
