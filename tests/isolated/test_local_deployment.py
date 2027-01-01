import csv
import io
import json
import os
import shutil
import signal
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner


def record_launch(*args):
    from psynet.local_deployment import record_launch

    record_launch(*args)


def _write_archive(path: Path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("data/experiment.csv", "id,vars\n1,{}\n")


def _export_archive(
    path: Path, *, participant_count=0, max_response_id=0, content_token="token"
):
    from psynet.local_deployment import DatabaseExport

    _write_archive(path)
    return DatabaseExport(participant_count, max_response_id, content_token)


def local_deployment_module():
    import psynet.local_deployment

    return psynet.local_deployment


@pytest.mark.parametrize(
    "value",
    ["gibbs", "village-01", "a1", "0"],
)
def test_validate_local_id_accepts_path_safe_values(value):
    from psynet.local_deployment import validate_local_id

    assert validate_local_id(value) == value


@pytest.mark.parametrize(
    "value",
    ["", "Gibbs", "gibbs experiment", "gibbs/one", "-gibbs", "gibbs_1"],
)
def test_validate_local_id_rejects_unsafe_values(value):
    from psynet.local_deployment import validate_local_id

    with pytest.raises(ValueError, match="lowercase letters, digits, and dashes"):
        validate_local_id(value)


def test_create_snapshot_numbers_archives_and_records_events(tmp_path):
    from psynet.local_deployment import create_snapshot

    def exporter(path):
        _write_archive(path)
        return 12

    first = create_snapshot(
        experiment_path=tmp_path,
        local_id="gibbs",
        reason="periodic",
        deployment_id="launch-1",
        resumed_from=None,
        exporter=exporter,
    )
    second = create_snapshot(
        experiment_path=tmp_path,
        local_id="gibbs",
        reason="shutdown",
        deployment_id="launch-1",
        resumed_from=None,
        exporter=exporter,
    )

    assert first.sequence == 1
    assert first.path == tmp_path / "data/snapshots/gibbs/000001.zip"
    assert second.sequence == 2
    assert second.parent_sequence == 1
    assert second.path == tmp_path / "data/snapshots/gibbs/000002.zip"
    assert not list((tmp_path / "data/snapshots/gibbs").glob("*.partial"))
    assert first.path.stat().st_mode & 0o777 == 0o600
    assert first.metadata_path.stat().st_mode & 0o777 == 0o600

    metadata = json.loads((tmp_path / "data/snapshots/gibbs/000002.json").read_text())
    assert metadata["reason"] == "shutdown"
    assert metadata["participant_count"] == 12
    assert metadata["parent_sequence"] == 1
    assert len(metadata["sha256"]) == 64

    events = [
        json.loads(line)
        for line in (tmp_path / "data/deployment-events.jsonl").read_text().splitlines()
    ]
    assert [event["event"] for event in events] == [
        "snapshot.succeeded",
        "snapshot.succeeded",
    ]
    assert events[-1]["id"] == "gibbs"
    assert events[-1]["sequence"] == 2


def test_create_snapshot_records_exporter_watermark_not_a_later_read(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import DatabaseExport, create_snapshot

    def exporter(path):
        _write_archive(path)
        return DatabaseExport(
            participant_count=1, max_response_id=4, content_token="db-token"
        )

    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: 99)
    snapshot = create_snapshot(
        tmp_path, "gibbs", "shutdown", "launch-1", exporter=exporter
    )
    assert snapshot.max_response_id == 4
    assert snapshot.content_token == "db-token"
    metadata = json.loads(snapshot.metadata_path.read_text(encoding="utf-8"))
    assert metadata["max_response_id"] == 4
    assert metadata["content_token"] == "db-token"


def test_create_snapshot_records_failure_without_partial_archive(tmp_path):
    from psynet.local_deployment import create_snapshot

    def exporter(path):
        path.write_bytes(b"incomplete")
        raise RuntimeError("database unavailable")

    with pytest.raises(RuntimeError, match="database unavailable"):
        create_snapshot(
            experiment_path=tmp_path,
            local_id="gibbs",
            reason="periodic",
            deployment_id="launch-1",
            exporter=exporter,
        )

    assert not list((tmp_path / "data/snapshots/gibbs").glob("*.zip"))
    events = [
        json.loads(line)
        for line in (tmp_path / "data/deployment-events.jsonl").read_text().splitlines()
    ]
    assert events[-1]["event"] == "snapshot.failed"
    assert "database unavailable" in events[-1]["error"]


def test_create_snapshot_removes_archive_when_metadata_is_interrupted(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import create_snapshot

    def exporter(path):
        _write_archive(path)

    def interrupted(path, content):
        raise KeyboardInterrupt

    monkeypatch.setattr("psynet.local_deployment._write_json_atomically", interrupted)
    with pytest.raises(KeyboardInterrupt):
        create_snapshot(
            tmp_path,
            "gibbs",
            "shutdown",
            "launch-1",
            exporter=exporter,
        )

    directory = tmp_path / "data" / "snapshots" / "gibbs"
    assert list(directory.glob("*.zip")) == []
    assert list(directory.glob("*.json")) == []
    events = [
        json.loads(line)
        for line in (tmp_path / "data/deployment-events.jsonl").read_text().splitlines()
    ]
    assert events[-1]["event"] == "snapshot.failed"
    assert "interrupted" in events[-1]["error"]


def test_export_database_snapshot_stays_in_process_without_a_wait_callback(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import DatabaseExport, export_database_snapshot

    monkeypatch.setattr(
        "psynet.local_deployment._wait_callback_installed",
        lambda: False,
    )
    monkeypatch.setattr(
        "psynet.local_deployment._export_database_snapshot_in_process",
        lambda destination, db_url: DatabaseExport(1, 2, "in-process"),
    )

    def fail_subprocess(*_args, **_kwargs):
        raise AssertionError("subprocess export should not run")

    monkeypatch.setattr("psynet.local_deployment.subprocess.run", fail_subprocess)

    exported = export_database_snapshot(tmp_path / "snap.zip", db_url="postgresql://db")

    assert exported == DatabaseExport(1, 2, "in-process")


def test_export_database_snapshot_uses_a_fresh_process_when_copy_would_be_rejected(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import DatabaseExport, export_database_snapshot

    monkeypatch.setattr(
        "psynet.local_deployment._wait_callback_installed",
        lambda: True,
    )
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["input"] = kwargs["input"]
        completed = Mock()
        completed.returncode = 0
        completed.stdout = json.dumps(
            {
                "participant_count": 4,
                "max_response_id": 8,
                "content_token": "from-child",
            }
        )
        completed.stderr = ""
        return completed

    monkeypatch.setattr("psynet.local_deployment.subprocess.run", fake_run)

    exported = export_database_snapshot(tmp_path / "snap.zip", db_url="postgresql://db")

    assert exported == DatabaseExport(4, 8, "from-child")
    assert captured["args"][1:] == ["-m", "psynet.local_deployment"]
    payload = json.loads(captured["input"])
    assert payload["db_url"] == "postgresql://db"
    assert payload["destination"] == str(tmp_path / "snap.zip")


def test_export_subprocess_reports_child_failure(tmp_path, monkeypatch):
    from psynet.local_deployment import export_database_snapshot

    monkeypatch.setattr(
        "psynet.local_deployment._wait_callback_installed",
        lambda: True,
    )

    def fake_run(*_args, **_kwargs):
        completed = Mock()
        completed.returncode = 1
        completed.stdout = ""
        completed.stderr = "ProgrammingError: copy_expert cannot be used\n"
        return completed

    monkeypatch.setattr("psynet.local_deployment.subprocess.run", fake_run)

    with pytest.raises(RuntimeError, match="ProgrammingError"):
        export_database_snapshot(tmp_path / "snap.zip", db_url="postgresql://db")


def test_snapshot_module_entry_point_rejects_invalid_input():
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-m", "psynet.local_deployment"],
        input="{",
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 1
    assert "JSONDecodeError" in completed.stderr


def test_snapshot_subprocess_main_prints_export_counts(monkeypatch, capsys):
    from psynet.local_deployment import (
        DatabaseExport,
        _export_snapshot_subprocess_main,
    )

    monkeypatch.setattr(
        "psynet.local_deployment._export_database_snapshot_in_process",
        lambda destination, db_url: DatabaseExport(3, 9, "tok"),
    )
    monkeypatch.setattr(
        "sys.stdin",
        StringIO(json.dumps({"destination": "snap.zip", "db_url": "postgresql://db"})),
    )

    _export_snapshot_subprocess_main()

    assert json.loads(capsys.readouterr().out) == {
        "participant_count": 3,
        "max_response_id": 9,
        "content_token": "tok",
    }


def test_choose_snapshot_defaults_to_latest_without_a_terminal(tmp_path, monkeypatch):
    from psynet.local_deployment import choose_snapshot, create_snapshot

    def exporter(path):
        _write_archive(path)

    create_snapshot(tmp_path, "gibbs", "periodic", "launch-1", exporter=exporter)
    latest = create_snapshot(
        tmp_path, "gibbs", "shutdown", "launch-1", exporter=exporter
    )
    monkeypatch.setattr("psynet.local_deployment.sys.stdin.isatty", lambda: False)

    assert choose_snapshot(tmp_path, "gibbs").path == latest.path


def test_choose_snapshot_supports_explicit_sequence(tmp_path):
    from psynet.local_deployment import choose_snapshot, create_snapshot

    def exporter(path):
        _write_archive(path)

    first = create_snapshot(
        tmp_path, "gibbs", "periodic", "launch-1", exporter=exporter
    )
    create_snapshot(tmp_path, "gibbs", "shutdown", "launch-1", exporter=exporter)

    assert choose_snapshot(tmp_path, "gibbs", "1").path == first.path
    with pytest.raises(ValueError, match="Snapshot 9 does not exist"):
        choose_snapshot(tmp_path, "gibbs", "9")


def test_choose_snapshot_rejects_corrupted_archive(tmp_path):
    from psynet.local_deployment import choose_snapshot, create_snapshot

    def exporter(path):
        _write_archive(path)

    snapshot = create_snapshot(
        tmp_path, "gibbs", "shutdown", "launch-1", exporter=exporter
    )
    snapshot.path.write_bytes(b"corrupt")

    with pytest.raises(ValueError, match="corrupt or incomplete"):
        choose_snapshot(tmp_path, "gibbs", "latest")


def test_snapshot_without_metadata_is_not_published(tmp_path):
    from psynet.local_deployment import list_snapshots

    archive = tmp_path / "data/snapshots/gibbs/000001.zip"
    archive.parent.mkdir(parents=True)
    _write_archive(archive)

    assert list_snapshots(tmp_path, "gibbs") == []


def test_choose_snapshot_refuses_a_torn_later_archive(tmp_path):
    from psynet.local_deployment import choose_snapshot, create_snapshot

    create_snapshot(
        tmp_path,
        "gibbs",
        "shutdown",
        "launch-1",
        exporter=lambda path: _write_archive(path),
    )
    torn = tmp_path / "data/snapshots/gibbs/000002.zip"
    _write_archive(torn)

    with pytest.raises(ValueError, match="incomplete snapshots"):
        choose_snapshot(tmp_path, "gibbs", "latest")


def test_choose_snapshot_displays_rich_table(tmp_path, monkeypatch):
    from rich.console import Console

    from psynet.local_deployment import choose_snapshot, create_snapshot

    def exporter(path):
        _write_archive(path)

    snapshot = create_snapshot(
        tmp_path, "gibbs", "shutdown", "launch-1", exporter=exporter
    )
    output = StringIO()
    console = Console(file=output, width=100)
    monkeypatch.setattr("psynet.local_deployment.sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(
        "psynet.local_deployment.IntPrompt.ask", lambda *_args, **_kwargs: 1
    )

    assert choose_snapshot(tmp_path, "gibbs", console=console) == snapshot
    assert "Snapshots for local deployment 'gibbs'" in output.getvalue()
    assert "000001" in output.getvalue()


def test_a_new_database_can_be_chosen_instead_of_a_snapshot(tmp_path, monkeypatch):
    from rich.console import Console

    from psynet.local_deployment import choose_snapshot, create_snapshot

    create_snapshot(tmp_path, "gibbs", "shutdown", "launch-1", exporter=_export_archive)
    assert choose_snapshot(tmp_path, "gibbs", requested="none") is None

    monkeypatch.setattr("psynet.local_deployment.sys.stdin.isatty", lambda: True)
    console = Console(file=StringIO())
    monkeypatch.setattr(console, "input", lambda *_args, **_kwargs: "0")
    assert choose_snapshot(tmp_path, "gibbs", console=console) is None
    assert "new database" in console.file.getvalue()

    # A damaged pair blocks resuming, not starting over.
    (tmp_path / "data/snapshots/gibbs/000002.zip").write_bytes(b"torn")
    with pytest.raises(ValueError, match="--snapshot none"):
        choose_snapshot(tmp_path, "gibbs", requested="latest")
    assert choose_snapshot(tmp_path, "gibbs", requested="none") is None


def _snapshots_of_launches(tmp_path, *launches):
    from psynet.local_deployment import create_snapshot

    for launch in launches:
        create_snapshot(tmp_path, "gibbs", "periodic", launch, exporter=_export_archive)


def _remaining_files(tmp_path):
    directory = tmp_path / "data/snapshots/gibbs"
    return sorted(path.name for path in directory.glob("0*"))


def test_old_snapshots_are_removed_except_the_last_of_each_launch(tmp_path):
    from psynet.deployment_events import load_deployment_events
    from psynet.local_deployment import remove_old_snapshots, snapshot_problems

    _snapshots_of_launches(tmp_path, "a", "a", None, "b", "b", "b", "b")
    assert remove_old_snapshots(tmp_path, "gibbs", keep=0) == []
    assert remove_old_snapshots(tmp_path, "gibbs", keep=2) == [1, 4, 5]
    assert _remaining_files(tmp_path) == [
        f"00000{number}.{suffix}"
        for number in (2, 3, 6, 7)
        for suffix in ("json", "zip")
    ]
    assert snapshot_problems(tmp_path, "gibbs") == []
    event = load_deployment_events(tmp_path)[-1]
    assert (event["event"], event["sequences"]) == ("snapshot.removed", [1, 4, 5])


def test_a_running_experiment_removes_old_snapshots(tmp_path, monkeypatch):
    from psynet.experiment import Experiment

    monkeypatch.setattr(
        Experiment,
        "_managed_local_live_deployment_info",
        lambda: {
            "local_experiment_path": str(tmp_path),
            "local_id": "gibbs",
            "deployment_id": "a",
        },
    )
    monkeypatch.setattr(
        "psynet.local_deployment.export_database_snapshot", _export_archive
    )
    monkeypatch.setattr(
        "psynet.experiment.get_config", lambda: {"snapshots_to_keep": 1}
    )
    _use_owner(monkeypatch, _managed_owner(tmp_path, "a"))
    for _ in range(2):
        snapshot = Experiment.create_local_deployment_snapshot("periodic")
    assert snapshot.sequence == 2
    assert _remaining_files(tmp_path) == ["000002.json", "000002.zip"]


def test_old_snapshots_stay_if_the_last_of_their_launch_is_damaged(tmp_path):
    from psynet.local_deployment import remove_old_snapshots

    _snapshots_of_launches(tmp_path, "a", "a", "b", "b")
    (tmp_path / "data/snapshots/gibbs/000002.zip").write_bytes(b"damaged")
    assert remove_old_snapshots(tmp_path, "gibbs", keep=1) == [3]


def test_an_interrupted_removal_does_not_block_resuming(tmp_path, monkeypatch):
    from psynet.local_deployment import choose_snapshot, remove_old_snapshots

    _snapshots_of_launches(tmp_path, "a", "a", "a")
    with monkeypatch.context() as patch:
        patch.setattr(
            "psynet.local_deployment._finish_removal",
            Mock(side_effect=KeyboardInterrupt),
        )
        with pytest.raises(KeyboardInterrupt):
            remove_old_snapshots(tmp_path, "gibbs", keep=1)

    assert choose_snapshot(tmp_path, "gibbs", requested="latest").sequence == 3
    assert remove_old_snapshots(tmp_path, "gibbs", keep=1) == [2]
    assert _remaining_files(tmp_path) == ["000003.json", "000003.zip"]


def test_a_snapshot_is_kept_when_the_event_log_cannot_be_written(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "psynet.deployment_events.append_deployment_event",
        Mock(side_effect=OSError("disk full")),
    )
    _snapshots_of_launches(tmp_path, "a")
    assert _remaining_files(tmp_path) == ["000001.json", "000001.zip"]


def test_deploy_local_requires_id(tmp_path):
    from psynet.command_line import psynet
    from psynet.utils import working_directory

    (tmp_path / "experiment.py").write_text("")
    runner = CliRunner()
    with working_directory(tmp_path):
        result = runner.invoke(psynet, ["deploy", "local"])

    assert result.exit_code == 2
    assert "Missing option '--id'" in result.output


def test_comment_writes_event_for_explicit_id(tmp_path):
    from psynet.command_line import psynet
    from psynet.utils import working_directory

    (tmp_path / "experiment.py").write_text("")
    runner = CliRunner()
    with working_directory(tmp_path):
        result = runner.invoke(
            psynet,
            ["comment", "--id", "gibbs", "Changed headphones."],
        )

    assert result.exit_code == 0, result.output
    event = json.loads((tmp_path / "data/deployment-events.jsonl").read_text().strip())
    assert event["event"] == "comment"
    assert event["id"] == "gibbs"
    assert event["text"] == "Changed headphones."


def test_generic_event_helper_only_writes_inside_experiment(tmp_path):
    from psynet.command_line import _append_deployment_event_if_in_experiment
    from psynet.utils import working_directory

    with working_directory(tmp_path):
        _append_deployment_event_if_in_experiment("export.succeeded")
    assert not (tmp_path / "data").exists()

    (tmp_path / "experiment.py").write_text("")
    with working_directory(tmp_path):
        _append_deployment_event_if_in_experiment("export.succeeded")
    event = json.loads((tmp_path / "data/deployment-events.jsonl").read_text().strip())
    assert event["event"] == "export.succeeded"


def test_prepare_protects_managed_database_before_reset(tmp_path, monkeypatch):
    from psynet.command_line import _prepare
    from psynet.utils import working_directory

    calls = []

    @contextmanager
    def locked(*_args):
        calls.append("lock")
        yield

    def stop_writers():
        calls.append("kill")
        return True

    monkeypatch.setattr("psynet.command_line.local_database_lock", locked)
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes", stop_writers
    )
    monkeypatch.setattr(
        "psynet.command_line.protect_existing_database",
        lambda *_args, **_kwargs: calls.append("protect"),
    )
    monkeypatch.setattr(
        "psynet.command_line._prepare_unlocked",
        lambda archive: calls.append(("prepare", archive)),
    )

    with working_directory(tmp_path):
        _prepare("snapshot.zip")

    assert calls == ["lock", "kill", "protect", ("prepare", "snapshot.zip")]


def test_prepare_refuses_reset_while_a_database_writer_is_alive(tmp_path, monkeypatch):
    from psynet.command_line import _prepare
    from psynet.utils import working_directory

    calls = []

    @contextmanager
    def locked(*_args):
        calls.append("lock")
        yield

    monkeypatch.setattr("psynet.command_line.local_database_lock", locked)
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes",
        lambda: False,
    )
    monkeypatch.setattr(
        "psynet.command_line.protect_existing_database",
        lambda *_args, **_kwargs: calls.append("protect"),
    )
    monkeypatch.setattr(
        "psynet.command_line._prepare_unlocked",
        lambda archive: calls.append("reset"),
    )
    monkeypatch.setattr(
        "psynet.command_line._leftover_database_writer_message",
        lambda purpose: f"writers still running before {purpose}",
    )

    import click

    with working_directory(tmp_path):
        with pytest.raises(click.ClickException, match="writers still running"):
            _prepare("snapshot.zip")

    assert calls == ["lock"]


def test_concurrent_deployment_error_tells_operator_to_stop_the_other_experiment(
    tmp_path,
):
    from psynet.local_deployment import concurrent_deployment_error

    lock_path = tmp_path / "local-deployment.lock"
    lock_path.write_text(
        json.dumps(
            {
                "pid": 4242,
                "experiment_path": "/lab/gibbs",
                "id": "gibbs",
            }
        )
    )

    message = str(concurrent_deployment_error(lock_path))
    assert message.startswith(
        "Another local PsyNet experiment is already running. "
        "Stop it first, then try again."
    )
    assert "id gibbs" in message
    assert "directory /lab/gibbs" in message
    assert "pid 4242" in message
    assert "Stop it first" in message


def test_concurrent_deployment_error_without_holder_still_asks_to_stop(tmp_path):
    from psynet.local_deployment import concurrent_deployment_error

    message = str(concurrent_deployment_error(tmp_path / "missing.lock"))
    assert message == (
        "Another local PsyNet experiment is already running. "
        "Stop it first, then try again."
    )


def test_local_database_lock_uses_concurrent_error_when_lock_is_held(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import local_database_lock

    lock_path = tmp_path / "local-deployment.lock"
    lock_path.write_text(
        json.dumps(
            {
                "pid": 99,
                "experiment_path": str(tmp_path),
                "id": "first-run",
            }
        )
    )
    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: lock_path,
    )

    @contextmanager
    def already_locked(*_args, **_kwargs):
        raise BlockingIOError
        yield

    monkeypatch.setattr("psynet.local_deployment.file_lock", already_locked)

    with pytest.raises(RuntimeError, match="Stop it first") as error:
        with local_database_lock(tmp_path, "second-run", wait_seconds=0):
            pass

    assert "id first-run" in str(error.value)
    assert "pid 99" in str(error.value)


def test_local_database_lock_waits_out_a_deployment_that_is_stopping(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import local_database_lock

    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: tmp_path / "local-deployment.lock",
    )
    real_file_lock = local_deployment_module().file_lock
    attempts = []

    @contextmanager
    def locked_until_second_attempt(path, **kwargs):
        attempts.append(path)
        if len(attempts) == 1:
            raise BlockingIOError
        with real_file_lock(path, **kwargs) as file:
            yield file

    monkeypatch.setattr(
        "psynet.local_deployment.file_lock", locked_until_second_attempt
    )

    with local_database_lock(tmp_path, "second-run", wait_seconds=5):
        pass

    assert len(attempts) == 2


def test_local_database_lock_serializes_threads(tmp_path, monkeypatch):
    import threading
    import time

    from psynet.local_deployment import local_database_lock

    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: tmp_path / "local-deployment.lock",
    )
    order = []
    entered = threading.Event()
    release = threading.Event()

    def holder():
        with local_database_lock(tmp_path, "first"):
            order.append("enter-first")
            entered.set()
            release.wait(timeout=5)
            order.append("exit-first")

    def waiter():
        with local_database_lock(tmp_path, "second"):
            order.append("enter-second")

    first = threading.Thread(target=holder)
    second = threading.Thread(target=waiter)
    first.start()
    assert entered.wait(timeout=5)
    second.start()
    time.sleep(0.2)
    assert order == ["enter-first"]
    release.set()
    first.join(timeout=5)
    second.join(timeout=5)
    assert order == ["enter-first", "exit-first", "enter-second"]


def test_local_database_lock_path_is_shared_across_users(monkeypatch):
    from psynet.local_deployment import local_database_lock_path

    monkeypatch.delenv("PSYNET_LOCAL_DATABASE_LOCK", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://dallinger@localhost/dallinger")
    monkeypatch.setenv("HOME", "/home/someone")
    first = local_database_lock_path()
    monkeypatch.setenv("HOME", "/home/someone-else")
    assert local_database_lock_path() == first
    assert first.parent == Path("/tmp")
    assert first.name.startswith("psynet-local-deployment-")
    assert first.suffix == ".lock"

    monkeypatch.setenv("DATABASE_URL", "postgres://dallinger@localhost/dallinger")
    assert local_database_lock_path() == first

    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://dallinger@localhost/dallinger_slot1"
    )
    assert local_database_lock_path() != first

    monkeypatch.setenv("PSYNET_LOCAL_DATABASE_LOCK", "/var/lock/psynet.lock")
    assert local_database_lock_path() == Path("/var/lock/psynet.lock")


_THIS_DATABASE = "postgresql://dallinger@localhost/dallinger"


@pytest.mark.parametrize(
    "url, same",
    [
        ("postgresql://dallinger@localhost:5432/dallinger", True),
        ("postgres://dallinger@localhost/dallinger", True),
        ("postgresql://someone:secret@localhost/dallinger", True),
        ("postgresql://dallinger@127.0.0.1/dallinger", True),
        ("postgresql://dallinger@[::1]:5432/dallinger", True),
        ("postgresql:///dallinger?host=/var/run/postgresql", True),
        ("postgresql://dallinger@localhost", True),
        ("postgresql://dallinger@localhost:5433/dallinger", False),
        ("postgresql://dallinger@localhost/dallinger_slot1", False),
        ("postgresql://dallinger@db.example.org/dallinger", False),
        ("not a database URL", False),
    ],
)
def test_the_lock_and_the_writer_check_agree_on_the_database(monkeypatch, url, same):
    from psynet.command_line import _database_tag, uses_current_database
    from psynet.local_deployment import local_database_lock_path

    monkeypatch.delenv("PSYNET_LOCAL_DATABASE_LOCK", raising=False)
    monkeypatch.setenv("DATABASE_URL", _THIS_DATABASE)
    lock, tag = local_database_lock_path(), _database_tag()
    writer = Mock()
    writer.environ.return_value = {"DATABASE_URL": _THIS_DATABASE}

    monkeypatch.setenv("DATABASE_URL", url)
    assert (local_database_lock_path() == lock) is same
    assert (_database_tag() == tag) is same
    assert uses_current_database(writer) is same


def test_local_database_lock_file_is_world_writable(tmp_path, monkeypatch):
    from psynet.local_deployment import local_database_lock

    lock_path = tmp_path / "local-deployment.lock"
    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: lock_path,
    )
    with local_database_lock(tmp_path, "gibbs"):
        assert lock_path.stat().st_mode & 0o777 == 0o666


