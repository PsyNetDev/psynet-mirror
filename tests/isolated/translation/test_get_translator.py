# Test that calling get_translator within the PsyNet package returns a translator linked to the
# PsyNet locales directory.
import os
import sys
from types import ModuleType

import polib
import pytest

from psynet.experiment import import_local_experiment
from psynet.pytest_psynet import path_to_test_experiment
from psynet.utils import _get_translator_called_within_psynet, get_translator


def test_get_translator_within_psynet():
    _ = _get_translator_called_within_psynet()
    assert _.namespace == "psynet"


# Test that calling get_translator within an experiment directory returns a translator linked to the
# experiment's locales directory.
@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("translation")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_get_translator_within_experiment():
    experiment_module = import_local_experiment()["module"]
    translator = experiment_module._
    assert translator.namespace == "experiment"


@pytest.mark.parametrize(
    ("context", "args"),
    [
        (False, ("Hello",)),
        (True, ("greeting", "Hello")),
    ],
)
def test_get_translator_without_package_defaults_to_experiment(
    monkeypatch, context, args
):
    monkeypatch.setitem(globals(), "__package__", None)

    translator = get_translator(context=context)

    assert translator.namespace == "experiment"
    assert translator(*args) == "Hello"


def _write_catalog(directory, namespace, translation, *, message="Hello"):
    path = directory / "locales" / "fr" / "LC_MESSAGES" / f"{namespace}.po"
    path.parent.mkdir(parents=True, exist_ok=True)
    catalog = polib.POFile()
    catalog.metadata["Content-Type"] = "text/plain; charset=UTF-8"
    catalog.append(polib.POEntry(msgid=message, msgstr=translation, flags=["fuzzy"]))
    catalog.append(polib.POEntry(msgctxt="greeting", msgid="Hello", msgstr="Salut"))
    catalog.save(path)
    return path


def test_package_catalog_is_loaded_without_writing_to_its_directory(
    tmp_path, monkeypatch
):
    package = ModuleType("translation_example")
    package.__file__ = str(tmp_path / "__init__.py")
    monkeypatch.setitem(sys.modules, package.__name__, package)
    monkeypatch.setitem(globals(), "__package__", package.__name__)
    path = _write_catalog(tmp_path, package.__name__, "Bonjour")

    _ = get_translator(locale="fr")
    _p = get_translator(locale="fr", context=True)

    assert _("Hello") == "Bonjour"
    assert _p("greeting", "Hello") == "Salut"
    assert not path.with_suffix(".mo").exists()


def test_package_translators_use_their_own_catalog_and_see_edits(
    tmp_path, caplog, monkeypatch
):
    # Missing package entries raise instead of warning on release-* CI jobs.
    monkeypatch.delenv("CI_COMMIT_REF_NAME", raising=False)
    namespace = "translation_example"
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_catalog = _write_catalog(first_dir, namespace, "Bonjour")
    _write_catalog(second_dir, namespace, "Bonsoir", message="Good evening")

    def translator(directory):
        return get_translator(
            locale="fr", namespace=namespace, locales_dir=directory / "locales"
        )

    first = translator(first_dir)
    second = translator(second_dir)
    assert first("Hello") == "Bonjour"
    assert second("Good evening") == "Bonsoir"
    assert "Could not find a translation" not in caplog.text
    assert first("Good evening") == "Good evening"
    assert "Could not find a translation for message 'Good evening'" in caplog.text

    original = first_catalog.stat()
    _write_catalog(first_dir, namespace, "Bonjour à tous")
    os.utime(first_catalog, ns=(original.st_atime_ns, original.st_mtime_ns + 1_000_000))
    assert translator(first_dir)("Hello") == "Bonjour à tous"
    assert first("Hello") == "Bonjour"


@pytest.mark.parametrize("context", [False, True])
def test_explicit_english_does_not_require_a_catalog(tmp_path, context):
    translator = get_translator(
        locale="en",
        namespace="translation_example",
        locales_dir=tmp_path,
        context=context,
    )
    args = ("greeting", "Hello") if context else ("Hello",)
    assert translator(*args) == "Hello"
