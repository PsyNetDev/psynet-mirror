import datetime
import enum
import functools
import importlib.util
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy
import pytest
from dallinger import db
from dallinger.db import redis_conn
from dallinger.models import RealtimeEvent, RealtimeSession, timenow
from dallinger.realtime import RealtimeGame, Reject, Sent, store
from dallinger.realtime.core import new_session, run_pass
from dallinger.realtime.game import queued_effects
from dallinger.realtime.jobs import _without_commits
from dallinger.realtime.runner import Runner
from dallinger.realtime.store import RUNNING
from dominate import tags
from flask import Flask
from pydantic import BaseModel, ConfigDict, Field, field_validator
from rq import Queue, SimpleWorker
from sqlalchemy import select, update

import psynet
from psynet.bot import Bot
from psynet.experiment import Experiment, get_experiment
from psynet.live_game import (
    FAILED,
    FINISHED,
    NOT_STARTED_MESSAGE,
    PLAYERS_LEFT,
    TIMEOUT,
    TOO_FEW_READY,
    TOO_LATE,
    LiveGame,
    LiveGameFailed,
    LiveGamePage,
    LiveGameRecord,
    LiveGameStatus,
    LiveMessage,
    PlayerReady,
    PlayLiveGame,
    live_game_classes,
)
from psynet.live_game import registry as game_registry
from psynet.live_game.control import LiveGameControl, _players
from psynet.live_game.method_wrappers import _NOT_IN_VIEWS
from psynet.live_game.record import _session_participant_ids
from psynet.live_game.testing import LocalGame, start_game
from psynet.modular_page import ModularPage
from psynet.page import InfoPage
from psynet.participant import Participant
from psynet.pytest_psynet import path_to_test_experiment
from psynet.sync import (
    GroupBarrier,
    ParticipantLinkSyncGroup,
    SimpleGrouper,
    SimpleSyncGroup,
    SyncGroupRound,
    _run_pending_barrier_checks,
    _take_pending_barrier_checks,
    check_group_dropout_policies,
)
from psynet.timeline import Response, ResponseNotReady, Timeline
from psynet.trial.main import Trial

_ISOLATED_DIR = Path(__file__).resolve().parent
if str(_ISOLATED_DIR) not in sys.path:
    sys.path.insert(0, str(_ISOLATED_DIR))
from timeline_hold_helpers import (  # noqa: E402
    _barrier_link_released,
    new_participant,
)

pytestmark = [
    pytest.mark.parametrize(
        "experiment_directory",
        [path_to_test_experiment("live_game")],
        indirect=True,
    ),
    pytest.mark.usefixtures("in_experiment_directory"),
]


class _Game(LiveGame):
    """A game whose state starts empty and is its view, for a test game to
    extend with only what the test exercises."""

    def initial_state(self, players):
        return {}

    def view(self, state, player_id):
        return state


@pytest.fixture
def pair(db_session):
    """A pair group, its leader first, and the experiment's game barrier."""
    experiment = get_experiment()
    return _pair(db_session, [new_participant(experiment) for _ in range(2)])


@pytest.fixture
def bot_and_person(db_session, monkeypatch):
    """A pair group of a bot and a person, and the experiment's game barrier."""
    # Bot() otherwise waits for a launched server and opens its first page.
    monkeypatch.setattr(
        Bot, "wait_until_experiment_launch_is_complete", lambda self: None
    )
    monkeypatch.setattr(Bot, "_advance_to_first_page", lambda self: None)
    return _pair(db_session, [Bot(), new_participant(get_experiment())])


def _pair(db_session, members):
    experiment = get_experiment()
    group = SimpleSyncGroup(
        group_type="pair",
        initial_group_size=2,
        max_group_size=2,
        quorum=2,
        n_active_participants=2,
        accepts_top_ups=False,
        below_quorum="continue_without_group",
    )
    db_session.add(group)
    for member in members:
        member.status = "working"
        group.add_participant(member)
    group.leader = members[0]
    db_session.commit()
    (game_barrier,) = {
        elt.links["barrier"]
        for elt in experiment.timeline.all_elts
        if getattr(elt.links.get("barrier"), "id", None) == "pick_numbers"
    }
    return members, game_barrier


def _play(id_="trial_game", page=None, **kwargs):
    """A PlayLiveGame of the pick-numbers game, as a trial's show_trial
    builds one for each participant."""
    if page is None:
        page = LiveGamePage(id_, "Play.", "/static/game.js", time_estimate=5)
    kwargs.setdefault("game_class", type(_pick_numbers()))
    if "late_after" not in kwargs:
        kwargs.setdefault("max_wait_time", 60)
    return PlayLiveGame(id_=id_, group_type="pair", page=page, **kwargs)


def _page_of(game_barrier, page_kwargs=None, **control_kwargs):
    """A game page that plays the session ``game_barrier`` starts."""
    page = LiveGamePage(
        "game",
        "Play.",
        "/static/game.js",
        time_estimate=5,
        **control_kwargs,
        **(page_kwargs or {}),
    )
    _play(game_barrier.id, page)
    return page


def _reach(game_barrier, member):
    """Run the game barrier's first step, which every participant who reaches
    it takes, one who has left the group included."""
    first, *barrier = game_barrier.resolve()
    assert barrier
    first.consume(get_experiment(), member)


def _arrive(game_barrier, member):
    """Arrive as the response route does: commit, then check the barrier."""
    _reach(game_barrier, member)
    game_barrier.receive_participant(member)
    game_barrier.waiting_logic.consume(get_experiment(), member)
    db.session.commit()
    _run_pending_barrier_checks(_take_pending_barrier_checks())
    db.session.commit()


def _game_id(participant, play_id):
    game = participant.live_games.get(play_id)
    return None if game is None else game.id


def test_each_pass_through_the_game_barrier_starts_a_new_game(pair):
    members, game_barrier = pair
    members[0].live_game_data = {
        "earlier": {
            "id": 7,
            "history": [{"id": 6, "answer": "lost"}, {"id": 7, "answer": "won"}],
        }
    }
    session_ids = []
    for _ in range(2):
        _arrive(game_barrier, members[0])
        assert members[0].live_games[game_barrier.id].status == "not_started"
        _arrive(game_barrier, members[1])
        session_ids.append(members[0].live_games[game_barrier.id].id)

    assert None not in session_ids
    assert session_ids[0] != session_ids[1]
    games = members[0].live_games
    assert (games["earlier"].id, games["earlier"].answer) == (7, "won")
    assert games[game_barrier.id].answer is None
    # Every game the participant played at each step, oldest first, with
    # their answer in each.
    history = members[0].live_game_history
    assert [(game.id, game.answer) for game in history["earlier"]] == [
        (6, "lost"),
        (7, "won"),
    ]
    assert [game.id for game in history[game_barrier.id]] == session_ids
    assert "never_reached" not in games


def test_a_participant_who_reaches_the_game_barrier_again_has_no_game_yet(pair):
    members, game_barrier = pair
    session_id = _pair_session(pair)
    assert _game_id(members[1], game_barrier.id) == session_id

    # A participant who has left the group passes the barrier without
    # arriving at it.
    _reach(game_barrier, members[1])

    assert _game_id(members[1], game_barrier.id) is None
    assert _game_id(members[0], game_barrier.id) == session_id


def test_the_page_script_sends_the_ready_message_s_type():
    script = Path(psynet.__file__).parent / "resources/scripts/live-game.js"

    assert f'const READY = "{PlayerReady.type}";' in script.read_text()


def test_a_game_starts_from_its_game_barrier_s_settings(pair):
    session_id = _pair_session(pair)

    assert store.realtime_state(session_id)["pick_reward"] == 0.5
    # Only a session the game barrier starts gets them.
    assert _pick_numbers().initial_state(["1"])["pick_reward"] == 0


def test_an_game_barrier_s_settings_must_be_json_the_game_takes(registry, monkeypatch):
    class Fixed(_Game):
        name = "fixed"

        def view(self, state, player_id):
            return {}

        def bot(self, view, player_id, now):
            return None

    class Varied(Fixed):
        name = "varied"

        def initial_state(self, players, settings):
            return {"settings": settings}

    def game_barrier(game_class, settings):
        return _play("game", game_class=game_class, settings=settings).barrier

    # A group's release rebuilds the game barrier, so it has to find the game.
    with pytest.raises(TypeError, match="'game' can't be saved: .* is a local class"):
        game_barrier(Fixed, None)
    for game_class in (Fixed, Varied):
        game_class.__qualname__ = game_class.__name__
        monkeypatch.setitem(globals(), game_class.__name__, game_class)

    with pytest.raises(TypeError, match="Fixed.initial_state takes no settings"):
        game_barrier(Fixed, {"rounds": 3})
    with pytest.raises(TypeError, match="settings for Varied can't be saved as JSON"):
        game_barrier(Varied, {"rounds": {3}})
    with pytest.raises(TypeError, match="Varied.initial_state needs settings"):
        game_barrier(Varied, None)
    assert game_barrier(Fixed, None).settings is None
    given = {"rounds": (3, 5)}
    assert game_barrier(Varied, given).settings == {"rounds": [3, 5]}
    # A test calls the game with settings directly.
    assert _game_part(Varied().initial_state(["1"], {"rounds": 3})) == {
        "settings": {"rounds": 3}
    }


def test_player_settings_need_a_game_that_takes_them():
    class Roles(_Game):
        name = "roles"

        def initial_state(self, players, settings, player_settings):
            return {"roles": player_settings}

        def bot(self, view, player_id, now):
            return None

    with pytest.raises(TypeError, match="takes no player settings"):
        _play(player_settings={1: "buyer"})
    with pytest.raises(TypeError, match="can't take newcomers"):
        _play(game_class=Roles, player_settings={1: "buyer"}, join_running_game=True)
    # A test gives them in player order, as the game gets them.
    game = LocalGame(Roles, players=2, player_settings=["buyer", "seller"])
    assert game.state["roles"] == ["buyer", "seller"]


def _trial_game_barrier(settings):
    """The barrier of a PlayLiveGame with settings from a trial's definition."""
    return _play(settings=settings).barrier


def test_each_round_s_game_barriers_start_a_game_with_that_round_s_settings(pair):
    members, _ = pair
    rewards = []
    for pick_reward in (0.1, 0.2):
        for member in members:
            _arrive(_trial_game_barrier({"pick_reward": pick_reward}), member)
        session_id = _game_id(members[0], "trial_game")
        assert _game_id(members[1], "trial_game") == session_id
        rewards.append(store.realtime_state(session_id)["pick_reward"])

    assert rewards == [0.1, 0.2]


def test_a_group_with_fewer_than_min_players_starts_no_game(pair, monkeypatch):
    members, game_barrier = pair
    monkeypatch.setattr(type(_pick_numbers()), "min_players", 3)

    for member in members:
        _arrive(game_barrier, member)

    assert _game_id(members[0], game_barrier.id) is None


_releases = []


def _note_release(participants, live_game):
    _releases.append((sorted(p.id for p in participants), live_game.id))


@pytest.mark.parametrize("min_players, starts", [(2, True), (3, False)])
def test_on_release_runs_when_the_group_s_game_is_created(
    pair, monkeypatch, min_players, starts
):
    members, _ = pair
    monkeypatch.setattr(type(_pick_numbers()), "min_players", min_players)
    game_barrier = _play(on_release=_note_release).barrier
    _releases.clear()

    for member in members:
        _arrive(game_barrier, member)

    game_id = _game_id(members[0], "trial_game")
    assert (game_id is not None) is starts
    # With no game, because the group is too small, the record's id is None.
    assert _releases == [(sorted(m.id for m in members), game_id)]


class UnpaidGame(_Game):
    """A game that pays nothing itself, for a trial that pays."""

    name = "unpaid_game"

    def view(self, state, player):
        return {}

    def bot(self, view, player, now):
        return None


def test_a_game_and_the_trial_it_s_played_in_can_t_both_pay():
    from psynet.trial.main import Trial

    class PaysPerWin:
        live_game_class = None

        def compute_performance_reward(self, score):
            return score * 0.1

    class PaysNothing:
        live_game_class = None
        compute_performance_reward = Trial.compute_performance_reward

    # The pick-numbers game pays through its performance_reward.
    barrier = _play().barrier
    barrier._check_trial(PaysNothing())
    with pytest.raises(TypeError, match="PaysPerWin pays through compute_performance"):
        barrier._check_trial(PaysPerWin())

    # A game that leaves the paying to its trial, whose inherited
    # performance_reward PsyNet still wraps.
    assert UnpaidGame.performance_reward is not LiveGame.performance_reward
    _play("unpaid_game", game_class=UnpaidGame).barrier._check_trial(PaysPerWin())

    # A trial that plays a game other than the one its class names.
    PaysNothing.live_game_class = UnpaidGame
    with pytest.raises(TypeError, match="live_game_class is UnpaidGame"):
        barrier._check_trial(PaysNothing())


def test_a_trial_class_that_names_a_paying_game_can_t_pay_too():
    from psynet.trial.main import Trial

    # Raised when the experiment's module defines the class.
    with pytest.raises(TypeError, match="PaysToo pays through compute_performance"):

        class PaysToo(Trial):
            live_game_class = type(_pick_numbers())

            def compute_performance_reward(self, score):
                return score * 0.1

    class PlaysPickNumbers:
        live_game_class = type(_pick_numbers())

    # Also when the class inherits the game it names.
    with pytest.raises(TypeError, match="AlsoPays pays through compute_performance"):

        class AlsoPays(PlaysPickNumbers, Trial):
            def compute_performance_reward(self, score):
                return score * 0.1

    with pytest.raises(TypeError, match="NoGame.live_game_class must be a LiveGame"):

        class NoGame(Trial):
            live_game_class = int


def test_the_members_of_a_group_must_arrive_with_the_same_settings(pair):
    members, _ = pair
    _arrive(_trial_game_barrier({"pick_reward": 0.1}), members[0])

    with pytest.raises(
        ValueError,
        match=f"Participant {members[1].id} arrived at the PlayLiveGame "
        "'trial_game' with settings that differ from those of the members of "
        "their group who are waiting there.",
    ):
        _arrive(_trial_game_barrier({"pick_reward": 0.2}), members[1])


def test_an_game_barrier_s_settings_can_t_use_a_key_its_saved_form_reserves():
    with pytest.raises(
        TypeError,
        match="PlayLiveGame 'trial_game' can't be saved: .*'__type__'",
    ):
        _trial_game_barrier({"__type__": "fast"})


def _rendered_page_config(page, participant, monkeypatch):
    rendered = {}

    def capture(template_string, **template_args):
        rendered.update(template_args)
        return ""

    monkeypatch.setattr("psynet.timeline.render_string_with_translations", capture)
    with Flask(__name__).test_request_context("/timeline"):
        page.render(get_experiment(), participant)
    return rendered["page_config"]


def test_a_live_game_page_gets_its_game_when_it_renders(pair, monkeypatch):
    members, game_barrier = pair
    page = _page_of(game_barrier)

    with pytest.raises(
        ValueError,
        match=f"Participant {members[0].id} hasn't reached the PlayLiveGame "
        f"'{game_barrier.id}', whose game page",
    ):
        _rendered_page_config(page, members[0], monkeypatch)
    # A bot that doesn't render its pages is stopped too.
    with pytest.raises(ValueError, match="hasn't reached the PlayLiveGame"):
        page.control.check_ready_for_response(get_experiment(), members[0])
    _reach(game_barrier, members[0])
    assert _rendered_page_config(page, members[0], monkeypatch)["liveGame"] == {
        "playId": game_barrier.id,
        "liveGameId": None,
        "gameChannel": None,
        "autoAdvance": True,
        "showResultFor": 0,
        "playerLeftMessage": "Another player has left the game.",
        "noGameMessage": "Your group couldn't start the game.",
        "tooLateMessage": "The game had already stopped taking new players.",
        "waitingStatus": "Waiting for the other players to open the game",
        "endedStatus": "The game is over.",
        "players": [],
    }
    for member in members:
        _arrive(game_barrier, member)

    session_id = _game_id(members[1], game_barrier.id)
    js_vars = _rendered_page_config(page, members[1], monkeypatch)["liveGame"]
    assert [player["you"] for player in js_vars.pop("players")] == [
        member.id == members[1].id for member in sorted(members, key=lambda m: m.id)
    ]
    assert js_vars == {
        "playId": game_barrier.id,
        "liveGameId": session_id,
        "gameChannel": "pick_numbers",
        "autoAdvance": True,
        "showResultFor": 0,
        "playerLeftMessage": "Another player has left the game.",
        "noGameMessage": "Your group couldn't start the game.",
        "tooLateMessage": "The game had already stopped taking new players.",
        "waitingStatus": "Waiting for the other players to open the game",
        "endedStatus": "The game is over.",
    }


