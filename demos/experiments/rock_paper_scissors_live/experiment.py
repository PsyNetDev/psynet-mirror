"""Rock, paper, scissors as a live game.

Pairs of participants play two games of rock, paper, scissors, of five and
then three throws, each game on one page. Each throw's result appears for both
players as soon as they have both chosen.

Each game is one cued ``RockPaperScissorsTrial`` per player. The trial's
definition says how many throws the game has and what a throw won pays. The
trial starts the pair's game, with these as its settings, and shows the
game page. The game's ``answer`` gives each player their own part of the
outcome, which is the trial's answer: the trial scores it as the throws the
player won, and its feedback page shows the final score. The game pays the
reward for the throws each player won, so a player who closes the page and
never comes back is paid too. The whole pair's outcome is on the trial's
``group_round``.

A player who doesn't come back for the next game is failed, and so is their
partner, since a game for two can't go on with one; see ``README.md``.
"""

import random
from typing import Literal, get_args

import pytest
from dominate import tags

import psynet.experiment
from psynet.live_game import (
    FINISHED,
    LiveGame,
    LiveGamePage,
    LiveMessage,
    PlayLiveGame,
    Reject,
)
from psynet.page import InfoPage
from psynet.sync import SimpleGrouper
from psynet.timeline import Module, Timeline, for_loop
from psynet.trial.main import Trial

Action = Literal["rock", "paper", "scissors"]
ACTIONS = list(get_args(Action))
ICONS = {"rock": "✊", "paper": "✋", "scissors": "✌️"}
BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
# Each of the pair's games: how many throws it has, and what a throw won pays,
# in dollars.
GAMES = [
    {"throws": 5, "reward_per_win": 0.05},
    {"throws": 3, "reward_per_win": 0.10},
]
# Seconds a player has to read a game's result before the page moves on.
RESULT_SECONDS = 30
# Seconds a partner can keep the other waiting for the next game, besides the
# result page, whose time limit the wait allows for.
LATE_AFTER = 20
# A page opens within seconds, so a partner who hasn't opened the game this
# long after the pair reached it isn't coming, and the game ends unplayed.
READY_SECONDS = 20


def result_for(player, choices):
    """Return how a throw went for ``player``, 0 or 1, from both players'
    choices: ``"win"``, ``"loss"`` or ``"draw"``."""
    mine, theirs = choices[player], choices[1 - player]
    if mine == theirs:
        return "draw"
    return "win" if BEATS[mine] == theirs else "loss"


def throws_seen_by(player, throws):
    """The throws played so far, as ``player`` sees them: their choice, their
    partner's, and the result for them."""
    return [
        {
            "mine": choices[player],
            "theirs": choices[1 - player],
            "result": result_for(player, choices),
        }
        for choices in throws
    ]


def count(results, result):
    """Return how many of ``results``, from ``throws_seen_by``, have
    ``result``, such as ``"win"``."""
    return sum(played["result"] == result for played in results)


class Choose(LiveMessage):
    """A player's action in one throw."""

    type = "choose"
    throw: int
    action: Action

    def apply(self, game, state, player, now):
        # The throw number stops a click on a page that hasn't caught up yet,
        # such as one in another tab, from counting for the next throw.
        if self.throw != len(state["throws"]) + 1:
            raise Reject("That isn't the current throw.")
        if state["choices"][player] is not None:
            raise Reject("You've already chosen this throw.")
        state["choices"][player] = self.action
        if None not in state["choices"]:
            state["throws"].append(state["choices"])
            state["choices"] = [None, None]


