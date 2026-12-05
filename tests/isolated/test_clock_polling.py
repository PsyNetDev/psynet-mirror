from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from dallinger.experiment import EXPERIMENT_TASK_REGISTRATIONS

from psynet.experiment import (
    _CLOCK_FEATURE_NEGATIVE_TTL_SECONDS,
    _CLOCK_FEATURE_REDIS_PREFIX,
    _CLOCK_IDLE_POLL_INTERVAL_SECONDS,
    _CLOCK_IDLE_THRESHOLD_SECONDS,
    _PARTICIPANT_ACTIVITY_REDIS_KEY,
    _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS,
    Experiment,
    _has_active_barrier_work,
    _is_participant_activity_path,
    _mark_clock_feature_used,
    _record_participant_activity,
    _reset_clock_poller_state,
    _should_run_clock_poller,
)
from psynet.page import InfoPage
from psynet.pytest_psynet import path_to_test_experiment
from psynet.sync import Barrier, SimpleGrouper
from psynet.timeline import Timeline, for_loop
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

    # Before any dynamic barrier/group is created, pollers cache "0" and skip.
    Experiment._check_barriers()
    Experiment._check_sync_groups()
    assert calls == []
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"0"
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") == b"0"

    # When a dynamic BarrierInstance / SyncGroup is created (e.g. inside web),
    # marking the feature in Redis immediately activates polling in the clock.
    _reset_clock_poller_state()
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers", "1")
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups", "1")

    Experiment._check_barriers()
    Experiment._check_sync_groups()
    assert calls == ["barriers", "groups"]


def test_after_insert_listeners_mark_clock_features(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    from psynet.sync import _on_barrier_instance_inserted, _on_sync_group_inserted

    _on_barrier_instance_inserted(None, None, None)
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"1"

    fake_redis.store.clear()
    _reset_clock_poller_state()
    _on_sync_group_inserted(None, None, None)
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") == b"1"
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"1"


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
        ("/presence", True),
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
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"1"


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


def test_recording_summary_property_intact():
    from psynet.trial.record import Recording

    assert isinstance(Recording.recording_summary, property)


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

    # Clock caches "0" with a bounded TTL when no work exists yet.
    Experiment._check_barriers()
    key = f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers"
    assert fake_redis.get(key) == b"0"
    assert fake_redis.ttls[key] == _CLOCK_FEATURE_NEGATIVE_TTL_SECONDS
    assert calls == []

    # Simulate work arriving while Redis SET "1" fails (leaving "0" in Redis).
    work_present[0] = True
    # Once the bounded negative TTL expires, the next tick re-probes Postgres
    # and activates polling without another arrival.
    fake_redis.store.pop(key)
    Experiment._check_barriers()
    assert calls == ["barriers"]
    assert fake_redis.get(key) == b"1"


def test_barrier_cold_probe_detects_waiting_visits_from_sync_snapshot(monkeypatch):
    monkeypatch.setattr(
        "psynet.sync._waiting_barrier_instance_ids",
        lambda: {"inactive-visit-with-waiter": (None, (1, 1))},
    )
    assert _has_active_barrier_work() is True


def test_live_game_participant_callbacks_record_activity_but_tick_does_not(
    monkeypatch,
):
    from psynet.live_game.method_wrappers import _stores_json

    fake_redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", fake_redis)

    class _DummyGame:
        convert_state_to_json = False
        ready_timeout = 10.0

        def _close_unless_accepting(self, state):
            pass

        @_stores_json
        def tick(self, state, now):
            return state

        @_stores_json
        def apply(self, state, player_id, message, now, sent):
            return state

    game = _DummyGame()
    game.tick({"psynet": {"started_at": None}}, 1.0)
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY not in fake_redis.store

    game.apply(
        {
            "psynet": {
                "started_at": 1.0,
                "participant_ids": [1],
                "ends_at": None,
                "close_at": None,
            }
        },
        "1",
        {},
        2.0,
        2.0,
    )
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store
