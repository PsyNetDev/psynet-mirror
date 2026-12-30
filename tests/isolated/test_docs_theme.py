import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"


@pytest.fixture
def load_extension(monkeypatch):
    # Skip inside the fixture: a module-level skip collects no tests, which
    # makes pytest exit with code 5 and fails the CI shard.
    pytest.importorskip("sphinx", reason="Sphinx is a docs-only dependency")
    # Extensions import each other by name, as Sphinx loads them.
    monkeypatch.syspath_prepend(str(DOCS / "_ext"))

    def load(name):
        spec = importlib.util.spec_from_file_location(
            name, DOCS / "_ext" / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    return load


@pytest.fixture
def small_site(load_extension, tmp_path):
    """Build a site of four pages: index > (guide > page), news."""
    from sphinx.application import Sphinx

    def write(name, title, *children):
        lines = [title, "=" * len(title), ""]
        if children:
            lines += [".. toctree::", "", *(f"   {child}" for child in children)]
        (tmp_path / f"{name}.rst").write_text("\n".join(lines) + "\n")

    write("index", "Home", "Guides <guide>", "news")
    write("guide", "All guides", "page")
    write("page", "First page")
    write("news", "News")
    (tmp_path / "conf.py").write_text("")
    app = Sphinx(
        tmp_path, tmp_path, tmp_path / "out", tmp_path / "trees", "dummy", status=None
    )
    app.build()
    return app.env


def test_navigation_follows_the_table_of_contents(load_extension, small_site):
    navigation = load_extension("site_theme").navigation(small_site, "index", "page")

    assert [(p["title"], p["current"]) for p in navigation["places"]] == [
        ("Guides", True),
        ("News", False),
    ]
    assert navigation["section"]["hue"] != navigation["places"][1]["hue"]
    assert navigation["crumbs"] == [{"name": "guide", "title": "Guides"}]
    (page,) = navigation["tree"][0]["items"]
    assert page["title"] == "First page" and page["current"]


def test_pages_outside_the_menu_have_no_section(load_extension, small_site):
    navigation = load_extension("site_theme").navigation(small_site, "index", "search")

    assert navigation["section"] is None
    assert navigation["tree"] == navigation["crumbs"] == []


@pytest.mark.parametrize(
    "path, title",
    [
        ("experiments/create_and_rate/basic", "Create and rate: basic"),
        ("experiments/survey_js", "Survey JS"),
        ("experiments/jspsych", "jsPsych"),
        ("features/api", "API"),
        ("pipelines/simple_rating", "Simple rating"),
    ],
)
def test_demo_titles(load_extension, path, title):
    assert load_extension("demo_gallery").demo_title(path) == title


def test_every_demo_screenshot_belongs_to_a_demo():
    gallery = DOCS / "_static" / "images" / "gallery"
    unknown = [
        image.name
        for image in gallery.glob("*.png")
        if not (
            ROOT / "demos" / image.stem.replace("__", "/") / "experiment.py"
        ).exists()
    ]
    assert unknown == []


def test_redirects_do_not_hide_pages():
    redirects = json.loads((DOCS / "redirects.json").read_text())
    assert not [old for old in redirects if (DOCS / f"{old}.rst").exists()]
