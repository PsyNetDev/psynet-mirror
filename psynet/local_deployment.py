"""Manage recoverable local PsyNet deployments.

Local live deployments share one PostgreSQL database, and starting a new
deployment resets that database. This module places a small safety layer around
that behavior: a required user-facing ID groups recovery snapshots inside the
experiment directory, and snapshots are written atomically in Dallinger's
existing CSV archive format.

Operational events for local deploy and other deployment commands are recorded
in ``data/deployment-events.jsonl`` via :mod:`psynet.deployment_events`.

Snapshots are deliberately database-only and intended for recovery on the same
machine. Full PsyNet exports remain the portable format for analysis, sharing,
and migration.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, NamedTuple, Optional, Union
from uuid import uuid4

from rich.console import Console
from rich.prompt import IntPrompt
from rich.table import Table

from psynet.deployment_events import (
    ReplacedLockFile,
    file_lock,
    ignore_in_git,
    load_deployment_events,
    record_deployment_event,
    utc_now,
    validate_local_id,
)
from psynet.serialize import unserialize

# A stopping deployment releases the lock only once its process exits, so a
# stop-then-start sequence can briefly overlap. Wait that race out before
# reporting a genuine conflict.
DATABASE_LOCK_WAIT_SECONDS = 30.0

# systemd-tmpfiles removes untouched files in /tmp after 10 or 30 days.
# Refresh well inside that window so a long field run keeps its lock inode.
DATABASE_LOCK_REFRESH_SECONDS = 60 * 60

# Reading deployment identity must not block a launch behind a leftover backend.
DATABASE_READ_TIMEOUT_SECONDS = 10

# A full COPY can be large. Bound the lock wait like other reads, but let the
# copy itself run longer than a metadata query.
SNAPSHOT_STATEMENT_TIMEOUT_SECONDS = 120

SET_ASIDE_ID_PATTERN = re.compile(r"-old-\d{4}-\d{2}-\d{2}-\d{4}(-\d+)?$")

# In the snapshot folder of a run that a reset has set aside.
RESET_RECORD = "reset.json"

# Set for a process that exports while its parent holds the export lock.
EXPORT_LOCK_ENV_VAR = "PSYNET_EXPORT_LOCK_HELD"

logger = logging.getLogger("psynet")

_database_lock_guard = threading.RLock()
_database_lock_context = None
_database_lock_depth = 0
_database_already_protected = False


@dataclass(frozen=True)
class Snapshot:
    """Describe one local database recovery snapshot."""

    sequence: int
    path: Path
    metadata_path: Path
    created_at: str
    reason: str
    deployment_id: Optional[str]
    parent_sequence: Optional[int]
    participant_count: Optional[int]
    sha256: Optional[str]
    max_response_id: Optional[int] = None
    content_token: Optional[str] = None


@dataclass(frozen=True)
class SnapshotProblem:
    """Describe one snapshot pair that cannot be resumed from."""

    sequence: int
    message: str


class DatabaseExport(NamedTuple):
    """Counts captured in the same database transaction as a snapshot archive."""

    participant_count: int
    max_response_id: int
    content_token: Optional[str] = None


@dataclass(frozen=True)
class DatabaseOwner:
    """Describe the experiment currently stored in the local PostgreSQL database."""

    local_id: Optional[str]
    experiment_path: Optional[Path]
    deployment_id: Optional[str]
    label: Optional[str]
    readable: bool = True
    snapshot_needed_on_shutdown: bool = True

    @property
    def managed(self) -> bool:
        """Return whether this database has managed local-deployment metadata."""
        return self.local_id is not None and self.experiment_path is not None

    @property
    def mode(self) -> Optional[str]:
        """Return the mode of the run that created this database, if recorded.

        PsyNet deployment IDs embed the mode, as in
        ``gibbs-demo__mode=debug__launch=2026-08-29--16-37-05``.
        """
        if not self.deployment_id:
            return None
        match = re.search(r"__mode=([^_]*)", self.deployment_id)
        if match is None:
            return None
        return match.group(1) or None

    @property
    def disposable(self) -> bool:
        """Return whether this database may be discarded without asking.

        Only ``psynet debug local`` databases, and a database that was prepared
        but never launched, may be discarded. Live and sandbox runs are kept,
        and so is any other recorded mode (for example ``bot``) or a database
        whose identity or mode could not be read.
        """
        if not self.readable:
            return False
        if self.mode == "debug":
            return True
        return self.deployment_id is None and self.mode is None


# Returned when the database holds an experiment whose identity cannot be read.
UNREADABLE_DATABASE_OWNER = DatabaseOwner(
    local_id=None,
    experiment_path=None,
    deployment_id=None,
    label=None,
    readable=False,
)


def is_managed_local_live_deployment(info: dict) -> bool:
    """Return whether ``info`` describes a managed local live deployment."""
    return bool(
        info.get("is_local_deployment")
        and info.get("mode") == "live"
        and info.get("local_id") is not None
        and info.get("local_experiment_path")
    )


def should_skip_shutdown_snapshot(owner: Optional[DatabaseOwner]) -> bool:
    """Return whether shutdown can reuse the last participant-finish snapshot.

    After a participant finishes, PsyNet snapshots the database. If nobody else
    has started since that snapshot, the termination snapshot would contain no
    new collected data.
    """
    return owner is not None and owner.managed and not owner.snapshot_needed_on_shutdown


def snapshots_directory(experiment_path: Path | str, local_id: str) -> Path:
    """Return the directory containing snapshots for ``local_id``."""
    validate_local_id(local_id)
    return Path(experiment_path).resolve() / "data" / "snapshots" / local_id


def is_set_aside(local_id: str) -> bool:
    """Return whether ``local_id`` names a run that a reset has set aside."""
    return SET_ASIDE_ID_PATTERN.search(local_id) is not None


@contextmanager
def snapshot_export_lock(experiment_path: Path | str):
    """Keep a reset and an export of a local deployment from overlapping.

    The export would otherwise put the old run's data where the new run's
    exports go. Raises ``RuntimeError`` if the lock is held. Exporting a
    snapshot holds it on behalf of the process that it starts.
    """
    directory = Path(experiment_path).resolve() / "data" / "snapshots"
    if os.environ.get(EXPORT_LOCK_ENV_VAR) or not directory.is_dir():
        yield
        return
    with ExitStack() as stack:
        try:
            stack.enter_context(file_lock(directory / ".export.lock", blocking=False))
        except BlockingIOError as error:
            raise RuntimeError(
                "A local deployment in this directory is being exported or reset. "
                "Try again when that has finished."
            ) from error
        yield


def _launches_set_aside(experiment_path: Path | str) -> dict[tuple[str, str], str]:
    """Return the ID that each launch set aside by a reset has now.

    The keys are the original local ID and the launch's deployment ID. A reset
    writes the launches to a file in the snapshot folder before it renames the
    folder, so both change in one step, whatever interrupts it.
    """
    launches = {}
    for directory in (Path(experiment_path) / "data" / "snapshots").glob("*-old-*"):
        if not is_set_aside(directory.name):
            continue
        try:
            record = json.loads((directory / RESET_RECORD).read_text("utf-8"))
            set_aside = record["launches"]
        except (OSError, ValueError, KeyError, TypeError):
            set_aside = [
                snapshot.deployment_id
                for snapshot in list_snapshots(experiment_path, directory.name)
            ]
        original_id = SET_ASIDE_ID_PATTERN.sub("", directory.name)
        for launch in set_aside:
            launches[original_id, launch] = directory.name
    return launches


def check_exports_can_be_set_aside(experiment_path: Path | str) -> None:
    """Refuse a reset if nobody can tell which run the latest export is from."""
    latest = Path(experiment_path).resolve() / "exports" / "latest"
    if latest.exists() and _export_launch(latest) is None:
        raise RuntimeError(
            f"Cannot tell which run the export in {latest} is from, because its "
            "manifest.json is missing or damaged. Move that folder somewhere else, "
            "and try again."
        )


def _export_launch(export: Path) -> Optional[str]:
    """Return the deployment ID in the manifest of ``export``, if it has one."""
    try:
        manifest = json.loads((export / "manifest.json").read_text("utf-8"))
        return manifest.get("deployment_id")
    except (OSError, ValueError, AttributeError):
        return None


def move_set_aside_exports(experiment_path: Path | str) -> None:
    """Move exports of runs that were set aside to those runs' own folders.

    Commands that use the exports call this too, in case a reset was
    interrupted after it renamed the snapshot folder.
    """
    root = Path(experiment_path).resolve()
    launches = {launch: old for (_, launch), old in _launches_set_aside(root).items()}
    if not launches:
        return
    exports = root / "exports"
    for export in [exports / "latest", *sorted((exports / "history").glob("*"))]:
        old_id = launches.get(_export_launch(export))
        if old_id is None:
            continue
        target = exports / old_id / export.name
        if target.exists():
            target = exports / old_id / "history" / f"{export.name}-{uuid4().hex[:8]}"
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(export, target)


def set_aside_local_deployment(experiment_path: Path | str, local_id: str) -> str:
    """Move the snapshots and exports of ``local_id`` to an ID of their own.

    The new ID, such as ``gibbs-old-2026-12-31-1432``, works like any other. The
    original one no longer has any data, so the two can't be confused. The
    caller must first save and empty the local database, and hold
    :func:`snapshot_export_lock`.
    """
    root = Path(experiment_path).resolve()
    directory = snapshots_directory(root, local_id)
    stem = f"{local_id}-old-{datetime.now():%Y-%m-%d-%H%M}"
    old_id, attempt = stem, 1
    while (
        snapshots_directory(root, old_id).exists()
        or (root / "exports" / old_id).exists()
    ):
        attempt += 1
        old_id = f"{stem}-{attempt}"
    with file_lock(directory / ".snapshot.lock"):
        # An export records the ID in the database, which may be out of date.
        launches = {
            event.get("deployment_id")
            for event in load_deployment_events(root)
            if event.get("id") == local_id
            and not event.get("event", "").startswith("export.")
        }
        launches |= {snap.deployment_id for snap in list_snapshots(root, local_id)}
        launches -= {launch for id_, launch in _launches_set_aside(root)}
        launches.discard(None)
        _write_json_atomically(directory / RESET_RECORD, {"launches": sorted(launches)})
        os.rename(directory, snapshots_directory(root, old_id))
    move_set_aside_exports(root)
    record_deployment_event(root, "deploy.reset", local_id, set_aside_as=old_id)
    return old_id


def resolve_owner(
    owner: Optional[DatabaseOwner], experiment_path: Path | str
) -> Optional[DatabaseOwner]:
    """Return ``owner`` with the directory and ID that its run has now.

    The database keeps the ones from its launch. Since then, the directory may
    have been moved to ``experiment_path``, and a reset that didn't empty this
    database may have set the run aside. That happens to a second database, and
    to one that ``psynet load`` has filled.
    """
    if owner is None or not owner.managed:
        return owner
    path = Path(experiment_path).resolve()
    if owner.experiment_path != path and _launch_is_recorded(path, owner):
        owner = replace(owner, experiment_path=path)
    old_id = _launches_set_aside(owner.experiment_path).get(
        (owner.local_id, owner.deployment_id)
    )
    return owner if old_id is None else replace(owner, local_id=old_id)


def missing_asset_files(snapshot: Snapshot) -> tuple[list[str], int]:
    """Check that the asset files which a snapshot refers to are still there.

    Snapshots don't contain them. Only files in :class:`~psynet.asset.LocalStorage`
    are checked. A file of the wrong size counts as missing: losing power while
    it is written can leave part of it.

    Returns
    -------
    The names of the missing files, and the number of files checked.
    """
    missing, checked = [], 0
    csv.field_size_limit(sys.maxsize)
    with zipfile.ZipFile(snapshot.path) as archive:
        members = [name for name in archive.namelist() if name.endswith("/asset.csv")]
        for member in members:
            with archive.open(member) as file:
                for row in csv.DictReader(io.TextIOWrapper(file, "utf-8", newline="")):
                    storage = json.loads(row.get("storage") or "null") or {}
                    if (
                        storage.get("py/object") != "psynet.asset.LocalStorage"
                        or row.get("deposited") != "t"
                        or not row.get("host_path")
                    ):
                        continue
                    checked += 1
                    root = storage.get("_root") or "~/psynet-data/assets"
                    path = Path(root).expanduser() / row["host_path"]
                    size_mb = row.get("size_mb")
                    if not path.exists() or (
                        path.is_file()
                        and size_mb
                        and round(float(size_mb) * 1024 * 1024) != path.stat().st_size
                    ):
                        missing.append(row.get("export_path") or row["host_path"])
    return missing, checked


def _snapshot_from_files(path: Path) -> Snapshot:
    metadata_path = path.with_suffix(".json")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    created_at = metadata.get(
        "created_at",
        datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
    )
    return Snapshot(
        sequence=int(path.stem),
        path=path,
        metadata_path=metadata_path,
        created_at=created_at,
        reason=metadata.get("reason", "unknown"),
        deployment_id=metadata.get("deployment_id"),
        parent_sequence=metadata.get("parent_sequence"),
        participant_count=metadata.get("participant_count"),
        sha256=metadata.get("sha256"),
        max_response_id=metadata.get("max_response_id"),
        content_token=metadata.get("content_token"),
    )


def list_snapshots(experiment_path: Path | str, local_id: str) -> list[Snapshot]:
    """List completed snapshots in ascending sequence order."""
    directory = snapshots_directory(experiment_path, local_id)
    if not directory.exists():
        return []
    snapshots = []
    for path in directory.glob("*.zip"):
        if not path.stem.isdigit() or not path.with_suffix(".json").is_file():
            continue
        try:
            snapshot = _snapshot_from_files(path)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            continue
        if snapshot.sha256 is not None:
            snapshots.append(snapshot)
    return sorted(snapshots, key=lambda snapshot: snapshot.sequence)


def snapshot_problems(
    experiment_path: Path | str, local_id: str
) -> list[SnapshotProblem]:
    """Return incomplete snapshot pairs, including ones ``list_snapshots`` hides.

    A zip without metadata, metadata without a zip, unreadable metadata, or a
    missing checksum is not a snapshot that can be resumed. Callers that would
    otherwise fall back to an older archive must fail closed instead.
    """
    directory = snapshots_directory(experiment_path, local_id)
    if not directory.exists():
        return []
    stems = {
        path.stem
        for path in directory.iterdir()
        if path.suffix in {".zip", ".json"} and path.stem.isdigit()
    }
    problems = []
    for stem in sorted(stems, key=int):
        if _removal_marker(directory / f"{stem}.zip").exists():
            continue
        sequence = int(stem)
        label = f"{sequence:06d}"
        archive = directory / f"{stem}.zip"
        metadata_path = directory / f"{stem}.json"
        if not archive.is_file():
            problems.append(
                SnapshotProblem(sequence, f"{label} has metadata but no archive")
            )
            continue
        if not metadata_path.is_file():
            problems.append(
                SnapshotProblem(sequence, f"{label} has an archive but no metadata")
            )
            continue
        try:
            snapshot = _snapshot_from_files(archive)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            problems.append(
                SnapshotProblem(sequence, f"{label} has unreadable metadata")
            )
            continue
        if snapshot.sha256 is None:
            problems.append(
                SnapshotProblem(sequence, f"{label} is missing its checksum")
            )
    return problems


def _newer_incomplete_snapshot(
    experiment_path: Path | str,
    local_id: str,
    latest: Optional[Snapshot],
) -> bool:
    """Return whether a broken snapshot is newer than the latest valid one."""
    latest_sequence = 0 if latest is None else latest.sequence
    return any(
        problem.sequence > latest_sequence
        for problem in snapshot_problems(experiment_path, local_id)
    )


def _archive_is_valid(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            return archive.testzip() is None and any(
                name.endswith(".csv") for name in archive.namelist()
            )
    except (OSError, zipfile.BadZipFile):
        return False


def snapshot_is_valid(snapshot: Snapshot) -> bool:
    """Return whether a snapshot archive is readable and matches its checksum."""
    if snapshot.sha256 is None or not _archive_is_valid(snapshot.path):
        return False
    return snapshot.sha256 == _sha256(snapshot.path)


def _next_snapshot_sequence(directory: Path) -> int:
    sequences = [
        int(path.stem)
        for pattern in ("*.zip", "*.json")
        for path in directory.glob(pattern)
        if path.stem.isdigit()
    ]
    return max(sequences, default=0) + 1


def _snapshot_parent(
    snapshots: list[Snapshot],
    deployment_id: Optional[str],
    resumed_from: Optional[int],
) -> Optional[int]:
    current_launch = [
        snapshot.sequence
        for snapshot in snapshots
        if deployment_id is not None and snapshot.deployment_id == deployment_id
    ]
    if current_launch:
        return max(current_launch)
    return resumed_from


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json_atomically(path: Path, content: dict) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.partial")
    try:
        temporary.write_text(
            json.dumps(content, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.chmod(0o600)
        with temporary.open("rb") as file:
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def create_snapshot(
    experiment_path: Path | str,
    local_id: str,
    reason: str,
    deployment_id: Optional[str],
    resumed_from: Optional[int] = None,
    *,
    exporter: Optional[Callable[[Path], Union[DatabaseExport, Optional[int]]]] = None,
) -> Snapshot:
    """Create and record one atomic database recovery snapshot."""
    validate_local_id(local_id)
    root = Path(experiment_path).resolve()
    if not root.is_dir():
        # Recreating it would leave the data where nobody looks for it, and the
        # next launch from the new location would resume an older snapshot.
        raise RuntimeError(
            f"Cannot save a snapshot: the experiment directory {root} no longer "
            "exists. The data is still in the local database. If you renamed or "
            f"moved the directory, run psynet deploy local --id {local_id} in its "
            "new location to save it."
        )
    # A server that outlived a reset must not save under the new run's ID.
    local_id = _launches_set_aside(root).get((local_id, deployment_id), local_id)
    directory = snapshots_directory(root, local_id)
    directory.mkdir(parents=True, exist_ok=True)
    # Experiments made before this feature have a .gitignore without it.
    ignore_in_git(directory.parent, "*")
    exporter = exporter or export_database_snapshot

    with file_lock(directory / ".snapshot.lock"):
        if (local_id, deployment_id) in _launches_set_aside(root):
            raise RuntimeError(
                f"Cannot save a snapshot: '{local_id}' has just been reset."
            )
        snapshots = list_snapshots(root, local_id)
        sequence = _next_snapshot_sequence(directory)
        stem = f"{sequence:06d}"
        path = directory / f"{stem}.zip"
        metadata_path = directory / f"{stem}.json"
        temporary = directory / f".{stem}.{uuid4().hex}.zip.partial"
        descriptor = os.open(
            temporary,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
        os.close(descriptor)
        parent_sequence = _snapshot_parent(snapshots, deployment_id, resumed_from)
        started_at = datetime.now(timezone.utc)
        published = False
        try:
            exported = exporter(temporary)
            participant_count, max_response_id, content_token = _export_counts(exported)
            if not _archive_is_valid(temporary):
                raise RuntimeError("Snapshot exporter produced an invalid archive.")
            checksum = _sha256(temporary)
            os.replace(temporary, path)
            path.chmod(0o600)
            metadata = {
                "schema_version": 1,
                "id": local_id,
                "sequence": sequence,
                "created_at": utc_now(),
                "reason": reason,
                "deployment_id": deployment_id,
                "parent_sequence": parent_sequence,
                "participant_count": participant_count,
                "max_response_id": max_response_id,
                "content_token": content_token,
                "sha256": checksum,
            }
            _write_json_atomically(metadata_path, metadata)
            published = True
        except BaseException as error:
            # KeyboardInterrupt and SystemExit are not Exception. A second
            # Ctrl-C during the copy must not leave a numbered zip without
            # metadata, or the next resume refuses to start.
            if not published:
                temporary.unlink(missing_ok=True)
                path.unlink(missing_ok=True)
                metadata_path.unlink(missing_ok=True)
            message = (
                str(error)
                if isinstance(error, Exception)
                else "Snapshot was interrupted before its metadata was published."
            )
            record_deployment_event(
                root,
                "snapshot.failed",
                local_id,
                reason=reason,
                deployment_id=deployment_id,
                error=message,
            )
            raise

    duration = (datetime.now(timezone.utc) - started_at).total_seconds()
    record_deployment_event(
        root,
        "snapshot.succeeded",
        local_id,
        sequence=sequence,
        reason=reason,
        deployment_id=deployment_id,
        parent_sequence=parent_sequence,
        participant_count=participant_count,
        sha256=checksum,
        max_response_id=max_response_id,
        content_token=content_token,
        duration_seconds=round(duration, 3),
    )
    return _snapshot_from_files(path)


def _removal_marker(archive: Path) -> Path:
    """Return the file that marks a snapshot as being removed."""
    return archive.with_suffix(".removed")


def _finish_removal(archive: Path) -> None:
    archive.unlink(missing_ok=True)
    _removal_marker(archive).unlink()


def remove_old_snapshots(
    experiment_path: Path | str, local_id: str, keep: int
) -> list[int]:
    """Remove old snapshots and return their sequence numbers.

    Keeps the latest ``keep`` snapshots and the last one of every launch; 0
    keeps all of them. Later snapshots of a launch contain the data of earlier
    ones, so removing those only gives up the option of going back to that
    moment. If a launch's last snapshot is damaged, its other snapshots are
    kept too, as are snapshots that don't say which launch they belong to, and
    any with more data than the last one. ``psynet load`` can cause that.
    """
    directory = snapshots_directory(experiment_path, local_id)
    if keep <= 0 or not directory.exists():
        return []
    removed = []
    with file_lock(directory / ".snapshot.lock"):
        # Archive and metadata can't be deleted in one step, and half a pair
        # blocks resuming. Renaming the metadata marks the pair, so that a
        # removal that was interrupted is recognized and finished here.
        for marker in directory.glob("*.removed"):
            _finish_removal(marker.with_suffix(".zip"))
        snapshots = list_snapshots(experiment_path, local_id)
        last_of_launch = {snapshot.deployment_id: snapshot for snapshot in snapshots}
        intact = {}
        for snapshot in snapshots[:-keep]:
            launch = snapshot.deployment_id
            last = last_of_launch[launch]
            if (
                launch is None
                or snapshot == last
                or (snapshot.participant_count or 0) > (last.participant_count or 0)
                or (snapshot.max_response_id or 0) > (last.max_response_id or 0)
            ):
                continue
            if launch not in intact:
                intact[launch] = snapshot_is_valid(last)
            if intact[launch]:
                os.replace(snapshot.metadata_path, _removal_marker(snapshot.path))
                _finish_removal(snapshot.path)
                removed.append(snapshot.sequence)
    if removed:
        record_deployment_event(
            experiment_path, "snapshot.removed", local_id, sequences=removed
        )
    return removed


def choose_snapshot(
    experiment_path: Path | str,
    local_id: str,
    requested: Optional[str] = None,
    *,
    console: Optional[Console] = None,
) -> Optional[Snapshot]:
    """Select a snapshot explicitly or interactively, defaulting to the latest.

    Returns ``None`` to start with a new database: when there are no snapshots,
    or when the user asks for it.
    """
    if requested == "none":
        return None
    problems = snapshot_problems(experiment_path, local_id)
    if problems:
        details = "; ".join(problem.message for problem in problems)
        raise ValueError(
            f"Local deployment '{local_id}' has incomplete snapshots ({details}). "
            "Repair or remove them before resuming; refusing to start from an "
            "older archive. To start with a new database, pass --snapshot none."
        )
    snapshots = list_snapshots(experiment_path, local_id)
    if not snapshots:
        if requested is not None:
            raise ValueError(
                f"Snapshot {requested} does not exist for ID '{local_id}'."
            )
        return None

    by_sequence = {snapshot.sequence: snapshot for snapshot in snapshots}
    selected = None
    if requested is not None:
        if requested == "latest":
            selected = snapshots[-1]
        else:
            try:
                sequence = int(requested)
            except ValueError as error:
                raise ValueError(
                    "Snapshot must be 'latest', 'none' or a sequence number."
                ) from error
            if sequence not in by_sequence:
                raise ValueError(
                    f"Snapshot {sequence} does not exist for ID '{local_id}'."
                )
            selected = by_sequence[sequence]
    elif not sys.stdin.isatty():
        selected = snapshots[-1]
    else:
        console = console or Console()
        recent = list(reversed(snapshots[-10:]))
        table = Table(title=f"Snapshots for local deployment '{local_id}'")
        table.add_column("Choice", justify="right")
        table.add_column("Snapshot")
        table.add_column("Created")
        table.add_column("Reason")
        table.add_column("Participants", justify="right")
        for choice, snapshot in enumerate(recent, start=1):
            table.add_row(
                str(choice),
                f"{snapshot.sequence:06d}",
                snapshot.created_at,
                snapshot.reason,
                ""
                if snapshot.participant_count is None
                else str(snapshot.participant_count),
            )
        table.add_row("0", "reset", "", "new database", "")
        console.print(table)
        choice = IntPrompt.ask(
            "Resume from",
            choices=[str(index) for index in range(len(recent) + 1)],
            default=1,
            console=console,
        )
        if choice == 0:
            return None
        selected = recent[choice - 1]

    if not snapshot_is_valid(selected):
        raise ValueError(
            f"Snapshot {selected.sequence} for ID '{local_id}' is corrupt or incomplete."
        )
    return selected


def _export_counts(
    exported,
) -> tuple[Optional[int], Optional[int], Optional[str]]:
    """Return participant count, response watermark, and content token."""
    if isinstance(exported, DatabaseExport):
        return (
            exported.participant_count,
            exported.max_response_id,
            exported.content_token,
        )
    return exported, None, None


def _public_table_names(cursor) -> list[str]:
    cursor.execute(
        "SELECT tablename FROM pg_catalog.pg_tables "
        "WHERE schemaname = 'public' ORDER BY tablename"
    )
    return [row[0] for row in cursor.fetchall()]


def _content_token(cursor, tables: list[str]) -> str:
    """Fingerprint every public table inside the caller's transaction.

    ``count(*)`` plus ``sum(hashtext(xmin))`` changes when a row is inserted,
    updated, or deleted, including tables other than ``response``.
    """
    from psycopg2 import sql

    lines = []
    for table in tables:
        cursor.execute(
            sql.SQL(
                "SELECT count(*)::bigint, "
                "COALESCE(sum(hashtext(xmin::text)::bigint), 0) FROM {}"
            ).format(sql.Identifier(table))
        )
        count, checksum = cursor.fetchone()
        lines.append(f"{table}:{int(count)}:{int(checksum)}")
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _connect(db_url: str, *, statement_timeout_seconds: int):
    import psycopg2

    timeout_ms = int(statement_timeout_seconds * 1000)
    lock_timeout_ms = int(DATABASE_READ_TIMEOUT_SECONDS * 1000)
    return psycopg2.connect(
        dsn=db_url,
        connect_timeout=DATABASE_READ_TIMEOUT_SECONDS,
        options=f"-c statement_timeout={timeout_ms} -c lock_timeout={lock_timeout_ms}",
    )


def _wait_callback_installed() -> bool:
    """Return whether psycopg2 would reject ``COPY`` in this process.

    The dev server and gunicorn install a gevent wait callback. ``copy_expert``
    raises ``ProgrammingError`` until that callback is removed, and removing it
    blocks every other database wait in the process for the whole dump.
    """
    import psycopg2.extensions

    return psycopg2.extensions.get_wait_callback() is not None


def export_database_snapshot(
    destination: Path, db_url: Optional[str] = None
) -> DatabaseExport:
    """Write a consistent Dallinger-compatible CSV database archive.

    When this process has a psycopg2 wait callback, the copy runs in a fresh
    interpreter. That process is not monkey-patched, so ``COPY`` succeeds and
    the web server keeps serving during the dump.
    """
    if db_url is None:
        from dallinger import db

        db_url = db.db_url
    destination = Path(destination)
    if _wait_callback_installed():
        return _export_database_snapshot_subprocess(destination, db_url)
    return _export_database_snapshot_in_process(destination, db_url)


def _export_database_snapshot_subprocess(
    destination: Path, db_url: str
) -> DatabaseExport:
    """Copy the database from an interpreter that has no wait callback."""
    completed = subprocess.run(
        [sys.executable, "-m", "psynet.local_deployment"],
        input=json.dumps(
            {"destination": str(destination), "db_url": db_url},
        ),
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip() or "Snapshot export process failed."
        raise RuntimeError(detail[:500])
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("Snapshot export process returned invalid JSON.") from error
    return DatabaseExport(
        int(payload["participant_count"]),
        int(payload["max_response_id"]),
        payload.get("content_token"),
    )


def _export_snapshot_subprocess_main() -> None:
    """Entry point for ``python -m psynet.local_deployment``."""
    try:
        payload = json.loads(sys.stdin.read())
        exported = _export_database_snapshot_in_process(
            Path(payload["destination"]),
            payload["db_url"],
        )
    except Exception as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1) from error
    json.dump(
        {
            "participant_count": exported.participant_count,
            "max_response_id": exported.max_response_id,
            "content_token": exported.content_token,
        },
        sys.stdout,
    )
    sys.stdout.write("\n")


def _export_database_snapshot_in_process(
    destination: Path, db_url: Optional[str] = None
) -> DatabaseExport:
    """Write the archive in this process. Callers must not have a wait callback."""
    from psycopg2 import sql

    if db_url is None:
        from dallinger import db

        db_url = db.db_url

    connection = _connect(
        db_url, statement_timeout_seconds=SNAPSHOT_STATEMENT_TIMEOUT_SECONDS
    )
    try:
        connection.set_session(
            isolation_level="REPEATABLE READ",
            readonly=True,
            autocommit=False,
        )
        cursor = connection.cursor()
        tables = _public_table_names(cursor)
        if "experiment" not in tables:
            raise RuntimeError(
                "The local database does not contain a PsyNet experiment."
            )

        participant_count = 0
        if "participant" in tables:
            cursor.execute("SELECT count(*) FROM participant")
            participant_count = cursor.fetchone()[0]

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            data_directory = root / "data"
            data_directory.mkdir()
            for table in tables:
                path = data_directory / f"{table}.csv"
                statement = sql.SQL("COPY {} TO STDOUT WITH CSV HEADER").format(
                    sql.Identifier(table)
                )
                with path.open("w", encoding="utf-8", newline="") as file:
                    cursor.copy_expert(statement.as_string(connection), file)
            max_response_id = 0
            if "response" in tables:
                cursor.execute("SELECT COALESCE(MAX(id), 0) FROM response")
                row = cursor.fetchone()
                max_response_id = int(row[0]) if row and row[0] is not None else 0
            content_token = _content_token(cursor, tables)
            (root / "experiment_id.md").write_text("local", encoding="utf-8")
            with zipfile.ZipFile(
                destination, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
            ) as archive:
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        archive.write(path, path.relative_to(root))
        connection.rollback()
        return DatabaseExport(participant_count, max_response_id, content_token)
    finally:
        connection.close()


def read_response_watermark(db_url: Optional[str] = None) -> Optional[int]:
    """Return the highest ``response.id``, or ``0`` if the table is empty.

    Returns ``None`` when the watermark cannot be read, so callers can fail
    closed instead of treating an unknown database as unchanged.
    """
    import psycopg2

    if db_url is None:
        from dallinger import db

        db_url = db.db_url
    try:
        connection = psycopg2.connect(
            dsn=db_url,
            connect_timeout=DATABASE_READ_TIMEOUT_SECONDS,
            options=(
                f"-c statement_timeout={int(DATABASE_READ_TIMEOUT_SECONDS * 1000)} "
                f"-c lock_timeout={int(DATABASE_READ_TIMEOUT_SECONDS * 1000)}"
            ),
        )
    except Exception:
        logger.warning("Could not read response watermark from the local database.")
        return None
    try:
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT COALESCE(MAX(id), 0) FROM response")
        except psycopg2.errors.UndefinedTable:
            connection.rollback()
            return 0
        except (psycopg2.errors.QueryCanceled, psycopg2.errors.LockNotAvailable):
            connection.rollback()
            logger.warning("Timed out reading response watermark.")
            return None
        row = cursor.fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    except Exception:
        logger.warning("Could not read response watermark from the local database.")
        return None
    finally:
        connection.close()


def read_database_content_token(db_url: Optional[str] = None) -> Optional[str]:
    """Return a fingerprint of the public tables, or ``None`` if it cannot be read.

    ``None`` means callers must not treat the database as unchanged.
    """
    import psycopg2

    if db_url is None:
        from dallinger import db

        db_url = db.db_url
    try:
        connection = _connect(
            db_url, statement_timeout_seconds=DATABASE_READ_TIMEOUT_SECONDS
        )
    except Exception:
        logger.warning("Could not read the local database content token.")
        return None
    try:
        cursor = connection.cursor()
        try:
            tables = _public_table_names(cursor)
            if "experiment" not in tables:
                return None
            return _content_token(cursor, tables)
        except (psycopg2.errors.QueryCanceled, psycopg2.errors.LockNotAvailable):
            connection.rollback()
            logger.warning("Timed out reading the local database content token.")
            return None
    except Exception:
        logger.warning("Could not read the local database content token.")
        return None
    finally:
        connection.close()


def other_database_sessions() -> int:
    """Return how many other connections to the current database are open.

    Connections in this process's own pool are closed first. Returns 0 if the
    database cannot be reached, because then nothing else uses it either.
    """
    import psycopg2
    from dallinger import db

    db.engine.dispose()
    try:
        connection = _connect(
            current_database_url(),
            statement_timeout_seconds=DATABASE_READ_TIMEOUT_SECONDS,
        )
    except psycopg2.OperationalError as error:
        logger.warning("Could not check who is using the database: %s", error)
        return 0
    try:
        with connection.cursor() as cursor:
            # PostgreSQL's own background workers have no user name.
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND usename IS NOT NULL "
                "AND pid <> pg_backend_pid()"
            )
            return cursor.fetchone()[0]
    finally:
        connection.close()


def read_database_owner(db_url: Optional[str] = None) -> Optional[DatabaseOwner]:
    """Read managed local-deployment identity from the current PostgreSQL database.

    Returns ``None`` when the database holds no experiment, and
    ``UNREADABLE_DATABASE_OWNER`` when one is present but its identity cannot be
    read. This runs before every local launch, so a leftover backend holding
    locks, or unexpected table contents, must not hang or crash the launch;
    callers treat an unreadable database as unmanaged, which keeps managed
    deployments from overwriting it without ``--adopt-existing``.
    """
    import psycopg2

    if db_url is None:
        from dallinger import db

        db_url = db.db_url
    connection = psycopg2.connect(
        dsn=db_url,
        connect_timeout=DATABASE_READ_TIMEOUT_SECONDS,
        options=(
            f"-c statement_timeout={int(DATABASE_READ_TIMEOUT_SECONDS * 1000)} "
            f"-c lock_timeout={int(DATABASE_READ_TIMEOUT_SECONDS * 1000)}"
        ),
    )
    try:
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT vars FROM experiment")
        except psycopg2.errors.UndefinedTable:
            connection.rollback()
            return None
        except (psycopg2.errors.QueryCanceled, psycopg2.errors.LockNotAvailable):
            connection.rollback()
            logger.warning(
                "Timed out reading local deployment metadata; another process may "
                "still be using the local database. Treating it as unmanaged."
            )
            return UNREADABLE_DATABASE_OWNER
        rows = cursor.fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            logger.warning(
                "Expected one row in the experiment table, found %d. "
                "Treating the local database as unmanaged.",
                len(rows),
            )
            return UNREADABLE_DATABASE_OWNER
        try:
            variables = unserialize(rows[0][0])
        except Exception as error:
            logger.warning(
                "Could not read local deployment metadata (%s). "
                "Treating the local database as unmanaged.",
                error,
            )
            return UNREADABLE_DATABASE_OWNER
        if not isinstance(variables, dict):
            logger.warning(
                "Local deployment metadata has unexpected type %s. "
                "Treating the local database as unmanaged.",
                type(variables).__name__,
            )
            return UNREADABLE_DATABASE_OWNER
        experiment_path = variables.get("local_experiment_path")
        needed = variables.get("local_snapshot_needed_on_shutdown")
        owner = DatabaseOwner(
            local_id=variables.get("local_deployment_id"),
            experiment_path=Path(experiment_path).resolve()
            if experiment_path
            else None,
            deployment_id=variables.get("deployment_id"),
            label=variables.get("label"),
            snapshot_needed_on_shutdown=True if needed is None else bool(needed),
        )
        return owner
    finally:
        connection.close()


def current_database_url() -> str:
    """Return the URL of the database that this process uses and may reset."""
    from dallinger.db import corrected_db_url, db_url_default

    return corrected_db_url(os.environ.get("DATABASE_URL", db_url_default))


def database_identity(url: str) -> str:
    """Return ``host:port/name`` of the PostgreSQL database that ``url`` points to.

    Several URLs can name one database, so locks and process checks compare
    this instead of the URL. It leaves out the user and password, fills in the
    default port, and treats every way of reaching this computer (no host,
    ``localhost``, a loopback address or a Unix socket) as ``localhost``. A
    URL that PostgreSQL can't parse is its own identity.
    """
    import psycopg2
    from dallinger.db import corrected_db_url
    from psycopg2.extensions import parse_dsn

    url = corrected_db_url(url)
    try:
        parts = parse_dsn(url)
    except psycopg2.ProgrammingError:
        return url
    host = (parts.get("hostaddr") or parts.get("host") or "").lower()
    if host in {"", "localhost", "127.0.0.1", "::1"} or host.startswith("/"):
        host = "localhost"
    # PostgreSQL connects to the database named after the user by default.
    name = parts.get("dbname") or parts.get("user", "")
    return f"{host}:{parts.get('port') or 5432}/{name}"


def local_database_lock_path() -> Path:
    """Return the lock file that serializes local PostgreSQL access.

    One machine can host several databases. CI runs two tests at once, each
    with its own database, and they must not block each other. The same
    database is still shared across OS users, so the lock lives in ``/tmp``
    and its name is a hash of the :func:`database_identity`, which doesn't
    depend on how each user writes ``DATABASE_URL``.
    Tests and unusual hosts may override the path with
    ``PSYNET_LOCAL_DATABASE_LOCK``.

    ``flock`` stays on the inode. Age-based ``/tmp`` cleaning deletes the
    directory entry of a file that is not touched, and a later deploy can then
    lock a new inode while the original process still holds the old one. The
    holder refreshes the file's timestamp for as long as the lock is open.
    """
    override = os.environ.get("PSYNET_LOCAL_DATABASE_LOCK")
    if override:
        return Path(override)
    identity = database_identity(current_database_url())
    digest = hashlib.sha256(identity.encode()).hexdigest()[:16]
    return Path(f"/tmp/psynet-local-deployment-{digest}.lock")


def _read_lock_holder(path: Path) -> Optional[dict]:
    """Return the process currently described by ``path``, if readable."""
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    if not text:
        return None
    try:
        holder = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(holder, dict):
        return None
    return holder


def lock_access_error(lock_path: Path) -> RuntimeError:
    """Explain that the shared database lock file could not be opened."""
    return RuntimeError(
        f"Cannot access the local PsyNet database lock ({lock_path}). "
        "Another user may own it, or the file is not writable. "
        "If an experiment is running, stop it first; otherwise fix the "
        "lock file permissions."
    )


def concurrent_deployment_error(lock_path: Optional[Path] = None) -> RuntimeError:
    """Explain that another local experiment must be stopped before starting this one."""
    message = (
        "Another local PsyNet experiment is already running. "
        "Stop it first, then try again."
    )
    holder = _read_lock_holder(lock_path or local_database_lock_path())
    if holder:
        details = []
        if holder.get("id"):
            details.append(f"id {holder['id']}")
        if holder.get("experiment_path"):
            details.append(f"directory {holder['experiment_path']}")
        if holder.get("pid") is not None:
            details.append(f"pid {holder['pid']}")
        if details:
            message += " Running experiment: " + "; ".join(details) + "."
    return RuntimeError(message)


def _acquire_lock_file(path: Path, wait_seconds: float):
    """Acquire ``path``, waiting out a lock that a stopping deployment still holds."""
    deadline = time.monotonic() + wait_seconds
    waited = False
    replaced = 0
    while True:
        lock_context = file_lock(path, blocking=False, world_writable=True)
        try:
            return lock_context, lock_context.__enter__()
        except ReplacedLockFile:
            replaced += 1
            if replaced >= 5:
                raise RuntimeError(
                    f"The local PsyNet database lock ({path}) was removed or "
                    "replaced while acquiring it. Refusing to start."
                ) from None
            continue
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise
            if not waited:
                waited = True
                logger.info(
                    "The local database is locked by another PsyNet process; "
                    "waiting up to %.0fs in case it is shutting down.",
                    wait_seconds,
                )
            time.sleep(0.5)


def _refresh_lock_timestamp(file) -> None:
    """Update the lock inode's timestamps so age-based /tmp cleaning skips it."""
    try:
        os.utime(file.fileno())
    except OSError:
        logger.warning(
            "Could not refresh the local database lock timestamp.",
        )