def test_local_database_lock_maps_permission_error(tmp_path, monkeypatch):
    from psynet.local_deployment import local_database_lock

    lock_path = tmp_path / "denied.lock"
    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: lock_path,
    )

    def denied(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr("psynet.deployment_events.os.open", denied)
    with pytest.raises(
        RuntimeError, match="Cannot access the local PsyNet database lock"
    ):
        with local_database_lock(tmp_path, "gibbs"):
            pass


def test_local_database_lock_does_not_follow_symlink(tmp_path, monkeypatch):
    from psynet.local_deployment import local_database_lock

    victim = tmp_path / "secret"
    victim.write_text("keep")
    victim.chmod(0o600)
    lock_path = tmp_path / "local-deployment.lock"
    lock_path.symlink_to(victim)
    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: lock_path,
    )
    with pytest.raises(RuntimeError, match="symlink"):
        with local_database_lock(tmp_path, "gibbs"):
            pass
    assert victim.read_text() == "keep"
    assert victim.stat().st_mode & 0o777 == 0o600


def test_local_database_lock_retries_when_the_lock_inode_changes(tmp_path, monkeypatch):
    import psynet.deployment_events as events
    from psynet.local_deployment import local_database_lock

    lock_path = tmp_path / "local-deployment.lock"
    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: lock_path,
    )
    calls = {"n": 0}
    real = events._held_lock_matches_path

    def mismatch_once(path, file):
        calls["n"] += 1
        if calls["n"] == 1:
            return False
        return real(path, file)

    monkeypatch.setattr(events, "_held_lock_matches_path", mismatch_once)
    with local_database_lock(tmp_path, "gibbs", wait_seconds=0):
        assert lock_path.is_file()
    assert calls["n"] >= 2


