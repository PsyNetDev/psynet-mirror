"""The names that exports use for tables and columns.

PsyNet stores a chain in Dallinger's ``network`` table, and nodes and trials
refer to it as ``network_id``. Those names belong to Dallinger, so the database
keeps them, but exports say ``chain``. Exports made before PsyNet 15 used the names of the
database, and so do the database templates that PsyNet deploys.

Code that writes a table CSV gets its names from :func:`exported_table_name`
and :func:`exported_column_names`. Code that reads one into the database finds
where it belongs with :func:`stored_table_name` and
:func:`stored_column_names`, which accept old and new names. All four compare
names with those that the database has, and an exact match wins, so they keep
working if Dallinger renames its own.

An experiment can define a table called ``chain``, or a ``chain_id`` column on
one of the tables below. That one then keeps its name, and so does PsyNet's.
"""

from typing import Iterable, Mapping, Optional

_TABLES = {"network": "chain", "asset_network": "asset_chain"}

_CHAIN_ID = {"network_id": "chain_id"}

#: Old to new column names, by the new name of the table. ``network_id`` means
#: a chain in these tables only: an experiment's own may use it for something else.
_COLUMNS = {
    **{
        table: _CHAIN_ID
        for table in (
            "asset",
            "asset_chain",
            "async_job",
            "error",
            "info",
            "node",
            "transformation",
            "transmission",
            "trial",
            "vector",
        )
    },
    "chain": {
        f"async_post_grow_network_{status}": f"async_post_grow_{status}"
        for status in ("required", "requested", "complete", "failed")
    },
    "module_state": {
        "participated_networks": "participated_chains",
        "planned_network_ids": "planned_chain_ids",
    },
}

#: Old to new values of the ``type`` column of the ``chain`` table, for PsyNet's classes.
CHAIN_TYPES = {
    f"psynet.trial.{module}.{old}": f"psynet.trial.{module}.{new}"
    for module, old, new in (
        ("main", "TrialNetwork", "BaseChain"),
        ("main", "GenericTrialNetwork", "CuedTrialContainer"),
        ("static", "StaticNetwork", "StaticChain"),
        ("chain", "ChainNetwork", "Chain"),
        ("graph", "GraphChainNetwork", "GraphChain"),
        ("gibbs", "GibbsNetwork", "GibbsChain"),
        ("mcmcp", "MCMCPNetwork", "MCMCPChain"),
        ("imitation_chain", "ImitationChainNetwork", "ImitationChain"),
        ("record", "MediaImitationChainNetwork", "MediaImitationChain"),
        ("audio", "AudioImitationChainNetwork", "AudioImitationChain"),
        ("video", "CameraImitationChainNetwork", "CameraImitationChain"),
        ("media_gibbs", "MediaGibbsNetwork", "MediaGibbsChain"),
        ("media_gibbs", "AudioGibbsNetwork", "AudioGibbsChain"),
        ("media_gibbs", "ImageGibbsNetwork", "ImageGibbsChain"),
        ("media_gibbs", "HtmlGibbsNetwork", "HtmlGibbsChain"),
        ("media_gibbs", "VideoGibbsNetwork", "VideoGibbsChain"),
    )
}


def _new_names(names: Iterable[str], renames: Mapping[str, str]) -> dict[str, str]:
    """Map each name to its new name, or to itself where the new one is taken."""
    names = list(names)
    return {
        name: name if renames.get(name, name) in names else renames[name]
        for name in names
    }


def _stored_name(name: str, stored: Iterable[str], renames: Mapping) -> Optional[str]:
    """Return which of the ``stored`` names ``name`` is an old or new spelling of."""
    stored = list(stored)
    if name in stored:
        return name
    new = renames.get(name, name)
    return next((s for s in stored if renames.get(s, s) == new), None)


def exported_table_name(table: str, tables: Iterable[str]) -> str:
    """Return what exports call ``table``, one of the database's ``tables``."""
    return _new_names({*tables, table}, _TABLES)[table]


def exported_column_names(table: str, columns: Iterable[str]) -> dict[str, str]:
    """Map the ``columns`` of a table, under any of its names, to what exports call them."""
    return _new_names(columns, _COLUMNS.get(_TABLES.get(table, table), {}))


def stored_table_name(table: str, tables: Iterable[str]) -> Optional[str]:
    """Return which of the database's ``tables`` a table CSV belongs to, if any."""
    return _stored_name(table, tables, _TABLES)


def stored_column_names(
    table: str, columns: Iterable[str], stored: Iterable[str]
) -> dict[str, Optional[str]]:
    """Map the ``columns`` of a table CSV to the ``stored`` columns of its table.

    A column that the table doesn't have maps to ``None``.
    """
    renames = _COLUMNS.get(_TABLES.get(table, table), {})
    stored = list(stored)
    return {column: _stored_name(column, stored, renames) for column in columns}
