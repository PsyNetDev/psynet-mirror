import json
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from io import BytesIO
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


@pytest.fixture(autouse=True)
def reset_clock_state():
    _reset_clock_poller_state()
    yield
    _reset_clock_poller_state()


@pytest.fixture
def fake_redis(monkeypatch):
    redis = _FakeRedis()
    monkeypatch.setattr("psynet.experiment.db.redis_conn", redis)
    return redis


def _make_experiment(timeline):
    exp = Experiment.__new__(Experiment)
    exp.timeline = timeline
    return exp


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

    # Custom ChainNetwork / StaticNetwork subclasses and custom readiness overrides stay growable.
    tm_dyn = _make_chain_maker(network_class=_DynamicSpawnChainNetwork)
    assert tm_dyn.network_class is _DynamicSpawnChainNetwork
    assert Timeline(tm_dyn).has_growable_trial_makers

    tm_sub = _make_chain_maker(network_class=_GrowableStaticSubclassNetwork)
    assert tm_sub.network_class is _GrowableStaticSubclassNetwork
    assert Timeline(tm_sub).has_growable_trial_makers

    class CustomReadyStaticMaker(ChainTrialMaker):
        def get_networks_ready_to_grow(self):
            return []

    tm_override = _make_chain_maker(
        cls=CustomReadyStaticMaker, network_class=StaticNetwork
    )
    assert tm_override.network_class is StaticNetwork
    assert Timeline(tm_override).has_growable_trial_makers

    barrier_tl = Timeline(Barrier("b1", lambda: True))
    assert barrier_tl.has_barriers and not barrier_tl.has_sync_groups

    grouper_tl = Timeline(SimpleGrouper("g1", initial_group_size=2))
    assert grouper_tl.has_barriers and grouper_tl.has_sync_groups

    plain.insert_at_start(SimpleGrouper("g2", initial_group_size=2))
    assert plain.has_barriers and plain.has_sync_groups


def test_unused_feature_pollers_skip_without_opening_transactions(
    fake_redis, monkeypatch
):
    for feature in ("barriers", "sync_groups", "recordings"):
        fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}{feature}", "0")
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)
    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)

    calls = []
    monkeypatch.setattr(
        "psynet.experiment.transaction",
        lambda *a, **kw: calls.append("tx") or nullcontext(),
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

    Experiment._grow_networks()
    Experiment._check_barriers()
    Experiment._check_sync_groups()
    Experiment._check_recording_uploads()
    assert calls == []


def test_subclass_overrides_and_finalize_schedule(fake_redis, monkeypatch):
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

    entries = [
        reg
        for reg in EXPERIMENT_TASK_REGISTRATIONS
        if reg.get("func_name") == "_finalize_pending_trials"
    ]
    assert len(entries) == 1 and dict(entries[0]["kwargs"])["seconds"] == 5


def test_dynamic_feature_flags_negative_ttls_and_racy_set_nx(fake_redis, monkeypatch):
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)
    tl = Timeline(
        for_loop(
            label="loop",
            iterate_over=lambda: [1],
            logic=lambda x: SimpleGrouper("dyn_g", initial_group_size=2),
            time_estimate_per_iteration=1,
            expected_repetitions=1,
        )
    )
    assert not tl.has_barriers and not tl.has_sync_groups
    exp = _make_experiment(tl)
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)

    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])
    work_present = [False]
    monkeypatch.setattr(
        "psynet.experiment._has_active_barrier_work", lambda: work_present[0]
    )
    calls = []
    monkeypatch.setattr("psynet.sync.check_barriers", lambda: calls.append("barriers"))

    # Active experiment caches "0:<ts>" with short 2 s TTL.
    key = f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers"
    Experiment._check_barriers()
    assert fake_redis.get(key).startswith(b"0:")
    assert fake_redis.ttls[key] == _CLOCK_FEATURE_ACTIVE_NEGATIVE_TTL_SECONDS
    assert calls == []

    # Idle experiment caches "0:<ts>" with 60 s TTL; returning traffic shortens it to 2 s.
    fake_redis.store.pop(key)
    fake_redis.set(
        _PARTICIPANT_ACTIVITY_REDIS_KEY,
        str(now_wall[0] - _CLOCK_IDLE_THRESHOLD_SECONDS - 10.0),
    )
    Experiment._check_barriers()
    assert fake_redis.ttls[key] == _CLOCK_FEATURE_NEGATIVE_TTL_SECONDS

    work_present[0] = True
    fake_redis.set(_PARTICIPANT_ACTIVITY_REDIS_KEY, str(now_wall[0]))
    now_wall[0] += _CLOCK_FEATURE_ACTIVE_NEGATIVE_TTL_SECONDS + 0.5
    Experiment._check_barriers()
    assert calls == ["barriers"] and fake_redis.get(key) == b"1"

    # SET NX must not clobber a concurrent "1" written during a cold DB probe.
    _reset_clock_poller_state()
    fake_redis.store.clear()
    calls.clear()

    def racy_probe():
        fake_redis.set(key, "1")
        return False

    monkeypatch.setattr("psynet.experiment._has_active_barrier_work", racy_probe)
    Experiment._check_barriers()
    assert fake_redis.get(key) == b"1"
    Experiment._check_barriers()
    assert calls == ["barriers"]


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


