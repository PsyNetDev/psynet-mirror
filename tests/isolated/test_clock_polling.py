from types import SimpleNamespace

import pytest
from dallinger.experiment import EXPERIMENT_TASK_REGISTRATIONS

from psynet.experiment import (
    _CLOCK_IDLE_POLL_INTERVAL_SECONDS,
    _CLOCK_IDLE_THRESHOLD_SECONDS,
    _PARTICIPANT_ACTIVITY_REDIS_KEY,
    _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS,
    Experiment,
    _is_participant_activity_path,
    _record_participant_activity,
    _reset_clock_poller_state,
    _should_run_clock_poller,
)
from psynet.page import InfoPage
from psynet.sync import Barrier, SimpleGrouper
from psynet.timeline import Timeline
from psynet.trial.chain import ChainNode, ChainTrial, ChainTrialMaker
from psynet.trial.static import StaticNode, StaticTrial, StaticTrialMaker


@pytest.fixture(autouse=True)
def reset_clock_state():
    _reset_clock_poller_state()
    yield
    _reset_clock_poller_state()


class _FakeRedis:
    def __init__(self):
        self.store = {}
        self.set_calls = 0

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value):
        self.set_calls += 1
        self.store[key] = value.encode("utf-8") if isinstance(value, str) else value


class _DummyStaticTrial(StaticTrial):
    time_estimate = 1


class _DummyChainTrial(ChainTrial):
    time_estimate = 1


def _make_experiment(timeline):
    exp = Experiment.__new__(Experiment)
    exp.timeline = timeline
    return exp


def test_timeline_feature_flags_and_invalidation():
    plain = Timeline(InfoPage("hello", time_estimate=1))
    assert not plain.has_growable_trial_makers
    assert not plain.has_barriers
    assert not plain.has_sync_groups

    static_tm = StaticTrialMaker(
        id_="static",
        trial_class=_DummyStaticTrial,
        nodes=[StaticNode(definition={"x": 1})],
        expected_trials_per_participant=1,
    )
    with_static = Timeline(static_tm)
    assert not with_static.has_growable_trial_makers
    assert not with_static.has_barriers
    assert not with_static.has_sync_groups

    chain_tm = ChainTrialMaker(
        id_="chain",
        trial_class=_DummyChainTrial,
        node_class=ChainNode,
        chain_type="within",
        expected_trials_per_participant=1,
        max_nodes_per_chain=2,
        chains_per_participant=1,
        chains_per_experiment=None,
        trials_per_node=1,
    )
    with_chain = Timeline(chain_tm)
    assert with_chain.has_growable_trial_makers
    assert not with_chain.has_barriers
    assert not with_chain.has_sync_groups

    with_barrier = Timeline(Barrier("wait_here", lambda: True))
    assert not with_barrier.has_growable_trial_makers
    assert with_barrier.has_barriers
    assert not with_barrier.has_sync_groups

    with_grouper = Timeline(
        SimpleGrouper(group_type="main", initial_group_size=2, max_wait_time=10)
    )
    assert with_grouper.has_barriers
    assert with_grouper.has_sync_groups

    # Mutating via insert_at_start must invalidate cached flags.
    plain.insert_at_start(
        SimpleGrouper(group_type="late", initial_group_size=2, max_wait_time=10)
    )
    assert plain.has_barriers
    assert plain.has_sync_groups


def test_unused_feature_pollers_skip_without_opening_transaction(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)

    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)

    calls = []
    monkeypatch.setattr(
        "psynet.experiment.transaction",
        lambda *a, **kw: calls.append("transaction"),
    )
    monkeypatch.setattr(
        Experiment, "grow_networks", staticmethod(lambda: calls.append("grow"))
    )
    monkeypatch.setattr("psynet.sync.check_barriers", lambda: calls.append("barriers"))
    monkeypatch.setattr(
        Experiment, "check_sync_groups", staticmethod(lambda: calls.append("groups"))
    )

    Experiment._grow_networks()
    Experiment._check_barriers()
    Experiment._check_sync_groups()

    assert calls == []


