import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from dallinger import db
from dallinger.config import Configuration

from psynet.command_line import _warn_archive_redeploy_recruitment
from psynet.experiment import Experiment, get_experiment
from psynet.lucid import LucidService
from psynet.participant import Participant
from psynet.pytest_psynet import path_to_test_experiment
from psynet.recruiters import (
    BaseLucidRecruiter,
    DevLucidRecruiter,
    DevProlificRecruiter,
    LucidRecruiter,
    LucidRecruitmentStatus,
    ProlificRecruiter,
)
from psynet.timeline import RecruitmentCriterion
from psynet.trial.chain import ChainNode, ChainTrial, ChainTrialMaker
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
        n_trials_pending=0,
        expected_trials_per_participant=None,
    ):
        self.recruit_mode = recruit_mode
        self.target_n_participants = target_n_participants
        self.n_participants_completion = "experiment"
        self._fake_complete = n_complete
        self._fake_working = n_working
        self._fake_trials_required = n_trials_still_required
        self._fake_trials_pending = n_trials_pending
        self.expected_trials_per_participant = expected_trials_per_participant

    @property
    def n_complete_participants(self):
        return self._fake_complete

    @property
    def n_working_participants(self):
        return self._fake_working

    @property
    def n_trials_still_required(self):
        return self._fake_trials_required

    @property
    def n_trials_pending(self):
        return self._fake_trials_pending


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
):
    exp = exp_cls.__new__(exp_cls)
    exp.initial_recruitment_size = initial_recruitment_size
    exp.recruitment_criteria = list(criteria)
    exp.amount_spent = MagicMock(return_value=amount_spent)
    exp.ensure_soft_max_experiment_payment_email_sent = MagicMock()
    exp._fake_var = SimpleNamespace(soft_max_experiment_payment=soft_max_payment)
    return exp


class TestTrialMakerNParticipantsStillNeeded:
    def test_n_participants_partial_complete_and_working(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=9,
            n_working=0,
        )
        assert tm.n_participants_still_needed() == 1

        tm_working = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=8,
            n_working=2,
        )
        assert tm_working.n_participants_still_needed() == 0

        tm_over = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=12,
            n_working=0,
        )
        assert tm_over.n_participants_still_needed() == 0

    def test_n_trials_mode(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_trials",
            n_trials_still_required=10,
            n_trials_pending=0,
            expected_trials_per_participant=4,
        )
        assert tm.n_participants_still_needed() == 3

        tm_done = _FakeTrialMaker(
            recruit_mode="n_trials",
            n_trials_still_required=4,
            n_trials_pending=4,
            expected_trials_per_participant=4,
        )
        assert tm_done.n_participants_still_needed() == 0

        tm_unknown = _FakeTrialMaker(
            recruit_mode="n_trials",
            n_trials_still_required=5,
            n_trials_pending=0,
            expected_trials_per_participant=None,
        )
        assert tm_unknown.n_participants_still_needed() is None

    def test_null_recruit_mode(self):
        tm = _FakeTrialMaker(recruit_mode=None)
        assert tm.n_participants_still_needed() == 0

    @pytest.mark.parametrize(
        "bad_expected", [True, False, float("inf"), float("-inf"), float("nan"), 0, -2]
    )
    def test_n_trials_rejects_bool_and_non_finite_expected(self, bad_expected):
        tm = _FakeTrialMaker(
            recruit_mode="n_trials",
            n_trials_still_required=5,
            n_trials_pending=0,
            expected_trials_per_participant=bad_expected,
        )
        assert tm.n_participants_still_needed() is None

    def test_count_working_false_excludes_in_progress(self):
        tm_participants = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=8,
            n_working=1,
        )
        assert tm_participants.n_participants_still_needed(count_working=True) == 1
        assert tm_participants.n_participants_still_needed(count_working=False) == 2

        tm_trials = _FakeTrialMaker(
            recruit_mode="n_trials",
            n_trials_still_required=10,
            n_trials_pending=6,
            expected_trials_per_participant=4,
        )
        assert tm_trials.n_participants_still_needed(count_working=True) == 1
        assert tm_trials.n_participants_still_needed(count_working=False) == 3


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

    def test_restored_pending_trials_do_not_stall_n_trials_batch(self):
        tm = _FakeTrialMaker(
            recruit_mode="n_trials",
            n_trials_still_required=4,
            n_trials_pending=4,
            expected_trials_per_participant=4,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )
        assert exp._archive_initial_recruitment_size() == 1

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


