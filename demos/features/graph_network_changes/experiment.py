import random
from collections import defaultdict
from statistics import mean
from typing import List

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import ModularPage, NumberControl
from psynet.page import InfoPage
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
)
from psynet.utils import get_logger

logger = get_logger()


def both_ways(*pairs):
    """Return edges in both directions between each pair of vertices."""
    return [
        {"origin": origin, "target": target}
        for a, b in pairs
        for origin, target in [(a, b), (b, a)]
    ]


# A 2 x 2 grid:
#
#   0 - 1
#   |   |
#   2 - 3
INITIAL_NETWORK = {
    "vertices": [0, 1, 2, 3],
    "edges": both_ways((0, 1), (0, 2), (1, 3), (2, 3)),
}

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
        "add_edges": both_ways((2, 4), (3, 5), (4, 5)),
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


class AverageNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return random.randint(0, 100)


class AverageTrial(GraphChainTrial):
    time_estimate = 5

    def show_trial(self, experiment, participant):
        numbers = [item["content"] for item in self.definition]
        return ModularPage(
            "average",
            "Enter the average of these numbers, rounded to a whole number: "
            + ", ".join(str(n) for n in numbers),
            NumberControl(),
            time_estimate=self.time_estimate,
            bot_response=round(mean(numbers)),
        )


class GrowingGridTrialMaker(GraphChainTrialMaker):
    def plan_generation(self, experiment, generation):
        return CHANGES.get(generation)


class Exp(psynet.experiment.Experiment):
    label = "Graph network changes demo"

    timeline = Timeline(
        InfoPage(
            "Each participant sees the numbers from one place on a small grid "
            "and from its neighbours, and enters their average. The grid "
            "grows a row and then loses a corner as the generations go by.",
            time_estimate=5,
        ),
        GrowingGridTrialMaker(
            id_="growing_grid",
            node_class=AverageNode,
            trial_class=AverageTrial,
            network_structure=INITIAL_NETWORK,
            chain_type="across",
            expected_trials_per_participant=1,
            max_trials_per_participant=1,
            chains_per_participant=None,
            trials_per_node=1,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            max_nodes_per_chain=4,
            wait_for_networks=True,
        ),
        InfoPage("You finished the experiment!", time_estimate=0),
    )

    test_n_bots = sum(len(v) for v in EXPECTED_TRIAL_VERTICES.values())

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        assert all(len(bot.alive_trials) == 1 for bot in bots)

        trial_vertices = defaultdict(list)
        for trial in AverageTrial.query.filter_by(failed=False).all():
            trial_vertices[trial.node.degree].append(trial.node.vertex_id)
        assert {g: sorted(v) for g, v in trial_vertices.items()} == (
            EXPECTED_TRIAL_VERTICES
        )

        # Every node was built from the neighbours that its generation's
        # network gives it.
        nodes = AverageNode.query.filter_by(trial_maker_id="growing_grid").all()
        for node in nodes:
            shown = [s["vertex_id"] for s in node.definition if not s["is_center"]]
            assert shown == node.incoming_vertex_ids, (node.degree, node.vertex_id)

        sources = {
            (node.vertex_id, node.degree): node.incoming_vertex_ids for node in nodes
        }
        # The new row starts from the row above; its edges from each other
        # apply from the next generation.
        assert sources[(4, 2)] == [2]
        assert sources[(4, 3)] == [2, 5]
        # Vertex 0's last trials still feed its neighbours at generation 3.
        assert sources[(1, 3)] == [0, 3]
        assert sources[(1, 4)] == [3]
