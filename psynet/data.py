import contextlib
import csv
import io
import os
import shutil
import tempfile
import time
from contextvars import ContextVar
from typing import List, Optional
from zipfile import ZipFile

import dallinger.data
import dallinger.models
import sqlalchemy
from dallinger import db
from dallinger.command_line.docker_ssh import CONFIGURED_HOSTS
from dallinger.data import fix_autoincrement
from dallinger.db import Base as SQLBase  # noqa
from dallinger.experiment_server import dashboard
from dallinger.models import (  # noqa
    Info,  # noqa
    Network,  # noqa
    Node,  # noqa
    Notification,  # noqa
    Question,  # noqa
    RealtimeEvent,
    RealtimeSession,
    Recruitment,  # noqa
    SharedMixin,
    Transformation,  # noqa
    Transmission,  # noqa
    Vector,  # noqa
    timenow,
)
from dallinger.postgres_copy import copy_from as postgres_copy_from
from dallinger.utils import classproperty
from jsonpickle.util import importable_name
from sqlalchemy import Column, String
from sqlalchemy.ext.declarative import declared_attr
from sqlalchemy.orm import ColumnProperty, deferred
from sqlalchemy.orm.session import close_all_sessions
from sqlalchemy.schema import (
    DropConstraint,
    DropTable,
    ForeignKeyConstraint,
    MetaData,
    Table,
)

from . import field
from .db import blocking_psycopg
from .field import PythonDict, is_basic_type
from .utils import get_logger, organize_by_key

logger = get_logger()


def get_db_tables():
    """
    Lists the tables in the database.

    Returns
    -------

    A dictionary where the keys identify the tables and the values are the table objects themselves.
    """
    return db.Base.metadata.tables


def get_primary_key_values(instance):
    """
    Return primary key values for an ORM instance.
    """
    primary_key_cols = [
        column.name for column in instance.__class__.__table__.primary_key.columns
    ]
    return {key: getattr(instance, key) for key in primary_key_cols}


def _get_superclasses_by_table():
    """
    Returns
    -------

    A dictionary where the keys enumerate the different tables in the database
    and the values correspond to the superclasses for each of those tables.
    """

    mappers = list(db.Base.registry.mappers)
    mapped_classes = [m.class_ for m in mappers]

    mapped_classes_by_table = organize_by_key(mapped_classes, lambda x: x.__tablename__)
    superclasses_by_table = {
        cls: _get_superclass(class_list)
        for cls, class_list in mapped_classes_by_table.items()
    }
    return superclasses_by_table


def _get_superclass(class_list):
    """
    Given a list of classes, returns the class in that list that is a superclass of
    all other classes in that list. Assumes that exactly one such class exists
    in that list; if this is not true, an AssertionError is raised.

    Parameters
    ----------
    classes :
        List of classes to check.

    Returns
    -------

    A single superclass.
    """
    superclasses = [cls for cls in class_list if _is_global_superclass(cls, class_list)]
    assert len(superclasses) == 1
    cls = superclasses[0]
    cls = _get_preferred_superclass_version(cls)
    return cls


def _is_global_superclass(x, class_list):
    """
    Parameters
    ----------

    x :
        Class to test

    class_list :
        List of classes to test against

    Returns
    -------

    ``True`` if ``x`` is a superclass of all elements of ``class_list``, ``False`` otherwise.
    """
    return all([issubclass(cls, x) for cls in class_list])


def _get_preferred_superclass_version(cls):
    """
    Given an SQLAlchemy superclass for SQLAlchemy-mapped objects (e.g. ``_Response``),
    looks to see if there is a preferred version of this superclass (e.g. ``Response``)
    that still covers all instances in the database.

    Parameters
    ----------
    cls :
        Class to simplify

    Returns
    -------

    A simplified class if one was found, otherwise the original class.
    """
    import psynet.timeline

    preferred_superclasses = {
        psynet.bot.Bot: psynet.participant.Participant,
        psynet.timeline._Response: psynet.timeline.Response,
    }

    proposed_cls = preferred_superclasses.get(cls)
    if proposed_cls:
        proposed_cls = preferred_superclasses[cls]
        n_original_cls_instances = cls.query.count()
        n_proposed_cls_instances = proposed_cls.query.count()
        proposed_cls_has_equal_coverage = (
            n_original_cls_instances == n_proposed_cls_instances
        )
        if proposed_cls_has_equal_coverage:
            return proposed_cls
    return cls


def copy_db_table_to_csv(tablename, path):
    with tempfile.TemporaryDirectory() as tempdir:
        with blocking_psycopg():
            dallinger.data.copy_db_to_csv(db.db_url, tempdir)
        temp_filename = f"{tablename}.csv"
        shutil.copyfile(os.path.join(tempdir, temp_filename), path)


class InvalidDefinitionError(ValueError):
    """
    InvalidDefinitionError class
    """

    pass


checked_classes = set()


# Key under which ``Column.info`` remembers the class that declared the column.
_DECLARED_BY = "psynet_declared_by"


def _class_identity(cls) -> tuple[str, str]:
    """Return the identity that survives re-executing the defining module."""

    return (cls.__module__, cls.__qualname__)


def _reuse_inherited_columns(cls):
    """Reuse an inherited table's column when a subclass redeclares its name.

    PsyNet and Dallinger models use single-table inheritance, so, for
    example, every ``Trial`` subclass contributes its columns to the shared
    ``trial`` table.
    A plain ``Column`` in a subclass body therefore fails as soon as that name
    is already on the table. This happens for sibling classes, and also when
    PsyNet executes the same ``experiment.py`` more than once in one process,
    for example once from the experiment directory and once from the debug
    staging copy. Substituting the existing column keeps such declarations
    idempotent, so experiment authors can write ordinary SQLAlchemy.

    Redeclaring a column from the same class is always safe, so PsyNet records
    which class first declared each column and reuses it without comparing
    anything. Two different classes must agree on the column's definition.

    Parameters
    ----------
    cls
        The subclass being created, before SQLAlchemy maps it.

    Raises
    ------
    InvalidDefinitionError
        If a different class redeclares the column with a different type,
        length, nullability, schema or value-generation behavior.
    """
    if cls.__dict__.get("__abstract__"):
        return
    # A subclass with its own table starts from an empty column collection,
    # so nothing can be inherited and ``cls.__table__`` is not yet defined.
    if "__tablename__" in cls.__dict__ or "__table__" in cls.__dict__:
        return

    table = getattr(cls, "__table__", None)
    if table is None:
        return

    identity = _class_identity(cls)
    for attribute, value in list(cls.__dict__.items()):
        column = _declared_column(value)
        if column is None:
            continue
        existing = table.c.get(column.name or attribute)
        if existing is None or existing is column:
            column.info.setdefault(_DECLARED_BY, identity)
            continue
        if existing.info.get(_DECLARED_BY) != identity:
            conflict = _inherited_column_conflict(existing, column)
            if conflict is not None:
                raise InvalidDefinitionError(
                    f"Column '{attribute}' on class {cls.__name__} {conflict} "
                    f"'{table.name}.{existing.name}'. Classes that share the "
                    f"'{table.name}' table must agree on each column's "
                    "definition; rename one of them."
                )
        setattr(
            cls,
            attribute,
            deferred(existing) if isinstance(value, ColumnProperty) else existing,
        )


