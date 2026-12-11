import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from dallinger import db, redis_utils
from dallinger.experiment import EXPERIMENT_TASK_REGISTRATIONS
from dallinger.models import RealtimeSession
from dallinger.realtime import store
from flask import Flask
from redis.exceptions import ConnectionError as RedisConnectionError

from psynet.experiment import (
    _BARRIER_WORK_REDIS_KEY,
    _CLOCK_FEATURE_IDLE_PROBE_INTERVAL_SECONDS,
    _CLOCK_FEATURE_PROBE_INTERVAL_SECONDS,
    _CLOCK_IDLE_POLL_INTERVAL_SECONDS,
    _CLOCK_IDLE_THRESHOLD_SECONDS,
    _CLOCK_LIVE_GAME_CHECK_INTERVAL_SECONDS,
    _FAST_FINALIZE_REDIS_KEY,
    _FAST_FINALIZE_WINDOW_SECONDS,
    _PARTICIPANT_ACTIVITY_REDIS_KEY,
    _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS,
    Experiment,
    _has_active_barrier_work,
    _has_active_sync_groups,
    _is_clock_idle,
    _is_participant_activity_path,
    _open_fast_finalize_window,
    _record_participant_activity,
    _reset_clock_poller_state,
    _should_run_clock_poller,
    _signal_clock_barrier_arrival,
)
from psynet.page import InfoPage
from psynet.pytest_psynet import path_to_test_experiment
from psynet.sync import Barrier, SimpleGrouper
from psynet.timeline import Timeline, for_loop
from psynet.trial.chain import ChainNetwork, ChainNode, ChainTrial, ChainTrialMaker
from psynet.trial.static import StaticNetwork, StaticNode, StaticTrial, StaticTrialMaker


class _DummyStaticTrial(StaticTrial):
    time_estimate = 1

    def show_trial(self, experiment, participant):
        return InfoPage("static", time_estimate=1)


class _DummyChainTrial(ChainTrial):
    time_estimate = 1

    def show_trial(self, experiment, participant):
        return InfoPage("chain", time_estimate=1)


class _DynamicSpawnChainNetwork(ChainNetwork):
    nodes_can_spawn = False


class _GrowableStaticSubclassNetwork(StaticNetwork):
    nodes_can_spawn = True


class _FakeRedis:
    def __init__(self):
        self.store = {}
        self.ttls = {}
        self.set_calls = 0
        self.down = False

    def get(self, key):
        if self.down:
            raise ConnectionError("redis down")
        return self.store.get(key)

    def set(self, key, value, ex=None, nx=False):
        self.set_calls += 1
        if self.down:
            raise ConnectionError("redis down")
        if nx and key in self.store:
            return False
        self.store[key] = value.encode("utf-8") if isinstance(value, str) else value
        if ex is not None:
            self.ttls[key] = ex
        return True


@pytest.fixture(autouse=True)
def reset_clock_state():
    _reset_clock_poller_state()
    yield
    _reset_clock_poller_state()


@pytest.fixture
def fake_redis(monkeypatch):
    redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", redis)
    monkeypatch.setattr("psynet.experiment._clock_hint_client", lambda _: redis)
    return redis


@pytest.fixture
def clock(monkeypatch):
    """Fake monotonic and wall clocks that move together."""
    now = SimpleNamespace(mono=100.0, wall=1000.0)

    def advance(seconds):
        now.mono += seconds
        now.wall += seconds

    now.advance = advance
    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now.mono)
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now.wall)
    return now


def _make_experiment(timeline, cls=Experiment):
    exp = cls.__new__(cls)
    exp.timeline = timeline
    return exp


def _use_experiment(monkeypatch, timeline, cls=Experiment):
    """Make a launched experiment with *timeline* the current experiment."""
    exp = _make_experiment(timeline, cls)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)
    return exp


def _set_last_activity(fake_redis, wall_time):
    fake_redis.store[_PARTICIPANT_ACTIVITY_REDIS_KEY] = str(wall_time).encode()


