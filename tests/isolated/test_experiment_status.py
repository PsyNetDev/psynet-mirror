import datetime
import uuid
from contextlib import nullcontext
from unittest.mock import Mock, patch

import pytest
from dallinger import db

from psynet.dashboard.resources import summarize_resource_use
from psynet.experiment import Experiment, ExperimentStatus, Request, get_experiment
from psynet.participant import Participant
from psynet.pytest_psynet import path_to_test_experiment


def test_status_and_backups_skips_before_launch_finished():
    with (
        patch("psynet.db.transaction", return_value=nullcontext()),
        patch("psynet.experiment.is_experiment_launched", return_value=False),
        patch("psynet.experiment.get_experiment") as get_experiment,
    ):
        Experiment.status_and_backups()

    get_experiment.assert_not_called()


def test_record_experiment_status_keeps_credentials_out_of_database():
    status = {
        "basic_data_url": "http://x/basic_data?dashboard_password=s3cret",
        "secret": "launch-secret",
        "requests_per_minute": 3,
    }

    class Exp:
        automatic_backups = True
        artifact_storage = Mock()
        deployment_id = "deployment"
        get_status = Mock(return_value=status)

    with (
        patch("psynet.experiment.ExperimentStatus") as status_model,
        patch("psynet.experiment.db.session.add") as add,
    ):
        Experiment.record_experiment_status.__func__(Exp)

    status_model.assert_called_once_with(requests_per_minute=3, isOffline=False)
    add.assert_called_once_with(status_model.return_value)
    Exp.artifact_storage.write_experiment_status.assert_called_once_with(
        {**status, "isOffline": False},
        "deployment",
    )


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_participant_status_summarizes_statuses_cost_and_time(db_session):
    start = datetime.datetime(2026, 1, 1)
    for status, complete, minutes in [
        ("working", False, None),
        ("approved", True, 10),
        ("approved", True, 30),
        ("returned", False, None),
    ]:
        participant = Participant(
            experiment=get_experiment(),
            recruiter_id="hotair",
            worker_id=str(uuid.uuid4()),
            hit_id="hit",
            assignment_id=str(uuid.uuid4()),
            mode="debug",
        )
        participant.status = status
        participant.complete = complete
        participant.performance_reward = 1.0
        participant.creation_time = start
        if minutes is not None:
            participant.end_time = start + datetime.timedelta(minutes=minutes)
        db.session.add(participant)
    db.session.flush()

    status = Experiment.get_participant_status()

    assert status["participant_statuses"] == {
        "working": 1,
        "approved": 2,
        "returned": 1,
    }
    assert status["median_time_taken"] == 20 * 60
    assert status["total_cost"] == 2.0


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_request_statistics_cover_only_the_lookback_window(db_session):
    now = datetime.datetime.now()
    for age_s, duration in [(10, 0.2), (20, 0.4), (600, 9.0)]:
        db.session.add(
            Request(
                creation_time=now - datetime.timedelta(seconds=age_s),
                duration=duration,
                method="GET",
                endpoint="/timeline",
            )
        )
    db.session.flush()

    assert Experiment.get_request_statistics(lookback_s=60) == {
        "median_response_time": pytest.approx(0.3),
        "requests_per_minute": 2,
    }


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_resource_summary_covers_two_days_and_can_continue(db_session):
    now = datetime.datetime.now()
    for hours_ago, cpu, requests in [(60, 1, 1), (2, 20, 0), (1, 30, 5)]:
        status = ExperimentStatus(
            cpu_usage_pct=cpu, requests_per_minute=requests, median_response_time=0.2
        )
        status.creation_time = now - datetime.timedelta(hours=hours_ago)
        db.session.add(status)
    db.session.flush()

    data = summarize_resource_use()
    assert data["cpu"] == [20, 30]
    assert data["memory"] == [None, None]
    # A minute without page loads has no loading time.
    assert data["response_time"] == [None, 0.2]

    # The page asks for what came after the last value that it has.
    first, last = data["time"]
    assert summarize_resource_use(since=first)["cpu"] == [30]
    assert summarize_resource_use(since=last)["time"] == []