def _inherited_column_conflict(existing, column) -> str | None:
    """Return a conflict description if two shared-table columns disagree."""

    if _column_type_signature(existing.type) != _column_type_signature(column.type):
        existing_length = getattr(existing.type, "length", None)
        new_length = getattr(column.type, "length", None)
        if type(existing.type) is type(column.type) and existing_length != new_length:
            return (
                f"is declared with length {new_length}, but already exists with "
                f"length {existing_length} on"
            )
        return (
            f"is declared as {type(column.type).__name__}, but already exists as "
            f"{type(existing.type).__name__} on"
        )
    for flag in ("primary_key", "unique", "index", "nullable"):
        if bool(getattr(existing, flag, False)) != bool(getattr(column, flag, False)):
            return f"disagrees on {flag} with the existing column"
    if _column_foreign_key_specs(existing) != _column_foreign_key_specs(column):
        return "disagrees on foreign-key targets with the existing column"
    for option in ("default", "server_default", "onupdate", "server_onupdate"):
        conflict = _value_generation_conflict(
            option,
            getattr(existing, option, None),
            getattr(column, option, None),
        )
        if conflict is not None:
            return conflict
    if _column_constraint_specs(existing) != _column_constraint_specs(column):
        return "disagrees on constraints with the existing column"
    for option in ("autoincrement", "system", "comment"):
        if getattr(existing, option, None) != getattr(column, option, None):
            return f"disagrees on {option} with the existing column"
    return None


def _value_generation_conflict(option, existing, declared) -> str | None:
    """Return a conflict description if two columns generate values differently."""

    if existing is None and declared is None:
        return None
    if existing is None or declared is None:
        return f"disagrees on {option} with the existing column"
    existing_signature = _default_signature(existing)
    declared_signature = _default_signature(declared)
    if existing_signature is None or declared_signature is None:
        return f"declares a {option} that cannot be compared with the one already on"
    if existing_signature != declared_signature:
        return f"disagrees on {option} with the existing column"
    return None


def _default_signature(default):
    """Return a comparison signature for a column default.

    Returns ``None`` when the default cannot be compared across two class
    definitions, which is the case for Python callables and for server-side
    generators such as sequences. Two such defaults always count as
    conflicting, so the author is asked to declare the shared column once
    rather than PsyNet guessing that two functions behave the same way.
    """

    value = getattr(default, "arg", None)
    if value is None or callable(value):
        value = getattr(default, "sqltext", None)
    if value is None or callable(value):
        return None
    if isinstance(value, sqlalchemy.sql.ClauseElement):
        return (type(value), str(value))
    return (type(value), repr(value))


def _column_type_signature(type_):
    """Return the structural cache key for a SQLAlchemy column type."""

    cache_key = getattr(type_, "_static_cache_key", None)
    return (type(type_), cache_key if cache_key is not None else repr(type_))


def _column_foreign_key_specs(column) -> frozenset[tuple]:
    """Return comparable foreign-key definitions for a column.

    Compares where the key points and what it does on change. Rarer DDL
    options are left out: the column already on the table keeps its own
    definition either way, as single-table inheritance requires.
    """

    return frozenset(
        (
            str(
                getattr(foreign_key, "target_fullname", None)
                or getattr(foreign_key, "_colspec", None)
            ),
            foreign_key.onupdate,
            foreign_key.ondelete,
        )
        for foreign_key in getattr(column, "foreign_keys", ()) or ()
    )


def _column_constraint_specs(column) -> frozenset[tuple]:
    """Return comparable non-foreign-key column constraints."""

    return frozenset(
        (type(constraint), str(getattr(constraint, "sqltext", "")))
        for constraint in column.constraints
    )


def _declared_column(value):
    """Return the unmapped column a class attribute declares, if it declares one.

    Handles both ``Column(...)`` and ``deferred(Column(...))``.
    """
    if isinstance(value, Column):
        return value
    if isinstance(value, ColumnProperty) and len(value.columns) == 1:
        column = value.columns[0]
        if isinstance(column, Column):
            return column
    return None