def _make_chain_maker(cls=ChainTrialMaker, id_="chain", **overrides):
    kwargs = dict(
        id_=id_,
        trial_class=_DummyChainTrial,
        node_class=ChainNode,
        chain_type="across",
        expected_trials_per_participant=1,
        max_nodes_per_chain=2,
        chains_per_experiment=1,
        trials_per_node=1,
        chain_order="random",
        check_performance_at_end=False,
        check_performance_every_trial=False,
        recruit_mode="n_participants",
        target_n_participants=1,
    )
    kwargs.update(overrides)
    return cls(**kwargs)


def test_timeline_feature_flags_and_cache_invalidation():
    plain = Timeline(InfoPage("hello", time_estimate=1))
    assert not plain.has_growable_trial_makers
    assert not plain.has_barriers
    assert not plain.has_sync_groups

    static_maker = StaticTrialMaker(
        id_="static",
        trial_class=_DummyStaticTrial,
        nodes=[StaticNode(definition={"x": 1})],
        expected_trials_per_participant=1,
    )
    assert not Timeline(static_maker).has_growable_trial_makers
    assert Timeline(_make_chain_maker()).has_growable_trial_makers

    # Custom network subclasses and readiness overrides stay growable.
    for network_class in (_DynamicSpawnChainNetwork, _GrowableStaticSubclassNetwork):
        maker = _make_chain_maker(network_class=network_class)
        assert Timeline(maker).has_growable_trial_makers

    class CustomReadyStaticMaker(ChainTrialMaker):
        def get_networks_ready_to_grow(self):
            return []

    tm_override = _make_chain_maker(
        cls=CustomReadyStaticMaker, network_class=StaticNetwork
    )
    assert Timeline(tm_override).has_growable_trial_makers

    class CustomReadyCondition(ChainTrialMaker):
        def local_head_ready_condition(self, node_cls):
            return node_cls.failed.is_(False)

    custom = _make_chain_maker(cls=CustomReadyCondition, network_class=StaticNetwork)
    assert Timeline(custom).has_growable_trial_makers

    barrier_tl = Timeline(Barrier("b1", lambda: True))
    assert barrier_tl.has_barriers and not barrier_tl.has_sync_groups

    grouper_tl = Timeline(SimpleGrouper("g1", initial_group_size=2))
    assert grouper_tl.has_barriers and grouper_tl.has_sync_groups

    plain.insert_at_start(SimpleGrouper("g2", initial_group_size=2))
    assert plain.has_barriers and plain.has_sync_groups


def test_unused_feature_pollers_skip_without_transactions_unless_overridden(
    fake_redis, monkeypatch
):
    for probe in (
        "_has_active_barrier_work",
        "_has_active_sync_groups",
        "_has_active_recording_uploads",
    ):
        monkeypatch.setattr(f"psynet.experiment.{probe}", lambda: False)
    calls = []
    monkeypatch.setattr(
        "psynet.experiment.transaction",
        lambda *a, **kw: calls.append("tx") or nullcontext(),
    )
    monkeypatch.setattr(
        Experiment, "grow_networks", staticmethod(lambda: calls.append("grow"))
    )
    monkeypatch.setattr(
        Experiment, "check_sync_groups", staticmethod(lambda: calls.append("groups"))
    )
    monkeypatch.setattr("psynet.sync.check_barriers", lambda: calls.append("barriers"))
    monkeypatch.setattr(
        "psynet.media_upload._expire_recordings", lambda: calls.append("expire")
    )

    timeline = Timeline(InfoPage("hello", time_estimate=1))
    _use_experiment(monkeypatch, timeline)
    Experiment._grow_networks()
    Experiment._check_barriers()
    Experiment._check_sync_groups()
    Experiment._check_recording_uploads()
    assert calls == []

    class CustomExperiment(Experiment):
        @staticmethod
        def grow_networks():
            calls.append("custom_grow")

        @staticmethod
        def check_sync_groups():
            calls.append("custom_groups")

    _use_experiment(monkeypatch, timeline, CustomExperiment)
    Experiment._grow_networks()
    Experiment._check_sync_groups()
    assert calls == ["tx", "custom_grow", "custom_groups"]


