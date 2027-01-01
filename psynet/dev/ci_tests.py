"""Run PsyNet's CI test suite in balanced shards with parallel slots.

CI splits the suite (demo experiment directories plus ``tests/isolated``
files) across several GitLab jobs ("shards"). Each item runs in its own pytest
process because experiments cannot be fully unloaded within one session.

Two things make this faster than running items one after another:

- **Balanced shards.** Items are assigned with the longest-processing-time
  rule using the durations recorded in :data:`DURATIONS_PATH`, so no shard
  is stuck with several of the slowest tests. Items without a recorded
  duration get the median for their kind.
- **Slots.** A shard can run several items at once. Each slot is a separate
  local PsyNet environment: its own Postgres database, Redis server, web
  port and Dallinger develop directory. A Redis server (not just a database
  number) is needed because Redis pub/sub channels are shared across
  database numbers. In CI, slot 0 uses the caller's environment, so
  ``--slots 1`` behaves like a plain serial run. Outside CI, slot 0 is
  isolated too (see :mod:`psynet.isolated_environment`), so that stopping
  the run removes every slot's services.

Items that share an experiment directory are serialized by
:func:`psynet.testing.locks.experiment_directory_lock`.

The Playwright jobs reuse the same balancing: ``playwright-files`` prints the
spec files for one shard, because Playwright's own ``--shard`` splits by test
count, and a single spec of 40 sub-second layout tests then fills a shard.
Playwright durations are keyed ``<spec>::<mode>`` since the default and
legacy jobs select different tests from the same files. They come from the
chromium jobs only; shards of the other browser projects reuse them.

Refresh the durations after the suite changes noticeably with
``psynet dev ci update-test-durations``, passing the ``ci_durations_*.json``
artifacts written by ``run-tests`` and the ``playwright-*-junit.xml`` reports.
"""

import heapq
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

import click

from psynet.isolated_environment import (
    IsolatedEnvironment,
    IsolationError,
    should_isolate,
)
from psynet.testing.locks import HELD_LOCK_ENV_VAR, experiment_directory_lock
from psynet.utils import get_psynet_root, list_experiment_dirs, list_isolated_tests

DURATIONS_PATH = Path("ci/test_durations.json")
PLAYWRIGHT_DIR = Path("tests/playwright")

_COMMON_PYTEST_ARGS = [
    "-Werror",
    "-W",
    "ignore:color, on_color and attrs are not supported when output stream is not a TTY:UserWarning:yaspin.core",
    # Importing Dallinger raises these while pytest loads PsyNet's plugin,
    # where pytest 9.2 applies -Werror. Dallinger still uses SQLAlchemy 1.4
    # APIs, and imports the deprecated pythonjsonlogger.jsonlogger module.
    "-W",
    "ignore::sqlalchemy.exc.MovedIn20Warning",
    "-W",
    "ignore:pythonjsonlogger.jsonlogger has been moved:DeprecationWarning",
    "-q",
    "-o",
    "log_cli=False",
    "--chrome",
]
# The custom_network_filter deprecation is ignored until psynet-step migrates
# to custom_chain_filter (https://github.com/pmcharrison/STEP/pull/5).
_DEMO_PYTEST_ARGS = [
    "-W",
    "ignore:custom_network_filter is deprecated:DeprecationWarning",
    # psynet-step also uses these names from before PsyNet 15.
    "-W",
    "ignore:ImitationChainNetwork has been renamed:FutureWarning",
    "-W",
    "ignore:network_class has been renamed:FutureWarning",
    "-W",
    "ignore:StepTag.create_networks_across has been renamed:FutureWarning",
]


@dataclass
class SuiteItem:
    """One pytest process: a demo directory or an isolated test file."""

    path: str
    kind: str
    estimate: float = 0.0

    @property
    def absolute_path(self):
        return str(get_psynet_root() / self.path)


@dataclass
class ItemResult:
    item: SuiteItem
    slot: int
    returncode: int
    duration: float
    output: str


