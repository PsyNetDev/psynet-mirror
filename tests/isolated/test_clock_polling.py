from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from dallinger.experiment import EXPERIMENT_TASK_REGISTRATIONS

from psynet.experiment import (
    _CLOCK_FEATURE_ACTIVE_NEGATIVE_TTL_SECONDS,
    _CLOCK_FEATURE_NEGATIVE_TTL_SECONDS,
    _CLOCK_FEATURE_PUBLISH_INTERVAL_SECONDS,
    _CLOCK_FEATURE_REDIS_PREFIX,
    _CLOCK_IDLE_POLL_INTERVAL_SECONDS,
    _CLOCK_IDLE_THRESHOLD_SECONDS,
    _PARTICIPANT_ACTIVITY_REDIS_KEY,
    _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS,
    Experiment,
    _has_active_barrier_work,
    _has_active_sync_groups,
    _has_running_live_games,
    _has_used_clock_feature,
    _is_clock_idle,
    _is_participant_activity_path,
    _mark_clock_feature_used,
    _record_participant_activity,
    _reset_clock_poller_state,
    _schedule_clock_feature_used,
    _should_run_clock_poller,
)
from psynet.page import InfoPage
from psynet.pytest_psynet import path_to_test_experiment
from psynet.sync import Barrier, SimpleGrouper
from psynet.timeline import Timeline, for_loop
from psynet.trial.chain import ChainNetwork, ChainNode, ChainTrial, ChainTrialMaker
from psynet.trial.static import StaticNetwork, StaticNode, StaticTrial, StaticTrialMaker


class _DynamicSpawnChainNetwork(ChainNetwork):
    nodes_can_spawn = False


class _GrowableStaticSubclassNetwork(StaticNetwork):
    nodes_can_spawn = True


@pytest.fixture(autouse=True)
def reset_clock_state():
    _reset_clock_poller_state()
    yield
    _reset_clock_poller_state()


class _FakeRedis:
    def __init__(self):
        self.store = {}
        self.ttls = {}
        self.set_calls = 0

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return False
        self.set_calls += 1
        self.store[key] = value.encode("utf-8") if isinstance(value, str) else value
        if ex is not None:
            self.ttls[key] = ex
        else:
            self.ttls.pop(key, None)
        return True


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

    with_static.insert_at_start(chain_tm)
    assert with_static.has_growable_trial_makers


def test_unused_feature_pollers_skip_without_opening_transaction(monkeypatch):
    fake_redis = _FakeRedis()
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers", "0")
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups", "0")
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}recordings", "0")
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
    monkeypatch.setattr(
        "psynet.media_upload._expire_recordings", lambda: calls.append("expire")
    )
    monkeypatch.setattr(
        "psynet.media_upload._queue_received_recordings", lambda: calls.append("queue")
    )

    Experiment._grow_networks()
    Experiment._check_barriers()
    Experiment._check_sync_groups()
    Experiment._check_recording_uploads()

    assert calls == []


def test_dynamic_for_loop_grouper_activates_barrier_and_group_pollers(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)

    # A SimpleGrouper inside for_loop is wrapped in a PageMaker, so static
    # timeline inspection does not see it.
    timeline = Timeline(
        for_loop(
            label="rounds",
            iterate_over=lambda: [1],
            logic=SimpleGrouper(
                group_type="main", initial_group_size=2, max_wait_time=10
            ),
            time_estimate_per_iteration=1,
        )
    )
    assert not timeline.has_barriers
    assert not timeline.has_sync_groups

    exp = _make_experiment(timeline)
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)
    monkeypatch.setattr("psynet.experiment._has_active_barrier_work", lambda: False)
    monkeypatch.setattr("psynet.experiment._has_active_sync_groups", lambda: False)

    calls = []
    monkeypatch.setattr("psynet.sync.check_barriers", lambda: calls.append("barriers"))
    monkeypatch.setattr(
        Experiment, "check_sync_groups", staticmethod(lambda: calls.append("groups"))
    )

    # Before any dynamic barrier/group is created, pollers cache "0:<ts>" and skip.
    Experiment._check_barriers()
    Experiment._check_sync_groups()
    assert calls == []
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers").startswith(b"0:")
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups").startswith(b"0:")

    # When a dynamic BarrierInstance / SyncGroup is created (e.g. inside web),
    # marking the feature in Redis immediately activates polling in the clock.
    _reset_clock_poller_state()
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers", "1")
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups", "1")

    Experiment._check_barriers()
    Experiment._check_sync_groups()
    assert calls == ["barriers", "groups"]


