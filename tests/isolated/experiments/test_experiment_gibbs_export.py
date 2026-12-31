import csv
import json
import os
import tempfile
import time
from collections import Counter
from pathlib import Path

import dallinger
import pandas
import pytest
from click import Context

from psynet.bot import BotDriver
from psynet.command_line import export__local, populate_db_from_zip_file
from psynet.export import load_export_table, unpack_json_column
from psynet.export.database import _UNEXPORTED_TABLES
from psynet.participant import Participant
from psynet.pytest_psynet import (
    path_to_test_experiment,
    stop_debug_experiment_process,
)
from psynet.timeline import Response
from psynet.trial.main import Trial


@pytest.fixture(scope="session")
def data_root_dir():
    with tempfile.TemporaryDirectory() as tempdir:
        yield tempdir


@pytest.fixture
def basic_data_dir(data_root_dir):
    return os.path.join(data_root_dir, "basic_data")


@pytest.fixture
def database_dir(data_root_dir):
    return os.path.join(data_root_dir, "database")


def _exported_text(value):
    """Normalize COPY/JSON quoting so feedback strings compare as plain text."""
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return value
    return parsed if isinstance(parsed, str) else value


def _feedback_answers(frame):
    return [_exported_text(value) for value in frame.answer]


@pytest.fixture
def coin_class(experiment_module):
    return experiment_module.Coin


def _build_canonical_gibbs_export(data_root_dir):
    """Populate the Gibbs demo and write the canonical export tree."""
    time.sleep(1)
    for _ in range(6):
        BotDriver().take_experiment()
    Context(export__local).invoke(
        export__local,
        path=data_root_dir,
        assets="none",
    )


def _write_canonical_export_then_stop(data_root_dir, debug_process):
    """Write the export, then stop the debug server before any later drop_all."""
    _build_canonical_gibbs_export(data_root_dir)
    stop_debug_experiment_process(debug_process)


@pytest.fixture(scope="class")
def canonical_gibbs_export(data_root_dir, launched_experiment, debug_server_process):
    """Build the export zip, then stop gunicorn before later tests touch the DB.

    ``populate_db_from_zip_file`` refuses to drop tables while gunicorn
    workers still hold the database, so this fixture stops that server
    after the zip is written.
    """
    _write_canonical_export_then_stop(data_root_dir, debug_server_process)
    return data_root_dir


