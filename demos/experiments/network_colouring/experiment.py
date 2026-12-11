"""A colouring game played live across a network, by the same group each round.

Each member of a group of four holds one vertex of a small network: a ring
with one chord, which needs all three colours. Each round is one live game
for the whole group. Players see only their own colour and their
neighbours', and the round ends once no two neighbours share a colour, or
when the time is up. Each player's final colour is the answer to their
trial, and the next round starts from the colours the last one ended with.
"""

import random
from typing import List

from dominate import tags

import psynet.experiment
from psynet.bot import Bot
from psynet.live_game import LiveGame, LiveGamePage, LiveMessage, PlayLiveGame, Reject
from psynet.page import InfoPage
from psynet.sync import SimpleGrouper
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainPopulation,
    GraphChainTrial,
    GraphChainTrialMaker,
    Seats,
    undirected_edges,
)

GROUP_SIZE = 4
N_GROUPS = 2
N_ROUNDS = 3
COLOURS = ["red", "green", "blue"]
PLAYER_NAMES = ["A", "B", "C", "D"]
# A ring with the chord 0 - 2, so vertices 0, 1 and 2 need three colours.
NETWORK = {
    "vertices": [0, 1, 2, 3],
    "edges": undirected_edges([(0, 1), (1, 2), (2, 3), (3, 0), (0, 2)]),
}
ROUND_SECONDS = 60
REWARD_PER_SOLVED_ROUND = 0.10


def get_timeline():
    return Timeline(
        InfoPage(
            tags.div(
                tags.p(
                    "You'll play a few rounds of a colouring game with the same "
                    "group. Each of you picks a colour, and you see only the "
                    "colours of the people you are linked to."
                ),
                tags.p(
                    "A round is solved once nobody shares a colour with anyone "
                    "they are linked to, and each solved round pays everyone a "
                    f"bonus of ${REWARD_PER_SOLVED_ROUND:.2f}."
                ),
            ),
            time_estimate=10,
        ),
        SimpleGrouper(group_type="society", initial_group_size=GROUP_SIZE),
        GraphChainTrialMaker(
            id_="colouring",
            node_class=ColourNode,
            trial_class=ColouringTrial,
            network_structure=NETWORK,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            n_generations=N_ROUNDS,
            sync_group_type="society",
            seats=Seats(),
        ),
        InfoPage("Thank you, you finished the experiment!", time_estimate=0),
    )


class Pick(LiveMessage):
    """A player's choice of colour, by its number in ``COLOURS``."""

    type = "pick"
    colour: int

    def apply(self, game, state, player, now):
        if not 0 <= self.colour < len(COLOURS):
            raise Reject("That isn't one of the colours.")
        state["colours"][state["seats"][player]] = self.colour


def neighbours(state, position):
    """Return the positions in ``state["vertices"]`` linked to ``position``."""
    vertex = state["vertices"][position]
    linked = {target for origin, target in state["edges"] if origin == vertex}
    return [i for i, v in enumerate(state["vertices"]) if v in linked]


def conflicts(state):
    """Return the number of links whose two ends share a colour."""
    colours = state["colours"]
    return sum(
        1
        for position in range(len(colours))
        for other in neighbours(state, position)
        if other > position
        and colours[position] is not None
        and colours[position] == colours[other]
    )


