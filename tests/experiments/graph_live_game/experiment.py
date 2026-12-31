"""
A graph chain whose nodes are answered by teams of two playing a live game.

``summarize_trials`` turns the game's outcome, which is every teammate's
answer, into the node's output. If time runs out before anyone guesses, the
node keeps its own content.
"""

from statistics import mean
from typing import List

from dominate import tags
from pydantic import PositiveInt

import psynet.experiment
from psynet.bot import Bot
from psynet.live_game import LiveGame, LiveGamePage, LiveMessage, PlayLiveGame
from psynet.page import InfoPage
from psynet.sync import SimpleGrouper
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
    complete,
)

TEAM_SIZE = 2
# Generations 0 and 1 take answers; generation 2 holds the final nodes.
N_GENERATIONS = 2
# Two chains of teams, each learning from the other's previous team.
NETWORK = complete(2)
STARTING_ESTIMATES = {0: 20, 1: 80}


class Guess(LiveMessage):
    type = "guess"
    number: PositiveInt

    def apply(self, game, state, player, now):
        state["guesses"][player] = self.number


class TeamEstimate(LiveGame):
    """Each player guesses a number, and the team's estimate is the mean guess."""

    name = "team_estimate"
    messages = [Guess]
    timeout = 120

    def initial_state(self, players, settings=None):
        return {"previous": settings["previous"], "guesses": [None for _ in players]}

    def view(self, state, player):
        return {"previous": state["previous"], "guessed": state["guesses"][player]}

    def is_over(self, state):
        return None not in state["guesses"]

    def outcome(self, state, reason):
        guesses = [guess for guess in state["guesses"] if guess is not None]
        return {
            "guesses": state["guesses"],
            "estimate": round(mean(guesses)) if guesses else None,
        }

    def bot(self, view, player, now):
        if view["guessed"] is not None:
            return None
        # The first bot repeats what it was shown; the second nudges it up.
        return Guess(number=round(mean(view["previous"])) + 10 * player)


class EstimateNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return STARTING_ESTIMATES[vertex]

    def summarize_trials(self, trials, experiment, participant):
        # Each teammate's answer is the game's outcome, so they all agree.
        (estimate,) = {trial.answer["estimate"] for trial in trials}
        # If time ran out before anyone guessed, the lineage keeps its estimate.
        return self.own_content if estimate is None else estimate


class EstimateTrial(GraphChainTrial):
    time_estimate = 30

    def show_trial(self, experiment, participant):
        previous = list(self.contents.values())
        source = "Starting estimates" if self.node.generation == 0 else "Previous teams"
        return PlayLiveGame(
            group_type="team",
            game_class=TeamEstimate,
            settings={"previous": previous},
            waiting_message="Waiting for your teammate",
            max_wait_time=60,
            page=LiveGamePage(
                "team_estimate",
                tags.div(
                    tags.h3("Guess the number"),
                    tags.p(
                        f"{source}: ",
                        tags.strong(" and ".join(map(str, previous))),
                    ),
                    tags.div("Joining your teammate…", id="game-status", role="status"),
                    tags.div(
                        tags.input_(
                            type="number",
                            min=1,
                            step=1,
                            required=True,
                            id="guess-number",
                            aria_label="Your guess",
                        ),
                        tags.button(
                            "Submit guess",
                            type="button",
                            id="guess",
                        ),
                    ),
                    tags.p(id="game-error", role="alert", cls="text-danger"),
                ),
                module="/static/team-estimate.js",
                time_estimate=self.time_estimate,
            ),
        )

    def show_feedback(self, experiment, participant):
        if self.answer and self.answer["estimate"] is not None:
            return InfoPage(
                f"Your team guessed {self.answer['estimate']} on average.",
                time_estimate=3,
            )


class Exp(psynet.experiment.Experiment):
    label = "Graph chain live game"
    test_n_bots = TEAM_SIZE * len(NETWORK["vertices"]) * N_GENERATIONS
    test_mode = "parallel"

    timeline = Timeline(
        SimpleGrouper(
            group_type="team", initial_group_size=TEAM_SIZE, max_wait_time=120
        ),
        GraphChainTrialMaker(
            id_="team_estimates",
            node_class=EstimateNode,
            trial_class=EstimateTrial,
            network_structure=NETWORK,
            chain_type="across",
            expected_trials_per_participant=1,
            max_trials_per_participant=1,
            chains_per_participant=None,
            groups_per_node=1,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            n_generations=N_GENERATIONS,
            wait_for_networks=True,
            sync_group_type="team",
        ),
    )

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        teams = {}
        for trial in EstimateTrial.query.filter_by(failed=False):
            teams.setdefault(trial.node, set()).add(trial.sync_group_id)
        # Each node that takes answers was answered by one whole team.
        assert sorted((n.generation, n.vertex_id) for n in teams) == [
            (g, v) for g in range(N_GENERATIONS) for v in NETWORK["vertices"]
        ]
        assert all(len(team) == 1 for team in teams.values())
        assert len(EstimateTrial.query.filter_by(failed=False).all()) == len(bots)

        trial_maker = self.timeline.get_trial_maker("team_estimates")
        for generation in range(N_GENERATIONS):
            children = trial_maker.get_nodes(generation + 1)
            for vertex, node in trial_maker.get_nodes(generation).items():
                (estimate,) = {t.answer["estimate"] for t in node.viable_trials}
                assert estimate == round(mean(node.contents.values())) + 5
                # The team's estimate goes down its chain and along its link.
                assert children[vertex].own_content == estimate
                assert children[1 - vertex].incoming_contents == {vertex: estimate}
