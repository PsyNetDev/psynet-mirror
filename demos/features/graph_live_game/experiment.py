from statistics import mean
from typing import List

from dominate import tags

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
    undirected_edges,
)

TEAM_SIZE = 2
# Generations 0 and 1 take answers; generation 2 holds the final nodes.
N_GENERATIONS = 2
# Two chains of teams, each learning from the other's previous team.
NETWORK = {"vertices": [0, 1], "edges": undirected_edges([(0, 1)])}
STARTING_ESTIMATES = {0: 20, 1: 80}


class Guess(LiveMessage):
    type = "guess"
    number: int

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
        return estimate


class EstimateTrial(GraphChainTrial):
    time_estimate = 30

    def show_trial(self, experiment, participant):
        previous = [self.own_content, *self.incoming_contents.values()]
        return PlayLiveGame(
            group_type="team",
            game_class=TeamEstimate,
            settings={"previous": previous},
            waiting_message="Waiting for your teammate",
            max_wait_time=60,
            page=LiveGamePage(
                "team_estimate",
                tags.div(
                    tags.p(
                        "Earlier teams estimated: "
                        + ", ".join(str(number) for number in previous)
                    ),
                    tags.p("Joining...", id="game-status"),
                    tags.input_(type="number", id="guess-number", value="50"),
                    tags.button("Guess", type="button", id="guess"),
                    tags.p(id="game-error"),
                ),
                module="/static/team-estimate.js",
                time_estimate=self.time_estimate,
            ),
        )


class Exp(psynet.experiment.Experiment):
    label = "Graph chain live game demo"
    test_n_bots = TEAM_SIZE * len(NETWORK["vertices"]) * N_GENERATIONS
    test_mode = "parallel"

    timeline = Timeline(
        InfoPage(
            "You'll make an estimate together with a teammate, after seeing "
            "the estimates of earlier teams.",
            time_estimate=5,
        ),
        SimpleGrouper(group_type="team", initial_group_size=TEAM_SIZE),
        GraphChainTrialMaker(
            id_="team_estimates",
            node_class=EstimateNode,
            trial_class=EstimateTrial,
            network_structure=NETWORK,
            chain_type="across",
            expected_trials_per_participant=1,
            max_trials_per_participant=1,
            chains_per_participant=None,
            # With sync_group_type, this counts teams: one team answers each node.
            trials_per_node=1,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            n_generations=N_GENERATIONS,
            wait_for_networks=True,
            sync_group_type="team",
        ),
        InfoPage("You finished the experiment!", time_estimate=0),
    )

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        # Teammates' trials finish at the same moment, so the last growth of a
        # chain can be left to the growth poller; do what it does now.
        self.grow_networks()
        teams = {}
        for trial in EstimateTrial.query.filter_by(failed=False):
            teams.setdefault(trial.node, set()).add(trial.sync_group_id)
        # Each node that takes answers was answered by one whole team.
        assert sorted((n.degree, n.vertex_id) for n in teams) == [
            (g, v) for g in range(N_GENERATIONS) for v in NETWORK["vertices"]
        ]
        assert all(len(team) == 1 for team in teams.values())
        assert len(EstimateTrial.query.filter_by(failed=False).all()) == len(bots)

        nodes = {
            (node.degree, node.vertex_id): node
            for node in EstimateNode.query.filter_by(failed=False)
        }
        for (generation, vertex), node in nodes.items():
            if generation == N_GENERATIONS:
                continue
            (estimate,) = {trial.answer["estimate"] for trial in node.viable_trials}
            # The team's estimate goes down its chain and along its link.
            assert nodes[(generation + 1, vertex)].own_content == estimate
            assert nodes[(generation + 1, 1 - vertex)].incoming_contents == {
                vertex: estimate
            }