def test_missing_feature_flag_probes_db_once_for_existing_rows(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)

    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)

    probe_calls = []
    monkeypatch.setattr(
        "psynet.experiment._has_active_sync_groups",
        lambda: probe_calls.append("probe") or True,
    )
    calls = []
    monkeypatch.setattr(
        Experiment, "check_sync_groups", staticmethod(lambda: calls.append("groups"))
    )

    Experiment._check_sync_groups()
    Experiment._check_sync_groups()

    assert probe_calls == ["probe"]
    assert calls == ["groups", "groups"]
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") == b"1"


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
        ("/api/custom-step", True),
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


def test_record_participant_activity_throttles_concurrent_and_respects_force(
    monkeypatch,
):
    fake_redis = _FakeRedis()
    now_mono = [100.0]
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    # Simulate a re-entrant / concurrent request arriving while the first
    # Redis SET is still in flight.
    reentered = [False]
    orig_set = fake_redis.set

    def reentrant_set(key, value, nx=False):
        if not reentered[0]:
            reentered[0] = True
            _record_participant_activity()
        return orig_set(key, value, nx=nx)

    fake_redis.set = reentrant_set
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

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


def test_inplace_upgrade_initializes_missing_activity_key_and_backs_off(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    now_mono = [100.0]
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    # First two ticks with no key yet: initializes key via SET NX, stays active.
    assert _should_run_clock_poller("check_barriers") is True
    now_mono[0] += 0.5
    now_wall[0] += 0.5
    assert _should_run_clock_poller("check_barriers") is True
    assert float(fake_redis.store[_PARTICIPANT_ACTIVITY_REDIS_KEY]) == 1000.5

    # Advance past idle threshold without any participant request: backs off.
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


def test_websocket_message_records_participant_activity(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    exp._websocket_message_handlers = {}
    monkeypatch.setattr(
        "dallinger.experiment.Experiment.handle_websocket_message",
        lambda self, *a, **kw: None,
    )

    exp.handle_websocket_message("ping", channel_name="chat")
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store


def test_clock_poller_fails_open_when_redis_errors(monkeypatch):
    broken_redis = SimpleNamespace(
        get=lambda key: (_ for _ in ()).throw(ConnectionError("redis down")),
        set=lambda key, value, nx=False: (_ for _ in ()).throw(
            ConnectionError("redis down")
        ),
    )
    monkeypatch.setattr("psynet.experiment.db.redis_conn", broken_redis)

    _record_participant_activity(force=True)
    _mark_clock_feature_used("barriers")
    assert _should_run_clock_poller("finalize_pending_trials") is True
    assert _should_run_clock_poller("finalize_pending_trials") is True


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
def test_barrier_for_arrival_overrides_cached_zero_flag(
    in_experiment_directory, db_session, monkeypatch
):
    from psynet.participant import Participant
    from psynet.sync import BarrierInstance

    fake_redis = _FakeRedis()
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers", "0")
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)
    monkeypatch.setattr("psynet.sync._claim_barrier_instance", lambda *a, **kw: None)

    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    participant = Participant(
        worker_id="w1",
        assignment_id="a1",
        hit_id="h1",
        recruiter_id="hotair",
        mode="debug",
        experiment=exp,
    )
    db_session.add(participant)
    db_session.flush()

    barrier = Barrier("dynamic_barrier", lambda: False)
    instance = BarrierInstance.for_arrival(barrier, participant)
    assert instance is not None
    # Deferred until after commit: no Redis I/O while PostgreSQL locks are held.
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"0"

    db_session.commit()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"1"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
def test_sync_group_insert_and_received_recording_recovery_with_real_db(
    in_experiment_directory, db_session, monkeypatch
):
    from psynet.sync import SyncGroup
    from psynet.trial.record import Recording

    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)

    # Empty DB probes return False.
    assert _has_active_barrier_work() is False
    assert _has_active_sync_groups() is False

    # Rolled-back SyncGroup insert must not flip Redis feature flags.
    rolled_back = SyncGroup(group_type="test_rollback")
    db_session.add(rolled_back)
    db_session.flush()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") is None
    db_session.rollback()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") is None

    # Committed SyncGroup insert activates sync_groups and barriers post-commit
    # and is detected by both real-DB cold-start probes.
    committed = SyncGroup(group_type="test_commit")
    db_session.add(committed)
    db_session.commit()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") == b"1"
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"1"
    assert _has_active_sync_groups() is True
    assert _has_active_barrier_work() is True

    # Pre-existing received Recording (e.g. after --update) is discovered on cold
    # clock start with empty Redis and fresh process state.
    recording = Recording(local_key="test_recording_recovery", input_path="")
    recording.upload_status = "received"
    db_session.add(recording)
    db_session.commit()

    fake_redis.store.clear()
    _reset_clock_poller_state()
    calls = []
    monkeypatch.setattr(
        "psynet.media_upload._expire_recordings", lambda: calls.append("expire")
    )
    monkeypatch.setattr(
        "psynet.media_upload._queue_received_recordings", lambda: calls.append("queue")
    )

    Experiment._check_recording_uploads()
    assert calls == ["expire", "queue"]
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}recordings") == b"1"


