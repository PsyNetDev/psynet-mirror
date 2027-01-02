"""Tests for export transport, publication, and export directory rotation."""

import importlib
import io
import json
import zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import click
import pytest
from click.testing import CliRunner
from flask import Flask
from werkzeug.http import parse_options_header

from psynet.command_line import (
    _check_export_path,
    export_,
    export__docker_ssh,
    export__heroku,
    export__local,
)
from psynet.experiment import Experiment


def test_export_path_uses_experiment_exports_latest(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    path = Path(Experiment.export_path())

    assert path == tmp_path / "exports" / "latest"
    assert not path.exists()


def test_rotate_export_history_moves_previous_latest_to_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    latest = tmp_path / "exports" / "latest"
    latest.mkdir(parents=True)
    (latest / "manifest.json").write_text("{}\n")

    archived = Path(Experiment.rotate_export_history(Experiment.export_path()))

    assert not latest.exists()
    history = list((tmp_path / "exports" / "history").iterdir())
    assert history == [archived]
    assert (archived / "manifest.json").read_text() == "{}\n"


def test_rotate_export_history_is_a_no_op_without_a_previous_export(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)

    assert Experiment.rotate_export_history(Experiment.export_path()) is None
    assert not (tmp_path / "exports").exists()


def _export_zip(experiment_label="timeline-demo", export_format_version=1):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "experiment_label": experiment_label,
                    "export_format_version": export_format_version,
                }
            ),
        )
        archive.writestr("database/participant.csv", "id\n1\n")
    return buffer.getvalue()


class _StreamedResponse:
    """Minimal stand-in for a streamed ``requests`` response."""

    def __init__(self, status_code=200, reason="OK", content=b"", payload=None):
        self.status_code = status_code
        self.reason = reason
        self._content = content
        self._payload = payload

    def iter_content(self, chunk_size=None):
        yield self._content

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON payload")
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _run_remote_export(
    get_exp_variables,
    download_response,
    *,
    preflight=None,
    assets="none",
    path=None,
    overwrite=False,
):
    """Run a server-built SSH export against stubbed dashboard responses."""
    experiment_class = Mock(
        label="timeline-demo",
        export_path=Experiment.export_path,
        rotate_export_history=Experiment.rotate_export_history,
    )
    config = Mock(ready=True)
    config.get.side_effect = lambda key, default=None: {
        "dashboard_user": "admin",
        "dashboard_password": "secret",
    }.get(key, default)

    if preflight is None:
        preflight = {
            "experiment_label": "timeline-demo",
            "export_format_version": 1,
            "incremental_asset_modes": ["none"],
        }

    with (
        patch(
            "psynet.experiment.import_local_experiment",
            return_value={"class": experiment_class},
        ),
        patch("psynet.command_line.get_config", return_value=config),
        patch(
            "psynet.command_line.get_experiment_url",
            return_value="https://example.test",
        ),
        patch("psynet.export.client.fetch_preflight", return_value=preflight),
        patch("psynet.export.client.fetch_logs", return_value=None),
        patch("requests.get", return_value=download_response),
    ):
        export_(
            ctx=Mock(),
            get_exp_variables=get_exp_variables,
            app="psynet-02",
            server="example.test",
            docker_ssh=True,
            assets=assets,
            path=path,
            overwrite=overwrite,
        )


@pytest.fixture
def run_export(tmp_path, monkeypatch):
    """Run an export command from an experiment folder, recording the export itself."""
    experiment = tmp_path / "study" / "experiment"
    experiment.mkdir(parents=True)
    monkeypatch.chdir(experiment)
    started = Mock()
    monkeypatch.setattr("psynet.command_line.export_", started.export)
    monkeypatch.setattr("psynet.command_line._awaken_ssh_app", started.wake_app)
    # The package attribute of this name is a Click group, not the module.
    docker_ssh = importlib.import_module("dallinger.command_line.docker_ssh")
    monkeypatch.setattr(docker_ssh, "get_configured_hosts", lambda: {"musix": {}})
    monkeypatch.setattr("psynet.command_line._require_ssh_apps_exist", Mock())
    monkeypatch.setattr(
        "psynet.command_line._fetch_ssh_pending_async_jobs_for_export", Mock()
    )

    def run(*args, command=export__local, answer=None, errors_to_file=False):
        started.reset_mock()
        monkeypatch.setattr(
            "psynet.command_line._stdin_is_interactive", lambda: answer is not None
        )
        monkeypatch.setattr(
            "psynet.command_line._stderr_is_interactive", lambda: not errors_to_file
        )
        result = CliRunner().invoke(command, [str(arg) for arg in args], input=answer)
        # "--path" settles whether the export may start, so nothing precedes it.
        exported = started.export.call_args
        assert exported or not started.mock_calls
        return result, exported and exported.kwargs

    return run


