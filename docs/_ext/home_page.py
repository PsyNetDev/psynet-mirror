"""Render the front page of the docs as the PsyNet homepage.

``index.rst`` stays the root of the table of contents, but the HTML builder
draws ``index.html`` from ``_templates/home.html`` instead of the theme's
layout. Its styles, scripts and pictures live in ``_static/home``.

Whatever would go stale if it were typed into the page is worked out during
the build: the papers come from ``introduction/research.bib``, and the numbers
of demos and languages are counted. The template links to docs pages with
``doc("install")`` and to the code of demos with ``demo("experiments/gibbs")``.
Both warn when the target doesn't exist, which fails a strict build.
``live("experiments/gibbs")`` is where a demo runs, if ``live_demos.py`` knows it.
"""

import warnings
from pathlib import Path

from live_demos import code_url, live_url
from research_list import _BibTeX, _highlight, _paper_url
from sphinx.util import logging

logger = logging.getLogger(__name__)

TEMPLATE = "home.html"
ROOT = Path(__file__).resolve().parents[2]


def _authors(reference):
    return [
        [str(author.get("given", "")), str(author.get("family", ""))]
        for author in reference.get("author") or []
    ]


def load_papers(path):
    """Return the papers in a BibTeX file in the order the homepage lists them."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        source = _BibTeX(str(path), encoding="utf-8")

    papers = []
    for key, reference in source.items():
        venue = str(reference.get("venue") or "").strip()
        disciplines = [
            name.strip()
            for name in str(reference.get("disciplines") or "").split(";")
            if name.strip()
        ]
        if not venue or not disciplines:
            logger.warning(
                f"{Path(path).name}: entry {key!r} needs a venue and disciplines"
            )
        papers.append(
            {
                "key": key,
                "title": str(reference["title"]),
                "year": int(reference["issued"]["year"]),
                "venue": venue,
                "url": _paper_url(reference),
                "disciplines": disciplines,
                "authors": _authors(reference),
            }
        )
    papers.sort(
        key=lambda paper: (
            _highlight(source[paper["key"]]),
            -paper["year"],
            paper["title"].lower(),
        )
    )
    return papers


def count_demos():
    """Count the demo experiments in the repository."""
    return sum(1 for _ in (ROOT / "demos").rglob("experiment.py"))


def count_languages():
    """Count the languages that PsyNet's own interface is translated into."""
    return sum(1 for _ in (ROOT / "psynet" / "locales").glob("*/LC_MESSAGES"))


def _render_home(app, pagename, templatename, context, doctree):
    if pagename != app.config.root_doc or app.builder.format != "html":
        return None

    def doc(name):
        if name not in app.env.found_docs:
            logger.warning(f"{TEMPLATE}: no docs page called {name!r}")
        return context["pathto"](name)

    def demo(path):
        if not (ROOT / "demos" / path / "experiment.py").exists():
            logger.warning(f"{TEMPLATE}: no demo called {path!r}")
        return code_url(path)

    context.update(
        doc=doc,
        demo=demo,
        live=lambda path: live_url(app, path),
        papers=load_papers(Path(app.srcdir) / "introduction" / "research.bib"),
        n_demos=count_demos(),
        n_languages=count_languages(),
        install_command=app.config.psynet_install_command,
    )
    return TEMPLATE


def _note_bibliography(app, docname, source):
    # Redraw the homepage in incremental builds when a paper is added.
    if docname == app.config.root_doc:
        app.env.note_dependency("introduction/research.bib")


def setup(app):
    app.connect("source-read", _note_bibliography)
    app.connect("html-page-context", _render_home)
    return {"parallel_read_safe": True, "parallel_write_safe": True}
