import json
import threading
import time
import uuid
from unittest.mock import PropertyMock, patch

import pytest
from dallinger import db
from dallinger.config import get_config
from dallinger.prolific import ProlificServiceException
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from psynet.db import forbid_commits
from psynet.experiment import ExperimentConfig, get_experiment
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
from psynet.timeline import RecruitmentCriterion
from psynet.trial.static import StaticNode, StaticTrial, StaticTrialMaker


class DummyTrial(StaticTrial):
    time_estimate = 1

    def show_trial(self, experiment, participant):
        pass


def _uid():
    return str(uuid.uuid4())


def _join_participant(experiment, *, assignment_id=None, recruiter_name="DEFAULT"):
    kwargs = dict(
        worker_id=_uid(),
        hit_id=_uid(),
        assignment_id=assignment_id or _uid(),
        mode="debug",
    )
    if recruiter_name == "DEFAULT":
        kwargs["recruiter_name"] = experiment.recruiter.nickname
    elif recruiter_name is not None:
        kwargs["recruiter_name"] = recruiter_name
    participant = experiment.create_participant(**kwargs)
    db.session.commit()
    return participant


def _complete_participant(participant):
    participant.status = "approved"
    participant.complete = True
    db.session.commit()


def _make_trial_maker(
    *, target_n_participants, n_participants_completion="experiment", id_="quota"
):
    return StaticTrialMaker(
        id_=id_,
        trial_class=DummyTrial,
        nodes=[StaticNode(definition={"x": 1})],
        expected_trials_per_participant=1,
        target_n_participants=target_n_participants,
        recruit_mode="n_participants",
        n_participants_completion=n_participants_completion,
    )


def _setup_dev_prolific(experiment, *, auto_recruit=True, recruitment_config=None):
    experiment.setup_experiment_config()
    experiment.setup_experiment_variables()
    config = get_config(load=True)
    config.set("id", _uid())
    config.set("auto_recruit", auto_recruit)
    config.set("prolific_estimated_completion_minutes", 5)
    config.set("prolific_is_custom_screening", False)
    config.set("prolific_project", "Project Pilot")
    config.set("prolific_workspace", "Workspace Pilot")
    config.set("prolific_screen_out_slots", 10)
    config.set("prolific_recruitment_config", json.dumps(recruitment_config or {}))
    recruiter = DevProlificRecruiter()
    experiment.recruiter = recruiter
    return recruiter