@pytest.fixture
def full_folder(tmp_path):
    folder = tmp_path / "data"
    (folder / "database").mkdir(parents=True)
    (folder / "manifest.json").write_text("old")
    return folder


def test_export_path_needs_no_question_if_new_or_empty(tmp_path, run_export):
    empty = tmp_path / "empty"
    empty.mkdir()
    opened_in_finder = tmp_path / "opened"
    opened_in_finder.mkdir()
    (opened_in_finder / ".DS_Store").touch()

    for path in (tmp_path / "new", empty, opened_in_finder):
        result, export = run_export("--path", path)
        assert result.output == ""
        assert export["path"] == str(path.resolve())
        assert export["overwrite"] is False


@pytest.mark.parametrize(
    "command, args",
    [
        (export__local, []),
        (export__heroku, ["--app", "demo"]),
        (export__docker_ssh, ["--app", "demo"]),
    ],
)
def test_export_asks_before_overwriting_a_folder(
    command, args, run_export, full_folder
):
    args = [*args, "--path", full_folder]

    for answer in ("\n", "n\n"):
        result, export = run_export(*args, command=command, answer=answer)
        assert result.exit_code == 1
        assert "already exists. Overwrite it?" in result.stderr
        assert "WARNING" not in result.output
        assert export is None

    _, export = run_export(*args, command=command, answer="y\n")
    assert export["overwrite"] is True

    result, export = run_export(*args, "--overwrite", command=command)
    assert result.output == ""
    assert export["overwrite"] is True

    # Nobody could answer the question, or see it.
    for unseen in ({"answer": None}, {"answer": "y\n", "errors_to_file": True}):
        result, export = run_export(*args, command=command, **unseen)
        assert result.exit_code == 1
        assert "Overwrite it?" not in result.output
        assert "Pass --overwrite" in result.output
        assert export is None


def test_export_warns_about_files_it_does_not_recognize(run_export, full_folder):
    for name in ("a.txt", "b.txt", "c.txt", "d.txt", "e.txt"):
        (full_folder / name).write_text("mine")

    for args, answer, exports in [
        ([], "n\n", False),
        ([], None, False),
        ([], "y\n", True),
        (["--overwrite"], None, True),
    ]:
        result, export = run_export("--path", full_folder, *args, answer=answer)
        assert "part of an export: a.txt, b.txt, c.txt and 2 more." in result.output
        assert bool(export) is exports


def test_export_never_replaces_the_experiment_folder_or_a_file(tmp_path, run_export):
    link = tmp_path / "link"
    link.symlink_to(Path.cwd())
    file = tmp_path / "notes.txt"
    file.write_text("mine")

    for path in (".", "..", tmp_path, link):
        result, export = run_export("--path", path, "--overwrite", answer="y\n")
        assert "delete this experiment's own folder" in result.output
        assert export is None

    result, export = run_export("--path", file, "--overwrite", answer="y\n")
    assert "is a file" in result.output
    assert export is None


def test_export_to_a_mounted_drive_needs_a_folder_inside_it(
    tmp_path, monkeypatch, run_export, full_folder
):
    empty = tmp_path / "empty"
    empty.mkdir()
    drives = (full_folder.resolve(), empty.resolve())
    monkeypatch.setattr("os.path.ismount", lambda path: Path(path) in drives)

    for drive in drives:
        result, export = run_export("--path", drive, "--overwrite")
        assert f"Choose a folder inside it, such as {drive / 'export'}." in (
            result.output
        )
        assert export is None

    _, export = run_export("--path", empty / "export")
    assert export


