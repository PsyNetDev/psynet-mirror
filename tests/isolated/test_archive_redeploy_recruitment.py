import json
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from dallinger import db
from dallinger.config import Configuration

from psynet.command_line import _warn_archive_redeploy_recruitment
from psynet.dashboard.lucid import report_lucid
from psynet.experiment import Experiment, get_experiment
from psynet.lucid import DevLucidService, LucidService
from psynet.participant import Participant
from psynet.pytest_psynet import path_to_test_experiment
from psynet.recruiters import (
    BaseLucidRecruiter,
    DevLucidRecruiter,
    DevProlificRecruiter,
    LucidRecruiter,
    LucidRecruiterException,
    LucidRecruitmentStatus,
    LucidRID,
    ProlificRecruiter,
)
from psynet.timeline import RecruitmentCriterion
from psynet.trial.main import TrialMaker
from psynet.trial.static import StaticNode, StaticTrial, StaticTrialMaker


class _FakeTrialMaker(TrialMaker):
    """Minimal TrialMaker instance for testing recruitment sizing without DB setup."""

    def __init__(
        self,
        *,
        recruit_mode="n_participants",
        target_n_participants=None,
        n_complete=0,
        n_working=0,
        n_trials_still_required=0,
        n_participants_completion="experiment",
    ):
        self.recruit_mode = recruit_mode
        self.target_n_participants = target_n_participants
        self.n_participants_completion = n_participants_completion
        self._fake_complete = n_complete
        self._fake_working = n_working
        self._fake_trials_required = n_trials_still_required

    @property
    def n_complete_participants(self):
        return self._fake_complete

    @property
    def n_working_participants(self):
        return self._fake_working

    @property
    def n_trials_still_required(self):
        return self._fake_trials_required


class _FakeStore(dict):
    """In-memory substitute for Dallinger's ``RedisStore``."""

    def set(self, key, value):
        self[key] = str(value)


class _FakeExperiment(Experiment):
    @property
    def var(self):
        return self._fake_var


def _make_experiment(
    *,
    initial_recruitment_size=10,
    criteria=(),
    amount_spent=0.0,
    soft_max_payment=1000.0,
    exp_cls=_FakeExperiment,
    has_barriers=False,
):
    exp = exp_cls.__new__(exp_cls)
    exp.timeline = SimpleNamespace(has_barriers=has_barriers)
    exp.initial_recruitment_size = initial_recruitment_size
    exp.recruitment_criteria = list(criteria)
    exp.amount_spent = MagicMock(return_value=amount_spent)
    exp.ensure_soft_max_experiment_payment_email_sent = MagicMock()
    exp._fake_var = SimpleNamespace(soft_max_experiment_payment=soft_max_payment)
    return exp


