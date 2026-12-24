"""Tests for counting requested but untaken Prolific places (issue #1173)."""

import json
import threading
import time
import uuid
from contextlib import contextmanager
from unittest.mock import PropertyMock, patch

import pytest
from dallinger import db
from dallinger.config import get_config
from dallinger.prolific import ProlificServiceException
from dallinger.recruiters import ProlificRecruiterException
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from psynet.db import forbid_commits
from psynet.experiment import ExperimentConfig, get_experiment
from psynet.participant import Participant
from psynet.pytest_psynet import path_to_test_experiment
from psynet.recruiters import (
    DevProlificRecruiter,
    GenericRecruiter,
    HotAirRecruiter,
    LabRecruiter,
    LucidRecruiter,
    MockProlificRecruiter,
    ProlificRecruiter,
)
from psynet.timeline import ModuleState, RecruitmentCriterion
from psynet.trial.static import StaticNode, StaticTrial, StaticTrialMaker


class DummyTrial(StaticTrial):
    time_estimate = 1

    def show_trial(self, experiment, participant):
        pass


def _signup_args(**kwargs):
    ids = {key: str(uuid.uuid4()) for key in ("worker_id", "hit_id", "assignment_id")}
    return {**ids, "mode": "debug", **kwargs}


def _join(experiment, **kwargs):
    participant = experiment.create_participant(**_signup_args(**kwargs))
    db.session.commit()
    return participant


def _complete(*participants):
    for participant in participants:
        participant.status = "approved"
        participant.complete = True
    db.session.commit()


def _make_trial_maker(target, cls=StaticTrialMaker, **kwargs):
    return cls(
        id_="quota",
        trial_class=DummyTrial,
        nodes=[StaticNode(definition={"x": 1})],
        expected_trials_per_participant=1,
        target_n_participants=target,
        recruit_mode="n_participants",
        **kwargs,
    )


def _set_target(experiment, target):
    """Recruit until ``target`` participants are complete, working or pending."""
    trial_maker = _make_trial_maker(target)
    experiment.recruitment_criteria = [
        RecruitmentCriterion(
            "quota", lambda experiment: trial_maker.n_participants_criterion(experiment)
        )
    ]


def _set_pending(value):
    ExperimentConfig.query.get(1).pending_places = value
    db.session.commit()


def _patch_api(recruiter, method, **kwargs):
    """Spy on a method of the simulated Prolific service, or replace it."""
    kwargs = kwargs or {"wraps": getattr(recruiter.prolificservice, method)}
    return patch.object(recruiter.prolificservice, method, **kwargs)


class _Threads:
    """Run functions in threads that each have their own database session."""

    def __init__(self):
        self.errors = []
        self.threads = []

    def start(self, function):
        def run():
            try:
                function()
            except BaseException as exc:
                self.errors.append(exc)
            finally:
                db.session.rollback()
                db.session.remove()

        self.threads.append(threading.Thread(target=run, daemon=True))
        self.threads[-1].start()

    def join(self):
        for thread in self.threads:
            thread.join(timeout=10)
        assert not any(thread.is_alive() for thread in self.threads)
        assert self.errors == []


@contextmanager
def _recorded_sql():
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(db.engine, "before_cursor_execute", record)