def test_lock_refresh_updates_an_old_timestamp(tmp_path):

    from psynet.deployment_events import file_lock
    from psynet.local_deployment import _refresh_lock_timestamp

    path = tmp_path / "local-deployment.lock"
    with file_lock(path, world_writable=True) as file:
        stale = path.stat().st_mtime - 100_000
        os.utime(path, (stale, stale))
        _refresh_lock_timestamp(file)
        assert path.stat().st_mtime > stale


def test_lock_maintainer_logs_when_the_held_file_is_unlinked(tmp_path, caplog):
    import logging

    from psynet.deployment_events import file_lock
    from psynet.local_deployment import _maintain_lock_file

    class StopAfterOneWait:
        def is_set(self):
            return False

        def wait(self, timeout=None):
            return True

    path = tmp_path / "local-deployment.lock"
    with file_lock(path, world_writable=True) as file:
        path.unlink()
        with caplog.at_level(logging.ERROR):
            _maintain_lock_file(path, file, StopAfterOneWait())
    assert "was removed" in caplog.text


def test_local_database_lock_does_not_remap_permission_error_inside_body(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import local_database_lock

    lock_path = tmp_path / "ok.lock"
    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: lock_path,
    )
    with pytest.raises(PermissionError, match="inside the lock"):
        with local_database_lock(tmp_path, "gibbs"):
            raise PermissionError("inside the lock")


def test_second_process_is_told_to_stop_the_running_experiment(tmp_path, monkeypatch):
    import subprocess
    import sys
    import time

    from psynet.local_deployment import local_database_lock

    monkeypatch.setenv("HOME", str(tmp_path))
    lock_path = tmp_path / "psynet-data" / "local-deployment.lock"
    monkeypatch.setenv("PSYNET_LOCAL_DATABASE_LOCK", str(lock_path))
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time\n"
            "from pathlib import Path\n"
            "from psynet.local_deployment import local_database_lock\n"
            "with local_database_lock(Path('/lab/gibbs'), 'gibbs'):\n"
            "    time.sleep(30)\n",
        ],
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "PSYNET_LOCAL_DATABASE_LOCK": str(lock_path),
        },
    )
    try:
        deadline = time.time() + 5
        while time.time() < deadline:
            if lock_path.exists() and "gibbs" in lock_path.read_text():
                break
            time.sleep(0.05)
        else:
            raise AssertionError("holder process did not write the lock file")

        with pytest.raises(RuntimeError, match="Stop it first") as error:
            with local_database_lock(tmp_path, "second-run", wait_seconds=0):
                pass

        message = str(error.value)
        assert "id gibbs" in message
        assert "directory /lab/gibbs" in message
        assert f"pid {holder.pid}" in message
    finally:
        holder.terminate()
        holder.wait(timeout=5)


def test_local_runner_holds_database_lock(tmp_path, monkeypatch):
    from psynet.command_line import _run_local
    from psynet.utils import working_directory

    calls = []

    @contextmanager
    def locked(*_args):
        calls.append(("lock", _args))
        yield

    class Launched(Exception):
        pass

    def pre_launch(*_args, **_kwargs):
        calls.append("run")
        raise Launched

    monkeypatch.setenv("_PSYNET_TEST_ENVIRONMENT_READY", "1")
    monkeypatch.setattr("psynet.command_line.local_database_lock", locked)
    monkeypatch.setattr("psynet.command_line._pre_launch", pre_launch)

    with working_directory(tmp_path), pytest.raises(Launched):
        _run_local(None, False, None, False, True, "debug", Mock())

    assert calls[0][0] == "lock"
    assert calls[1] == "run"


@pytest.mark.parametrize(
    "stop_with",
    ["return", "exit0", "exitnone", "sigterm", "sigint"],
)
def test_deploy_local_restores_selected_snapshot_and_saves_shutdown(
    tmp_path, monkeypatch, stop_with
):
    from psynet.command_line import psynet
    from psynet.local_deployment import DatabaseOwner, Snapshot
    from psynet.utils import working_directory

    (tmp_path / "experiment.py").write_text("")
    archive = tmp_path / "data/snapshots/gibbs/000004.zip"
    archive.parent.mkdir(parents=True)
    _write_archive(archive)
    selected = Snapshot(
        sequence=4,
        path=archive,
        metadata_path=archive.with_suffix(".json"),
        created_at="2026-08-27T18:00:00Z",
        reason="shutdown",
        deployment_id="old-launch",
        parent_sequence=3,
        participant_count=12,
        sha256=None,
    )
    final = Snapshot(
        sequence=5,
        path=archive.with_name("000005.zip"),
        metadata_path=archive.with_name("000005.json"),
        created_at="2026-08-27T18:10:00Z",
        reason="shutdown",
        deployment_id="new-launch",
        parent_sequence=4,
        participant_count=13,
        sha256=None,
    )
    calls = {}
    events = []

    @contextmanager
    def unlocked(*_args):
        yield

    def run_local(*args, **kwargs):
        calls["run"] = (args, kwargs)
        if stop_with == "exit0":
            raise SystemExit(0)
        if stop_with == "exitnone":
            raise SystemExit(None)
        if stop_with == "sigterm":
            raise SystemExit(128 + signal.SIGTERM)
        if stop_with == "sigint":
            raise KeyboardInterrupt

    def create_final(*args, **kwargs):
        calls["snapshot"] = (args, kwargs)
        return final

    monkeypatch.setattr("psynet.command_line.local_database_lock", unlocked)
    ensure_services = Mock(return_value=True)
    monkeypatch.setattr("psynet.services.ensure_local_services", ensure_services)
    monkeypatch.setattr(
        "psynet.command_line.protect_existing_database", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        "psynet.command_line.choose_snapshot",
        lambda *_args, **_kwargs: selected,
    )
    monkeypatch.setattr("psynet.command_line._run_local", run_local)
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes", lambda: True
    )
    monkeypatch.setattr(
        "psynet.command_line.read_database_owner",
        lambda: DatabaseOwner("gibbs", tmp_path, "new-launch", "Example"),
    )
    monkeypatch.setattr("psynet.command_line.create_snapshot", create_final)
    monkeypatch.setattr(
        "psynet.command_line.record_deployment_event",
        lambda *args, **kwargs: events.append((args, kwargs)),
    )

    raised = None
    record_launch(tmp_path, "gibbs", "new-launch")
    with working_directory(tmp_path):
        try:
            result = CliRunner().invoke(
                psynet,
                ["deploy", "local", "--id", "gibbs", "--snapshot", "latest"],
            )
        except KeyboardInterrupt as error:
            raised = error
            result = None

    if stop_with == "sigint":
        if raised is None:
            assert result.exit_code != 0, result.output
    elif stop_with == "sigterm":
        assert raised is None
        assert result.exit_code == 128 + signal.SIGTERM, result.output
    else:
        assert raised is None
        assert result.exit_code == 0, result.output
    assert calls["run"][0][2] == str(archive)
    assert calls["run"][1]["local_id"] == "gibbs"
    assert calls["run"][1]["resumed_from"] == 4
    assert calls["run"][1]["services_ready"] is True
    ensure_services.assert_called_once_with(assume_yes=False, strict=True)
    assert calls["snapshot"][1]["reason"] == "shutdown"
    assert calls["snapshot"][1]["resumed_from"] == 4
    assert [args[1] for args, _kwargs in events] == [
        "deploy.requested",
        "deploy.stopped",
    ]


def test_second_interrupt_during_shutdown_snapshot_is_not_a_clean_exit(
    tmp_path, monkeypatch
):
    from psynet.command_line import psynet
    from psynet.local_deployment import DatabaseOwner, Snapshot
    from psynet.utils import working_directory

    record_launch(tmp_path, "gibbs", "new-launch")

    (tmp_path / "experiment.py").write_text("")
    archive = tmp_path / "data" / "snapshots" / "gibbs" / "000001.zip"
    _write_archive(archive)
    selected = Snapshot(
        sequence=1,
        path=archive,
        metadata_path=archive.with_suffix(".json"),
        created_at="2026-08-27T18:00:00Z",
        reason="shutdown",
        deployment_id="old-launch",
        parent_sequence=None,
        participant_count=1,
        sha256=None,
    )
    seen = {}

    def exit_cleanly(signum, frame):
        raise SystemExit(0)

    def create_final(*_args, **_kwargs):
        seen["handler"] = signal.getsignal(signal.SIGINT)
        raise KeyboardInterrupt

    @contextmanager
    def unlocked(*_args):
        yield

    monkeypatch.setattr("psynet.command_line.local_database_lock", unlocked)
    monkeypatch.setattr("psynet.services.ensure_local_services", lambda **_kwargs: True)
    monkeypatch.setattr(
        "psynet.command_line.protect_existing_database", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "psynet.command_line.choose_snapshot", lambda *_a, **_k: selected
    )
    monkeypatch.setattr("psynet.command_line._run_local", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes", lambda: True
    )
    monkeypatch.setattr(
        "psynet.command_line.read_database_owner",
        lambda: DatabaseOwner("gibbs", tmp_path, "new-launch", "Example"),
    )
    monkeypatch.setattr("psynet.command_line.create_snapshot", create_final)
    monkeypatch.setattr(
        "psynet.command_line.record_deployment_event", lambda *_a, **_k: None
    )

    previous = signal.signal(signal.SIGINT, exit_cleanly)
    raised = None
    try:
        with working_directory(tmp_path):
            try:
                result = CliRunner().invoke(
                    psynet, ["deploy", "local", "--id", "gibbs"]
                )
            except KeyboardInterrupt as error:
                raised = error
                result = None
    finally:
        signal.signal(signal.SIGINT, previous)

    assert seen["handler"] is not exit_cleanly
    assert signal.getsignal(signal.SIGINT) is previous
    if raised is None:
        assert result.exit_code != 0


def test_protect_existing_database_recovers_interrupted_owner(tmp_path, monkeypatch):
    from psynet.local_deployment import (
        DatabaseOwner,
        Snapshot,
        protect_existing_database,
    )

    owner_path = tmp_path / "owner"
    owner_path.mkdir()
    record_launch(owner_path, "first", "launch-1")
    recovered = Mock(spec=Snapshot, sequence=1, path=tmp_path / "000001.zip")
    create_snapshot = Mock(return_value=recovered)
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: DatabaseOwner("first", owner_path, "launch-1", "Example"),
    )
    monkeypatch.setattr("psynet.local_deployment.list_snapshots", lambda *_args: [])
    monkeypatch.setattr(
        "psynet.local_deployment.create_snapshot",
        create_snapshot,
    )

    result = protect_existing_database(tmp_path / "new")

    assert result is recovered
    create_snapshot.assert_called_once_with(
        owner_path,
        "first",
        reason="recovery-before-reset",
        deployment_id="launch-1",
    )


@pytest.mark.parametrize(
    "rows,expected_unmanaged",
    [
        ([], False),
        ([("{}",), ("{}",)], True),
        ([("not-serialized-psynet-data",)], True),
    ],
)
def test_read_database_owner_treats_unreadable_state_as_unmanaged(
    monkeypatch, rows, expected_unmanaged
):
    import psycopg2

    from psynet.local_deployment import UNREADABLE_DATABASE_OWNER, read_database_owner

    cursor = Mock()
    cursor.fetchall.return_value = rows
    connection = Mock()
    connection.cursor.return_value = cursor
    monkeypatch.setattr(psycopg2, "connect", lambda **_kwargs: connection)

    owner = read_database_owner(db_url="postgresql://example")

    if expected_unmanaged:
        assert owner is UNREADABLE_DATABASE_OWNER
        assert not owner.managed
    else:
        assert owner is None


def test_read_database_owner_survives_a_locked_experiment_table(monkeypatch):
    import psycopg2

    from psynet.local_deployment import UNREADABLE_DATABASE_OWNER, read_database_owner

    cursor = Mock()
    cursor.execute.side_effect = psycopg2.errors.QueryCanceled("statement timeout")
    connection = Mock()
    connection.cursor.return_value = cursor
    monkeypatch.setattr(psycopg2, "connect", lambda **_kwargs: connection)

    assert read_database_owner(db_url="postgresql://example") is (
        UNREADABLE_DATABASE_OWNER
    )


@pytest.mark.parametrize(
    "deployment_id,disposable",
    [
        ("gibbs-demo__mode=debug__launch=2026-08-29--16-37-05", True),
        (None, True),
        ("gibbs-demo__mode=live__launch=2026-08-29--16-37-05", False),
        ("gibbs-demo__mode=sandbox__launch=2026-08-29--16-37-05", False),
        ("legacy-experiment-without-mode", False),
        ("gibbs-demo__mode=__launch=2026-08-29--16-37-05", False),
        ("gibbs-demo__mode=bot__launch=2026-08-29--16-37-05", False),
    ],
)
def test_protect_existing_database_discards_disposable_databases(
    tmp_path, monkeypatch, capsys, deployment_id, disposable
):
    from psynet.local_deployment import DatabaseOwner, protect_existing_database

    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: DatabaseOwner(None, None, deployment_id, "Gibbs demo"),
    )
    create_snapshot = Mock()
    monkeypatch.setattr("psynet.local_deployment.create_snapshot", create_snapshot)

    if disposable:
        assert protect_existing_database(tmp_path) is None
        assert "Discarding the local database" in capsys.readouterr().out
    else:
        with pytest.raises(RuntimeError, match="psynet rescue --id"):
            protect_existing_database(tmp_path)
    create_snapshot.assert_not_called()