def _maintain_lock_file(path: Path, file, stop: threading.Event) -> None:
    """Refresh a held lock file until ``stop`` is set.

    If the directory entry disappears, log it. Recreating the path would be a
    new inode, which would not carry this flock, so the holder cannot repair
    exclusion after an unlink. Keeping the timestamp fresh is what stops
    systemd-tmpfiles from removing the file during a long run.
    """
    while not stop.is_set():
        try:
            held = os.fstat(file.fileno())
        except OSError:
            return
        if held.st_nlink == 0:
            logger.error(
                "The local database lock %s was removed while this deployment "
                "still holds it. Another launch can reset PostgreSQL. Stop "
                "that launch.",
                path,
            )
        else:
            _refresh_lock_timestamp(file)
        if stop.wait(DATABASE_LOCK_REFRESH_SECONDS):
            return


@contextmanager
def local_database_lock(
    experiment_path: Path | str | None = None,
    local_id: Optional[str] = None,
    *,
    wait_seconds: float = DATABASE_LOCK_WAIT_SECONDS,
):
    """Serialize destructive access to the shared local PostgreSQL database."""
    global _database_lock_context, _database_lock_depth, _database_already_protected

    if local_id is not None:
        validate_local_id(local_id)
    path = local_database_lock_path()
    outermost = False
    maintainer = None
    stop_maintainer = None
    _database_lock_guard.acquire()
    try:
        if _database_lock_depth == 0:
            try:
                lock_context, file = _acquire_lock_file(path, wait_seconds)
            except BlockingIOError as error:
                raise concurrent_deployment_error(path) from error
            except PermissionError as error:
                raise lock_access_error(path) from error
            _database_lock_context = lock_context
            outermost = True
            stop_maintainer = threading.Event()
            maintainer = threading.Thread(
                target=_maintain_lock_file,
                args=(path, file, stop_maintainer),
                name="psynet-local-lock-refresh",
                daemon=True,
            )
            maintainer.start()
        _database_lock_depth += 1
        try:
            if outermost:
                file.seek(0)
                file.truncate()
                file.write(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "experiment_path": (
                                str(Path(experiment_path).resolve())
                                if experiment_path is not None
                                else None
                            ),
                            "id": local_id,
                        }
                    )
                )
                file.flush()
            yield
        finally:
            if _database_lock_depth > 0:
                _database_lock_depth -= 1
            if _database_lock_depth == 0 and _database_lock_context is not None:
                if stop_maintainer is not None:
                    stop_maintainer.set()
                if maintainer is not None:
                    maintainer.join(timeout=2)
                lock_context = _database_lock_context
                _database_lock_context = None
                _database_already_protected = False
                lock_context.__exit__(None, None, None)
    finally:
        _database_lock_guard.release()