class TestArchiveInitialRecruitmentSize:
    def test_reduces_batch_to_remaining_participants(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=9,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )
        assert exp._archive_initial_recruitment_size() == 1

    def test_restored_working_participants_do_not_stall_initial_batch(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=9,
            n_working=1,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )
        assert exp._archive_initial_recruitment_size() == 1

    @pytest.mark.parametrize("done", [False, True])
    @pytest.mark.parametrize(
        ("trial_maker", "has_barriers"),
        [
            # Trials per participant can fall short of the expected number.
            (lambda n: {"recruit_mode": "n_trials", "n_trials_still_required": n}, 0),
            # A new participant may finish the experiment but not this module.
            (
                lambda n: {
                    "target_n_participants": 10,
                    "n_complete": 10 - n,
                    "n_participants_completion": "trial_maker",
                },
                0,
            ),
            # One participant alone could wait forever for a partner.
            (lambda n: {"target_n_participants": 10, "n_complete": 10 - n}, 1),
        ],
        ids=["n_trials", "trial_maker_completion", "barriers"],
    )
    def test_uncertain_need_keeps_configured_size_until_done(
        self, trial_maker, has_barriers, done
    ):
        tm = _FakeTrialMaker(**trial_maker(0 if done else 1))
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
            has_barriers=bool(has_barriers),
        )
        assert exp._archive_initial_recruitment_size() == (0 if done else 10)

    def test_every_custom_criterion_is_evaluated_and_must_return_a_bool(self):
        failing = MagicMock(side_effect=RuntimeError("database error"))
        exp = _make_experiment(
            criteria=[
                RecruitmentCriterion("yes", lambda experiment: True),
                RecruitmentCriterion("failing", failing),
            ],
        )
        with pytest.raises(RuntimeError, match="database error"):
            exp._archive_initial_recruitment_size()

        exp = _make_experiment(
            criteria=[RecruitmentCriterion("invalid", lambda experiment: "False")]
        )
        with pytest.raises(AssertionError):
            exp._archive_initial_recruitment_size()

    def test_customized_builtin_criterion_true_falls_back_to_configured(self):
        class _CustomCriterionTrialMaker(_FakeTrialMaker):
            def selected_recruit_criterion(self, experiment):
                return True

        tm = _CustomCriterionTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=10,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )
        assert exp._archive_initial_recruitment_size() == 10

    def test_customized_builtin_criterion_false_returns_zero(self):
        class _CustomCriterionTrialMaker(_FakeTrialMaker):
            def selected_recruit_criterion(self, experiment):
                return False

        tm = _CustomCriterionTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=2,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )
        assert exp._archive_initial_recruitment_size() == 0

    def test_caps_at_configured_initial_recruitment_size(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=20,
            n_complete=2,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )
        assert exp._archive_initial_recruitment_size() == 10

    def test_returns_zero_when_already_complete(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=10,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )
        assert exp._archive_initial_recruitment_size() == 0

    def test_multiple_trial_makers_uses_max_remaining(self):
        tm_a = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=9,
        )
        tm_b = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=15,
            n_complete=9,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[
                RecruitmentCriterion("a", tm_a.selected_recruit_criterion),
                RecruitmentCriterion("b", tm_b.selected_recruit_criterion),
            ],
        )
        assert exp._archive_initial_recruitment_size() == 6

    def test_soft_max_payment_returns_zero(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=2,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
            amount_spent=50.0,
            soft_max_payment=50.0,
        )
        assert exp._archive_initial_recruitment_size() == 0
        exp.ensure_soft_max_experiment_payment_email_sent.assert_called_once()

    def test_custom_criterion_true_falls_back_to_configured_size(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=9,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[
                RecruitmentCriterion("tm", tm.selected_recruit_criterion),
                RecruitmentCriterion("custom", lambda experiment: True),
            ],
        )
        assert exp._archive_initial_recruitment_size() == 10

    def test_custom_criterion_false_does_not_inflate_size(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=9,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[
                RecruitmentCriterion("tm", tm.selected_recruit_criterion),
                RecruitmentCriterion("custom", lambda experiment: False),
            ],
        )
        assert exp._archive_initial_recruitment_size() == 1

    def test_no_criteria_keeps_configured_size(self):
        exp = _make_experiment(initial_recruitment_size=5, criteria=[])
        assert exp._archive_initial_recruitment_size() == 5

    def test_overridden_need_more_participants_false_returns_zero(self):
        class CustomExperiment(_FakeExperiment):
            @property
            def need_more_participants(self):
                return False

        exp = _make_experiment(
            initial_recruitment_size=5,
            criteria=[],
            exp_cls=CustomExperiment,
        )
        assert exp._archive_initial_recruitment_size() == 0

    def test_overridden_need_more_participants_true_with_satisfied_criteria_returns_configured(
        self,
    ):
        class CustomExperiment(_FakeExperiment):
            @property
            def need_more_participants(self):
                return True

        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=10,
        )
        exp = _make_experiment(
            initial_recruitment_size=5,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
            exp_cls=CustomExperiment,
        )
        assert exp._archive_initial_recruitment_size() == 5

    def test_overridden_need_more_participants_true_does_not_run_criteria(self):
        class CustomExperiment(_FakeExperiment):
            @property
            def need_more_participants(self):
                return True

        criterion_fn = MagicMock(side_effect=RuntimeError("bypassed criterion"))
        exp = _make_experiment(
            initial_recruitment_size=5,
            criteria=[RecruitmentCriterion("bypassed", criterion_fn)],
            exp_cls=CustomExperiment,
        )
        assert exp._archive_initial_recruitment_size() == 5
        criterion_fn.assert_not_called()

    def test_non_overridden_evaluates_custom_criterion_only_once(self):
        criterion_fn = MagicMock(return_value=False)
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("custom", criterion_fn)],
        )
        assert exp._archive_initial_recruitment_size() == 0
        criterion_fn.assert_called_once()


