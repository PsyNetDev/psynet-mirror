"""Members who keep running out of time: ``GroupBarrier(late_after_time_outs=...)``."""

import sys
from pathlib import Path

import pytest
from dallinger import db
from dallinger.models import timenow
from sqlalchemy import text

from psynet.end import UnsuccessfulEndLogic
from psynet.experiment import get_experiment
from psynet.modular_page import ModularPage, NullControl
from psynet.page import WaitPage
from psynet.pytest_psynet import path_to_test_experiment
from psynet.sync import GroupBarrier, Regrouper, SimpleGrouper

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sync import (  # noqa: E402
    _arrive_at_group_barrier,
    _commit_barrier_arrivals,
    _set_group_clocks_in_the_past,
)
from timeline_hold_helpers import _working_participants  # noqa: E402

in_consents_experiment = pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("consents")], indirect=True
)


def _barrier(n, late_action="leave_group", group_type="team", **kwargs):
    return GroupBarrier(
        "round",
        group_type=group_type,
        late_after=30,
        late_action=late_action,
        late_after_time_outs=n,
        **kwargs,
    )


def _arrive(exp, barrier, participants):
    for participant in participants:
        _arrive_at_group_barrier(exp, barrier, participant)
    _commit_barrier_arrivals()


def _team(exp, size=3):
    members = _working_participants(exp, size)
    grouper = SimpleGrouper(
        "team",
        initial_group_size=size,
        quorum=2,
        below_quorum="continue_without_group",
    )
    _arrive(exp, grouper, members)
    return members


def _answer(
    exp, participant, *, in_time, time_limit=10, feedback=False, control=None, page=None
):
    """Answer a page, or leave it until its time runs out."""
    # Test arrivals skip the timeline step that ends a barrier's waiting.
    participant.waiting_barrier_id = None
    page = page or ModularPage(
        "choose", "Pick", control, time_limit=time_limit, time_estimate=5
    )
    page._after_trial = feedback
    page.consume(exp, participant)
    if not in_time:
        participant.page_deadline = timenow()
    response = page.process_response(
        raw_answer="a" if in_time else None,
        blobs={},
        metadata={"time_limit_reached": not in_time},
        experiment=exp,
        participant=participant,
    )
    page._accept_response(response, exp, participant)


def _play_round(exp, barrier, members, quiet):
    for participant in members:
        _answer(exp, participant, in_time=participant not in quiet)
    _arrive(exp, barrier, members)


@in_consents_experiment
@pytest.mark.parametrize("n", [1, 2])
def test_a_member_who_keeps_running_out_of_time_leaves(
    in_experiment_directory, db_session, n
):
    exp = get_experiment()
    barrier = _barrier(n)
    quiet, *others = members = _team(exp)
    for _ in range(n):
        assert quiet.in_sync_group("team")
        _play_round(exp, barrier, members, quiet=[quiet])

    assert quiet.sync_group_removal_reason("team") == "ran_out_of_time"
    assert not quiet.failed
    assert quiet.group_removal_notice == {
        "next_page": True,
        "text": "Your group went on without you. Please continue.",
    }
    assert set(others[0].sync_group.active_participants) == set(others)
    # Nobody is left waiting, and the leaver starts afresh in a later group.
    assert not any(barrier._participant_is_waiting(p) for p in members)
    assert quiet.time_outs_in_a_row == 0


@in_consents_experiment
def test_a_member_is_removed_without_waiting_for_the_others(
    in_experiment_directory, db_session
):
    exp = get_experiment()
    barrier = _barrier(1)
    quiet, second, third = _team(exp)
    _answer(exp, quiet, in_time=False)
    # So they aren't given anything to do while they wait.
    assert barrier.would_release([quiet])
    assert not barrier.would_release([second])
    _arrive(exp, barrier, [quiet])
    assert quiet.sync_group_removal_reason("team") == "ran_out_of_time"
    assert set(second.sync_group.active_participants) == {second, third}


@in_consents_experiment
def test_only_an_answer_in_time_resets_the_count(in_experiment_directory, db_session):
    exp = get_experiment()
    barrier = _barrier(2)
    quiet, *_ = members = _team(exp)

    _play_round(exp, barrier, members, quiet=[quiet])
    _play_round(exp, barrier, members, quiet=[])
    _play_round(exp, barrier, members, quiet=[quiet])
    assert quiet.time_outs_in_a_row == 1

    # Feedback, a notice with nothing to press and an untimed page don't count.
    notice = NullControl(show_next_button=False)
    _answer(exp, quiet, in_time=False, control=notice)
    _answer(exp, quiet, in_time=False, feedback=True)
    _answer(exp, quiet, in_time=True, feedback=True)
    _answer(exp, quiet, in_time=True, time_limit=None)
    _answer(exp, quiet, in_time=True, page=WaitPage(2, time_limit=10))
    assert quiet.time_outs_in_a_row == 1
    assert quiet.in_sync_group("team")

    _play_round(exp, barrier, members, quiet=[quiet])
    assert quiet.sync_group_removal_reason("team") == "ran_out_of_time"