def test_protect_existing_database_skips_second_call_under_the_lock(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import local_database_lock, protect_existing_database

    record_launch(tmp_path, "gibbs", "launch-1")
    _use_owner(monkeypatch, _managed_owner(tmp_path.resolve()))
    create_snapshot = Mock(return_value=Mock(sequence=1))
    monkeypatch.setattr("psynet.local_deployment.create_snapshot", create_snapshot)
    monkeypatch.setattr(
        "psynet.local_deployment.local_database_lock_path",
        lambda: tmp_path / "local-deployment.lock",
    )
    with local_database_lock(tmp_path, "gibbs"):
        protect_existing_database(tmp_path)
        assert protect_existing_database(tmp_path, ignore_disposable=True) is None
    create_snapshot.assert_called_once()


def test_protect_existing_database_ignore_disposable_does_not_discard_live(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import DatabaseOwner, protect_existing_database

    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: DatabaseOwner(
            None,
            None,
            "gibbs-demo__mode=live__launch=2026-08-29--16-37-05",
            "Gibbs demo",
        ),
    )
    create_snapshot = Mock()
    monkeypatch.setattr("psynet.local_deployment.create_snapshot", create_snapshot)

    with pytest.raises(RuntimeError, match="psynet rescue --id"):
        protect_existing_database(tmp_path, ignore_disposable=True)
    create_snapshot.assert_not_called()


def test_protect_existing_database_ignore_disposable_still_discards_debug(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import DatabaseOwner, protect_existing_database

    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: DatabaseOwner(
            None,
            None,
            "gibbs-demo__mode=debug__launch=2026-08-29--16-37-05",
            "Gibbs demo",
        ),
    )
    create_snapshot = Mock()
    monkeypatch.setattr("psynet.local_deployment.create_snapshot", create_snapshot)

    assert protect_existing_database(tmp_path, ignore_disposable=True) is None
    create_snapshot.assert_not_called()


def test_protect_existing_database_never_discards_an_unreadable_database(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import (
        UNREADABLE_DATABASE_OWNER,
        protect_existing_database,
    )

    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: UNREADABLE_DATABASE_OWNER,
    )

    with pytest.raises(RuntimeError, match="identity unreadable"):
        protect_existing_database(tmp_path)
    with pytest.raises(RuntimeError, match="identity unreadable"):
        protect_existing_database(tmp_path, ignore_disposable=True)


def test_protect_existing_database_skips_clean_participant_finish(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import (
        DatabaseOwner,
        protect_existing_database,
    )
    from psynet.local_deployment import (
        create_snapshot as save_snapshot,
    )

    owner_path = tmp_path / "owner"
    owner_path.mkdir()
    record_launch(owner_path, "first", "launch-1")
    save_snapshot(
        owner_path,
        "first",
        reason="participant_finished",
        deployment_id="launch-1",
        exporter=_export_archive,
    )
    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: 0)
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_content_token", lambda: "token"
    )
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: DatabaseOwner(
            "first",
            owner_path,
            "launch-1",
            "Example",
            snapshot_needed_on_shutdown=False,
        ),
    )
    create_snapshot = Mock()
    monkeypatch.setattr(
        "psynet.local_deployment.create_snapshot",
        create_snapshot,
    )

    assert protect_existing_database(tmp_path / "new") is None
    create_snapshot.assert_not_called()


def test_protect_existing_database_recovers_after_finish_if_someone_started(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import (
        DatabaseOwner,
        Snapshot,
        protect_existing_database,
    )
    from psynet.local_deployment import (
        create_snapshot as save_snapshot,
    )

    owner_path = tmp_path / "owner"
    owner_path.mkdir()
    record_launch(owner_path, "first", "launch-1")
    save_snapshot(
        owner_path,
        "first",
        reason="participant_finished",
        deployment_id="launch-1",
        exporter=lambda path: _write_archive(path),
    )
    recovered = Mock(spec=Snapshot, sequence=1, path=tmp_path / "000001.zip")
    create_snapshot = Mock(return_value=recovered)
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: DatabaseOwner(
            "first",
            owner_path,
            "launch-1",
            "Example",
            snapshot_needed_on_shutdown=True,
        ),
    )
    monkeypatch.setattr(
        "psynet.local_deployment.create_snapshot",
        create_snapshot,
    )

    assert protect_existing_database(tmp_path / "new") is recovered
    create_snapshot.assert_called_once_with(
        owner_path,
        "first",
        reason="recovery-before-reset",
        deployment_id="launch-1",
    )


def test_protect_existing_database_skips_clean_shutdown(tmp_path, monkeypatch):
    from psynet.local_deployment import (
        DatabaseOwner,
        protect_existing_database,
    )
    from psynet.local_deployment import (
        create_snapshot as save_snapshot,
    )

    owner_path = tmp_path / "owner"
    owner_path.mkdir()
    record_launch(owner_path, "first", "launch-1")
    save_snapshot(
        owner_path,
        "first",
        reason="shutdown",
        deployment_id="launch-1",
        exporter=_export_archive,
    )
    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: 0)
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_content_token", lambda: "token"
    )
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: DatabaseOwner("first", owner_path, "launch-1", "Example"),
    )
    create_snapshot = Mock()
    monkeypatch.setattr(
        "psynet.local_deployment.create_snapshot",
        create_snapshot,
    )

    assert protect_existing_database(tmp_path / "new") is None
    create_snapshot.assert_not_called()


def test_protect_existing_database_recovers_when_a_later_snapshot_is_torn(
    tmp_path, monkeypatch
):
    from psynet.local_deployment import (
        DatabaseOwner,
        Snapshot,
        protect_existing_database,
    )
    from psynet.local_deployment import (
        create_snapshot as save_snapshot,
    )

    owner_path = tmp_path / "owner"
    owner_path.mkdir()
    record_launch(owner_path, "first", "launch-1")
    save_snapshot(
        owner_path,
        "first",
        reason="shutdown",
        deployment_id="launch-1",
        exporter=_export_archive,
    )
    torn = owner_path / "data/snapshots/first/000002.zip"
    _write_archive(torn)
    recovered = Mock(spec=Snapshot, sequence=1, path=tmp_path / "000001.zip")
    create_snapshot = Mock(return_value=recovered)
    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: 0)
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_content_token", lambda: "token"
    )
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_owner",
        lambda: DatabaseOwner("first", owner_path, "launch-1", "Example"),
    )
    monkeypatch.setattr("psynet.local_deployment.create_snapshot", create_snapshot)

    assert protect_existing_database(tmp_path / "new") is recovered
    create_snapshot.assert_called_once_with(
        owner_path,
        "first",
        reason="recovery-before-reset",
        deployment_id="launch-1",
    )


def test_latest_snapshot_does_not_cover_owner_when_responses_arrived(
    tmp_path, monkeypatch
):
    from dataclasses import replace

    from psynet.local_deployment import (
        DatabaseOwner,
        latest_snapshot_covers_owner,
    )
    from psynet.local_deployment import (
        create_snapshot as save_snapshot,
    )

    owner_path = tmp_path / "owner"
    owner_path.mkdir()
    snapshot = save_snapshot(
        owner_path,
        "first",
        reason="shutdown",
        deployment_id="launch-1",
        exporter=lambda path: _write_archive(path),
    )
    snapshot = replace(snapshot, max_response_id=4, content_token="db")
    owner = DatabaseOwner("first", owner_path, "launch-1", "Example")
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_content_token", lambda: "db"
    )
    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: 9)
    assert not latest_snapshot_covers_owner(owner, snapshot)
    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: 4)
    assert latest_snapshot_covers_owner(owner, snapshot)
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_content_token", lambda: "changed"
    )
    assert not latest_snapshot_covers_owner(owner, snapshot)
    monkeypatch.setattr(
        "psynet.local_deployment.read_database_content_token", lambda: "db"
    )
    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: None)
    assert not latest_snapshot_covers_owner(owner, snapshot)
    snapshot = replace(snapshot, max_response_id=None)
    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: 4)
    assert not latest_snapshot_covers_owner(owner, snapshot)
    snapshot = replace(snapshot, max_response_id=4, content_token=None)
    assert not latest_snapshot_covers_owner(owner, snapshot)


def test_managed_local_live_deployment_requires_id_and_live_mode():
    from psynet.local_deployment import is_managed_local_live_deployment

    assert not is_managed_local_live_deployment({})
    assert not is_managed_local_live_deployment(
        {
            "is_local_deployment": True,
            "mode": "debug",
            "local_id": "gibbs",
            "local_experiment_path": "/tmp/exp",
        }
    )
    assert is_managed_local_live_deployment(
        {
            "is_local_deployment": True,
            "mode": "live",
            "local_id": "gibbs",
            "local_experiment_path": "/tmp/exp",
        }
    )


def test_should_skip_shutdown_snapshot_only_after_finish_with_no_new_start(tmp_path):
    from psynet.local_deployment import DatabaseOwner, should_skip_shutdown_snapshot

    owner = DatabaseOwner("gibbs", tmp_path, "launch-1", "Example")
    assert not should_skip_shutdown_snapshot(owner)
    assert not should_skip_shutdown_snapshot(None)
    assert should_skip_shutdown_snapshot(
        DatabaseOwner(
            "gibbs",
            tmp_path,
            "launch-1",
            "Example",
            snapshot_needed_on_shutdown=False,
        )
    )
    assert not should_skip_shutdown_snapshot(
        DatabaseOwner(
            None,
            None,
            "launch-1",
            "Example",
            snapshot_needed_on_shutdown=False,
        )
    )


def test_deploy_local_skips_redundant_shutdown_snapshot(tmp_path, monkeypatch):
    from psynet.command_line import psynet
    from psynet.local_deployment import DatabaseOwner, Snapshot
    from psynet.utils import working_directory

    (tmp_path / "experiment.py").write_text("")
    archive = tmp_path / "data/snapshots/gibbs/000004.zip"
    archive.parent.mkdir(parents=True)
    _write_archive(archive)
    latest = Snapshot(
        sequence=4,
        path=archive,
        metadata_path=archive.with_suffix(".json"),
        created_at="2026-09-13T12:00:00Z",
        reason="participant_finished",
        deployment_id="launch-1",
        parent_sequence=3,
        participant_count=1,
        sha256=None,
    )
    events = []
    snapshot_calls = []

    @contextmanager
    def unlocked(*_args):
        yield

    monkeypatch.setattr("psynet.command_line.local_database_lock", unlocked)
    monkeypatch.setattr(
        "psynet.services.ensure_local_services", Mock(return_value=True)
    )
    monkeypatch.setattr(
        "psynet.command_line.protect_existing_database", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        "psynet.command_line.choose_snapshot", lambda *_args, **_kwargs: latest
    )
    monkeypatch.setattr(
        "psynet.command_line._run_local", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes", lambda: True
    )
    monkeypatch.setattr(
        "psynet.command_line.latest_snapshot_covers_owner",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "psynet.command_line.read_database_owner",
        lambda: DatabaseOwner(
            "gibbs",
            tmp_path,
            "launch-1",
            "Example",
            snapshot_needed_on_shutdown=False,
        ),
    )
    monkeypatch.setattr(
        "psynet.command_line.list_snapshots", lambda *_args, **_kwargs: [latest]
    )
    monkeypatch.setattr(
        "psynet.command_line.create_snapshot",
        lambda *args, **kwargs: snapshot_calls.append((args, kwargs)) or latest,
    )
    monkeypatch.setattr(
        "psynet.command_line.record_deployment_event",
        lambda *args, **kwargs: events.append((args, kwargs)),
    )

    record_launch(tmp_path, "gibbs", "launch-1")
    with working_directory(tmp_path):
        result = CliRunner().invoke(
            psynet,
            ["deploy", "local", "--id", "gibbs", "--snapshot", "latest"],
        )

    assert result.exit_code == 0, result.output
    assert snapshot_calls == []
    assert [args[1] for args, _kwargs in events] == [
        "deploy.requested",
        "deploy.stopped",
    ]
    stopped = events[-1][1]
    assert stopped["saved"] is True
    assert stopped["snapshot"] == 4
    assert stopped["shutdown_snapshot"] is False