def _describe_owner(owner: DatabaseOwner) -> str:
    """Return a parenthesised description of ``owner``, or an empty string."""
    details = []
    if owner.label:
        details.append(f"label {owner.label!r}")
    if owner.mode:
        details.append(f"mode {owner.mode}")
    if not owner.readable:
        details.append("identity unreadable")
    return f" ({', '.join(details)})" if details else ""


def snapshot_content_matches(
    latest: Optional[Snapshot], *, current_watermark: Optional[int]
) -> bool:
    """Return whether ``latest`` already contains the live database.

    No archive is not a match, even when ``response`` is still empty: other
    tables may already hold participants, trials, or assets. Any uncertainty
    (unreadable watermark, missing token, or a token mismatch) returns
    ``False``.
    """
    if (
        current_watermark is None
        or latest is None
        or latest.max_response_id is None
        or current_watermark > latest.max_response_id
        or not latest.content_token
    ):
        return False
    token = read_database_content_token()
    return token is not None and token == latest.content_token


def latest_snapshot_covers_owner(
    owner: DatabaseOwner, latest: Optional[Snapshot]
) -> bool:
    """Return whether ``latest`` already preserves ``owner``'s collected data."""
    if (
        latest is None
        or not snapshot_is_valid(latest)
        or latest.deployment_id != owner.deployment_id
    ):
        return False
    if not snapshot_content_matches(
        latest, current_watermark=read_response_watermark()
    ):
        return False
    if latest.reason in {"shutdown", "recovery-before-reset", "adopt-existing"}:
        return True
    # A finish snapshot is terminal only when nobody has started since.
    return (
        latest.reason == "participant_finished"
        and not owner.snapshot_needed_on_shutdown
    )


