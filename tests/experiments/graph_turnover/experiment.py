"""
A graph chain whose network change depends on the answers.

After each generation, ``plan_generation`` reads the estimates with
``get_outputs``, ends the lineage whose estimate strayed furthest from the
mean, and starts a newcomer, without content of its own, that learns from two
other lineages.
"""

import random
from statistics import mean
from typing import List

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import ModularPage, NumberControl
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainGeneration,
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
    ring,
    undirected_edges,
)
from psynet.utils import get_logger

logger = get_logger()

STARTING_ESTIMATE = 95
N_FOUNDERS = 4
# Nodes at generations 0-3 take trials; generation 4 holds the final nodes.
N_GENERATIONS = 4

# The founding lineages, in a ring.
INITIAL_NETWORK = ring(N_FOUNDERS)


class EstimateNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return STARTING_ESTIMATE


class EstimateTrial(GraphChainTrial):
    time_estimate = 5

    def show_trial(self, experiment, participant):
        estimates = [e for e in self.contents.values() if e is not None]
        return ModularPage(
            "estimate",
            f"Earlier estimates: {estimates}. What is yours?",
            NumberControl(),
            time_estimate=self.time_estimate,
            bot_response=lambda: round(mean(estimates) + random.gauss(0, 10)),
        )


def newcomer_id(generation):
    return N_FOUNDERS + generation - 1


def most_deviant(estimates: dict):
    """Return the vertex whose estimate is furthest from the group's mean."""
    group_mean = mean(estimates.values())
    return max(sorted(estimates), key=lambda v: abs(estimates[v] - group_mean))


class TurnoverTrialMaker(GraphChainTrialMaker):
    def plan_generation(self, experiment, population, generation):
        estimates = self.get_outputs(generation - 1, population)
        leaving = most_deviant(estimates)
        newcomer = newcomer_id(generation)
        teachers = random.sample([v for v in estimates if v != leaving], 2)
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
    label = "Graph turnover"

    timeline = Timeline(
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
            n_generations=N_GENERATIONS,
            wait_for_networks=True,
        ),
    )

    test_n_bots = N_FOUNDERS * N_GENERATIONS

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        assert all(len(bot.alive_trials) == 1 for bot in bots)
        trial_maker = self.timeline.trial_makers["turnover"]

        estimates = {g: trial_maker.get_outputs(g) for g in range(N_GENERATIONS)}
        assert all(len(e) == N_FOUNDERS for e in estimates.values())

        plans = GraphChainGeneration.query.filter_by(
            trial_maker_id="turnover"
        ).order_by(GraphChainGeneration.generation)
        assert [plan.generation for plan in plans] == list(range(1, N_GENERATIONS))
        for plan in plans:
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