def test_activity_throttling_and_redis_outage_rate_limit(fake_redis, monkeypatch):
    now_mono = [100.0]
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    # Concurrent re-entrant call while first SET is in flight is coalesced.
    reentered = [False]
    orig_set = fake_redis.set

    def reentrant_set(key, value, **kw):
        if not reentered[0]:
            reentered[0] = True
            _record_participant_activity()
        return orig_set(key, value, **kw)

    fake_redis.set = reentrant_set
    _record_participant_activity()
    assert fake_redis.set_calls == 1

    now_mono[0] += _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS / 2
    _record_participant_activity()
    assert fake_redis.set_calls == 1

    _record_participant_activity(force=True)
    assert fake_redis.set_calls == 2

    # Repeated failures stay rate-limited and resume once Redis recovers.
    _reset_clock_poller_state()
    attempts = [0]
    fail = [True]

    class _FlakyRedis:
        def set(self, key, value, **kw):
            attempts[0] += 1
            if fail[0]:
                raise ConnectionError("redis down")
            return True

    monkeypatch.setattr("psynet.experiment.db.redis_conn", _FlakyRedis())
    _record_participant_activity()
    now_mono[0] += 1.0
    _record_participant_activity()
    assert attempts[0] == 1

    fail[0] = False
    now_mono[0] += _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS
    _record_participant_activity()
    assert attempts[0] == 2


def test_websocket_and_chat_activity_tracking(fake_redis, monkeypatch):
    exp = _make_experiment(Timeline(InfoPage("hello", time_estimate=1)))
    exp._websocket_message_handlers = {}
    monkeypatch.setattr(
        "dallinger.experiment.Experiment.handle_websocket_message",
        lambda self, *a, **kw: None,
    )
    monkeypatch.setattr("dallinger.experiment.Experiment.send", lambda self, raw: None)

    # Server broadcasts do not record activity; participant frames do.
    exp.send("chat:" + json.dumps({"type": "server_ping", "immediate": True}))
    exp.receive_message("server broadcast", channel_name="chat", participant=None)
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY not in fake_redis.store

    exp.send("chat:" + json.dumps({"sender": 7, "message": "hi", "immediate": True}))
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store

    fake_redis.store.clear()
    _reset_clock_poller_state()
    exp.receive_message("msg", channel_name="chat", participant=SimpleNamespace(id=1))
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store

    fake_redis.store.clear()
    _reset_clock_poller_state()
    exp.handle_websocket_message("ping", channel_name="chat")
    assert _PARTICIPANT_ACTIVITY_REDIS_KEY in fake_redis.store