def test_deploy_local_writes_shutdown_snapshot_if_workers_survive(
    tmp_path, monkeypatch
):
    from psynet.command_line import psynet
    from psynet.local_deployment import DatabaseOwner, Snapshot
    from psynet.utils import working_directory

    (tmp_path / "experiment.py").write_text("")
    archive = tmp_path / "data/snapshots/gibbs/000004.zip"
    archive.parent.mkdir(parents=True)
    _write_archive(archive)
    latest = Snapshot(
        sequence=4,
        path=archive,
        metadata_path=archive.with_suffix(".json"),
        created_at="2026-09-13T12:00:00Z",
        reason="participant_finished",
        deployment_id="launch-1",
        parent_sequence=3,
        participant_count=1,
        sha256=None,
    )
    snapshot_calls = []

    @contextmanager
    def unlocked(*_args):
        yield

    monkeypatch.setattr("psynet.command_line.local_database_lock", unlocked)
    monkeypatch.setattr(
        "psynet.services.ensure_local_services", Mock(return_value=True)
    )
    monkeypatch.setattr(
        "psynet.command_line.protect_existing_database", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        "psynet.command_line.choose_snapshot", lambda *_args, **_kwargs: latest
    )
    monkeypatch.setattr(
        "psynet.command_line._run_local", lambda *_args, **_kwargs: None
    )
    kill_results = iter((True, False))
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes",
        lambda: next(kill_results),
    )
    monkeypatch.setattr(
        "psynet.command_line.latest_snapshot_covers_owner",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "psynet.command_line.read_database_owner",
        lambda: DatabaseOwner(
            "gibbs",
            tmp_path,
            "launch-1",
            "Example",
            snapshot_needed_on_shutdown=False,
        ),
    )
    monkeypatch.setattr(
        "psynet.command_line.list_snapshots", lambda *_args, **_kwargs: [latest]
    )
    monkeypatch.setattr(
        "psynet.command_line.create_snapshot",
        lambda *args, **kwargs: snapshot_calls.append((args, kwargs)) or latest,
    )
    monkeypatch.setattr(
        "psynet.command_line.record_deployment_event",
        lambda *args, **kwargs: None,
    )

    record_launch(tmp_path, "gibbs", "launch-1")
    with working_directory(tmp_path):
        result = CliRunner().invoke(
            psynet,
            ["deploy", "local", "--id", "gibbs", "--snapshot", "latest"],
        )

    assert result.exit_code == 0, result.output
    assert snapshot_calls
    assert snapshot_calls[0][1]["reason"] == "shutdown"


def test_deploy_local_refuses_to_snapshot_while_workers_survive(tmp_path, monkeypatch):
    from psynet.command_line import psynet
    from psynet.utils import working_directory

    (tmp_path / "experiment.py").write_text("")
    protect = Mock()

    @contextmanager
    def unlocked(*_args):
        yield

    monkeypatch.setattr("psynet.command_line.local_database_lock", unlocked)
    monkeypatch.setattr(
        "psynet.services.ensure_local_services", Mock(return_value=True)
    )
    monkeypatch.setattr("psynet.command_line.protect_existing_database", protect)
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes", lambda: False
    )

    with working_directory(tmp_path):
        result = CliRunner().invoke(psynet, ["deploy", "local", "--id", "gibbs"])

    assert result.exit_code != 0
    assert "worker" in result.output.lower()
    protect.assert_not_called()


def test_deploy_local_saves_shutdown_under_owner_id_on_mismatch(tmp_path, monkeypatch):
    from psynet.command_line import psynet
    from psynet.local_deployment import DatabaseOwner, Snapshot
    from psynet.utils import working_directory

    (tmp_path / "experiment.py").write_text("")
    owner_path = tmp_path / "owner"
    owner_path.mkdir()
    record_launch(owner_path, "other", "launch-1")
    archive = tmp_path / "data/snapshots/other/000001.zip"
    archive.parent.mkdir(parents=True)
    _write_archive(archive)
    latest = Snapshot(
        sequence=1,
        path=archive,
        metadata_path=archive.with_suffix(".json"),
        created_at="2026-09-15T12:00:00Z",
        reason="periodic",
        deployment_id="launch-1",
        parent_sequence=None,
        participant_count=1,
        sha256=None,
    )
    snapshot_calls = []

    @contextmanager
    def unlocked(*_args):
        yield

    monkeypatch.setattr("psynet.command_line.local_database_lock", unlocked)
    monkeypatch.setattr(
        "psynet.services.ensure_local_services", Mock(return_value=True)
    )
    monkeypatch.setattr(
        "psynet.command_line.protect_existing_database", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        "psynet.command_line.choose_snapshot", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        "psynet.command_line._run_local", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes", lambda: True
    )
    monkeypatch.setattr(
        "psynet.command_line.read_database_owner",
        lambda: DatabaseOwner("other", owner_path, "launch-1", "Example"),
    )
    monkeypatch.setattr(
        "psynet.command_line.create_snapshot",
        lambda *args, **kwargs: snapshot_calls.append((args, kwargs)) or latest,
    )
    monkeypatch.setattr(
        "psynet.command_line.record_deployment_event",
        lambda *args, **kwargs: None,
    )

    with working_directory(tmp_path):
        result = CliRunner().invoke(
            psynet,
            ["deploy", "local", "--id", "gibbs"],
        )

    assert result.exit_code != 0
    assert snapshot_calls
    assert snapshot_calls[0][0][0] == owner_path
    assert snapshot_calls[0][0][1] == "other"
    assert snapshot_calls[0][1]["reason"] == "shutdown"
    assert "Saved shutdown snapshot" in result.output


def test_maybe_snapshot_after_participant_finish_clears_shutdown_need(monkeypatch):
    from types import SimpleNamespace

    from psynet.experiment import Experiment

    snapshot = Mock()
    config = Mock()
    config.get.return_value = True
    monkeypatch.setattr("psynet.experiment.get_config", lambda: config)
    session = Mock()
    monkeypatch.setattr("psynet.experiment.db.session", session)

    class Dummy:
        var = SimpleNamespace()

        def _managed_local_live_deployment_info(self):
            return {"local_id": "gibbs"}

        def create_local_deployment_snapshot(self, reason):
            assert reason == "participant_finished"
            assert self.var.local_snapshot_needed_on_shutdown is False
            return snapshot

        def _has_unfinished_participants(self, excluding=None):
            return False

        maybe_snapshot_after_participant_finish = (
            Experiment.maybe_snapshot_after_participant_finish
        )
        _create_participant_finish_snapshot = (
            Experiment._create_participant_finish_snapshot
        )

    dummy = Dummy()
    assert dummy.maybe_snapshot_after_participant_finish(Mock(id=1)) is snapshot
    assert dummy.var.local_snapshot_needed_on_shutdown is False
    assert session.commit.call_count >= 1


def test_maybe_snapshot_after_participant_finish_can_be_disabled(monkeypatch):
    from psynet.experiment import Experiment

    config = Mock()
    config.get.return_value = False
    monkeypatch.setattr("psynet.experiment.get_config", lambda: config)

    class Dummy:
        create_local_deployment_snapshot = Mock()
        maybe_snapshot_after_participant_finish = (
            Experiment.maybe_snapshot_after_participant_finish
        )

    dummy = Dummy()
    assert dummy.maybe_snapshot_after_participant_finish() is None
    dummy.create_local_deployment_snapshot.assert_not_called()


def test_maybe_snapshot_keeps_shutdown_need_when_another_participant_is_working(
    monkeypatch,
):
    from types import SimpleNamespace

    from psynet.experiment import Experiment

    config = Mock()
    config.get.return_value = True
    monkeypatch.setattr("psynet.experiment.get_config", lambda: config)
    monkeypatch.setattr("psynet.experiment.db.session", Mock())

    class Dummy:
        var = SimpleNamespace(local_snapshot_needed_on_shutdown=True)
        create_local_deployment_snapshot = Mock(return_value=Mock())
        _has_unfinished_participants = Mock(return_value=True)
        _managed_local_live_deployment_info = Mock(return_value={"local_id": "gibbs"})
        maybe_snapshot_after_participant_finish = (
            Experiment.maybe_snapshot_after_participant_finish
        )
        _create_participant_finish_snapshot = (
            Experiment._create_participant_finish_snapshot
        )

    dummy = Dummy()
    dummy.maybe_snapshot_after_participant_finish(Mock(id=1))
    assert dummy.var.local_snapshot_needed_on_shutdown is True
    dummy._has_unfinished_participants.assert_called_once()


def test_maybe_snapshot_skips_when_out_of_request_commit_fails(monkeypatch):
    from psynet.experiment import Experiment

    config = Mock()
    config.get.return_value = True
    monkeypatch.setattr("psynet.experiment.get_config", lambda: config)
    session = Mock()
    session.commit.side_effect = RuntimeError("database unavailable")
    monkeypatch.setattr("psynet.experiment.db.session", session)

    class Dummy:
        create_local_deployment_snapshot = Mock()
        _managed_local_live_deployment_info = Mock(return_value={"local_id": "gibbs"})
        maybe_snapshot_after_participant_finish = (
            Experiment.maybe_snapshot_after_participant_finish
        )

    dummy = Dummy()
    assert dummy.maybe_snapshot_after_participant_finish(Mock(id=1)) is None
    dummy.create_local_deployment_snapshot.assert_not_called()


def test_maybe_snapshot_skips_when_not_a_managed_local_live_run(monkeypatch):
    from psynet.experiment import Experiment

    config = Mock()
    config.get.return_value = True
    monkeypatch.setattr("psynet.experiment.get_config", lambda: config)
    session = Mock()
    monkeypatch.setattr("psynet.experiment.db.session", session)

    class Dummy:
        create_local_deployment_snapshot = Mock()
        _managed_local_live_deployment_info = Mock(return_value=None)
        maybe_snapshot_after_participant_finish = (
            Experiment.maybe_snapshot_after_participant_finish
        )

    dummy = Dummy()
    assert dummy.maybe_snapshot_after_participant_finish(Mock(id=1)) is None
    dummy.create_local_deployment_snapshot.assert_not_called()
    session.commit.assert_not_called()


def test_maybe_snapshot_defers_until_after_request_commit(monkeypatch):
    from types import SimpleNamespace

    from flask import Flask

    from psynet.experiment import Experiment

    snapshot = Mock()
    config = Mock()
    config.get.return_value = True
    monkeypatch.setattr("psynet.experiment.get_config", lambda: config)

    snapshot_calls = []

    class Dummy:
        var = SimpleNamespace(local_snapshot_needed_on_shutdown=True)

        def create_local_deployment_snapshot(self, reason):
            assert self.var.local_snapshot_needed_on_shutdown is False
            snapshot_calls.append(reason)
            return snapshot

        _has_unfinished_participants = Mock(return_value=False)
        _managed_local_live_deployment_info = Mock(return_value={"local_id": "gibbs"})
        maybe_snapshot_after_participant_finish = (
            Experiment.maybe_snapshot_after_participant_finish
        )
        _create_participant_finish_snapshot = (
            Experiment._create_participant_finish_snapshot
        )

    dummy = Dummy()
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: dummy)
    session = Mock()
    monkeypatch.setattr("psynet.experiment.db.session", session)
    participant = Mock(id=7)

    class FakeQuery:
        def get(self, id_):
            assert id_ == 7
            return participant

    monkeypatch.setattr(
        "psynet.participant.Participant",
        SimpleNamespace(query=FakeQuery()),
    )

    threads = []
    monkeypatch.setattr(
        "psynet.experiment.threading.Thread",
        lambda **kwargs: threads.append(kwargs) or Mock(),
    )
    app = Flask(__name__)
    with app.test_request_context("/timeline"):
        assert dummy.maybe_snapshot_after_participant_finish(participant) is None
        Experiment._after_request_with_finish_snapshot(app.response_class())
        assert snapshot_calls == []
        assert dummy.var.local_snapshot_needed_on_shutdown is True
    (thread,) = threads
    thread["target"](*thread["args"])

    assert snapshot_calls == ["participant_finished"]
    assert dummy.var.local_snapshot_needed_on_shutdown is False
    assert session.commit.call_count >= 1


def test_after_request_skips_finish_snapshot_on_error(monkeypatch):
    from flask import Flask, g

    from psynet.experiment import Experiment

    session = Mock()
    monkeypatch.setattr("psynet.experiment.db.session", session)
    started = []
    monkeypatch.setattr(
        "psynet.experiment.threading.Thread",
        lambda *args, **kwargs: started.append(kwargs) or Mock(),
    )

    app = Flask(__name__)
    with app.test_request_context("/timeline"):
        g.psynet_finish_snapshot_needed = True
        response = Experiment._after_request_with_finish_snapshot(
            app.response_class(status=500)
        )
        assert g.psynet_finish_snapshot_needed is True

    assert response.status_code == 500
    session.commit.assert_not_called()
    assert started == []


def test_after_request_snapshots_off_the_request_thread(monkeypatch):
    from flask import Flask, g

    from psynet.experiment import Experiment

    session = Mock()
    monkeypatch.setattr("psynet.experiment.db.session", session)
    created = []

    class FakeThread:
        def __init__(self, target, args=(), **kwargs):
            created.append((target, args))

        def start(self):
            created.append("started")

    monkeypatch.setattr("psynet.experiment.threading.Thread", FakeThread)
    monkeypatch.setattr(
        "psynet.experiment.get_experiment",
        lambda: Mock(_create_participant_finish_snapshot=Mock()),
    )

    app = Flask(__name__)
    with app.test_request_context("/timeline"):
        g.psynet_finish_snapshot_needed = True
        g.psynet_finish_snapshot_participant_id = 7
        response = Experiment._after_request_with_finish_snapshot(
            app.response_class(status=200)
        )
        assert g.psynet_finish_snapshot_needed is False

    assert response.status_code == 200
    session.commit.assert_called_once()
    assert created[0][0] == Experiment._participant_finish_snapshot_off_request
    assert created[0][1][1] == 7
    assert created[1] == "started"


def test_create_local_deployment_snapshot_ignores_non_live_runs(monkeypatch):
    from psynet.experiment import Experiment

    monkeypatch.setattr("psynet.experiment.deployment_info.is_available", lambda: True)
    monkeypatch.setattr(
        "psynet.experiment.deployment_info.read_all",
        lambda: {
            "is_local_deployment": True,
            "mode": "debug",
            "local_id": "gibbs",
            "local_experiment_path": "/tmp/exp",
        },
    )
    create_snapshot = Mock()
    monkeypatch.setattr("psynet.local_deployment.create_snapshot", create_snapshot)

    assert Experiment.create_local_deployment_snapshot("participant_finished") is None
    create_snapshot.assert_not_called()


