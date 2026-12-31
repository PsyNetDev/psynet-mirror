"""Helpers for analysing canonical PsyNet export archives."""

from __future__ import annotations

import json
import os
import zipfile
from typing import Optional, Union

import pandas as pd
from jsonpickle.tags import JSON_KEY

from .names import CHAIN_TYPES, exported_column_names, stored_table_name
from .paths import (
    is_zip_path,
    resolve_database_dir,
    table_csv_members_by_table,
    table_csv_paths,
)

# Current exports spell booleans True/False inside COPY. Older archives still
# use PostgreSQL's t/f, so loaders accept both.
_CSV_TRUE_VALUES = ["True", "true", "TRUE", "t", "T"]
_CSV_FALSE_VALUES = ["False", "false", "FALSE", "f", "F"]


def _read_table_csv(handle, table) -> pd.DataFrame:
    """Read a table CSV, treating COPY and Python boolean spellings as bool."""
    data = pd.read_csv(
        handle,
        true_values=_CSV_TRUE_VALUES,
        false_values=_CSV_FALSE_VALUES,
    )
    if table == "network" and "type" in data:
        data["type"] = data["type"].replace(CHAIN_TYPES)
    return data.rename(columns=exported_column_names(table, data.columns))


def load_export_table(
    archive: str,
    table: str,
) -> pd.DataFrame:
    """Load a physical table CSV from an export archive.

    Parameters
    ----------
    archive :
        Path to ``export.zip``, a ``database/`` directory, or an extracted
        export directory containing ``database/``. Legacy zips that store
        members as ``data/<table>.csv`` are also accepted.
    table :
        Table name (for example ``trial`` or ``participant``).

    Notes
    -----
    Exports made before PsyNet 15 say ``network`` where newer ones say
    ``chain``. This function finds their ``network`` table as ``chain``, and
    gives their columns, and PsyNet's own chain classes in ``type``, the new
    names, for example ``chain_id``.

    Boolean cells are parsed as bool, whether the CSV uses ``True`` / ``False``
    (current exports) or PostgreSQL COPY's ``t`` / ``f`` (archives from PsyNet
    14 and earlier). Accepting the short spellings means a *text* column whose
    every value happens to be ``t`` or ``f`` is also read as boolean; pass such
    a column through :func:`pandas.read_csv` yourself if that matters.
    """
    archive = os.path.expanduser(archive)
    if is_zip_path(archive):
        with zipfile.ZipFile(archive, "r") as zip_file:
            members = table_csv_members_by_table(zip_file)
            name = stored_table_name(table, members)
            if name is None:
                raise KeyError(f"Table CSV for {table!r} not found in {archive}")
            with zip_file.open(members[name]) as handle:
                return _read_table_csv(handle, name)

    database_dir = resolve_database_dir(archive)
    paths = table_csv_paths(database_dir)
    name = stored_table_name(table, paths)
    if name is None:
        raise KeyError(f"Table CSV for {table!r} not found in {database_dir}")
    return _read_table_csv(paths[name], name)


def _untag_key(key):
    """Return a column-friendly name for a dictionary key tagged with ``json://``.

    PsyNet writes non-string keys such as ``12`` as ``"json://12"``; this
    returns ``"12"``. A tagged string key, ``json://"json://x"``, returns ``"json://x"``.
    """
    if not isinstance(key, str) or not key.startswith(JSON_KEY):
        return key
    text = key[len(JSON_KEY) :]
    try:
        decoded = json.loads(text)
    except ValueError:
        return text
    return decoded if isinstance(decoded, str) else text


def _untag_keys(value):
    """Untag the dictionary keys in ``value``, recursively.

    A tagged key keeps its tag when its untagged name is already a key of the
    same dictionary, so ``{"12": ..., "json://12": ...}`` keeps both keys.
    """
    if isinstance(value, dict):
        untagged = {}
        for key, item in value.items():
            name = _untag_key(key)
            untagged[key if name in value else name] = _untag_keys(item)
        return untagged
    if isinstance(value, list):
        return [_untag_keys(v) for v in value]
    return value


def unpack_json_column(
    data_frame: pd.DataFrame,
    column: str,
    *,
    prefix: Optional[str] = None,
    overwrite: bool = False,
) -> pd.DataFrame:
    """Unpack a JSON text column into ordinary columns.

    Nested objects are left as Python objects after ``json.loads``. Existing
    columns are never overwritten unless ``overwrite`` is true. Dictionary
    keys that PsyNet stored with a ``json://`` tag lose the tag, so the
    integer key ``12`` becomes the column ``12`` rather than ``json://12``.
    If the same dictionary also has the string key ``"12"``, that key gets
    the column ``12`` and the integer key keeps the column ``json://12``.
    This is decided row by row, not across the column. Column names can
    also clash: the float key ``1.5`` and the nested keys ``{1: {5: ...}}``
    both become the column ``1.5``.
    """
    if column not in data_frame.columns:
        raise KeyError(column)

    parsed = []
    for value in data_frame[column]:
        if isinstance(value, (dict, list)):
            parsed.append(value if isinstance(value, dict) else {"value": value})
            continue
        if pd.isna(value) or value == "":
            parsed.append({})
            continue
        try:
            loaded = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            parsed.append({})
            continue
        if isinstance(loaded, dict):
            parsed.append(loaded)
        else:
            parsed.append({"value": loaded})

    unpacked = pd.json_normalize([_untag_keys(row) for row in parsed])
    if prefix:
        unpacked = unpacked.add_prefix(prefix)

    result = data_frame.copy()
    for col in unpacked.columns:
        if col in result.columns and not overwrite:
            continue
        result[col] = unpacked[col].values
    return result


def merge_participant_identifiers(
    data_frame: pd.DataFrame,
    identifiers: Union[str, os.PathLike, pd.DataFrame],
    *,
    on: str = "participant_id",
    suffixes: tuple[str, str] = ("", "_identifier"),
) -> pd.DataFrame:
    """Merge original participant identifiers onto an analysis frame.

    Parameters
    ----------
    data_frame :
        Table that contains ``participant_id`` (or another join key).
    identifiers :
        Path to ``participant_identifiers.csv`` (``str`` or :class:`pathlib.Path`)
        or an already-loaded frame.
    on :
        Join column name.
    """
    if not isinstance(identifiers, pd.DataFrame):
        identifiers = pd.read_csv(
            os.path.expanduser(os.fspath(identifiers)),
            dtype=str,
        )
        if on in identifiers and on in data_frame:
            identifiers[on] = identifiers[on].astype(data_frame[on].dtype)
    return data_frame.merge(identifiers, on=on, how="left", suffixes=suffixes)