class RockPaperScissors(LiveGame):
    """A game of rock, paper, scissors between two players, 0 and 1.

    The state holds the number of throws and what a throw won pays, from
    the game's settings, each player's choice in the current throw, ``None`` until they choose, and
    both players' choices in each throw played so far. A player's view says
    whether their partner has chosen in the current throw, and shows the
    partner's choice only once the throw is over.
    """

    name = "rock_paper_scissors"
    messages = [Choose]
    min_players = max_players = 2
    # A game for two can't start without both players, so PsyNet ends it at
    # once, with the reason TOO_FEW_READY, if a partner hasn't opened it by
    # then.
    ready_timeout = READY_SECONDS
    # A player whose partner closes the page for good isn't left waiting: the
    # game ends 30 seconds later, which allows for a reload.
    away_timeout = 30
    # A game takes a minute or two, so this ends it within five minutes even
    # if both players stop choosing.
    timeout = 300

    def initial_state(self, players, settings):
        return {
            "n_throws": settings["throws"],
            "reward_per_win": settings["reward_per_win"],
            "choices": [None, None],
            "throws": [],
        }

    def view(self, state, player):
        results = throws_seen_by(player, state["throws"])
        return {
            "throw": len(state["throws"]) + 1,
            "n_throws": state["n_throws"],
            "chosen": state["choices"][player] is not None,
            "partner_chosen": state["choices"][1 - player] is not None,
            "results": results,
            "wins": count(results, "win"),
            "partner_wins": count(results, "loss"),
        }

    def is_over(self, state):
        return len(state["throws"]) == state["n_throws"]

    def outcome(self, state, reason):
        return {"throws": state["throws"], "reward_per_win": state["reward_per_win"]}

    def answer(self, outcome, reason, player):
        """The player's own part of the outcome: their throws, each with both
        choices and the result for them, the throws each player won, and
        whether the game was played to the end."""
        results = throws_seen_by(player, outcome["throws"])
        return {
            "finished": reason == FINISHED,
            "throws": results,
            "wins": count(results, "win"),
            "partner_wins": count(results, "loss"),
        }

    def performance_reward(self, outcome, reason, player):
        """Pay for the throws the player won, also when the game ended
        early."""
        wins = count(throws_seen_by(player, outcome["throws"]), "win")
        return wins * outcome["reward_per_win"]

    def bot(self, view, player, now):
        if view["chosen"]:
            return None
        return Choose(throw=view["throw"], action=random.choice(ACTIONS))


def show_result(answer, reward):
    """The feedback page for a game whose answer for the player is
    ``answer``, for which they were paid ``reward``."""
    if not answer["throws"]:
        return InfoPage(
            "The game ended before any throws were played.",
            time_estimate=5,
            time_limit=RESULT_SECONDS,
        )
    wins = answer["wins"]
    partner_wins = answer["partner_wins"]
    if not answer["finished"]:
        summary = "The game ended early."
    elif wins > partner_wins:
        summary = "You won the game!"
    elif wins < partner_wins:
        summary = "Your partner won the game."
    else:
        summary = "The game was a draw."
    return InfoPage(
        tags.div(
            tags.h2(summary),
            tags.p(
                f"You won {wins} of the {len(answer['throws'])} throws played, "
                f"and your partner won {partner_wins}."
            ),
            tags.p(f"Your bonus for this game is ${reward:.2f}."),
        ),
        time_estimate=5,
        time_limit=RESULT_SECONDS,
    )


def rock_paper_scissors_page(game):
    """Return the game page for ``game``, the trial's definition."""
    return LiveGamePage(
        "rock_paper_scissors",
        tags.div(
            tags.p(
                f"Game {game['number']} of {len(GAMES)}, of "
                f"{game['throws']} throws. Each throw you win pays "
                f"a bonus of ${game['reward_per_win']:.2f}.",
                id="rps-stakes",
            ),
            tags.h4(id="rps-status"),
            tags.p(id="rps-partner"),
            tags.div(
                [
                    tags.button(
                        tags.span(ICONS[action], cls="rps-icon", aria_hidden="true"),
                        action.capitalize(),
                        type="button",
                        cls="btn rps-action",
                        data_action=action,
                        disabled=True,
                    )
                    for action in ACTIONS
                ],
                id="rps-actions",
            ),
            tags.p(id="rps-rejection"),
            # The latest throw: the player's hand and their partner's.
            tags.div(
                tags.span(cls="rps-hand"),
                tags.span(cls="rps-hand rps-hand--partner"),
                id="rps-latest",
                aria_hidden="true",
            ),
            tags.p(id="rps-latest-text", aria_hidden="true"),
            tags.p(id="rps-score"),
            tags.ol(id="rps-results"),
            id="rps-game",
        ),
        player_left_message=(
            "Your partner has left the game. If they don't come back "
            f"within {RockPaperScissors.away_timeout} seconds, it will end."
        ),
        no_game_message="This game can't be played without your partner.",
        waiting_status="Waiting for your partner to open the game",
        module="/static/rock-paper-scissors.js",
        css_links=["/static/rock-paper-scissors.css"],
        time_estimate=60,
    )