def test_dynamic_feature_activation_and_probe_cadence(fake_redis, clock, monkeypatch):
    tl = Timeline(
        for_loop(
            iterate_over=lambda: [1],
            logic=lambda x: SimpleGrouper("dyn_g", initial_group_size=2),
            time_estimate_per_iteration=1,
            expected_repetitions=1,
        )
    )
    assert not tl.has_barriers and not tl.has_sync_groups
    _use_experiment(monkeypatch, tl)
    probes = []
    work_present = [False]
    monkeypatch.setattr(
        "psynet.experiment._has_active_barrier_work",
        lambda: probes.append(1) or work_present[0],
    )
    sweeps = []
    monkeypatch.setattr("psynet.sync.check_barriers", lambda: sweeps.append(1))

    # While active, an empty probe is repeated at most every 2 s.
    _set_last_activity(fake_redis, clock.wall)
    Experiment._check_barriers()
    clock.advance(_CLOCK_FEATURE_PROBE_INTERVAL_SECONDS / 2)
    Experiment._check_barriers()
    assert len(probes) == 1
    clock.advance(_CLOCK_FEATURE_PROBE_INTERVAL_SECONDS)
    Experiment._check_barriers()
    assert len(probes) == 2 and sweeps == []

    # While idle it waits 60 s, but returning traffic restores the 2 s cadence.
    _set_last_activity(fake_redis, clock.wall - _CLOCK_IDLE_THRESHOLD_SECONDS - 1.0)
    clock.advance(_CLOCK_FEATURE_PROBE_INTERVAL_SECONDS + 1.0)
    Experiment._check_barriers()
    assert len(probes) == 2
    _set_last_activity(fake_redis, clock.wall)
    Experiment._check_barriers()
    assert len(probes) == 3

    # A probe that finds work enables the poller and sweeps at once, even when idle.
    _set_last_activity(fake_redis, clock.wall - _CLOCK_IDLE_THRESHOLD_SECONDS - 1.0)
    work_present[0] = True
    clock.advance(_CLOCK_FEATURE_IDLE_PROBE_INTERVAL_SECONDS)
    Experiment._check_barriers()
    assert sweeps == [1]

    # Once found, the feature stays enabled without further probes.
    work_present[0] = False
    clock.advance(_CLOCK_FEATURE_IDLE_PROBE_INTERVAL_SECONDS)
    Experiment._check_barriers()
    assert len(probes) == 4


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/ad", True),
        ("/consent", True),
        ("/start", True),
        ("/timeline", True),
        ("/timeline/waiting_status", True),
        ("/response", True),
        ("/api/custom-step", True),
        ("/media-upload/42", True),
        ("/asset/abc123", True),
        ("/live_game/players", True),
        ("/health", False),
        ("/dashboard", False),
        ("/static/psynet.js", False),
        ("", False),
    ],
)
def test_participant_activity_path_classification(path, expected):
    assert _is_participant_activity_path(path) is expected


def test_activity_writes_are_throttled_and_rate_limited_during_outages(
    fake_redis, clock
):
    _record_participant_activity()
    clock.advance(_PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS / 2)
    _record_participant_activity()
    assert fake_redis.set_calls == 1
    _record_participant_activity(force=True)
    assert fake_redis.set_calls == 2

    fake_redis.down = True
    clock.advance(_PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS)
    _record_participant_activity()
    clock.advance(1.0)
    _record_participant_activity()
    assert fake_redis.set_calls == 3

    fake_redis.down = False
    clock.advance(_PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS)
    _record_participant_activity()
    assert fake_redis.set_calls == 4
    assert float(fake_redis.store[_PARTICIPANT_ACTIVITY_REDIS_KEY]) == clock.wall