def protect_existing_database(
    requested_experiment_path: Path | str,
    requested_local_id: str,
    *,
    adopt_existing: bool = False,
    ignore_disposable: bool = False,
) -> Optional[Snapshot]:
    """Snapshot unsaved database state before a destructive local launch.

    A second call under the same ``local_database_lock`` is a no-op. ``deploy
    local`` already snapshotted or adopted before nested ``prepare`` runs.
    """
    global _database_already_protected

    if _database_lock_depth > 0 and _database_already_protected:
        return None
    snapshot = _protect_existing_database(
        requested_experiment_path,
        requested_local_id,
        adopt_existing=adopt_existing,
        ignore_disposable=ignore_disposable,
    )
    if _database_lock_depth > 0:
        _database_already_protected = True
    return snapshot


def _latest_snapshot(experiment_path: Path, local_id: str) -> Optional[Snapshot]:
    snapshots = list_snapshots(experiment_path, local_id)
    return snapshots[-1] if snapshots else None


def _adopt_database(
    experiment_path: Path, local_id: str, owner: DatabaseOwner
) -> Snapshot:
    """Save ``owner``'s database as the first snapshot of ``local_id``."""
    if list_snapshots(experiment_path, local_id):
        # The adopted data would become the snapshot that this ID resumes.
        raise RuntimeError(
            f"Local deployment '{local_id}' already has snapshots, so adopting the "
            f"local database{_describe_owner(owner)} would mix two sets of data. "
            "Run the command again with an --id that you haven't used yet."
        )
    record_deployment_event(
        experiment_path,
        "database.adopted",
        local_id,
        previous_label=owner.label,
    )
    snapshot = create_snapshot(
        experiment_path,
        local_id,
        reason="adopt-existing",
        deployment_id=owner.deployment_id,
    )
    _report_saved_database(snapshot, local_id)
    return snapshot