def test_set_nx_does_not_overwrite_concurrent_feature_activation(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)

    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)

    # Simulate web marking "barriers" = "1" while the clock's DB probe returns False.
    def racy_probe():
        fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers", "1")
        return False

    monkeypatch.setattr("psynet.experiment._has_active_barrier_work", racy_probe)
    calls = []
    monkeypatch.setattr("psynet.sync.check_barriers", lambda: calls.append("barriers"))

    Experiment._check_barriers()
    # The clock's SET NX "0" must not clobber the concurrent "1".
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"1"

    Experiment._check_barriers()
    assert calls == ["barriers"]


def test_negative_feature_flag_has_ttl_and_recovers_after_failed_activation(
    monkeypatch,
):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)

    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)

    work_present = [False]
    monkeypatch.setattr(
        "psynet.experiment._has_active_barrier_work", lambda: work_present[0]
    )
    calls = []
    monkeypatch.setattr("psynet.sync.check_barriers", lambda: calls.append("barriers"))

    # Clock caches "0:<ts>" with a short active TTL when active (so a missed
    # Redis notification still recovers within seconds), and 60 s when idle.
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    Experiment._check_barriers()
    key = f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers"
    assert fake_redis.get(key).startswith(b"0:")
    assert fake_redis.ttls[key] == _CLOCK_FEATURE_ACTIVE_NEGATIVE_TTL_SECONDS
    assert calls == []

    # When idle, negative cache uses the longer 60 s TTL.
    fake_redis.store.pop(key)
    fake_redis.set(
        _PARTICIPANT_ACTIVITY_REDIS_KEY,
        str(now_wall[0] - _CLOCK_IDLE_THRESHOLD_SECONDS - 10.0),
    )
    Experiment._check_barriers()
    assert fake_redis.get(key).startswith(b"0:")
    assert fake_redis.ttls[key] == _CLOCK_FEATURE_NEGATIVE_TTL_SECONDS
    assert calls == []

    # Returning traffic shortens the 60 s idle negative cache to the 2 s active
    # window without manually deleting the Redis key.
    work_present[0] = True
    fake_redis.set(_PARTICIPANT_ACTIVITY_REDIS_KEY, str(now_wall[0]))
    now_wall[0] += _CLOCK_FEATURE_ACTIVE_NEGATIVE_TTL_SECONDS + 0.5
    Experiment._check_barriers()
    assert calls == ["barriers"]
    assert fake_redis.get(key) == b"1"