def test_only_prolific_recruiters_track_pending_places():
    assert ProlificRecruiter.tracks_pending_places
    assert DevProlificRecruiter.tracks_pending_places
    for cls in (
        MockProlificRecruiter,
        HotAirRecruiter,
        GenericRecruiter,
        LabRecruiter,
        LucidRecruiter,
    ):
        assert not cls.tracks_pending_places


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
class TestPendingPlaces:
    @pytest.fixture
    def experiment(self, in_experiment_directory, db_session):
        db.session.query(ModuleState).delete()
        db.session.query(Participant).delete()
        experiment = get_experiment()
        experiment.setup_experiment_config()
        experiment.setup_experiment_variables()
        _set_pending(0)
        return experiment

    @pytest.fixture
    def recruiter(self, experiment):
        config = get_config(load=True)
        for key, value in {
            "id": str(uuid.uuid4()),
            "auto_recruit": True,
            "prolific_estimated_completion_minutes": 5,
            "prolific_is_custom_screening": False,
            "prolific_project": "Project Pilot",
            "prolific_workspace": "Workspace Pilot",
            "prolific_screen_out_slots": 10,
            "prolific_recruitment_config": "{}",
        }.items():
            config.set(key, value)
        experiment.recruiter = DevProlificRecruiter()
        return experiment.recruiter

    def test_rapid_completions_do_not_overshoot_target(self, experiment, recruiter):
        _set_target(experiment, 5)
        with _patch_api(recruiter, "add_participants_to_study") as add_places:
            recruiter.open_recruitment(n=3)
            assert experiment.num_pending_places == 3
            assert not experiment.is_complete()
            p1, p2, p3 = (_join(experiment) for _ in range(3))
            assert experiment.num_pending_places == 0

            # Two completions in a row request places 4 and 5.
            for n, participant in enumerate([p1, p2], start=1):
                _complete(participant)
                experiment.recruit()
                assert add_places.call_count == n
                assert experiment.num_pending_places == n

            # The third completes while place 5 is still untaken.
            p4 = _join(experiment)
            _complete(p3)
            experiment.recruit()
            assert experiment.num_pending_places == 1
            assert not experiment.is_complete()

            p5 = _join(experiment)
            _complete(p4, p5)
            experiment.recruit()
            assert add_places.call_count == 2
            assert experiment.num_pending_places == 0
            assert experiment.is_complete()

    @pytest.mark.parametrize(
        ("explicit", "archive_need", "expected"),
        [(None, None, 2), (4, None, 4), (10, 3, 3)],
    )
    def test_opening_a_study_counts_the_places_requested(
        self, experiment, recruiter, explicit, archive_need, expected
    ):
        if explicit is not None:
            recruiter.config.set(
                "prolific_recruitment_config",
                json.dumps({"total_available_places": explicit}),
            )
        _set_pending(7)  # Left over from an earlier study.
        with (
            patch.object(
                recruiter, "_archive_remaining_participants", return_value=archive_need
            ),
            _patch_api(recruiter, "create_study") as create_study,
        ):
            recruiter.open_recruitment(n=2)
        assert create_study.call_args.kwargs["total_available_places"] == expected
        assert experiment.num_pending_places == expected

    def test_opening_a_second_study_leaves_the_count_alone(self, experiment, recruiter):
        recruiter.open_recruitment(n=3)
        _join(experiment)
        with pytest.raises(ProlificRecruiterException, match="already running"):
            recruiter.open_recruitment(n=5)
        assert experiment.num_pending_places == 2

    def test_archive_redeploy_discards_places_of_the_previous_study(
        self, experiment, recruiter
    ):
        # A custom criterion, which archive sizing calls as it is.
        _set_target(experiment, 3)
        _set_pending(3)
        with patch.object(experiment, "initial_recruitment_size", 2):
            experiment._adjust_initial_recruitment_size_for_archive()
            assert experiment.initial_recruitment_size == 2
        assert experiment.num_pending_places == 0

    def test_recruit_without_a_study_counts_no_places(self, experiment, recruiter):
        assert recruiter.open_recruitment(n=0)["items"] == []
        assert recruiter.recruit(n=1) == []
        assert experiment.num_pending_places == 0

    def test_recruit_without_auto_recruit_counts_no_places(self, experiment, recruiter):
        recruiter.config.set("auto_recruit", False)
        recruiter.open_recruitment(n=2)
        assert recruiter.recruit(n=1) is None
        assert experiment.num_pending_places == 2

    def test_places_are_reserved_before_the_request_and_released_if_it_fails(
        self, experiment, recruiter
    ):
        reserved = []

        def fail(*args, **kwargs):
            reserved.append(experiment.num_pending_places)
            raise ProlificServiceException("API error")

        _set_pending(7)
        with _patch_api(recruiter, "create_study", side_effect=fail):
            with pytest.raises(ProlificServiceException):
                recruiter.open_recruitment(n=2)
        assert experiment.num_pending_places == 0

        recruiter.open_recruitment(n=1)
        with _patch_api(recruiter, "add_participants_to_study", side_effect=fail):
            with pytest.raises(ProlificServiceException):
                recruiter.recruit(n=1)
        assert experiment.num_pending_places == 1
        assert reserved == [2, 2]

    def test_failed_recruit_releases_the_lock(self, experiment, recruiter):
        _set_target(experiment, 3)
        recruiter.open_recruitment(n=1)
        _complete(_join(experiment))
        with _patch_api(
            recruiter,
            "add_participants_to_study",
            side_effect=ProlificServiceException("API error"),
        ):
            with pytest.raises(ProlificServiceException):
                experiment.recruit()
        assert experiment.num_pending_places == 0

        threads = _Threads()
        threads.start(experiment.recruit)
        threads.join()
        assert experiment.num_pending_places == 1

    @pytest.mark.parametrize(("target", "expected_requests"), [(3, 1), (4, 2)])
    def test_concurrent_recruit_calls_take_turns(
        self, experiment, recruiter, target, expected_requests
    ):
        _set_target(experiment, target)
        recruiter.open_recruitment(n=2)
        _complete(_join(experiment), _join(experiment))
        places = 2

        def get_then_patch(study_id, number_to_add):
            # As in Dallinger, overlapping calls would lose an update.
            nonlocal places
            current = places
            time.sleep(0.15)
            places = current + number_to_add
            return {"id": study_id, "total_available_places": places}

        barrier = threading.Barrier(2)

        def recruit():
            barrier.wait(timeout=5)
            experiment.recruit()

        threads = _Threads()
        with _patch_api(
            recruiter, "add_participants_to_study", side_effect=get_then_patch
        ) as add_places:
            threads.start(recruit)
            threads.start(recruit)
            threads.join()
        assert add_places.call_count == expected_requests
        assert places == target
        assert experiment.num_pending_places == expected_requests

    def test_signup_during_a_request_takes_the_reserved_place(
        self, experiment, recruiter
    ):
        _set_target(experiment, 3)
        recruiter.open_recruitment(n=1)
        _complete(_join(experiment))
        requesting, respond = threading.Event(), threading.Event()

        def slow_request(*args, **kwargs):
            requesting.set()
            assert respond.wait(timeout=5)

        threads = _Threads()
        with _patch_api(
            recruiter, "add_participants_to_study", side_effect=slow_request
        ):
            threads.start(experiment.recruit)
            assert requesting.wait(timeout=5)
            assert experiment.num_pending_places == 1
            _join(experiment)
            respond.set()
            threads.join()
        assert experiment.num_pending_places == 0

    def test_experiment_var_write_before_recruit_does_not_deadlock(
        self, experiment, recruiter
    ):
        """``recruit()`` must release the row lock before waiting for its own lock.

        The first call holds the recruit lock and still has to reserve a place,
        which needs the row that the second caller has written to.
        """
        recruiter.open_recruitment(n=1)
        checking, row_locked = threading.Event(), threading.Event()

        def criterion(experiment):
            if not checking.is_set():
                checking.set()
                assert row_locked.wait(timeout=5)
            return True

        def write_then_recruit():
            assert checking.wait(timeout=5)
            experiment.var.some_key = "some_value"
            db.session.flush()
            row_locked.set()
            experiment.recruit()

        experiment.recruitment_criteria = [RecruitmentCriterion("gated", criterion)]
        threads = _Threads()
        with patch("psynet.experiment._RECRUIT_LOCK_TIMEOUT_SECONDS", 2):
            threads.start(experiment.recruit)
            threads.start(write_then_recruit)
            threads.join()
        assert experiment.var.some_key == "some_value"
        assert experiment.num_pending_places == 3

    def test_recruit_lock_is_safe_behind_pgbouncer(self, experiment, recruiter):
        """Session-level advisory locks break under transaction pooling."""
        _set_target(experiment, 2)
        recruiter.open_recruitment(n=1)
        with _recorded_sql() as statements:
            experiment.recruit()
        locks = [s for s in statements if "pg_advisory" in s]
        assert locks and all("pg_advisory_xact_lock" in s for s in locks)

    @pytest.mark.parametrize("auto_recruit", [True, False])
    def test_recruitment_is_refused_where_commits_are_forbidden(
        self, experiment, recruiter, auto_recruit
    ):
        with forbid_commits("CodeBlock"):
            with pytest.raises(RuntimeError, match="AsyncCodeBlock"):
                recruiter.open_recruitment(n=2)
        assert experiment.num_pending_places == 0

        recruiter.open_recruitment(n=1)
        recruiter.config.set("auto_recruit", auto_recruit)
        with forbid_commits("CodeBlock"):
            with pytest.raises(RuntimeError, match="AsyncCodeBlock"):
                experiment.recruit()
        assert experiment.num_pending_places == 1

    def test_only_new_prolific_participants_take_a_place(self, experiment, recruiter):
        recruiter.open_recruitment(n=2)
        _join(experiment, recruiter_name="bots")
        assert experiment.num_pending_places == 2

        assignment_id = str(uuid.uuid4())
        for _ in range(2):  # The second is a re-entry.
            _join(experiment, assignment_id=assignment_id)
            assert experiment.num_pending_places == 1

        experiment.create_participant(**_signup_args())
        assert experiment.num_pending_places == 0
        db.session.rollback()
        assert experiment.num_pending_places == 1

        for _ in range(2):  # One more than was requested.
            _join(experiment, recruiter_name=recruiter.nickname)
            assert experiment.num_pending_places == 0

    def test_signup_fails_if_the_count_cannot_be_locked(self, experiment, recruiter):
        recruiter.open_recruitment(n=2)
        locked, release = threading.Event(), threading.Event()

        def hold_row():
            ExperimentConfig.query.with_for_update().get(1)
            locked.set()
            release.wait(timeout=5)

        threads = _Threads()
        threads.start(hold_row)
        try:
            assert locked.wait(timeout=5)
            db.session.execute(text("SET LOCAL lock_timeout = '100ms'"))
            with pytest.raises(OperationalError):
                experiment.create_participant(**_signup_args())
        finally:
            db.session.rollback()
            release.set()
        threads.join()
        assert experiment.num_pending_places == 2

    @pytest.mark.parametrize("completion", ["experiment", "trial_maker"])
    def test_criterion_reads_all_counts_in_one_statement(
        self, experiment, recruiter, completion
    ):
        """Otherwise a signup between two reads could be missed by both."""
        trial_maker = _make_trial_maker(2, n_participants_completion=completion)
        recruiter.open_recruitment(n=2)
        participant = _join(experiment)
        if completion == "trial_maker":
            trial_maker.start(participant)
            trial_maker.end(participant)
            db.session.commit()
        else:
            _complete(participant)

        # 1 complete + 1 pending
        with _recorded_sql() as statements:
            assert not trial_maker.n_participants_criterion(experiment)
        assert len([s for s in statements if s.startswith("SELECT")]) == 1
        trial_maker.target_n_participants = 3
        assert trial_maker.n_participants_criterion(experiment)

        # 1 complete + 1 working
        _join(experiment)
        assert trial_maker.n_participants_criterion(experiment)
        trial_maker.target_n_participants = 2
        assert not trial_maker.n_participants_criterion(experiment)

    @pytest.mark.parametrize(
        "overridden", ["n_complete_participants", "n_working_participants"]
    )
    def test_criterion_respects_overridden_counts(
        self, experiment, recruiter, overridden
    ):
        cls = type("Custom", (StaticTrialMaker,), {overridden: property(lambda _: 2)})
        recruiter.open_recruitment(n=1)
        assert not _make_trial_maker(3, cls).n_participants_criterion(experiment)
        assert _make_trial_maker(4, cls).n_participants_criterion(experiment)

    def test_other_recruiters_ignore_pending_places(self, experiment):
        experiment.recruiter = HotAirRecruiter()
        _set_pending(5)
        assert experiment.num_pending_places == 0
        assert _make_trial_maker(1).n_participants_criterion(experiment)

    def test_completion_and_status_ignore_untaken_places(self, experiment, recruiter):
        def status_needs_more():
            with patch("psynet.experiment.get_experiment", return_value=experiment):
                return experiment.format_recruiter_status(
                    {"recruiter_name": recruiter.nickname, "study_status": "ACTIVE"}
                )["need_more_participants"]

        _set_target(experiment, 2)
        recruiter.open_recruitment(n=3)
        for _ in range(2):
            assert not experiment.need_more_participants
            assert not experiment.is_complete()
            assert status_needs_more()
            _complete(_join(experiment))
        assert experiment.num_pending_places == 1
        assert experiment.is_complete()
        assert not status_needs_more()

    def test_experiment_is_complete_once_the_payment_limit_is_reached(
        self, experiment, recruiter
    ):
        _set_target(experiment, 5)
        recruiter.open_recruitment(n=2)
        experiment.var.soft_max_experiment_payment = 1.0
        with (
            patch.object(experiment, "amount_spent", return_value=2.0),
            patch.object(experiment, "ensure_soft_max_experiment_payment_email_sent"),
        ):
            assert experiment.is_complete()

    def test_is_complete_counts_working_participants_last(self, experiment):
        """A participant who signs up during the check must still be seen."""
        n_working = 0

        def need_more():
            nonlocal n_working
            n_working = 1
            return False

        cls = type(experiment)
        with (
            patch.object(
                cls, "need_more_participants", PropertyMock(side_effect=need_more)
            ),
            patch.object(
                cls,
                "num_working_participants",
                PropertyMock(side_effect=lambda: n_working),
            ),
        ):
            assert not experiment.is_complete()
