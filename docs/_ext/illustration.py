"""Sphinx directive that puts an SVG into the page itself.

Usage, with a path below ``docs/_static/images``::

    .. illustration:: what_its_like/describe.svg

Unlike an ``image``, a drawing inside the page can use the theme's colours,
such as ``fill="var(--ink, #1b1b1d)"``, so it follows the light and dark mode.
Its ``aria-label`` describes it to screen readers and in the plain-text docs.
"""

import re
from pathlib import Path

from docutils import nodes
from sphinx.util.docutils import SphinxDirective

IMAGES = Path("_static") / "images"


class Illustration(SphinxDirective):
    """Inline an SVG file."""

    required_arguments = 1

    def run(self):
        path = IMAGES / self.arguments[0]
        self.env.note_dependency(str(path))
        try:
            svg = (Path(self.env.srcdir) / path).read_text(encoding="utf-8")
        except OSError as error:
            raise self.error(f"Can't read the illustration: {error}") from error
        label = re.search(r'aria-label="([^"]+)"', svg)
        if label is None:
            raise self.error(f"{path} needs an aria-label that describes it.")
        return [
            nodes.raw("", f'<div class="illustration">{svg}</div>', format="html"),
            nodes.raw("", f"[image: {label[1]}]\n", format="text"),
        ]


def setup(app):
    app.add_directive("illustration", Illustration)
    return {"parallel_read_safe": True, "parallel_write_safe": True}