class SQLMixinDallinger(SharedMixin):
    """
    We apply this Mixin class when subclassing Dallinger classes,
    for example ``Network`` and ``Info``.
    It adds a few useful exporting features,
    but most importantly it adds automatic mapping logic,
    so that polymorphic identities are constructed automatically from
    class names instead of having to be specified manually.
    For example:

    ::

        from dallinger.models import Info

        class CustomInfo(Info)
            pass

    """

    polymorphic_identity = (
        None  # set this to a string if you want to customize your polymorphic identity
    )

    def __init_subclass__(cls, **kwargs):
        _reuse_inherited_columns(cls)
        super().__init_subclass__(**kwargs)

    def __new__(cls, *args, **kwargs):
        self = super().__new__(cls)
        cls.check_validity()
        return self

    def __repr__(self):
        try:
            id_ = self.id
        except sqlalchemy.orm.exc.DetachedInstanceError:
            id_ = "?"
        base_class = get_sql_base_class(self).__name__
        cls = self.__class__.__name__
        return "{}-{}-{}".format(base_class, id_, cls)

    @declared_attr
    def vars(cls):
        return deferred(Column(PythonDict, default=lambda: {}, server_default="{}"))

    @property
    def var(self):
        from .field import VarStore

        return VarStore(self)

    def to_dict(self):
        """
        Determines the information that is shown for this object in the dashboard.
        """
        from psynet.trial import ChainNode
        from psynet.trial.main import GenericTrialNode

        x = {c: getattr(self, c) for c in self.sql_columns}

        x["class"] = self.__class__.__name__

        # This is a little hack we do for compatibility with the Dallinger
        # network visualization, which relies on sources being explicitly labeled.
        if isinstance(self, GenericTrialNode) or (
            isinstance(self, ChainNode) and self.degree == 0
        ):
            x["type"] = "TrialSource"
        else:
            x["type"] = x["class"]

        # Dallinger also needs us to set a parameter called ``object_type``
        # which is used to determine the visualization method.
        base_class = get_sql_base_class(self)
        x["object_type"] = base_class.__name__ if base_class else x["type"]

        field.json_clean(x, details=True)
        field.json_format_vars(x)

        return x

    def __json__(self) -> dict:
        "Used to transmit the item to the Dallinger dashboard"
        data = self.to_dict()
        for key, value in data.items():
            if not is_basic_type(value):
                data[key] = repr(value)
        return data

    @classproperty
    def sql_columns(cls):
        return cls.__mapper__.column_attrs.keys()

    @classproperty
    def inherits_table(cls):
        for ancestor_cls in cls.__mro__[1:]:
            if (
                hasattr(ancestor_cls, "__tablename__")
                and ancestor_cls.__tablename__ is not None
            ):
                return True
        return False

    @classmethod
    def ancestor_has_same_polymorphic_identity(cls, polymorphic_identity):
        for ancestor_cls in cls.__mro__[1:]:
            if (
                hasattr(ancestor_cls, "polymorphic_identity")
                and ancestor_cls.polymorphic_identity == polymorphic_identity
            ):
                return True
        return False

    @declared_attr
    def __mapper_args__(cls):
        """
        This programmatic definition of polymorphic_identity and polymorphic_on
        means that users can define new SQLAlchemy classes without any reference
        to these SQLAlchemy constructs. Instead the polymorphic mappers are
        constructed automatically based on class names.
        """
        # If the class has a distinct polymorphic_identity attribute, use that
        cls.check_validity()
        if cls.polymorphic_identity and not cls.ancestor_has_same_polymorphic_identity(
            cls.polymorphic_identity
        ):
            polymorphic_identity = cls.polymorphic_identity
        else:
            # Otherwise, take the polymorphic_identity from the fully qualified class name
            polymorphic_identity = importable_name(cls)
        x = {"polymorphic_identity": polymorphic_identity}
        if not cls.inherits_table:
            x["polymorphic_on"] = cls.type
        # Not inherited: only the class that sets it loads its columns inline.
        elif cls.__dict__.get("_load_with_base_class"):
            x["polymorphic_load"] = "inline"
        return x

    __validity_checks_complete__ = False

    @classmethod
    def check_validity(cls):
        if cls not in checked_classes:
            cls._check_validity()
            checked_classes.add(cls)

    @classmethod
    def _check_validity(cls):
        if cls.defined_in_invalid_location():
            raise InvalidDefinitionError(
                f"Problem detected with the definition of class {cls.__name__}:"
                "You are not allowed to define SQLAlchemy classes in unconventional places, "
                "e.g. as class attributes of other classes, within functions, etc. - "
                "it can cause some very hard to debug problems downstream, "
                "for example silently breaking SQLAlchemy relationship updating. "
                "You should instead define your class at the top level of a Python file."
            )

    @classmethod
    def defined_in_invalid_location(cls):
        from jsonpickle.util import importable_name

        path = importable_name(cls)
        family = path.split(".")
        ancestors = family[:-1]
        parent_path = ".".join(ancestors)

        return parent_path != cls.__module__
        # if "<locals>" in parent_path:
        #     return True
        #
        # parent = loadclass(parent_path)
        # if parent is None or isclass(parent):
        #     return True
        #
        # return False


#
# @event.listens_for(SQLMixinDallinger, "after_insert", propagate=True)
# def after_insert(mapper, connection, target):
#     # obj = unserialize(serialize(target))
#     old_session = db.session
#     db.session = db.scoped_session(db.session_factory)  # db.create_scoped_session()
#     obj = unserialize(serialize(target))
#     obj.on_creation()
#     # target.on_creation()
#     db.session.commit()
#     db.session = old_session


class SQLMixin(SQLMixinDallinger):
    """
    We apply this mixin when creating our own SQL-backed classes from scratch.
    For example:

    ::

        from psynet.data import SQLBase, SQLMixin, register_table

        @register_table
        class Bird(SQLBase, SQLMixin):
            __tablename__ = "bird"

        class Sparrow(Bird):
            pass

    """

    @declared_attr
    def type(cls):
        return Column(String)


old_init_db = dallinger.db.init_db


def init_db(drop_all=False, bind=db.engine):
    # Without these preliminary steps, the process can freeze --
    # https://stackoverflow.com/questions/24289808/drop-all-freezes-in-flask-with-sqlalchemy
    # We used to call ``db.session.commit()`` here to close pending transactions, but now
    # we don't need to do this because we are using proper session handling.
    close_all_sessions()
    old_init_db(drop_all, bind)
    from .sqlalchemy_profiling import maybe_enable_sqlalchemy_profiling

    # Enable env-driven SQL profiling early so all queries are captured.
    maybe_enable_sqlalchemy_profiling(bind)

    return db.session


dallinger.db.init_db = init_db


class DatabaseInUseError(RuntimeError):
    """Raised when replacing the local database while another client is connected."""


_refuse_other_clients_on_drop = ContextVar(
    "psynet_refuse_other_clients_on_drop", default=False
)


@contextlib.contextmanager
def _refuse_other_clients_while_dropping():
    """Recheck for live clients before every drop_all attempt, including retries."""
    token = _refuse_other_clients_on_drop.set(True)
    try:
        yield
    finally:
        _refuse_other_clients_on_drop.reset(token)


_IDLE_CLIENT_DRAIN_SEC = 2.0
_IDLE_CLIENT_POLL_SEC = 0.05


def _format_other_database_clients(clients):
    """Describe ``list_other_database_clients`` rows for an error message."""
    labels = []
    for pid, _user, app, state, addr, port, since in clients:
        details = [(app or "").strip(), (state or "").strip() or "unknown"]
        if addr:
            host = f"[{addr}]" if ":" in str(addr) else addr
            details.append(f"{host}:{port}")
        else:
            details.append("local socket")
        if since:
            details.append(f"since {since.astimezone():%H:%M}")
        labels.append(
            f"Postgres backend pid {pid} ({', '.join(d for d in details if d)})"
        )
    return ", ".join(labels)


