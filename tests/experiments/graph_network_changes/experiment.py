"""
A graph chain whose network changes on a fixed schedule.

``plan_generation`` adds a row to a grid and then removes a corner, and
``wait_for_previous_generation=False`` lets each vertex run ahead. Each trial
has several pages, one of them made from an earlier answer.
"""

import random
from collections import defaultdict
from typing import List

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import ModularPage, PushButtonControl
from psynet.timeline import PageMaker, Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
    lattice,
    undirected_edges,
)

# A 2 x 2 grid:
#
#   0 - 1
#   |   |
#   2 - 3
INITIAL_NETWORK = lattice(2, 2)
# Each node's content is a list with one word from each set.
CHOICES = [["Boat", "Coat", "Goat"], ["Light", "Night", "Right"]]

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


class WordsNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return [random.choice(words) for words in CHOICES]

    def summarize_trials(self, trials, experiment, participant):
        (trial,) = trials
        return trial.final_words


class WordsTrial(GraphChainTrial):
    accumulate_answers = True
    time_estimate = 20

    def show_trial(self, experiment, participant):
        pages = []
        for i in range(len(CHOICES)):
            pages += [self.first_choice(i), self.final_choice(i)]
        return pages

    def first_choice(self, i):
        return self.word_page(f"first_{i}", i, "Choose a word.")

    def final_choice(self, i):
        earlier = [words[i] for words in self.contents.values()]
        # A PageMaker waits for the first answer before making the page.
        return PageMaker(
            lambda participant: self.word_page(
                f"final_{i}",
                i,
                f"You chose {participant.answer[f'first_{i}']}. "
                f"Earlier choices: {', '.join(earlier)}. Choose again.",
            ),
            time_estimate=5,
        )

    def word_page(self, label, i, text):
        return ModularPage(
            label,
            text,
            PushButtonControl(CHOICES[i]),
            time_estimate=5,
            bot_response=lambda: random.choice(CHOICES[i]),
        )

    @property
    def final_words(self):
        return [self.answer[f"final_{i}"] for i in range(len(CHOICES))]


class GrowingGridTrialMaker(GraphChainTrialMaker):
    def plan_generation(self, experiment, population, generation):
        return CHANGES.get(generation)


class Exp(psynet.experiment.Experiment):
    label = "Graph network changes"

    timeline = Timeline(
        GrowingGridTrialMaker(
            id_="growing_grid",
            node_class=WordsNode,
            trial_class=WordsTrial,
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
    )

    test_n_bots = sum(len(v) for v in EXPECTED_TRIAL_VERTICES.values())

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        assert all(len(bot.alive_trials) == 1 for bot in bots)

        trial_vertices = defaultdict(list)
        for trial in WordsTrial.query.filter_by(failed=False).all():
            assert trial.node.output == trial.final_words
            trial_vertices[trial.node.generation].append(trial.node.vertex_id)
        assert {g: sorted(v) for g, v in trial_vertices.items()} == (
            EXPECTED_TRIAL_VERTICES
        )

        nodes = {
            (node.vertex_id, node.generation): node
            for node in WordsNode.query.filter_by(trial_maker_id="growing_grid").all()
        }
        # Every node was built from the neighbours that its generation's
        # network gives it, and from what they passed on.
        for (vertex, generation), node in nodes.items():
            assert list(node.incoming_contents) == node.incoming_vertex_ids
            if generation > 0:
                for source, words in node.incoming_contents.items():
                    assert words == nodes[source, generation - 1].output

        # The new row starts from the row above; its edges from each other
        # apply from the next generation.
        assert nodes[4, 2].incoming_vertex_ids == [2]
        assert nodes[4, 3].incoming_vertex_ids == [2, 5]
        # Vertex 0's last trials still feed its neighbours at generation 3.
        assert nodes[1, 3].incoming_vertex_ids == [0, 3]
        assert nodes[1, 4].incoming_vertex_ids == [3]