def test_a_live_game_page_can_leave_moving_on_to_its_javascript(pair, monkeypatch):
    members, game_barrier = pair
    page = _page_of(game_barrier, auto_advance=False)

    _reach(game_barrier, members[0])
    js_vars = _rendered_page_config(page, members[0], monkeypatch)

    assert js_vars["liveGame"]["autoAdvance"] is False


@pytest.mark.parametrize(
    "kwargs", [{"show_result_for": -1}, {"show_result_for": 5, "auto_advance": False}]
)
def test_a_live_game_page_refuses_a_show_result_for_it_can_t_honour(kwargs):
    with pytest.raises(ValueError, match="show_result_for"):
        LiveGamePage("game", "Play.", "/static/game.js", time_estimate=5, **kwargs)


@pytest.mark.parametrize("message", ["Your partner has left.", None])
def test_a_live_game_page_can_change_or_hide_its_player_left_notice(
    pair, monkeypatch, message
):
    members, game_barrier = pair
    page = _page_of(game_barrier, player_left_message=message)

    _reach(game_barrier, members[0])
    js_vars = _rendered_page_config(page, members[0], monkeypatch)

    assert js_vars["liveGame"]["playerLeftMessage"] == message


@pytest.mark.parametrize("message", ["Your partner didn't arrive.", None])
def test_a_live_game_page_can_change_or_hide_its_no_game_notice(
    pair, monkeypatch, message
):
    members, game_barrier = pair
    page = _page_of(game_barrier, no_game_message=message)

    _reach(game_barrier, members[0])
    js_vars = _rendered_page_config(page, members[0], monkeypatch)

    assert js_vars["liveGame"]["noGameMessage"] == message


def test_a_live_game_page_shows_no_second_notice_when_the_group_has_left(
    pair, monkeypatch
):
    members, game_barrier = pair
    page = _page_of(game_barrier)

    _reach(game_barrier, members[0])
    members[0].group_removal_notice = {
        "page_uuid": members[0].page_uuid,
        "text": "Your partner is no longer in your group. Please continue.",
    }
    js_vars = _rendered_page_config(page, members[0], monkeypatch)

    assert js_vars["liveGame"]["noGameMessage"] is None


def test_a_play_live_game_needs_a_game_page_of_its_own(pair):
    unnamed = PlayLiveGame(
        group_type="pair",
        game_class=type(_pick_numbers()),
        page=LiveGamePage("game", "Play.", "/static/game.js", time_estimate=5),
        max_wait_time=60,
    )
    assert unnamed.barrier.id == "pick_numbers"
    with pytest.raises(TypeError, match="needs a limit on its wait"):
        PlayLiveGame(
            group_type="pair",
            game_class=type(_pick_numbers()),
            page=LiveGamePage("game", "Play.", "/static/game.js", time_estimate=5),
        )

    page = LiveGamePage("game", "Play.", "/static/game.js", time_estimate=5)
    # The page follows the barrier.
    assert _play("first", page).resolve()[-1] is page
    with pytest.raises(
        ValueError, match="already the page of the PlayLiveGame 'first'"
    ):
        _play("second", page)
    with pytest.raises(TypeError, match="must be a LiveGamePage"):
        _play("third", InfoPage("Play.", time_estimate=5))


def test_a_live_game_page_marks_its_content_and_has_a_live_game_control():
    page = LiveGamePage(
        "game", tags.p("Play.", id="board"), "/static/game.js", time_estimate=5
    )

    assert isinstance(page.control, LiveGameControl)
    # PsyNet hides what's marked on a page without a game.
    assert "data-live-game" in str(page.prompt.text)
    assert _play("first", page).resolve()[-1] is page


def test_a_live_game_page_passes_its_options_to_its_control():
    page = LiveGamePage(
        "game",
        "Play.",
        "/static/game.js",
        names="anonymous",
        show_result_for=8,
        waiting_status="Waiting for your partner",
        player_left_message=None,
        time_estimate=5,
    )

    assert page.control.names == "anonymous"
    assert page.control.show_result_for == 8
    assert page.control.waiting_status == "Waiting for your partner"
    assert page.control.player_left_message is None
    with pytest.raises(ValueError, match="names must be one of"):
        LiveGamePage(
            "game", "Play.", "/static/game.js", names="hidden", time_estimate=5
        )


def test_a_live_game_page_has_to_belong_to_a_play_live_game(pair, monkeypatch):
    members, _ = pair
    page = LiveGamePage("game", "Play.", "/static/game.js", time_estimate=5)

    with pytest.raises(TypeError, match="has to be the page of a PlayLiveGame"):
        _rendered_page_config(page, members[0], monkeypatch)


def test_a_page_variable_can_t_share_the_control_s_name(pair, monkeypatch):
    members, game_barrier = pair
    page = _page_of(game_barrier, page_kwargs=dict(page_config={"liveGame": "mine"}))
    _reach(game_barrier, members[0])

    with pytest.raises(
        ValueError,
        match="Duplicate page configuration key 'liveGame': contributed by "
        "the page's page_config or a component's get_page_config and control "
        "LiveGameControl.",
    ):
        _rendered_page_config(page, members[0], monkeypatch)


def test_a_follower_who_reloads_finds_the_group_s_game(pair):
    members, game_barrier = pair
    for member in members:
        _arrive(game_barrier, member)
    leader_session = _game_id(members[0], game_barrier.id)
    follower_id = members[1].id
    member_ids = sorted(member.id for member in members)
    db.session.expunge_all()

    follower = Participant.query.get(follower_id)

    session_id = _game_id(follower, game_barrier.id)
    assert session_id == leader_session
    row = db.session.get(RealtimeSession, session_id)
    assert row.game_type == "pick_numbers"
    assert sorted(row.members) == member_ids
    assert redis_conn.sismember(RUNNING, session_id)


def _problems(reason):
    """A rejection's reason with its problems as a set, since Pydantic's
    versions list them in different orders."""
    head, _, problems = reason.partition(" message: ")
    return head, set(problems.removesuffix(".").split("; "))


def _pick_numbers():
    # From the experiment's module, since the registry fixture empties the
    # registry that realtime_games reads.
    return sys.modules[type(get_experiment()).__module__].PickNumbers()


def _psynet(**fields):
    """PsyNet's entry in a state, for a game played by participant 1 alone,
    with ``fields`` changed."""
    entry = {
        "participant_ids": [1],
        "ready": [],
        "away": [],
        "players_left": False,
        "too_few_ready": False,
        "duration": None,
        "started_at": None,
        "ends_at": None,
        "time_up": False,
        "last_tick": None,
        "last_event": None,
        "join_tick_at": None,
        "accepts_players": True,
        "too_late": [],
        "group_id": None,
        "stop_top_ups_at_end": False,
        **fields,
    }
    entry.setdefault("away_since", [None] * len(entry["participant_ids"]))
    return entry


def _started(**state):
    """A state, or a view, of a game participant 1 plays alone, as player
    0, which has started."""
    return {**state, "psynet": _psynet(ready=[0], started_at=0)}


def _started_view(**view):
    """The view of player 0, participant 1, in a game they play alone, which
    has started, as Dallinger gives it to a bot."""
    entry = _psynet(ready=[0], started_at=0)
    for key in _NOT_IN_VIEWS:
        del entry[key]
    return {**view, "psynet": {**entry, "you": 0}}


def _game_part(state):
    """The state without PsyNet's entry for the ready step."""
    return {key: value for key, value in state.items() if key != "psynet"}


@pytest.mark.parametrize(
    "message, reason",
    [
        (
            {"type": "pick", "message": {"number": "7", "colour": "red"}},
            "Invalid 'pick' message: colour: Extra inputs are not permitted; "
            "number: Input should be a valid integer.",
        ),
        (
            {"type": "pick", "message": 7},
            "Invalid 'pick' message: Input should be an object.",
        ),
        (
            {"type": "pick"},
            "Invalid 'pick' message: number: Field required.",
        ),
        ({"type": "choose", "message": {}}, "Unknown message type 'choose'."),
        ({"type": "x" * 60}, f"Unknown message type '{'x' * 50}'."),
        (
            {"type": "pick", "message": {"number": 7}, "round": 1},
            'A message is an object with a "type" and a "message".',
        ),
        (7, 'A message is an object with a "type" and a "message".'),
        ({"type": ["pick"]}, 'A message is an object with a "type" and a "message".'),
    ],
)
def test_a_message_that_doesn_t_match_its_type_is_rejected(message, reason):
    game = _pick_numbers()
    state = game.initial_state(["1", "2"])
    start_game(game, state)

    with pytest.raises(Reject) as rejected:
        game.apply(state, "1", message, 0.5, Sent())

    assert _problems(rejected.value.reason) == _problems(reason)
    assert state["picks"] == [None, None]


def _pair_session(pair):
    members, game_barrier = pair
    for member in members:
        _arrive(game_barrier, member)
    return _game_id(members[0], game_barrier.id)


def test_a_game_page_shows_its_players_by_pseudonym(pair):
    from psynet.live_game.control import _players, _players_payload

    members, game_barrier = pair
    session_id = _pair_session(pair)
    order = _session_participant_ids(session_id)
    first = next(m for m in members if m.id == order[0])
    other = next(m for m in members if m.id == order[1])

    players = _players(first, game_barrier.id)
    assert [p["you"] for p in players] == [True, False]
    assert players[0]["label"] == "You"
    assert players[1]["label"] == players[1]["name"] == other.pseudonym.name
    assert players[1]["css_color"] == other.pseudonym.css_color
    # The page's variables carry them, and the route gives the same.
    control = _game_page().control
    assert control.play_id == game_barrier.id
    js_vars = control.get_participant_page_config(None, first)
    assert js_vars["liveGame"]["players"] == players
    assert _players_payload(first.unique_id, game_barrier.id) == {"players": players}
    assert _players_payload("nobody", game_barrier.id) == {"players": []}
    assert _players(first, "never_reached") == []


def test_an_anonymous_game_page_never_gets_the_players_pseudonyms(db_session):
    from psynet.live_game.control import _players

    experiment = get_experiment()
    members, _ = _pair(db_session, [new_participant(experiment) for _ in range(2)])
    page = LiveGamePage(
        "anonymous", "Play.", "/static/game.js", names="anonymous", time_estimate=5
    )
    barrier = _play("anonymous", page=page).barrier
    assert barrier.names == "anonymous"
    for member in members:
        _arrive(barrier, member)

    players = _players(members[0], "anonymous")
    assert [p["label"] for p in players if not p["you"]] == ["Your partner"]
    for player in players:
        assert (player["name"], player["css_color"], player["emoji"]) == (None,) * 3
        assert members[1].pseudonym.name not in str(player)
    with pytest.raises(ValueError, match="names must be one of"):
        LiveGamePage(
            "anonymous", "Play.", "/static/game.js", names="hidden", time_estimate=5
        )


@pytest.mark.parametrize("names", ["shown", "anonymous"])
def test_a_game_page_shows_each_player_s_info(db_session, names):
    from psynet.live_game.control import _players, _players_payload

    experiment = get_experiment()
    members, _ = _pair(db_session, [new_participant(experiment) for _ in range(2)])
    for member in members:
        member.var.avatar = f"avatar-{member.id}"
    page = LiveGamePage(
        "avatars",
        "Play.",
        "/static/game.js",
        names=names,
        player_info=lambda participant: {"avatar": participant.var.avatar},
        time_estimate=5,
    )
    play = _play("avatars", page=page)
    for member in members:
        save_info, *_ = play.resolve()
        save_info.consume(experiment, member)
        _arrive(play.barrier, member)
    # Read when the participant reaches the game, so a later change isn't shown.
    members[0].var.avatar = "changed"

    players = _players(members[0], "avatars")
    by_you = {player["you"]: player["info"] for player in players}
    assert by_you[True] == {"avatar": f"avatar-{members[0].id}"}
    # An anonymous page doesn't get the others' info.
    assert by_you[False] == (
        None if names == "anonymous" else {"avatar": f"avatar-{members[1].id}"}
    )
    assert _players_payload(members[0].unique_id, "avatars") == {"players": players}
    bad = LiveGamePage(
        "bad", "Play.", "/static/game.js", player_info=lambda p: {1, 2}, time_estimate=5
    )
    with pytest.raises(TypeError, match="can't be saved as JSON"):
        _play("bad", page=bad).resolve()[0].consume(experiment, members[0])
    with pytest.raises(TypeError, match="must be a function"):
        LiveGamePage(
            "bad",
            "Play.",
            "/static/game.js",
            player_info={"avatar": 1},
            time_estimate=5,
        )
    # A later visit with a page without player_info shows none.
    plain = LiveGamePage("avatars", "Play.", "/static/game.js", time_estimate=5)
    _play("avatars", page=plain).resolve()[0].consume(experiment, members[0])
    (you,) = [player for player in _players(members[0], "avatars") if player["you"]]
    assert you["info"] is None


def _play_to_the_end(session_id, messages, write_record=True):
    """Play the session, sending each ``(player_id, number, payload)`` as a
    page would, a little apart, until it ends, and write its record unless
    ``write_record`` is false (see :func:`_write_records`)."""
    runner = Runner(store.experiment_games(), name="test-runner")
    playing = threading.Thread(target=runner.run)
    playing.start()
    try:
        # Messages that arrive before the runner starts the session's clock
        # all get session time 0.
        deadline = time.monotonic() + 5
        while session_id not in runner.sessions and time.monotonic() < deadline:
            time.sleep(0.01)
        assert session_id in runner.sessions
        for player_id, number, payload in messages:
            time.sleep(0.05)
            envelope = {"number": number, "browser_time": 1.8e9, "view_time": 0.0}
            store.add_entry(
                session_id,
                {
                    "type": "message",
                    "participant": player_id,
                    "scope": "page",
                    "data": json.dumps({"envelope": envelope, "payload": payload}),
                },
            )
        deadline = time.monotonic() + 5
        while store.running_sessions() and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        runner.stop()
        playing.join(5)
    assert not playing.is_alive()
    assert store.running_sessions() == []
    if write_record:
        _write_records()


def _write_records():
    """Run the queued jobs, which write the sessions' records."""
    queues = [Queue(name, connection=redis_conn) for name in ("high", "default")]
    SimpleWorker(queues, connection=redis_conn).work(burst=True)


@pytest.fixture
def played(pair):
    """A pair's session, played to the end, with the pair's player ids and
    the times before and after it was played."""
    session_id = _pair_session(pair)
    first, second = (str(member.id) for member in pair[0])
    # Redis's entry IDs, which give receive times, are in whole milliseconds.
    before = timenow().replace(microsecond=0)
    _play_to_the_end(
        session_id,
        [
            (first, 1, READY),
            (first, 2, {"type": "pick", "message": {"number": 7}}),
            (second, 1, READY),
            (first, 3, {"type": "pick", "message": {"number": "7"}}),
            (second, 2, {"type": "guess", "message": {}}),
            (first, 4, {"type": "pick", "message": {"number": 3}}),
            (second, 3, {"type": "pick", "message": {"number": 5}}),
        ],
    )
    return session_id, first, second, before, timenow()


READY = {"type": "psynet_ready", "message": {}}


def _played_pick_numbers():
    """Return the PickNumbers class that PsyNet plays, which isn't the
    experiment module's when Dallinger's test fixtures run experiment.py
    again."""
    (game_class,) = [g for g in live_game_classes() if g.name == "pick_numbers"]
    return game_class


def _pick(number):
    (pick,) = _played_pick_numbers().messages
    return pick(number=number)


def test_the_game_plays_for_a_group_s_bots_once_they_are_ready(bot_and_person):
    session_id = _pair_session(bot_and_person)
    bot, person = (str(member.id) for member in bot_and_person[0])

    _play_to_the_end(
        session_id,
        [(person, 1, READY), (person, 2, {"type": "pick", "message": {"number": 5}})],
    )

    assert db.session.get(RealtimeSession, session_id).bots == [int(bot)]
    saved = LiveGameRecord(session_id).messages
    # Players are numbered in participant id order.
    bot_player = sorted([int(bot), int(person)]).index(int(bot))
    assert [
        (message.participant_id, message.player, message.status, message.message)
        for message in saved
    ] == [
        (int(bot), bot_player, "accepted", PlayerReady()),
        (int(person), 1 - bot_player, "accepted", PlayerReady()),
        (int(bot), bot_player, "accepted", _pick(10 + bot_player)),
        (int(person), 1 - bot_player, "accepted", _pick(5)),
    ]