def test_recruiter_tracks_pending_places_flags():
    assert ProlificRecruiter.tracks_pending_places is True
    assert DevProlificRecruiter.tracks_pending_places is True
    assert MockProlificRecruiter.tracks_pending_places is False
    assert HotAirRecruiter.tracks_pending_places is False
    assert GenericRecruiter.tracks_pending_places is False
    assert LabRecruiter.tracks_pending_places is False
    assert LucidRecruiter.tracks_pending_places is False


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
class TestPendingPlaces:
    @pytest.fixture(autouse=True)
    def _clean_db(self, db_session):
        from psynet.participant import Participant
        from psynet.timeline import ModuleState

        db.session.query(ModuleState).delete()
        db.session.query(Participant).delete()
        config_row = ExperimentConfig.query.get(1)
        if config_row is not None:
            config_row.pending_places = 0
        db.session.commit()

    def test_rapid_completions_do_not_overshoot_target(self, db_session):
        """Reproduces issue #1173: rapid completions before new places are taken."""
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=5)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        with patch.object(
            recruiter.prolificservice,
            "add_participants_to_study",
            wraps=recruiter.prolificservice.add_participants_to_study,
        ) as add_places:
            recruiter.open_recruitment(n=3)
            db.session.commit()
            assert experiment.num_pending_places == 3
            assert not experiment.is_complete()

            p1 = _join_participant(experiment)
            p2 = _join_participant(experiment)
            p3 = _join_participant(experiment)
            assert experiment.num_pending_places == 0

            # First completion: 1 complete + 2 working + 0 pending = 3 < 5 -> recruit #4
            _complete_participant(p1)
            experiment.recruit()
            assert add_places.call_count == 1
            assert experiment.num_pending_places == 1

            # Second completion before #4 arrives: 2 + 1 + 1 = 4 < 5 -> recruit #5
            _complete_participant(p2)
            experiment.recruit()
            assert add_places.call_count == 2
            assert experiment.num_pending_places == 2

            # Participant 4 arrives; place #5 is still untaken
            p4 = _join_participant(experiment)
            assert experiment.num_pending_places == 1

            # Third completion while #5 is still pending: 3 + 1 + 1 = 5 -> must NOT recruit #6
            _complete_participant(p3)
            experiment.recruit()
            assert add_places.call_count == 2
            assert experiment.num_pending_places == 1
            assert not experiment.need_more_participants
            assert not experiment.is_complete()

            # Participant 4 completes while #5 is still pending: not complete yet
            _complete_participant(p4)
            experiment.recruit()
            assert add_places.call_count == 2
            assert not experiment.is_complete()

            # Participant 5 arrives and completes: experiment is now complete
            p5 = _join_participant(experiment)
            assert experiment.num_pending_places == 0
            assert not experiment.is_complete()

            _complete_participant(p5)
            experiment.recruit()
            assert add_places.call_count == 2
            assert experiment.num_pending_places == 0
            assert experiment.is_complete()

    def test_auto_recruit_false_does_not_tally_pending_places(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=False)
        recruiter.open_recruitment(n=2)
        db.session.commit()
        assert experiment.num_pending_places == 2

        _join_participant(experiment)
        _join_participant(experiment)
        assert experiment.num_pending_places == 0

        assert recruiter.recruit(n=1) is None
        db.session.commit()
        assert experiment.num_pending_places == 0

    def test_open_recruitment_respects_explicit_total_available_places(
        self, db_session
    ):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(
            experiment,
            auto_recruit=True,
            recruitment_config={"total_available_places": 4},
        )
        recruiter.open_recruitment(n=2)
        db.session.commit()
        assert experiment.num_pending_places == 4

    def test_open_recruitment_resets_stale_pending_places(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)

        # Simulate stale pending_places carried over from a restored archive.
        config_row = ExperimentConfig.query.get(1)
        config_row.pending_places = 3
        db.session.commit()
        assert experiment.num_pending_places == 3

        # If study creation fails, pending_places resets to 0 rather than
        # keeping stale places.
        with patch.object(
            recruiter.prolificservice,
            "create_study",
            side_effect=ProlificServiceException("create_study failed"),
        ):
            with pytest.raises(ProlificServiceException):
                recruiter.open_recruitment(n=2)
        assert experiment.num_pending_places == 0

        # When opening a new study with stale pending_places, the count is
        # replaced with n (2), not added (5).
        config_row = ExperimentConfig.query.get(1)
        config_row.pending_places = 3
        db.session.commit()
        assert experiment.num_pending_places == 3

        recruiter.open_recruitment(n=2)
        db.session.commit()
        assert experiment.num_pending_places == 2

    def test_archive_redeploy_discards_places_of_the_previous_study(self, db_session):
        experiment = get_experiment()
        _setup_dev_prolific(experiment)
        trial_maker = _make_trial_maker(target_n_participants=3)
        ExperimentConfig.query.get(1).pending_places = 3
        db.session.commit()

        with (
            # A custom criterion, which archive sizing calls as it is.
            patch.object(
                experiment,
                "recruitment_criteria",
                [
                    RecruitmentCriterion(
                        "quota",
                        lambda experiment: trial_maker.n_participants_criterion(
                            experiment
                        ),
                    )
                ],
            ),
            patch.object(experiment, "initial_recruitment_size", 2),
        ):
            experiment._adjust_initial_recruitment_size_for_archive()
            assert experiment.initial_recruitment_size == 2
        assert experiment.num_pending_places == 0

    def test_archive_redeploy_counts_places_after_the_cap(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(
            experiment, recruitment_config={"total_available_places": 10}
        )
        with (
            patch.object(recruiter, "_archive_remaining_participants", return_value=2),
            patch.object(
                recruiter.prolificservice,
                "create_study",
                wraps=recruiter.prolificservice.create_study,
            ) as create_study,
        ):
            recruiter.open_recruitment(n=5)
        assert create_study.call_args.kwargs["total_available_places"] == 2
        assert experiment.num_pending_places == 2

    def test_recruit_without_a_study_counts_no_places(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment)
        assert recruiter.open_recruitment(n=0)["items"] == []
        assert recruiter.recruit(n=1) == []
        assert experiment.num_pending_places == 0

    def test_failed_recruit_call_does_not_tally_pending_place(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        recruiter.open_recruitment(n=1)
        db.session.commit()
        _join_participant(experiment)
        assert experiment.num_pending_places == 0

        with patch.object(
            recruiter.prolificservice,
            "add_participants_to_study",
            side_effect=ProlificServiceException("API error"),
        ):
            with pytest.raises(ProlificServiceException):
                recruiter.recruit(n=1)
        db.session.rollback()
        assert experiment.num_pending_places == 0

    def test_create_participant_floors_pending_places_at_zero(self, db_session):
        experiment = get_experiment()
        _setup_dev_prolific(experiment, auto_recruit=True)
        assert experiment.num_pending_places == 0

        _join_participant(experiment)
        assert experiment.num_pending_places == 0

    def test_trial_maker_completion_mode_counts_pending_places(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(
            target_n_participants=3, n_participants_completion="trial_maker"
        )
        recruiter.open_recruitment(n=2)
        db.session.commit()

        p1 = _join_participant(experiment)
        trial_maker.start(p1)
        trial_maker.end(p1)
        db.session.commit()

        # 1 complete + 0 working + 1 pending = 2 < 3 -> still needs 1 more
        assert trial_maker.n_participants_criterion(experiment)

        recruiter.recruit(n=1)
        db.session.commit()
        # 1 complete + 0 working + 2 pending = 3 -> no more needed
        assert not trial_maker.n_participants_criterion(experiment)

    def test_non_slot_recruiter_ignores_pending_places(self, db_session):
        experiment = get_experiment()
        experiment.setup_experiment_config()
        experiment.recruiter = HotAirRecruiter()
        trial_maker = _make_trial_maker(target_n_participants=1)

        config_row = ExperimentConfig.query.get(1)
        config_row.pending_places = 5
        db.session.commit()

        assert experiment.num_pending_places == 0
        assert trial_maker.n_participants_criterion(experiment)

    def test_concurrent_recruit_calls_serialize_and_do_not_overshoot(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=3)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        recruiter.open_recruitment(n=2)
        db.session.commit()
        p1 = _join_participant(experiment)
        p2 = _join_participant(experiment)
        _complete_participant(p1)
        _complete_participant(p2)
        # 2 complete + 0 working + 0 pending = 2 < 3 -> exactly 1 place needed

        barrier = threading.Barrier(2)
        errors = []
        recruit_calls = []
        call_lock = threading.Lock()
        orig_add = recruiter.prolificservice.add_participants_to_study

        def tracked_add(*args, **kwargs):
            with call_lock:
                recruit_calls.append(1)
            return orig_add(*args, **kwargs)

        def worker():
            try:
                barrier.wait(timeout=5)
                experiment.recruit()
            except BaseException as exc:
                errors.append(exc)
            finally:
                db.session.remove()

        with patch.object(
            recruiter.prolificservice,
            "add_participants_to_study",
            side_effect=tracked_add,
        ):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

        assert not t1.is_alive() and not t2.is_alive()
        assert not errors
        assert len(recruit_calls) == 1
        assert experiment.num_pending_places == 1

    def test_experiment_recruit_releases_lock_and_preserves_pending_on_api_error(
        self, db_session
    ):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=3)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        recruiter.open_recruitment(n=1)
        db.session.commit()
        p1 = _join_participant(experiment)
        _complete_participant(p1)
        assert experiment.num_pending_places == 0

        with patch.object(
            recruiter.prolificservice,
            "add_participants_to_study",
            side_effect=ProlificServiceException("API error"),
        ):
            with pytest.raises(ProlificServiceException):
                experiment.recruit()

        assert experiment.num_pending_places == 0

        # Verify the advisory lock was released on rollback by recruiting from
        # another thread/session without blocking.
        errors = []

        def follow_up_recruit():
            try:
                experiment.recruit()
            except BaseException as exc:
                errors.append(exc)
            finally:
                db.session.remove()

        t = threading.Thread(target=follow_up_recruit)
        t.start()
        t.join(timeout=5)
        assert not t.is_alive(), "Follow-up recruit blocked on unreleased lock"
        assert not errors
        assert experiment.num_pending_places == 1

    def test_recruit_io_does_not_block_participant_creation(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=3)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        recruiter.open_recruitment(n=1)
        db.session.commit()
        p1 = _join_participant(experiment)
        _complete_participant(p1)
        # 1 complete + 0 working + 0 pending = 1 < 3 -> recruit() will call Prolific API
        assert experiment.num_pending_places == 0

        in_api_call = threading.Event()
        allow_api_return = threading.Event()
        orig_add = recruiter.prolificservice.add_participants_to_study
        errors = []

        def slow_add(*args, **kwargs):
            in_api_call.set()
            assert allow_api_return.wait(timeout=5)
            return orig_add(*args, **kwargs)

        def run_recruit():
            try:
                experiment.recruit()
            except BaseException as exc:
                errors.append(exc)
            finally:
                db.session.remove()

        with patch.object(
            recruiter.prolificservice,
            "add_participants_to_study",
            side_effect=slow_add,
        ):
            t = threading.Thread(target=run_recruit)
            t.start()
            assert in_api_call.wait(timeout=5)

            # Place is optimistically reserved before the HTTP call, so an early
            # participant signing up while Prolific's response is still in flight
            # does not block and cleanly consumes the reserved place instead of
            # leaving a phantom pending place after recruit() returns.
            assert experiment.num_pending_places == 1
            _join_participant(experiment)
            assert experiment.num_pending_places == 0

            allow_api_return.set()
            t.join(timeout=5)

        assert not t.is_alive()
        assert not errors
        assert experiment.num_pending_places == 0

    def test_optimistic_reservation_released_on_api_error(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)

        # open_recruitment reserves before calling create_study and releases on failure.
        seen_during_open = []

        def failing_create_study(*args, **kwargs):
            seen_during_open.append(experiment.num_pending_places)
            raise ProlificServiceException("create_study failed")

        with patch.object(
            recruiter.prolificservice,
            "create_study",
            side_effect=failing_create_study,
        ):
            with pytest.raises(ProlificServiceException):
                recruiter.open_recruitment(n=2)

        assert seen_during_open == [2]
        assert experiment.num_pending_places == 0

        # recruit reserves before calling add_participants_to_study and releases on failure.
        recruiter.open_recruitment(n=1)
        _join_participant(experiment)
        assert experiment.num_pending_places == 0

        seen_during_recruit = []

        def failing_add(*args, **kwargs):
            seen_during_recruit.append(experiment.num_pending_places)
            raise ProlificServiceException("add_participants_to_study failed")

        with patch.object(
            recruiter.prolificservice,
            "add_participants_to_study",
            side_effect=failing_add,
        ):
            with pytest.raises(ProlificServiceException):
                recruiter.recruit(n=1)

        assert seen_during_recruit == [1]
        assert experiment.num_pending_places == 0

    @pytest.mark.parametrize("completion_mode", ["experiment", "trial_maker"])
    def test_n_participants_criterion_reads_single_sql_snapshot(
        self, db_session, completion_mode
    ):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(
            target_n_participants=2, n_participants_completion=completion_mode
        )
        recruiter.open_recruitment(n=2)

        p1 = _join_participant(experiment)
        if completion_mode == "trial_maker":
            trial_maker.start(p1)
            trial_maker.end(p1)
            db.session.commit()
        else:
            _complete_participant(p1)

        # 1 complete + 0 working + 1 pending == 2 -> quota met
        select_statements = []

        def record_select(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                select_statements.append(statement)

        event.listen(db.engine, "before_cursor_execute", record_select)
        try:
            assert not trial_maker.n_participants_criterion(experiment)
        finally:
            event.remove(db.engine, "before_cursor_execute", record_select)

        assert len(select_statements) == 1

        # Once the pending participant signs up (1 complete + 1 working + 0 pending == 2),
        # the single-snapshot criterion still reports quota met.
        _join_participant(experiment)
        assert experiment.num_pending_places == 0
        assert not trial_maker.n_participants_criterion(experiment)

    def test_is_complete_checks_need_more_participants_before_working_count(
        self, db_session
    ):
        experiment = get_experiment()
        _setup_dev_prolific(experiment, auto_recruit=True)
        call_order = []

        def record_need_more():
            call_order.append("need_more_participants")
            return False

        def record_working():
            call_order.append("num_working_participants")
            return 0

        with (
            patch.object(
                type(experiment),
                "need_more_participants",
                new_callable=PropertyMock,
                side_effect=record_need_more,
            ),
            patch.object(
                type(experiment),
                "num_working_participants",
                new_callable=PropertyMock,
                side_effect=record_working,
            ),
        ):
            assert experiment.is_complete() is True

        assert call_order == ["need_more_participants", "num_working_participants"]

        # When need_more_participants is True, num_working_participants is not read.
        call_order.clear()
        with (
            patch.object(
                type(experiment),
                "need_more_participants",
                new_callable=PropertyMock,
                side_effect=lambda: call_order.append("need_more_participants") or True,
            ),
            patch.object(
                type(experiment),
                "num_working_participants",
                new_callable=PropertyMock,
                side_effect=record_working,
            ),
        ):
            assert experiment.is_complete() is False

        assert call_order == ["need_more_participants"]

    def test_create_participant_rollback_preserves_pending_places(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        recruiter.open_recruitment(n=2)
        db.session.commit()
        assert experiment.num_pending_places == 2

        experiment.create_participant(
            worker_id=_uid(),
            hit_id=_uid(),
            assignment_id=_uid(),
            mode="debug",
            recruiter_name=recruiter.nickname,
        )
        assert experiment.num_pending_places == 1

        db.session.rollback()
        assert experiment.num_pending_places == 2

    def test_duplicate_assignment_id_does_not_double_decrement(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        recruiter.open_recruitment(n=3)
        db.session.commit()
        assert experiment.num_pending_places == 3

        shared_assignment_id = _uid()
        _join_participant(experiment, assignment_id=shared_assignment_id)
        assert experiment.num_pending_places == 2

        # Re-entry with the same assignment_id must not consume another place.
        _join_participant(experiment, assignment_id=shared_assignment_id)
        assert experiment.num_pending_places == 2

    def test_non_slot_recruiter_participant_does_not_decrement_pending_places(
        self, db_session
    ):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        recruiter.open_recruitment(n=3)
        db.session.commit()
        assert experiment.num_pending_places == 3

        _join_participant(experiment, recruiter_name="bots")
        _join_participant(experiment, recruiter_name="hotair")
        assert experiment.num_pending_places == 3

        # Omitting recruiter_name defaults to experiment.recruiter.nickname and decrements.
        _join_participant(experiment, recruiter_name=None)
        assert experiment.num_pending_places == 2

    def test_is_complete_when_target_already_met_with_extra_pending_places(
        self, db_session
    ):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=2)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        # Open 3 places for a target of 2 (e.g. initial_recruitment_size > target).
        recruiter.open_recruitment(n=3)
        db.session.commit()
        assert experiment.num_pending_places == 3
        assert not experiment.is_complete()

        p1 = _join_participant(experiment)
        _complete_participant(p1)
        # 1 complete < 2 target, 2 pending -> still waiting for 2nd participant
        assert not experiment.is_complete()

        p2 = _join_participant(experiment)
        _complete_participant(p2)
        # 2 complete == 2 target, 1 untaken pending place -> experiment IS complete
        assert experiment.num_pending_places == 1
        assert experiment.is_complete()

    def test_is_complete_when_soft_max_payment_reached_with_pending_places(
        self, db_session
    ):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=5)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        recruiter.open_recruitment(n=2)
        db.session.commit()
        assert experiment.num_pending_places == 2
        assert not experiment.is_complete()

        experiment.var.soft_max_experiment_payment = 1.0
        with (
            patch.object(experiment, "amount_spent", return_value=2.0),
            patch.object(experiment, "ensure_soft_max_experiment_payment_email_sent"),
        ):
            assert not experiment.need_more_participants
            assert experiment.is_complete()

    def test_experiment_var_write_before_recruit_does_not_deadlock(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=4)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        recruiter.open_recruitment(n=2)
        db.session.commit()
        p1 = _join_participant(experiment)
        p2 = _join_participant(experiment)
        _complete_participant(p1)
        _complete_participant(p2)
        # 2 complete + 0 working + 0 pending = 2 < 4 -> both workers can recruit

        worker_b_in_api = threading.Event()
        worker_a_entering_recruit = threading.Event()
        allow_b_to_finish = threading.Event()
        orig_add = recruiter.prolificservice.add_participants_to_study
        errors = []
        first_call = True
        call_lock = threading.Lock()

        def gated_add(*args, **kwargs):
            nonlocal first_call
            with call_lock:
                is_first = first_call
                first_call = False
            if is_first:
                worker_b_in_api.set()
                assert allow_b_to_finish.wait(timeout=5)
            return orig_add(*args, **kwargs)

        def worker_b():
            try:
                experiment.recruit()
            except BaseException as exc:
                errors.append(exc)
            finally:
                db.session.remove()

        def worker_a():
            try:
                assert worker_b_in_api.wait(timeout=5)
                # Acquire a row lock on ExperimentConfig(id=1) before calling
                # recruit(); recruit() must commit first so lock ordering
                # (advisory lock -> ExperimentConfig row lock) is preserved.
                experiment.var.some_key = "some_value"
                db.session.flush()
                worker_a_entering_recruit.set()
                experiment.recruit()
            except BaseException as exc:
                errors.append(exc)
            finally:
                db.session.remove()

        with patch.object(
            recruiter.prolificservice,
            "add_participants_to_study",
            side_effect=gated_add,
        ):
            tb = threading.Thread(target=worker_b)
            ta = threading.Thread(target=worker_a)
            tb.start()
            ta.start()
            assert worker_a_entering_recruit.wait(timeout=5)
            time.sleep(0.1)
            allow_b_to_finish.set()
            tb.join(timeout=10)
            ta.join(timeout=10)

        assert not tb.is_alive() and not ta.is_alive()
        assert not errors
        assert experiment.var.some_key == "some_value"
        assert experiment.num_pending_places == 2

    def test_lock_timeout_on_experiment_config_propagates(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        recruiter.open_recruitment(n=2)
        db.session.commit()
        assert experiment.num_pending_places == 2

        row_locked = threading.Event()
        release_lock = threading.Event()
        holder_errors = []

        def hold_config_row_lock():
            try:
                ExperimentConfig.query.with_for_update().get(1)
                row_locked.set()
                release_lock.wait(timeout=5)
            except BaseException as exc:
                holder_errors.append(exc)
            finally:
                db.session.rollback()
                db.session.remove()

        t = threading.Thread(target=hold_config_row_lock)
        t.start()
        try:
            assert row_locked.wait(timeout=5)
            db.session.execute(text("SET LOCAL lock_timeout = '100ms'"))
            with pytest.raises(OperationalError):
                experiment.create_participant(
                    worker_id=_uid(),
                    hit_id=_uid(),
                    assignment_id=_uid(),
                    mode="debug",
                    recruiter_name=recruiter.nickname,
                )
        finally:
            db.session.rollback()
            release_lock.set()
            t.join(timeout=5)

        assert not holder_errors
        assert experiment.num_pending_places == 2

    def test_format_recruiter_status_ignores_pending_places(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=3)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        recruiter.open_recruitment(n=3)
        db.session.commit()
        assert experiment.num_pending_places == 3
        assert not experiment.need_more_participants

        with patch("psynet.experiment.get_experiment", return_value=experiment):
            status = experiment.format_recruiter_status(
                {"recruiter_name": recruiter.nickname, "study_status": "ACTIVE"}
            )
        assert status["need_more_participants"] is True

        for _ in range(3):
            p = _join_participant(experiment)
            _complete_participant(p)

        with patch("psynet.experiment.get_experiment", return_value=experiment):
            status = experiment.format_recruiter_status(
                {"recruiter_name": recruiter.nickname, "study_status": "ACTIVE"}
            )
        assert status["need_more_participants"] is False

    def test_concurrent_recruit_calls_serialize_prolific_get_and_patch(
        self, db_session
    ):
        """Advisory lock stays held across reservation commit and Prolific GET+PATCH."""
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=4)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        recruiter.open_recruitment(n=2)
        db.session.commit()
        p1 = _join_participant(experiment)
        p2 = _join_participant(experiment)
        _complete_participant(p1)
        _complete_participant(p2)
        # 2 complete + 0 working + 0 pending = 2 < 4 -> both threads legitimately
        # need to add a place.

        remote_state = {"total_available_places": 2}
        in_flight = 0
        max_in_flight = 0
        state_lock = threading.Lock()
        barrier = threading.Barrier(2)
        errors = []

        def simulated_get_patch(study_id, number_to_add):
            nonlocal in_flight, max_in_flight
            with state_lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                current = remote_state["total_available_places"]
            # Delay between GET and PATCH so an overlapping caller would cause
            # a lost update if the advisory lock were released on commit.
            time.sleep(0.15)
            with state_lock:
                updated = current + number_to_add
                remote_state["total_available_places"] = updated
                in_flight -= 1
            return {"id": study_id, "total_available_places": updated}

        def worker():
            try:
                barrier.wait(timeout=5)
                experiment.recruit()
            except BaseException as exc:
                errors.append(exc)
            finally:
                db.session.remove()

        with patch.object(
            recruiter.prolificservice,
            "add_participants_to_study",
            side_effect=simulated_get_patch,
        ):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

        assert not t1.is_alive() and not t2.is_alive()
        assert not errors
        assert max_in_flight == 1
        assert remote_state["total_available_places"] == 4
        assert experiment.num_pending_places == 2

    def test_n_participants_criterion_respects_overridden_count_properties(
        self, db_session
    ):
        class CustomCompleteTrialMaker(StaticTrialMaker):
            @property
            def n_complete_participants(self):
                return 2

        class CustomWorkingTrialMaker(StaticTrialMaker):
            @property
            def n_working_participants(self):
                return 2

        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        recruiter.open_recruitment(n=1)
        db.session.commit()
        assert experiment.num_pending_places == 1

        complete_override_tm = CustomCompleteTrialMaker(
            id_="custom_complete",
            trial_class=DummyTrial,
            nodes=[StaticNode(definition={"x": 1})],
            expected_trials_per_participant=1,
            target_n_participants=3,
            recruit_mode="n_participants",
        )
        # 2 (override) + 0 + 1 pending == 3 -> quota met
        assert not complete_override_tm.n_participants_criterion(experiment)

        working_override_tm = CustomWorkingTrialMaker(
            id_="custom_working",
            trial_class=DummyTrial,
            nodes=[StaticNode(definition={"x": 1})],
            expected_trials_per_participant=1,
            target_n_participants=3,
            recruit_mode="n_participants",
        )
        # 0 + 2 (override) + 1 pending == 3 -> quota met
        assert not working_override_tm.n_participants_criterion(experiment)

    def test_forbidden_external_call_does_not_mutate_pending_places(self, db_session):
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)

        with forbid_commits("test_guard"):
            with pytest.raises(RuntimeError):
                recruiter.open_recruitment(n=2)
        assert experiment.num_pending_places == 0

        recruiter.open_recruitment(n=1)
        db.session.commit()
        assert experiment.num_pending_places == 1

        with forbid_commits("test_guard"):
            with pytest.raises(RuntimeError):
                recruiter.recruit(n=1)
        assert experiment.num_pending_places == 1

    def test_recruit_uses_transaction_advisory_lock(self, db_session):
        """Recruit lock uses pg_advisory_xact_lock for PgBouncer transaction-pool safety."""
        experiment = get_experiment()
        recruiter = _setup_dev_prolific(experiment, auto_recruit=True)
        trial_maker = _make_trial_maker(target_n_participants=2)
        experiment.recruitment_criteria = [
            RecruitmentCriterion(
                "quota",
                lambda experiment: trial_maker.n_participants_criterion(experiment),
            )
        ]

        recruiter.open_recruitment(n=1)
        db.session.commit()

        statements = []

        def record_statement(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(db.engine, "before_cursor_execute", record_statement)
        try:
            experiment.recruit()
        finally:
            event.remove(db.engine, "before_cursor_execute", record_statement)

        assert any("pg_advisory_xact_lock" in stmt for stmt in statements)
        assert not any("pg_advisory_lock(" in stmt for stmt in statements)
        assert not any("pg_advisory_unlock" in stmt for stmt in statements)
