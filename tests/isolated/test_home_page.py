import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"

BIB = """
@article{plain,
  author = {Smith, Ann}, title = {Plain}, year = {2025}, url = {https://example.org/a},
  keywords = {rating}, venue = {PNAS}, disciplines = {Music},
}
@article{first,
  author = {{van Rijn}, Pol and Smith, Ann}, title = {First: A {GAP}}, year = {2020},
  doi = {10.1000/b}, keywords = {rating}, venue = {CogSci},
  disciplines = {Music; Speech and language}, highlight = {1},
}
"""


@pytest.fixture
def home_page(monkeypatch):
    # Skip inside the fixture: a module-level skip collects no tests, which
    # makes pytest exit with code 5 and fails the CI shard.
    pytest.importorskip("citeproc", reason="citeproc-py is a docs-only dependency")
    pytest.importorskip("sphinx", reason="Sphinx is a docs-only dependency")
    monkeypatch.syspath_prepend(str(DOCS / "_ext"))
    spec = importlib.util.spec_from_file_location(
        "home_page", DOCS / "_ext" / "home_page.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    for name in ("research_list", "live_demos"):
        sys.modules.pop(name, None)


def test_papers_put_highlights_first(home_page, tmp_path):
    bib = tmp_path / "research.bib"
    bib.write_text(BIB, encoding="utf-8")
    papers = home_page.load_papers(bib)

    assert [paper["key"] for paper in papers] == ["first", "plain"]
    assert papers[0]["title"] == "First: A GAP"
    assert papers[0]["url"] == "https://doi.org/10.1000/b"
    assert papers[0]["disciplines"] == ["Music", "Speech and language"]
    assert papers[0]["authors"][0] == ["Pol", "van Rijn"]
    json.dumps(papers)


def test_every_published_paper_is_complete(home_page):
    papers = home_page.load_papers(DOCS / "introduction" / "research.bib")
    assert papers
    for paper in papers:
        assert paper["venue"] and paper["disciplines"], paper["key"]
        assert paper["url"] and paper["authors"], paper["key"]


def test_counts_come_from_the_repository(home_page):
    assert home_page.count_demos() > 0
    assert home_page.count_languages() > 0


def test_live_demos_exist_and_use_https(home_page, tmp_path):
    from live_demos import load_live
    from sphinx.errors import ConfigError

    load_live(DOCS / "demos" / "live.json")

    path = tmp_path / "live.json"
    live = {"experiments/gibbs_within": "https://example.org"}
    path.write_text(json.dumps(live))
    assert load_live(path) == live

    path.write_text(json.dumps({"experiments/no_such_demo": "https://example.org"}))
    with pytest.raises(ConfigError, match="no demo called"):
        load_live(path)

    path.write_text(json.dumps({"experiments/gibbs_within": "example.org"}))
    with pytest.raises(ConfigError, match="https"):
        load_live(path)
