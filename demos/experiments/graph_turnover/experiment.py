import random
from statistics import mean
from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import ModularPage, NumberControl
from psynet.page import InfoPage
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainGeneration,
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
    undirected_edges,
)
from psynet.utils import get_logger

logger = get_logger()

# The founding lineages start from an exaggerated estimate, like the
# confederates who started the arbitrary tradition in Jacobs and Campbell
# (1961).
TRADITION = 30
# What the bots would answer on their own.
BOT_BELIEF = 10
N_FOUNDERS = 4
# Nodes at generations 0-3 take trials; generation 4 holds the final nodes.
N_GENERATIONS = 4

# The founding lineages, in a ring.
INITIAL_NETWORK = {
    "vertices": list(range(N_FOUNDERS)),
    "edges": undirected_edges([(0, 1), (1, 2), (2, 3), (3, 0)]),
}


class EstimateNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return TRADITION


class EstimateTrial(GraphChainTrial):
    time_estimate = 10

    def show_trial(self, experiment, participant):
        estimates = [
            e
            for e in [self.own_content, *self.incoming_contents.values()]
            if e is not None
        ]
        return ModularPage(
            "estimate",
            Markup(
                "<p>How long is this line, in centimetres?</p>"
                '<div style="width: 300px; height: 4px; background: black; '
                'margin: 20px 0"></div>'
                "<p>Earlier participants in your group estimated: "
                + ", ".join(f"{e} cm" for e in estimates)
                + "</p>"
            ),
            NumberControl(),
            time_estimate=self.time_estimate,
            bot_response=lambda: round(
                0.7 * mean(estimates) + 0.3 * BOT_BELIEF + random.gauss(0, 3)
            ),
        )


def newcomer_id(generation):
    return N_FOUNDERS + generation - 1


def most_deviant(estimates: dict):
    """Return the vertex whose estimate is furthest from the group's mean."""
    group_mean = mean(estimates.values())
    return max(sorted(estimates), key=lambda v: abs(estimates[v] - group_mean))


class TurnoverTrialMaker(GraphChainTrialMaker):
    def plan_generation(self, experiment, generation):
        if generation >= N_GENERATIONS:
            return None
        members = self.get_network_structure(generation)["vertices"]
        nodes = self.get_nodes(generation - 1)
        estimates = {v: nodes[v].viable_trials[0].answer for v in members}
        leaving = most_deviant(estimates)
        newcomer = newcomer_id(generation)
        teachers = random.sample([v for v in members if v != leaving], 2)
        logger.info(
            "Generation %i: lineage %i leaves (estimates %r); lineage %i "
            "starts, learning from %r.",
            generation,
            leaving,
            estimates,
            newcomer,
            teachers,
        )
        return {
            "remove_vertices": [leaving],
            # A newcomer has no estimate of its own yet.
            "add_vertices": [{"vertex_id": newcomer, "seed": None}],
            "add_edges": undirected_edges([(t, newcomer) for t in teachers]),
        }


class Exp(psynet.experiment.Experiment):
    label = "Graph turnover demo"

    timeline = Timeline(
        InfoPage(
            "You will estimate the length of a line, after seeing the "
            "estimates of earlier participants in your group.",
            time_estimate=5,
        ),
        TurnoverTrialMaker(
            id_="turnover",
            node_class=EstimateNode,
            trial_class=EstimateTrial,
            network_structure=INITIAL_NETWORK,
            chain_type="across",
            expected_trials_per_participant=1,
            max_trials_per_participant=1,
            chains_per_participant=None,
            trials_per_node=1,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            max_nodes_per_chain=N_GENERATIONS,
            wait_for_networks=True,
            wait_for_previous_generation=True,
        ),
        InfoPage("You finished the experiment!", time_estimate=0),
    )

    test_n_bots = N_FOUNDERS * N_GENERATIONS

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        assert all(len(bot.alive_trials) == 1 for bot in bots)
        trial_maker = self.timeline.trial_makers["turnover"]

        estimates = {}
        for trial in EstimateTrial.query.filter_by(failed=False).all():
            estimates.setdefault(trial.node.degree, {})[trial.node.vertex_id] = (
                trial.answer
            )
        assert sorted(estimates) == list(range(N_GENERATIONS))
        assert all(len(e) == N_FOUNDERS for e in estimates.values())

        plans = GraphChainGeneration.query.filter_by(
            trial_maker_id="turnover"
        ).order_by(GraphChainGeneration.generation)
        for plan in plans:
            if plan.generation >= N_GENERATIONS:
                assert plan.change == {}
                continue
            # The most deviant lineage of the previous generation left, and
            # a newcomer took its place.
            previous = estimates[plan.generation - 1]
            assert plan.change["remove_vertices"] == [most_deviant(previous)]
            newcomer = newcomer_id(plan.generation)
            assert set(estimates[plan.generation]) == (
                set(previous) - {most_deviant(previous)} | {newcomer}
            )
            # The newcomer starts from its two teachers' estimates alone.
            start_node = trial_maker.get_nodes(plan.generation)[newcomer]
            assert start_node.own_content is None
            assert len(start_node.incoming_contents) == 2
