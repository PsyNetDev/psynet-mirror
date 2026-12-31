"""Exports say "chain" where the database says "network", and old exports still load."""

import json
import zipfile

import pytest
from dallinger import db
from sqlalchemy import text

from psynet.data import SQLBase, ingest_zip, sql_base_classes
from psynet.export import load_export_table
from psynet.export.database import export_database_snapshot
from psynet.export.names import (
    CHAIN_TYPES,
    exported_column_names,
    exported_table_name,
    stored_column_names,
    stored_table_name,
)
from psynet.pytest_psynet import path_to_test_experiment
from psynet.trial.chain import Chain, ChainNode, ChainTrialMakerState
from psynet.trial.main import GenericTrialNetwork
from psynet.trial.mcmcp import MCMCPChain
from psynet.trial.static import StaticNetwork

# What exports called these before PsyNet 15.
OLD_TABLES = {"chain": "network", "asset_chain": "asset_network"}
OLD_COLUMNS = {
    "chain_id": "network_id",
    "participated_chains": "participated_networks",
    "planned_chain_ids": "planned_network_ids",
    **{
        f"async_post_grow_{status}": f"async_post_grow_network_{status}"
        for status in ("required", "requested", "complete", "failed")
    },
}


def _database():
    """Return every row of every table, by the database's own names."""
    return {
        table: sorted(
            str(dict(row))
            for row in db.session.execute(text(f'SELECT * FROM "{table}"')).mappings()
        )
        for table in sql_base_classes()
    }


def _header(path):
    return path.read_text().partition("\n")[0].split(",")


def _make_old(database_dir, old_dir):
    """Rewrite an export as an older PsyNet would have written it."""
    old_dir.mkdir()
    for path in database_dir.iterdir():
        header, _, body = path.read_text().partition("\n")
        columns = [OLD_COLUMNS.get(column, column) for column in header.split(",")]
        if path.stem == "chain":
            for old, new in CHAIN_TYPES.items():
                body = body.replace(f",{new},", f",{old},")
        name = OLD_TABLES.get(path.stem, path.stem)
        (old_dir / f"{name}.csv").write_text(",".join(columns) + "\n" + body)


def _insert(table, rows):
    db.session.execute(SQLBase.metadata.tables[table].insert(), rows)


@pytest.fixture
def export(db_session, tmp_path):
    db.init_db(drop_all=True)  # db_session is shared by the class
    chains = [Chain, MCMCPChain, StaticNetwork]
    _insert(
        "network",
        [
            {
                "id": i,
                "type": cls.__mapper__.polymorphic_identity,
                "trial_maker_id": "maker" if cls in chains else None,
                "async_post_grow_requested": True,
            }
            for i, cls in enumerate([*chains, GenericTrialNetwork], start=1)
        ],
    )
    node_type = ChainNode.__mapper__.polymorphic_identity
    _insert("node", [{"id": i, "type": node_type, "network_id": 1} for i in (1, 2)])
    _insert(
        "module_state",
        [
            {
                "id": 1,
                "type": ChainTrialMakerState.__mapper__.polymorphic_identity,
                "participated_chains": [1],
            }
        ],
    )
    db.session.commit()
    export_database_snapshot(str(tmp_path / "export"))
    return tmp_path / "export"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
class TestExport:
    def test_no_exported_name_says_network(self, export):
        database = export / "database"
        assert not (database / "network.csv").exists()
        for path in database.iterdir():
            assert not [name for name in _header(path) if "network" in name], path
        assert "chain_id" in _header(database / "node.csv")
        manifest = json.loads((export / "manifest.json").read_text())
        assert manifest["table_row_counts"]["chain"] == 4
        assert "database/chain.csv" in manifest["files"]
        assert not [name for name in manifest["table_row_counts"] if "network" in name]

    def test_chain_types_and_the_container_of_cued_trials(self, export):
        chains = load_export_table(str(export), "chain")
        assert set(chains["type"]) == {
            "psynet.trial.chain.Chain",
            "psynet.trial.mcmcp.MCMCPChain",
            "psynet.trial.static.StaticNetwork",
            "psynet.trial.main.GenericTrialNetwork",
        }
        container = chains[chains["trial_maker_id"].isna()]
        assert list(container["type"]) == ["psynet.trial.main.GenericTrialNetwork"]

    @pytest.mark.parametrize("era", ["new", "old"])
    @pytest.mark.parametrize("zipped", [True, False])
    def test_exports_reload_whatever_names_they_use(
        self, export, tmp_path, era, zipped
    ):
        before = _database()
        database = export / "database"
        if era == "old":
            _make_old(database, tmp_path / "old")
            database = tmp_path / "old"
            assert "network_id" in _header(database / "node.csv")
            assert "ChainNetwork" in (database / "network.csv").read_text()
        archive = database
        if zipped:
            archive = tmp_path / "archive.zip"
            with zipfile.ZipFile(archive, "w") as file:
                for path in database.iterdir():
                    file.write(path, f"database/{path.name}")

        db.init_db(drop_all=True)
        ingest_zip(str(archive))

        assert _database() == before
        chain = Chain.query.filter_by(type="psynet.trial.chain.Chain").one()
        assert ChainNode.query.filter_by(chain=chain).count() == 2

    def test_analysis_code_reads_old_exports_by_the_new_names(self, export, tmp_path):
        _make_old(export / "database", tmp_path / "old")
        old = str(tmp_path / "old")
        assert load_export_table(old, "node")["chain_id"].notna().all()
        assert load_export_table(old, "chain").equals(
            load_export_table(str(export), "chain")
        )
        assert load_export_table(str(export), "network").equals(
            load_export_table(str(export), "chain")
        )

    def test_unknown_columns_name_the_problem(self, export):
        path = export / "database" / "node.csv"
        header, *rows = path.read_text().splitlines()
        lines = [f"{header},branch_log", *(f"{row}," for row in rows)]
        path.write_text("\n".join(lines) + "\n")
        db.init_db(drop_all=True)
        with pytest.raises(ValueError, match="node table has no column.*branch_log"):
            ingest_zip(str(export))

    def test_one_table_in_two_files_is_refused(self, export):
        database = export / "database"
        (database / "network.csv").write_bytes((database / "chain.csv").read_bytes())
        with pytest.raises(ValueError, match="more than one CSV for the network table"):
            ingest_zip(str(export))


def test_names_give_way_to_an_experiment_that_uses_them():
    tables = ["network", "chain", "trial"]
    assert exported_table_name("network", tables) == "network"
    assert exported_table_name("chain", tables) == "chain"
    assert stored_table_name("chain", tables) == "chain"
    assert stored_table_name("network", tables) == "network"
    columns = ["id", "network_id", "chain_id"]
    names = {column: column for column in columns}
    assert exported_column_names("trial", columns) == names
    assert stored_column_names("trial", columns, columns) == names
    assert exported_column_names("my_table", ["network_id"]) == {
        "network_id": "network_id"
    }


def test_exports_would_be_the_same_if_dallinger_renamed_its_table():
    for table, column in [("network", "network_id"), ("chain", "chain_id")]:
        assert exported_table_name(table, [table]) == "chain"
        assert exported_column_names("node", [column]) == {column: "chain_id"}
        for name in ("network", "chain"):
            assert stored_table_name(name, [table]) == table
        for name in ("network_id", "chain_id"):
            assert stored_column_names("node", [name], [column]) == {name: column}