class TestOnLaunchArchiveSizing:
    @pytest.mark.parametrize(
        ("redeploying_from_archive", "expected_size"),
        [(True, 1), (False, 10)],
    )
    def test_on_launch_only_adjusts_for_archive_redeploy(
        self, redeploying_from_archive, expected_size
    ):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=9,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )
        exp._websocket_message_handlers = {}
        exp.compile_psynet_translations_if_necessary = MagicMock()
        exp.on_first_launch = MagicMock()
        exp.on_every_launch = MagicMock()

        with (
            patch("psynet.experiment.redis_vars"),
            patch("psynet.experiment.dallinger_get_base_url", return_value="http://x"),
            patch("psynet.experiment.db.session.commit"),
            patch("psynet.experiment._record_participant_activity"),
            patch("dallinger.experiment.Experiment.on_launch"),
            patch.object(Experiment, "notifier", new=MagicMock()),
            patch(
                "psynet.experiment.deployment_info.read",
                side_effect=lambda key: (
                    redeploying_from_archive
                    if key == "redeploying_from_archive"
                    else None
                ),
            ),
        ):
            Experiment.on_launch.__wrapped__(exp)

        assert exp.initial_recruitment_size == expected_size


def _bare_recruiter(cls):
    """Return a recruiter with a fake store and mocked platform clients."""
    recruiter = cls.__new__(cls)
    recruiter.prolificservice = MagicMock()
    recruiter.lucidservice = MagicMock()
    recruiter.store = _FakeStore()
    recruiter.config = {
        "id": "exp-1",
        "auto_recruit": True,
        "lucid_recruitment_config": "{}",
    }
    return recruiter


class TestNoParticipantsNeeded:
    @pytest.mark.parametrize(
        "cls",
        [ProlificRecruiter, DevProlificRecruiter, LucidRecruiter, DevLucidRecruiter],
    )
    def test_nothing_is_opened_at_launch_or_later(self, cls):
        recruiter = _bare_recruiter(cls)
        recruiter.retry_unpaid_platform_bases = MagicMock()

        result = recruiter.open_recruitment(n=0)
        recruiter.run_checks()
        recruited = recruiter.recruit(n=1)

        assert result["items"] == []
        assert "not opened" in result["message"]
        assert recruited == []
        recruiter.lucidservice.create_survey.assert_not_called()
        assert recruiter.lucidservice.get_submissions.mock_calls == []
        assert recruiter.prolificservice.mock_calls == []

    def test_prolific_run_checks_still_retries_payments_without_a_study(self):
        recruiter = _bare_recruiter(ProlificRecruiter)
        recruiter.retry_unpaid_platform_bases = MagicMock()
        recruiter.run_checks()
        recruiter.retry_unpaid_platform_bases.assert_called_once_with()

    def test_lucid_status_without_a_survey(self):
        recruiter = _bare_recruiter(LucidRecruiter)

        status = recruiter.get_status()
        with pytest.raises(LucidRecruiterException, match="no Lucid survey"):
            recruiter.change_lucid_status("paused")

        assert isinstance(status, LucidRecruitmentStatus)
        assert status.survey_number is None
        assert recruiter.lucidservice.mock_calls == []


class _RealDBDummyTrial(StaticTrial):
    time_estimate = 1

    def show_trial(self, experiment, participant):
        pass