def test_write_canonical_export_stops_debug_process_before_returning(monkeypatch):
    """The export fixture must stop the clock before a later drop_all can run."""
    calls = []

    monkeypatch.setattr(
        f"{__name__}._build_canonical_gibbs_export",
        lambda data_root_dir: calls.append(("build", data_root_dir)),
    )
    monkeypatch.setattr(
        f"{__name__}.stop_debug_experiment_process",
        lambda process: calls.append(("stop", process)),
    )
    process = object()
    _write_canonical_export_then_stop("/tmp/gibbs-export", process)
    assert calls == [("build", "/tmp/gibbs-export"), ("stop", process)]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("gibbs")], indirect=True
)
@pytest.mark.usefixtures("launched_experiment", "canonical_gibbs_export")
class TestExpWithExport:
    def test_participants_file(self, database_dir):
        participants = load_export_table(database_dir, "participant")
        assert participants.shape[0] == 6
        # Physical COPY exports use SQLAlchemy polymorphic identity strings.
        assert (participants["type"] == "psynet.bot.Bot").all()

    def test_chains_and_trials_files(self, database_dir):
        chains = load_export_table(database_dir, "chain")
        trials = load_export_table(database_dir, "trial")
        nodes = load_export_table(database_dir, "node")

        assert chains.shape[0] == 8
        assert not chains.failed.any()

        chain_node_counts = Counter(nodes.chain_id)
        for chain_id in chains.id:
            assert chain_node_counts[chain_id] > 0

        assert trials.shape[0] > 0

        try:
            unpacked = unpack_json_column(trials, "definition")
            assert "active_index" in unpacked.columns
            assert "initial_index" in unpacked.columns
            assert "reverse_scale" in unpacked.columns
            assert "vector" in unpacked.columns
        except Exception as exc:
            raise ValueError(
                f"Could not unpack trial definitions from export: {exc}"
            ) from exc

    def test_coins_file(self, database_dir):
        coins = load_export_table(database_dir, "coin")
        assert coins.shape[0] == 6

    def test_basic_data_export(self, basic_data_dir):
        assert os.path.isdir(basic_data_dir)
        assert sorted(os.listdir(basic_data_dir)) == ["participant.csv", "trial.csv"]
        participants = pandas.read_csv(os.path.join(basic_data_dir, "participant.csv"))
        trials = pandas.read_csv(os.path.join(basic_data_dir, "trial.csv"))
        assert not participants.empty
        assert not trials.empty
        assert {"id", "status", "bonus"}.issubset(participants.columns)
        assert participants["id"].is_unique
        assert (participants["id"] > 0).all()
        assert not participants["status"].isna().any()
        assert "bonus" in participants.columns
        assert {"id", "participant_id", "target", "answer"}.issubset(trials.columns)
        assert not trials["target"].isna().any()
        assert set(trials["target"]).issubset({"tree", "rock", "carrot", "banana"})
        assert set(trials["participant_id"]).issubset(set(participants["id"]))
        assert not trials["answer"].isna().all()

    def test_experiment_feedback(self, database_dir):
        df = load_export_table(database_dir, "response")

        df_ = df.query("question == 'liked_experiment'").sort_values("participant_id")
        assert df_.shape[0] == 6
        assert list(df_.participant_id) == [1, 2, 3, 4, 5, 6]
        assert (
            _feedback_answers(df_)
            == ["I'm a bot so I don't really have feelings..."] * 6
        )

        df_ = df.query("question == 'find_experiment_difficult'").sort_values(
            "participant_id"
        )
        assert df_.shape[0] == 6
        assert list(df_.participant_id) == [1, 2, 3, 4, 5, 6]
        assert _feedback_answers(df_) == ["I'm a bot so I found it pretty easy..."] * 6

        df_ = df.query("question == 'encountered_technical_problems'").sort_values(
            "participant_id"
        )
        assert df_.shape[0] == 6
        assert list(df_.participant_id) == [1, 2, 3, 4, 5, 6]
        assert _feedback_answers(df_) == ["No technical problems."] * 6

    def test_database_snapshot_members(self, database_dir):
        exported_csv_files = sorted(
            name for name in os.listdir(database_dir) if name.endswith(".csv")
        )
        assert exported_csv_files
        for name in exported_csv_files:
            path = os.path.join(database_dir, name)
            with open(path, newline="") as handle:
                reader = csv.reader(handle)
                next(reader, None)
                assert sum(1 for _ in reader) > 0, f"{name} should not be empty"

        manifest = json.loads(
            Path(database_dir).parent.joinpath("manifest.json").read_text()
        )
        exported_names = {"network": "chain", "asset_network": "asset_chain"}
        db_tables = sorted(
            exported_names.get(table, table)
            for table in set(dallinger.db.Base.metadata.tables) - _UNEXPORTED_TABLES
        )
        assert sorted(manifest["table_row_counts"]) == db_tables
        for table, count in manifest["table_row_counts"].items():
            csv_name = f"{table}.csv"
            if count == 0:
                assert csv_name not in exported_csv_files
            else:
                assert csv_name in exported_csv_files

    def test_populate_db_from_canonical_export_archive(
        self, database_dir, coin_class, tmp_path, debug_server_process
    ):
        """Reload a canonical export zip whose empty table CSVs have been omitted."""
        from psynet.chatroom import ChatMessage
        from psynet.command_line import _install_archive_template

        assert (Path(database_dir) / "participant.csv").exists()
        assert not (Path(database_dir) / "chat_message.csv").exists()
        assert not debug_server_process.isalive()

        archive = tmp_path / "export.zip"
        _install_archive_template(database_dir, str(archive))
        populate_db_from_zip_file(str(archive))

        trials = Trial.query.all()
        assert len(trials) > 15
        assert all(t.participant_id in [1, 2, 3, 4, 5, 6] for t in trials)

        participants = Participant.query.all()
        assert len(participants) == 6
        assert sorted([p.id for p in participants]) == [1, 2, 3, 4, 5, 6]

        responses = Response.query.all()
        assert len(responses) > 15
        assert all(r.participant_id in [1, 2, 3, 4, 5, 6] for r in responses)

        coins = coin_class.query.all()
        assert len(coins) == 6
        assert all(c.participant_id in [1, 2, 3, 4, 5, 6] for c in coins)

        assert ChatMessage.query.count() == 0