def test_idle_backoff_upgrade_fail_open_and_barrier_waiter_cadence(
    fake_redis, monkeypatch
):
    now_mono = [100.0]
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])

    # Missing key (--update): initialized via SET NX, stays active then backs off after 5 min.
    assert _should_run_clock_poller("finalize_pending_trials") is True
    now_mono[0] += 0.5
    now_wall[0] += 0.5
    assert _should_run_clock_poller("finalize_pending_trials") is True
    assert float(fake_redis.store[_PARTICIPANT_ACTIVITY_REDIS_KEY]) == 1000.5

    now_mono[0] += _CLOCK_IDLE_THRESHOLD_SECONDS + 1.0
    now_wall[0] += _CLOCK_IDLE_THRESHOLD_SECONDS + 1.0
    assert _should_run_clock_poller("finalize_pending_trials") is True
    now_mono[0] += 5.0
    now_wall[0] += 5.0
    assert _should_run_clock_poller("finalize_pending_trials") is False
    now_mono[0] += _CLOCK_IDLE_POLL_INTERVAL_SECONDS
    now_wall[0] += _CLOCK_IDLE_POLL_INTERVAL_SECONDS
    assert _should_run_clock_poller("finalize_pending_trials") is True

    # Barrier poller ignores idle backoff while waiters/dissolving groups remain.
    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)
    exp = _make_experiment(Timeline(Barrier("b1", lambda: False)))
    monkeypatch.setattr("psynet.experiment.get_experiment", lambda: exp)
    pending = [True]
    sweeps = []
    monkeypatch.setattr(
        "psynet.sync.check_barriers",
        lambda: sweeps.append(now_mono[0]) or pending[0],
    )
    Experiment._check_barriers()
    now_mono[0] += 0.5
    Experiment._check_barriers()
    now_mono[0] += 0.5
    pending[0] = False
    Experiment._check_barriers()
    assert len(sweeps) == 3
    now_mono[0] += 5.0
    Experiment._check_barriers()
    assert len(sweeps) == 3

    # Redis GET errors fail open for both idle gate and feature gate.
    broken = SimpleNamespace(
        get=lambda k: (_ for _ in ()).throw(ConnectionError("down")),
        set=lambda k, v, **kw: (_ for _ in ()).throw(ConnectionError("down")),
    )
    monkeypatch.setattr("psynet.experiment.db.redis_conn", broken)
    assert _should_run_clock_poller("finalize_pending_trials") is True
    assert _has_used_clock_feature("barriers", False, lambda: False) is True


def test_feature_publish_coalescing_and_retry(monkeypatch):
    now_mono = [100.0]
    attempts = [0]
    fail = [True]
    store = {}

    class _FlakyRedis:
        def set(self, key, value, **kw):
            if key.startswith(_CLOCK_FEATURE_REDIS_PREFIX):
                attempts[0] += 1
            if fail[0]:
                raise ConnectionError("redis down")
            store[key] = value
            return True

    monkeypatch.setattr("psynet.experiment.time.monotonic", lambda: now_mono[0])
    monkeypatch.setattr("psynet.experiment.db.redis_conn", _FlakyRedis())

    _mark_clock_feature_used("barriers")
    assert attempts[0] == 1
    fail[0] = False
    _mark_clock_feature_used("barriers")
    assert attempts[0] == 2 and store[f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers"] == "1"

    now_mono[0] += 1.0
    _mark_clock_feature_used("barriers")
    assert attempts[0] == 2

    now_mono[0] += _CLOCK_FEATURE_PUBLISH_INTERVAL_SECONDS
    _mark_clock_feature_used("barriers")
    assert attempts[0] == 3


def test_running_realtime_game_prevents_idle_and_local_game_skips_redis(
    fake_redis, monkeypatch
):
    from psynet.live_game import LiveGame
    from psynet.live_game.testing import LocalGame

    # Listed Experiment.realtime_games keeps clock active while a RealtimeSession runs.
    now_wall = [1000.0]
    monkeypatch.setattr("psynet.experiment.time.time", lambda: now_wall[0])
    fake_redis.set(
        _PARTICIPANT_ACTIVITY_REDIS_KEY,
        str(now_wall[0] - _CLOCK_IDLE_THRESHOLD_SECONDS - 60.0),
    )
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
        "psynet.experiment.db.session", SimpleNamespace(query=lambda *a: _FakeQuery())
    )
    assert _has_running_live_games() is True and _is_clock_idle() is False
    _reset_clock_poller_state()
    running[0] = False
    assert _has_running_live_games() is False and _is_clock_idle() is True

    # LocalGame performs zero Redis I/O.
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
            set=lambda *a, **kw: redis_calls.append("set"),
            get=lambda *a, **kw: redis_calls.append("get"),
        ),
    )
    local = LocalGame(_MinimalGame, players=2)
    local.send(0, {"move": "go"})
    assert local.state["count"] == 1 and redis_calls == []


