import sys
import zipfile
from unittest.mock import Mock

import pytest

from psynet.pytest_psynet import path_to_test_experiment


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_database_snapshot_round_trip(db_session, tmp_path, monkeypatch):
    # Importing the experiment appends its directory to sys.path, which would
    # otherwise change how later tests resolve the name ``experiment``.
    monkeypatch.setattr(sys, "path", list(sys.path))

    from dallinger import db

    from psynet import data, deployment_info
    from psynet.data import ingest_zip, init_db
    from psynet.experiment import ExperimentConfig, get_experiment
    from psynet.local_deployment import export_database_snapshot

    deployment_info.init(
        redeploying_from_archive=False,
        mode="live",
        is_local_deployment=True,
        is_ssh_deployment=False,
        server=None,
        app=None,
        local_id="gibbs",
        local_experiment_path=str(tmp_path),
    )
    experiment = get_experiment()
    experiment.setup_experiment_config()
    experiment.var.local_deployment_id = "gibbs"
    experiment.var.local_experiment_path = str(tmp_path)
    experiment.var.deployment_id = "launch-1"
    db.session.commit()

    archive_path = tmp_path / "snapshot.zip"
    exported = export_database_snapshot(archive_path)
    assert exported.participant_count == 0
    assert exported.max_response_id == 0
    with zipfile.ZipFile(archive_path) as archive:
        assert "data/experiment.csv" in archive.namelist()
        assert archive.testzip() is None

    init_db(drop_all=True)
    order = []
    ingest_to_model = data.ingest_to_model

    def ingest(file, model, *args, **kwargs):
        order.append(model.__tablename__)
        return ingest_to_model(file, model, *args, **kwargs)

    monkeypatch.setattr(data, "ingest_to_model", ingest)
    ingest_zip(archive_path, engine=db.engine)
    # A restore that fails earlier must not look like a complete experiment.
    assert len(order) > 1
    assert order[-1] == "experiment"

    restored = ExperimentConfig.query.one()
    assert restored.var.local_deployment_id == "gibbs"
    assert restored.var.deployment_id == "launch-1"


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("as_directory", [False, True])
def test_prepare_refuses_an_incompatible_archive_before_the_reset(
    db_session, tmp_path, monkeypatch, as_directory
):
    monkeypatch.setattr(sys, "path", list(sys.path))

    import click
    from dallinger import db

    from psynet import command_line
    from psynet.data import archive_table_mismatches
    from psynet.experiment import get_experiment
    from psynet.local_deployment import export_database_snapshot

    experiment = get_experiment()
    experiment.setup_experiment_config()
    experiment.var.psynet_version = "14.0.2"
    db.session.commit()
    current = tmp_path / "current.zip"
    export_database_snapshot(current)
    assert archive_table_mismatches(current) == ([], "14.0.2")

    # As if made by a version with another participant column, and without
    # experiment.vars. A missing column only matters in a table that has rows.
    if as_directory:
        old = tmp_path / "export"
        (old / "database").mkdir(parents=True)
    else:
        old = tmp_path / "old.zip"
    with zipfile.ZipFile(current) as source:
        tables = {
            name.rsplit("/")[-1]: source.read(name).decode()
            for name in source.namelist()
            if name.endswith(".csv")
        }
    tables["participant.csv"] = "id,branch_log\n"
    if as_directory:
        for name, text in tables.items():
            (old / "database" / name).write_text(text)
    else:
        with zipfile.ZipFile(old, "w") as archive:
            for name, text in tables.items():
                archive.writestr(f"data/{name}", text)

    reset = []
    monkeypatch.setattr(command_line.redis_vars, "clear", lambda: reset.append("redis"))
    monkeypatch.setattr(db, "init_db", lambda **_kwargs: reset.append("database"))
    with pytest.raises(click.ClickException) as error:
        command_line._prepare_unlocked(str(old))

    assert reset == []
    assert "participant no longer has branch_log" in error.value.message
    assert "was started with PsyNet 14.0.2" in error.value.message
    assert "has not been reset" in error.value.message


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_archive_mismatches_include_missing_required_columns(
    db_session, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "path", list(sys.path))

    from psynet.data import archive_table_mismatches
    from psynet.experiment import import_local_experiment

    import_local_experiment()
    path = tmp_path / "archive.zip"

    def mismatches(csv_text):
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("data/participant.csv", csv_text)
        return archive_table_mismatches(path)[0]

    assert mismatches("id\n") == []
    (problem,) = mismatches("id\n1\n")
    assert problem.startswith("participant now needs ")
    assert "worker_id" in problem


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("as_directory", [False, True])
def test_archive_mismatches_include_tables_that_would_not_be_loaded(
    db_session, tmp_path, monkeypatch, as_directory
):
    monkeypatch.setattr(sys, "path", list(sys.path))

    from psynet.data import archive_table_mismatches
    from psynet.experiment import import_local_experiment

    import_local_experiment()

    def mismatches(csv_text):
        if as_directory:
            path = tmp_path / "database"
            path.mkdir(exist_ok=True)
            (path / "removed_table.csv").write_text(csv_text)
        else:
            path = tmp_path / "archive.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("database/removed_table.csv", csv_text)
        return archive_table_mismatches(path)[0]

    assert mismatches("id\n") == []
    assert mismatches("id\n1\n") == ["there is no longer a table called removed_table"]


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize(
    "members", [["database/node.csv", "data/node.csv"], ["../node.csv"]]
)
def test_prepare_explains_an_archive_with_an_unusable_layout(
    db_session, tmp_path, monkeypatch, members
):
    monkeypatch.setattr(sys, "path", list(sys.path))

    import click

    from psynet import command_line

    path = tmp_path / "archive.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for member in members:
            archive.writestr(member, "id\n")
    clear = Mock()
    monkeypatch.setattr(command_line.redis_vars, "clear", clear)

    with pytest.raises(click.UsageError):
        command_line._prepare_unlocked(str(path))
    clear.assert_not_called()


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("custom_root", [False, True])
def test_export_works_after_a_local_deployment_has_stopped(
    db_session, tmp_path, monkeypatch, custom_root
):
    """Stopping deletes ``.deploy``, but the answers and the assets are still there."""
    monkeypatch.setattr(sys, "path", list(sys.path))

    from dallinger import db

    from psynet import deployment_info
    from psynet.asset import FileAsset, LocalStorage
    from psynet.experiment import get_experiment
    from psynet.export.service import build_export_tree
    from psynet.participant import Participant
    from psynet.timeline import Response

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        "psynet.export.asset_cache._DEFAULT_CACHE_ROOT", tmp_path / "cache"
    )
    experiment = get_experiment()
    experiment.setup_experiment_config()
    participant = Participant(
        experiment,
        recruiter_id="generic",
        worker_id="1",
        assignment_id="1",
        hit_id="1",
        mode="live",
    )
    response = Response(participant=participant, label="colour", page_type="Page")
    response.answer = "blue"
    db.session.add_all([participant, response])

    storage = LocalStorage("~/my-assets" if custom_root else None)
    root = tmp_path / ("my-assets" if custom_root else "psynet-data/assets")
    (root / "folder").mkdir(parents=True)
    (root / "recording.wav").write_text("sound")
    (root / "folder" / "part.txt").write_text("part")
    for name, is_folder in [("recording.wav", False), ("folder", True)]:
        asset = FileAsset(local_key=name, input_path=str(root / name))
        asset.storage = storage
        asset.host_path = asset.export_path = name
        asset.is_folder = is_folder
        asset.deposited = asset.created_during_experiment = True
        db.session.add(asset)
    db.session.commit()
    db.session.expire_all()
    if deployment_info.is_available():
        deployment_info.delete()

    export = tmp_path / "export"
    build_export_tree(str(export), local=True)

    assert "blue" in (export / "database" / "response.csv").read_text()
    assert (export / "assets" / "recording.wav").read_text() == "sound"
    assert (export / "assets" / "folder" / "part.txt").read_text() == "part"


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("mode", ["debug", "live"])
def test_only_a_deployment_from_a_snapshot_is_saved_as_that_study(
    db_session, tmp_path, monkeypatch, mode
):
    """Debugging from a study's snapshot must not add debug data to the study."""
    monkeypatch.setattr(sys, "path", list(sys.path))

    from dallinger import db

    from psynet import deployment_info
    from psynet.data import ingest_zip, init_db
    from psynet.deployment_events import record_deployment_event
    from psynet.experiment import get_experiment
    from psynet.local_deployment import (
        create_snapshot,
        list_snapshots,
        protect_existing_database,
    )

    def launch(mode, local_id, deployment_id):
        deployment_info.init(
            redeploying_from_archive=False,
            mode=mode,
            is_local_deployment=True,
            is_ssh_deployment=False,
            server=None,
            app=None,
            local_id=local_id,
            local_experiment_path=str(tmp_path) if local_id else None,
        )
        deployment_info.write(deployment_id=deployment_id)
        experiment = get_experiment()
        experiment._stamp_deployment_identity()
        db.session.commit()

    record_deployment_event(tmp_path, "deploy.requested", "gibbs")
    get_experiment().setup_experiment_config()
    launch("live", "gibbs", "gibbs__mode=live__launch=1")
    study = create_snapshot(tmp_path, "gibbs", "shutdown", "gibbs__mode=live__launch=1")

    init_db(drop_all=True)
    ingest_zip(study.path, engine=db.engine)
    launch(mode, "gibbs" if mode == "live" else None, f"gibbs__mode={mode}__launch=2")
    protect_existing_database(tmp_path)

    saved = [s.deployment_id for s in list_snapshots(tmp_path, "gibbs")]
    if mode == "debug":
        assert saved == ["gibbs__mode=live__launch=1"]
    else:
        assert saved == ["gibbs__mode=live__launch=1", "gibbs__mode=live__launch=2"]


