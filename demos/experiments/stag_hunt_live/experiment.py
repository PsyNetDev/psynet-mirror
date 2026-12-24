"""A stag hunt for two, played live in 3D.

The hunters walk around a meadow with rabbits and a stag for
``ROUND_SECONDS``. A hunter who steps on a rabbit's square catches it alone,
for ``RABBIT_POINTS``. The stag is caught when ``STAG_HUNTERS`` hunters are
next to it at the same moment, and gives each of them ``STAG_POINTS``. So
going for the stag pays more, but only if somebody joins in.

The server moves everyone on each tick: hunters a square toward the square
their player chose, and animals more slowly, away from hunters who come near.
The game records each catch, and every ``TRACK_SECONDS`` where everyone is.
"""

import random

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
from psynet.timeline import PageMaker, Timeline

#: Players in each game, from ``STAG_HUNTERS`` to ``len(COLORS)``.
GROUP_SIZE = 2
#: Used when two players share a pseudonym color.
COLORS = ["#f9b233", "#1f9fe0", "#d8443a", "#6d5bd0"]

#: The meadow is this many squares across and down.
SIZE = 9
N_RABBITS = 2
RABBIT_POINTS = 1
STAG_POINTS = 5
#: How many hunters it takes to catch the stag.
STAG_HUNTERS = 2
ROUND_SECONDS = 60
BONUS_PER_POINT = 0.02

#: Hunters move a square on each tick, and there are this many a second.
TICK_RATE = 4
#: Animals move on every so many ticks.
RABBIT_TICKS = 4
STAG_TICKS = 2
#: An animal runs away from hunters this near, and otherwise often stays put.
SEES = 3
CALM_MOVES = 0.35
TRACK_SECONDS = 1

STEPS = [(0, -1), (0, 1), (-1, 0), (1, 0)]

#: What static/hunt.js needs to draw the meadow.
MEADOW = {"size": SIZE, "colors": COLORS, "seconds_per_step": 1 / TICK_RATE}


def distance(a, b):
    """The number of steps between two squares."""
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def on_meadow(square):
    return 0 <= square[0] < SIZE and 0 <= square[1] < SIZE


def animals(state):
    return [state["stag"], *state["rabbits"]]


def free_square(state):
    """A random empty square, as far from the hunters as an animal sees if there is one."""
    taken = [*state["hunters"], *(a for a in animals(state) if a is not None)]
    empty = [[x, y] for x in range(SIZE) for y in range(SIZE) if [x, y] not in taken]
    far = [
        square
        for square in empty
        if all(distance(square, hunter) > SEES for hunter in state["hunters"])
    ]
    return random.choice(far or empty)


def step_toward(square, target):
    """The next square on the way to ``target``, along the longer side first."""
    dx, dy = target[0] - square[0], target[1] - square[1]
    if dx == dy == 0:
        return square
    if abs(dx) >= abs(dy):
        return [square[0] + (1 if dx > 0 else -1), square[1]]
    return [square[0], square[1] + (1 if dy > 0 else -1)]


def animal_step(square, state):
    """Where an animal goes next: away from the nearest hunter if it sees one,
    and otherwise to a random square next to it, or nowhere."""

    def nearest(place):
        return min(distance(place, hunter) for hunter in state["hunters"])

    taken = [*state["hunters"], *animals(state)]
    nearby = [[square[0] + dx, square[1] + dy] for dx, dy in STEPS]
    options = [place for place in nearby if on_meadow(place) and place not in taken]
    if not options:
        return square
    if nearest(square) > SEES:
        return random.choice(options) if random.random() < CALM_MOVES else square
    # Shuffled, so that it can't be foreseen which of equal squares it takes.
    random.shuffle(options)
    return max([square, *options], key=nearest)


class Go(LiveMessage):
    """Walk to a square."""

    type = "go"
    x: int
    y: int

    def apply(self, game, state, player, now):
        if not on_meadow([self.x, self.y]):
            raise Reject("That's outside the meadow.")
        state["targets"][player] = [self.x, self.y]


