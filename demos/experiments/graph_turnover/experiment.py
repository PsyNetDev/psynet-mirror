import random
from statistics import mean
from typing import List

import psynet.experiment
from psynet.bot import Bot
from psynet.graphics import Circle, Frame, GraphicPrompt, Text
from psynet.modular_page import ModularPage, NumberControl
from psynet.page import InfoPage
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

# The founding lineages start from an exaggerated estimate, like the
# confederates who started the arbitrary tradition in Jacobs and Campbell
# (1961).
TRADITION = 95
DOT_COUNT = 62
N_FOUNDERS = 4
# Nodes at generations 0-3 take trials; generation 4 holds the final nodes.
N_GENERATIONS = 4

# The founding lineages, in a ring.
INITIAL_NETWORK = ring(N_FOUNDERS)


def dot_prompt(source, estimates):
    """Show the same pattern to everyone, then reveal the inherited estimates."""
    rng = random.Random(17)
    dots = [
        Circle(
            f"dot_{cell}",
            x=16 + 32 * (cell % 15) + rng.randint(-8, 8),
            y=16 + 32 * (cell // 15) + rng.randint(-8, 8),
            radius=6,
            attributes={"fill": "#137463", "stroke": "none"},
        )
        for cell in rng.sample(range(15 * 9), DOT_COUNT)
    ]
    hints = [
        Text("source", source, 240, 110, attributes={"font-size": 30}),
        Text(
            "estimates",
            "  ·  ".join(map(str, estimates)),
            240,
            170,
            attributes={"font-size": 42, "font-weight": "bold"},
        ),
    ]
    return GraphicPrompt(
        text="How many dots did you see? Give your own estimate.",
        dimensions=[480, 288],
        viewport_width=0.9,
        max_viewport_height=0.4,
        frames=[Frame(dots, duration=1.5), Frame(hints, activate_control_submit=True)],
        prevent_control_submit=True,
    )


class EstimateNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return TRADITION


class EstimateTrial(GraphChainTrial):
    time_estimate = 10

    def show_trial(self, experiment, participant):
        estimates = [e for e in self.contents.values() if e is not None]
        source = (
            "Founding estimates" if self.node.generation == 0 else "Previous estimates"
        )
        return ModularPage(
            "estimate",
            dot_prompt(source, estimates),
            NumberControl(),
            time_estimate=self.time_estimate,
            bot_response=lambda: round(
                0.7 * mean(estimates) + 0.3 * DOT_COUNT + random.gauss(0, 3)
            ),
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
    label = "Graph turnover demo"

    timeline = Timeline(
        InfoPage(
            "Can a guess become a tradition? A pattern of dots will flash up "
            "for a moment. Then you’ll see some earlier estimates. Decide how "
            "many dots you saw. Your guess will help the next group.",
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
            n_generations=N_GENERATIONS,
            wait_for_networks=True,
        ),
        InfoPage(f"There were {DOT_COUNT} dots. Thanks for playing!", time_estimate=3),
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