@pytest.mark.parametrize("local", [True, False])
def test_export_on_a_server_uses_the_server_root(monkeypatch, local):
    """The dashboard export passes ``local=True`` on a server, too."""
    from types import SimpleNamespace

    from psynet import deployment_info
    from psynet.asset import LocalStorage

    copy = Mock()
    monkeypatch.setattr("psynet.asset.shutil.copyfile", copy)
    monkeypatch.setattr(LocalStorage, "on_deployed_server", lambda _self: True)
    monkeypatch.setattr(deployment_info, "read", lambda key: key == "is_ssh_deployment")
    asset = SimpleNamespace(host_path="a.wav", is_folder=False)

    LocalStorage().export(asset, "out.wav", local=local)

    copy.assert_called_once_with("/psynet-data/assets/a.wav", "out.wav")


@pytest.mark.parametrize("ssh", [True, False])
def test_local_storage_root_still_needs_the_deployment_info(monkeypatch, ssh):
    """Guessing could read or write the wrong folder on a server."""
    from psynet import deployment_info
    from psynet.asset import LocalStorage

    monkeypatch.setattr(deployment_info, "read", lambda _key: ssh)
    assert (LocalStorage().root == "/psynet-data/assets") is ssh

    def missing(_key):
        raise FileNotFoundError

    monkeypatch.setattr(deployment_info, "read", missing)
    with pytest.raises(FileNotFoundError):
        LocalStorage().root