def assert_database_idle_for_replace(*, wait_sec=None):
    """Refuse to drop tables while another same-role client is connected.

    Closes this process's ORM sessions and connection pool first so idle
    pooled connections here are not counted. When ``wait_sec`` is positive,
    leftover backends that disappear after a just-killed debug server are
    allowed to drain before refusing. The pool is released once; later polls
    only list other backends.
    """
    from .db import list_other_database_clients, release_local_database_connections

    if wait_sec is None:
        wait_sec = _IDLE_CLIENT_DRAIN_SEC
    release_local_database_connections()
    deadline = time.monotonic() + wait_sec
    while True:
        clients = list_other_database_clients(release_local=False)
        if not clients:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DatabaseInUseError(
                "Cannot replace the local database while other clients with this "
                "database role are still connected "
                f"({_format_other_database_clients(clients)}). "
                "Stop `psynet debug` and any other client using this database "
                "role first. Those pids are Postgres backends, not OS processes "
                "to kill."
            )
        time.sleep(min(_IDLE_CLIENT_POLL_SEC, remaining))


def drop_all_db_tables(bind=db.engine, *, max_attempts=5, wait_sec=0.05):
    """Drop every table, retrying leftover lock errors.

    SQLAlchemy's ``drop_all`` has no CASCADE option, which used to break
    Dallinger's ``init_db`` reset
    (https://github.com/pallets-eco/flask-sqlalchemy/issues/722).
    ``DROP TABLE`` needs ``ACCESS EXCLUSIVE`` and can still deadlock with a
    leftover backend after the experiment server should have stopped. Retry
    the whole drop; a partial drop rolls back with the aborted transaction.
    ``psynet load`` refuses that path while another client with this database
    role is still connected, including before each leftover-lock retry.
    """

    def _run():
        _drop_all_db_tables_once(bind)

    def _before_attempt():
        if _refuse_other_clients_on_drop.get():
            assert_database_idle_for_replace(wait_sec=0)

    _retry_on_transient_lock(
        _run,
        max_attempts=max_attempts,
        wait_sec=wait_sec,
        before_attempt=_before_attempt,
        warning="Retrying drop_all after a transient lock error (attempt %s/%s).",
    )


def _retry_on_transient_lock(
    run,
    *,
    max_attempts=5,
    wait_sec=0.05,
    warning,
    before_attempt=None,
):
    """Run ``run`` again after deadlock, lock timeout, or serialization failure."""
    from sqlalchemy.exc import OperationalError

    from .db import is_transient_transaction_error

    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")

    db.session.commit()
    for attempt in range(max_attempts):
        if before_attempt is not None:
            before_attempt()
        try:
            run()
            return
        except OperationalError as err:
            db.session.rollback()
            if not is_transient_transaction_error(err) or attempt == max_attempts - 1:
                raise
            logger.warning(warning, attempt + 1, max_attempts)
            if wait_sec:
                time.sleep(wait_sec * (2**attempt))


def _drop_all_db_tables_once(bind):
    from sqlalchemy.exc import ProgrammingError

    with bind.connect() as con:
        with con.begin():
            all_fkeys, tables = list_fkeys(bind)
            for fkey in all_fkeys:
                try:
                    con.execute(DropConstraint(fkey))
                except ProgrammingError as err:
                    if "UndefinedTable" in str(err):
                        pass
                    else:
                        raise

            for table in tables:
                try:
                    con.execute(DropTable(table))
                except ProgrammingError as err:
                    if "UndefinedTable" in str(err):
                        pass
                    else:
                        raise

    # Calling _old_drop_all helps clear up edge cases, such as the dropping of enum types
    _old_drop_all(bind=bind)


def list_fkeys(bind=None):
    inspector = sqlalchemy.inspect(bind if bind is not None else db.engine)

    # We need to re-create a minimal metadata with only the required things to
    # successfully emit drop constraints and tables commands for postgres (based
    # on the actual schema of the running instance)
    meta = MetaData()

    tables = []
    all_fkeys = []

    for table_name in inspector.get_table_names():
        fkeys = []

        for fkey in inspector.get_foreign_keys(table_name):
            if not fkey["name"]:
                continue

            fkeys.append(ForeignKeyConstraint((), (), name=fkey["name"]))

        tables.append(Table(table_name, meta, *fkeys))
        all_fkeys.extend(fkeys)

    return all_fkeys, tables


_old_drop_all = dallinger.db.Base.metadata.drop_all
dallinger.db.Base.metadata.drop_all = drop_all_db_tables


# @contextlib.contextmanager
# def disable_foreign_key_constraints():
#     db.session.execute("SET session_replication_role = replica;")
#     # connection.execute("SET session_replication_role = replica;")
#     yield
#     db.session.execute("SET session_replication_role = DEFAULT;")


# This would have been useful for importing data, however in practice
# it caused the import process to hang.
#
def _drop_foreign_key_constraints(*, max_attempts=5, wait_sec=0.05):
    """Drop every foreign key, retrying leftover lock errors.

    Ingest dropping constraints needs ``ACCESS EXCLUSIVE`` and can deadlock
    with a leftover backend. Retry the whole drop batch; a partial drop
    rolls back with the aborted transaction.
    """

    def _run():
        all_fkeys, _tables = list_fkeys()
        for fkey in all_fkeys:
            db.session.execute(DropConstraint(fkey))
        db.session.commit()

    _retry_on_transient_lock(
        _run,
        max_attempts=max_attempts,
        wait_sec=wait_sec,
        warning=(
            "Retrying foreign-key drops after a transient lock error (attempt %s/%s)."
        ),
    )


def _sql_dallinger_base_classes():
    """
    These base classes define the basic object relational mappers for the
    Dallinger database tables.

    Returns
    -------

    A dictionary of base classes for Dallinger tables
    keyed by Dallinger table names.
    """
    from .participant import Participant

    return {
        "info": Info,
        "network": Network,
        "node": Node,
        "notification": Notification,
        "participant": Participant,
        "question": Question,
        "realtime_event": RealtimeEvent,
        "realtime_session": RealtimeSession,
        "recruitment": Recruitment,
        "transformation": Transformation,
        "transmission": Transmission,
        "vector": Vector,
    }


# A dictionary of base classes for additional tables that are defined in PsyNet
# or by individual experiment implementations, keyed by table names.
# See also dallinger_table_base_classes().
_sql_psynet_base_classes = {}


