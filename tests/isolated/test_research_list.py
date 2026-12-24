import importlib.util
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_research_list():
    path = ROOT / "docs" / "_ext" / "research_list.py"
    spec = importlib.util.spec_from_file_location("research_list", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BIB = """
@article{old,
  author = {Smith, Ann and Jones, Bob and Lee, Cy}, title = {Old}, year = {2020},
  doi = {10.1000/old}, keywords = {rating},
}
@article{new,
  author = {{van Rijn}, Pol and Smith, Ann}, title = {New}, year = {2024},
  url = {https://example.org/new}, keywords = {rating, chains},
}
"""


def test_example_publication_labels_urls_and_order(tmp_path):
    # Skip inside the test: a module-level skip collects no tests, which makes
    # pytest exit with code 5 and fails the CI shard.
    pytest.importorskip("citeproc", reason="citeproc-py is a docs-only dependency")
    module = _load_research_list()
    bib = tmp_path / "research.bib"
    bib.write_text(BIB, encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        source = module._BibTeX(str(bib), encoding="utf-8")

    assert module._cite_label(source["old"]) == "Smith et al. (2020)"
    assert module._cite_label(source["new"]) == "van Rijn & Smith (2024)"
    assert module._paper_url(source["old"]) == "https://doi.org/10.1000/old"
    assert module._paper_url(source["new"]) == "https://example.org/new"
    assert module._keys_for_tag(source, "rating") == ["new", "old"]
    assert module._keys_for_tag(source, "groups") == []


def test_gallery_cards_show_highlighted_papers_first(tmp_path):
    pytest.importorskip("citeproc", reason="citeproc-py is a docs-only dependency")
    module = _load_research_list()
    entry = "@article{{p{0},\n  author = {{Smith, Ann}}, title = {{T}}, year = {{{0}}}, keywords = {{rating}},{1}\n}}\n"
    bib = tmp_path / "research.bib"
    bib.write_text(
        "".join(
            entry.format(year, " highlight = {1}," if year == 2020 else "")
            for year in range(2020, 2025)
        ),
        encoding="utf-8",
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        source = module._BibTeX(str(bib), encoding="utf-8")

    assert module._examples_for_tag(source, "rating") == ["p2020", "p2024", "p2023"]


def test_theses_name_their_university_and_come_last_on_gallery_cards(tmp_path):
    pytest.importorskip("citeproc", reason="citeproc-py is a docs-only dependency")
    module = _load_research_list()
    bib = tmp_path / "research.bib"
    bib.write_text(
        """@phdthesis{thesis,
  author = {Smith, Ann}, title = {T}, year = {2026}, type = {PhD thesis},
  school = {University of Somewhere}, url = {https://example.org/t},
  keywords = {chains},
}
"""
        + BIB,
        encoding="utf-8",
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        source = module._BibTeX(str(bib), encoding="utf-8")

    assert module._examples_for_tag(source, "chains") == ["new", "thesis"]
    reference = module._format(source, ["thesis"])
    assert "<i>T</i> [PhD thesis, University of Somewhere]. " in reference