def test_barrier_poller_does_not_back_off_while_waiters_remain(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)

    now_mono = [100.0]
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    # Mark app as idle (>5 min without participant HTTP traffic).
    fake_redis.set(
        _PARTICIPANT_ACTIVITY_REDIS_KEY,
        str(now_wall[0] - _CLOCK_IDLE_THRESHOLD_SECONDS - 10.0),
    )

    exp = _make_experiment(Timeline(Barrier("b1", lambda: False)))
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)

    waiters_present = [True]
    sweeps = []

    def fake_check_barriers():
        sweeps.append(now_mono[0])
        return waiters_present[0]

    monkeypatch.setattr("psynet.sync.check_barriers", fake_check_barriers)

    # First sweep reports waiters; subsequent ticks stay at 0.5 s cadence even
    # though no browser HTTP traffic has arrived.
    Experiment._check_barriers()
    now_mono[0] += 0.5
    Experiment._check_barriers()
    now_mono[0] += 0.5
    waiters_present[0] = False
    Experiment._check_barriers()
    assert sweeps == [100.0, 100.5, 101.0]

    # Once a sweep sees no waiters, idle backoff resumes.
    now_mono[0] += 5.0
    Experiment._check_barriers()
    assert sweeps == [100.0, 100.5, 101.0]