class StagHunt(LiveGame):
    name = "stag_hunt"
    messages = [Go]
    min_players = STAG_HUNTERS
    max_players = len(COLORS)
    tick_rate = TICK_RATE
    duration = ROUND_SECONDS

    def initial_state(self, players):
        # The hunters start evenly spread along the front of the meadow.
        hunters = [
            [round((player + 1) * (SIZE - 1) / (len(players) + 1)), SIZE - 1]
            for player in players
        ]
        state = {
            "hunters": hunters,
            # The square each hunter is walking to.
            "targets": [list(square) for square in hunters],
            "stag": None,
            "rabbits": [],
            "points": [0 for _ in players],
            "rabbits_caught": [0 for _ in players],
            "stags_caught": [0 for _ in players],
            "ticks": 0,
            "tracked_at": 0,
            # The latest catch, numbered so that a page can tell a new one.
            "latest": {"number": 0, "animal": None, "hunters": []},
        }
        state["stag"] = free_square(state)
        for _ in range(N_RABBITS):
            state["rabbits"].append(free_square(state))
        return state

    def tick(self, state, now):
        state["ticks"] += 1
        state["hunters"] = [
            step_toward(square, target)
            for square, target in zip(state["hunters"], state["targets"])
        ]
        self._catch(state, now)
        if state["ticks"] % STAG_TICKS == 0:
            state["stag"] = animal_step(state["stag"], state)
        if state["ticks"] % RABBIT_TICKS == 0:
            for i, rabbit in enumerate(state["rabbits"]):
                state["rabbits"][i] = animal_step(rabbit, state)
        if now >= state["tracked_at"]:
            state["tracked_at"] += TRACK_SECONDS
            self.record("places", self._places(state, now))

    def _places(self, state, now):
        return {
            "at": now,
            "hunters": [list(square) for square in state["hunters"]],
            "stag": list(state["stag"]),
            "rabbits": [list(square) for square in state["rabbits"]],
        }

    def _catch(self, state, now):
        for i, rabbit in enumerate(state["rabbits"]):
            there = [p for p, square in enumerate(state["hunters"]) if square == rabbit]
            if there:
                # Hunters who reach it on the same tick have it in turns.
                hunter = random.choice(there)
                self._score(state, now, "rabbit", [hunter])
                state["rabbits"][i] = free_square(state)
        there = [
            p
            for p, square in enumerate(state["hunters"])
            if distance(square, state["stag"]) <= 1
        ]
        if len(there) >= STAG_HUNTERS:
            self._score(state, now, "stag", there)
            state["stag"] = free_square(state)

    def _score(self, state, now, animal, hunters):
        points = STAG_POINTS if animal == "stag" else RABBIT_POINTS
        for player in hunters:
            state["points"][player] += points
            state[f"{animal}s_caught"][player] += 1
        state["latest"] = {
            "number": state["latest"]["number"] + 1,
            "animal": animal,
            "hunters": hunters,
        }
        self.record(
            "catch",
            {"animal": animal, "caught_by": hunters, **self._places(state, now)},
        )

    def view(self, state, player):
        return {
            "hunters": state["hunters"],
            "target": state["targets"][player],
            "stag": state["stag"],
            "rabbits": state["rabbits"],
            "points": state["points"],
            "latest": state["latest"],
        }

    def outcome(self, state, reason):
        return {key: state[key] for key in ["points", "rabbits_caught", "stags_caught"]}

    def answer(self, outcome, reason, player):
        return {
            "finished": reason == FINISHED,
            **{key: values[player] for key, values in outcome.items()},
        }

    def performance_reward(self, outcome, reason, player):
        return BONUS_PER_POINT * outcome["points"][player]

    def bot(self, view, player, now):
        """Join the hunt for the stag if another hunter is near it, and
        otherwise go for the nearest rabbit."""
        me = view["hunters"][player]
        others = [h for p, h in enumerate(view["hunters"]) if p != player]
        stag = view["stag"]
        rabbit = min(view["rabbits"], key=lambda square: distance(me, square))
        joined = any(distance(other, stag) <= SEES + 1 for other in others)
        x, y = stag if joined or player == 0 else rabbit
        return None if view["target"] == [x, y] else Go(x=x, y=y)