def collect_items(scope, durations):
    """List the demo and isolated test items for ``scope`` with duration estimates."""
    root = get_psynet_root()
    items = []
    if scope == "full":
        items += [
            SuiteItem(os.path.relpath(path, root), "demo")
            for path in list_experiment_dirs(for_ci_tests=True)
        ]
    items += [
        SuiteItem(os.path.relpath(path, root), "isolated")
        for path in sorted(list_isolated_tests())
    ]
    for kind in {item.kind for item in items}:
        _apply_estimates([i for i in items if i.kind == kind], durations)
    return items


def _apply_estimates(items, durations, key=lambda item: item.path):
    """Set estimates from ``durations``, using the median for unknown items."""
    known = [durations[key(i)] for i in items if key(i) in durations]
    default = statistics.median(known) if known else 30.0
    for item in items:
        item.estimate = durations.get(key(item), default)


def assign_shard(items, node_total, node_index):
    """Return the items for shard ``node_index`` (1-based) of ``node_total``.

    Uses the longest-processing-time rule, so shards end up with similar total
    estimated durations. Ties are broken by path, keeping the assignment
    identical on every shard.
    """
    loads = [(0.0, shard) for shard in range(node_total)]
    assigned = {shard: [] for shard in range(node_total)}
    for item in sorted(items, key=lambda i: (-i.estimate, i.path)):
        load, shard = heapq.heappop(loads)
        assigned[shard].append(item)
        heapq.heappush(loads, (load + item.estimate, shard))
    return assigned[node_index - 1]


def _durations_path():
    return get_psynet_root() / DURATIONS_PATH


def load_durations():
    """Return the recorded durations in :data:`DURATIONS_PATH`, keyed by item."""
    path = _durations_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text())


class _Slot:
    """An isolated local environment (database, Redis, port) for one worker.

    Isolated slots claim their port with the same lock as other isolated
    sessions, so they never collide with a test session or debug server.
    """

    def __init__(self, index):
        self.index = index
        self._environment = None
        if index == 0 and not should_isolate():
            self.env = dict(os.environ)
            return
        if index > 0 and shutil.which("redis-server") is None:
            raise click.ClickException(
                "--slots > 1 needs redis-server on PATH to give each slot its own Redis."
            )
        try:
            self._environment = IsolatedEnvironment.start()
        except IsolationError as e:
            raise click.ClickException(f"Slot {index}: {e}") from e
        self.env = self._environment.env

    def close(self):
        if self._environment is not None:
            self._environment.close()
            self._environment = None


def _junit_args(item, junit_dir, python_version):
    if junit_dir is None:
        return []
    test_id = item.absolute_path.replace("/", "_").replace(".", "_")
    return [
        f"--junitxml={junit_dir}/{python_version}_{test_id}_junit.xml",
        "-o",
        f"junit_suite_name=py{python_version}",
    ]


_running = set()
_running_lock = threading.Lock()
_stopping = threading.Event()
_STOP_GRACE_S = 30