def test_clock_hints_do_not_require_a_shared_pool_connection(monkeypatch):
    observer = db.redis_conn
    keys = (
        _PARTICIPANT_ACTIVITY_REDIS_KEY,
        _BARRIER_WORK_REDIS_KEY,
        _FAST_FINALIZE_REDIS_KEY,
    )
    observer.delete(*keys)
    monkeypatch.setattr(redis_utils, "MAX_CONNECTIONS", 1)
    monkeypatch.setattr(redis_utils, "CONNECTION_TIMEOUT_SECS", 0)
    app = Flask(__name__)
    app.before_request(Experiment.before_request)
    app.add_url_rule("/asset/<token>", "asset", lambda token: "asset")

    with redis_utils.connect_to_redis() as shared:
        monkeypatch.setattr(db, "redis_conn", shared)
        pool = shared.connection_pool
        held = pool.get_connection()
        try:
            response = app.test_client().get("/asset/test")
            assert response.get_data() == b"asset"
            _signal_clock_barrier_arrival()
            _open_fast_finalize_window()
            assert observer.exists(*keys) == len(keys)
        finally:
            pool.release(held)
            observer.delete(*keys)


def test_participant_websocket_frames_record_activity(fake_redis, monkeypatch):
    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    exp._websocket_message_handlers = {}
    monkeypatch.setattr(
        "dallinger.experiment.Experiment.handle_websocket_message",
        lambda self, *a, **kw: None,
    )
    monkeypatch.setattr("dallinger.experiment.Experiment.send", lambda self, raw: None)

    exp.send("chat:" + json.dumps({"type": "server_ping", "immediate": True}))
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY not in fake_redis.store
    exp.send("chat:" + json.dumps({"sender": 7, "message": "hi", "immediate": True}))
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store

    fake_redis.store.clear()
    _reset_clock_poller_state()
    exp.handle_websocket_message("ping", channel_name="chat")
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store


def test_idle_backoff_upgrade_seed_barrier_cadence_and_fail_open(
    fake_redis, clock, monkeypatch
):
    _use_experiment(monkeypatch, Timeline(Barrier("b1", lambda: False)))
    # A missing timestamp (--update skips on_launch) is seeded, so the
    # clock stays active and backs off once the idle threshold passes.
    assert _should_run_clock_poller("poller") is True
    clock.advance(0.5)
    assert _should_run_clock_poller("poller") is True
    assert float(fake_redis.store[_PARTICIPANT_ACTIVITY_REDIS_KEY]) == clock.wall

    clock.advance(_CLOCK_IDLE_THRESHOLD_SECONDS + 1.0)
    assert _should_run_clock_poller("poller") is True
    clock.advance(5.0)
    assert _should_run_clock_poller("poller") is False
    clock.advance(_CLOCK_IDLE_POLL_INTERVAL_SECONDS)
    assert _should_run_clock_poller("poller") is True

    # While idle, the barrier poller keeps its cadence until waiters are released.
    pending = [True]
    sweeps = []
    monkeypatch.setattr(
        "psynet.sync.check_barriers", lambda: sweeps.append(1) or pending[0]
    )
    Experiment._check_barriers()
    clock.advance(0.5)
    Experiment._check_barriers()
    pending[0] = False
    clock.advance(0.5)
    Experiment._check_barriers()
    assert len(sweeps) == 3
    clock.advance(5.0)
    Experiment._check_barriers()
    assert len(sweeps) == 3

    # A Redis read error fails open.
    fake_redis.down = True
    assert _should_run_clock_poller("poller") is True


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
def test_only_sessions_known_to_the_runner_keep_clock_active(
    db_session, clock, monkeypatch
):
    exp = _use_experiment(monkeypatch, Timeline(InfoPage("hello", time_estimate=1)))
    exp.realtime_games = [object()]
    db.redis_conn.set(
        _PARTICIPANT_ACTIVITY_REDIS_KEY,
        str(clock.wall - _CLOCK_IDLE_THRESHOLD_SECONDS - 60),
    )
    session = RealtimeSession(game_type="pick", members=[1], status="running")
    db_session.add(session)
    db_session.flush()
    session_id = session.id
    db_session.commit()
    store.redis_conn.sadd(store.RUNNING, session_id)
    try:
        assert not _is_clock_idle()
        store.redis_conn.srem(store.RUNNING, session_id)
        assert not _is_clock_idle()  # The previous answer is still cached.
        clock.advance(_CLOCK_LIVE_GAME_CHECK_INTERVAL_SECONDS)
        assert _is_clock_idle()  # The stale PostgreSQL row is still running.

        def unavailable():
            raise RedisConnectionError("runner state unavailable")

        monkeypatch.setattr(store, "running_sessions", unavailable)
        clock.advance(_CLOCK_LIVE_GAME_CHECK_INTERVAL_SECONDS)
        assert not _is_clock_idle()
    finally:
        store.redis_conn.srem(store.RUNNING, session_id)
        db.redis_conn.delete(_PARTICIPANT_ACTIVITY_REDIS_KEY)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