def test_media_upload_keeps_committed_file_if_redis_interrupted(tmp_path, monkeypatch):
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

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        @contextmanager
        def begin(self):
            yield

        def get(self, model, pk):
            return recording

        def query(self, model):
            return SimpleNamespace(
                filter_by=lambda **kw: SimpleNamespace(
                    with_for_update=lambda: SimpleNamespace(
                        one_or_none=lambda: recording
                    )
                )
            )

    class _SimulatedGreenletExit(BaseException):
        pass

    monkeypatch.setattr(media_upload, "Session", lambda engine: _FakeSession())
    monkeypatch.setattr(media_upload, "_authorize", lambda rec, tok: None)
    monkeypatch.setattr(media_upload, "_check_receivable", lambda rec: True)
    monkeypatch.setattr(
        "psynet.experiment._mark_clock_feature_used",
        lambda feature: (_ for _ in ()).throw(_SimulatedGreenletExit()),
    )

    payload = b"\x1a\x45\xdf\xa3audio-bytes"
    with pytest.raises(_SimulatedGreenletExit):
        media_upload._receive_recording_body(
            42, "tok", BytesIO(payload), directory=receipt_dir
        )
    assert recording.upload_status == "received"
    assert (receipt_dir / Path(recording.input_path).name).read_bytes() == payload


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
def test_real_db_probes_post_commit_savepoints_and_recovery(
    in_experiment_directory, db_session, fake_redis, monkeypatch
):
    from psynet.participant import Participant
    from psynet.sync import BarrierInstance, SyncGroup, waiting_status_payload
    from psynet.trial.record import Recording

    monkeypatch.setattr("psynet.experiment.is_experiment_launched", lambda: True)
    monkeypatch.setattr("psynet.sync._claim_barrier_instance", lambda *a, **kw: None)

    # Empty DB probes return False; missing waiting_status participant does not flip barriers.
    assert _has_active_barrier_work() is False
    assert _has_active_sync_groups() is False
    assert waiting_status_payload("missing-id", "b1")["released"] is False
    db_session.commit()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") is None

    # Savepoint rollback preserves outer feature; savepoint release waits for outer commit.
    db_session.begin()
    _schedule_clock_feature_used("sync_groups", session=db_session)
    with db_session.begin_nested() as sp:
        _schedule_clock_feature_used("barriers", session=db_session)
        sp.rollback()
    with db_session.begin_nested():
        _schedule_clock_feature_used("recordings", session=db_session)
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}recordings") is None
    db_session.commit()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") == b"1"
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}recordings") == b"1"
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") is None

    # Rolled-back SyncGroup does not flip flags; committed SyncGroup flips flags and probes True.
    fake_redis.store.clear()
    _reset_clock_poller_state()
    db_session.add(SyncGroup(group_type="rb"))
    db_session.flush()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") is None
    db_session.rollback()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") is None

    db_session.add(SyncGroup(group_type="ok"))
    db_session.commit()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}sync_groups") == b"1"
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"1"
    assert _has_active_sync_groups() is True
    assert _has_active_barrier_work() is True

    # BarrierInstance.for_arrival publishes post-commit and overrides cached "0".
    fake_redis.store.clear()
    _reset_clock_poller_state()
    fake_redis.set(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers", "0")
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
    assert BarrierInstance.for_arrival(Barrier("dyn_b", lambda: False), participant)
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"0"
    db_session.commit()
    assert fake_redis.get(f"{_CLOCK_FEATURE_REDIS_PREFIX}barriers") == b"1"

    # Pre-existing received Recording is discovered on cold clock start.
    rec = Recording(local_key="recovery", input_path="")
    rec.upload_status = "received"
    db_session.add(rec)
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
