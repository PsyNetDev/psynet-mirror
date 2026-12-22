from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from psynet.command_line import _warn_archive_redeploy_recruitment
from psynet.experiment import Experiment
from psynet.recruiters import (
    BaseLucidRecruiter,
    DevLucidRecruiter,
    DevProlificRecruiter,
    ProlificRecruiter,
)
from psynet.timeline import RecruitmentCriterion
from psynet.trial.main import TrialMaker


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
        recruiter.store = MagicMock()
        recruiter.store.get.return_value = None
        recruiter.config = {"id": "exp-1"}

        with patch("psynet.experiment.get_experiment") as mock_get_exp:
            result = recruiter.open_recruitment(n=0)

        assert result["items"] == []
        assert "not opened" in result["message"]
        recruiter.prolificservice.create_study.assert_not_called()
        mock_get_exp.assert_not_called()

    def test_dev_prolific_open_recruitment_zero_reports_not_opened(self):
        recruiter = DevProlificRecruiter.__new__(DevProlificRecruiter)
        recruiter.prolificservice = MagicMock()

        result = recruiter.open_recruitment(n=0)

        assert result["items"] == []
        assert "not opened" in result["message"]
        recruiter.prolificservice.create_study.assert_not_called()

    def test_prolific_run_checks_skips_messages_without_study_id(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.prolificservice = MagicMock()
        recruiter.store = MagicMock()
        recruiter.store.get.return_value = None
        recruiter.config = {"id": "exp-1"}
        recruiter.retry_unpaid_platform_bases = MagicMock()

        recruiter.run_checks()

        recruiter.retry_unpaid_platform_bases.assert_called_once()
        recruiter.prolificservice.get_unread_messages.assert_not_called()

    def test_prolific_recruit_opens_study_on_demand_when_deferred(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.store = MagicMock()
        recruiter.store.get.return_value = None
        recruiter.config = {"id": "exp-1", "auto_recruit": True}
        recruiter.open_recruitment = MagicMock(
            return_value={"items": ["https://study"], "message": "ok"}
        )

        items = recruiter.recruit(n=1)

        assert items == ["https://study"]
        recruiter.open_recruitment.assert_called_once_with(n=1)

    def test_prolific_recruit_respects_auto_recruit_false(self):
        recruiter = ProlificRecruiter.__new__(ProlificRecruiter)
        recruiter.store = MagicMock()
        recruiter.store.get.return_value = None
        recruiter.config = {"id": "exp-1", "auto_recruit": False}
        recruiter.open_recruitment = MagicMock()

        assert recruiter.recruit(n=1) is None
        recruiter.open_recruitment.assert_not_called()

    def test_lucid_open_recruitment_zero_skips_survey_creation(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()

        result = recruiter.open_recruitment(n=0)

        assert result["items"] == []
        assert "not opened" in result["message"]
        recruiter.lucidservice.create_survey.assert_not_called()

    def test_dev_lucid_open_recruitment_zero_reports_not_opened(self):
        recruiter = DevLucidRecruiter.__new__(DevLucidRecruiter)
        recruiter.lucidservice = MagicMock()

        result = recruiter.open_recruitment(n=0)

        assert result["items"] == []
        assert "not opened" in result["message"]
        recruiter.lucidservice.create_survey.assert_not_called()

    def test_lucid_run_checks_skips_api_without_survey_number(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.lucidservice = MagicMock()
        recruiter._recheck_paused_entry = MagicMock()
        recruiter.current_survey_number = MagicMock(return_value=None)

        recruiter.run_checks()

        recruiter._recheck_paused_entry.assert_called_once()
        recruiter.lucidservice.get_submissions.assert_not_called()

    def test_lucid_recruit_opens_survey_on_demand_when_deferred(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.config = {"auto_recruit": True}
        recruiter.open_recruitment = MagicMock(
            return_value={"items": ["https://survey"], "message": "ok"}
        )

        items = recruiter.recruit(n=1)

        assert items == ["https://survey"]
        recruiter.open_recruitment.assert_called_once_with(n=1)

    def test_lucid_recruit_respects_auto_recruit_false(self):
        recruiter = BaseLucidRecruiter.__new__(BaseLucidRecruiter)
        recruiter.current_survey_number = MagicMock(return_value=None)
        recruiter.config = {"auto_recruit": False}
        recruiter.open_recruitment = MagicMock()

        assert recruiter.recruit(n=1) == []
        recruiter.open_recruitment.assert_not_called()


def test_warn_archive_redeploy_recruitment_output(capsys):
    _warn_archive_redeploy_recruitment()
    captured = capsys.readouterr()
    assert "Redis recruiter state" in captured.out
    assert "initial_recruitment_size" in captured.out
    assert "new study or survey" in captured.out