def sql_base_classes():
    """
    Lists the base classes underpinning the different SQL tables used by PsyNet,
    including both base classes defined in Dallinger (e.g. ``Node``, ``Info``)
    and additional classes defined in custom PsyNet tables.

    Returns
    -------

    A dictionary of base classes (e.g. ``Node``), keyed by the corresponding
    table names for those base classes (e.g. `node`).

    """
    return {
        **_sql_dallinger_base_classes(),
        **_sql_psynet_base_classes,
    }


def get_sql_base_class(x):
    """
    Return the SQLAlchemy base class of an object x, returning None if no such base class is found.
    """
    for cls in sql_base_classes().values():
        if isinstance(x, cls):
            return cls
    return None


def register_table(cls):
    """
    This decorator should be applied whenever defining a new
    SQLAlchemy table. For example:

    ::

        @register_table
        class Bird(SQLBase, SQLMixin):
            __tablename__ = "bird"
    """
    _sql_psynet_base_classes[cls.__tablename__] = cls
    setattr(dallinger.models, cls.__name__, cls)
    update_dashboard_models()
    dallinger.data.table_names.append(cls.__tablename__)
    return cls


def update_dashboard_models():
    "Determines the list of objects in the dashboard database browser."
    dashboard.BROWSEABLE_MODELS = sorted(
        list(
            {
                "Participant",
                "Network",
                "Node",
                "Trial",
                "Response",
                "Transformation",
                "Transmission",
                "Notification",
                "Recruitment",
            }.union(
                {cls.__name__ for cls in _sql_psynet_base_classes.values()}
            ).difference({"_Response"})
        )
    )


def ingest_to_model(
    file,
    model,
    engine=None,
    clear_columns: Optional[List] = None,
    replace_columns: Optional[dict] = None,
    drop_foreign_keys: bool = True,
):
    """
    Imports a CSV file to the database.
    The implementation is similar to ``dallinger.data.ingest_to_model``,
    but incorporates a few extra parameters (``clear_columns``, ``replace_columns``)
    and does not fail for tables without an ``id`` column.
    It accepts the old names in :mod:`psynet.export.names`.

    Parameters
    ----------
    file :
        CSV file to import (specified as a file handler, created for example by open())

    model :
        SQLAlchemy class corresponding to the objects that should be created.

    clear_columns :
        Optional list of columns to clear when importing the CSV file.
        This is useful in the case of foreign-key constraints (e.g. participant IDs).

    replace_columns :
        Optional dictionary of values to set for particular columns.

    drop_foreign_keys :
        Whether to drop every foreign-key constraint before importing.
        Callers importing many tables should drop them once and pass ``False``,
        because finding the constraints reflects every table in the database.
    """
    if engine is None:
        engine = db.engine

    if clear_columns or replace_columns:
        with tempfile.TemporaryDirectory() as temp_dir:
            patched_csv = os.path.join(temp_dir, "patched.csv")
            patch_csv(file, patched_csv, clear_columns, replace_columns)
            with open(patched_csv, "r") as patched_csv_file:
                ingest_to_model(
                    patched_csv_file,
                    model,
                    engine,
                    clear_columns=None,
                    replace_columns=None,
                    drop_foreign_keys=drop_foreign_keys,
                )
    else:
        inspector = sqlalchemy.inspect(db.engine)
        reader = csv.reader(file)
        columns = _stored_columns(model, next(reader))

        if drop_foreign_keys:
            _drop_foreign_key_constraints()
        with blocking_psycopg():
            postgres_copy_from(
                file, model, engine, columns=columns, format="csv", HEADER=False
            )

        if issubclass(model, Network):
            _update_chain_types(model, engine)

        columns = inspector.get_columns(model.__table__)
        column_names = [x["name"] for x in columns]
        if "id" in column_names:
            id_column = next(
                (column for column in columns if column["name"] == "id"),
                None,
            )
            if id_column and isinstance(id_column["type"], sqlalchemy.Integer):
                fix_autoincrement(engine, model.__table__.name)


def _stored_columns(model, columns):
    """Return the quoted names that a table CSV's ``columns`` have in the database."""
    from .export.names import stored_column_names

    table = model.__table__
    stored = stored_column_names(table.name, columns, [c.name for c in table.columns])
    unknown = sorted(column for column in columns if stored[column] is None)
    if unknown:
        raise ValueError(
            f"The {table.name} table has no column called {', '.join(unknown)}, "
            "which this archive has. The archive probably comes from another "
            "version of PsyNet or of the experiment; load it with that version."
        )
    return tuple('"{}"'.format(stored[column]) for column in columns)


def _update_chain_types(model, engine):
    """Give chains loaded from an older export the new names of their classes."""
    from .export.names import CHAIN_TYPES

    table = model.__table__
    with engine.begin() as connection:
        connection.execute(
            table.update()
            .where(table.c.type.in_(CHAIN_TYPES))
            .values(type=sqlalchemy.case(CHAIN_TYPES, value=table.c.type))
        )


def patch_csv(infile, outfile, clear_columns, replace_columns):
    import pandas as pd

    df = pd.read_csv(infile)

    _replace_columns = {**{col: pd.NA for col in clear_columns}, **replace_columns}

    for col, value in _replace_columns.items():
        df[col] = value

    df.to_csv(outfile, index=False)


def _by_stored_table(csvs, tables):
    """Key an archive's table CSVs by the database's names for their tables."""
    from .export.names import stored_table_name

    result = {}
    for name in csvs:
        table = stored_table_name(name, tables) or name
        if table in result:
            raise ValueError(
                f"The archive has more than one CSV for the {table} table, "
                f"one of them called {name}.csv."
            )
        result[table] = csvs[name]
    return result