def _run(cmd, env, cwd=None, stoppable=True):
    """Run ``cmd`` and return its exit code and output.

    Once :func:`_stop_starting_processes` has been called, stoppable commands
    are not started.
    """
    with _running_lock:
        if stoppable and _stopping.is_set():
            return 1, f"Not started because the run was stopped: {' '.join(cmd)}\n"
        process = subprocess.Popen(
            cmd,
            env=env,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if stoppable:
            _running.add(process)
    try:
        with process:
            output = process.communicate()[0]
    finally:
        _running.discard(process)
    return process.returncode, output


def _stop_starting_processes():
    """Stop :func:`_run` from starting test processes; return the running ones."""
    with _running_lock:
        _stopping.set()
        return list(_running)


def _stop_running_processes(processes, done_events):
    """Terminate ``processes`` and wait for the workers to set ``done_events``.

    Processes still running after a grace period are killed. Workers that
    are still blocked after that, e.g. on a pipe held open by a
    grandchild, are abandoned; they are daemon threads.
    """
    for process in processes:
        process.terminate()
    deadline = time.monotonic() + _STOP_GRACE_S
    for done in done_events:
        done.wait(max(0, deadline - time.monotonic()))
    for process in processes:
        process.kill()
    for done in done_events:
        done.wait(5)


def _run_item(item, slot, timeout, junit_dir, python_version):
    pytest_args = [
        *_COMMON_PYTEST_ARGS,
        f"--timeout={timeout}",
        *_junit_args(item, junit_dir, python_version),
    ]
    if item.kind == "isolated":
        return _run(["pytest", item.absolute_path, *pytest_args], slot.env)

    directory = item.absolute_path
    with experiment_directory_lock(directory, export=False):
        env = {**slot.env, HELD_LOCK_ENV_VAR: os.path.realpath(directory)}
        code, output = _run(
            ["psynet", "scripts", "scaffold", "--skip-constraints"], env, cwd=directory
        )
        if code == 0:
            code, test_output = _run(
                [
                    "pytest",
                    f"{directory}/test.py",
                    *pytest_args,
                    *_DEMO_PYTEST_ARGS,
                ],
                env,
            )
            output += test_output
        prune_code, prune_output = _run(
            ["psynet", "scripts", "prune", "--include-modified"],
            env,
            cwd=directory,
            stoppable=False,
        )
        output += prune_output
        if prune_code != 0:
            output += f"\nFailed to restore authored-only layout for {directory}\n"
            code = code or prune_code
    return code, output


def run_items(items, n_slots, timeout, junit_dir, python_version, log_dir):
    """Run ``items`` longest-first on ``n_slots`` parallel slots."""
    log_dir.mkdir(parents=True, exist_ok=True)
    queue = sorted(items, key=lambda i: (-i.estimate, i.path))
    lock = threading.Lock()
    print_lock = threading.Lock()
    results = []

    def worker(slot, done):
        try:
            run_queued_items(slot)
        finally:
            done.set()

    def run_queued_items(slot):
        while True:
            with lock:
                if not queue:
                    return
                item = queue.pop(0)
            start = time.monotonic()
            try:
                code, output = _run_item(item, slot, timeout, junit_dir, python_version)
            except Exception:
                # A dead worker would drop its remaining items from the shard
                # without failing it, so record the crash as a failure instead.
                code, output = 1, traceback.format_exc()
            result = ItemResult(
                item, slot.index, code, time.monotonic() - start, output
            )
            with print_lock:
                results.append(result)
            log_name = item.path.replace("/", "__") + ".log"
            (log_dir / log_name).write_text(output)
            with print_lock:
                status = "PASSED" if code == 0 else "FAILED"
                print(
                    f"[slot {slot.index}] {status} {result.duration:6.1f}s "
                    f"(est {item.estimate:5.1f}s) {item.path}",
                    flush=True,
                )
                if code != 0:
                    print(f"----- output of {item.path} -----\n{output}", flush=True)

    from psynet.command_line import _exit_on_termination_signal

    _stopping.clear()
    slots = []
    # Workers are awaited through these events rather than Thread.join():
    # Python 3.11 and 3.12 mark a thread as stopped when a signal interrupts
    # its join(), so every later join() returns at once.
    workers = []
    ignored_signals = {}
    try:
        with _exit_on_termination_signal():
            for index in range(n_slots):
                slots.append(_Slot(index))
            for slot in slots:
                done = threading.Event()
                thread = threading.Thread(target=worker, args=(slot, done), daemon=True)
                workers.append((thread, done))
                thread.start()
            for _, done in workers:
                done.wait()
    except BaseException as e:
        done_events = [done for thread, done in workers if thread.ident is not None]
        # Emptying the queue stops workers from starting new items. This must
        # happen before SIGTERM is ignored, which new processes would inherit.
        with lock:
            queue.clear()
        processes = _stop_starting_processes()
        # A second SIGTERM or SIGHUP must not cut the cleanup short.
        for signum in (signal.SIGTERM, signal.SIGHUP):
            ignored_signals[signum] = signal.signal(signum, signal.SIG_IGN)
        # Ctrl+C in the terminal also interrupts the running pytest processes;
        # SIGTERM and SIGHUP reach only this process, so they are passed on.
        if isinstance(e, KeyboardInterrupt):
            for done in done_events:
                done.wait()
        else:
            _stop_running_processes(processes, done_events)
        raise
    finally:
        for slot in slots:
            slot.close()
        for signum, handler in ignored_signals.items():
            signal.signal(signum, handler)
    return results


def run_tests_command(
    scope,
    node_total,
    node_index,
    slots,
    timeout,
    junit_dir,
    python_version,
    durations_output,
    log_dir,
):
    """Run one CI shard and return the process exit code."""
    durations = load_durations()
    items = assign_shard(collect_items(scope, durations), node_total, node_index)
    estimate = sum(i.estimate for i in items)
    print(
        f"Shard {node_index}/{node_total}: {len(items)} items, "
        f"estimated {estimate / 60:.1f} min of test time on {slots} slot(s)",
        flush=True,
    )
    start = time.monotonic()
    results = run_items(
        items, slots, timeout, junit_dir, python_version, Path(log_dir).absolute()
    )
    wall = time.monotonic() - start
    failed = [r for r in results if r.returncode != 0]
    busy = sum(r.duration for r in results)
    print(
        f"\nShard {node_index}/{node_total} finished in {wall / 60:.1f} min: "
        f"{len(results) - len(failed)} passed, {len(failed)} failed; "
        f"{busy / 60:.1f} min of test time on {slots} slot(s) "
        f"(slot utilization {busy / (wall * slots) if wall else 0:.0%})"
    )
    for result in failed:
        print(f"  FAILED {result.item.path}")
    missing = {i.path for i in items} - {r.item.path for r in results}
    for path in sorted(missing):
        print(f"  NOT RUN {path}")

    if durations_output:
        Path(durations_output).parent.mkdir(parents=True, exist_ok=True)
        Path(durations_output).write_text(
            json.dumps(
                {
                    "slots": slots,
                    "wall_seconds": wall,
                    "durations": {r.item.path: round(r.duration, 1) for r in results},
                },
                indent=1,
                sort_keys=True,
            )
        )
    return 1 if failed or missing else 0


def _playwright_key(spec, mode):
    return f"{spec}::{mode}"


def playwright_files_command(mode, node_total, node_index):
    """Print the Playwright spec files for one shard of the ``mode`` CI job."""
    root = get_psynet_root()
    items = [
        SuiteItem(path.relative_to(root).as_posix(), "playwright")
        for path in sorted((root / PLAYWRIGHT_DIR).rglob("*.spec.js"))
    ]
    _apply_estimates(
        items, load_durations(), key=lambda i: _playwright_key(i.path, mode)
    )
    click.echo(" ".join(i.path for i in assign_shard(items, node_total, node_index)))


def _playwright_junit_durations(path):
    """Sum test times per spec file in a ``playwright-<mode>-<project>-<shard>-junit.xml`` report.

    Reports of browser projects other than chromium give no durations.
    """
    import xml.etree.ElementTree as ET

    match = re.search(r"playwright-(default|legacy)-([a-z]+)-", Path(path).name)
    if match is None:
        raise click.ClickException(
            f"Cannot tell the Playwright mode and project of {path}."
        )
    mode, project = match.groups()
    if project != "chromium":
        return {}
    durations = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        key = _playwright_key(f"{PLAYWRIGHT_DIR}/{case.get('classname')}", mode)
        durations[key] = durations.get(key, 0.0) + float(case.get("time") or 0)
    return durations


def update_test_durations_command(paths):
    """Merge duration artifacts into :data:`DURATIONS_PATH`.

    Accepts the JSON files written by ``run-tests`` and the
    ``playwright-<mode>-<project>-<shard>-junit.xml`` reports of the Playwright jobs. Entries
    for paths that no longer exist are dropped.
    """
    samples = {}
    for path in paths:
        if str(path).endswith(".xml"):
            durations = _playwright_junit_durations(path)
        else:
            durations = json.loads(Path(path).read_text())["durations"]
        for name, duration in durations.items():
            samples.setdefault(name, []).append(duration)
    root = get_psynet_root()
    merged = {
        name: duration
        for name, duration in load_durations().items()
        if (root / name.split("::")[0]).exists()
    }
    merged.update({name: round(statistics.median(v), 1) for name, v in samples.items()})
    _durations_path().write_text(json.dumps(merged, indent=1, sort_keys=True) + "\n")
    click.echo(
        f"Updated {len(samples)} of {len(merged)} durations in {DURATIONS_PATH}."
    )
