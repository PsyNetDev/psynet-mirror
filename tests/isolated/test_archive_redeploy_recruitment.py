import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from dallinger import db

from psynet.command_line import _warn_archive_redeploy_recruitment
from psynet.experiment import Experiment, get_experiment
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

        experiment = MagicMock(need_more_participants=True)
        experiment.recruit.side_effect = lambda: recruiter.recruit(n=1)

        with (
            patch("psynet.experiment.get_experiment", return_value=experiment),
            patch(
                "dallinger.recruiters.ProlificRecruiter.open_recruitment",
                return_value={"items": ["https://study"], "message": "ok"},
            ) as super_open,
        ):
            recruiter.run_checks()

        experiment.recruit.assert_called_once_with()
        super_open.assert_called_once_with(n=1)
        assert recruiter._is_recruitment_deferred() is False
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
        experiment = MagicMock(need_more_participants=True)
        experiment.recruit.side_effect = lambda: recruiter.recruit(n=1)

        with patch("psynet.experiment.get_experiment", return_value=experiment):
            recruiter.run_checks()

        experiment.recruit.assert_called_once_with()
        recruiter.open_recruitment.assert_called_once_with(n=1)
        assert recruiter._is_recruitment_deferred() is False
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


class _RealDBDummyTrial(StaticTrial):
    time_estimate = 1

    def show_trial(self, experiment, participant):
        pass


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