def _report_saved_database(snapshot: Snapshot, local_id: str) -> None:
    """Say where the previous data went, which may not be where the user expects."""
    Console().print(
        f"Saved the data in the local database as snapshot {snapshot.sequence:06d} "
        f"of local deployment '{local_id}', in {snapshot.path.parent}.",
        soft_wrap=True,
        markup=False,
        highlight=False,
    )


def _launch_is_recorded(experiment_path: Path, owner: DatabaseOwner) -> bool:
    """Return whether ``owner``'s launch started in ``experiment_path``.

    Later events don't show that: if the directory is renamed during the run,
    they can be written to a new directory at the old location.
    """
    return any(
        event.get("event") == "deploy.ready"
        and event.get("id") == owner.local_id
        and event.get("deployment_id") == owner.deployment_id
        for event in load_deployment_events(experiment_path)
    )


def database_belongs_to(
    owner: Optional[DatabaseOwner], experiment_path: Path | str, local_id: str
) -> bool:
    """Return whether the database holds ``local_id``, run from this directory."""
    path = Path(experiment_path).resolve()
    owner = resolve_owner(owner, path)
    return owner is not None and (owner.experiment_path, owner.local_id) == (
        path,
        local_id,
    )


def newer_data_is_saved(owner: DatabaseOwner) -> bool:
    """Return whether ``owner``'s data is an earlier snapshot, not its latest one.

    The study was then continued in another database, or ``psynet load`` has
    opened an earlier snapshot.
    """
    snapshots = list_snapshots(owner.experiment_path, owner.local_id)
    watermark = read_response_watermark()
    earlier = [
        snapshot
        for snapshot in snapshots[:-1]
        if snapshot.deployment_id == owner.deployment_id
        and snapshot.max_response_id == watermark
        and snapshot_is_valid(snapshot)
    ]
    if not earlier or snapshot_content_matches(
        snapshots[-1], current_watermark=watermark
    ):
        return False
    # Content tokens only recognize the database that the snapshot was made from.
    with tempfile.TemporaryDirectory() as directory:
        current = Path(directory) / "current.zip"
        export_database_snapshot(current)
        content = _archive_content(current)
    return content != _archive_content(snapshots[-1].path) and any(
        content == _archive_content(snapshot.path) for snapshot in earlier
    )