class TestRealTrialMakerArchiveSizing:
    def test_recruit_mode_none_only_keeps_configured_size(self):
        tm = StaticTrialMaker(
            id_="null_mode_only",
            trial_class=_RealDBDummyTrial,
            nodes=[StaticNode(definition={"x": 1})],
            expected_trials_per_participant=1,
            recruit_mode=None,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion(tm.id, tm.selected_recruit_criterion)],
        )
        assert exp._archive_initial_recruitment_size() == 10

    def test_recruit_mode_none_alongside_satisfied_criterion_returns_zero(self):
        tm_null = StaticTrialMaker(
            id_="null_mode",
            trial_class=_RealDBDummyTrial,
            nodes=[StaticNode(definition={"x": 1})],
            expected_trials_per_participant=1,
            recruit_mode=None,
        )
        tm_done = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=5,
            n_complete=5,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[
                RecruitmentCriterion(tm_null.id, tm_null.selected_recruit_criterion),
                RecruitmentCriterion("done", tm_done.selected_recruit_criterion),
            ],
        )
        assert exp._archive_initial_recruitment_size() == 0

    def test_custom_recruit_criteria_mapping_overriding_builtin_key(self):
        class _OverriddenTrueTrialMaker(StaticTrialMaker):
            recruit_criteria = {
                **TrialMaker.recruit_criteria,
                "n_participants": lambda self, experiment: True,
            }

        class _OverriddenFalseTrialMaker(StaticTrialMaker):
            recruit_criteria = {
                **TrialMaker.recruit_criteria,
                "n_participants": lambda self, experiment: False,
            }

        tm_true = _OverriddenTrueTrialMaker(
            id_="custom_true",
            trial_class=_RealDBDummyTrial,
            nodes=[StaticNode(definition={"x": 1})],
            expected_trials_per_participant=1,
            target_n_participants=5,
            recruit_mode="n_participants",
        )
        exp_true = _make_experiment(
            initial_recruitment_size=10,
            criteria=[
                RecruitmentCriterion(tm_true.id, tm_true.selected_recruit_criterion)
            ],
        )
        assert exp_true._archive_initial_recruitment_size() == 10

        tm_false = _OverriddenFalseTrialMaker(
            id_="custom_false",
            trial_class=_RealDBDummyTrial,
            nodes=[StaticNode(definition={"x": 1})],
            expected_trials_per_participant=1,
            target_n_participants=5,
            recruit_mode="n_participants",
        )
        exp_false = _make_experiment(
            initial_recruitment_size=10,
            criteria=[
                RecruitmentCriterion(tm_false.id, tm_false.selected_recruit_criterion)
            ],
        )
        assert exp_false._archive_initial_recruitment_size() == 0


def _prolific_with_explicit_places(places):
    config = Configuration()
    values = {
        "id": "exp-1",
        "description": "desc",
        "prolific_estimated_completion_minutes": 5,
        "prolific_is_custom_screening": False,
        "mode": "live",
        "title": "Test Study",
        "prolific_project": "proj",
        "publish_experiment": False,
        "prolific_workspace": "ws",
        "base_payment": 1.0,
        "prolific_recruitment_config": json.dumps(
            {"total_available_places": places, "filters": []}
        ),
    }
    for key, value in values.items():
        config.register(key, type(value))
    config.extend(values, strict=True)
    config.ready = True

    recruiter = _bare_recruiter(ProlificRecruiter)
    recruiter.config = config
    recruiter.ad_url = "https://example.com/ad"
    recruiter.study_domain = "example.com"
    create = recruiter.prolificservice.create_study
    create.return_value = {
        "id": "study-123",
        "external_study_url": "https://prolific.example/study-123",
    }

    def requested_places():
        return [call.kwargs["total_available_places"] for call in create.mock_calls]

    def explicit_config():
        return json.loads(config.get("prolific_recruitment_config"))

    return recruiter, create, requested_places, explicit_config


def _lucid_with_explicit_quota(quota):
    service = LucidService(
        api_key="key",
        sha1_hashing_key="hash",
        exp_config={},
        recruitment_config={
            "survey": {"CountryLanguageID": 1, "Quota": quota},
            "qualifications": [],
        },
    )
    request = service._request = MagicMock()
    request.return_value.json.return_value = {
        "Survey": {
            "SurveyNumber": 12345,
            "SurveySID": "sid-123",
            "ClientSurveyLiveURL": "https://lucid.example/live",
        }
    }
    service.add_qualifications_to_survey = MagicMock()

    recruiter = _bare_recruiter(BaseLucidRecruiter)
    recruiter.lucidservice = service
    recruiter.ad_url = "https://example.com/ad?recruiter=lucid-recruiter&RID=[%RID%]"
    recruiter.config.update({"title": "Test Survey", "publish_experiment": False})

    def requested_places():
        return [
            json.loads(call.kwargs["data"])["Quota"] for call in request.call_args_list
        ]

    def explicit_config():
        return service.recruitment_config

    return recruiter, request, requested_places, explicit_config