@in_consents_experiment
def test_a_member_away_after_a_time_out_is_recorded_as_late(
    in_experiment_directory, db_session
):
    """They never came back from a later page, so they left for being late."""
    exp = get_experiment()
    barrier = _barrier(1)
    away, *others = _team(exp)
    _answer(exp, away, in_time=False)
    away.waiting_barrier_id = None
    _set_group_clocks_in_the_past(away.sync_group, seconds=60)
    (link,) = away.sync_group_links
    link.page_deadline = None
    db_session.commit()
    _arrive(exp, barrier, others)
    assert away.sync_group_removal_reason("team") == "late"
    # They may still be in other groups, whose barriers go on counting.
    assert away.time_outs_in_a_row == 1


@in_consents_experiment
def test_an_answer_saved_before_the_removal_locks_a_member_counts(
    in_experiment_directory, db_session
):
    exp = get_experiment()
    barrier = _barrier(1)
    quiet, *_ = _team(exp)
    _answer(exp, quiet, in_time=False)
    db_session.commit()
    group, waiting = quiet.sync_group, {quiet.id}
    assert barrier._late_members(group, waiting) == [quiet]
    with db.engine.connect() as other, other.begin():
        other.execute(text("UPDATE participant SET time_outs_in_a_row = 0"))
    assert barrier._still_late(group, [quiet], waiting) == []


@in_consents_experiment
@pytest.mark.parametrize("n", [2, None])
def test_each_timed_page_in_a_round_counts(in_experiment_directory, db_session, n):
    exp = get_experiment()
    quiet, *others = members = _team(exp)
    for _ in range(2):
        for participant in members:
            _answer(exp, participant, in_time=participant is not quiet)
    _arrive(exp, _barrier(n), members)
    assert quiet.in_sync_group("team") is (n is None)


@in_consents_experiment
def test_time_outs_before_joining_a_group_do_not_count(
    in_experiment_directory, db_session
):
    exp = get_experiment()
    (participant,) = _working_participants(exp, 1)
    _answer(exp, participant, in_time=False)
    assert not participant.time_outs_in_a_row


@in_consents_experiment
@pytest.mark.parametrize("late_action", ["leave_group", "fail"])
def test_everyone_can_run_out_of_time_together(
    in_experiment_directory, db_session, late_action
):
    exp = get_experiment()
    barrier = _barrier(1, late_action)
    members = _team(exp)
    for participant in members:
        _answer(exp, participant, in_time=False)
        barrier.receive_participant(participant)
        barrier.waiting_logic.consume(exp, participant)
    group = members[0].sync_group
    _commit_barrier_arrivals()

    assert group.active_participants == []
    for participant in members:
        assert participant.sync_group_removal_reason("team") == "ran_out_of_time"
        assert participant.failed is (late_action == "fail")
        if participant.failed:
            assert "ran out of time" in participant.failure_tags
            reason = UnsuccessfulEndLogic().failure_reason(participant)
            assert "You took too long" in reason


@in_consents_experiment
def test_the_count_survives_regrouping(in_experiment_directory, db_session):
    exp = get_experiment()
    members = _working_participants(exp, 4)
    cohort = SimpleGrouper(
        "cohort",
        initial_group_size=4,
        quorum=2,
        below_quorum="continue_without_group",
    )
    pairs = Regrouper("pair", within="cohort", group_size=2, deadline=30)
    barrier = _barrier(2, group_type="pair", also_leave=["cohort"])
    _arrive(exp, cohort, members)
    quiet = members[0]
    for time_outs in [1, 2]:
        _arrive(exp, pairs, members)
        assert quiet.in_sync_group("pair")
        for participant in members:
            _answer(exp, participant, in_time=participant is not quiet)
        assert quiet.time_outs_in_a_row == time_outs
        _arrive(exp, barrier, members)
    assert quiet.sync_group_removal_reason("pair") == "ran_out_of_time"
    assert quiet.sync_group_removal_reason("cohort") == "ran_out_of_time"
    assert set(members[1].active_sync_groups["cohort"].active_participants) == set(
        members[1:]
    )


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"late_after_time_outs": 1}, "needs late_after too"),
        (
            {"late_after_time_outs": 0, "late_after": 5, "late_action": "fail"},
            "at least 1",
        ),
        (
            {"late_after_time_outs": True, "late_after": 5, "late_action": "fail"},
            "at least 1",
        ),
    ],
)
def test_late_after_time_outs_is_validated(kwargs, message):
    with pytest.raises(ValueError, match=message):
        GroupBarrier("round", group_type="team", **kwargs)