def test_a_played_game_s_messages_read_back_in_order_with_their_status(played):
    session_id, first, second, before, after = played

    saved = LiveGameRecord(session_id).messages

    assert [
        (
            message.player,
            message.number,
            message.status,
            message.reason,
            message.message,
        )
        for message in saved
    ] == [
        (0, 1, "accepted", None, PlayerReady()),
        (0, 2, "rejected", NOT_STARTED_MESSAGE, _pick(7)),
        (1, 1, "accepted", None, PlayerReady()),
        (
            0,
            3,
            "rejected",
            "Invalid 'pick' message: number: Input should be a valid integer.",
            None,
        ),
        (1, 2, "rejected", "Unknown message type 'guess'.", None),
        (0, 4, "accepted", None, _pick(3)),
        (1, 3, "accepted", None, _pick(5)),
    ]
    assert [message.participant_id for message in saved[:3]] == [
        int(first),
        int(first),
        int(second),
    ]
    assert saved[4].payload == {"type": "guess", "message": {}}
    # On the game's clock, which starts with the second player's ready
    # message, so the messages before it have negative times.
    times = [message.time for message in saved]
    assert times == sorted(set(times))
    assert times[0] < times[1] < times[2] == 0
    assert times[-1] < (after - before).total_seconds()
    for message in saved:
        assert before <= message.receive_time <= after
        assert message.browser_time == 1.8e9
    # Each page's view was from session time 0, before the game started.
    view_times = {message.view_time for message in saved}
    assert len(view_times) == 1
    assert view_times.pop() <= times[0] < 0


def test_a_game_s_messages_of_one_type_are_picked_out_by_their_type(
    played, monkeypatch
):
    session_id, first, second, _, _ = played
    (pick,) = _played_pick_numbers().messages
    # As when Dallinger's test fixtures run experiment.py again, so the
    # caller's class isn't the one the game lists.
    pick_again = type(
        "Pick",
        (LiveMessage,),
        {
            "__module__": pick.__module__,
            "__qualname__": pick.__qualname__,
            "__annotations__": {"number": int},
            "type": "pick",
            "apply": pick.apply,
        },
    )

    monkeypatch.setitem(
        _played_pick_numbers()._message_types,
        "pick",
        pick_again,
    )
    saved = [m for m in LiveGameRecord(session_id).messages if m.type == "pick"]

    assert [(message.player, message.number) for message in saved] == [
        (0, 2),
        (0, 3),
        (0, 4),
        (1, 3),
    ]
    assert saved[1].message is None
    assert all(
        isinstance(message.message, pick_again)
        for i, message in enumerate(saved)
        if i != 1
    )


def test_a_message_its_type_can_no_longer_read_comes_back_without_it(
    played, monkeypatch, caplog
):
    session_id, first, second, _, _ = played
    game_class = _played_pick_numbers()

    class Pick(LiveMessage):
        type = "pick"
        number: int

        @field_validator("number")
        @classmethod
        def refuse(cls, number):
            raise TypeError("not any more")

        def apply(self, game, state, player, now):
            pass

    monkeypatch.setattr(game_class, "_message_types", {"pick": Pick})

    with caplog.at_level("WARNING", logger="psynet"):
        saved = LiveGameRecord(session_id).messages

    assert [(message.number, message.status, message.message) for message in saved] == [
        (1, "accepted", None),
        (2, "rejected", None),
        (1, "accepted", None),
        (3, "rejected", None),
        (2, "rejected", None),
        (4, "accepted", None),
        (3, "accepted", None),
    ]
    assert saved[5].payload == {"type": "pick", "message": {"number": 3}}
    # The three picks that pass the field checks reach the validator. The
    # others fail a check, as a page's message can, which isn't logged.
    (record,) = caplog.records
    assert record.getMessage().startswith(
        f"3 of game {session_id}'s saved messages came back with message None"
    )
    assert "not any more" in caplog.text


def test_a_record_can_t_read_the_messages_of_a_game_that_isn_t_defined(
    pair, monkeypatch
):
    session_id = _pair_session(pair)
    monkeypatch.setattr(game_registry, "_live_game_classes", {})

    with pytest.raises(ValueError, match="no LiveGame with that name"):
        LiveGameRecord(session_id).messages


class Move(LiveMessage):
    type = "move"
    to: tuple[int, int]

    def apply(self, game, state, player_id, now):
        state["held"] = type(self.to).__name__
        state["at"] = self.to


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(game_registry, "_live_game_classes", {})
    return game_registry._live_game_classes


class Point(BaseModel):
    x: int
    y: int


class Place(LiveMessage):
    type = "place"
    at: Point
    heading: float = 0

    def apply(self, game, state, player_id, now):
        state["at"] = self.at


@pytest.fixture
def walk(registry):
    class Walk(_Game):
        name = "walk"
        messages = [Move, Place]

    return Walk()


def test_a_field_holds_its_type_and_is_stored_as_json(walk):
    state = _started()

    walk.apply(state, "1", {"type": "move", "message": {"to": [2, 3]}}, 0, Sent())

    assert _game_part(state) == {"held": "tuple", "at": [2, 3]}


def test_a_nested_model_is_stored_as_a_dict(walk):
    state = _started()

    walk.apply(
        state, "1", {"type": "place", "message": {"at": {"x": 1, "y": 2}}}, 0, Sent()
    )

    assert _game_part(state) == {"at": {"x": 1, "y": 2}}


class Jump(LiveMessage):
    type = "jump"
    from_: int = Field(alias="from")
    to: tuple[int, int]

    def apply(self, game, state, player_id, now):
        state["jumped"] = [self.from_, self.to]


@pytest.fixture
def hop(registry):
    class Hop(_Game):
        name = "hop"
        messages = [Jump]

        def bot(self, view, player_id, now):
            return Jump(**{"from": 1, "to": (2, 3)})

    return Hop


def test_a_bot_s_message_is_sent_as_a_page_sends_it(hop):
    class FurtherHop(hop):
        name = "further_hop"

        def bot(self, view, player_id, now):
            # Its parent's message, as a Jump.
            message = super().bot(view, player_id, now)
            return message.model_copy(update={"to": (4, 5)})

    game = FurtherHop()
    message = game.bot(_started_view(), "1", 0)

    assert message == {"type": "jump", "message": {"from": 1, "to": [4, 5]}}
    state = _started()
    game.apply(state, "1", message, 0, Sent())
    assert _game_part(state) == {"jumped": [1, [4, 5]]}


def test_a_bot_can_return_what_a_page_sends(hop):
    sent = {"type": "jump", "message": {"from": 1, "to": [2, 3]}}

    class PlainHop(hop):
        name = "plain_hop"

        def bot(self, view, player_id, now):
            return sent

    assert PlainHop().bot(_started_view(), "1", 0) == sent


class Aim(LiveMessage):
    type = "aim"
    x: int

    def apply(self, game, state, player_id, now):
        pass


class AimHidden(Aim):
    x: int = Field(default=0, exclude=True)


class Stray(Aim):
    type = "stray"


@pytest.mark.parametrize(
    "listed, returned, problem",
    [
        (AimHidden, AimHidden(x=7), "It reads back as AimHidden(x=0)."),
        (Aim, Stray(x=1), "Unknown message type 'stray'."),
    ],
)
def test_a_bot_message_the_game_can_t_read_as_it_is_fails_loudly(
    registry, listed, returned, problem
):
    class Archery(_Game):
        name = "archery"
        messages = [listed]

        def bot(self, view, player_id, now):
            return returned

    with pytest.raises(TypeError) as raised:
        Archery().bot(_started_view(), "1", 0)

    assert str(raised.value) == (
        f"Archery.bot returned {returned!r}, which the game can't read as it "
        f"is. {problem} A bot can also return what a page sends, as a dict."
    )


def test_a_rejection_lists_at_most_five_problems(registry):
    class Many(LiveMessage):
        type = "many"
        numbers: list[int]

        def apply(self, game, state, player_id, now):
            pass

    class Counting(_Game):
        messages = [Many]

    message = {"type": "many", "message": {"numbers": ["a"] * 8}}

    with pytest.raises(Reject) as rejected:
        Counting().apply(_started(), "1", message, 0, Sent())

    assert rejected.value.reason == (
        "Invalid 'many' message: "
        + "; ".join(f"numbers.{i}: Input should be a valid integer" for i in range(5))
        + "; and 3 more."
    )


@pytest.mark.parametrize(
    "fields, reason",
    [
        (
            {"at": {"x": "1", "y": 2, "z": 3}},
            "Invalid 'place' message: at.z: Extra inputs are not permitted; "
            "at.x: Input should be a valid integer.",
        ),
        (
            {"at": {"x": 1, "y": 2}, "heading": float("nan")},
            "Invalid 'place' message: heading: Input should be a finite number.",
        ),
    ],
)
def test_model_fields_and_numbers_are_checked_strictly(walk, fields, reason):
    with pytest.raises(Reject) as rejected:
        walk.apply(_started(), "1", {"type": "place", "message": fields}, 0, Sent())

    assert _problems(rejected.value.reason) == _problems(reason)


def test_realtime_games_lists_every_live_game_and_the_listed_games(registry):
    class Listed(RealtimeGame):
        name = "listed"

    class Played(LiveGame):
        name = "played"

    class AlsoListed(LiveGame):
        name = "also_listed"

    class Unplayed(LiveGame):
        """A base class for games, with no name."""

    class Games(Experiment):
        realtime_games = [Listed, AlsoListed]
        timeline = Timeline(InfoPage("No game barrier.", time_estimate=5))

    class SameGames(Games):
        pass

    assert Games.realtime_games == [Listed, AlsoListed, Played]
    assert SameGames.realtime_games == [Listed, AlsoListed, Played]


def _import_games(tmp_path, name, directory):
    games = tmp_path / directory / "games.py"
    games.parent.mkdir(exist_ok=True)
    games.write_text(
        "from psynet.live_game import LiveGame\n"
        "class Imported(LiveGame):\n"
        "    name = 'imported'\n"
    )
    spec = importlib.util.spec_from_file_location(name, games)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module


def test_a_copy_imported_under_the_same_name_is_the_same_game(registry, tmp_path):
    _import_games(tmp_path, "games", "original")
    copy = _import_games(tmp_path, "games", "copy")

    assert registry == {"imported": copy.Imported}


def test_a_file_imported_under_two_names_is_refused(registry, tmp_path):
    _import_games(tmp_path, "games", "original")

    with pytest.raises(ValueError, match="one file imported under two names"):
        _import_games(tmp_path, "experiment_games", "original")


def test_a_game_defined_after_the_experiment_class_is_listed(registry):
    class Early(Experiment):
        timeline = Timeline(InfoPage("No game barrier.", time_estimate=5))

    class Late(LiveGame):
        name = "late"

    assert Early.realtime_games == [Late]
    assert object.__new__(Early).realtime_games == [Late]


def test_two_play_live_games_with_one_id_are_refused_when_the_experiment_loads(
    pair,
):
    class Twice(Experiment):
        test_mode = "parallel"
        test_n_bots = 2
        timeline = Timeline(
            _play("practice"),
            InfoPage("Now the real game.", time_estimate=5),
            _play("practice"),
        )

    with pytest.raises(
        RuntimeError, match="more than one PlayLiveGame with the id 'practice'"
    ):
        Twice.check_live_games()


def test_live_games_need_their_bots_to_play_together(pair):
    class Serial(Experiment):
        test_n_bots = 2
        timeline = Timeline(_play("together"))

    class Parallel(Serial):
        test_mode = "parallel"

    class Driven(Serial):
        def test_serial_run_bots(self, bots):
            pass

    with pytest.raises(RuntimeError, match='Set test_mode = "parallel"'):
        Serial.check_live_games()
    Parallel.check_live_games()
    Driven.check_live_games()


def test_a_subclass_with_its_parent_s_name_is_refused(registry):
    class Parent(LiveGame):
        name = "shared"

    with pytest.raises(ValueError, match="Parent and Child both use the name"):

        class Child(Parent):
            pass

    class Abstract(Parent):
        name = None

    assert Abstract.channel is None


def test_a_game_s_name_is_its_channel(registry):
    class Named(LiveGame):
        name = "named"

    assert (Named.name, Named.channel) == ("named", "named")
    with pytest.raises(TypeError, match="Channelled sets a channel"):

        class Channelled(LiveGame):
            channel = "other"


class NoType(LiveMessage):
    def apply(self, game, state, player_id, now):
        pass


class NoApply(LiveMessage):
    type = "no_apply"


class AlsoMove(Move):
    pass


def test_an_annotated_type_is_refused():
    with pytest.warns(UserWarning):

        class Annotated(LiveMessage):
            type: str = "annotated"

            def apply(self, game, state, player_id, now):
                pass

    with pytest.raises(TypeError, match="Annotated.type has an annotation"):

        class Game(LiveGame):
            messages = [Annotated]


def test_a_game_class_must_be_a_live_game_with_a_name_and_a_bot(
    registry,
):
    class Plain(RealtimeGame):
        channel = "plain"

    class Unnamed(LiveGame):
        def bot(self, view, player_id, now):
            return None

    class Botless(LiveGame):
        name = "botless"

    with pytest.raises(TypeError, match="game_class must be a LiveGame subclass"):
        _play("plain", game_class=Plain)
    with pytest.raises(TypeError, match="game_class is Unnamed, which has no name"):
        _play("unnamed", game_class=Unnamed)
    with pytest.raises(TypeError, match="game_class is Botless, which has no bot"):
        _play("botless", game_class=Botless)

    with pytest.raises(
        TypeError, match="NoBotTrial.live_game_class is Botless, which has no bot"
    ):

        class NoBotTrial(Trial):
            live_game_class = Botless


@pytest.mark.parametrize(
    "listed, error",
    [
        ([dict], "lists <class 'dict'>, which isn't a LiveMessage subclass"),
        ([NoType], "NoType.type must be a non-empty string"),
        ([NoApply], "NoApply must define apply"),
        ([Move, AlsoMove], "Move and AlsoMove both have the type 'move'"),
        (
            [PlayerReady],
            "lists PlayerReady, with the type 'psynet_ready', which is PsyNet's",
        ),
        (
            [PlayerReady, Move],
            "lists PlayerReady, with the type 'psynet_ready', which is PsyNet's",
        ),
    ],
)
def test_a_game_s_message_types_are_checked_when_it_is_defined(registry, listed, error):
    with pytest.raises((TypeError, ValueError), match=error):

        class Game(LiveGame):
            messages = listed


class Colour(enum.Enum):
    RED = "red"


class Thing:
    pass


@pytest.mark.parametrize(
    "value, converted",
    [
        ((1, 2), [1, 2]),
        ({3}, [3]),
        (Colour.RED, "red"),
        (datetime.datetime(2026, 11, 2, 9, 30), "2026-11-02T09:30:00"),
        (datetime.timedelta(seconds=90), "PT1M30S"),
        (Point(x=1, y=2), {"x": 1, "y": 2}),
        ({"1": (2, 3)}, {"1": [2, 3]}),
    ],
)
def test_the_state_is_converted_to_json_after_each_method_that_changes_it(
    registry, value, converted
):
    class Store(_Game):
        # A game for one, as the test plays it.
        away_timeout = None

        def initial_state(self, players):
            return {"value": value}

        def tick(self, state, now):
            state["value"] = value

        def on_join(self, state, player_id, now):
            state["value"] = value

        def on_leave(self, state, player_id, now):
            state["value"] = value

        def on_start(self, state, now):
            state["value"] = value

    game = Store()
    assert _game_part(game.initial_state(["1"])) == {"value": converted}
    for name, args in [
        ("tick", (0,)),
        ("on_join", ("1", 0)),
        ("on_leave", ("1", 0)),
        ("on_start", (0,)),
    ]:
        state = _started()
        getattr(game, name)(state, *args)
        assert _game_part(state) == {"value": converted}, name


def test_a_state_with_a_key_that_isnt_a_string_is_refused(registry):
    class Numbered(_Game):
        def initial_state(self, players):
            return {"scores": {player: 0 for player in players}}

    # It would read back as "0" after a save, and state["scores"][0] would fail.
    with pytest.raises(ValueError, match="the key 0, of type int.*read back as '0'"):
        Numbered().initial_state(["3"])


def test_an_overridden_apply_is_converted(registry):
    class Overridden(_Game):
        messages = [Move]

        def initial_state(self, players):
            return {"moves": []}

        def apply(self, state, player_id, message, now, sent):
            state["moves"].append(self.parse_message(message).to)

    class ViaSuper(Overridden):
        def apply(self, state, player_id, message, now, sent):
            super().apply(state, player_id, message, now, sent)
            state["moves"].append(Colour.RED)

    state = _started(moves=[])
    message = {"type": "move", "message": {"to": [2, 3]}}

    ViaSuper().apply(state, "1", message, 0, Sent())

    assert _game_part(state) == {"moves": [[2, 3], "red"]}