@pytest.mark.parametrize(
    "make_recruiter", [_prolific_with_explicit_places, _lucid_with_explicit_quota]
)
class TestArchiveExplicitPlatformQuotaCap:
    @staticmethod
    def _open(recruiter, *, archive=True, **remaining):
        """Open recruitment while the experiment reports ``remaining`` need."""
        experiment = MagicMock()
        experiment.estimated_completion_time.return_value = 120
        experiment.estimated_max_reward.return_value = 1.5
        experiment._archive_remaining_participants_needed.configure_mock(**remaining)
        with (
            patch(
                "psynet.deployment_info.read",
                side_effect=lambda key: (
                    archive if key == "redeploying_from_archive" else "debug"
                ),
            ),
            patch("psynet.experiment.get_experiment", return_value=experiment),
            patch("psynet.utils.get_config", return_value={"wage_per_hour": 10.0}),
            patch.object(ProlificRecruiter, "completion_codes_and_actions", new=[]),
            patch.object(ProlificRecruiter, "completion_code_map", new={}),
        ):
            return recruiter.open_recruitment(n=10)

    @pytest.mark.parametrize(
        ("archive", "remaining", "explicit", "expected"),
        [
            (True, 1, 10, 1),
            (False, 1, 10, 10),
            # Capped at the remaining need, not at initial_recruitment_size (10).
            (True, 40, 100, 40),
            (True, 40, 20, 20),
            # An unknown need leaves the explicit quota alone.
            (True, None, 100, 100),
        ],
    )
    def test_explicit_quota_is_capped_at_remaining_need(
        self, make_recruiter, archive, remaining, explicit, expected
    ):
        recruiter, _, requested_places, explicit_config = make_recruiter(explicit)
        original = json.dumps(explicit_config())
        self._open(recruiter, archive=archive, return_value=remaining)
        assert requested_places() == [expected]
        assert json.dumps(explicit_config()) == original

    def test_nothing_is_created_if_the_need_drops_to_zero_before_opening(
        self, make_recruiter
    ):
        recruiter, create, *_ = make_recruiter(100)
        assert self._open(recruiter, return_value=0)["items"] == []
        create.assert_not_called()

    def test_nothing_is_created_if_the_need_cannot_be_computed(self, make_recruiter):
        recruiter, create, *_ = make_recruiter(100)
        with pytest.raises(RuntimeError, match="database"):
            self._open(recruiter, side_effect=RuntimeError("database error"))
        create.assert_not_called()

    def test_explicit_quota_is_restored_when_creation_fails(self, make_recruiter):
        recruiter, create, _, explicit_config = make_recruiter(100)
        original = json.dumps(explicit_config())
        create.side_effect = RuntimeError("platform error")
        with pytest.raises(RuntimeError, match="platform error"):
            self._open(recruiter, return_value=3)
        assert json.dumps(explicit_config()) == original


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_n_participants_needed_ignores_working_and_failed_participants(db_session):
    experiment = get_experiment()
    trial_maker = StaticTrialMaker(
        id_="archive_sizing_db",
        trial_class=_RealDBDummyTrial,
        nodes=[StaticNode(definition={"x": 1})],
        expected_trials_per_participant=1,
        target_n_participants=5,
        recruit_mode="n_participants",
    )

    def add_participant(*, complete=False, failed=False, status="working"):
        p = Participant(
            experiment=experiment,
            recruiter_id="hotair",
            worker_id=str(uuid.uuid4()),
            hit_id=str(uuid.uuid4()),
            assignment_id=str(uuid.uuid4()),
            mode="debug",
        )
        p.status = status
        p.complete = complete
        p.failed = failed
        db.session.add(p)
        db.session.commit()
        return p

    add_participant(complete=True, status="approved")
    add_participant(complete=True, status="approved")
    add_participant(complete=False, status="working")
    add_participant(complete=False, failed=True, status="working")

    assert trial_maker._n_participants_needed() == 3


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("survey_number", [None, "123"])
def test_lucid_dashboard_offers_actions_only_with_a_survey(db_session, survey_number):
    entrant = LucidRID(rid="rid-1")
    entrant.registered_at = entrant.completed_at = datetime(2026, 12, 1)
    recruiter = _bare_recruiter(LucidRecruiter)
    recruiter.current_survey_number = MagicMock(return_value=survey_number)
    participant = Participant(
        experiment=get_experiment(),
        recruiter_id="lucid-recruiter",
        worker_id="rid-1",
        hit_id="hit",
        assignment_id="assignment",
        mode="debug",
    )
    db.session.add_all([entrant, participant])
    db.session.commit()

    with (
        patch(
            "psynet.experiment.get_experiment",
            return_value=SimpleNamespace(
                recruiter=recruiter, estimated_completion_time=lambda wage: 60
            ),
        ),
        patch(
            "psynet.dashboard.lucid.get_config",
            return_value={
                "wage_per_hour": 10.0,
                "lucid_recruitment_config": '{"survey": {"BidIncidence": 66}}',
            },
        ),
        patch("psynet.dashboard.lucid.render_template") as render,
    ):
        report_lucid()

    page = render.call_args.kwargs
    completed = str(page["params"]["lucid_client_codes"]["item_list"])
    assert "mismatch in completed participants" in completed
    assert ("lucid compensate" in completed) is (survey_number is not None)
    assert ("no survey" in page["title"]) is (survey_number is None)