def test_create_local_deployment_snapshot_writes_for_live_runs(monkeypatch):
    from psynet.experiment import Experiment

    snapshot = Mock()
    monkeypatch.setattr("psynet.experiment.deployment_info.is_available", lambda: True)
    monkeypatch.setattr(
        "psynet.experiment.deployment_info.read_all",
        lambda: {
            "is_local_deployment": True,
            "mode": "live",
            "local_id": "gibbs",
            "local_experiment_path": "/tmp/exp",
            "deployment_id": "launch-1",
            "resumed_from": 3,
        },
    )
    create_snapshot = Mock(return_value=snapshot)
    monkeypatch.setattr("psynet.local_deployment.create_snapshot", create_snapshot)
    _use_owner(monkeypatch, _managed_owner(Path("/tmp/exp")))

    assert (
        Experiment.create_local_deployment_snapshot("participant_finished") is snapshot
    )
    create_snapshot.assert_called_once_with(
        "/tmp/exp",
        "gibbs",
        reason="participant_finished",
        deployment_id="launch-1",
        resumed_from=3,
    )


def test_end_logic_snapshots_after_the_debrief():
    import inspect

    from psynet.end import EndLogic

    source = inspect.getsource(EndLogic.resolve)
    assert "snapshot_after_participant_finish" in source


