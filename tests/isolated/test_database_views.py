"""SQL queries can say "chain", through read-only views that match the exports."""

import csv
from concurrent.futures import ThreadPoolExecutor

import pytest
from dallinger import db
from psycopg2.errors import ObjectNotInPrerequisiteState
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, inspect, text
from sqlalchemy.exc import OperationalError

from psynet.data import SQLBase, ingest_zip
from psynet.database_views import SCHEMA, create_database_views
from psynet.export.database import export_database_snapshot
from psynet.pytest_psynet import path_to_test_experiment
from psynet.trial.chain import Chain, ChainNode
from psynet.trial.main import CuedTrialContainer

pytestmark = [
    pytest.mark.parametrize(
        "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
    ),
    pytest.mark.usefixtures("in_experiment_directory"),
]


def _views(engine=None):
    inspector = inspect(engine or db.engine)
    return {
        name: [column["name"] for column in inspector.get_columns(name, schema=SCHEMA)]
        for name in inspector.get_view_names(schema=SCHEMA)
    }


def _query(query):
    return [tuple(row) for row in db.session.execute(text(query))]


@pytest.fixture
def rows(db_session):
    db.init_db(drop_all=True)  # db_session is shared by the module
    for i, cls in enumerate([Chain, CuedTrialContainer], start=1):
        db.session.execute(
            SQLBase.metadata.tables["network"].insert(),
            [{"id": i, "type": cls.__mapper__.polymorphic_identity}],
        )
    db.session.execute(
        SQLBase.metadata.tables["node"].insert(),
        [
            {
                "id": i,
                "type": ChainNode.__mapper__.polymorphic_identity,
                "network_id": n,
            }
            for i, n in [(1, 1), (2, 1), (3, 2)]
        ],
    )
    db.session.commit()


def test_views_have_the_names_and_rows_of_the_exported_files(rows, tmp_path):
    assert _query(
        f"SELECT chain.id, count(*) FROM {SCHEMA}.chain "
        f"JOIN {SCHEMA}.node ON node.chain_id = chain.id GROUP BY chain.id ORDER BY 1"
    ) == [(1, 2), (2, 1)]

    export_database_snapshot(str(tmp_path / "export"))
    exported = {}
    for path in (tmp_path / "export" / "database").iterdir():
        with path.open(newline="") as file:
            exported[path.stem] = list(csv.reader(file))
    views = _views()
    for name in ("chain", "node"):
        assert views[name] == exported[name][0]
        ids = [row[exported[name][0].index("id")] for row in exported[name][1:]]
        assert _query(f"SELECT id FROM {SCHEMA}.{name} ORDER BY id") == [
            (int(i),) for i in sorted(ids)
        ]
    # The exporter copies tables only, so no file is written twice.
    assert set(exported) == {"chain", "node"}


def test_only_tables_that_say_network_have_views(rows):
    views = _views()
    assert set(views) == {
        "chain",
        "info",
        "node",
        "transformation",
        "transmission",
        "trial",
        "vector",
    }
    assert not [c for columns in views.values() for c in columns if "network" in c]


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO {}.chain (id) VALUES (9)",
        "UPDATE {}.chain SET failed = true",
        "DELETE FROM {}.node",
        # No row matches, but it must still say that it can't write.
        "UPDATE {}.chain SET failed = true WHERE id = 999",
    ],
)
def test_views_are_read_only(rows, statement):
    with pytest.raises(OperationalError, match="cannot .* view") as error:
        db.session.execute(text(statement.format(SCHEMA)))
    assert isinstance(error.value.orig, ObjectNotInPrerequisiteState)
    db.session.rollback()


def test_queries_of_views_use_indexes(rows):
    db.session.execute(text("SET LOCAL enable_seqscan = off"))
    (plan,) = zip(*_query(f"EXPLAIN SELECT * FROM {SCHEMA}.node WHERE chain_id = 1"))
    assert "Index Cond: (network_id = 1)" in "\n".join(plan)
    db.session.rollback()


def test_views_survive_launch_reset_and_load(rows, tmp_path):
    views = _views()
    export_database_snapshot(str(tmp_path / "export"))
    db.init_db(drop_all=False)  # what /launch does
    assert _views() == views
    db.init_db(drop_all=True)
    assert _views() == views
    ingest_zip(str(tmp_path / "export"))
    assert _query(f"SELECT count(*) FROM {SCHEMA}.chain") == [(2,)]


def test_views_follow_the_columns_and_tables_of_the_experiment(rows):
    db.session.execute(text("ALTER TABLE node ADD COLUMN colour text"))
    db.session.commit()
    create_database_views()
    assert _views()["node"][-1] == "colour"

    # The experiment's own table and column keep their names, as in exports.
    own = Table("chain", MetaData(), Column("id", Integer, primary_key=True))
    own.create(db.engine)
    db.session.execute(text("ALTER TABLE trial ADD COLUMN chain_id integer"))
    db.session.commit()
    create_database_views()
    views = _views()
    assert not {"chain", "network", "trial"} & set(views)
    assert "chain_id" in views["node"]

    db.init_db(drop_all=True)
    assert "chain" not in inspect(db.engine).get_table_names()
    assert "chain" in _views()


def _add_column(name):
    db.session.execute(text(f'ALTER TABLE node ADD COLUMN "{name}" text'))
    db.session.commit()


def test_launch_creates_views_when_the_tables_have_none(rows):
    # On a server, Dallinger creates the tables before it loads PsyNet.
    views = _views()
    db.session.execute(text(f"DROP SCHEMA {SCHEMA} CASCADE"))
    db.session.commit()
    db.init_db(drop_all=False)
    assert _views() == views


def test_processes_can_create_the_views_at_the_same_time(rows, caplog):
    views = _views()
    for _ in range(5):
        db.session.execute(text(f"DROP SCHEMA {SCHEMA} CASCADE"))
        db.session.commit()
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: create_database_views(), range(4)))
        assert _views() == views
    assert not caplog.records


def test_column_names_can_have_special_characters(rows, caplog):
    _add_column("50% a%s")
    create_database_views()
    assert _views()["node"][-1] == "50% a%s"
    assert not caplog.records


def test_an_experiment_starts_if_the_views_cannot_be_replaced(rows, caplog):
    views = _views()
    _add_column("colour")
    with db.engine.connect() as someone, someone.begin():
        someone.execute(text(f"SELECT * FROM {SCHEMA}.chain"))
        create_database_views()
        assert "The experiment runs without them" in caplog.text
        assert "lock timeout" in caplog.text
    assert _views() == views


def test_an_experiment_starts_if_its_user_cannot_create_the_views(rows):
    # A read-only connection refuses, as the server does without permission.
    engine = create_engine(
        db.engine.url,
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    db.session.execute(text(f"DROP SCHEMA {SCHEMA} CASCADE"))
    db.session.commit()
    create_database_views(engine)
    assert _views() == {}
    engine.dispose()