def test_a_method_from_a_mixin_is_converted(registry):
    class Timer:
        def tick(self, state, now):
            state["at"] = (now,)

    class Timed(Timer, LiveGame):
        # A game for one, as the test plays it.
        away_timeout = None

        def initial_state(self, players):
            return {}

        def view(self, state, player_id):
            return state

    state = _started()

    Timed().tick(state, 1)

    assert _game_part(state) == {"at": [1]}


def test_a_method_that_calls_another_keeps_its_references_until_it_returns(
    registry,
):
    class Nested(_Game):
        def initial_state(self, players):
            return {"joins": []}

        def tick(self, state, now):
            state["ticked"] = (now,)

        def on_join(self, state, player, now):
            joins = state["joins"]
            self.tick(state, now)
            joins.append((player, now))

    state = _started(joins=[])

    Nested().on_join(state, "1", 2)

    assert _game_part(state) == {"joins": [[0, 2]], "ticked": [2]}


def test_initial_state_keeps_its_references_while_it_calls_a_state_method(
    registry,
):
    class Joining(_Game):
        def initial_state(self, players):
            state = {"scores": []}
            scores = state["scores"]
            for player in players:
                self.on_join(state, player, None)
                scores.append((0,))
            return state

        def on_join(self, state, player, now):
            state.setdefault("joined", []).append((player,))

    assert _game_part(Joining().initial_state(["1", "2"])) == {
        "scores": [[0], [0]],
        "joined": [[0], [1]],
    }


def test_a_game_that_inherits_apply_keeps_the_order_of_its_bases(registry):
    class Plain(LiveGame):
        messages = [Move]

        def initial_state(self, players):
            return {}

        def view(self, state, player_id):
            return state

    class Logged(LiveGame):
        messages = [Move]

        def apply(self, state, player_id, message, now, sent):
            state["logged"] = (True,)
            super().apply(state, player_id, message, now, sent)

    class Both(Plain, Logged):
        pass

    state = _started()

    Both().apply(state, "1", {"type": "move", "message": {"to": [2, 3]}}, 0, Sent())

    assert _game_part(state) == {"logged": [True], "held": "tuple", "at": [2, 3]}


def test_the_state_is_converted_after_a_rejected_message(registry):
    class Ticking(_Game):
        # A game for one, as the test plays it.
        away_timeout = None
        messages = [Move]

        def tick(self, state, now):
            state["ticked"] = (now,)

    game = Ticking()
    state = _started()
    with pytest.raises(Reject):
        game.apply(state, "1", {"type": "jump", "message": {}}, 0, Sent())

    game.tick(state, 1)

    assert _game_part(state) == {"ticked": [1]}


class Paint(LiveMessage):
    type = "paint"
    colour: Colour
    when: datetime.datetime

    def apply(self, game, state, player_id, now):
        game.queue_effect("painted", {"colour": self.colour, "when": self.when})


def test_an_effect_s_payload_is_converted_to_json(registry):
    class Painting(_Game):
        messages = [Paint]

    message = {
        "type": "paint",
        "message": {"colour": "red", "when": "2026-11-03T09:30:00"},
    }
    effects = []
    token = queued_effects.set(effects)
    try:
        Painting().apply(_started(), "1", message, 0, Sent())
        with pytest.raises(ValueError, match="'kept' effect's payload holds a value"):
            Painting().queue_effect("kept", {"thing": Thing()})
    finally:
        queued_effects.reset(token)

    assert effects == [("painted", {"colour": "red", "when": "2026-11-03T09:30:00"})]


def test_a_game_can_turn_the_conversion_off(registry):
    class Converted(_Game):
        # A game for one, as the test plays it.
        away_timeout = None
        messages = [Move]

        def initial_state(self, players):
            return {"start": (0, 0)}

        def tick(self, state, now):
            state["ticked"] = (1, 1)

    class Unconverted(Converted):
        convert_state_to_json = False

    game = Unconverted()
    state = game.initial_state(["1"])
    start_game(game, state)
    game.tick(state, 0)
    game.apply(state, "1", {"type": "move", "message": {"to": [2, 3]}}, 0, Sent())

    assert _game_part(state) == {
        "start": (0, 0),
        "ticked": (1, 1),
        "held": "tuple",
        "at": (2, 3),
    }


def test_a_state_that_can_t_be_converted_fails_loudly(registry):
    class Keep(_Game):
        # A game for one, as the test plays it.
        away_timeout = None

        def initial_state(self, players):
            return {"thing": Thing()}

        def tick(self, state, now):
            state["thing"] = Thing()

        def on_join(self, state, player_id, now):
            state["loop"] = loop = []
            loop.append(loop)

        def on_leave(self, state, player_id, now):
            state["keys"] = {frozenset(): 1}

    with pytest.raises(ValueError, match="After Keep.initial_state, the state holds"):
        Keep().initial_state(["1"])
    with pytest.raises(ValueError, match="After Keep.tick, .* unknown type"):
        Keep().tick(_started(), 0)
    with pytest.raises(ValueError, match="After Keep.on_join, .* Circular"):
        Keep().on_join({}, "1", 0)
    with pytest.raises(ValueError, match="After Keep.on_leave, .*frozenset"):
        Keep().on_leave(_started(), "1", 0)


class Holds(LiveMessage):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    type = "holds"
    thing: Thing

    def apply(self, game, state, player_id, now):
        pass


def test_a_field_pydantic_can_t_read_from_json_is_refused(registry):
    with pytest.raises(TypeError, match="Holds has a field of a type Pydantic can't"):

        class Game(LiveGame):
            messages = [Holds]


class Tap(LiveMessage):
    type = "tap"

    def apply(self, game, state, player, now):
        state["taps"].append([player, now])


TAP = {"type": "tap", "message": {}}


@pytest.fixture
def relay(registry):
    class Relay(LiveGame):
        # A game for one, as the test plays it.
        away_timeout = None
        min_players = 1
        name = "relay"
        messages = [Tap]
        ready_timeout = 10

        def initial_state(self, players):
            return {"taps": [], "ticks": []}

        def view(self, state, player):
            return {"taps": len(state["taps"])}

        def tick(self, state, now):
            state["ticks"].append(now)

        def next_deadline(self, state):
            return 99

        def on_start(self, state):
            state["deadline"] = 5

        def bot(self, view, player, now):
            return None if view["taps"] else Tap()

    return Relay()


def test_messages_are_rejected_until_every_player_is_ready(relay):
    state = relay.initial_state(["1", "2"])

    with pytest.raises(Reject) as rejected:
        relay.apply(state, "1", TAP, 1, Sent())
    for participant, now in [("1", 2), ("1", 3), ("2", 4)]:
        relay.apply(state, participant, READY, now, Sent())
    relay.apply(state, "1", TAP, 5, Sent())

    assert rejected.value.reason == NOT_STARTED_MESSAGE
    assert state == {
        # Participant 1 is player 0, and the tap came 1 second into the game.
        "taps": [[0, 1]],
        "ticks": [],
        "deadline": 5,
        "psynet": _psynet(
            participant_ids=[1, 2],
            ready=[0, 1],
            started_at=4,
            ends_at=604,
            last_event=5,
        ),
    }


def test_a_page_opening_before_the_start_and_a_repeat_ready_change_nothing(relay):
    # So that a game without ticks doesn't send the same views again.
    state = relay.initial_state(["1"])
    before = json.loads(json.dumps(state))
    relay.on_join(state, "1", 1)
    assert state == before

    relay.apply(state, "1", READY, 2, Sent())
    started = json.loads(json.dumps(state))
    relay.apply(state, "1", READY, 3, Sent())
    assert state == started


def test_an_overridden_apply_gets_only_the_game_s_messages_after_the_start(relay):
    class Counted(type(relay)):
        name = "counted"

        def apply(self, state, player, message, now, sent):
            state["applied"] = state.get("applied", 0) + 1
            super().apply(state, player, message, now, sent)

    game = Counted()
    state = game.initial_state(["1"])

    with pytest.raises(Reject, match=NOT_STARTED_MESSAGE):
        game.apply(state, "1", TAP, 1, Sent())
    game.apply(state, "1", READY, 2, Sent())
    game.apply(state, "1", TAP, 3, Sent())

    assert (state["applied"], state["taps"]) == (1, [[0, 1]])


def test_the_game_starts_at_the_ready_timeout_without_everyone(relay):
    state = relay.initial_state(["1", "2"])
    relay.apply(state, "1", READY, 1, Sent())

    assert relay.next_deadline(state) == 10
    relay.tick(state, 9.9)
    assert (state["psynet"]["started_at"], state["ticks"]) == (None, [])

    relay.tick(state, 10)
    assert state["psynet"] == _psynet(
        participant_ids=[1, 2],
        ready=[0],
        # Away until their page opens.
        away=[1],
        away_since=[None, 10],
        started_at=10,
        ends_at=610,
        last_tick=10,
        last_event=10,
    )
    # The game's clock starts at 0 when the game starts, and a game without
    # ticks doesn't tick before its first deadline.
    assert (state["ticks"], state["deadline"]) == ([], 5)
    # The game's deadline, 99 seconds into the game, on Dallinger's clock.
    assert relay.next_deadline(state) == 109
    relay.apply(state, "2", READY, 11, Sent())
    relay.apply(state, "2", TAP, 12, Sent())
    assert state["psynet"]["started_at"] == 10
    assert state["psynet"]["away"] == []
    assert state["taps"] == [[1, 2]]


def advance(self, state, now):
    state["ticks"].append(now)


class Clock(RealtimeGame):
    def tick(self, state, now):
        state["ticks"].append(now)

    def next_deadline(self, state):
        return 99

    def on_leave(self, state, player, now):
        state["left"] = [player, now]


def test_the_ready_step_covers_renamed_methods_and_later_bases(relay):
    class Renamed(type(relay)):
        name = "renamed"
        tick = advance

    class Later(LiveGame, Clock):
        away_timeout = None
        name = "later"

        def initial_state(self, players):
            return {"ticks": []}

        def view(self, state, player):
            return {}

    for game in [Renamed(), Later()]:
        state = game.initial_state(["1"])
        game.tick(state, 1)
        game.apply(state, "1", READY, 2, Sent())
        game.tick(state, 3)

        assert state["ticks"] == [1], type(game).__name__
        assert game.next_deadline(state) == 101
    game.on_leave(state, "1", 4)
    assert state["left"] == [0, 2]


def test_a_game_can_build_on_another_game_s_state(relay):
    class Extended(type(relay)):
        name = "extended"

        def initial_state(self, players):
            return {**super().initial_state(players), "deadline": None}

    state = Extended().initial_state(["1"])

    assert state == {
        "taps": [],
        "ticks": [],
        "deadline": None,
        "psynet": _psynet(),
    }


def test_each_view_shows_who_is_ready_and_which_player_it_is_for(relay):
    state = relay.initial_state(["1", "2"])
    relay.apply(state, "2", READY, 1, Sent())

    # Without the participant ids, so a page can't tell who it plays with.
    entry = _psynet(participant_ids=[1, 2], ready=[1])
    for key in _NOT_IN_VIEWS:
        del entry[key]
    assert relay.view(state, "1") == {"taps": 0, "psynet": {**entry, "you": 0}}
    assert relay.view(state, "2")["psynet"]["you"] == 1


def test_a_game_calling_its_own_view_passes_the_player_s_number():
    class Scores(LiveGame):
        name = "scores"

        def initial_state(self, players):
            return {"scores": [10, 20], "seen": []}

        def view(self, state, player):
            return {"mine": state["scores"][player]}

        def tick(self, state, now):
            state["seen"] = [self.view(state, player)["mine"] for player in (0, 1)]

        def outcome(self, state, reason):
            return [self.view(state, player)["mine"] for player in (0, 1)]

        def bot(self, view, player, now):
            return None

    game = LocalGame(Scores, players=2)
    game.tick(1)

    assert game.state["seen"] == [10, 20]
    assert game.outcome() == [10, 20]


def test_time_play_takes_a_turn_per_tick_or_at_each_deadline(registry):
    class Ticking(_Game):
        name = "time_play_ticking"
        tick_rate = 4

        def initial_state(self, players):
            return {"ticks": 0}

        def tick(self, state, now):
            state["ticks"] += 1

        def bot(self, view, player, now):
            return None

    bots_saw = []

    class Catches(Ticking):
        name = "time_play_catches"
        tick_rate = None

        def next_deadline(self, state):
            return 2.5 * (state["ticks"] + 1)

        def is_over(self, state):
            return state["ticks"] == 3

        def bot(self, view, player, now):
            bots_saw.append(view["ticks"])

    ticking = LocalGame(Ticking, players=2).time_play(10)
    game = LocalGame(Catches, players=2)
    catches = game.time_play(10)

    assert (ticking.turns, ticking.seconds) == (40, 10)
    assert ticking.games_per_runner > 0
    # A turn a second, and one at each deadline, until the game is over.
    assert game.state["ticks"] == 3
    assert (catches.turns, catches.seconds) == (9, 7.5)
    assert "9 turns in 7.5 s of play" in str(catches)
    # No bot plays once the game is over.
    assert max(bots_saw) == 2

    class Stuck(Catches):
        name = "time_play_stuck"

        def next_deadline(self, state):
            return 1.0

    stuck = LocalGame(Stuck, players=2)
    assert stuck.time_play(5).turns == 5
    assert stuck.state["ticks"] == 1


def test_a_game_with_an_away_timeout_ends_once_too_few_players_are_left():
    class Commons(_Game):
        name = "commons"
        min_players = 2
        away_timeout = 30

        def view(self, state, player):
            return {}

        def bot(self, view, player, now):
            return None

    game = LocalGame(Commons, players=3)
    # Player 0 is gone at 40, which leaves enough players.
    game.leave(0, now=10)
    # Player 1 comes back in time, as after a reload, then leaves for good.
    game.leave(1, now=20)
    game.join(1, now=45)
    game.leave(1, now=50)
    # Dallinger ticks the game at its next deadline.
    assert game.game.next_deadline(game.state) == 80

    game.tick(79)
    assert not game.is_over()
    game.tick(80)
    assert game.is_over() and game.end_reason() == PLAYERS_LEFT


@pytest.mark.parametrize("limit", [None, 30])
def test_a_no_show_counts_with_the_leavers_towards_min_players(limit):
    class Trio(_Game):
        name = "trio_with_no_show"
        away_timeout = limit

    game = LocalGame(Trio, players=3, start=False)
    for player in [0, 1]:
        game.send(player, READY)
    game.tick(Trio.ready_timeout)
    # Two players are enough, until a second one leaves.
    game.leave(1, now=5)
    game.tick(35)

    assert game.state["psynet"]["away"] == [2, 1]
    if limit is None:
        assert not game.is_over()
        assert game.game.absences(game.state) == [None, None, "no_show"]
    else:
        assert game.is_over() and game.end_reason() == PLAYERS_LEFT
        assert game.game.absences(game.state) == [None, "left_game", "no_show"]


def test_by_default_a_game_for_two_ends_a_minute_after_one_player_leaves():
    class Pair(LiveGame):
        name = "pair_by_default"

        def initial_state(self, players):
            return {"left_alone": False}

        def view(self, state, player):
            return {}

        def bot(self, view, player, now):
            return None

    assert Pair.away_timeout == 60
    game = LocalGame(Pair, players=2)
    game.leave(1, now=5)
    game.tick(64)
    assert not game.is_over()
    game.tick(65)
    assert game.is_over() and game.end_reason() == PLAYERS_LEFT
    # And the outcome is the final state, without PsyNet's entry.
    assert game.outcome() == {"left_alone": False}


def test_a_local_game_gives_the_game_s_reasons_or_the_defaults_and_refuses_an_empty_one():
    class Over(_Game):
        name = "over_with_reasons"

        def is_over(self, state):
            return True

        def end_reason(self, state):
            return state.get("reason", "")

        def is_done(self, state, player):
            return True

        def done_reason(self, state, player):
            return f"player {player}" if state.get("reason") else None

    game = LocalGame(Over, players=2)
    with pytest.raises(TypeError, match="Over.end_reason returned '', not a"):
        game.end_reason()
    with pytest.raises(TypeError, match="Over.done_reason returned None"):
        game.done_reason(1)
    game.state["reason"] = "own"
    assert (game.end_reason(), game.done_reason(1)) == ("own", "player 1")

    class OverWithoutReasons(_Game):
        name = "over_without_reasons"

        def is_over(self, state):
            return True

        def is_done(self, state, player):
            return self.done_reason(state, player=player) == "done"

    game = LocalGame(OverWithoutReasons, players=2)
    assert game.is_done(1)
    assert (game.end_reason(), game.done_reason(1)) == ("finished", "done")


def test_psynet_turns_off_a_game_s_join_timeout(registry):
    class Quick(LiveGame):
        ready_timeout = 20

    # The ready step ends a game that nobody opened.
    assert Quick.join_timeout is None
    with pytest.raises(TypeError, match="Set its ready_timeout instead"):

        class Slow(LiveGame):
            join_timeout = 90