def test_subclass_overrides_still_run_without_timeline_features(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)

    calls = []

    class CustomExperiment(Experiment):
        @staticmethod
        def grow_networks():
            calls.append("custom_grow")

        @staticmethod
        def check_sync_groups():
            calls.append("custom_groups")

    exp = CustomExperiment.__new__(CustomExperiment)
    exp.timeline = Timeline(InfoPage("hello", time_estimate=1))
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)

    from contextlib import nullcontext

    monkeypatch.setattr("psynet.experiment.transaction", lambda *a, **kw: nullcontext())

    Experiment._grow_networks()
    Experiment._check_sync_groups()

    assert calls == ["custom_grow", "custom_groups"]


def test_finalize_pending_trials_schedule_interval_is_relaxed():
    entries = [
        reg
        for reg in EXPERIMENT_TASK_REGISTRATIONS
        if reg.get("func_name") == "_finalize_pending_trials"
    ]
    assert len(entries) == 1
    kwargs = dict(entries[0]["kwargs"])
    assert kwargs["seconds"] == 5


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/ad", True),
        ("/consent", True),
        ("/start", True),
        ("/timeline", True),
        ("/timeline/waiting_status", True),
        ("/response", True),
        ("/media-upload/42", True),
        ("/media-upload/heartbeat", True),
        ("/asset/abc123", True),
        ("/live_game/players", True),
        ("/health", False),
        ("/dashboard", False),
        ("/dashboard/timeline", False),
        ("/static/psynet.js", False),
        ("/request_statistics", False),
        ("", False),
    ],
)
def test_participant_activity_path_classification(path, expected):
    assert _is_participant_activity_path(path) is expected


def test_record_participant_activity_throttles_and_respects_force(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    now_mono = [100.0]
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    _record_participant_activity()
    assert fake_redis.set_calls == 1
    assert float(fake_redis.store[_PARTICIPANT_ACTIVITY_REDIS_KEY]) == 1000.0

    # Within throttle interval: no extra Redis write.
    now_mono[0] += _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS / 2
    now_wall[0] += 5.0
    _record_participant_activity()
    assert fake_redis.set_calls == 1

    # force=True bypasses the throttle.
    _record_participant_activity(force=True)
    assert fake_redis.set_calls == 2

    # Past throttle interval: writes again.
    now_mono[0] += _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS + 1.0
    now_wall[0] += 11.0
    _record_participant_activity()
    assert fake_redis.set_calls == 3


def test_clock_poller_idle_backoff_and_immediate_wakeup(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    now_mono = [100.0]
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    # No timestamp in Redis -> treated as active (never suppresses direct calls).
    assert _should_run_clock_poller("check_barriers") is True
    now_mono[0] += 0.5
    assert _should_run_clock_poller("check_barriers") is True

    # Recent activity -> runs at full cadence.
    _record_participant_activity(force=True)
    now_mono[0] += 0.5
    now_wall[0] += 0.5
    assert _should_run_clock_poller("check_barriers") is True

    # Past idle threshold -> skips ticks within the idle poll interval.
    now_mono[0] += _CLOCK_IDLE_THRESHOLD_SECONDS + 1.0
    now_wall[0] += _CLOCK_IDLE_THRESHOLD_SECONDS + 1.0
    assert _should_run_clock_poller("check_barriers") is True  # first run after idle

    now_mono[0] += 5.0
    now_wall[0] += 5.0
    assert _should_run_clock_poller("check_barriers") is False

    # Once the idle poll interval elapses, runs again as a backstop.
    now_mono[0] += _CLOCK_IDLE_POLL_INTERVAL_SECONDS
    now_wall[0] += _CLOCK_IDLE_POLL_INTERVAL_SECONDS
    assert _should_run_clock_poller("check_barriers") is True

    # New participant activity immediately resumes fast polling.
    _record_participant_activity(force=True)
    now_mono[0] += 0.5
    now_wall[0] += 0.5
    assert _should_run_clock_poller("check_barriers") is True


def test_clock_poller_fails_open_when_redis_errors(monkeypatch, caplog):
    broken_redis = SimpleNamespace(
        get=lambda key: (_ for _ in ()).throw(ConnectionError("redis down")),
        set=lambda key, value: (_ for _ in ()).throw(ConnectionError("redis down")),
    )
    monkeypatch.setattr("psynet.experiment.db.redis_conn", broken_redis)

    _record_participant_activity(force=True)
    assert _should_run_clock_poller("finalize_pending_trials") is True
    assert _should_run_clock_poller("finalize_pending_trials") is True