def test_chat_receive_message_counts_only_participant_originated_frames(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    exp._websocket_message_handlers = {}

    # Server broadcast (participant=None) does not count as participant activity.
    exp.receive_message("server broadcast", channel_name="chat", participant=None)
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY not in fake_redis.store

    # Participant-originated frame records activity.
    exp.receive_message(
        "player message", channel_name="chat", participant=SimpleNamespace(id=1)
    )
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store


def test_custom_chain_network_defaulting_nodes_can_spawn_false_is_growable():
    tm1 = ChainTrialMaker(
        id_="dynamic_spawn",
        trial_class=_DummyChainTrial,
        node_class=ChainNode,
        network_class=_DynamicSpawnChainNetwork,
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
    assert tm1.network_class is _DynamicSpawnChainNetwork
    assert Timeline(tm1).has_growable_trial_makers is True

    tm2 = ChainTrialMaker(
        id_="growable_static_subclass",
        trial_class=_DummyChainTrial,
        node_class=ChainNode,
        network_class=_GrowableStaticSubclassNetwork,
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
    assert tm2.network_class is _GrowableStaticSubclassNetwork
    assert Timeline(tm2).has_growable_trial_makers is True

    # A custom ChainTrialMaker overriding get_networks_ready_to_grow keeps its
    # growth backstop even when using the exact StaticNetwork class.
    class CustomReadyStaticMaker(ChainTrialMaker):
        def get_networks_ready_to_grow(self):
            return []

    tm3 = CustomReadyStaticMaker(
        id_="custom_ready_static",
        trial_class=_DummyChainTrial,
        node_class=ChainNode,
        network_class=StaticNetwork,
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
    assert tm3.network_class is StaticNetwork
    assert Timeline(tm3).has_growable_trial_makers is True


def test_chat_send_relay_records_only_participant_originated_frames(monkeypatch):
    import json

    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    monkeypatch.setattr("dallinger.experiment.Experiment.send", lambda self, raw: None)

    # Server broadcast without sender/participant_id does not record activity.
    exp.send("chat:" + json.dumps({"type": "server_ping", "immediate": True}))
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY not in fake_redis.store

    # Immediate participant-originated /chat frame records activity.
    exp.send("chat:" + json.dumps({"sender": 7, "message": "hi", "immediate": True}))
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store


def test_activity_write_stays_rate_limited_during_redis_outage(monkeypatch):
    now_mono = [100.0]
    attempts = [0]
    fail = [True]

    class _FlakyRedis:
        def set(self, key, value, ex=None, nx=False):
            attempts[0] += 1
            if fail[0]:
                raise ConnectionError("redis down")
            return True

    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.db.redis_conn", _FlakyRedis())

    _record_participant_activity()
    now_mono[0] += 1.0
    _record_participant_activity()
    now_mono[0] += 1.0
    _record_participant_activity()
    assert attempts[0] == 1

    # After the throttle window elapses and Redis recovers, writes resume.
    fail[0] = False
    now_mono[0] += _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS
    _record_participant_activity()
    assert attempts[0] == 2


def test_feature_publish_coalesces_on_success_and_retries_on_failure(monkeypatch):
    now_mono = [100.0]
    attempts = [0]
    fail = [True]
    store = {}

    class _FlakyRedis:
        def set(self, key, value, ex=None, nx=False):
            if key.startswith(_CLOCK_FEATURE_REDIS_PREFIX):
                attempts[0] += 1
            if fail[0]:
                raise ConnectionError("redis down")
            store[key] = value
            return True

    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.db.redis_conn", _FlakyRedis())

    # Failure is not cached, so the next call retries immediately.
    _mark_clock_feature_used("barriers")
    assert attempts[0] == 1
    fail[0] = False
    _mark_clock_feature_used("barriers")
    assert attempts[0] == 2
    assert store[f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers"] == "1"

    # Subsequent calls within the coalesce interval issue no Redis SET.
    now_mono[0] += 1.0
    _mark_clock_feature_used("barriers")
    assert attempts[0] == 2

    # Past the coalesce interval, publishes again (recovers after key eviction).
    now_mono[0] += _CLOCK_FEATURE_PUBLISH_INTERVAL_SECONDS
    _mark_clock_feature_used("barriers")
    assert attempts[0] == 3


def test_has_used_clock_feature_fails_open_when_redis_get_raises(monkeypatch):
    broken_redis = SimpleNamespace(
        get=lambda key: (_ for _ in ()).throw(ConnectionError("redis down")),
    )
    monkeypatch.setattr("psynet.experiment.db.redis_conn", broken_redis)
    assert _has_used_clock_feature("barriers", False, lambda: False) is True


def test_media_upload_keeps_committed_file_if_redis_notification_interrupted(
    tmp_path, monkeypatch
):
    from contextlib import contextmanager
    from datetime import timedelta

    from psynet import media_upload

    receipt_dir = tmp_path / "uploads"
    receipt_dir.mkdir()
    monkeypatch.setattr(media_upload, "_upload_directory", lambda: receipt_dir)

    deadline = media_upload._utcnow() + timedelta(seconds=60)
    recording = SimpleNamespace(
        id=42,
        upload_status="pending",
        upload_token_hash=None,
        upload_max_bytes=1024,
        upload_context={
            "processing_timeout": 60,
            "idle_timeout": 60,
            "lifetime_deadline": deadline.isoformat(),
        },
        upload_lease_deadline=deadline,
        input_path=None,
        upload_received_at=None,
        upload_processing_deadline=None,
    )

    class _FakeQuery:
        def filter_by(self, **kw):
            return self

        def with_for_update(self):
            return self

        def one_or_none(self):
            return recording

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @contextmanager
        def begin(self):
            yield

        def get(self, model, pk):
            return recording

        def query(self, model):
            return _FakeQuery()

    monkeypatch.setattr(media_upload, "Session", lambda engine: _FakeSession())
    monkeypatch.setattr(media_upload, "_authorize", lambda rec, tok: None)
    monkeypatch.setattr(media_upload, "_check_receivable", lambda rec: True)

    class _SimulatedGreenletExit(BaseException):
        pass

    monkeypatch.setattr(
        "psynet.experiment._mark_clock_feature_used",
        lambda feature: (_ for _ in ()).throw(_SimulatedGreenletExit()),
    )

    from io import BytesIO

    payload = b"\x1a\x45\xdf\xa3audio-bytes"
    with pytest.raises(_SimulatedGreenletExit):
        media_upload._receive_recording_body(
            42, "tok", BytesIO(payload), directory=receipt_dir
        )

    assert recording.upload_status == "received"
    assert recording.input_path is not None
    assert (receipt_dir / Path(recording.input_path).name).read_bytes() == payload


def test_local_game_performs_no_redis_io(monkeypatch):
    from psynet.live_game import LiveGame
    from psynet.live_game.testing import LocalGame

    class _MinimalGame(LiveGame):
        tick_rate = 0

        def initial_state(self, settings):
            return {"count": 0}

        def apply(self, state, player, message, now, sent):
            state["count"] += 1

        def view(self, state, player):
            return state

    redis_calls = []
    monkeypatch.setattr(
        "psynet.experiment.db.redis_conn",
        SimpleNamespace(
            set=lambda *a, **kw: redis_calls.append(("set", a, kw)),
            get=lambda *a, **kw: redis_calls.append(("get", a, kw)),
        ),
    )

    local = LocalGame(_MinimalGame, players=2)
    local.send(0, {"move": "go"})
    assert local.state["count"] == 1
    assert redis_calls == []


def test_running_live_game_prevents_idle_backoff_including_listed_realtime_games(
    monkeypatch,
):
    fake_redis = _FakeRedis()
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    # Last HTTP request was >5 minutes ago.
    fake_redis.set(
        _PARTICIPANT_ACTIVITY_REDIS_KEY,
        str(now_wall[0] - _CLOCK_IDLE_THRESHOLD_SECONDS - 60.0),
    )

    # Experiment with a listed Dallinger RealtimeGame but no PsyNet LiveGame.
    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    exp.realtime_games = [object()]
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)
    monkeypatch.setattr("psynet.live_game.live_game_classes", lambda: [])
    monkeypatch.setattr("psynet.experiment.transaction", lambda *a, **kw: nullcontext())

    running = [True]

    class _FakeQuery:
        def filter(self, *a, **kw):
            return self

        def first(self):
            return (1,) if running[0] else None

    monkeypatch.setattr(
        "psynet.experiment.db.session",
        SimpleNamespace(query=lambda *a, **kw: _FakeQuery()),
    )

    assert _has_running_live_games() is True
    assert _is_clock_idle() is False

    _reset_clock_poller_state()
    running[0] = False
    assert _has_running_live_games() is False
    assert _is_clock_idle() is True


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
def test_savepoint_and_waiting_status_feature_publishing(
    in_experiment_directory, db_session, monkeypatch
):
    from psynet.sync import waiting_status_payload

    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    # Missing participant on /timeline/waiting_status must not enable barriers.
    payload = waiting_status_payload("nonexistent-unique-id", "b1")
    assert payload["released"] is False
    db_session.commit()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") is None

    # Savepoint rollback preserves an outer queued feature; releasing a
    # savepoint does not publish until the outer transaction commits.
    db_session.begin()
    _schedule_clock_feature_used("sync_groups", session=db_session)
    with db_session.begin_nested() as sp:
        _schedule_clock_feature_used("barriers", session=db_session)
        sp.rollback()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") is None
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") is None

    with db_session.begin_nested():
        _schedule_clock_feature_used("recordings", session=db_session)
    # Savepoint released, outer transaction still open: nothing published yet.
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}recordings") is None
    db_session.commit()

    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") == b"1"
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}recordings") == b"1"
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") is None