def test_live_game_handles_every_hook_of_dallingers_game():
    # A new hook that gets a participant id or a session time needs
    # converting to a player number and the game's time before LiveGame
    # passes it on. Add it here once LiveGame handles it.
    hooks = {
        name
        for name, value in vars(RealtimeGame).items()
        if callable(value) and not name.startswith("_")
    }
    assert hooks == {
        "initial_state",
        "apply",
        "tick",
        "next_deadline",
        "view",
        "is_over",
        "end_reason",
        "outcome",
        "on_join",
        "on_leave",
        "on_add",
        "is_done",
        "done_reason",
        "save_message",
        "bot",
        "queue_effect",
        "handle_effect",
        "handle_ending",
        "handle_player_ending",
    }


def test_each_view_lists_the_players_who_have_left(relay):
    state = relay.initial_state(["1", "2", "3"])
    relay.on_join(state, "1", 0)
    relay.on_join(state, "2", 0)

    relay.on_leave(state, "2", 1)
    # Player 2, participant 3, hasn't joined yet, which isn't leaving.
    assert relay.view(state, "1")["psynet"]["away"] == [1]
    relay.on_join(state, "2", 2)
    assert relay.view(state, "1")["psynet"]["away"] == []


def test_a_player_who_leaves_before_the_start_is_not_ready(relay):
    state = relay.initial_state(["1", "2"])

    relay.apply(state, "1", READY, 1, Sent())
    relay.on_leave(state, "1", 2)
    relay.apply(state, "2", READY, 3, Sent())
    assert state["psynet"]["started_at"] is None
    relay.apply(state, "1", READY, 4, Sent())
    relay.on_leave(state, "1", 5)

    assert state["psynet"] == _psynet(
        participant_ids=[1, 2],
        ready=[1, 0],
        away=[0],
        away_since=[2, None],
        started_at=4,
        ends_at=604,
        last_event=5,
    )


def test_join_and_leave_get_no_time_before_the_game_starts(relay):
    class Logged(type(relay)):
        name = "logged"

        def on_join(self, state, player, now):
            state["ticks"].append(["join", player, now])

        def on_leave(self, state, player, now):
            state["ticks"].append(["leave", player, now])

    game = Logged()
    state = game.initial_state(["1"])
    game.on_join(state, "1", 1)
    game.apply(state, "1", READY, 2, Sent())
    game.on_leave(state, "1", 5)

    assert state["ticks"] == [["join", 0, None], ["leave", 0, 3]]


def test_a_game_method_that_calls_another_gets_the_ready_step(relay):
    class Eager(type(relay)):
        name = "eager"

        def on_join(self, state, player, now):
            self.tick(state, now)

    game = Eager()
    state = game.initial_state(["1"])

    game.on_join(state, "1", 1)

    assert state["ticks"] == []


CLOCK = 1.8e9


def _session_entry(kind, time, player_id, payload=None):
    """A session entry, as the web process adds it, for run_pass."""
    entry = {"type": kind, "time": time, "participant": player_id, "scope": "page"}
    if kind == "message":
        entry.update(data=json.dumps(payload), received=CLOCK + time)
    else:
        entry["socket"] = f"{player_id}/page"
    return entry


def test_a_deadline_due_by_the_ready_timeout_runs_when_the_game_starts(relay):
    class Overdue(type(relay)):
        name = "overdue"

        def next_deadline(self, state):
            return 0

        def is_over(self, state):
            return bool(state["ticks"])

    game = Overdue()
    entries = [
        _session_entry("join", 0, "1"),
        _session_entry("message", 1, "1", READY),
    ]

    waiting = run_pass(game, new_session(game, ["1", "2"]), entries, 2, CLOCK)
    ended = run_pass(game, waiting.saved, [], 10, CLOCK)

    assert waiting.next_due == 10
    assert ended.ended["reason"] == "finished"
    assert json.loads(ended.saved)["state"]["ticks"] == [0]


@pytest.mark.parametrize("rate", [0, 4])
@pytest.mark.parametrize("opened", [["1"], []])
def test_a_game_too_few_players_are_ready_for_ends_at_the_ready_timeout(
    relay, rate, opened
):
    class Pair(type(relay)):
        name = "pair_too_few_ready"
        min_players = 2
        away_timeout = 30
        tick_rate = rate

    game = Pair()
    entries = [
        entry
        for player in opened
        for entry in [
            _session_entry("join", 0, player),
            _session_entry("message", 1, player, READY),
        ]
    ]
    waiting = run_pass(game, new_session(game, ["1", "2"]), entries, 2, CLOCK)
    ended = run_pass(game, waiting.saved, [], Pair.ready_timeout, CLOCK)

    assert waiting.ended is None
    assert ended.ended["reason"] == TOO_FEW_READY
    state = json.loads(ended.saved)["state"]
    # The game never started, so its on_start, which sets a deadline, and its
    # tick didn't run.
    assert "deadline" not in state and state["ticks"] == []
    assert game.absences(state) == [None if opened else "no_show", "no_show"]


# None: player 2's page opens but sends no ready message in time. 10: it sends
# one at the ready_timeout, which counts, since Dallinger handles a message
# before a tick due at the same time.
@pytest.mark.parametrize("ready_at", [None, 10])
def test_only_a_ready_message_by_the_ready_timeout_counts_whatever_the_game_s_ending(
    relay, ready_at
):
    class Pair(type(relay)):
        name = "pair_with_its_own_ending"
        min_players = 2

        def is_over(self, state):
            return False

        def end_reason(self, state):
            return "the_game_s_own"

    game = Pair()
    entries = [
        _session_entry("join", 0, "1"),
        _session_entry("message", 1, "1", READY),
        _session_entry("join", 5, "2"),
    ]
    if ready_at is not None:
        entries.append(_session_entry("message", ready_at, "2", READY))
    result = run_pass(game, new_session(game, ["1", "2"]), entries, 10, CLOCK)

    state = json.loads(result.saved)["state"]
    if ready_at is None:
        assert result.ended["reason"] == TOO_FEW_READY
        assert game.absences(state) == [None, "no_show"]
    else:
        assert result.ended is None
        assert state["psynet"]["started_at"] == 10


def test_bots_are_ready_before_a_first_tick_that_comes_at_the_ready_timeout(relay):
    class Slow(type(relay)):
        name = "slow_ticking_pair"
        min_players = 2
        # Dallinger lets bots play only after a tick, and the first one
        # comes at the ready_timeout of 10.
        tick_rate = 0.1

    game = Slow()
    session = new_session(game, ["1", "2"], bots=["1", "2"])
    result = run_pass(game, session, [], Slow.ready_timeout, CLOCK)

    assert result.ended is None
    assert json.loads(result.saved)["state"]["psynet"]["started_at"] == 0


def test_a_no_show_s_away_deadline_runs_unless_their_ready_message_comes(relay):
    class Trio(type(relay)):
        name = "trio_waiting_for_a_no_show"
        min_players = 2
        away_timeout = 30

        def next_deadline(self, state):
            return None

    game = Trio()
    entries = [
        *(_session_entry("join", 0, player) for player in ["1", "3"]),
        *(_session_entry("message", 1, player, READY) for player in ["1", "3"]),
        # Player 2's page opens just before the start, and sends its ready
        # message just after.
        _session_entry("join", 9, "2"),
    ]
    started = run_pass(game, new_session(game, ["1", "2", "3"]), entries, 10, CLOCK)
    # Once player 3 leaves, the game can't lose player 2 too.
    left = run_pass(game, started.saved, [_session_entry("leave", 10, "3")], 10, CLOCK)
    ready = [_session_entry("message", 11, "2", READY)]
    arrived = run_pass(game, left.saved, ready, 12, CLOCK)
    ended = run_pass(game, left.saved, [], 40, CLOCK)

    assert left.next_due == 40
    entry = json.loads(arrived.saved)["state"]["psynet"]
    assert (entry["away"], entry["away_since"]) == ([2], [None, None, 10])
    assert arrived.next_due == 10 + Trio.timeout
    assert ended.ended["reason"] == PLAYERS_LEFT


def test_a_game_s_state_can_be_passed_by_keyword(relay):
    state = relay.initial_state(["1"])
    start_game(relay, state)

    relay.tick(state=state, now=3)

    assert state["ticks"] == [3]


def test_the_testing_helper_starts_the_game(relay):
    state = relay.initial_state(["1", "2"])

    start_game(relay, state)

    assert state["psynet"]["ready"] == [0, 1]
    assert state["psynet"]["started_at"] == 0
    assert state["deadline"] == 5


def test_a_bot_plays_once_the_testing_helper_has_started_its_game():
    game = _pick_numbers()
    state = game.initial_state(["1", "2"])
    start_game(game, state)

    assert game.bot(game.view(state, "2"), "2", 0) == {
        "type": "pick",
        "message": {"number": 11},
    }


def test_an_on_start_that_ends_the_game_skips_its_tick_and_gives_its_end_reason(
    relay,
):
    class Everyone(type(relay)):
        name = "everyone"

        def on_start(self, state):
            entry = state["psynet"]
            state["everyone"] = len(entry["ready"]) == len(entry["participant_ids"])

        def is_over(self, state):
            return state.get("everyone") is False

        def end_reason(self, state):
            return "not_everyone"

    game = Everyone()
    entries = [
        _session_entry("join", 0, "1"),
        _session_entry("message", 1, "1", READY),
    ]

    waiting = run_pass(game, new_session(game, ["1", "2"]), entries, 2, CLOCK)
    ended = run_pass(game, waiting.saved, [], 10, CLOCK)

    assert ended.ended["reason"] == "not_everyone"
    assert json.loads(ended.saved)["state"]["ticks"] == []


def test_a_game_with_a_duration_ends_when_its_time_is_up(relay):
    class Timed(type(relay)):
        name = "timed"
        duration = 20

    game = Timed()
    entries = [
        _session_entry("join", 0, "1"),
        _session_entry("message", 1, "1", READY),
    ]

    playing = run_pass(game, new_session(game, ["1"]), entries, 2, CLOCK)
    # A tick that runs late sees the end.
    ended = run_pass(game, playing.saved, [], 25, CLOCK)

    assert playing.next_due == 21
    assert ended.ended["reason"] == "finished"
    assert json.loads(ended.saved)["state"]["ticks"] == [20]


def test_a_game_without_a_duration_ends_at_its_timeout(relay):
    class Patient(type(relay)):
        name = "patient"
        timeout = 30

    game = Patient()
    entries = [
        _session_entry("join", 0, "1"),
        _session_entry("message", 1, "1", READY),
    ]

    playing = run_pass(game, new_session(game, ["1"]), entries, 2, CLOCK)
    ended = run_pass(game, playing.saved, [], 40, CLOCK)

    assert playing.next_due == 31
    assert ended.ended["reason"] == TIMEOUT
    # Without an outcome method, the outcome is the final state, without
    # PsyNet's entry.
    assert ended.ended["outcome"] == {"taps": [], "ticks": [30], "deadline": 5}
    assert Patient.max_duration == Patient.ready_timeout + 30 + 30


def test_a_handled_deadline_doesn_t_hide_the_game_s_duration(relay):
    class Turn(type(relay)):
        name = "turn"
        duration = 30

        def next_deadline(self, state):
            # Dallinger lets a game keep returning a deadline it has handled.
            return 5

    game = Turn()
    entries = [
        _session_entry("join", 0, "1"),
        _session_entry("message", 1, "1", READY),
    ]

    playing = run_pass(game, new_session(game, ["1"]), entries, 2, CLOCK)
    ticked = run_pass(game, playing.saved, [], 6, CLOCK)
    ended = run_pass(game, ticked.saved, [], 35, CLOCK)

    assert ticked.next_due == 31
    assert ended.ended["reason"] == "finished"


def test_a_game_that_has_ticked_ends_with_psynet_s_reason_when_a_finished_player_leaves_too_few(
    relay,
):
    class Trio(type(relay)):
        name = "trio_with_ends"
        min_players = 2
        away_timeout = 30
        duration = 60

        def next_deadline(self, state):
            return None

        def is_done(self, state, player):
            return any(tapper == player for tapper, _ in state["taps"])

        def done_reason(self, state, player):
            return f"tapped {player}"

        def end_reason(self, state):
            return "not_psynet_s"

    game = Trio()
    entries = [
        *(_session_entry("join", 0, player) for player in ["1", "2", "3"]),
        *(_session_entry("message", 1, player, READY) for player in ["1", "2"]),
    ]

    # The game starts at its ready_timeout, which Dallinger counts as a tick.
    started = run_pass(game, new_session(game, ["1", "2", "3"]), entries, 10, CLOCK)
    tapped = [_session_entry("message", 15, player, TAP) for player in ["1", "2"]]
    ended = run_pass(game, started.saved, tapped, 16, CLOCK)

    assert json.loads(started.saved)["state"]["psynet"]["started_at"] == 10
    assert ended.players_done["1"]["reason"] == "tapped 0"
    assert ended.ended["reason"] == PLAYERS_LEFT


def test_a_game_with_a_duration_rejects_late_messages(relay):
    class Timed(type(relay)):
        name = "timed"
        duration = 20

    game = Timed()
    state = game.initial_state(["1"])
    game.apply(state, "1", READY, 1, Sent())
    game.apply(state, "1", TAP, 20.9, Sent())

    with pytest.raises(Reject, match="time is up"):
        game.apply(state, "1", TAP, 21, Sent())
    assert state["psynet"]["ends_at"] == 21
    assert state["psynet"]["duration"] == 20
    assert Timed.max_duration == Timed.ready_timeout + 20 + 30


@pytest.mark.parametrize(
    "attributes, error",
    [
        ({"duration": 0}, "Game's duration must be None or a positive number"),
        ({"timeout": "10"}, "Game's timeout must be None or a positive number"),
        ({"away_timeout": 0}, "Game's away_timeout must be None or a positive"),
        ({"max_duration": 120}, "Game sets max_duration, which PsyNet sets"),
        ({"join_timeout": 5}, "Game sets join_timeout, which PsyNet sets"),
        *(
            ({"ready_timeout": value}, "Game's ready_timeout must be a positive")
            for value in [None, 0, -1, "30", float("inf")]
        ),
        *(
            ({"max_players": value}, "max_players must be None or a whole")
            for value in [0, 1, 2.0, True]
        ),
        *(
            ({"min_players": value}, "min_players must be a whole number")
            for value in [0, 1.0, True]
        ),
    ],
)
def test_a_game_s_settings_are_checked_when_it_is_defined(registry, attributes, error):
    with pytest.raises((TypeError, ValueError), match=error):
        type("Game", (LiveGame,), attributes)


def test_a_game_without_a_duration_or_timeout_has_no_max_duration(registry):
    class Endless(LiveGame):
        timeout = None

    class Sub(Endless):
        pass

    assert (Endless.max_duration, Sub.max_duration) == (None, None)


def test_a_bot_is_ready_at_once_and_plays_once_the_game_starts(relay):
    state = relay.initial_state(["1", "2"])

    def bot_message(now):
        return relay.bot(relay.view(state, "1"), "1", now)

    assert bot_message(0) == READY
    with pytest.raises(ValueError, match="The view has no 'psynet' entry"):
        relay.bot({"taps": 0}, "1", 0)
    relay.apply(state, "1", READY, 0, Sent())
    assert bot_message(0) is None
    relay.apply(state, "2", READY, 1, Sent())
    assert bot_message(1) == TAP


@pytest.mark.parametrize(
    "state, view, error",
    [
        ([], {}, "Game.initial_state must return a dict, not list"),
        ({"psynet": 1}, {}, "a 'psynet' entry, which is PsyNet's"),
        ({}, [], "Game.view must return a dict, not list"),
        ({}, {"psynet": 1}, "Game.view returned a 'psynet' entry"),
    ],
)
def test_the_state_and_views_are_dicts_without_psynet_s_entry(
    registry, state, view, error
):
    class Game(LiveGame):
        def initial_state(self, players):
            return state

        def view(self, state, player):
            return view

    with pytest.raises((TypeError, ValueError), match=error):
        game = Game()
        game.view(game.initial_state(["1"]), "1")


def _game_page():
    (page,) = [
        elt
        for elt in get_experiment().timeline.all_elts
        if isinstance(elt, ModularPage) and elt.label == "pick_numbers"
    ]
    return page


def _submit_on_the_game_page(member):
    """Send the game page's response through the response route, with an
    answer of the page's own, and return the route's payload."""
    experiment = get_experiment()
    member.elt_id = _game_page().id
    db.session.commit()
    result = experiment.process_response(
        participant_id=member.id,
        raw_answer="sent by the page",
        blobs={},
        metadata={"time_taken": 1},
        page_uuid=member.page_uuid,
        client_ip_address="127.0.0.1",
    )
    db.session.commit()
    return result.payload


