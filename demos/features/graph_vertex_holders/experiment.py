from collections import Counter
from statistics import mean
from typing import List

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import ModularPage, NumberControl
from psynet.page import InfoPage
from psynet.sync import SimpleGrouper
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainPopulation,
    GraphChainTrial,
    undirected_edges,
)
from psynet.trial.held_graph import HeldGraphChainTrialMaker

GROUP_SIZE = 3
N_GROUPS = 2
# Rounds 0 to 2 take answers; generation 3 holds the final estimates.
N_GENERATIONS = 3
# Four people on a ring. Groups have three members, so one vertex is empty
# and keeps its starting estimate, which its neighbours still see.
NETWORK = {
    "vertices": [0, 1, 2, 3],
    "edges": undirected_edges([(0, 1), (1, 2), (2, 3), (3, 0)]),
}
EMPTY_VERTEX = 3
STARTING_ESTIMATES = {0: 10, 1: 30, 2: 50, 3: 70}


class EstimateNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return STARTING_ESTIMATES[vertex]

    def content_without_responses(self, experiment):
        # An estimate is a state: someone who doesn't answer still holds it.
        return self.own_content


class EstimateTrial(GraphChainTrial):
    time_estimate = 10

    def show_trial(self, experiment, participant):
        neighbours = list(self.incoming_contents.values())
        return ModularPage(
            "estimate",
            f"Your estimate last round was {self.own_content}. Your neighbours "
            f"said {' and '.join(str(n) for n in neighbours)}. What is your "
            "estimate now?",
            NumberControl(),
            time_estimate=self.time_estimate,
            bot_response=lambda: round(mean([self.own_content, *neighbours])),
        )


class Exp(psynet.experiment.Experiment):
    label = "Graph chain vertex holders demo"
    test_n_bots = GROUP_SIZE * N_GROUPS
    test_mode = "parallel"

    timeline = Timeline(
        InfoPage(
            "You'll play several rounds with the same group. Each round, you "
            "see your own last estimate and your neighbours', and give a new one.",
            time_estimate=5,
        ),
        SimpleGrouper(
            group_type="society",
            initial_group_size=GROUP_SIZE,
            quorum=1,
            below_quorum="continue_without_group",
        ),
        HeldGraphChainTrialMaker(
            id_="estimates",
            node_class=EstimateNode,
            trial_class=EstimateTrial,
            network_structure=NETWORK,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            n_generations=N_GENERATIONS,
            sync_group_type="society",
        ),
        InfoPage("You finished the experiment!", time_estimate=0),
    )

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        populations = GraphChainPopulation.query.filter_by(
            trial_maker_id="estimates"
        ).all()
        # Each group is its own population.
        assert len({p.sync_group_id for p in populations}) == N_GROUPS
        assert sorted(p.number for p in populations) == list(range(N_GROUPS))

        trials = EstimateTrial.query.filter_by(failed=False).all()
        # Every member answers one vertex in every round, keeping their vertex.
        vertices = {}
        for trial in trials:
            vertices.setdefault(trial.participant_id, set()).add(
                (trial.node.population, trial.node.vertex_id)
            )
        assert len(vertices) == len(bots)
        assert all(len(s) == 1 for s in vertices.values())
        assert Counter(t.participant_id for t in trials) == {
            bot.id: N_GENERATIONS for bot in bots
        }

        for population in populations:
            nodes = {
                (n.degree, n.vertex_id): n
                for n in EstimateNode.query.filter_by(population=population.number)
            }
            # Every vertex grew every round, in lockstep.
            assert set(nodes) == {
                (g, v) for g in range(N_GENERATIONS + 1) for v in NETWORK["vertices"]
            }
            for (generation, vertex), node in nodes.items():
                if generation == N_GENERATIONS:
                    continue
                child = nodes[(generation + 1, vertex)]
                if vertex == EMPTY_VERTEX:
                    # Nobody holds it, so it keeps its estimate, and says so.
                    assert node.output_without_responses
                    assert child.own_content == STARTING_ESTIMATES[EMPTY_VERTEX]
                else:
                    (trial,) = node.viable_trials
                    assert not node.output_without_responses
                    assert child.own_content == trial.answer