class TestZeroRecruitmentGuards:
    def test_prolific_open_recruitment_zero_skips_study_creation(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1"}

        with patch("psynet.experiment.get_experiment") as mock_get_exp:
            result = recruiter.open_recruitment(n=0)

        assert result["items"] == []
        assert "not opened" in result["message"]
        assert recruiter._is_recruitment_deferred() is True
        recruiter.prolificservice.create_study.assert_not_called()
        mock_get_exp.assert_not_called()

    def test_dev_prolific_open_recruitment_zero_reports_not_opened(self):
        recruiter = DevProlificRecruiter.__new__(DevProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1"}

        result = recruiter.open_recruitment(n=0)

        assert result["items"] == []
        assert "not opened" in result["message"]
        assert recruiter._is_recruitment_deferred() is True
        recruiter.prolificservice.create_study.assert_not_called()

    def test_prolific_run_checks_skips_messages_without_study_id(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1"}
        recruiter.retry_unpaid_platform_bases = MagicMock()

        recruiter.run_checks()

        recruiter.retry_unpaid_platform_bases.assert_called_once()
        recruiter.prolificservice.get_unread_messages.assert_not_called()

    def test_prolific_recruit_opens_study_on_demand_when_deferred(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        recruiter.open_recruitment = MagicMock(
            return_value={"items": ["https://study"], "message": "ok"}
        )

        items = recruiter.recruit(n=1)

        assert items == ["https://study"]
        recruiter.open_recruitment.assert_called_once_with(n=1)

    def test_prolific_recruit_does_not_open_study_when_not_deferred(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.open_recruitment = MagicMock()

        assert recruiter.recruit(n=1) == []
        recruiter.open_recruitment.assert_not_called()

    def test_prolific_run_checks_triggers_deferred_recruitment_when_needed(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.retry_unpaid_platform_bases = MagicMock()
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        need_more = PropertyMock(return_value=True)
        experiment = MagicMock()
        type(experiment).need_more_participants = need_more

        with (
            patch("psynet.experiment.get_experiment", return_value=experiment),
            patch(
                "dallinger.recruiters.ProlificRecruiter.open_recruitment",
                return_value={"items": ["https://study"], "message": "ok"},
            ) as super_open,
        ):
            recruiter.run_checks()

        need_more.assert_called_once_with()
        super_open.assert_called_once_with(n=1)
        assert recruiter._is_recruitment_deferred() is False
        recruiter.prolificservice.get_unread_messages.assert_not_called()

    def test_prolific_run_checks_does_not_open_deferred_recruitment_when_not_needed(
        self,
    ):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.retry_unpaid_platform_bases = MagicMock()
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        need_more = PropertyMock(return_value=False)
        experiment = MagicMock()
        type(experiment).need_more_participants = need_more

        with (
            patch("psynet.experiment.get_experiment", return_value=experiment),
            patch(
                "dallinger.recruiters.ProlificRecruiter.open_recruitment"
            ) as super_open,
        ):
            recruiter.run_checks()

        need_more.assert_called_once_with()
        super_open.assert_not_called()
        assert recruiter._is_recruitment_deferred() is True
        recruiter.prolificservice.get_unread_messages.assert_not_called()

    def test_prolific_recruit_respects_auto_recruit_false(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": False}
        recruiter._set_recruitment_deferred(True)
        recruiter.open_recruitment = MagicMock()

        assert recruiter.recruit(n=1) is None
        recruiter.open_recruitment.assert_not_called()

    def test_lucid_open_recruitment_zero_skips_survey_creation(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1"}

        result = recruiter.open_recruitment(n=0)

        assert result["items"] == []
        assert "not opened" in result["message"]
        assert recruiter._is_recruitment_deferred() is True
        recruiter.lucidservice.create_survey.assert_not_called()

    def test_dev_lucid_open_recruitment_zero_reports_not_opened(self):
        recruiter = DevLucidRecruiter.__new__(DevLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1"}

        result = recruiter.open_recruitment(n=0)

        assert result["items"] == []
        assert "not opened" in result["message"]
        assert recruiter._is_recruitment_deferred() is True
        recruiter.lucidservice.create_survey.assert_not_called()

    def test_lucid_run_checks_skips_api_without_survey_number(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1"}
        recruiter._recheck_paused_entry = MagicMock()
        recruiter.current_survey_number = MagicMock(return_value=None)

        recruiter.run_checks()

        recruiter._recheck_paused_entry.assert_called_once()
        recruiter.lucidservice.get_submissions.assert_not_called()

    def test_lucid_recruit_opens_survey_on_demand_when_deferred(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        recruiter.open_recruitment = MagicMock(
            return_value={"items": ["https://survey"], "message": "ok"}
        )

        items = recruiter.recruit(n=1)

        assert items == ["https://survey"]
        recruiter.open_recruitment.assert_called_once_with(n=1)

    def test_lucid_recruit_does_not_open_survey_when_not_deferred(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.store = _FakeStore()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.open_recruitment = MagicMock()

        assert recruiter.recruit(n=1) == []
        recruiter.open_recruitment.assert_not_called()

    def test_lucid_run_checks_triggers_deferred_recruitment_when_needed(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter._recheck_paused_entry = MagicMock()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        def fake_open(n=1):
            recruiter._set_recruitment_deferred(False)
            return {"items": ["https://survey"], "message": "ok"}

        recruiter.open_recruitment = MagicMock(side_effect=fake_open)
        need_more = PropertyMock(return_value=True)
        experiment = MagicMock()
        type(experiment).need_more_participants = need_more

        with patch("psynet.experiment.get_experiment", return_value=experiment):
            recruiter.run_checks()

        need_more.assert_called_once_with()
        recruiter.open_recruitment.assert_called_once_with(n=1)
        assert recruiter._is_recruitment_deferred() is False
        recruiter.lucidservice.get_submissions.assert_not_called()

    def test_lucid_run_checks_does_not_open_deferred_recruitment_when_not_needed(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter._recheck_paused_entry = MagicMock()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        recruiter.open_recruitment = MagicMock()
        need_more = PropertyMock(return_value=False)
        experiment = MagicMock()
        type(experiment).need_more_participants = need_more

        with patch("psynet.experiment.get_experiment", return_value=experiment):
            recruiter.run_checks()

        need_more.assert_called_once_with()
        recruiter.open_recruitment.assert_not_called()
        assert recruiter._is_recruitment_deferred() is True
        recruiter.lucidservice.get_submissions.assert_not_called()

    def test_lucid_recruit_handles_open_recruitment_returning_none(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.store = _FakeStore()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter._set_recruitment_deferred(True)
        recruiter.open_recruitment = MagicMock(return_value=None)

        assert recruiter.recruit(n=1) == []
        recruiter.open_recruitment.assert_called_once_with(n=1)

    def test_lucid_recruit_respects_auto_recruit_false(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.store = _FakeStore()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.config = {"id": "exp-1", "auto_recruit": False}
        recruiter._set_recruitment_deferred(True)
        recruiter.open_recruitment = MagicMock()

        assert recruiter.recruit(n=1) == []
        recruiter.open_recruitment.assert_not_called()

    def test_lucid_get_status_returns_empty_when_deferred(self):
        recruiter = LucidRecruiter.__new__(LucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.config = {"lucid_recruitment_config": "{}"}

        status = recruiter.get_status()

        assert isinstance(status, LucidRecruitmentStatus)
        assert status.recruiter_name == LucidRecruiter.nickname
        assert status.survey_number is None
        assert status.study_id == ""
        assert status.study_status == ""
        assert status.total_completes == 0
        recruiter.lucidservice.get_summary.assert_not_called()
        recruiter.lucidservice.get_submissions.assert_not_called()

    def test_prolific_deferred_recruit_refreshes_ad_url_from_redis_base_url(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter._set_recruitment_deferred(True)
        recruiter.ad_url = "http://my-app.example.com:5000/ad?recruiter=prolific"

        seen_ad_urls = []

        def fake_open_recruitment(n=1):
            seen_ad_urls.append(recruiter.ad_url)
            return {"items": [recruiter.ad_url], "message": "ok"}

        recruiter.open_recruitment = MagicMock(side_effect=fake_open_recruitment)

        with patch("psynet.redis.redis_vars") as mock_redis_vars:
            mock_redis_vars.get.return_value = "https://my-app.example.com"
            items = recruiter.recruit(n=1)

        assert seen_ad_urls == ["https://my-app.example.com/ad?recruiter=prolific"]
        assert items == ["https://my-app.example.com/ad?recruiter=prolific"]

    def test_lucid_deferred_recruit_refreshes_ad_url_from_redis_base_url(self):
        recruiter = LucidRecruiter.__new__(LucidRecruiter)
        recruiter.store = _FakeStore()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter._set_recruitment_deferred(True)
        recruiter.ad_url = (
            "http://my-app.example.com:5000/ad?recruiter=lucid-recruiter&RID=[%RID%]"
        )

        seen_ad_urls = []

        def fake_open_recruitment(n=1):
            seen_ad_urls.append(recruiter.ad_url)
            return {"items": [recruiter.ad_url], "message": "ok"}

        recruiter.open_recruitment = MagicMock(side_effect=fake_open_recruitment)

        with patch("psynet.redis.redis_vars") as mock_redis_vars:
            mock_redis_vars.get.return_value = "https://my-app.example.com/"
            items = recruiter.recruit(n=1)

        expected = "https://my-app.example.com/ad?recruiter=lucid-recruiter&RID=[%RID%]"
        assert seen_ad_urls == [expected]
        assert items == [expected]

    def test_lucid_deferred_opening_sizes_from_remaining_need(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter._recheck_paused_entry = MagicMock()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.open_recruitment(n=0)

        recruiter.open_recruitment = MagicMock(
            return_value={"items": ["https://survey"], "message": "ok"}
        )
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=5,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )

        with patch("psynet.experiment.get_experiment", return_value=exp):
            recruiter.run_checks()

        recruiter.open_recruitment.assert_called_once_with(n=5)
        assert recruiter._is_recruitment_deferred() is False

    def test_prolific_deferred_opening_sizes_from_remaining_need(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.retry_unpaid_platform_bases = MagicMock()
        recruiter.open_recruitment(n=0)

        recruiter.open_recruitment = MagicMock(
            return_value={"items": ["https://study"], "message": "ok"}
        )
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=5,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )

        with patch("psynet.experiment.get_experiment", return_value=exp):
            recruiter.run_checks()

        recruiter.open_recruitment.assert_called_once_with(n=5)
        assert recruiter._is_recruitment_deferred() is False

    def test_prolific_failed_deferred_opening_disables_retries(self, caplog):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.retry_unpaid_platform_bases = MagicMock()
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        recruiter.open_recruitment = MagicMock(
            side_effect=RuntimeError("insufficient balance")
        )
        experiment = MagicMock()
        type(experiment).need_more_participants = PropertyMock(return_value=True)
        experiment._archive_initial_recruitment_size.return_value = 3

        with (
            patch("psynet.experiment.get_experiment", return_value=experiment),
            caplog.at_level("ERROR", logger="psynet.recruiters"),
        ):
            with pytest.raises(RuntimeError, match="insufficient balance"):
                recruiter.run_checks()
            assert recruiter._is_recruitment_deferred() is False
            # Subsequent run_checks must not retry open_recruitment.
            recruiter.run_checks()

        recruiter.open_recruitment.assert_called_once_with(n=3)
        assert "disabling automatic deferred retries" in caplog.text

    def test_lucid_failed_deferred_opening_disables_retries(self, caplog):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter._recheck_paused_entry = MagicMock()
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        recruiter.open_recruitment = MagicMock(side_effect=RuntimeError("lucid error"))
        experiment = MagicMock()
        type(experiment).need_more_participants = PropertyMock(return_value=True)
        experiment._archive_initial_recruitment_size.return_value = 5

        with (
            patch("psynet.experiment.get_experiment", return_value=experiment),
            caplog.at_level("ERROR", logger="psynet.recruiters"),
        ):
            with pytest.raises(RuntimeError, match="lucid error"):
                recruiter.run_checks()
            assert recruiter._is_recruitment_deferred() is False
            # Subsequent run_checks must not retry open_recruitment.
            recruiter.run_checks()

        recruiter.open_recruitment.assert_called_once_with(n=5)
        assert "disabling automatic deferred retries" in caplog.text

    def test_recheck_deferred_recruitment_skips_when_auto_recruit_false(self, caplog):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": False}
        recruiter._set_recruitment_deferred(True)
        recruiter.recruit = MagicMock()

        with (
            patch("psynet.experiment.get_experiment") as mock_get_exp,
            caplog.at_level("INFO", logger="psynet.recruiters"),
        ):
            recruiter._recheck_deferred_recruitment()

        mock_get_exp.assert_not_called()
        recruiter.recruit.assert_not_called()
        assert "participants are now needed" not in caplog.text

    def test_deferred_opening_keeps_deferred_when_initial_recruitment_size_is_zero(
        self,
    ):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        recruiter.open_recruitment = MagicMock()
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=5,
        )
        exp = _make_experiment(
            initial_recruitment_size=0,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )

        with patch("psynet.experiment.get_experiment", return_value=exp):
            items = recruiter._open_deferred_recruitment(n=1)

        assert items == []
        assert recruiter._is_recruitment_deferred() is True
        recruiter.open_recruitment.assert_not_called()

    def test_deferred_opening_keeps_deferred_when_soft_max_payment_reached(self):
        class _AlwaysNeedMoreExperiment(_FakeExperiment):
            @property
            def need_more_participants(self):
                return True

        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.retry_unpaid_platform_bases = MagicMock()
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        recruiter.open_recruitment = MagicMock()
        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=5,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
            amount_spent=50.0,
            soft_max_payment=50.0,
            exp_cls=_AlwaysNeedMoreExperiment,
        )

        with patch("psynet.experiment.get_experiment", return_value=exp):
            recruiter.run_checks()

        assert recruiter._is_recruitment_deferred() is True
        recruiter.open_recruitment.assert_not_called()

    def test_dev_prolific_run_checks_triggers_deferred_recruitment_when_needed(self):
        recruiter = DevProlificRecruiter.__new__(DevProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = _FakeStore()
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.retry_unpaid_platform_bases = MagicMock()
        recruiter.open_recruitment(n=0)
        assert recruiter._is_recruitment_deferred() is True

        tm = _FakeTrialMaker(
            recruit_mode="n_participants",
            target_n_participants=10,
            n_complete=6,
        )
        exp = _make_experiment(
            initial_recruitment_size=10,
            criteria=[RecruitmentCriterion("tm", tm.selected_recruit_criterion)],
        )

        with (
            patch("psynet.experiment.get_experiment", return_value=exp),
            patch(
                "dallinger.recruiters.DevProlificRecruiter.open_recruitment",
                return_value={"items": ["https://dev-study"], "message": "ok"},
            ) as super_open,
        ):
            recruiter.run_checks()

        super_open.assert_called_once_with(n=4)
        assert recruiter._is_recruitment_deferred() is False
        recruiter.prolificservice.get_unread_messages.assert_not_called()


class _RealDBDummyTrial(StaticTrial):
    time_estimate = 1

    def show_trial(self, experiment, participant):
        pass


class _RealDummyChainTrial(ChainTrial):
    time_estimate = 1

    def show_trial(self, experiment, participant):
        pass


class _RealDummyChainNode(ChainNode):
    def create_initial_seed(self, experiment, participant):
        return {"x": 1}

    def summarize_trials(self, trials, experiment, participant):
        return {"x": 1}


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

    def test_n_trials_with_repeat_trials_uses_primary_trials_denominator(self):
        # 4 primary + 2 repeat -> ChainTrialMaker stores expected_trials_per_participant=6.
        # 12 remaining primary trials must request ceil(12 / 4) = 3 participants, not ceil(12 / 6) = 2.
        static_tm = StaticTrialMaker(
            id_="static_repeat",
            trial_class=_RealDBDummyTrial,
            nodes=[StaticNode(definition={"x": i}) for i in range(4)],
            expected_trials_per_participant=4,
            n_repeat_trials=2,
            target_trials_per_node=3,
            recruit_mode="n_trials",
        )
        chain_tm = ChainTrialMaker(
            id_="chain_repeat",
            trial_class=_RealDummyChainTrial,
            node_class=_RealDummyChainNode,
            chain_type="across",
            expected_trials_per_participant=4,
            n_repeat_trials=2,
            max_nodes_per_chain=3,
            chains_per_experiment=4,
            trials_per_node=1,
            recruit_mode="n_trials",
        )
        for tm in (static_tm, chain_tm):
            assert tm.expected_trials_per_participant == 6
            assert tm.n_repeat_trials == 2
            with (
                patch.object(
                    type(tm),
                    "n_trials_still_required",
                    new_callable=PropertyMock,
                    return_value=12,
                ),
                patch.object(
                    type(tm),
                    "n_trials_pending",
                    new_callable=PropertyMock,
                    return_value=0,
                ),
            ):
                assert tm.n_participants_still_needed(count_working=False) == 3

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


class TestArchiveExplicitPlatformQuotaCap:
    @pytest.mark.parametrize(
        ("redeploying_from_archive", "remaining_needed", "explicit", "expected_places"),
        [
            (True, 1, 10, 1),
            (False, 1, 10, 10),
            # initial_recruitment_size (10) < remaining_need (40) < explicit (100):
            # cap at remaining_need (40), not initial_recruitment_size (10).
            (True, 40, 100, 40),
            # When remaining need is unknown (None), leave explicit quota untouched.
            (True, None, 100, 100),
        ],
    )
    def test_prolific_explicit_total_available_places_capped_on_archive_redeploy(
        self, redeploying_from_archive, remaining_needed, explicit, expected_places
    ):
        original_raw = json.dumps({"total_available_places": explicit, "filters": []})
        config = Configuration()
        for key, type_ in (
            ("id", str),
            ("description", str),
            ("prolific_estimated_completion_minutes", int),
            ("prolific_is_custom_screening", bool),
            ("mode", str),
            ("title", str),
            ("prolific_project", str),
            ("publish_experiment", bool),
            ("prolific_workspace", str),
            ("base_payment", float),
            ("prolific_recruitment_config", str),
        ):
            config.register(key, type_)
        config.extend(
            {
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
                "prolific_recruitment_config": original_raw,
            },
            strict=True,
        )
        config.ready = True

        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.store = _FakeStore()
        recruiter.ad_url = "https://example.com/ad"
        recruiter.study_domain = "example.com"
        recruiter.prolificservice = MagicMock()
        recruiter.prolificservice.create_study.return_value = {
            "id": "study-123",
            "external_study_url": "https://prolific.example/study-123",
        }
        recruiter.config = config

        mock_exp = MagicMock()
        mock_exp.notifier.url.return_value = "url"
        mock_exp.notifier.bold.return_value = "bold"
        mock_exp._archive_remaining_participants_needed.return_value = remaining_needed

        with (
            patch(
                "psynet.deployment_info.read",
                side_effect=lambda key: (
                    redeploying_from_archive
                    if key == "redeploying_from_archive"
                    else None
                ),
            ),
            patch("psynet.experiment.get_experiment", return_value=mock_exp),
            patch.object(
                ProlificRecruiter,
                "completion_codes_and_actions",
                new_callable=PropertyMock,
                return_value=[],
            ),
            patch.object(
                ProlificRecruiter,
                "completion_code_map",
                new_callable=PropertyMock,
                return_value={},
            ),
        ):
            recruiter.open_recruitment(n=10 if remaining_needed != 1 else 1)

        recruiter.prolificservice.create_study.assert_called_once()
        kwargs = recruiter.prolificservice.create_study.call_args.kwargs
        assert kwargs["total_available_places"] == expected_places
        assert recruiter.config.get("prolific_recruitment_config") == original_raw

    @pytest.mark.parametrize(
        ("redeploying_from_archive", "remaining_needed", "explicit", "expected_quota"),
        [
            (True, 1, 10, 1),
            (False, 1, 10, 10),
            # initial_recruitment_size (10) < remaining_need (40) < explicit (100):
            # cap at remaining_need (40), not initial_recruitment_size (10).
            (True, 40, 100, 40),
            # When remaining need is unknown (None), leave explicit quota untouched.
            (True, None, 100, 100),
        ],
    )
    def test_lucid_explicit_survey_quota_capped_on_archive_redeploy(
        self, redeploying_from_archive, remaining_needed, explicit, expected_quota
    ):
        original_survey = {"CountryLanguageID": 1, "Quota": explicit}
        original_config = {"survey": original_survey, "qualifications": []}
        service = LucidService(
            api_key="key",
            sha1_hashing_key="hash",
            exp_config={},
            recruitment_config=original_config,
        )

        posted_payloads = []

        def fake_request(method, url, **kwargs):
            posted_payloads.append(json.loads(kwargs["data"]))
            response = MagicMock()
            response.json.return_value = {
                "Survey": {
                    "SurveyNumber": 12345,
                    "SurveySID": "sid-123",
                    "ClientSurveyLiveURL": "https://lucid.example/live",
                }
            }
            return response

        service._request = MagicMock(side_effect=fake_request)
        service.add_qualifications_to_survey = MagicMock()

        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = service
        recruiter.store = _FakeStore()
        recruiter.ad_url = (
            "https://example.com/ad?recruiter=lucid-recruiter&RID=[%RID%]"
        )
        recruiter.config = {
            "id": "exp-1",
            "title": "Test Survey",
            "publish_experiment": False,
        }

        mock_exp = MagicMock()
        mock_exp.estimated_completion_time.return_value = 120
        mock_exp.estimated_max_reward.return_value = 1.5
        mock_exp._archive_remaining_participants_needed.return_value = remaining_needed

        with (
            patch(
                "psynet.deployment_info.read",
                side_effect=lambda key: (
                    redeploying_from_archive
                    if key == "redeploying_from_archive"
                    else "debug"
                ),
            ),
            patch("psynet.experiment.get_experiment", return_value=mock_exp),
            patch("psynet.utils.get_config", return_value={"wage_per_hour": 10.0}),
        ):
            recruiter.open_recruitment(n=10 if remaining_needed != 1 else 1)

        assert len(posted_payloads) == 1
        assert posted_payloads[0]["Quota"] == expected_quota
        # Original recruitment_config and survey dict must remain unmutated.
        assert original_survey == {"CountryLanguageID": 1, "Quota": explicit}
        assert service.recruitment_config is original_config

    def test_explicit_quota_cap_skips_cap_computation_when_no_explicit_quota(self):
        prolific = ProlificRecruiter.__new__(ProlificRecruiter)
        prolific.config = {"prolific_recruitment_config": json.dumps({"filters": []})}
        prolific._archive_explicit_quota_cap = MagicMock()

        with prolific._cap_prolific_recruitment_config_for_archive():
            pass

        prolific._archive_explicit_quota_cap.assert_not_called()

        lucid = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        lucid.lucidservice = SimpleNamespace(
            recruitment_config={"survey": {"CountryLanguageID": 1}}
        )
        lucid._archive_explicit_quota_cap = MagicMock()

        with lucid._cap_lucid_recruitment_config_for_archive():
            pass

        lucid._archive_explicit_quota_cap.assert_not_called()


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_test_experiment("timeline")],
    indirect=True,
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_trial_maker_n_participants_still_needed_real_db(db_session):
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

    # 2 completed, 1 working, 1 failed (ignored): 2 still needed (or 3 if working drops out).
    add_participant(complete=True, status="approved")
    add_participant(complete=True, status="approved")
    add_participant(complete=False, status="working")
    add_participant(complete=False, failed=True, status="working")

    assert trial_maker.n_participants_still_needed() == 2
    assert trial_maker.n_participants_still_needed(count_working=False) == 3


def test_warn_archive_redeploy_recruitment_output(capsys):
    _warn_archive_redeploy_recruitment()
    captured = capsys.readouterr()
    assert "Redis recruiter state" in captured.out
    assert "initial_recruitment_size" in captured.out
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
