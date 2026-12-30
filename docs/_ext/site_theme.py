"""Register PsyNet's own Sphinx theme and work out its navigation.

The theme lives in ``docs/_theme/psynet``. The homepage and all other pages
share its header, footer and ``site.css``; ``docs.css`` styles what is inside
an ordinary page.

The navigation follows the table of contents. The top level of ``index.rst``
is the main menu: the first ``MAIN_MENU`` entries stand in the header, and any
others only in the menu for small screens and in the footer. A page's left
sidebar lists the section it belongs to, opened up around that page.
"""

import re
from pathlib import Path

from sphinx import addnodes

THEME = Path(__file__).resolve().parents[1] / "_theme" / "psynet"
GITLAB = "https://gitlab.com/PsyNetDev/PsyNet"
MAIN_MENU = 6
#: Hues of the current page's background in the menus, one for each menu entry:
#: the logo's yellow, blue, green, red and indigo. They start again after the last.
HUES = (76, 237, 150, 27, 278)
#: Pages the builder makes itself have no source file to edit.
_GENERATED = ("genindex", "py-modindex", "search", "_modules/")


def toctrees(env, docname):
    """Return the toctrees of a page as ``(caption, [(title, target), …])``."""
    if docname not in env.tocs:
        return []
    trees = []
    for node in env.tocs[docname].findall(addnodes.toctree):
        entries = []
        for title, target in node["entries"]:
            if target in env.titles:
                title = title or env.titles[target].astext()
            entries.append((title or target, target))
        trees.append((node.get("caption") or "", entries))
    return trees


def ancestors(env, docname):
    """Return the pages above ``docname``, from the top section down."""
    parents = {
        child: parent
        for parent, children in reversed(env.toctree_includes.items())
        for child in children
    }
    path = []
    while docname in parents and docname not in path:
        path.append(docname)
        docname = parents[docname]
    return path[:0:-1]


def branch(env, docname, opened, current):
    """Return the entries under a page, following only the ``opened`` pages."""
    groups = []
    for caption, entries in toctrees(env, docname):
        items = [
            {
                "title": title,
                "name": target,
                "external": "://" in target,
                "current": target == current,
                "groups": (
                    branch(env, target, opened, current)
                    if target in opened and target != docname
                    else []
                ),
            }
            for title, target in entries
        ]
        groups.append({"caption": caption, "items": items})
    return groups


def navigation(env, root, docname):
    """Return the main menu, the path to a page and its section's tree."""
    above = [name for name in ancestors(env, docname) if name != root]
    opened = {*above, docname}
    places = [
        {
            "title": title,
            "name": name,
            "current": name in opened,
            "main": position < MAIN_MENU,
            "hue": HUES[position % len(HUES)],
        }
        for position, (title, name) in enumerate(
            entry for _, entries in toctrees(env, root) for entry in entries
        )
    ]
    section = next((place for place in places if place["current"]), None)
    return {
        "places": places,
        "crumbs": [
            {
                "name": name,
                "title": next(
                    (place["title"] for place in places if place["name"] == name),
                    env.titles[name].astext(),
                ),
            }
            for name in above
        ],
        "section": section,
        "tree": branch(env, section["name"], opened, docname) if section else [],
    }


def _add_navigation(app, pagename, templatename, context, doctree):
    if app.builder.format != "html":
        return
    context.update(navigation(app.env, app.config.root_doc, pagename))
    # The page's own headings, without its title, which is on top anyway.
    toc = re.sub(r"\A\s*<ul>\s*<li>.*?</a>", "", context.get("toc") or "", flags=re.S)
    toc = re.sub(r"</li>\s*</ul>\s*\Z", "", toc).strip()
    source = app.env.doc2path(pagename, False) if pagename in app.env.found_docs else ""
    context.update(
        page_toc=toc if "<li>" in toc else "",
        gitlab=GITLAB,
        edit_url=(
            f"{GITLAB}/-/edit/master/docs/{source}"
            if source and not pagename.startswith(_GENERATED)
            else ""
        ),
    )


def setup(app):
    app.add_html_theme("psynet", str(THEME))
    # Before home_page, which needs the same menu.
    app.connect("html-page-context", _add_navigation, priority=400)
    return {"parallel_read_safe": True, "parallel_write_safe": True}