def _accepted_answers(member):
    return [
        answer
        for (answer,) in db.session.query(Response.answer).filter_by(
            participant_id=member.id,
            question="pick_numbers",
            successful_validation=True,
        )
    ]


def _reward(member):
    return (
        db.session.query(Participant.performance_reward)
        .filter_by(id=member.id)
        .scalar()
    )


def test_the_game_page_answers_with_the_outcome_once_the_result_is_saved(pair):
    members, _ = pair
    session_id = _pair_session(pair)
    first, second = (str(member.id) for member in members)

    payload = _submit_on_the_game_page(members[0])

    assert payload == {
        "submission": "rejected",
        "message": "The game isn't over yet. The page will move on once it is.",
        "retry_after": 1,
    }
    # A response the page sends again leaves nothing behind.
    assert (
        db.session.query(Response).filter_by(participant_id=members[0].id).count() == 0
    )
    assert LiveGameRecord(session_id).status == "running"
    assert LiveGameRecord(session_id).outcome is None

    _play_to_the_end(
        session_id,
        [
            (first, 1, READY),
            (second, 1, READY),
            (first, 2, {"type": "pick", "message": {"number": 3}}),
            (second, 2, {"type": "pick", "message": {"number": 5}}),
        ],
    )
    # The worker that wrote the record closed the database session.
    members = [db.session.get(Participant, int(member)) for member in (first, second)]
    # Each Pick's reward effect is handled as the record is written, and the
    # game's reward, the player's pick in hundredths, as its ending is saved,
    # so a player who never submits the page is paid too.
    assert _reward(members[0]) == pytest.approx(0.53)
    assert _reward(members[1]) == pytest.approx(0.55)

    assert _submit_on_the_game_page(members[0])["submission"] == "approved"
    assert _submit_on_the_game_page(members[0])["submission"] == "approved"

    outcome = [3, 5]
    game = LiveGameRecord(session_id)
    assert (game.status, game.end_reason, game.outcome, game.error) == (
        "ended",
        "finished",
        outcome,
        None,
    )
    assert game.participant_ids == sorted(member.id for member in members)
    assert game.record_complete
    assert _accepted_answers(members[0]) == [outcome, outcome]
    assert _reward(members[0]) == pytest.approx(0.53)
    # Later pages read the answer and the result through the participant.
    db.session.refresh(members[0])
    assert members[0].live_games["pick_numbers"].id == game.id
    assert members[0].live_games["pick_numbers"].end_reason == FINISHED
    assert members[0].live_games["pick_numbers"].answer == outcome
    assert members[0].live_game_history["pick_numbers"][-1].answer == outcome
    # Each player's answer, in player order, including the one whose page
    # saved none.
    assert game.answers == [outcome, outcome]
    players = [game.participant_ids.index(member.id) for member in members]
    assert members[0].live_games["pick_numbers"].player == players[0]
    # A record that isn't one participant's has no single answer.
    with pytest.raises(AttributeError, match="has no single answer"):
        game.answer
    with pytest.raises(AttributeError, match="no single left_early") as error:
        game.left_early
    assert "game.answers" not in str(error.value)
    # A trial's game is its participant's.
    group_round = SimpleNamespace(live_game_id=session_id)
    trial = SimpleNamespace(group_round=group_round, participant=members[0])
    assert Trial.live_game.fget(trial).answer == outcome
    assert Trial.live_game.fget(SimpleNamespace(group_round=None)) is None


def test_a_step_without_a_game_has_a_record_that_says_so(pair, monkeypatch):
    members, game_barrier = pair
    monkeypatch.setattr(type(_pick_numbers()), "min_players", 3)
    for member in members:
        _arrive(game_barrier, member)

    game = members[0].live_games[game_barrier.id]
    assert game.id is None and game.status is LiveGameStatus.NOT_STARTED
    assert (game.answer, game.outcome, game.end_reason, game.player) == (None,) * 4
    assert (game.left_early, game.done_reason) == (False, None)
    assert (game.messages, game.moments, game.participant_ids) == ([], [], [])
    assert not game.record_complete
    assert members[0].live_game_history[game_barrier.id] == []


@pytest.mark.parametrize("status", ["running", "ended", "failed"])
def test_a_record_gives_its_session_status_as_a_live_game_status(pair, status):
    row = db.session.get(RealtimeSession, _pair_session(pair))
    row.status = status
    assert LiveGameRecord(row.id).status is LiveGameStatus(status)


def test_the_game_page_fails_once_its_game_can_no_longer_end(pair, monkeypatch):
    members, _ = pair
    session_id = _pair_session(pair)
    control = _game_page().control
    row = db.session.get(RealtimeSession, session_id)
    max_duration = _pick_numbers().max_duration

    def refusal_after(seconds):
        row.start_time = timenow() - datetime.timedelta(seconds=seconds)
        db.session.commit()
        return control.check_ready_for_response(get_experiment(), members[0])

    # Its ready timeout, its timeout and a margin, and a minute past those
    # for saving the result.
    assert max_duration == 60 + 60 + 30
    assert refusal_after(max_duration + 55).retry_after == 1
    with pytest.raises(
        RuntimeError,
        match=f"Live game {session_id} is still running after 21\\d seconds, "
        "though it should have ended by 150",
    ):
        refusal_after(max_duration + 65)

    # A game without a max_duration can run as long as it likes.
    monkeypatch.setattr(type(_pick_numbers()), "max_duration", None)
    assert refusal_after(max_duration + 65).retry_after == 1


@pytest.mark.parametrize(
    "end_reason, outcome, record_complete",
    [
        (FAILED, [None, None], True),
        # The game's outcome raised an error too.
        (FAILED, None, True),
        (None, None, False),
    ],
)
def test_a_failed_game_fails_its_players_as_any_error_does(
    pair, monkeypatch, end_reason, outcome, record_complete
):
    from psynet.error import ErrorRecord

    members, _ = pair
    session_id = _pair_session(pair)
    # How Dallinger saves a session that failed in the game's code, or one
    # whose record couldn't be written.
    db.session.query(RealtimeSession).filter_by(id=session_id).update(
        {
            "status": "failed",
            "end_reason": end_reason,
            "outcome": outcome,
            "error": "Traceback (most recent call last): ...",
        }
    )
    result = LiveGameRecord(session_id)
    assert result.record_complete is record_complete
    assert result.status is LiveGameStatus.FAILED

    notified = []
    monkeypatch.setattr(
        Experiment, "log_to_notifier", lambda *args, **kwargs: notified.append(args)
    )
    experiment = get_experiment()
    members[0].elt_id = _game_page().id
    db.session.commit()
    response = experiment.process_response(
        participant_id=members[0].id,
        raw_answer="sent by the page",
        blobs={},
        metadata={"time_taken": 1},
        page_uuid=members[0].page_uuid,
        client_ip_address="127.0.0.1",
    )
    db.session.commit()

    # Handled as any error in the experiment: recorded, with the game's own
    # error, notified, and the participant failed into error recovery.
    assert response.flask_response.status_code == 500
    participant = db.session.get(Participant, members[0].id)
    assert participant.failed
    (record,) = db.session.query(ErrorRecord).filter_by(participant_id=participant.id)
    assert record.kind == "LiveGameFailed"
    assert "(pick_numbers) failed" in record.message
    assert "Traceback (most recent call last): ..." in record.message
    assert notified
    assert _accepted_answers(participant) == []


def test_a_player_whose_own_game_ended_moves_on_though_the_game_failed(pair):
    members, _ = pair
    session_id = _pair_session(pair)
    early, other = members
    db.session.add(
        RealtimeEvent(
            session_id=session_id,
            sequence=1,
            event_type="player_end",
            participant_id=early.id,
            reason="done",
            outcome=[3, None],
        )
    )
    # A game that failed although its outcome could still be worked out.
    db.session.query(RealtimeSession).filter_by(id=session_id).update(
        {"status": "failed", "end_reason": "failed", "outcome": [3, 5], "error": "..."}
    )
    game = LiveGameRecord(session_id)

    # The other player's game ended only with the failure, so they have none.
    assert game.answers == [
        [3, None] if pid == early.id else None for pid in game.participant_ids
    ]
    assert LiveGameRecord(session_id, other).answer is None
    assert _submit_on_the_game_page(early)["submission"] == "approved"
    assert _accepted_answers(early) == [[3, None]]
    assert early.live_games["pick_numbers"].answer == [3, None]


def test_a_participant_without_a_seat_has_no_answer(pair):
    members, _ = pair
    session_id = _pair_session(pair)
    outsider, player = members
    # A game that ended before it could add the outsider.
    db.session.query(RealtimeSession).filter_by(id=session_id).update(
        {
            "status": "ended",
            "end_reason": "finished",
            "outcome": [5],
            "members": [str(player.id)],
        }
    )

    assert LiveGameRecord(session_id, outsider).answer is None
    assert _submit_on_the_game_page(outsider)["submission"] == "approved"
    assert _accepted_answers(outsider) == [None]
    assert LiveGameRecord(session_id).answers == [[5]]


@pytest.mark.parametrize(
    "status, outcome, paid",
    [
        ("failed", [None, None], True),
        # The game's outcome raised an error too.
        ("failed", None, False),
        # A game that doesn't define outcome ends with None.
        ("ended", None, True),
    ],
)
def test_the_ending_pays_each_player_s_reward_if_there_is_an_outcome(
    pair, monkeypatch, status, outcome, paid
):
    members, _ = pair
    session_id = _pair_session(pair)
    row = db.session.get(RealtimeSession, session_id)
    row.status, row.end_reason, row.outcome = status, "failed", outcome
    rewards = []
    game_class = _played_pick_numbers()
    # A game that computes rewards with NumPy returns a NumPy number.
    monkeypatch.setattr(
        game_class,
        "performance_reward",
        lambda self, *args: rewards.append(args) or numpy.float64(0.25),
    )

    game_class().handle_ending(row)

    # Each player's number, in the order PsyNet pays them.
    players = [
        [int(member) for member in row.members].index(participant.id)
        for participant in sorted(members, key=lambda member: member.id)
    ]
    assert rewards == (
        [(outcome, "failed", player) for player in players] if paid else []
    )
    assert [_reward(member) for member in members] == [0.25 if paid else 0] * 2


def test_an_ending_handler_that_calls_super_pays_each_player_once(pair):
    members, _ = pair
    session_id = _pair_session(pair)
    row = db.session.get(RealtimeSession, session_id)
    row.status, row.end_reason, row.outcome = "ended", "finished", [1, 1]
    db.session.add(
        RealtimeEvent(
            session_id=session_id,
            sequence=1,
            event_type="effect",
            name="psynet_game_started",
            session_time=4.0,
        )
    )
    players_ended, games_ended = [], []

    class PaysOnce(_played_pick_numbers()):
        name = "pays_once"

        def performance_reward(self, outcome, reason, player):
            return 0.25

        def handle_ending(self, game):
            games_ended.append(game)
            return super().handle_ending(game=game)

        def handle_player_ending(self, game, player, ending):
            players_ended.append((game, player, ending))
            return super().handle_player_ending(game=game, player=player, ending=ending)

    first = min(members, key=lambda member: member.id)
    ending = {"outcome": [1, None], "reason": "done", "time": 10.0}
    PaysOnce().handle_player_ending(row, str(first.id), ending)
    ((game, player, game_ending),) = players_ended
    assert isinstance(game, LiveGameRecord) and game.id == session_id
    assert player == [int(m) for m in row.members].index(first.id)
    # The ending's time is the game's, from the game's start at 4 s.
    assert game_ending == {**ending, "time": 6.0}
    assert ending["time"] == 10.0
    assert _reward(first) == pytest.approx(0.25)

    before = [_reward(member) for member in members]
    PaysOnce().handle_ending(row)
    assert [_reward(member) for member in members] == pytest.approx(
        [reward + 0.25 for reward in before]
    )
    # The game's record, with the ending the job is writing.
    (game,) = games_ended
    assert (game.id, game.end_reason, game.outcome) == (session_id, "finished", [1, 1])


def test_the_game_page_answer_can_be_the_player_s_part_of_the_outcome(
    pair, monkeypatch
):
    members, _ = pair
    session_id = _pair_session(pair)
    db.session.query(RealtimeSession).filter_by(id=session_id).update(
        {
            "status": "ended",
            "end_reason": "finished",
            "outcome": ["first player's", "second player's"],
        }
    )
    game_class = _played_pick_numbers()
    monkeypatch.setattr(
        game_class,
        "answer",
        lambda self, outcome, reason, player: outcome[player],
    )
    first = min(members, key=lambda member: member.id)

    assert _submit_on_the_game_page(first)["submission"] == "approved"
    assert _accepted_answers(first) == ["first player's"]


def test_a_record_works_out_the_answer_of_a_player_whose_page_saved_none(
    pair, monkeypatch
):
    members, _ = pair
    session_id = _pair_session(pair)
    monkeypatch.setattr(
        _played_pick_numbers(),
        "answer",
        lambda self, outcome, reason, player: (reason, outcome[player]),
    )
    early, other = sorted(members, key=lambda member: member.id)
    game = LiveGameRecord(session_id)
    players = [game.participant_ids.index(member.id) for member in (early, other)]

    def answers():
        own = [LiveGameRecord(session_id, member).answer for member in (early, other)]
        assert [game.answers[player] for player in players] == own
        return own

    assert answers() == [None, None]
    ending = [None, None]
    ending[players[0]] = 2
    db.session.add(
        RealtimeEvent(
            session_id=session_id,
            sequence=1,
            event_type="player_end",
            participant_id=early.id,
            reason="retired",
            outcome=ending,
        )
    )
    # The early finisher's comes from their own ending, while the game runs.
    assert answers() == [("retired", 2), None]
    outcome = [None, None]
    outcome[players[0]], outcome[players[1]] = 3, 5
    db.session.query(RealtimeSession).filter_by(id=session_id).update(
        {"status": "ended", "end_reason": "finished", "outcome": outcome}
    )
    assert answers() == [("retired", 2), ("finished", 5)]


@pytest.mark.parametrize("show_result_for", [0, 8])
def test_the_ending_copies_the_outcome_to_the_round_and_ends_the_game_page_deadline(
    pair, monkeypatch, show_result_for
):
    members, _ = pair
    monkeypatch.setattr(_game_page().control, "show_result_for", show_result_for)
    session_id = _pair_session(pair)
    group_round = SyncGroupRound(
        sync_group_id=members[0].sync_group_links[0].sync_group_id,
        module_id="game",
        number=0,
        live_game_id=session_id,
    )
    db.session.add(group_round)
    for member in members:
        member.waiting_barrier_id = None
        _game_page().consume(get_experiment(), member)
    row = db.session.get(RealtimeSession, session_id)
    row.status, row.end_reason = "ended", "finished"
    row.outcome = [4, 4]
    row.end_time = timenow()
    game_class = _played_pick_numbers()

    game_class().handle_ending(row)

    db.session.refresh(group_round)
    assert group_round.live_game_outcome == row.outcome
    # So a later barrier's late_after counts from when the page stops showing
    # the result.
    shown_until = row.end_time + datetime.timedelta(seconds=show_result_for)
    assert [m.sync_group_links[0].page_deadline for m in members] == [shown_until] * 2


def test_the_ending_leaves_the_page_deadline_of_a_player_who_finished_early(pair):
    members, _ = pair
    session_id = _pair_session(pair)
    for member in members:
        member.waiting_barrier_id = None
        _game_page().consume(get_experiment(), member)
    early, other = sorted(members, key=lambda member: member.id)
    db.session.add(
        RealtimeEvent(
            session_id=session_id,
            sequence=1,
            event_type="player_end",
            participant_id=early.id,
            reason="retired",
        )
    )
    # Their record says so while the others play on.
    still_running = LiveGameRecord(session_id, early)
    assert (still_running.status, still_running.left_early) == ("running", True)
    # The deadline of a later timed page the early finisher has opened.
    later = other.sync_group_links[0].page_deadline + datetime.timedelta(hours=1)
    early.sync_group_links[0].page_deadline = later
    row = db.session.get(RealtimeSession, session_id)
    row.status, row.end_reason, row.outcome = "ended", "finished", [4, 4]
    row.end_time = timenow()

    _played_pick_numbers()().handle_ending(row)

    assert early.sync_group_links[0].page_deadline == later
    assert other.sync_group_links[0].page_deadline == row.end_time
    records = {member: LiveGameRecord(session_id, member) for member in members}
    assert (records[early].left_early, records[early].done_reason) == (True, "retired")
    assert (records[other].left_early, records[other].done_reason) == (False, None)
    assert records[other].end_reason == FINISHED