def ingest_zip(path, engine=None):
    """Recreate the database from an export archive.

    ``path`` may be:

    * an ``export.zip`` (reads ``database/<table>.csv`` members; also accepts
      legacy ``data/<table>.csv`` members);
    * a ``database/`` directory of table CSVs;
    * an extracted export directory containing ``database/``.

    Nested lookalikes and mixed ``database/`` plus ``data/`` layouts are
    rejected. This patches Dallinger's ``ingest_zip`` with support for custom
    PsyNet tables and the flat ``database/`` export layout.
    """
    from .export.paths import (
        is_zip_path,
        resolve_database_dir,
        table_csv_members_by_table,
        table_csv_paths,
    )

    if engine is None:
        engine = db.engine

    inspector = sqlalchemy.inspect(engine)
    all_table_names = inspector.get_table_names()

    import_order = [
        "network",
        "participant",
        "response",
        "node",
        "info",
        "trial",
        "notification",
        "question",
        "transformation",
        "vector",
        "transmission",
        "asset",
    ]

    for n in all_table_names:
        if n not in import_order:
            import_order.append(n)
    # Local deployment snapshots recognize an experiment by this table's row, so
    # it comes last: a restore that fails must not look like a complete database.
    if "experiment" in import_order:
        import_order.remove("experiment")
        import_order.append("experiment")

    path = os.path.abspath(os.path.expanduser(path))

    if is_zip_path(path):
        with ZipFile(path, "r") as archive:
            members = _by_stored_table(
                table_csv_members_by_table(archive), all_table_names
            )
            _drop_foreign_key_constraints()
            for tablename in import_order:
                member = members.get(tablename)
                if member is None:
                    continue
                model = sql_base_classes()[tablename]
                file = archive.open(member)
                file = io.TextIOWrapper(file, encoding="utf8", newline="")
                ingest_to_model(file, model, engine, drop_foreign_keys=False)
        return

    database_dir = resolve_database_dir(path)
    csv_paths = _by_stored_table(table_csv_paths(database_dir), all_table_names)
    _drop_foreign_key_constraints()
    for tablename in import_order:
        csv_path = csv_paths.get(tablename)
        if csv_path is None:
            continue
        model = sql_base_classes()[tablename]
        with open(csv_path, encoding="utf8", newline="") as file:
            ingest_to_model(file, model, engine, drop_foreign_keys=False)


def archive_table_mismatches(path):
    """Compare an export archive's columns with the current experiment's tables.

    The experiment must have been imported, so that its own tables count.

    Parameters
    ----------
    path : str
        Anything that :func:`ingest_zip` accepts.

    Returns
    -------
    tuple[list[str], str | None]
        A description of each table that :func:`ingest_zip` could not load
        completely, and the PsyNet version that the experiment was started with,
        if it is recorded.
    """
    from .export.names import stored_column_names, stored_table_name
    from .export.paths import (
        is_zip_path,
        resolve_database_dir,
        table_csv_members_by_table,
        table_csv_path,
    )

    path = os.path.abspath(os.path.expanduser(path))
    tables = {name: model.__table__ for name, model in sql_base_classes().items()}
    mismatches = []

    def compare(name, file):
        with io.TextIOWrapper(file, encoding="utf8", newline="") as text:
            found = set(next(csv.reader(text), []))
            has_rows = bool(text.readline())
        table = stored_table_name(name, tables)
        if table is None:
            if has_rows:
                mismatches.append(f"there is no longer a table called {name}")
            return
        columns = tables[table].columns
        stored = stored_column_names(table, found, [c.name for c in columns])
        unknown = sorted(column for column in found if stored[column] is None)
        found = set(stored.values())
        required = sorted(
            column.name
            for column in columns
            if has_rows
            and column.name not in found
            and not column.nullable
            and column.server_default is None
        )
        if unknown:
            mismatches.append(f"{name} no longer has {', '.join(unknown)}")
        if required:
            mismatches.append(f"{name} now needs {', '.join(required)}")

    def started_with(file):
        from .serialize import unserialize

        with io.TextIOWrapper(file, encoding="utf8", newline="") as text:
            try:
                variables = unserialize(next(csv.DictReader(text))["vars"])
                return variables.get("psynet_version")
            except Exception:
                return None  # Only used to word the error.

    version = None
    if is_zip_path(path):
        with ZipFile(path) as archive:
            members = table_csv_members_by_table(archive)
            for name in sorted(members):
                with archive.open(members[name]) as file:
                    compare(name, file)
            if "experiment" in members:
                with archive.open(members["experiment"]) as file:
                    version = started_with(file)
    else:
        database_dir = resolve_database_dir(path)
        for filename in sorted(os.listdir(database_dir)):
            name, extension = os.path.splitext(filename)
            if extension != ".csv":
                continue
            csv_path = table_csv_path(database_dir, name)
            with open(csv_path, "rb") as file:
                compare(name, file)
            if name == "experiment":
                with open(csv_path, "rb") as file:
                    version = started_with(file)
    return mismatches, version


dallinger.data.ingest_zip = ingest_zip
dallinger.data.ingest_to_model = ingest_to_model


def populate_db_from_zip_file(zip_path):
    """Replace the contents of the local database with an exported archive.

    This drops every table first, so it must only be used where losing the
    current local database is the point (``psynet load``). Stop any local
    experiment server first; a connected ``psynet debug`` process is refused
    rather than dropped out from under, because ``drop_all`` deadlocks if
    the clock still holds locks.
    """
    from dallinger import data as dallinger_data

    empty_local_database()
    # First, so that an interrupted load isn't saved either.
    mark_database_as_copy()
    dallinger_data.ingest_zip(zip_path)


def mark_database_as_copy():
    """Record that what is about to be loaded into the local database is a copy.

    PsyNet then never saves it as a study's snapshot, and replaces it without
    asking. A launch removes the mark when it takes the database on.
    """
    from .local_deployment import COPY_COMMENT

    with db.engine.begin() as connection:
        if connection.execute("SELECT 1 FROM experiment").first():
            raise RuntimeError(
                "The database already holds an experiment, so nothing was loaded."
            )
        connection.execute(f"COMMENT ON TABLE experiment IS '{COPY_COMMENT}'")


def empty_local_database():
    """Drop and recreate every table, unless another client is connected."""
    db.session.commit()  # The process can freeze without this
    assert_database_idle_for_replace()
    with _refuse_other_clients_while_dropping():
        init_db(drop_all=True)