class Colouring(LiveGame):
    """The group's colouring game for one round.

    The settings hold the round's network, from
    :meth:`~psynet.trial.graph.GraphChainTrial.round_network`, and the
    player settings each player's vertex, from
    :meth:`~psynet.trial.graph.GraphChainTrial.round_seats`. The state keeps
    a colour for each vertex, in the order of ``vertices``, starting from
    the colours the last round ended with.
    """

    name = "network_colouring"
    messages = [Pick]
    min_players = 2
    ready_timeout = 30
    away_timeout = 20
    timeout = ROUND_SECONDS

    def initial_state(self, players, settings, player_settings):
        network = settings["network"]
        vertices = [v["vertex"] for v in network["vertices"]]
        return {
            "round": network["generation"],
            "vertices": vertices,
            "edges": network["edges"],
            "colours": [v["content"] for v in network["vertices"]],
            "seats": [vertices.index(vertex) for vertex in player_settings],
        }

    def view(self, state, player):
        position = state["seats"][player]
        return {
            "round": state["round"] + 1,
            "name": PLAYER_NAMES[state["vertices"][position]],
            "colour": state["colours"][position],
            "neighbours": [
                {
                    "name": PLAYER_NAMES[state["vertices"][other]],
                    "colour": state["colours"][other],
                }
                for other in neighbours(state, position)
            ],
            "conflicts": conflicts(state),
            "uncoloured": state["colours"].count(None),
        }

    def is_over(self, state):
        return None not in state["colours"] and conflicts(state) == 0

    def outcome(self, state, reason):
        return {
            "colours": state["colours"],
            "seats": state["seats"],
            "solved": self.is_over(state),
        }

    def answer(self, outcome, reason, player):
        return {
            "colour": outcome["colours"][outcome["seats"][player]],
            "solved": outcome["solved"],
        }

    def performance_reward(self, outcome, reason, player):
        return REWARD_PER_SOLVED_ROUND if outcome["solved"] else 0.0

    def bot(self, view, player, now):
        clashing = [n for n in view["neighbours"] if n["colour"] == view["colour"]]
        # Of two neighbours with the same colour, only the later in the
        # alphabet moves, so that they don't keep swapping.
        if view["colour"] is not None and not any(
            n["name"] < view["name"] for n in clashing
        ):
            return None
        taken = {n["colour"] for n in view["neighbours"]}
        free = [c for c in range(len(COLOURS)) if c not in taken]
        return Pick(colour=random.choice(free or range(len(COLOURS))))


class ColourNode(GraphChainNode):
    """A vertex's colour, by its number in ``COLOURS``, or ``None`` before the first round."""

    @staticmethod
    def generate_class_seed(vertex=None):
        return None

    def content_without_responses(self, experiment):
        # A colour stays until someone changes it.
        return self.own_content

    def summarize_trials(self, trials: list, experiment, participant):
        (trial,) = trials
        return trial.answer["colour"]


class ColouringTrial(GraphChainTrial):
    live_game_class = Colouring
    time_estimate = ROUND_SECONDS

    def show_trial(self, experiment, participant):
        me = PLAYER_NAMES[self.node.vertex_id]
        return PlayLiveGame(
            group_type="society",
            game_class=Colouring,
            settings={"network": self.round_network()},
            player_settings=self.round_seats(),
            late_after=30,
            late_action="fail",
            waiting_message="Waiting for your group",
            page=LiveGamePage(
                "colouring",
                tags.div(
                    tags.h4(id="colouring-status"),
                    tags.p(f"You are player {me}."),
                    tags.div(
                        [
                            tags.button(
                                name.capitalize(),
                                type="button",
                                cls=f"btn btn-lg colouring-pick colouring-{name}",
                                data_colour=str(number),
                                disabled=True,
                            )
                            for number, name in enumerate(COLOURS)
                        ],
                        id="colouring-picks",
                    ),
                    tags.ul(id="colouring-neighbours"),
                    tags.p(id="colouring-rejection"),
                    id="colouring-game",
                ),
                module="/static/colouring.js",
                css_links=["/static/colouring.css"],
                time_estimate=self.time_estimate,
            ),
        )


class Exp(psynet.experiment.Experiment):
    label = "Network colouring live game demo"
    test_n_bots = GROUP_SIZE * N_GROUPS
    test_mode = "parallel"

    timeline = get_timeline()

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        populations = GraphChainPopulation.query.filter_by(
            trial_maker_id="colouring"
        ).all()
        assert len(populations) == N_GROUPS
        trials = ColouringTrial.query.filter_by(failed=False).all()
        # Every member played every round, on their own vertex.
        assert len(trials) == len(bots) * N_ROUNDS
        for population in populations:
            nodes = {
                (n.degree, n.vertex_id): n
                for n in ColourNode.query.filter_by(population=population.number)
            }
            for (generation, vertex), node in nodes.items():
                if generation == N_ROUNDS:
                    continue
                (trial,) = node.viable_trials
                child = nodes[(generation + 1, vertex)]
                # The game gave each player their own vertex's colour, and
                # the next round starts from it.
                assert trial.answer["colour"] == child.own_content
                game_colours = trial.live_game.outcome["colours"]
                assert game_colours[vertex] == trial.answer["colour"]
