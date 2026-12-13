import random
from collections import defaultdict
from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import ModularPage, PushButtonControl
from psynet.page import InfoPage
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
    lattice,
    undirected_edges,
)
from psynet.utils import get_logger

logger = get_logger()

# A 2 x 2 grid:
#
#   0 - 1
#   |   |
#   2 - 3
INITIAL_NETWORK = lattice(2, 2)
STATIONS = [
    ("Harbour", "A bank of dark clouds is moving in from the sea."),
    ("Cliffs", "The wind has picked up, but the horizon is clear."),
    ("Orchard", "The air feels heavy and the leaves are still."),
    ("Mill", "The sun is breaking through a layer of grey cloud."),
    ("Meadow", "Tall clouds are building over the hills."),
    ("Lake", "The morning mist has lifted and the sky is bright."),
]
FORECASTS = ["Rain", "No rain"]

# From generation 2 the grid gains a third row, and from generation 3 it loses
# its top-left corner:
#
#   generation 2      generation 3
#   0 - 1                 1
#   |   |                 |
#   2 - 3             2 - 3
#   |   |             |   |
#   4 - 5             4 - 5
CHANGES = {
    2: {
        "add_vertices": [4, 5],
        "add_edges": undirected_edges([(2, 4), (3, 5), (4, 5)]),
    },
    3: {"remove_vertices": [0]},
}

# The vertices that take trials at each generation. Vertex 0 ends with a final
# node at generation 3, which takes no trials.
EXPECTED_TRIAL_VERTICES = {
    0: [0, 1, 2, 3],
    1: [0, 1, 2, 3],
    2: [0, 1, 2, 3, 4, 5],
    3: [1, 2, 3, 4, 5],
}


class ForecastNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        # Start with conflicting forecasts.
        return FORECASTS[vertex % 2]


class ForecastTrial(GraphChainTrial):
    time_estimate = 10

    def show_trial(self, experiment, participant):
        station, observation = STATIONS[self.node.vertex_id]
        forecasts = Markup("").join(
            Markup(
                '<div class="d-flex justify-content-between border-bottom py-2">'
                "<span>{}</span><strong>{}</strong></div>"
            ).format(STATIONS[vertex][0], forecast)
            for vertex, forecast in self.contents.items()
        )
        return ModularPage(
            "forecast",
            Markup(
                "<h3>Will it rain in town before sunset?</h3>"
                "<p><strong>From the {}:</strong> {}</p>"
                '<p class="mb-0">Earlier forecasts for town</p>'
                '<div class="mx-auto mb-3" style="max-width: 18rem">{}</div>'
            ).format(station, observation, forecasts),
            PushButtonControl(FORECASTS, arrange_vertically=False),
            time_estimate=self.time_estimate,
            bot_response=lambda: random.choice(list(self.contents.values())),
        )


class GrowingGridTrialMaker(GraphChainTrialMaker):
    def plan_generation(self, experiment, population, generation):
        return CHANGES.get(generation)


class Exp(psynet.experiment.Experiment):
    label = "Graph network changes demo"

    timeline = Timeline(
        InfoPage(
            "The town is planning an outdoor concert. Will it rain before sunset? "
            "Use what you see at your weather station and the earlier forecasts "
            "to make your call. Your forecast will go to the next forecasters "
            "at your station and nearby stations.",
            time_estimate=10,
        ),
        GrowingGridTrialMaker(
            id_="growing_grid",
            node_class=ForecastNode,
            trial_class=ForecastTrial,
            network_structure=INITIAL_NETWORK,
            chain_type="across",
            expected_trials_per_participant=1,
            max_trials_per_participant=1,
            chains_per_participant=None,
            trials_per_node=1,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            n_generations=4,
            wait_for_networks=True,
            # The changes are fixed in advance, so each generation can start
            # without waiting for the whole previous one.
            wait_for_previous_generation=False,
        ),
        InfoPage("Thank you. Your station’s forecast is in.", time_estimate=0),
    )

    test_n_bots = sum(len(v) for v in EXPECTED_TRIAL_VERTICES.values())

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        assert all(len(bot.alive_trials) == 1 for bot in bots)

        trial_vertices = defaultdict(list)
        for trial in ForecastTrial.query.filter_by(failed=False).all():
            assert trial.answer in FORECASTS
            trial_vertices[trial.node.generation].append(trial.node.vertex_id)
        assert {g: sorted(v) for g, v in trial_vertices.items()} == (
            EXPECTED_TRIAL_VERTICES
        )

        # Every node was built from the neighbours that its generation's
        # network gives it.
        nodes = ForecastNode.query.filter_by(trial_maker_id="growing_grid").all()
        for node in nodes:
            assert list(node.incoming_contents) == node.incoming_vertex_ids, (
                node.generation,
                node.vertex_id,
            )

        sources = {
            (node.vertex_id, node.generation): node.incoming_vertex_ids
            for node in nodes
        }
        # The new row starts from the row above; its edges from each other
        # apply from the next generation.
        assert sources[(4, 2)] == [2]
        assert sources[(4, 3)] == [2, 5]
        # Vertex 0's last trials still feed its neighbours at generation 3.
        assert sources[(1, 3)] == [0, 3]
        assert sources[(1, 4)] == [3]