def export_assets(
    path,
    server=None,
    local=False,
    manifest_only: bool = False,
):
    """
    Export collected assets into ``path`` using semantic ``export_path`` trees.

    Callers typically pass ``<export_dir>/assets``. Layout:

    ::

        <path>/
        ├── manifest.csv
        └── <module>/.../<semantic export_path>

    Bytes are still fetched via the content-addressed local cache; the export
    tree itself uses human-readable paths from :attr:`Asset.export_path`.
    SSH command-line exports prefetch missing LocalStorage objects with one
    ``rsync --files-from`` into that cache. There is no per-asset SFTP fallback:
    if rsync cannot supply the bytes, the caller stops or switches to a complete
    server-built archive.

    ``manifest_only`` writes ``manifest.csv`` without copying any bytes. The
    incremental SSH transport uses this so the server can describe the asset
    selection cheaply while the client fetches the bytes over rsync.
    """
    from .asset import ManagedAsset, OnDemandAsset
    from .export.path_safety import UnsafePathError, assert_semantic_asset_path
    from .trial.record import Recording

    # Assets stored while the experiment was running are exported. Assets prepared
    # before launch come from the experiment directory and code, and on-demand
    # assets are never stored.
    assets_root = path
    os.makedirs(assets_root, exist_ok=True)

    assets = [
        asset
        for asset in db.session.query(ManagedAsset)
        .filter(ManagedAsset.created_during_experiment.is_(True))
        .order_by(ManagedAsset.id)
        if not isinstance(asset, OnDemandAsset)
    ]

    manifest_rows = []
    asset_ids_needing_bytes = []
    for asset in assets:
        export_path = asset.export_path
        if export_path:
            try:
                export_path = assert_semantic_asset_path(str(export_path).lstrip("/"))
            except UnsafePathError as exc:
                raise ValueError(
                    f"Asset {asset.id} has an unsafe export path: {exc}"
                ) from exc
        row = {
            "id": asset.id,
            "type": getattr(asset, "type", type(asset).__name__),
            "local_key": asset.local_key,
            "export_path": export_path,
            "sha256_contents": asset.sha256_contents,
            "object_path": asset.object_path,
            "extension": asset.extension,
            "is_folder": bool(asset.is_folder),
            "url": (
                asset.url
                if not isinstance(asset, Recording) or asset.deposited
                else None
            ),
            "module_id": asset.module_id,
            "participant_id": asset.participant_id,
            "trial_id": asset.trial_id,
            "node_id": asset.node_id,
            "chain_id": asset.chain_id,
            "description": asset.description,
            "storage": _asset_storage_kind(asset),
        }
        if isinstance(asset, Recording):
            row.update(asset.recording_summary)
        if not isinstance(asset, Recording) or asset.deposited:
            asset_ids_needing_bytes.append(asset.id)
        manifest_rows.append(row)

    if server is not None and not manifest_only:
        _prefetch_ssh_local_objects(
            [
                asset
                for asset in assets
                if not isinstance(asset, Recording) or asset.deposited
            ],
            server,
            logger,
        )
    exported_meta = {}
    if manifest_only:
        asset_ids_needing_bytes = []
    n_assets = len(asset_ids_needing_bytes)
    for index, asset_id in enumerate(asset_ids_needing_bytes, start=1):
        if n_assets > 1 and (index == 1 or index == n_assets or index % 25 == 0):
            logger.info("Exporting asset %s/%s (id=%s).", index, n_assets, asset_id)
        meta = export_asset(asset_id, assets_root, server, local)
        if meta:
            exported_meta[asset_id] = meta

    # Fill manifest digests/paths from export results without mutating Asset rows.
    for row in manifest_rows:
        meta = exported_meta.get(row["id"])
        if not meta:
            continue
        if meta.get("sha256_contents"):
            row["sha256_contents"] = meta["sha256_contents"]
        if meta.get("export_path"):
            row["export_path"] = meta["export_path"]
        if meta.get("object_path"):
            row["object_path"] = meta["object_path"]

    manifest_path = os.path.join(assets_root, "manifest.csv")
    fieldnames = [
        "id",
        "type",
        "local_key",
        "export_path",
        "sha256_contents",
        "object_path",
        "extension",
        "is_folder",
        "url",
        "module_id",
        "participant_id",
        "trial_id",
        "node_id",
        "chain_id",
        "description",
        "storage",
        "recording_role",
        "recording_status",
        "required_for_trial",
        "response_id",
        "page_uuid",
        "page_label",
        "recording_source",
        "capture_outcome",
        "recording_failure_reason",
        "upload_deadline",
        "upload_received_at",
        "upload_processing_deadline",
    ]
    with open(manifest_path, "w", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()
        for row in manifest_rows:
            writer.writerow(row)


def _asset_storage_kind(asset) -> str:
    """Return the class name of the storage backend holding an asset's bytes.

    Recorded in ``assets/manifest.csv`` so a client can decide whether the
    selection is eligible for incremental transfer without querying the
    experiment database.
    """
    from .asset import ExternalAsset

    if isinstance(asset, ExternalAsset):
        return "ExternalAsset"
    storage = getattr(asset, "storage", None)
    if storage is None:
        try:
            from .experiment import get_experiment

            storage = get_experiment().asset_storage
        except Exception:
            logger.warning(
                "Could not resolve the storage backend for asset %s.",
                getattr(asset, "id", None),
                exc_info=True,
            )
            return "unknown"
    return type(storage).__name__


def _close_ssh_executor(executor) -> None:
    """Close a docker-ssh Executor if it opened a client."""
    if executor is None:
        return
    client = getattr(executor, "client", None)
    if client is None:
        return
    try:
        client.close()
    except Exception as exc:
        logger.warning("Could not close the SSH connection: %s", exc)


def _prefetch_ssh_local_objects(assets, server, logger):
    """Fill the local object cache from SSH LocalStorage using one rsync.

    If rsync is missing or the copy fails, raise
    :class:`~psynet.export.ssh_rsync.RsyncRequiredError`. Repeat exports
    whose objects are already cached do not need rsync. This never mutates
    Asset database rows.
    """
    import subprocess

    from dallinger.command_line.docker_ssh import CONFIGURED_HOSTS, Executor
    from dallinger.command_line.utils import get_server_pem_path

    from .asset import ExternalAsset, LocalStorage, OnDemandAsset
    from .experiment import import_local_experiment
    from .export.ssh_rsync import (
        RsyncRequiredError,
        default_ssh_command,
        emit_rsync_missing_warning,
        local_rsync_available,
        missing_object_digests,
        prefetch_missing_objects,
        remote_assets_source,
    )

    try:
        experiment_storage = import_local_experiment()["class"].asset_storage
    except Exception as exc:
        raise RsyncRequiredError(
            "Could not resolve experiment asset storage for SSH rsync."
        ) from exc

    digests = []
    seen = set()
    for asset in assets:
        if isinstance(asset, (ExternalAsset, OnDemandAsset)):
            continue
        digest = getattr(asset, "sha256_contents", None)
        if not digest:
            continue
        storage = getattr(asset, "storage", None) or experiment_storage
        if not isinstance(storage, LocalStorage):
            continue
        if digest in seen:
            continue
        seen.add(digest)
        digests.append(digest)

    if not digests:
        return

    try:
        server_info = CONFIGURED_HOSTS[server]
    except KeyError:
        raise RsyncRequiredError(
            f"Unknown SSH server {server!r}; cannot rsync LocalStorage assets."
        ) from None

    ssh_host = server_info["host"]
    ssh_user = server_info.get("user")
    if not missing_object_digests(digests):
        return
    if not local_rsync_available():
        emit_rsync_missing_warning(location="local")
        raise RsyncRequiredError()
    executor = None
    try:
        executor = Executor(ssh_host, user=ssh_user)
        if not executor.run("command -v rsync", raise_=False).strip():
            emit_rsync_missing_warning(location="remote", host=ssh_host)
            raise RsyncRequiredError()
        home_dir = executor.run("echo $HOME").strip()
        pem_path = get_server_pem_path()
        written = prefetch_missing_objects(
            digests,
            source=remote_assets_source(ssh_host, ssh_user, home_dir),
            ssh_command=default_ssh_command(pem_path),
        )
    except RsyncRequiredError:
        raise
    except FileNotFoundError as exc:
        emit_rsync_missing_warning(location="local")
        raise RsyncRequiredError() from exc
    except subprocess.CalledProcessError as exc:
        raise RsyncRequiredError(
            "Rsync asset copy failed. Install rsync locally and on the SSH host, "
            f"then re-run the export. ({exc})"
        ) from exc
    except Exception as exc:
        raise RsyncRequiredError(
            "Rsync asset copy failed. Install rsync locally and on the SSH host, "
            "then re-run the export."
        ) from exc
    finally:
        _close_ssh_executor(executor)

    remaining = missing_object_digests(digests)
    if remaining:
        raise RsyncRequiredError(
            f"Rsync finished but {len(remaining)} LocalStorage object(s) are still "
            "missing from the local cache. Confirm the remote objects exist and "
            "re-run the export."
        )
    logger.info(
        "Rsynced %s of %s missing LocalStorage asset object(s) from %s.",
        len(written),
        len(digests),
        ssh_host,
    )


def export_asset(asset_id, assets_root, server, local):
    """Export one asset's bytes into the semantic export tree.

    For managed assets with a known SHA-256 digest the local cache at
    ``~/psynet-data/cache/assets`` is consulted first; only objects absent
    from the cache are fetched from storage. Cached objects are linked into
    the export directory at the asset's ``export_path`` (hardlink when
    possible, copy otherwise).

    Returns
    -------
    dict or None
        ``sha256_contents`` / ``export_path`` / ``object_path`` for the
        manifest when bytes were exported. Does not mutate Asset database rows.
    """
    from .asset import Asset, ExternalAsset, OnDemandAsset
    from .experiment import import_local_experiment
    from .trial.record import Recording
    from .utils import sha256_directory, sha256_file

    if server is None:
        ssh_host = None
        ssh_user = None
    else:
        server_info = CONFIGURED_HOSTS[server]
        ssh_host = server_info["host"]
        ssh_user = server_info.get("user")

    import_local_experiment()
    a = Asset.query.filter_by(id=asset_id).one()

    if isinstance(a, Recording) and not a.deposited:
        return None

    if isinstance(a, ExternalAsset) or isinstance(a, OnDemandAsset):
        return None

    semantic_path = _semantic_export_path(a)

    try:
        if a.sha256_contents:
            # Fast path: digest is known; consult the cache before fetching.
            digest = a.sha256_contents
            _cache_and_link_into_export(
                digest,
                lambda p: a.export(
                    p, ssh_host=ssh_host, ssh_user=ssh_user, local=local
                ),
                assets_root,
                semantic_path,
                is_folder=bool(a.is_folder),
            )
            return {
                "sha256_contents": digest,
                "export_path": semantic_path,
                "object_path": a.object_path,
            }

        # Slow path: no digest known yet — export to a temp location, hash,
        # place in cache, then link into the export tree.
        with tempfile.TemporaryDirectory() as tempdir:
            suffix = a.extension if a.extension else ""
            temp_path = os.path.join(tempdir, f"asset{suffix}")
            a.export(temp_path, ssh_host=ssh_host, ssh_user=ssh_user, local=local)
            digest = (
                sha256_directory(temp_path) if a.is_folder else sha256_file(temp_path)
            )
            _cache_and_link_into_export(
                digest,
                _make_copy_fn(temp_path, bool(a.is_folder)),
                assets_root,
                semantic_path,
                is_folder=bool(a.is_folder),
            )
            return {
                "sha256_contents": digest,
                "export_path": semantic_path,
                "object_path": a.object_path,
            }
    except Exception:
        logger.exception(
            "An error occurred when trying to export the asset with id: %s",
            asset_id,
        )
        raise


def _semantic_export_path(asset) -> str:
    """Return a relative semantic path for an asset inside the export tree."""
    from .export.path_safety import UnsafePathError, assert_semantic_asset_path

    path = asset.export_path
    if not path:
        path = (
            asset.generate_export_path()
            if hasattr(asset, "generate_export_path")
            else None
        )
    if not path:
        extension = asset.extension or ""
        path = f"asset_{asset.id}{extension}"
    try:
        return assert_semantic_asset_path(str(path).lstrip("/"))
    except UnsafePathError as exc:
        raise ValueError(
            f"Asset {getattr(asset, 'id', None)} has an unsafe export path: {exc}"
        ) from exc


def _cache_and_link_into_export(
    digest, fetch_fn, assets_root, semantic_path, *, is_folder: bool
) -> str:
    """Ensure ``digest`` is cached, then hardlink/copy it to ``semantic_path``.

    Returns
    -------
    str
        Relative semantic path under the assets root.
    """
    from .export.asset_cache import ensure_object_in_cache, link_or_copy
    from .export.path_safety import contained_destination
    from .utils import make_parents

    cache_path = ensure_object_in_cache(digest, fetch_fn, is_folder=is_folder)
    dest = str(contained_destination(assets_root, semantic_path))
    if not os.path.exists(dest):
        make_parents(dest)
        link_or_copy(cache_path, dest, is_folder=is_folder)
    return semantic_path


def _make_copy_fn(src_path: str, is_folder: bool):
    """Return a fetch_fn that copies ``src_path`` to a destination path.

    Used as the ``fetch_fn`` argument to
    :func:`~psynet.export.asset_cache.ensure_object_in_cache` when the
    content has already been materialized locally.
    """

    def _fn(dest_path: str) -> None:
        if is_folder:
            shutil.copytree(src_path, dest_path)
        else:
            shutil.copy2(src_path, dest_path)

    return _fn