def test_export_through_a_link_replaces_the_linked_folder(
    tmp_path, monkeypatch, full_folder
):
    monkeypatch.chdir(tmp_path)
    link = tmp_path / "links" / "data"
    link.parent.mkdir()
    link.symlink_to(full_folder)

    path, overwrite = _check_export_path(str(link), overwrite=True)
    _run_remote_export(
        Mock(),
        _StreamedResponse(content=_export_zip()),
        path=path,
        overwrite=overwrite,
    )

    assert link.is_symlink()
    assert "timeline-demo" in (full_folder / "manifest.json").read_text()


def test_export_path_expands_the_home_folder(tmp_path, monkeypatch, run_export):
    monkeypatch.setenv("HOME", str(tmp_path))

    _, export = run_export("--path=~/data")

    assert export["path"] == str(tmp_path.resolve() / "data")


def test_interrupted_export_leaves_nothing_behind(tmp_path, monkeypatch, full_folder):
    monkeypatch.chdir(tmp_path)

    with patch("psynet.export.client.publish_export", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            _run_remote_export(
                Mock(),
                _StreamedResponse(content=_export_zip()),
                path=str(full_folder),
                overwrite=True,
            )

    assert list(tmp_path.iterdir()) == [full_folder]
    assert (full_folder / "manifest.json").read_text() == "old"


def test_files_that_appear_in_the_folder_during_an_export_are_kept(
    tmp_path, monkeypatch, full_folder
):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(click.Abort):
        _run_remote_export(
            Mock(), _StreamedResponse(content=_export_zip()), path=str(full_folder)
        )

    assert (full_folder / "manifest.json").read_text() == "old"


@pytest.mark.parametrize("status_code", [200, 500])
def test_overwriting_replaces_the_folder_only_if_the_export_succeeds(
    status_code, tmp_path, monkeypatch, full_folder
):
    monkeypatch.chdir(tmp_path)
    (full_folder / "notes.txt").write_text("mine")
    response = _StreamedResponse(status_code=status_code, content=_export_zip())

    with nullcontext() if status_code == 200 else pytest.raises(click.Abort):
        _run_remote_export(Mock(), response, path=str(full_folder), overwrite=True)

    kept = status_code != 200
    assert (full_folder / "notes.txt").exists() is kept
    assert ((full_folder / "manifest.json").read_text() == "old") is kept
    assert list(tmp_path.iterdir()) == [full_folder]


def test_export_reports_a_removed_asset_selection_as_a_usage_error(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(click.BadParameter, match="'all' has been removed"):
        _run_remote_export(
            Mock(), _StreamedResponse(content=_export_zip()), assets="all"
        )


def test_remote_export_does_not_read_the_experiment_database(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def refuse():
        raise AssertionError(
            "the server-built export should not need experiment variables"
        )

    _run_remote_export(refuse, _StreamedResponse(content=_export_zip()))

    latest = tmp_path / "exports" / "latest"
    assert json.loads((latest / "manifest.json").read_text())["experiment_label"] == (
        "timeline-demo"
    )
    assert (latest / "database" / "participant.csv").exists()


def test_remote_export_streams_without_buffering_the_whole_archive(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)

    class _ExplodingContent(_StreamedResponse):
        @property
        def content(self):
            raise AssertionError("the export download must not read response.content")

    _run_remote_export(Mock(), _ExplodingContent(content=_export_zip()))

    assert (tmp_path / "exports" / "latest" / "manifest.json").exists()


def test_failed_remote_export_keeps_the_previous_export(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    latest = tmp_path / "exports" / "latest"
    latest.mkdir(parents=True)
    (latest / "manifest.json").write_text('{"kept": true}')

    with pytest.raises(click.Abort):
        _run_remote_export(
            Mock(),
            _StreamedResponse(
                status_code=502,
                reason="Bad Gateway",
                payload={"message": "dashboard unavailable"},
            ),
        )

    assert json.loads((latest / "manifest.json").read_text()) == {"kept": True}
    assert not (tmp_path / "exports" / "history").exists()
    assert list((tmp_path / "exports").iterdir()) == [latest]


def test_corrupt_download_keeps_the_previous_export(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    latest = tmp_path / "exports" / "latest"
    latest.mkdir(parents=True)
    (latest / "manifest.json").write_text('{"kept": true}')

    with pytest.raises(click.Abort):
        _run_remote_export(Mock(), _StreamedResponse(content=b"not a zip file"))

    assert json.loads((latest / "manifest.json").read_text()) == {"kept": True}
    assert not (tmp_path / "exports" / "history").exists()


def test_remote_export_refuses_a_deployment_without_preflight(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    latest = tmp_path / "exports" / "latest"
    latest.mkdir(parents=True)
    (latest / "manifest.json").write_text('{"kept": true}')

    experiment_class = Mock(
        label="timeline-demo",
        export_path=Experiment.export_path,
        rotate_export_history=Experiment.rotate_export_history,
    )
    config = Mock(ready=True)
    config.get.side_effect = lambda key, default=None: {
        "dashboard_user": "admin",
        "dashboard_password": "secret",
    }.get(key, default)
    urls = []

    def record_get(url, **kwargs):
        urls.append(url)
        return _StreamedResponse(status_code=404, reason="Not Found")

    with (
        patch(
            "psynet.experiment.import_local_experiment",
            return_value={"class": experiment_class},
        ),
        patch("psynet.command_line.get_config", return_value=config),
        patch(
            "psynet.command_line.get_experiment_url",
            return_value="https://example.test",
        ),
        patch("psynet.export.client.fetch_logs", return_value=None),
        patch("requests.get", side_effect=record_get),
    ):
        with pytest.raises(click.Abort):
            export_(
                ctx=Mock(),
                get_exp_variables=Mock(),
                app="psynet-02",
                server="example.test",
                docker_ssh=True,
                assets="none",
            )

    assert any("/dashboard/export/preflight" in url for url in urls)
    assert not any("/dashboard/export/download" in url for url in urls)
    assert json.loads((latest / "manifest.json").read_text()) == {"kept": True}


def test_remote_export_from_the_wrong_experiment_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    latest = tmp_path / "exports" / "latest"
    latest.mkdir(parents=True)
    (latest / "manifest.json").write_text('{"kept": true}')

    with pytest.raises(click.Abort):
        _run_remote_export(
            Mock(),
            _StreamedResponse(content=_export_zip()),
            preflight={
                "experiment_label": "some-other-demo",
                "export_format_version": 1,
            },
        )

    assert json.loads((latest / "manifest.json").read_text()) == {"kept": True}
    assert not (tmp_path / "exports" / "history").exists()


def test_remote_export_refuses_an_unreadable_export_format(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(click.Abort):
        _run_remote_export(
            Mock(),
            _StreamedResponse(content=_export_zip()),
            preflight={
                "experiment_label": "timeline-demo",
                "export_format_version": 99,
            },
        )

    assert list((tmp_path / "exports").iterdir()) == []


def test_successful_remote_export_rotates_the_previous_export(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    latest = tmp_path / "exports" / "latest"
    latest.mkdir(parents=True)
    (latest / "manifest.json").write_text('{"previous": true}')

    _run_remote_export(Mock(), _StreamedResponse(content=_export_zip()))

    (archived,) = list((tmp_path / "exports" / "history").iterdir())
    assert json.loads((archived / "manifest.json").read_text()) == {"previous": True}
    assert (latest / "database" / "participant.csv").exists()


def test_export_falls_back_to_an_archive_when_asset_transfer_fails(
    tmp_path, monkeypatch
):
    """A failed rsync must not lose the export: the server can still send it all."""
    from psynet.export.client import TransferError

    monkeypatch.chdir(tmp_path)
    experiment_class = Mock(
        label="timeline-demo",
        export_path=Experiment.export_path,
        rotate_export_history=Experiment.rotate_export_history,
    )
    config = Mock(ready=True)
    config.get.side_effect = lambda key, default=None: {
        "dashboard_user": "admin",
        "dashboard_password": "secret",
    }.get(key, default)
    downloads = []

    def record_download(url, **kwargs):
        downloads.append(parse_qs(urlparse(url).query).get("asset_bytes", [None])[0])
        return _StreamedResponse(content=_export_zip())

    with (
        patch(
            "psynet.experiment.import_local_experiment",
            return_value={"class": experiment_class},
        ),
        patch("psynet.command_line.get_config", return_value=config),
        patch(
            "psynet.command_line.get_experiment_url",
            return_value="https://example.test",
        ),
        patch(
            "psynet.export.client.fetch_preflight",
            return_value={
                "experiment_label": "timeline-demo",
                "export_format_version": 1,
                "incremental_asset_modes": ["none", "collected"],
            },
        ),
        patch("psynet.export.client.fetch_logs", return_value=None),
        patch("psynet.export.client.ssh_rsync_available", return_value=True),
        patch(
            "psynet.export.client.ssh_rsync_source", return_value=("remote:/src/", [])
        ),
        patch("psynet.export.client.plan_asset_transfer", return_value=Mock()),
        patch(
            "psynet.export.client.hydrate_assets",
            side_effect=TransferError("rsync exited with status 23"),
        ),
        patch("requests.get", side_effect=record_download),
    ):
        export_(
            ctx=Mock(),
            get_exp_variables=Mock(),
            app="psynet-02",
            server="example.test",
            docker_ssh=True,
            assets="collected",
        )

    assert downloads == ["manifest", "include"]
    assert (tmp_path / "exports" / "latest" / "database" / "participant.csv").exists()


def test_dashboard_export_writes_zip_beside_tree_not_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "scratch"
    export_dir = root / "export"
    export_dir.mkdir(parents=True)

    def fake_build_tree(path, **kwargs):
        (Path(path) / "manifest.json").write_text("{}\n")
        return path

    monkeypatch.setattr("psynet.export.service.build_export_tree", fake_build_tree)

    storage = Mock()
    experiment = Mock()
    experiment.deployment_id = "dep-1"
    experiment.artifact_storage = storage
    experiment.notifier.notify = Mock()
    experiment.notifier.url = Mock(return_value="here")
    experiment.get_artifact_url = Mock(return_value="https://example.test/export.zip")
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: experiment)

    zip_path = Path(Experiment._export(str(export_dir)))

    assert zip_path == root / "export.zip"
    assert zip_path.is_file()
    assert not (tmp_path / "export.zip").exists()
    storage.upload_export.assert_called_once()
    assert Path(storage.upload_export.call_args.args[0]) == zip_path


def test_download_export_sends_zip_bytes_after_tempdir_would_have_closed(
    tmp_path, monkeypatch
):
    payload = b"PK\x03\x04export-bytes"

    def fake_build(export_dir, **kwargs):
        zip_path = Path(export_dir).parent / "export.zip"
        zip_path.write_bytes(payload)
        return str(zip_path)

    experiment = Mock(deployment_id="demo__mode=debug__launch=2026-11-04--18-00-00")
    experiment.build_export_archive.side_effect = fake_build
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: experiment)
    monkeypatch.setattr(
        "psynet.export.service.store_latest_archive", lambda zip_path: None
    )

    app = Flask(__name__)

    @app.route("/download")
    def download():
        return Experiment._download_export(assets="none")

    with app.test_client() as client:
        response = client.get("/download")
        assert response.status_code == 200
        assert response.data == payload
        assert response.mimetype == "application/zip"
        disposition, options = parse_options_header(
            response.headers["Content-Disposition"]
        )
        assert disposition == "attachment"
        assert options["filename"] == (
            "demo__mode=debug__launch=2026-11-04--18-00-00__export.zip"
        )
        response.close()


def test_manifest_only_download_does_not_replace_the_stored_artifact(
    tmp_path, monkeypatch
):
    """A core snapshot is incomplete, so it must not become the latest artifact."""
    stored = []

    def fake_build(export_dir, **kwargs):
        zip_path = Path(export_dir).parent / "export.zip"
        zip_path.write_bytes(b"PK\x03\x04core")
        return str(zip_path)

    experiment = Mock()
    experiment.build_export_archive.side_effect = fake_build
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: experiment)
    monkeypatch.setattr(
        "psynet.export.service.store_latest_archive", lambda zip_path: stored.append(1)
    )

    app = Flask(__name__)

    @app.route("/download")
    def download():
        return Experiment._download_export(assets="collected", asset_bytes="manifest")

    with app.test_client() as client:
        client.get("/download").close()

    assert stored == []