def _save_ending(
    session_id,
    ready=(),
    away=(),
    ended_at=0,
    entry=None,
    status="ended",
    game=None,
    outcome=(None, None),
):
    """Save the game's ending at ``ended_at``, as Dallinger does once it has
    started at 0, with the players of ``ready`` ready and those of ``away``,
    ``(player, since)``, away, or with the psynet ``entry`` of a game played
    elsewhere, then run the ending handler of ``game``, by default the
    pick-numbers game."""
    row = db.session.get(RealtimeSession, session_id)
    ids = [int(member) for member in row.members]
    away_since = [None] * len(ids)
    for player, since in away:
        away_since[player] = since
    row.status, row.end_reason, row.outcome = status, "finished", list(outcome)
    row.end_time = timenow()
    if entry is None:
        entry = _psynet(
            ready=list(ready),
            away=[player for player, _ in away],
            away_since=away_since,
            started_at=0,
        )
    row.final_state = {
        "psynet": {**entry, "participant_ids": ids, "last_event": ended_at}
    }
    if game is None:
        game = _played_pick_numbers()()
    _without_commits("handle_ending", lambda: game.handle_ending(row))
    db.session.commit()
    return ids


def test_a_no_show_leaves_the_game_s_groups_so_the_next_barrier_doesn_t_wait(pair):
    members, _ = pair
    third = new_participant(get_experiment())
    third.status = "working"
    cohort = SimpleSyncGroup(
        group_type="cohort",
        initial_group_size=3,
        max_group_size=3,
        quorum=2,
        n_active_participants=3,
        accepts_top_ups=False,
        below_quorum="continue_without_group",
    )
    db.session.add(cohort)
    for member in [*members, third]:
        cohort.add_participant(member)
    db.session.commit()
    play = _play("absent", absent_action="leave_group", also_leave=["cohort"])
    for member in members:
        _arrive(play.barrier, member)
    played, no_show = members

    ids = _save_ending(_game_id(played, "absent"), ready=[0])
    if ids[0] != played.id:
        played, no_show = no_show, played

    assert no_show.sync_group_removal_reason("pair") == "no_show"
    assert no_show.sync_group_removal_reason("cohort") == "no_show"
    assert played.in_sync_group("cohort")
    # The cohort's next barrier releases the players still in it.
    after = GroupBarrier(id_="after_the_game", group_type="cohort", max_wait_time=60)
    for member in (played, third):
        after.receive_participant(member)
        after.waiting_logic.consume(get_experiment(), member)
        db.session.commit()
        _run_pending_barrier_checks(_take_pending_barrier_checks())
        db.session.commit()
    assert _barrier_link_released(played.id, "after_the_game")


@pytest.mark.parametrize(
    "reason, ending",
    [
        ("no_show", {"ready": [0]}),
        # Away since 10 s, for the away_timeout of 60.
        ("left_game", {"ready": [0, 1], "away": [(1, 10)], "ended_at": 70}),
    ],
)
def test_absent_action_fail_fails_an_absent_player_once_everyone_is_paid(
    pair, reason, ending
):
    members, _ = pair
    cohort = SimpleSyncGroup(
        group_type="cohort",
        initial_group_size=2,
        max_group_size=2,
        quorum=1,
        n_active_participants=2,
        accepts_top_ups=False,
        below_quorum="fail",
    )
    db.session.add(cohort)
    for member in members:
        cohort.add_participant(member)
    db.session.commit()
    play = _play("absent", absent_action="fail")
    for member in members:
        _arrive(play.barrier, member)

    ids = _save_ending(_game_id(members[0], "absent"), outcome=[7, 3], **ending)

    played, absent = (db.session.get(Participant, id_) for id_ in ids)
    assert absent.failed
    assert {"live_game:absent", "fail_on_timeout", reason} <= set(absent.failure_tags)
    # Failing takes them out of every group, the cohort included.
    assert absent.sync_group_removal_reason("pair") == reason
    assert absent.sync_group_removal_reason("cohort") == "left_experiment"
    assert absent.performance_reward == pytest.approx(0.03)
    assert not played.failed
    assert played.performance_reward == pytest.approx(0.07)
    assert played.in_sync_group("cohort")


def test_absent_action_fail_leaves_a_player_failed_already_as_they_were(pair):
    members, _ = pair
    play = _play("absent", absent_action="fail")
    for member in members:
        _arrive(play.barrier, member)
    # They returned the study before the game ended.
    members[1].fail()
    db.session.commit()

    ids = _save_ending(_game_id(members[0], "absent"), ready=[0])

    returned = db.session.get(Participant, ids[1])
    assert "fail_on_timeout" not in (returned.failure_tags or [])
    assert returned.sync_group_removal_reason("pair") == "left_experiment"


def test_absent_action_fail_dissolves_a_pair_below_quorum_after_paying(pair):
    members, _ = pair
    members[0].active_sync_groups["pair"].below_quorum = "fail"
    play = _play("absent", absent_action="fail")
    for member in members:
        _arrive(play.barrier, member)

    ids = _save_ending(_game_id(members[0], "absent"), ready=[0], outcome=[7, None])

    played = db.session.get(Participant, ids[0])
    assert played.failed
    assert played.sync_group_removal_reason("pair") == "group_dissolved"
    assert played.performance_reward == pytest.approx(0.07)


@pytest.mark.parametrize("busy_sibling", [False, True])
def test_no_shows_leave_a_shared_group_as_it_is_now_not_as_first_loaded(
    pair, busy_sibling
):
    members, _ = pair
    siblings = [new_participant(get_experiment()) for _ in range(2)]
    cohort = SimpleSyncGroup(
        group_type="cohort",
        initial_group_size=4,
        max_group_size=4,
        quorum=3 if busy_sibling else 2,
        n_active_participants=4,
        accepts_top_ups=False,
        below_quorum="continue_without_group",
    )
    db.session.add(cohort)
    for member in [*members, *siblings]:
        member.status = "working"
        cohort.add_participant(member)
    db.session.commit()
    play = _play("absent", absent_action="leave_group", also_leave=["cohort"])
    for member in members:
        _arrive(play.barrier, member)
    # The job has loaded the cohort when a sibling game's ending job, in
    # another transaction, removes that game's no-shows from it.
    loaded_links = list(cohort.participant_links)
    assert sum(link.active for link in loaded_links) == 4
    gone = siblings[:1] if busy_sibling else siblings
    db.session.execute(
        update(ParticipantLinkSyncGroup)
        .where(
            ParticipantLinkSyncGroup.sync_group_id == cohort.id,
            ParticipantLinkSyncGroup.participant_id.in_([s.id for s in gone]),
        )
        .values(active=False, removal_reason="no_show"),
        execution_options={"synchronize_session": False},
    )

    with db.engine.connect() as other:
        transaction = other.begin()
        try:
            if busy_sibling:
                # The remaining sibling's own request holds their row.
                other.execute(
                    select(Participant.id)
                    .where(Participant.id == siblings[1].id)
                    .with_for_update()
                )
            ids = _save_ending(_game_id(members[0], "absent"), ready=[0])
        finally:
            transaction.rollback()

    played, no_show = (db.session.get(Participant, id_) for id_ in ids)
    assert no_show.sync_group_removal_reason("cohort") == "no_show"
    if busy_sibling:
        # The barrier poller dissolves it once the sibling's request ends.
        db.session.refresh(cohort)
        assert cohort.dissolving and played.in_sync_group("cohort")
    else:
        assert played.sync_group_removal_reason("cohort") == "group_dissolved"


@pytest.mark.parametrize(
    "absent_action, ended_at, reason",
    [
        ("leave_group", 70, "left_game"),
        # Back within the away_timeout, or without absent_action.
        ("leave_group", 69, None),
        (None, 70, None),
    ],
)
def test_a_player_away_for_the_away_timeout_when_the_game_ends_left_it(
    pair, absent_action, ended_at, reason
):
    members, _ = pair
    play = _play("absent", absent_action=absent_action)
    for member in members:
        _arrive(play.barrier, member)

    # The second player has been away since 10 s, and the away_timeout is 60.
    ids = _save_ending(
        _game_id(members[0], "absent"), ready=[0, 1], away=[(1, 10)], ended_at=ended_at
    )

    left = db.session.get(Participant, ids[1])
    assert left.sync_group_removal_reason("pair") == reason


@pytest.mark.parametrize("ended_at, reason", [(60, None), (119, "left_game")])
def test_a_player_added_to_the_running_game_leaves_only_once_away_for_long(
    pair, ended_at, reason
):
    members, _ = pair
    play = _play("absent", absent_action="leave_group")
    for member in members:
        _arrive(play.barrier, member)
    game = LocalGame(_growing_picks(), players=1)
    # Added a second before a minute's game ends, and never opens the page.
    game.game.on_add(game.state, "2", 59)

    ids = _save_ending(
        _game_id(members[0], "absent"),
        ended_at=ended_at,
        entry=game.state["psynet"],
    )

    added = db.session.get(Participant, ids[1])
    assert added.sync_group_removal_reason("pair") == reason


def test_absences_say_which_players_didn_t_play_and_why(monkeypatch):
    monkeypatch.setattr(_growing_picks(), "away_timeout", 30)
    game = LocalGame(_growing_picks(), players=3, start=False)
    # Player 2 never opens the game page.
    game.send(0, READY)
    game.send(1, READY)
    game.tick(game.game.ready_timeout)
    game.leave(1, now=0)
    newcomer = game.add(now=5)
    game.leave(newcomer, now=5)
    # Player 0's page reloads just before the end.
    game.leave(0, now=34)
    game.tick(35)

    assert game.game.absences(game.state) == [None, "left_game", "no_show", "left_game"]


def test_a_game_nobody_joined_has_only_no_shows_even_if_is_done_needs_on_start(
    pair,
):
    class Finishing(_Game):
        def on_start(self, state):
            state["finished"] = [False, False]

        def is_done(self, state, player):
            return state["finished"][player]

    unstarted = LocalGame(Finishing, players=2, start=False)
    assert unstarted.game.absences(unstarted.state) == ["no_show", "no_show"]
    members, _ = pair
    play = _play("absent", absent_action="leave_group")
    for member in members:
        _arrive(play.barrier, member)

    _save_ending(_game_id(members[0], "absent"), entry=_psynet(), game=Finishing())

    for member in members:
        assert member.sync_group_removal_reason("pair") == "no_show"


def test_the_players_of_a_failed_game_stay_in_their_groups(pair):
    members, _ = pair
    play = _play("absent", absent_action="leave_group")
    for member in members:
        _arrive(play.barrier, member)

    _save_ending(_game_id(members[0], "absent"), status="failed")

    for member in members:
        assert member.sync_group_removal_reason("pair") is None


def test_absent_action_leave_group_needs_groups_that_carry_on_without_a_player():
    with pytest.raises(ValueError, match="absent_action must be 'fail', 'leave_group'"):
        _play(absent_action="stay")
    play = _play(absent_action="leave_group", also_leave=["cohort"])
    assert play.barrier.absent_leave == ["pair", "cohort"]
    assert play.barrier.also_leave == []
    cohort = SimpleGrouper(
        group_type="cohort", initial_group_size=4, quorum=2, below_quorum="fail"
    )
    with pytest.raises(ValueError, match="has absent_action='leave_group'"):
        check_group_dropout_policies([cohort, play.barrier])
    # Failing absent players, like failing late ones, suits any below_quorum.
    pair = SimpleGrouper(group_type="pair", initial_group_size=2, below_quorum="fail")
    check_group_dropout_policies([pair, _play(absent_action="fail").barrier])


def test_a_game_page_without_a_game_moves_on_with_no_answer(pair):
    members, game_barrier = pair
    _reach(game_barrier, members[0])

    assert _submit_on_the_game_page(members[0])["submission"] == "approved"
    assert _accepted_answers(members[0]) == [None]


def test_a_game_record_needs_a_game(db_session):
    with pytest.raises(KeyError):
        LiveGameRecord(12345).status


@pytest.mark.parametrize("amount", [-1, "1"])
def test_a_reward_is_a_number_0_or_more(pair, monkeypatch, amount):
    members, _ = pair
    session_id = _pair_session(pair)
    db.session.query(RealtimeSession).filter_by(id=session_id).update(
        {"status": "ended", "end_reason": "finished", "outcome": {}}
    )
    game_class = _played_pick_numbers()
    monkeypatch.setattr(game_class, "performance_reward", lambda self, *args: amount)

    with pytest.raises(
        ValueError, match=f"PickNumbers.performance_reward gave the reward {amount!r}"
    ):
        game_class().handle_ending(db.session.get(RealtimeSession, session_id))
    with pytest.raises(
        ValueError, match="PickNumbers.add_performance_reward gave the reward"
    ):
        game_class().add_performance_reward(0, amount)


def test_a_game_s_own_handle_effect_gets_its_effects_but_not_its_rewards(pair):
    members, _ = pair
    session_id = _pair_session(pair)
    handled = []

    class Scored(LiveGame):
        def initial_state(self, players):
            return {}

        def view(self, state, player_id):
            return {}

        def handle_effect(self, name, payload, game):
            handled.append((name, game.participant_ids))

    effects = []
    token = queued_effects.set(effects)
    try:
        # Player 0, the participant with the lower id.
        Scored().add_performance_reward(0, 0.5)
        Scored().add_performance_reward(0, numpy.int64(1))
        Scored().add_performance_reward(0, 0)
        Scored().queue_effect("scored", {})
        for not_a_player in ["0", -1, True]:
            with pytest.raises(TypeError, match="needs a player's number"):
                Scored().add_performance_reward(not_a_player, 1)
    finally:
        queued_effects.reset(token)
    assert [name for name, _ in effects] == [
        "psynet_performance_reward",
        "psynet_performance_reward",
        "scored",
    ]
    row = db.session.get(RealtimeSession, session_id)
    for name, payload in effects:
        Scored().handle_effect(name, payload, row)

    first = min(members, key=lambda member: member.id)
    assert handled == [("scored", sorted(member.id for member in members))]
    assert _reward(first) == pytest.approx(1.5)

    class PassesOn(Scored):
        def handle_effect(self, name, payload, game):
            return super().handle_effect(name=name, payload=payload, game=game)

    PassesOn().handle_effect("scored", {}, row)
    assert len(handled) == 2

    class CallsLiveGame(_Game):
        def handle_effect(self, name, payload, game):
            return super().handle_effect(name, payload, game)

    with pytest.raises(NotImplementedError, match="effect 'own', but no handle_effect"):
        CallsLiveGame().handle_effect("own", {}, row)
    with pytest.raises(ValueError, match="player 2, but game .* has only 2"):
        Scored().handle_effect(
            "psynet_performance_reward", {"player": 2, "amount": 1}, row
        )
    with pytest.raises(
        ValueError, match="'psynet_performance_reward' is reserved for PsyNet,"
    ):
        Scored().queue_effect("psynet_performance_reward", {})


class ValidatingPage(LiveGamePage):
    def validate(self, response, **kwargs):
        return None


@pytest.mark.parametrize(
    "page_type, kwargs",
    [(LiveGamePage, {"validate": lambda response: None}), (ValidatingPage, {})],
)
def test_a_live_game_page_can_t_have_a_validate_of_its_own(page_type, kwargs):
    with pytest.raises(TypeError, match="has a validate function of its own"):
        page_type("game", "Play", "/static/game.js", time_estimate=5, **kwargs)


def test_a_live_game_page_runs_one_module():
    with pytest.raises(TypeError, match="one module, passed as module="):
        LiveGamePage(
            "game", "Play", "/static/game.js", js_page_modules=["/static/b.js"]
        )


def test_a_live_game_page_can_t_have_a_time_limit():
    # A page that runs out of time skips validate, which sets the answer.
    with pytest.raises(TypeError, match="can't have a time_limit"):
        LiveGamePage("game", "Play", "/static/game.js", time_estimate=5, time_limit=30)


class Shot(LiveMessage):
    type = "shot"
    at: int

    def apply(self, game, state, player_id, now):
        if self.at < 0:
            raise Reject("Aim at the board.")
        state["hits"] += self.at == state["target"]

    def should_save(self, game, state, player_id, rejection):
        return rejection is not None


@pytest.fixture
def range_game(registry):
    class Range(LiveGame):
        name = "range"
        messages = [Shot]

        def initial_state(self, players):
            return {"target": 3, "hits": 0}

        def view(self, state, player_id):
            return {}

        def bot(self, view, player_id, now):
            return None

    return Range()


def _shot(at):
    return {"type": "shot", "message": {"at": at}}


@pytest.mark.parametrize("at, saved", [(3, False), (-1, True)])
def test_a_message_s_should_save_decides_whether_it_is_saved(range_game, at, saved):
    state = _started(target=3, hits=0)
    message = _shot(at)
    rejection = None
    # As Dallinger does: apply, then save_message with a copy of the message.
    try:
        range_game.apply(state, "1", message, 0, Sent())
    except Reject as raised:
        rejection = raised
    assert range_game.save_message(state, "1", dict(message), rejection) is saved