def test_real_db_probes_find_runtime_feature_use(
    in_experiment_directory, db_session, fake_redis, monkeypatch
):
    from psynet.sync import SyncGroup
    from psynet.trial.record import Recording

    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)
    # A group can close after its dissolution was deferred. No sweep can
    # process it after it has closed, even if it still has the flag.
    db_session.add(SyncGroup(group_type="closed", active=False, dissolving=True))
    db_session.commit()
    assert _has_active_barrier_work() is False
    assert _has_active_sync_groups() is False

    db_session.add(SyncGroup(group_type="ok"))
    db_session.commit()
    assert _has_active_sync_groups() is True
    assert _has_active_barrier_work() is True

    # A received Recording left from before a clock restart is picked up.
    rec = Recording(local_key="recovery", input_path="")
    rec.upload_status = "received"
    db_session.add(rec)
    db_session.commit()
    calls = []
    monkeypatch.setattr(
        "psynet.media_upload._expire_recordings", lambda: calls.append("expire")
    )
    monkeypatch.setattr(
        "psynet.media_upload._queue_received_recordings", lambda: calls.append("queue")
    )
    Experiment._check_recording_uploads()
    assert calls == ["expire", "queue"]


def test_finalize_backstop_runs_every_5s_or_every_tick_after_a_recheck_gives_up(
    fake_redis, clock, monkeypatch
):
    from psynet import media_upload
    from psynet.trial.main import Trial

    entries = [
        reg
        for reg in EXPERIMENT_TASK_REGISTRATIONS
        if reg.get("func_name") == "_finalize_pending_trials"
    ]
    assert len(entries) == 1 and dict(entries[0]["kwargs"])["seconds"] == 0.5

    _use_experiment(monkeypatch, Timeline(InfoPage("hello", time_estimate=1)))
    monkeypatch.setattr("psynet.experiment.transaction", lambda *a, **kw: nullcontext())
    runs = []
    monkeypatch.setattr(Trial, "finalize_pending_trials", lambda: runs.append(1))

    def ticks(n):
        for _ in range(n):
            Experiment._finalize_pending_trials()
            clock.advance(0.5)

    ticks(10)
    assert len(runs) == 1

    # A re-check that times out on a busy participant opens the fast window.
    def lock_timeout(seconds):
        raise TimeoutError("lock timeout")

    monkeypatch.setattr("psynet.db._set_transaction_lock_timeout", lock_timeout)
    monkeypatch.setattr(media_upload, "transaction", lambda *a, **kw: nullcontext())
    media_upload._recheck_trial_finalization(1)
    assert fake_redis.ttls[_FAST_FINALIZE_REDIS_KEY] == _FAST_FINALIZE_WINDOW_SECONDS
    ticks(4)
    assert len(runs) == 5