def test_stamp_deployment_identity_overwrites_restored_archive_identity(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from psynet.experiment import Experiment

    monkeypatch.setattr(
        "psynet.experiment.deployment_info.read_all",
        lambda: {
            "deployment_id": "launch-new",
            "local_id": "gibbs",
            "local_experiment_path": str(tmp_path),
            "git_commit_sha": "abc",
            "git_dirty": False,
        },
    )

    class Dummy:
        label = "Demo"
        var = SimpleNamespace(
            deployment_id="launch-old",
            local_deployment_id="other",
            local_experiment_path="/tmp/other",
        )
        _stamp_deployment_identity = Experiment._stamp_deployment_identity

    dummy = Dummy()
    assert dummy._stamp_deployment_identity() == "gibbs"
    assert dummy.var.deployment_id == "launch-new"
    assert dummy.var.local_deployment_id == "gibbs"
    assert dummy.var.local_experiment_path == str(tmp_path)
    assert dummy.var.label == "Demo"
    assert dummy.var.git_commit_sha == "abc"
    assert dummy.var.git_dirty is False
    assert (tmp_path / "data/snapshots/gibbs/launches.json").exists()


def test_starting_a_participant_marks_shutdown_snapshot_needed():
    from types import SimpleNamespace

    from psynet.experiment import Experiment

    class Dummy:
        var = SimpleNamespace()
        _managed_local_live_deployment_info = staticmethod(
            lambda: {"local_id": "gibbs"}
        )
        mark_local_snapshot_needed_on_shutdown = (
            Experiment.mark_local_snapshot_needed_on_shutdown
        )

    dummy = Dummy()
    dummy.mark_local_snapshot_needed_on_shutdown()
    assert dummy.var.local_snapshot_needed_on_shutdown is True


def test_starting_a_participant_does_not_mark_debug_runs():
    from types import SimpleNamespace

    from psynet.experiment import Experiment

    class Dummy:
        var = SimpleNamespace()
        _managed_local_live_deployment_info = staticmethod(lambda: None)
        mark_local_snapshot_needed_on_shutdown = (
            Experiment.mark_local_snapshot_needed_on_shutdown
        )

    dummy = Dummy()
    dummy.mark_local_snapshot_needed_on_shutdown()
    assert not hasattr(dummy.var, "local_snapshot_needed_on_shutdown")


def _managed_owner(path, deployment_id="launch-1"):
    from psynet.local_deployment import DatabaseOwner

    return DatabaseOwner("gibbs", path, deployment_id, "Gibbs demo")


def _use_owner(monkeypatch, owner):
    monkeypatch.setattr("psynet.local_deployment.read_database_owner", lambda: owner)


def _save_snapshot(path, reason="participant_finished", deployment_id="launch-1"):
    from psynet.local_deployment import create_snapshot

    return create_snapshot(
        path,
        "gibbs",
        reason=reason,
        deployment_id=deployment_id,
        exporter=_export_archive,
    )


def test_protect_existing_database_explains_a_missing_directory(tmp_path, monkeypatch):
    from psynet.local_deployment import protect_existing_database

    _use_owner(monkeypatch, _managed_owner(tmp_path / "deleted"))

    with pytest.raises(RuntimeError, match="psynet rescue --id") as error:
        protect_existing_database(tmp_path)

    assert str(tmp_path / "deleted") in str(error.value)


def test_renaming_the_directory_of_a_running_deployment_loses_nothing(
    tmp_path, monkeypatch
):
    """Saving must not recreate the old directory, or the data would stay there."""
    from psynet.deployment_events import record_deployment_event
    from psynet.local_deployment import choose_snapshot, protect_existing_database

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    # This launch has started, but only an earlier one has saved a snapshot.
    _save_snapshot(old, "shutdown", "launch-0")
    record_launch(old, "gibbs", "launch-1")
    old.rename(new)

    with pytest.raises(RuntimeError, match="still in the local database"):
        _save_snapshot(old, "shutdown")
    record_deployment_event(old, "deploy.stopped", "gibbs")
    assert not old.exists()

    _use_owner(monkeypatch, _managed_owner(old))
    monkeypatch.setattr("psynet.local_deployment.read_response_watermark", lambda: 1)
    monkeypatch.setattr(
        "psynet.local_deployment.export_database_snapshot",
        lambda path: _export_archive(path, max_response_id=1),
    )
    protect_existing_database(new)

    resumed = choose_snapshot(new, "gibbs", requested="latest")
    assert (resumed.reason, resumed.max_response_id) == ("recovery-before-reset", 1)


def test_protect_existing_database_follows_a_renamed_directory(tmp_path, monkeypatch):
    """The record of launches moves with the directory and shows where the data belongs."""
    from psynet.local_deployment import protect_existing_database

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    record_launch(old, "gibbs", "launch-1")
    _save_snapshot(old)
    old.rename(new)
    _use_owner(monkeypatch, _managed_owner(old))
    monkeypatch.setattr(
        "psynet.local_deployment.latest_snapshot_covers_owner", lambda *_args: False
    )
    monkeypatch.setattr(
        "psynet.local_deployment.export_database_snapshot", _export_archive
    )

    snapshot = protect_existing_database(new)

    assert snapshot.reason == "recovery-before-reset"
    assert snapshot.path.parent == new / "data" / "snapshots" / "gibbs"
    assert not old.exists()


def test_protect_existing_database_follows_a_directory_that_was_replaced(
    tmp_path, monkeypatch, capsys
):
    """A new directory at the old location must not receive the renamed study's data."""
    from psynet.deployment_events import record_deployment_event
    from psynet.local_deployment import list_snapshots, protect_existing_database

    old, new = tmp_path / "study", tmp_path / "study-wave1"
    old.mkdir()
    record_launch(old, "gibbs", "launch-1")
    old.rename(new)
    old.mkdir()
    # Written by the launch that was still running when its directory was renamed.
    record_deployment_event(old, "deploy.stopped", "gibbs", deployment_id="launch-1")
    _use_owner(monkeypatch, _managed_owner(old))
    monkeypatch.setattr(
        "psynet.local_deployment.export_database_snapshot", _export_archive
    )

    protect_existing_database(new)

    assert list_snapshots(old, "gibbs") == []
    assert [s.reason for s in list_snapshots(new, "gibbs")] == ["recovery-before-reset"]
    assert str(new / "data" / "snapshots" / "gibbs") in capsys.readouterr().out


def test_protect_existing_database_does_not_save_into_a_new_directory(
    tmp_path, monkeypatch
):
    """A new directory at the old location must not resume the renamed study's data."""
    from psynet.deployment_events import record_deployment_event
    from psynet.local_deployment import list_snapshots, protect_existing_database

    monkeypatch.setattr(
        "psynet.local_deployment.export_database_snapshot", _export_archive
    )
    study = tmp_path / "study"
    study.mkdir()
    _use_owner(monkeypatch, _managed_owner(study))
    # psynet export local records the ID of the data that it finds.
    record_deployment_event(study, "export.succeeded", "gibbs")

    with pytest.raises(RuntimeError, match="was moved or deleted"):
        protect_existing_database(study)
    assert list_snapshots(study, "gibbs") == []

    record_launch(study, "gibbs", "launch-1")
    protect_existing_database(study)
    assert len(list_snapshots(study, "gibbs")) == 1


def test_prepare_reports_an_unprotected_database_without_a_traceback(
    tmp_path, monkeypatch
):
    import click

    from psynet.command_line import _prepare
    from psynet.utils import working_directory

    @contextmanager
    def unlocked(*_args):
        yield

    def refuse(*_args, **_kwargs):
        raise RuntimeError("save the database first")

    monkeypatch.setattr("psynet.command_line.local_database_lock", unlocked)
    monkeypatch.setattr(
        "psynet.command_line.kill_psynet_worker_processes", lambda: True
    )
    monkeypatch.setattr("psynet.command_line.protect_existing_database", refuse)
    prepare_unlocked = Mock()
    monkeypatch.setattr("psynet.command_line._prepare_unlocked", prepare_unlocked)

    with working_directory(tmp_path):
        with pytest.raises(click.ClickException, match="save the database first"):
            _prepare()
    prepare_unlocked.assert_not_called()


def test_snapshots_and_the_event_log_stay_out_of_git(tmp_path):
    """An experiment's own .gitignore may predate snapshots."""
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _save_snapshot(tmp_path)
    (tmp_path / "data" / "notes.txt").write_text("mine")

    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert status.split() == ["??", "data/notes.txt"]


def test_ignore_in_git_keeps_an_existing_file(tmp_path):
    from psynet.deployment_events import ignore_in_git

    (tmp_path / ".gitignore").write_text("mine\n")
    ignore_in_git(tmp_path, "*")
    assert (tmp_path / ".gitignore").read_text() == "mine\n"


def test_waiting_for_a_file_lock_lets_gevent_run_the_holder(tmp_path):
    """Two participants finishing together must not freeze the web server.

    One greenlet holds the lock while it waits for the snapshot process, and
    another asks for the lock. If the second blocks the whole process, the
    first can never finish.
    """
    import subprocess
    import sys

    script = """
import sys
from gevent import monkey; monkey.patch_all()
import gevent
from pathlib import Path
from psynet.deployment_events import file_lock

def hold(seconds):
    with file_lock(Path(sys.argv[1])):
        gevent.sleep(seconds)

gevent.joinall([gevent.spawn(hold, 0.3) for _ in range(3)], raise_error=True)
print("finished")
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "lock")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.stdout.strip() == "finished", result.stderr


@pytest.fixture
def export_local(tmp_path, monkeypatch):
    """Run ``psynet export local`` with a given database owner, and record what it does."""
    from contextlib import nullcontext

    from click.testing import CliRunner

    from psynet import command_line

    record_launch(tmp_path, "gibbs", "x__mode=live__launch=1")
    monkeypatch.chdir(tmp_path)
    snapshot = Mock(path=tmp_path / "1.zip", sequence=1, created_at="today")
    calls = Mock()
    calls.child.return_value.returncode = 0
    monkeypatch.setattr(command_line, "db_connection", lambda _: nullcontext())
    monkeypatch.setattr(command_line, "list_snapshots", lambda *_: [snapshot])
    monkeypatch.setattr(command_line, "choose_snapshot", lambda *_: snapshot)
    monkeypatch.setattr(command_line, "_check_archive_fits_experiment", Mock())
    monkeypatch.setattr(command_line, "export_", calls.database)
    monkeypatch.setattr(
        command_line,
        "_scratch_environment",
        lambda _: nullcontext({"DATABASE_URL": "scratch"}),
    )
    monkeypatch.setattr(command_line.subprocess, "run", calls.child)

    def run(owner, *args):
        monkeypatch.setattr(command_line, "read_database_owner", lambda: owner)
        result = CliRunner().invoke(command_line.export__local, args)
        return result, calls

    return run


@pytest.mark.parametrize("held", [True, False])
def test_export_local_does_not_overlap_with_a_reset(export_local, tmp_path, held):
    from psynet.local_deployment import snapshot_export_lock

    def export(*_, **__):
        with pytest.raises(RuntimeError, match="being exported or reset"):
            with snapshot_export_lock(tmp_path):
                pass

    if held:
        with snapshot_export_lock(tmp_path):
            result, calls = export_local(_owner(tmp_path.resolve()))
        assert result.exit_code == 1 and "Try again" in result.output
        calls.database.assert_not_called()
    else:
        _, calls = export_local(None)
        calls.database.side_effect = export
        result, _ = export_local(_owner(tmp_path.resolve()))
        assert result.exit_code == 0, result.output


def _owner(path, local_id="gibbs", mode="live"):
    from psynet.local_deployment import DatabaseOwner

    launch = "1" if local_id in (None, "gibbs") else local_id
    return DatabaseOwner(
        local_id, path, f"x__mode={mode}__launch={launch}", "Gibbs demo"
    )


def test_export_local_with_id_uses_the_database_if_it_holds_the_study(
    export_local, tmp_path
):
    result, calls = export_local(_owner(tmp_path.resolve()), "--id", "gibbs")
    assert result.exit_code == 0, result.output
    calls.database.assert_called_once()
    calls.child.assert_not_called()


@pytest.mark.parametrize("held", ["nothing", "debug", "other id", "other directory"])
def test_export_local_with_id_falls_back_to_the_latest_snapshot(
    export_local, tmp_path, held
):
    owner = {
        "nothing": None,
        "debug": _owner(None, None, "debug"),
        "other id": _owner(tmp_path.resolve(), "other"),
        "other directory": replace(
            _owner(tmp_path.resolve() / "elsewhere"), deployment_id="elsewhere"
        ),
    }[held]
    result, calls = export_local(
        owner, "--id", "gibbs", "--path", "out", "--assets", "none", "--comment", "hi"
    )
    assert result.exit_code == 0, result.output
    calls.database.assert_not_called()
    load, export = calls.child.call_args_list
    assert load.args[0][-2:] == ["load", str(tmp_path / "1.zip")]
    assert export.args[0][3:] == (
        ["export", "local", "--assets", "none", "--path", "out", "--comment", "hi"]
    )
    # Both must leave the local database alone.
    assert [c.kwargs["env"]["DATABASE_URL"] for c in (load, export)] == ["scratch"] * 2


def test_export_local_with_id_refuses_what_it_cannot_check(export_local):
    from psynet.local_deployment import UNREADABLE_DATABASE_OWNER

    result, calls = export_local(UNREADABLE_DATABASE_OWNER, "--id", "gibbs")
    assert result.exit_code == 1 and "Try again" in result.output
    result, calls = export_local(None, "--id", "nope")
    assert result.exit_code == 1 and "no local deployment 'nope'" in result.output
    calls.child.assert_not_called()
    calls.database.assert_not_called()


@pytest.mark.parametrize("mode", ["live", "debug"])
def test_export_local_without_id_mentions_studies_that_it_does_not_export(
    export_local, tmp_path, mode
):
    live = mode == "live"
    owner = _owner(tmp_path.resolve(), "gibbs") if live else _owner(None, None, mode)
    result, calls = export_local(owner)
    assert result.exit_code == 0, result.output
    calls.database.assert_called_once()
    assert ("psynet export local --id gibbs" in result.output) is not live


def _study(root, local_id="gibbs", reason="shutdown", run=1, exports=True):
    """Make a study with one snapshot, two of its exports and another study's export."""
    from psynet.local_deployment import create_snapshot

    launch = f"{local_id}__mode=live__launch={run}"
    record_launch(root, local_id, launch)
    create_snapshot(
        root, local_id, reason, launch, exporter=lambda path: _write_archive(path)
    )
    for name, deployment_id in [
        ("latest", launch),
        ("history/1", launch),
        ("history/2", "debug"),
    ] * exports:
        export = root / "exports" / name
        export.mkdir(parents=True)
        (export / "manifest.json").write_text(
            json.dumps({"deployment_id": deployment_id})
        )


def test_set_aside_keeps_old_data_away_from_the_original_id(tmp_path):
    from psynet.local_deployment import (
        is_set_aside,
        list_snapshots,
        set_aside_local_deployment,
    )

    _study(tmp_path)
    old_id = set_aside_local_deployment(tmp_path, "gibbs")

    assert is_set_aside(old_id) and not is_set_aside("gibbs-old")
    assert list_snapshots(tmp_path, "gibbs") == []
    assert len(list_snapshots(tmp_path, old_id)) == 1
    exports = tmp_path / "exports"
    assert not (exports / "latest").exists()
    assert sorted(path.name for path in (exports / old_id).iterdir()) == ["1", "latest"]
    assert [path.name for path in (exports / "history").iterdir()] == ["2"]

    # A second reset in the same minute must not merge the two runs.
    shutil.rmtree(exports)
    _study(tmp_path, run=2)
    second = set_aside_local_deployment(tmp_path, "gibbs")
    assert second != old_id and is_set_aside(second)
    assert len(list_snapshots(tmp_path, old_id)) == 1


@pytest.fixture
def deploy_local(tmp_path, monkeypatch):
    """Run ``psynet deploy local`` without starting an experiment."""
    from contextlib import nullcontext

    from click.testing import CliRunner

    from psynet import command_line

    calls = Mock()
    calls.refuse.side_effect = lambda: nullcontext()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("psynet.services.ensure_local_services", Mock())
    for name, value in {
        "local_database_lock": lambda *_: nullcontext(),
        "kill_psynet_worker_processes": lambda: True,
        "protect_existing_database": calls.protect,
        "empty_local_database": calls.empty,
        "_run_local": calls.run,
        "_save_stopped_local_deployment": Mock(),
        "_refuse_if_local_server_running": calls.refuse,
    }.items():
        monkeypatch.setattr(command_line, name, value)

    def run(*args, answer="y\n"):
        result = CliRunner().invoke(command_line.deploy__local, args, input=answer)
        return result, [call[0] for call in calls.mock_calls]

    return run


def test_deploy_local_reset_saves_then_empties_then_starts(deploy_local, tmp_path):
    from psynet.local_deployment import list_snapshots

    _study(tmp_path)
    result, calls = deploy_local("--id", "gibbs", "--reset")
    assert result.exit_code == 0, result.output
    assert calls == ["protect", "refuse", "empty", "run"]
    assert "gibbs-old-" in result.output
    assert list_snapshots(tmp_path, "gibbs") == []


@pytest.mark.parametrize("args", [[], ["--snapshot", "none"]])
def test_deploy_local_choosing_a_new_database_also_resets(
    deploy_local, tmp_path, monkeypatch, args
):
    from psynet.local_deployment import list_snapshots

    _study(tmp_path)
    monkeypatch.setattr("psynet.command_line.choose_snapshot", lambda *_, **__: None)
    result, calls = deploy_local("--id", "gibbs", *args)
    assert result.exit_code == 0, result.output
    assert "empty" in calls
    assert list_snapshots(tmp_path, "gibbs") == []


def test_an_old_run_cannot_be_reset(deploy_local, tmp_path):
    from psynet.local_deployment import list_snapshots

    old_id = "gibbs-old-2026-12-31-1432"
    _study(tmp_path, old_id)
    result, calls = deploy_local("--id", old_id, "--reset")
    assert result.exit_code == 1 and "use another ID" in result.output
    assert "empty" not in calls
    assert len(list_snapshots(tmp_path, old_id)) == 1


def test_an_old_run_without_its_snapshots_does_not_start_empty(deploy_local, tmp_path):
    _study(tmp_path)
    result, calls = deploy_local("--id", "gibbs-old-2026-12-31-1432")
    assert result.exit_code == 1 and "Put them back" in result.output
    assert "run" not in calls


@pytest.mark.parametrize(
    "args,answer,message",
    [
        (["--id", "gibbs", "--reset"], "n\n", "Nothing was reset"),
        (["--id", "nope", "--reset"], "y\n", "no data to reset"),
        (["--id", "gibbs", "--reset", "--snapshot", "1"], "y\n", "cannot combine"),
    ],
)
def test_deploy_local_reset_changes_nothing_when_refused(
    deploy_local, tmp_path, args, answer, message
):
    from psynet.local_deployment import list_snapshots

    _study(tmp_path)
    result, calls = deploy_local(*args, answer=answer)
    assert result.exit_code != 0
    assert message in result.output
    assert "empty" not in calls and "run" not in calls
    assert len(list_snapshots(tmp_path, "gibbs")) == 1


def test_exports_of_a_set_aside_run_stay_out_of_latest(export_local, tmp_path):
    from psynet.local_deployment import DatabaseOwner

    old_id = "gibbs-old-2026-12-31-1432"
    record_launch(tmp_path, old_id, f"x__mode=live__launch={old_id}")
    result, calls = export_local(None, "--id", old_id)
    assert result.exit_code == 0, result.output
    command = calls.child.call_args_list[1].args[0]
    expected = str(Path.cwd() / "exports" / old_id / "latest")
    assert command[command.index("--path") + 1] == expected
    # The same applies without --id, when that run is in the database.
    result, calls = export_local(_owner(tmp_path.resolve(), old_id))
    assert calls.database.call_args.kwargs["path"] == expected
    # And when it was loaded from an export made before the study had an ID.
    launch = f"x__mode=live__launch={old_id}"
    result, calls = export_local(DatabaseOwner(None, None, launch, "x", is_copy=True))
    assert calls.database.call_args.kwargs["path"] == expected


def test_missing_asset_files_finds_missing_and_incomplete_files(tmp_path):
    from psynet.local_deployment import missing_asset_files

    root = tmp_path / "assets"
    root.mkdir()
    for name, size in [("whole", 100), ("cut", 40)]:
        (root / name).write_bytes(b"x" * size)
    local = json.dumps({"py/object": "psynet.asset.LocalStorage", "_root": str(root)})
    s3 = json.dumps({"py/object": "psynet.asset.S3Storage"})
    archive = tmp_path / "1.zip"
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(["storage", "deposited", "host_path", "size_mb", "export_path"])
    size = 100 / 1024 / 1024
    writer.writerows(
        [
            [local, "t", "whole", size, "whole.wav"],
            [local, "t", "cut", size, "cut.wav"],
            [local, "t", "gone", size, "gone.wav"],
            [local, "f", "not-yet", size, "not-yet.wav"],
            [s3, "t", "elsewhere", size, "elsewhere.wav"],
            ["", "t", "", "", "external.wav"],
        ]
    )
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("data/asset.csv", text.getvalue())
    assert missing_asset_files(Mock(path=archive)) == (["cut.wav", "gone.wav"], 3)


@pytest.mark.parametrize("after_rename", [False, True])
def test_an_interrupted_reset_keeps_a_run_together(tmp_path, monkeypatch, after_rename):
    from psynet import local_deployment
    from psynet.local_deployment import (
        list_snapshots,
        move_set_aside_exports,
        set_aside_local_deployment,
    )

    _study(tmp_path)
    exports, snapshots = tmp_path / "exports", tmp_path / "data/snapshots"
    with monkeypatch.context() as patch:
        if after_rename:
            stop = Mock(side_effect=KeyboardInterrupt)
            patch.setattr(local_deployment, "move_set_aside_exports", stop)
        else:
            patch.setattr(local_deployment.os, "rename", Mock(side_effect=OSError))
        with pytest.raises((KeyboardInterrupt, OSError)):
            set_aside_local_deployment(tmp_path, "gibbs")
    assert (exports / "latest").exists()

    if after_rename:
        move_set_aside_exports(tmp_path)  # Called by the next command.
    else:
        assert len(list_snapshots(tmp_path, "gibbs")) == 1
        set_aside_local_deployment(tmp_path, "gibbs")
    (old,) = snapshots.glob("gibbs*")
    assert len(list_snapshots(tmp_path, old.name)) == 1
    assert not (exports / "latest").exists()
    assert [path.name for path in exports.glob("gibbs*")] == [old.name]


def test_a_database_that_missed_a_reset_belongs_to_the_old_run(tmp_path, monkeypatch):
    """It may be a second database, or have been filled by ``psynet load``."""
    from psynet import local_deployment
    from psynet.deployment_events import (
        deployment_event_log,
        record_deployment_event,
    )
    from psynet.local_deployment import (
        DatabaseOwner,
        create_snapshot,
        database_belongs_to,
        list_snapshots,
        protect_existing_database,
        resolve_owner,
        set_aside_local_deployment,
    )

    def export(path):
        return _write_archive(path)

    _study(tmp_path)
    launch = "gibbs__mode=live__launch=1"
    first = set_aside_local_deployment(tmp_path, "gibbs")
    shutil.rmtree(tmp_path / "exports")
    _study(tmp_path, run=2)
    # An export from the old database must not make it part of the second run.
    record_deployment_event(tmp_path, "export.succeeded", "gibbs", deployment_id=launch)
    second = set_aside_local_deployment(tmp_path, "gibbs")
    owner = DatabaseOwner("gibbs", tmp_path.resolve(), launch, "Gibbs")
    assert resolve_owner(owner, tmp_path).local_id == first
    assert database_belongs_to(owner, tmp_path, first)
    assert not database_belongs_to(owner, tmp_path, "gibbs")
    newer = replace(owner, deployment_id="gibbs__mode=live__launch=2")
    assert resolve_owner(newer, tmp_path).local_id == second
    unknown = replace(owner, deployment_id="3")
    assert not database_belongs_to(unknown, tmp_path, "gibbs")

    # The directory may have been moved, too.
    moved = replace(owner, experiment_path=tmp_path / "before")
    assert resolve_owner(moved, tmp_path) == replace(owner, local_id=first)

    monkeypatch.setattr(local_deployment, "read_database_owner", lambda: owner)
    monkeypatch.setattr(local_deployment, "read_response_watermark", lambda: 99)
    monkeypatch.setattr(local_deployment, "export_database_snapshot", export)
    protect_existing_database(tmp_path)
    assert len(list_snapshots(tmp_path, first)) == 2

    # A server that outlived the reset, without the history log.
    deployment_event_log(tmp_path).unlink()
    create_snapshot(tmp_path, "gibbs", "periodic", launch, exporter=export)
    assert len(list_snapshots(tmp_path, first)) == 3
    assert list_snapshots(tmp_path, "gibbs") == []

    # If the old run's folder is gone, its data must not end up in the new run's.
    _study(tmp_path, run=3, exports=False)
    shutil.rmtree(tmp_path / "data/snapshots" / first)
    with pytest.raises(RuntimeError, match="was moved or deleted"):
        protect_existing_database(tmp_path)
    assert len(list_snapshots(tmp_path, "gibbs")) == 1


def test_a_reset_needs_to_know_whose_the_latest_export_is(deploy_local, tmp_path):
    from psynet.local_deployment import list_snapshots

    _study(tmp_path)
    (tmp_path / "exports/latest/manifest.json").unlink()
    result, calls = deploy_local("--id", "gibbs", "--reset")
    assert result.exit_code == 1 and "manifest.json" in result.output
    assert "empty" not in calls
    assert len(list_snapshots(tmp_path, "gibbs")) == 1


def test_starting_again_sets_a_run_without_snapshots_aside(deploy_local, tmp_path):
    """Its data can be in another database, if it crashed before its first snapshot."""
    record_launch(tmp_path, "gibbs", "launch-1")
    result, _ = deploy_local("--id", "gibbs", "--snapshot", "none")
    assert result.exit_code == 0 and "gibbs-old-" in result.output
    assert not (tmp_path / "data/snapshots/gibbs").exists()


@pytest.mark.parametrize("name", ["a", "z", "gibbs.bak", "gibbs copy"])
def test_a_copy_of_a_snapshot_folder_does_not_take_over(tmp_path, name):
    from psynet.local_deployment import (
        create_snapshot,
        database_belongs_to,
        set_aside_local_deployment,
    )

    _study(tmp_path)
    snapshots = tmp_path / "data/snapshots"
    shutil.copytree(snapshots / "gibbs", snapshots / name)
    launch = "gibbs__mode=live__launch=1"
    owner = replace(_owner(tmp_path.resolve()), deployment_id=launch)
    assert database_belongs_to(owner, tmp_path, "gibbs")
    saved = create_snapshot(
        tmp_path, "gibbs", "periodic", launch, exporter=lambda p: _write_archive(p)
    )
    assert saved.path.parent.name == "gibbs"
    old_id = set_aside_local_deployment(tmp_path, "gibbs")
    assert (tmp_path / "exports" / old_id / "latest").exists()
    assert database_belongs_to(owner, tmp_path, old_id)


def test_an_archive_is_not_added_to_a_study_that_has_data(deploy_local, tmp_path):
    _study(tmp_path)
    result, calls = deploy_local("--id", "gibbs", "--archive", "old.zip")
    assert result.exit_code == 2 and "already has data" in result.output
    assert "run" not in calls
    result, calls = deploy_local("--id", "new", "--archive", "old.zip")
    assert result.exit_code == 0 and "run" in calls


def test_old_snapshots_with_more_data_than_later_ones_are_kept(tmp_path):
    """``psynet load`` can open an early snapshot, which is then saved again."""
    from psynet.local_deployment import create_snapshot, remove_old_snapshots

    for participants in (1, 2, 1):
        create_snapshot(
            tmp_path,
            "gibbs",
            "periodic",
            "launch",
            exporter=lambda path: (_write_archive(path), participants)[1],
        )
    assert remove_old_snapshots(tmp_path, "gibbs", keep=1) == [1]


def test_stopping_early_does_not_save_another_directorys_study_here(
    tmp_path, monkeypatch
):
    from psynet import command_line, local_deployment
    from psynet.local_deployment import list_snapshots

    here, there = tmp_path / "here", tmp_path / "there"
    for path in (here, there):
        path.mkdir()
    _study(there)
    owner = replace(_owner(there.resolve()), deployment_id="gibbs__mode=live__launch=1")
    monkeypatch.setattr(command_line, "kill_psynet_worker_processes", lambda: True)
    monkeypatch.setattr(command_line, "read_database_owner", lambda: owner)
    monkeypatch.setattr(
        local_deployment, "export_database_snapshot", lambda path: _write_archive(path)
    )
    with pytest.raises(RuntimeError, match="belongs to local deployment"):
        command_line._save_stopped_local_deployment(here, "gibbs", None, {})
    assert list_snapshots(here, "gibbs") == []
    assert len(list_snapshots(there, "gibbs")) == 2


def test_exporting_a_set_aside_run_again_keeps_its_previous_export(
    tmp_path, monkeypatch
):
    from psynet.command_line import _is_set_aside_export, _set_aside_export_path

    monkeypatch.chdir(tmp_path)
    path = _set_aside_export_path("gibbs-old-2026-12-31-1432")
    assert _is_set_aside_export(path)
    assert not _is_set_aside_export(str(tmp_path / "exports" / "latest"))
    assert not _is_set_aside_export("/elsewhere/gibbs-old-2026-12-31-1432/latest")


def test_a_reset_and_an_export_of_a_snapshot_do_not_overlap(deploy_local, tmp_path):
    from psynet.local_deployment import list_snapshots, snapshot_export_lock

    _study(tmp_path)
    with snapshot_export_lock(tmp_path):
        result, calls = deploy_local("--id", "gibbs", "--reset")
    assert result.exit_code == 1 and "Try again" in result.output
    assert "empty" not in calls
    assert len(list_snapshots(tmp_path, "gibbs")) == 1


def test_an_asset_that_cannot_be_checked_does_not_stop_a_resume(monkeypatch, capsys):
    from psynet import command_line

    monkeypatch.setattr(
        command_line, "missing_asset_files", Mock(side_effect=TypeError("odd"))
    )
    command_line._warn_about_missing_assets(Mock())
    assert "Could not check" in capsys.readouterr().out
    monkeypatch.setattr(command_line, "missing_asset_files", lambda _: (["a.wav"], 2))
    command_line._warn_about_missing_assets(Mock())
    assert "1 of the 2" in capsys.readouterr().out


@pytest.fixture
def rescue(tmp_path, monkeypatch):
    """Run ``rescue_database`` for a given owner, which it may replace."""
    from psynet import local_deployment

    monkeypatch.setattr(local_deployment, "export_database_snapshot", _export_archive)

    def run(owner, local_id="rescued"):
        def take_over(local_id, path):
            new = replace(owner, local_id=local_id, experiment_path=path)
            _use_owner(monkeypatch, new)

        _use_owner(monkeypatch, owner)
        monkeypatch.setattr(local_deployment, "_write_database_owner", take_over)
        local_deployment.rescue_database(tmp_path, local_id)
        owner = local_deployment.read_database_owner()
        assert local_deployment.database_belongs_to(owner, tmp_path, local_id)
        assert len(local_deployment.list_snapshots(tmp_path, local_id)) == 1

    return run


def test_rescue_saves_data_that_belongs_to_no_study(rescue):
    from psynet.local_deployment import DatabaseOwner

    rescue(DatabaseOwner(None, None, "x__mode=live__launch=1", "Older PsyNet"))


def test_rescue_saves_a_study_whose_directory_is_gone(rescue, tmp_path):
    rescue(_managed_owner(tmp_path / "deleted"))


def test_rescue_after_deleting_the_data_folder_keeps_the_id(rescue, tmp_path):
    """Exports of the study's earlier launches stay known as this run's."""
    from psynet.local_deployment import set_aside_local_deployment

    _study(tmp_path, run=1)
    shutil.rmtree(tmp_path / "data")
    launch = "gibbs__mode=live__launch=2"
    rescue(replace(_managed_owner(tmp_path.resolve()), deployment_id=launch), "gibbs")
    old_id = set_aside_local_deployment(tmp_path, "gibbs")
    assert not (tmp_path / "exports/latest").exists()
    assert (tmp_path / "exports" / old_id / "latest").exists()
    assert (tmp_path / "exports/history/2").exists()  # Not this study's.


@pytest.mark.parametrize("step", ["record_launch", "create_snapshot"])
def test_an_interrupted_rescue_loses_nothing(rescue, tmp_path, monkeypatch, step):
    from psynet import local_deployment
    from psynet.local_deployment import DatabaseOwner, protect_existing_database

    owner = DatabaseOwner(None, None, "x__mode=live__launch=1", "Older PsyNet")
    with monkeypatch.context() as patch:
        patch.setattr(local_deployment, step, Mock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            rescue(owner)
        owner = local_deployment.read_database_owner()
    if step == "record_launch":
        # The ID counts as used once a launch is recorded, so the owner comes first.
        assert owner.local_id == "rescued"
        rescue(owner)  # Repeat the command.
    else:
        _use_owner(monkeypatch, owner)
        assert protect_existing_database(tmp_path / "elsewhere") is not None


@pytest.mark.parametrize("in_use", [None, "database", "server"])
def test_the_rescue_command(tmp_path, monkeypatch, in_use):
    """It saves nothing while something else may still write to the database."""
    from contextlib import nullcontext

    from psynet import command_line

    def check(name):
        error = command_line.DatabaseInUseError("in use") if in_use == name else None
        return Mock(side_effect=error, return_value=nullcontext())

    rescue_database = Mock()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "experiment.py").write_text("")
    monkeypatch.setattr("psynet.services.ensure_local_services", Mock())
    monkeypatch.setattr(
        "psynet.data.assert_database_idle_for_replace", check("database")
    )
    for name, value in {
        "local_database_lock": lambda *_: nullcontext(),
        "_refuse_if_local_server_running": check("server"),
        "rescue_database": rescue_database,
    }.items():
        monkeypatch.setattr(command_line, name, value)
    result = CliRunner().invoke(command_line.psynet, ["rescue", "--id", "rescued"])
    if in_use:
        assert result.exit_code == 1 and "in use" in result.output
        rescue_database.assert_not_called()
    else:
        assert result.exit_code == 0, result.output
        rescue_database.assert_called_once_with(tmp_path, "rescued")


@pytest.mark.parametrize("used_by", ["snapshot", "launch in another database"])
def test_rescue_needs_an_unused_id(rescue, tmp_path, used_by):
    from psynet.local_deployment import DatabaseOwner

    if used_by == "snapshot":
        _save_snapshot(tmp_path)
    else:
        record_launch(tmp_path, "gibbs", "launch-1")
    with pytest.raises(RuntimeError, match="haven't used yet"):
        rescue(DatabaseOwner(None, None, "x__mode=live__launch=1", "Other"), "gibbs")


@pytest.mark.parametrize("moved", [True, False])
def test_rescue_refuses_a_study_that_still_has_its_directory(rescue, tmp_path, moved):
    study = tmp_path if moved else tmp_path / "study"
    study.mkdir(exist_ok=True)
    record_launch(study, "gibbs", "launch-1")
    with pytest.raises(RuntimeError, match="--id gibbs in that directory") as error:
        rescue(_managed_owner(tmp_path / "old" if moved else study))
    assert str(study) in str(error.value)
    assert not (tmp_path / "data/snapshots/rescued").exists()


@pytest.mark.parametrize("database", ["debug", "copy", "empty", "unreadable"])
def test_rescue_refuses_data_that_needs_no_rescuing(rescue, tmp_path, database):
    from psynet.local_deployment import UNREADABLE_DATABASE_OWNER, DatabaseOwner

    owner = {
        "debug": DatabaseOwner(None, None, "x__mode=debug__launch=1", "Demo"),
        "copy": replace(_managed_owner(tmp_path / "deleted"), is_copy=True),
        "empty": None,
        "unreadable": UNREADABLE_DATABASE_OWNER,
    }[database]
    message = "nothing to rescue|no experiment|Could not read"
    with pytest.raises(RuntimeError, match=message):
        rescue(owner)
    assert not (tmp_path / "data/snapshots/rescued").exists()


@pytest.mark.parametrize("local_id", ["gibbs", "gibbs-old-2026-12-31-1432"])
def test_a_local_export_never_replaces_anything(export_local, tmp_path, local_id):
    """Not even an earlier export: it may be another run's, or someone else's."""
    folder = tmp_path / "backup"
    folder.mkdir()
    (folder / "manifest.json").write_text("{}")
    owner = _owner(tmp_path.resolve())
    result, calls = export_local(owner, "--id", local_id, "--path", str(folder))
    assert result.exit_code == 1 and "never replaces" in result.output
    calls.database.assert_not_called()
    calls.child.assert_not_called()


@pytest.mark.parametrize(
    "path", ["exports/latest", "exports/gibbs-old-2026-12-31-1432/latest", "exports"]
)
@pytest.mark.parametrize("absolute", [True, False])
def test_a_local_export_path_is_not_in_the_exports_folder(
    export_local, tmp_path, path, absolute
):
    """PsyNet keeps the runs apart there; the folder may be another run's."""
    path = str(tmp_path / path) if absolute else path
    result, calls = export_local(_owner(tmp_path.resolve()), "--path", path)
    assert result.exit_code == 2 and "leave out --path" in result.output
    calls.database.assert_not_called()


def test_a_disk_error_is_not_hidden(tmp_path, monkeypatch):
    import errno

    from psynet import local_deployment

    failing = Mock(side_effect=OSError(errno.EIO, "disk"))
    monkeypatch.setattr(local_deployment.sys, "platform", "darwin")
    monkeypatch.setattr(local_deployment.fcntl, "F_FULLFSYNC", 51, raising=False)
    monkeypatch.setattr(local_deployment.fcntl, "fcntl", failing)
    with pytest.raises(OSError, match="disk"):
        local_deployment._sync(tmp_path)
    failing.side_effect = OSError(errno.ENOTSUP, "unsupported")
    local_deployment._sync(tmp_path)


def test_a_snapshot_is_on_the_disk_before_it_counts(tmp_path, monkeypatch):
    """A reset empties the database as soon as the snapshot exists."""
    from psynet import local_deployment

    steps = []
    sync, move = local_deployment._sync, os.replace

    def record_sync(path):
        steps.append(("sync", path.name.split(".")[-1]))
        sync(path)

    def record_move(source, target):
        steps.append(("move", Path(target).name))
        move(source, target)

    monkeypatch.setattr(local_deployment, "_sync", record_sync)
    monkeypatch.setattr(local_deployment.os, "replace", record_move)
    _save_snapshot(tmp_path)
    assert steps[-5:] == [
        ("sync", "partial"),
        ("move", "000001.zip"),
        ("sync", "partial"),
        ("move", "000001.json"),
        ("sync", "gibbs"),
    ]
    steps.clear()
    local_deployment.set_aside_local_deployment(tmp_path, "gibbs")
    assert steps == [("sync", "snapshots")]