def test_a_message_the_game_couldn_t_read_is_saved(range_game):
    state = _started(target=3, hits=0)
    message = {"type": "shot", "message": {"at": "near"}}
    with pytest.raises(Reject) as rejection:
        range_game.apply(state, "1", message, 0, Sent())
    assert range_game.save_message(state, "1", message, rejection.value) is True


def test_psynet_s_ready_messages_are_saved_whatever_the_game_says(registry):
    class Quiet(LiveGame):
        name = "quiet"
        messages = [Shot]

        def initial_state(self, players):
            return {"target": 3}

        def view(self, state, player_id):
            return {}

        def save_message(self, state, player_id, message, rejection):
            return False

        def bot(self, view, player_id, now):
            return None

    state = _started(target=3)
    assert Quiet().save_message(state, "1", READY, None) is True
    assert Quiet().save_message(state, "1", _shot(3), None) is False


def test_a_group_larger_than_the_game_s_max_players_starts_no_game(
    pair, monkeypatch, caplog
):
    members, game_barrier = pair
    monkeypatch.setattr(type(_pick_numbers()), "min_players", 1)
    monkeypatch.setattr(type(_pick_numbers()), "max_players", 1)

    # Not an error, which would leave the group waiting at the barrier.
    for member in members:
        _arrive(game_barrier, member)

    assert _game_id(members[0], game_barrier.id) is None
    assert "has a max_players of 1" in caplog.text


def test_a_game_numbers_its_players_in_seat_order(pair, monkeypatch):
    members, game_barrier = pair
    group = members[0].active_sync_groups["pair"]
    (first,) = [
        link for link in group.participant_links if link.participant_id == members[0].id
    ]
    first.admitted_at += datetime.timedelta(seconds=1)
    started = []
    monkeypatch.setattr(
        "psynet.live_game.play.create_realtime_session",
        lambda game_class, players, bots=(): started.append(players) or 1,
    )

    game_barrier._start_session(members, group)

    assert started == [[members[1].id, members[0].id]]


def _growing_picks():
    return sys.modules[type(get_experiment()).__module__].GrowingPicks


def test_a_player_added_to_a_game_gets_the_next_number_and_can_finish_first():
    game = LocalGame(_growing_picks(), players=2)

    assert game.add(now=1) == 2
    game.send(2, _pick(4))

    assert game.is_done(2) and not game.is_done(0)
    with pytest.raises(Reject, match="Your game has ended"):
        game.send(2, _pick(5))
    assert game.answer(2) == [None, None, 4]


def test_a_game_that_stops_accepting_players_turns_newcomers_away():
    class Close(LiveMessage):
        type = "close"

        def apply(self, game, state, player, now):
            state["open"] = False

    class Club(_Game):
        messages = [Close]
        min_players = 1

        def initial_state(self, players):
            return {"open": True, "members": list(players)}

        def on_add(self, state, player, now):
            state["members"].append(player)

        def accepts_players(self, state):
            return state["open"]

    game = LocalGame(Club, players=1)
    assert game.add() == 1
    game.send(0, Close())
    late = game.add()

    # The game never sees the newcomer, whose game ends at once.
    assert game.state["members"] == [0, 1]
    assert (game.is_done(late), game.done_reason(late)) == (True, TOO_LATE)
    assert not game.is_done(1)
    assert list(game.view(late)) == ["psynet"]
    assert game.game.absences(game.state) == [None, None]
    assert game.state["psynet"]["accepts_players"] is False


def test_a_local_game_keeps_its_state_when_it_rejects_a_message():
    class Spend(LiveMessage):
        type = "spend"

        def apply(self, game, state, player, now):
            state["coins"] -= 1
            if state["coins"] < 0:
                raise Reject("No coins left.")

    class Purse(_Game):
        messages = [Spend]

        def initial_state(self, players):
            return {"coins": 0}

    game = LocalGame(Purse, players=1)
    before = json.loads(json.dumps(game.state))

    with pytest.raises(Reject, match="No coins left."):
        game.send(0, Spend(), now=3)
    assert game.state == before


def test_players_whose_game_has_ended_leave_too_few_for_the_game(monkeypatch):
    growing = _growing_picks()
    monkeypatch.setattr(growing, "away_timeout", 30)
    monkeypatch.setattr(growing, "min_players", 2)
    game = LocalGame(growing, players=3)

    game.leave(1, now=5)
    # With three players, the game can lose one, so it goes on to its timeout.
    assert game.game.next_deadline(game.state) == 60
    game.send(0, _pick(3))
    # Players 1 and 2 still play, so it ends once player 1 has been away
    # for its away_timeout.
    assert game.game.next_deadline(game.state) == 5 + 30
    game.send(2, _pick(4))
    # Player 1 alone is too few at once.
    assert game.game.next_deadline(game.state) == 0


def test_a_newcomer_joins_the_group_s_running_game_and_finishes_before_it(
    db_session,
):
    experiment = get_experiment()
    members = [new_participant(experiment) for _ in range(3)]
    group = SimpleSyncGroup(
        group_type="pair",
        initial_group_size=2,
        max_group_size=3,
        quorum=1,
        n_active_participants=2,
        below_quorum="continue_without_group",
    )
    db_session.add(group)
    for member in members[:2]:
        member.status = "working"
        group.add_participant(member)
    group.leader = members[0]
    db_session.commit()
    with pytest.raises(TypeError, match="has no on_add method"):
        _play(join_running_game=True)
    page = LiveGamePage("growing", "Play.", "/static/game.js", time_estimate=5)
    barrier = _play(
        "growing", page, game_class=_growing_picks(), join_running_game=True
    ).barrier
    for member in members[:2]:
        _arrive(barrier, member)
    session_id = _game_id(members[0], "growing")

    members[2].status = "working"
    group.add_participant(members[2])
    _reach(barrier, members[2])
    db.session.commit()

    assert _game_id(members[2], "growing") == session_id
    assert group.running_live_games == {"growing": LiveGameRecord(session_id)}
    # A player who reaches the step again, as after a retried request, goes
    # back to the game rather than waiting at the barrier.
    _reach(barrier, members[0])
    db.session.commit()
    assert _game_id(members[0], "growing") == session_id
    group_id = group.id
    first, second, newcomer = (str(member.id) for member in members)
    _play_to_the_end(
        session_id,
        [
            (first, 1, READY),
            (second, 1, READY),
            (newcomer, 1, READY),
            (first, 2, {"type": "pick", "message": {"number": 3}}),
            (newcomer, 2, {"type": "pick", "message": {"number": 4}}),
            (second, 2, {"type": "pick", "message": {"number": 5}}),
        ],
    )

    members = [
        db.session.get(Participant, int(member)) for member in (first, second, newcomer)
    ]
    assert _session_participant_ids(session_id) == [m.id for m in members]
    assert db.session.get(SimpleSyncGroup, group_id).running_live_games == {}
    # Each player is paid once, from the outcome when their own game ended.
    assert [_reward(m) for m in members] == pytest.approx([0.03, 0.05, 0.04])
    answers = []
    for member in members:
        response = SimpleNamespace(answer=None)
        page.control.validate(response, member)
        answers.append(response.answer)
    assert answers == [[3, None, None], [3, 5, 4], [3, None, 4]]
    game = members[2].live_games["growing"]
    ((joined),) = game.moments
    # Added before the game started.
    assert (joined.name, joined.data, joined.time < 0) == (
        "joined",
        {"player": 2},
        True,
    )
    assert game.checkpoints[-1].state == {
        "picks": [3, 5, 4],
        "pick_reward": 0,
    }


def _open_group(db_session, n_members, n_founders=2):
    """A group that takes newcomers, with its founders in it, and the
    newcomers to add."""
    experiment = get_experiment()
    members = [new_participant(experiment) for _ in range(n_members)]
    group = SimpleSyncGroup(
        group_type="pair",
        initial_group_size=n_founders,
        max_group_size=n_members,
        quorum=1,
        n_active_participants=n_founders,
        accepts_top_ups=True,
        below_quorum="continue_without_group",
    )
    db_session.add(group)
    for member in members[:n_founders]:
        member.status = "working"
        group.add_participant(member)
    group.leader = members[0]
    db_session.commit()
    return group, members


def test_a_game_that_stops_taking_players_closes_its_group_to_newcomers(db_session):
    group, members = _open_group(db_session, 4)
    page = LiveGamePage("takes_three", "Play.", "/static/game.js", time_estimate=5)
    barrier = _play(
        "takes_three",
        page,
        game_class=sys.modules[type(get_experiment()).__module__].TakesThree,
        join_running_game=True,
        stop_top_ups_at_end=False,
    ).barrier
    for member in members[:2]:
        _arrive(barrier, member)
    session_id = _game_id(members[0], "takes_three")
    # The third fills the game, and the fourth joins the group before
    # PsyNet has closed it.
    for member in members[2:]:
        member.status = "working"
        group.add_participant(member)
        _reach(barrier, member)
        db.session.commit()
    group_id = group.id
    ids = [str(member.id) for member in members]
    _play_to_the_end(
        session_id,
        [(pid, 1, READY) for pid in ids[:3]]
        + [(pid, 2, {"type": "pick", "message": {"number": 5}}) for pid in ids[:3]],
    )

    assert not db.session.get(SimpleSyncGroup, group_id).accepts_top_ups
    members = [db.session.get(Participant, int(pid)) for pid in ids]
    late = members[3].live_games["takes_three"]
    assert (late.left_early, late.done_reason, late.answer) == (True, TOO_LATE, None)
    assert members[2].live_games["takes_three"].answer == [5, 5, 5]
    assert _reward(members[3]) == 0
    assert [p["you"] for p in _players(members[0], "takes_three")] == [1, 0, 0]


@pytest.mark.parametrize("fails", [False, True])
def test_a_newcomer_to_a_game_that_ended_before_adding_them_came_too_late(
    db_session, monkeypatch, fails
):
    if fails:

        def is_over(self, state):
            if any(pick is not None for pick in state["picks"]):
                raise RuntimeError("The game broke.")
            return False

        monkeypatch.setattr(_growing_picks(), "is_over", is_over)
    group, members = _open_group(db_session, 3)
    page = LiveGamePage("growing", "Play.", "/static/game.js", time_estimate=5)
    barrier = _play(
        "growing", page, game_class=_growing_picks(), join_running_game=True
    ).barrier
    for member in members[:2]:
        _arrive(barrier, member)
    session_id = _game_id(members[0], "growing")
    ids = [str(member.id) for member in members]
    _play_to_the_end(
        session_id,
        [(pid, 1, READY) for pid in ids[:2]]
        + [(pid, 2, {"type": "pick", "message": {"number": 5}}) for pid in ids[:2]],
        write_record=False,
    )
    # The game's row still says it's running, so the newcomer is pointed at
    # it, but Dallinger drops their addition.
    members[2].status = "working"
    group.add_participant(members[2])
    _reach(barrier, members[2])
    db.session.commit()
    assert _game_id(members[2], "growing") == session_id

    # Before and after the game's row says it ended, the page shows no game,
    # but the too-late notice. Of a game that failed, it shows the failure,
    # once the row says so.
    for written in (False, True):
        if written:
            _write_records()
        newcomer = db.session.get(Participant, int(ids[2]))
        js_vars = _rendered_page_config(page, newcomer, monkeypatch)["liveGame"]
        late = newcomer.live_games["growing"]
        ready = functools.partial(
            page.control.check_ready_for_response, get_experiment(), newcomer
        )
        if not fails:
            assert (js_vars["liveGameId"], js_vars["players"]) == (None, [])
            assert js_vars["noGameMessage"] == js_vars["tooLateMessage"]
            assert (late.left_early, late.done_reason) == (True, TOO_LATE)
            assert ready() is None
            continue
        assert js_vars["liveGameId"] == session_id
        assert (late.left_early, late.done_reason) == (False, None)
        if written:
            with pytest.raises(LiveGameFailed):
                ready()
        else:
            assert isinstance(ready(), ResponseNotReady)
    assert late.answer is None
    assert _reward(newcomer) == 0


@pytest.mark.parametrize("status, too_late", [("ended", True), ("failed", False)])
def test_only_a_game_that_ended_says_whom_it_never_added_came_too_late(
    pair, status, too_late
):
    # A failed game may not have written every player it added.
    members, game_barrier = pair
    for member in members:
        _arrive(game_barrier, member)
    session_id = _game_id(members[0], game_barrier.id)
    outsider = new_participant(get_experiment())
    db.session.commit()
    _save_ending(session_id, status=status)

    assert LiveGameRecord(session_id, outsider).left_early is too_late


def test_stopping_a_game_s_group_s_top_ups_tries_again_after_a_deadlock(
    db_session, monkeypatch
):
    from sqlalchemy.exc import OperationalError

    from psynet.live_game import play

    group, _ = _open_group(db_session, 3)
    group_id = group.id
    stop = SimpleSyncGroup.stop_top_ups
    tries = []

    def deadlocks_once(self):
        tries.append(self.id)
        if len(tries) == 1:
            raise OperationalError("", {}, SimpleNamespace(pgcode="40P01"))
        stop(self)

    monkeypatch.setattr(SimpleSyncGroup, "stop_top_ups", deadlocks_once)
    monkeypatch.setattr(play.time, "sleep", lambda seconds: None)
    play._stop_top_ups(group_id, session_id=1)

    assert tries == [group_id, group_id]
    assert not db.session.get(SimpleSyncGroup, group_id).accepts_top_ups


@pytest.mark.parametrize("stop_top_ups_at_end", [True, False])
def test_a_group_stops_taking_newcomers_once_its_game_ends(
    db_session, stop_top_ups_at_end
):
    group, members = _open_group(db_session, 3)
    barrier = _play(stop_top_ups_at_end=stop_top_ups_at_end).barrier
    for member in members[:2]:
        _arrive(barrier, member)
    group_id = group.id
    _play_to_the_end(
        _game_id(members[0], barrier.id),
        [(str(m.id), 1, READY) for m in members[:2]]
        + [
            (str(m.id), 2, {"type": "pick", "message": {"number": 3}})
            for m in members[:2]
        ],
    )

    group = db.session.get(SimpleSyncGroup, group_id)
    assert (group.active, group.accepts_top_ups) == (True, not stop_top_ups_at_end)


@pytest.mark.parametrize("accepts_top_ups", [False, True])
def test_a_game_s_end_queues_stopping_top_ups_only_if_its_group_takes_them(
    pair, accepts_top_ups
):
    from psynet.async_job import AsyncJob

    members, game_barrier = pair
    for member in members:
        _arrive(game_barrier, member)
    group = members[0].active_sync_groups["pair"]
    group.accepts_top_ups = accepts_top_ups
    db.session.commit()
    entry = _psynet(
        ready=[0, 1],
        away_since=[None, None],
        started_at=0,
        group_id=group.id,
        stop_top_ups_at_end=True,
    )
    _save_ending(_game_id(members[0], game_barrier.id), entry=entry)

    jobs = AsyncJob.query.filter_by(label="stop_live_game_top_ups").count()
    assert jobs == int(accepts_top_ups)


@pytest.mark.parametrize("third_player", ["loaded_before_joining", "failed"])
def test_a_newcomer_waits_at_the_barrier_once_the_running_game_is_full(
    db_session, monkeypatch, third_player
):
    from sqlalchemy.orm.attributes import set_committed_value

    monkeypatch.setattr(_growing_picks(), "max_players", 3)
    experiment = get_experiment()
    members = [new_participant(experiment) for _ in range(4)]
    group = SimpleSyncGroup(
        group_type="pair",
        initial_group_size=2,
        max_group_size=4,
        quorum=1,
        n_active_participants=2,
        below_quorum="continue_without_group",
    )
    db_session.add(group)
    for member in members[:2]:
        member.status = "working"
        group.add_participant(member)
    group.leader = members[0]
    db_session.commit()
    page = LiveGamePage("growing", "Play.", "/static/game.js", time_estimate=5)
    barrier = _play(
        "growing", page, game_class=_growing_picks(), join_running_game=True
    ).barrier
    for member in members[:2]:
        _arrive(barrier, member)
    session_id = _game_id(members[0], "growing")
    for member in members[2:]:
        member.status = "working"
        group.add_participant(member)
    db.session.commit()

    _reach(barrier, members[2])
    db.session.commit()
    if third_player == "failed":
        members[2].failed = True
        db.session.commit()
    else:
        # As in a request that loaded the third player before they joined.
        set_committed_value(members[2], "live_game_data", None)
    _reach(barrier, members[3])
    db.session.commit()

    assert _game_id(members[2], "growing") == session_id
    assert _game_id(members[3], "growing") is None