def test_other_database_sessions_counts_only_other_connections_to_this_database():
    import psycopg2
    from dallinger import db

    from psynet.local_deployment import other_database_sessions

    with db.engine.connect():
        pass  # leaves a connection open in this process's pool
    assert other_database_sessions() == 0

    connection = psycopg2.connect(db.db_url)
    try:
        assert other_database_sessions() == 1
    finally:
        connection.close()


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_commands_keep_a_study_in_the_local_database(db_session, tmp_path, monkeypatch):
    """``load`` and ``estimate`` can empty the database; ``load`` saves it first."""
    monkeypatch.setattr(sys, "path", list(sys.path))

    from click.testing import CliRunner
    from dallinger import db
    from sqlalchemy.exc import ProgrammingError

    from psynet import command_line, deployment_info
    from psynet.data import ingest_zip, init_db
    from psynet.experiment import ExperimentConfig, get_experiment
    from psynet.local_deployment import (
        create_snapshot,
        database_belongs_to,
        list_snapshots,
        protect_existing_database,
        read_database_owner,
        record_launch,
    )

    def label():
        db.session.rollback()
        return ExperimentConfig.query.one().var.label

    deployment_info.init(
        redeploying_from_archive=False,
        mode="live",
        is_local_deployment=True,
        is_ssh_deployment=False,
        server=None,
        app=None,
        local_id="gibbs",
        local_experiment_path=str(tmp_path),
    )
    launch = "x__mode=live__launch=1"
    experiment = get_experiment()
    experiment.setup_experiment_config()
    experiment.var.local_deployment_id = "gibbs"
    experiment.var.local_experiment_path = str(tmp_path)
    experiment.var.deployment_id = launch
    experiment.var.label = "first"
    db.session.commit()
    record_launch(tmp_path, "gibbs", launch)
    first = create_snapshot(tmp_path, "gibbs", "periodic", launch)
    experiment.var.label = "second"
    db.session.commit()

    result = CliRunner().invoke(command_line.load, ["typo.zip"])
    assert result.exit_code == 1 and "has not been changed" in result.output
    assert label() == "second"

    broken = Mock(side_effect=ProgrammingError("", {}, None))
    monkeypatch.setattr(command_line, "_estimate", broken)
    result = CliRunner().invoke(command_line.estimate)
    assert isinstance(result.exception, ProgrammingError)
    assert label() == "second"
    db.session.commit()

    result = CliRunner().invoke(command_line.load, [str(first.path)])
    assert result.exit_code == 0, result.output
    assert label() == "first"
    db.session.commit()
    assert len(list_snapshots(tmp_path, "gibbs")) == 2
    # It is a copy. Saving it would make old data the latest snapshot.
    owner = read_database_owner()
    assert owner.is_copy and not database_belongs_to(owner, tmp_path, "gibbs")
    monkeypatch.setattr(command_line, "kill_psynet_worker_processes", lambda: True)
    command_line._save_stopped_local_deployment(tmp_path, "gibbs", None, {})
    assert protect_existing_database(tmp_path) is None
    assert len(list_snapshots(tmp_path, "gibbs")) == 2

    # The mark goes when the next launch resets the database.
    db.session.commit()
    init_db(drop_all=True)
    ingest_zip(first.path)
    assert database_belongs_to(read_database_owner(), tmp_path, "gibbs")


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("requested_id", ["gibbs", "another-study"])
def test_data_that_was_continued_elsewhere_is_not_saved_again(
    db_session, tmp_path, monkeypatch, requested_id
):
    monkeypatch.setattr(sys, "path", list(sys.path))

    from dallinger import db

    from psynet import command_line
    from psynet.experiment import ExperimentStatus, get_experiment
    from psynet.local_deployment import (
        create_snapshot,
        list_snapshots,
        protect_existing_database,
        record_launch,
    )

    launch = "x__mode=live__launch=1"
    experiment = get_experiment()
    experiment.setup_experiment_config()
    experiment.var.local_deployment_id = "gibbs"
    experiment.var.local_experiment_path = str(tmp_path)
    experiment.var.deployment_id = launch
    db.session.commit()
    record_launch(tmp_path, "gibbs", launch)
    create_snapshot(tmp_path, "gibbs", "shutdown", launch)
    db.session.add(ExperimentStatus())  # Monitoring isn't the study's data.
    db.session.commit()
    create_snapshot(
        tmp_path,
        "gibbs",
        "shutdown",
        "launch 2",
        exporter=lambda path: zipfile.ZipFile(path, "w").writestr("data/a.csv", "1"),
    )

    monkeypatch.setattr(command_line, "kill_psynet_worker_processes", lambda: True)
    protect_existing_database(tmp_path)
    command_line._save_stopped_local_deployment(tmp_path, requested_id, None, {})
    assert len(list_snapshots(tmp_path, "gibbs")) == 2


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("interrupted", [True, False])
def test_an_interrupted_launch_from_a_snapshot_is_not_the_study(
    db_session, tmp_path, monkeypatch, interrupted
):
    """Until the launch has its own identity, the database has the snapshot's."""
    monkeypatch.setattr(sys, "path", list(sys.path))

    from dallinger import db

    from psynet import experiment as module
    from psynet.data import init_db
    from psynet.experiment import get_experiment
    from psynet.local_deployment import (
        create_snapshot,
        database_belongs_to,
        protect_existing_database,
        read_database_owner,
        record_launch,
    )

    def set_identity(launch):
        experiment = get_experiment()
        experiment.var.local_deployment_id = "gibbs"
        experiment.var.local_experiment_path = str(tmp_path)
        experiment.var.deployment_id = launch
        record_launch(tmp_path, "gibbs", launch)

    get_experiment().setup_experiment_config()
    set_identity("x__mode=live__launch=1")
    db.session.commit()
    snapshot = create_snapshot(tmp_path, "gibbs", "shutdown", "x__mode=live__launch=1")
    db.session.commit()
    init_db(drop_all=True)

    class Stop(Exception):
        pass

    def stamp(_self):
        if interrupted:
            raise Stop
        set_identity("x__mode=live__launch=2")

    monkeypatch.setattr(module, "database_template_path", str(snapshot.path))
    monkeypatch.setattr(module.redis_vars, "get", lambda *_: False)
    monkeypatch.setattr(module.redis_vars, "set", Mock())
    monkeypatch.setattr(module.Experiment, "_stamp_deployment_identity", stamp)
    monkeypatch.setattr(module.Experiment, "_nodes_on_deploy", Mock(side_effect=Stop))
    experiment = object.__new__(module.Experiment)
    with pytest.raises(Stop):
        module.Experiment.on_every_launch(experiment)
    db.session.rollback()

    owner = read_database_owner()
    assert owner.is_copy is interrupted
    assert database_belongs_to(owner, tmp_path, "gibbs") is not interrupted
    db.session.commit()
    assert (protect_existing_database(tmp_path) is None) is interrupted


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_rescued_data_is_protected_like_any_study(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))

    from dallinger import db

    from psynet.data import mark_database_as_copy
    from psynet.experiment import get_experiment
    from psynet.local_deployment import (
        list_snapshots,
        protect_existing_database,
        read_database_owner,
        rescue_database,
    )

    experiment = get_experiment()
    experiment.setup_experiment_config()
    experiment.var.deployment_id = "x__mode=live__launch=1"
    db.session.commit()
    # A variable can be of a class in the experiment's code, which isn't loaded.
    with db.engine.begin() as connection:
        connection.execute(
            "UPDATE experiment SET vars = replace(vars, '{', "
            """'{"mine": {"py/object": "dallinger_experiment.experiment.Mine"}, ')"""
            " WHERE vars LIKE '{%%'"
        )
    with pytest.raises(RuntimeError, match="psynet rescue"):
        protect_existing_database(tmp_path)

    rescue_database(tmp_path, "rescued")
    assert len(list_snapshots(tmp_path, "rescued")) == 1
    with db.engine.begin() as connection:
        (variables,) = connection.execute("SELECT vars FROM experiment").first()
        assert "dallinger_experiment.experiment.Mine" in variables

    elsewhere = tmp_path / "elsewhere"
    assert protect_existing_database(elsewhere) is None  # Saved already.
    with db.engine.begin() as connection:
        connection.execute("UPDATE experiment SET property1 = 'written later'")
    assert protect_existing_database(elsewhere).sequence == 2

    # Repeating a launch must not turn collected data into a copy.
    with pytest.raises(RuntimeError, match="already holds an experiment"):
        mark_database_as_copy()
    assert not read_database_owner().is_copy