def _archive_content(path: Path) -> dict[str, int]:
    """Return the checksum of each table in a snapshot archive."""
    with zipfile.ZipFile(path) as archive:
        return {member.filename: member.CRC for member in archive.infolist()}


def _owner_directory_is_missing(owner: DatabaseOwner) -> bool:
    """Return whether ``owner``'s directory is gone, or is now a different one.

    Every launch first records that it was requested, so a directory with no
    trace of ``owner``'s launches is a new one at the location of the original.
    Other events don't count: an export there also records ``owner``'s ID.
    """
    path = owner.experiment_path
    return not path.exists() or not (
        any(
            event.get("event") in {"deploy.requested", "deploy.ready"}
            and event.get("id") == owner.local_id
            for event in load_deployment_events(path)
        )
        or list_snapshots(path, owner.local_id)
    )


def _protect_existing_database(
    requested_experiment_path: Path | str,
    requested_local_id: str,
    *,
    adopt_existing: bool = False,
    ignore_disposable: bool = False,
) -> Optional[Snapshot]:
    """Snapshot unsaved database state; callers must go through the public wrapper."""
    owner = read_database_owner()
    if owner is None:
        return None

    requested_path = Path(requested_experiment_path).resolve()
    if (
        owner.managed
        and not _launch_is_recorded(owner.experiment_path, owner)
        and _launch_is_recorded(requested_path, owner)
    ):
        # The event log moved with the directory, so this is its new location.
        # Snapshots don't show that: this launch may not have saved one yet.
        owner = replace(owner, experiment_path=requested_path)
    owner = resolve_owner(owner, owner.experiment_path) if owner.managed else owner
    directory_missing = owner.managed and _owner_directory_is_missing(owner)

    if (
        adopt_existing
        and owner.managed
        and not directory_missing
        and (owner.local_id, owner.experiment_path)
        != (requested_local_id, requested_path)
    ):
        # Ignoring the flag would start an empty study instead of the adopted one.
        raise RuntimeError(
            f"The data in the local database belongs to local deployment "
            f"'{owner.local_id}' in {owner.experiment_path}, so it can't be adopted. "
            f"To continue with it, run psynet deploy local --id {owner.local_id} in "
            "that directory. To start this experiment instead, leave out "
            "--adopt-existing; PsyNet saves the other data first."
        )

    if not owner.managed or directory_missing:
        # Unreadable identity may be a locked managed deployment; never discard
        # it just because this path ignores ordinary unmanaged leftovers.
        # ``ignore_disposable`` only skips debug/prepare databases.
        disposable = owner.disposable and not directory_missing
        if ignore_disposable and disposable:
            return None
        if disposable and not adopt_existing:
            Console().print(
                "Discarding the local database left by a previous "
                f"{owner.mode or 'preparation'} run."
            )
            return None
        # Adopted already, by a launch that stopped before the reset.
        if latest_snapshot_covers_owner(
            owner, _latest_snapshot(requested_path, requested_local_id)
        ):
            return None
        if not adopt_existing and directory_missing:
            raise RuntimeError(
                "The local database holds data from local deployment "
                f"'{owner.local_id}', whose directory was moved or deleted: "
                f"{owner.experiment_path}. If you renamed or moved the directory, "
                f"run psynet deploy local --id {owner.local_id} in its new location. "
                "If you deleted it, or that doesn't work, save the data by running "
                "psynet deploy local --id <new id> --adopt-existing in any "
                "experiment directory, with an ID that you haven't used yet. Add "
                "--snapshot none to start that experiment with a new database. If "
                "this is still the study's directory, but you deleted its data "
                f"folder, add --adopt-existing to your usual command (--id "
                f"{owner.local_id})."
            )
        if not adopt_existing:
            raise RuntimeError(
                "The local database contains an unmanaged PsyNet experiment"
                f"{_describe_owner(owner)}. Save it with "
                "psynet deploy local --id <id> --adopt-existing."
            )
        return _adopt_database(requested_path, requested_local_id, owner)

    if newer_data_is_saved(owner):
        # Saving it again would make it the snapshot that is resumed by default.
        return None
    latest = _latest_snapshot(owner.experiment_path, owner.local_id)
    # A newer torn archive must not be ignored in favour of an older valid one.
    if not _newer_incomplete_snapshot(
        owner.experiment_path, owner.local_id, latest
    ) and latest_snapshot_covers_owner(owner, latest):
        return None

    snapshot = create_snapshot(
        owner.experiment_path,
        owner.local_id,
        reason="recovery-before-reset",
        deployment_id=owner.deployment_id,
    )
    _report_saved_database(snapshot, owner.local_id)
    return snapshot


if __name__ == "__main__":
    _export_snapshot_subprocess_main()
