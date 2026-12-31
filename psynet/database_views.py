"""Read-only views that let SQL queries say ``chain``, as exports do.

The database keeps Dallinger's names, ``network`` and ``network_id``. Each table
that exports rename, or that has a column they rename, gets a view with the
exported names, from :mod:`psynet.export.names`. The views are in a schema of
their own because most have the same name as their table, as ``trial`` does.
"""

from dallinger import db
from psycopg2 import sql

from .export.names import exported_column_names, exported_table_name
from .utils import get_logger

logger = get_logger()

#: PostgreSQL searches a schema with the user's name before ``public``, and a
#: deployed app's user has the app's name. App names can't have an underscore,
#: so PsyNet's own queries never find the views in place of the tables.
SCHEMA = "psynet_views"


def _read_columns(cursor):
    """Map the name of each table, then of each existing view, to its columns."""
    # information_schema would hide what this user may not read.
    cursor.execute(
        """
        SELECT c.relkind = 'v', c.relname::text,
               array_agg(a.attname::text ORDER BY a.attnum)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE a.attnum > 0 AND NOT a.attisdropped
          AND (n.nspname = current_schema() AND c.relkind IN ('r', 'p')
               OR n.nspname = %s AND c.relkind = 'v')
        GROUP BY 1, 2
        """,
        [SCHEMA],
    )
    tables, views = {}, {}
    for is_view, name, columns in cursor.fetchall():
        (views if is_view else tables)[name] = columns
    return tables, views


def _wanted_views(tables):
    """Map each view's name to its table and its ``{stored: exported}`` columns."""
    views = {}
    for table, stored in tables.items():
        name = exported_table_name(table, tables)
        columns = exported_column_names(table, stored)
        if name != table or any(old != new for old, new in columns.items()):
            views[name] = (table, columns)
    return views


def _create_view(name, table, columns):
    # A view over a plain SELECT accepts writes and passes them on to its table.
    # One with a WITH clause doesn't. NOT MATERIALIZED lets queries use indexes.
    return sql.SQL(
        "CREATE VIEW {view} AS WITH stored AS NOT MATERIALIZED "
        "(SELECT * FROM {table}) SELECT {columns} FROM stored"
    ).format(
        view=sql.Identifier(SCHEMA, name),
        table=sql.Identifier(table),
        columns=sql.SQL(", ").join(
            sql.SQL("{} AS {}").format(sql.Identifier(old), sql.Identifier(new))
            for old, new in columns.items()
        ),
    )


def create_database_views(bind=None):
    """Create the views, or replace them if the tables have changed.

    The experiment doesn't use them, so if this fails, for example because the
    database's user isn't allowed to create them, it logs a warning and carries on.
    """
    bind = db.engine if bind is None else bind
    try:
        with bind.begin() as connection:
            cursor = connection.connection.cursor()
            # Don't wait for someone who left a query of the views open.
            cursor.execute("SET LOCAL lock_timeout = '2s'")
            # Two processes can't create the schema at the same time.
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [SCHEMA])
            tables, existing = _read_columns(cursor)
            views = _wanted_views(tables)
            # Up-to-date views may belong to another user, who restored the database.
            if existing == {
                name: list(columns.values()) for name, (_, columns) in views.items()
            }:
                return
            cursor.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
            cursor.execute(f"CREATE SCHEMA {SCHEMA}")
            for name, (table, columns) in views.items():
                cursor.execute(_create_view(name, table, columns))
    except Exception as error:
        logger.warning(
            "Could not create the %s database views, which are only for your own "
            "SQL queries. The experiment runs without them. %s",
            SCHEMA,
            error,
        )