def count(n, animal):
    return f"{n} {animal}" if n == 1 else f"{n} {animal}s"


def show_result(participant):
    answer = participant.live_games["stag_hunt"].answer
    points = answer["points"]
    return InfoPage(
        tags.div(
            tags.div("🦌", cls="psynet-picture"),
            tags.p(
                f"You caught {count(answer['stags_caught'], 'stag')} together and "
                f"{count(answer['rabbits_caught'], 'rabbit')} alone.",
                cls="psynet-question",
            ),
            tags.p(
                f"That's {count(points, 'point')}, so your bonus is "
                f"${BONUS_PER_POINT * points:.2f}.",
                cls="psynet-hint",
            ),
        ),
        time_estimate=5,
    )


def meadow_page():
    return LiveGamePage(
        "stag_hunt",
        tags.div(
            tags.canvas(
                id="hunt-meadow",
                cls="psynet-stage-scene",
                tabindex="0",
                aria_label="The meadow you hunt in",
            ),
            tags.div(
                tags.h4(id="hunt-status", cls="psynet-stage-pill"),
                tags.p(id="hunt-time", cls="psynet-stage-pill"),
                cls="psynet-stage-top",
            ),
            tags.ul(id="hunt-scores", cls="psynet-stage-bottom"),
            cls="psynet-stage",
        ),
        module="/static/hunt.js",
        css_links=["/static/hunt.css"],
        page_config={"meadow": MEADOW},
        time_estimate=ROUND_SECONDS,
    )


class Exp(psynet.experiment.Experiment):
    label = "Stag hunt live game demo"
    test_n_bots = GROUP_SIZE
    test_mode = "parallel"

    timeline = Timeline(
        InfoPage(
            tags.div(
                tags.div("🐇 🦌", cls="psynet-picture", style="font-size: 4.5rem"),
                tags.p(
                    f"You'll hunt with another participant for {ROUND_SECONDS} "
                    "seconds. Tap a square to walk there, or use the arrow keys."
                ),
                tags.p(
                    "Step on a rabbit to catch it alone, for "
                    f"{count(RABBIT_POINTS, 'point')}. The stag gives you both "
                    f"{count(STAG_POINTS, 'point')}, but only when you stand next "
                    f"to it together. Each point pays ${BONUS_PER_POINT:.2f}."
                ),
            ),
            time_estimate=15,
        ),
        SimpleGrouper(
            group_type="hunters",
            initial_group_size=GROUP_SIZE,
            waiting_message="Waiting for another participant to join you",
            # A participant who waits longer than this leaves the experiment.
            max_wait_time=300,
            quorum=STAG_HUNTERS,
            below_quorum="fail",
        ),
        PlayLiveGame(
            group_type="hunters",
            game_class=StagHunt,
            page=meadow_page(),
            # The game page comes straight after the group forms, so this only
            # has to allow for a page that is slow to load.
            late_after=60,
            late_action="fail",
            waiting_message="Waiting for everyone to open the game…",
        ),
        PageMaker(show_result, time_estimate=5),
    )

    def test_check_bot(self, bot, **kwargs):
        super().test_check_bot(bot, **kwargs)
        game = bot.live_games["stag_hunt"]
        assert game.end_reason == FINISHED, game.error
        answer = game.answer
        assert answer["points"] == (
            RABBIT_POINTS * answer["rabbits_caught"]
            + STAG_POINTS * answer["stags_caught"]
        )
        assert bot.performance_reward == pytest.approx(
            BONUS_PER_POINT * answer["points"]
        )
