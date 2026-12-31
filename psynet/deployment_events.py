"""Append-only deployment history for PsyNet experiments.

Commands that have real cost or lasting effect (live deploy, sandbox, export,
destroy) append structured JSON lines to ``data/deployment-events.jsonl``.
Operators can attach ``--comment`` to those commands, add free-floating notes
with ``psynet comment``, and browse the log with ``psynet history``.

The JSONL schema is the integration surface for a future Dallinger provisioning
hook: one object per line with ``schema_version``, ``at``, and ``event``.
A crash mid-write is repaired on the next append by ending the incomplete line
before writing a new object.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

import click
from rich.console import Console
from rich.text import Text

logger = logging.getLogger("psynet")

_fallback_file_lock = threading.RLock()

# Shared with local deployment snapshots; lives here so ``local_deployment``
# can import it without a cycle.
LOCAL_ID_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")

DEFAULT_HISTORY_LIMIT = 50
_ERROR_DISPLAY_MAX = 120


def deployment_event_log(experiment_path: Path | str) -> Path:
    """Return the experiment's append-only deployment event log."""
    return Path(experiment_path).resolve() / "data" / "deployment-events.jsonl"


def utc_now() -> str:
    """Return a UTC timestamp suitable for event and snapshot metadata."""
    return (
        datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


def validate_local_id(value: str) -> str:
    """Validate and return a user-facing local deployment ID."""
    if not LOCAL_ID_PATTERN.fullmatch(value):
        raise ValueError(
            "Local deployment IDs must contain only lowercase letters, digits, "
            "and dashes, and must start and end with a letter or digit."
        )
    return value


class ReplacedLockFile(RuntimeError):
    """The lock path no longer names the inode that was opened."""


def _held_lock_matches_path(path: Path, file) -> bool:
    """Return whether ``path`` still refers to the inode behind ``file``."""
    try:
        held = os.fstat(file.fileno())
        current = os.stat(path)
    except OSError:
        return False
    return held.st_ino == current.st_ino and held.st_dev == current.st_dev


def _open_unfollowed_lock(path: Path):
    """Open ``path`` without following a final symlink component."""
    flags = os.O_RDWR | os.O_CREAT
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    try:
        fd = os.open(path, flags, 0o666)
    except OSError as error:
        if getattr(error, "errno", None) == errno.ELOOP:
            raise RuntimeError(
                "Refusing to follow a symlink at the local database lock path "
                f"({path})."
            ) from error
        raise
    try:
        return os.fdopen(fd, "a+")
    except Exception:
        os.close(fd)
        raise


@contextmanager
def file_lock(path: Path, *, blocking: bool = True, world_writable: bool = False):
    """Lock ``path`` for the duration of the context.

    ``world_writable`` is for the shared local-database lock in ``/tmp`` so
    every OS user on the machine can serialize PostgreSQL access. Those locks
    are opened with ``O_NOFOLLOW`` and ``fchmod`` so a symlink cannot retarget
    the chmod. Snapshot and history locks stay at the creating process's umask.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if world_writable:
        file = _open_unfollowed_lock(path)
        try:
            os.fchmod(file.fileno(), 0o666)
        except OSError:
            logger.warning("Could not make lock file world-writable: %s", path)
    else:
        file = path.open("a+")
    using_fallback = False
    try:
        try:
            import fcntl

            # Poll instead of blocking in flock: gevent cannot switch away from a
            # blocked flock, so a second waiter in the same web process would
            # stop the lock's holder from ever finishing.
            while True:
                try:
                    fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not blocking:
                        raise
                    time.sleep(0.1)
        except ImportError:
            # Native Windows is not a supported deployment host; this fallback
            # still serializes threads in environments without fcntl.
            _fallback_file_lock.acquire()
            using_fallback = True
        # flock follows the inode, not the path. If the directory entry was
        # replaced between open and lock, this fd does not exclude writers
        # that lock the new path.
        if (
            world_writable
            and not using_fallback
            and not _held_lock_matches_path(path, file)
        ):
            raise ReplacedLockFile(path)
        yield file
    finally:
        if using_fallback:
            _fallback_file_lock.release()
        else:
            import fcntl

            fcntl.flock(file.fileno(), fcntl.LOCK_UN)
        file.close()


def _write_all(descriptor: int, data: bytes) -> None:
    """Write ``data`` to ``descriptor``, raising if the write stalls."""
    remaining = memoryview(data)
    while remaining:
        written = os.write(descriptor, remaining)
        if written == 0:
            raise OSError("Failed to append deployment event.")
        remaining = remaining[written:]


def _terminate_incomplete_jsonl_tail(descriptor: int) -> bool:
    """End a partial last line so the next JSON object starts on a new line.

    Returns whether a newline was written.
    """
    size = os.fstat(descriptor).st_size
    if size == 0:
        return False
    if os.pread(descriptor, 1, size - 1) == b"\n":
        return False
    _write_all(descriptor, b"\n")
    return True


def ignore_in_git(directory: Path, *patterns: str) -> None:
    """Keep participant data in ``directory`` out of Git, whatever the experiment ignores.

    Writes ``directory/.gitignore`` unless there is one already.
    """
    try:
        with (directory / ".gitignore").open("x", encoding="utf-8") as file:
            file.write("".join(f"{pattern}\n" for pattern in patterns))
    except FileExistsError:
        pass
    except OSError as error:
        logger.warning("Could not write %s: %s", directory / ".gitignore", error)


def append_deployment_event(
    experiment_path: Path | str,
    event: str,
    local_id: Optional[str] = None,
    **details,
) -> dict:
    """Append one structured event to the experiment's deployment history.

    Raises ``OSError`` if the log cannot be written. Commands that do something
    besides logging use :func:`record_deployment_event` instead.
    """
    if local_id is not None:
        validate_local_id(local_id)
    payload = {
        "schema_version": 1,
        "at": utc_now(),
        "event": event,
    }
    if local_id is not None:
        payload["id"] = local_id
    payload.update({key: value for key, value in details.items() if value is not None})

    path = deployment_event_log(experiment_path)
    # Not ``parents=True``: that would recreate an experiment directory that was
    # renamed while its deployment was running.
    path.parent.mkdir(exist_ok=True)
    ignore_in_git(
        path.parent, "/.gitignore", f"/{path.name}", "/.deployment-events.lock"
    )
    line = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode()
    with file_lock(path.parent / ".deployment-events.lock"):
        descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_RDWR, 0o600)
        try:
            _terminate_incomplete_jsonl_tail(descriptor)
            _write_all(descriptor, line)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return payload


def record_deployment_event(
    experiment_path: Path | str,
    event: str,
    local_id: Optional[str] = None,
    **details,
) -> None:
    """Append an event, but only warn if the log cannot be written.

    A full disk or a read-only log must not stop a deployment or a snapshot,
    or replace the error that a ``*.failed`` event reports.
    """
    try:
        append_deployment_event(experiment_path, event, local_id, **details)
    except OSError as error:
        logger.warning("Failed to record deployment event %s: %s", event, error)


def command_argv() -> list[str]:
    """Return the current process argv for deployment-event context."""
    return redact_command_argv(list(sys.argv))


_SENSITIVE_CLI_OPTIONS = frozenset(
    {
        "--password",
        "--username",
        "--dashboard-password",
        "--token",
        "--api-key",
        "--api_key",
        "--secret",
    }
)


def redact_command_argv(argv: list) -> list[str]:
    """Return argv with known credential option values removed."""
    redacted: list[str] = []
    hide_next = False
    for part in argv:
        text = str(part)
        if hide_next:
            redacted.append("<redacted>")
            hide_next = False
            continue
        name, sep, value = text.partition("=")
        if name in _SENSITIVE_CLI_OPTIONS:
            if sep:
                redacted.append(f"{name}=<redacted>")
            else:
                redacted.append(text)
                hide_next = True
            continue
        redacted.append(text)
    return redacted


def normalize_comment(comment: Optional[str]) -> Optional[str]:
    """Return stripped comment text, or ``None`` when empty/absent."""
    if comment is None:
        return None
    text = comment.strip()
    return text or None


def option_comment(func):
    """Attach a shared ``--comment`` option for deployment-related commands."""
    return click.option(
        "--comment",
        default=None,
        help="Operator comment recorded in data/deployment-events.jsonl.",
    )(func)


def event_details(
    *, comment: Optional[str] = None, argv: Optional[list] = None, **extra
):
    """Build common deployment-event fields for a CLI action."""
    details = dict(extra)
    details["argv"] = redact_command_argv(
        list(argv) if argv is not None else command_argv()
    )
    normalized = normalize_comment(comment)
    if normalized is not None:
        details["comment"] = normalized
    return details


def load_deployment_events(
    experiment_path: Path | str,
    *,
    limit: Optional[int] = None,
) -> list[dict]:
    """Load deployment events oldest-first.

    ``limit`` keeps only the latest events. ``None`` or 0 loads all of them.
    """
    path = deployment_event_log(experiment_path)
    if not path.is_file():
        return []

    events: list[dict] = []
    raw = path.read_bytes()
    ends_with_newline = raw.endswith(b"\n")
    lines = raw.splitlines()
    for line_number, line in enumerate(lines, start=1):
        try:
            text = line.decode("utf-8").strip()
        except UnicodeDecodeError:
            logger.warning(
                "Skipping malformed deployment event at %s:%s", path, line_number
            )
            events.append(
                {
                    "schema_version": 1,
                    "event": "log.truncated",
                    "error": f"Truncated event at {path}:{line_number}",
                }
            )
            continue
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            is_truncated_tail = line_number == len(lines) and not ends_with_newline
            if is_truncated_tail:
                logger.warning(
                    "Deployment event log %s ends with a truncated line", path
                )
            else:
                logger.warning(
                    "Skipping malformed deployment event at %s:%s", path, line_number
                )
            events.append(
                {
                    "schema_version": 1,
                    "event": "log.truncated",
                    "error": f"Truncated event at {path}:{line_number}",
                }
            )
            continue
        if not isinstance(payload, dict):
            logger.warning(
                "Skipping non-object deployment event at %s:%s", path, line_number
            )
            continue
        events.append(payload)

    return events[-limit:] if limit else events


def event_subject(event: dict) -> str:
    """Return a short subject line for an event (id, app, server, …)."""
    parts = []
    for key in ("id", "app", "server", "target", "mode"):
        value = event.get(key)
        if value:
            parts.append(f"{key}={value}")
    return " ".join(parts)


def event_detail(event: dict) -> Text:
    """Return Rich detail text for an event row."""
    name = str(event.get("event", ""))
    if name == "comment":
        text = Text()
        text.append("✎ ", style="bold magenta")
        text.append(str(event.get("text", "")), style="bold magenta")
        author = event.get("author")
        if author:
            text.append(f"  ({author})", style="dim magenta")
        return text

    pieces: list[str] = []
    comment = event.get("comment")
    if comment:
        pieces.append(f'"{comment}"')
    error = event.get("error")
    if error:
        error_text = str(error)
        if len(error_text) > _ERROR_DISPLAY_MAX:
            error_text = error_text[: _ERROR_DISPLAY_MAX - 1] + "…"
        pieces.append(f"error={error_text}")
    for key in (
        "snapshot",
        "sequence",
        "sequences",
        "set_aside_as",
        "path",
        "deployment_id",
        "reason",
    ):
        value = event.get(key)
        if value is not None and value != "":
            pieces.append(f"{key}={value}")
    detail = "; ".join(pieces)
    if name.endswith(".failed") or error:
        return Text(detail, style="bold red")
    if comment:
        return Text(detail, style="magenta")
    return Text(detail)


def _event_style(event: dict) -> str:
    name = str(event.get("event", ""))
    if name == "comment":
        return "bold magenta"
    if name.endswith(".failed"):
        return "bold red"
    if name.endswith(".succeeded") or name.endswith(".stopped"):
        return "green"
    if name.endswith(".requested"):
        return "cyan"
    return ""


def render_deployment_history(
    events: Iterable[dict],
    *,
    console: Optional[Console] = None,
    title: str = "Deployment history",
) -> None:
    """Print a Rich timeline of deployment events."""
    console = console or Console()
    rows = list(events)
    if not rows:
        console.print(
            "No deployment events yet. "
            "Live deploy, sandbox, export, destroy, and comment commands "
            "append to data/deployment-events.jsonl."
        )
        return

    console.print(Text(title, style="bold italic"))
    for event in rows:
        name = str(event.get("event", ""))
        when = str(event.get("at", ""))
        subject = event_subject(event)
        header = Text()
        header.append(when, style="dim")
        header.append("  ")
        header.append(name, style=_event_style(event))
        if subject:
            header.append("  ")
            header.append(subject, style="dim")
        console.print(header)
        detail = event_detail(event)
        if detail.plain:
            indented = Text("  ")
            indented.append(detail)
            console.print(indented)


TYPE_FILTERS = ("all", "failures", "comments", "succeeded")
COMMAND_FILTERS = (
    "all",
    "deploy",
    "sandbox",
    "export",
    "destroy",
    "snapshot",
    "comment",
)


def event_command_family(event: dict) -> str:
    """Return the command family for filtering (deploy, export, comment, …)."""
    name = str(event.get("event", ""))
    if name == "comment":
        return "comment"
    if "." in name:
        return name.split(".", 1)[0]
    argv = event.get("argv") or []
    if len(argv) >= 2 and argv[0].endswith("psynet"):
        return str(argv[1])
    return name or "other"


def filter_deployment_events(
    events: Iterable[dict],
    *,
    type_filter: str = "all",
    command_filter: str = "all",
) -> list[dict]:
    """Filter deployment events by outcome type and command family."""
    rows = []
    for event in events:
        name = str(event.get("event", ""))
        if type_filter == "failures" and not name.endswith(".failed"):
            continue
        if type_filter == "comments" and name != "comment" and not event.get("comment"):
            continue
        if type_filter == "succeeded" and not (
            name.endswith(".succeeded") or name.endswith(".stopped")
        ):
            continue
        if command_filter != "all" and event_command_family(event) != command_filter:
            continue
        rows.append(event)
    return rows


def browse_deployment_history(
    events: Iterable[dict],
    *,
    console: Optional[Console] = None,
    title: str = "Deployment history",
) -> None:
    """Browse deployment events in an interactive Textual TUI.

    Falls back to the static timeline when stdin/stdout are not interactive or
    Textual is unavailable.
    """
    console = console or Console()
    all_events = list(events)
    if not all_events:
        render_deployment_history(all_events, console=console)
        return

    stdin = getattr(sys, "stdin", None)
    interactive = False
    if stdin is not None and console.is_terminal:
        try:
            interactive = stdin.isatty()
        except (AttributeError, ValueError, OSError):
            interactive = False
    if not interactive:
        render_deployment_history(all_events, console=console, title=title)
        return

    try:
        from psynet.deployment_history_app import run_deployment_history_app
    except ImportError:
        console.print(
            "[yellow]Install the experiment extra (including textual) "
            "for interactive history; showing a static timeline instead.[/yellow]"
        )
        render_deployment_history(all_events, console=console, title=title)
        return

    run_deployment_history_app(all_events, title=title)