class RockPaperScissorsTrial(Trial):
    """One game between the two participants of a pair. The trial's definition
    says which of the pair's games it is, how many throws it has and what a
    throw won pays, and the trial's answer is the player's part of the game's
    outcome. The game pays the player, and PsyNet records what it paid on the
    trial."""

    sync_group_type = "pair"
    live_game_class = RockPaperScissors
    time_estimate = 65

    def show_trial(self, experiment, participant):
        game = self.definition
        # PlayLiveGame waits for the pair, starts their game and shows the
        # game page.
        return PlayLiveGame(
            group_type="pair",
            game_class=RockPaperScissors,
            settings={
                "throws": game["throws"],
                "reward_per_win": game["reward_per_win"],
            },
            # A partner who hasn't arrived LATE_AFTER seconds after their
            # result page ran out is failed, and so is the player waiting,
            # since the pair can't play without them.
            # A partner who never opened the game page, or left it for good,
            # is late here at the next game, so the other player still sees
            # the game's result first.
            late_after=LATE_AFTER,
            late_action="fail",
            waiting_message="Waiting for your partner to reach the game",
            page=rock_paper_scissors_page(game),
        )

    def score_answer(self, answer, definition):
        """Return the number of throws the player won."""
        if answer is None:
            # The pair didn't start a game.
            return 0
        return answer["wins"]

    def gives_feedback(self, experiment, participant):
        return self.answer is not None

    def show_feedback(self, experiment, participant):
        return show_result(self.answer, self.performance_reward)


class Exp(psynet.experiment.Experiment):
    label = "Rock, paper, scissors live game demo"
    test_n_bots = 2
    test_mode = "parallel"

    timeline = Timeline(
        InfoPage(
            f"You'll play {len(GAMES)} games of rock, paper, scissors against "
            "another participant, and you earn a bonus for each throw you "
            "win. First, we'll find you a partner.",
            time_estimate=5,
        ),
        SimpleGrouper(
            group_type="pair",
            initial_group_size=2,
            waiting_message="Waiting for another participant to join you",
            # A participant who waits longer than this without a partner
            # fails, and goes to the end of the experiment.
            max_wait_time=300,
            # A participant whose partner is failed is failed too: a game
            # for two can't go on with one.
            below_quorum="fail",
        ),
        Module(
            "games",
            for_loop(
                iterate_over=range(len(GAMES)),
                # The pair stays together, so the loop value is the round,
                # and both players' trials get the round's definition.
                logic=lambda game: RockPaperScissorsTrial.cue(
                    {"number": game + 1, **GAMES[game]}, round=game
                ),
                time_estimate_per_iteration=RockPaperScissorsTrial.time_estimate,
            ),
        ),
    )

    def test_check_bot(self, bot, **kwargs):
        super().test_check_bot(bot, **kwargs)
        trials = sorted(bot.alive_trials, key=lambda trial: trial.id)
        assert [trial.definition for trial in trials] == [
            {"number": 1, "throws": 5, "reward_per_win": 0.05},
            {"number": 2, "throws": 3, "reward_per_win": 0.10},
        ]
        # The bot's latest game is its second.
        game = bot.live_games["rock_paper_scissors"]
        assert game.end_reason == FINISHED, game.error
        assert trials[-1].live_game == game
        reward = 0
        for trial in trials:
            throws = trial.answer["throws"]
            # Each game has the number of throws its trial's definition says.
            assert len(throws) == trial.definition["throws"]
            wins = sum(played["result"] == "win" for played in throws)
            assert trial.score == trial.answer["wins"] == wins
            # The game pays what the trial's definition says for each throw
            # won, which PsyNet records on the trial.
            trial_reward = wins * trial.definition["reward_per_win"]
            assert trial.performance_reward == pytest.approx(trial_reward)
            reward += trial_reward
        assert bot.performance_reward == pytest.approx(reward)