@pytest.mark.parametrize(("status", "n_notifications"), [("", 0), ("ACTIVE", 1)])
def test_empty_recruitment_status_is_not_announced(status, n_notifications):
    experiment = MagicMock()
    with (
        patch("psynet.experiment.redis_vars") as redis_vars,
        patch("psynet.experiment.get_experiment", return_value=experiment),
    ):
        redis_vars.get.return_value = None
        Experiment.notify_recruiter_status_change(status)
    assert experiment.notifier.notify.call_count == n_notifications


@pytest.mark.parametrize(
    ("survey", "expected"), [({"Quota": 100}, 40), ({"Quota": 20}, 20), ({}, 10)]
)
def test_simulated_lucid_survey_logs_the_quota_that_production_sends(survey, expected):
    open_recruitment = TestArchiveExplicitPlatformQuotaCap._open

    recruiter, _, requested_places, explicit_config = _lucid_with_explicit_quota(100)
    explicit_config()["survey"] = {"CountryLanguageID": 1, **survey}
    open_recruitment(recruiter, return_value=40)
    assert requested_places() == [expected]

    simulated, *_ = _lucid_with_explicit_quota(100)
    simulated.lucidservice = DevLucidService(explicit_config(), exp_config={})
    with patch.object(DevLucidService, "log") as log:
        open_recruitment(simulated, return_value=40)
    created = [c.args[0] for c in log.mock_calls if "Create survey" in c.args[0]]
    assert len(created) == 1
    assert f"with quota {expected}," in created[0]


def test_warn_archive_redeploy_recruitment_output(capsys):
    _warn_archive_redeploy_recruitment()
    captured = capsys.readouterr()
    assert "Redis recruiter state" in captured.out
    assert "initial_recruitment_size" in captured.out
    assert "explicit platform quota" in captured.out
    assert "initial_recruitment_size is 0" in captured.out
    assert "new study or survey" in captured.out


@pytest.mark.parametrize(("archive", "expected_calls"), [("export.zip", 1), (None, 0)])
def test_pre_launch_warns_about_recruitment_only_when_archive_provided(
    archive, expected_calls
):
    from psynet.command_line import _pre_launch

    class _StopAfterWarning(Exception):
        pass

    with (
        patch("psynet.command_line._check_experiment_directory"),
        patch("psynet.command_line._check_local_image_packages"),
        patch("psynet.services.ensure_local_services"),
        patch("psynet.command_line.deployment_info.init"),
        patch("psynet.command_line._warn_archive_redeploy_recruitment") as warn_mock,
        patch(
            "psynet.command_line.run_pre_checks",
            side_effect=_StopAfterWarning,
        ),
    ):
        with pytest.raises(_StopAfterWarning):
            _pre_launch(MagicMock(), mode="live", archive=archive, local_=True)

    assert warn_mock.call_count == expected_calls
