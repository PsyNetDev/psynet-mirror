import random
from collections import Counter
from statistics import mean
from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.graphics import Circle, Frame, GraphicPrompt
from psynet.modular_page import ModularPage, NumberControl
from psynet.page import InfoPage
from psynet.sync import SimpleGrouper
from psynet.timeline import Timeline
from psynet.trial.graph import GraphChainNode, GraphChainTrial, ring
from psynet.trial.held_graph import HeldGraphChainTrialMaker

GROUP_SIZE = 3
N_GROUPS = 2
# Rounds 0 to 2 take answers; generation 3 holds the final estimates.
N_GENERATIONS = 3
# Four seats on a ring. Groups have three members, so one vertex is empty
# and keeps its starting estimate, which its neighbours still see.
NETWORK = ring(4)
STARTING_ESTIMATES = {0: 10, 1: 30, 2: 50, 3: 70}
DOT_COUNT = 43


def dot_prompt():
    """Show everyone the same briefly visible, non-overlapping dots."""
    rng = random.Random(27)
    cells = rng.sample(range(12 * 7), DOT_COUNT)
    dots = [
        Circle(
            f"dot_{i}",
            x=20 + 40 * (cell % 12) + rng.randint(-9, 9),
            y=20 + 40 * (cell // 12) + rng.randint(-9, 9),
            radius=8,
            attributes={"fill": "#225c91", "stroke": "none"},
        )
        for i, cell in enumerate(cells)
    ]
    return GraphicPrompt(
        text="How many dots did you see? Give your own estimate first.",
        dimensions=[480, 280],
        viewport_width=0.9,
        max_viewport_height=0.4,
        frames=[Frame(dots, duration=1.5), Frame([], activate_control_submit=True)],
        prevent_control_submit=True,
    )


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
        first = self.node.generation == 0
        return ModularPage(
            "estimate",
            dot_prompt() if first else self.revision_prompt(),
            NumberControl(),
            time_estimate=self.time_estimate,
            bot_response=lambda: (
                STARTING_ESTIMATES[self.node.vertex_id]
                if first
                else round(mean(self.contents.values()))
            ),
        )

    def revision_prompt(self):
        """Show the previous estimates, naming only people who gave one."""
        rows = []
        for vertex, node in self.incoming_nodes.items():
            if node.output_without_responses:
                source = "Carried over (no answer)"
            else:
                # Each occupied seat has one trial, even if its holder later left.
                (trial,) = node.all_trials
                name = trial.participant.pseudonym
                source = Markup("{} {}").format(name.sticker_html, name.name)
            rows.append(
                Markup(
                    '<div class="d-flex align-items-center gap-2 border-bottom py-2">'
                    '{} <strong class="ms-auto">{}</strong></div>'
                ).format(source, self.incoming_contents[vertex])
            )
        return Markup(
            "<h3>Round {} of {}</h3>"
            "<p>You estimated <strong>{} dots</strong> last round. "
            "Here are the estimates from the seats beside you.</p>"
            '<div class="mx-auto mb-3" style="max-width: 22rem">{}</div>'
            "<p>How many dots do you think there were? You can keep your estimate or change it.</p>"
        ).format(
            self.node.generation + 1,
            N_GENERATIONS,
            self.own_content,
            Markup("").join(rows),
        )


class Exp(psynet.experiment.Experiment):
    label = "Graph chain vertex holders demo"
    test_n_bots = GROUP_SIZE * N_GROUPS
    test_mode = "parallel"

    timeline = Timeline(
        InfoPage(
            "A pattern of dots will flash up just once. Estimate how many you see. "
            "Then you’ll have two chances to revise your guess using estimates "
            "from the seats beside you. Three of you sit in a circle of four. "
            "The empty seat keeps its starting estimate.",
            time_estimate=10,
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
            # Someone who stops answering leaves the group, and the rest carry on.
            sync_group_late_after=60,
            sync_group_late_action="leave_group",
        ),
        InfoPage(
            f"There were {DOT_COUNT} dots. Thank you for playing!", time_estimate=3
        ),
    )

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        trial_maker = self.timeline.get_trial_maker("estimates")
        populations = trial_maker.populations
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
            nodes = [
                trial_maker.get_nodes(g, population) for g in range(N_GENERATIONS + 1)
            ]
            # Every vertex grew every round, in lockstep.
            assert all(set(n) == set(NETWORK["vertices"]) for n in nodes)
            (empty,) = [v for v, node in nodes[0].items() if not node.viable_trials]
            for generation in range(N_GENERATIONS):
                for vertex, node in nodes[generation].items():
                    child = nodes[generation + 1][vertex]
                    if vertex == empty:
                        # Nobody holds it, so it keeps its estimate, and says so.
                        assert node.output_without_responses
                        assert child.own_content == STARTING_ESTIMATES[empty]
                    else:
                        (trial,) = node.viable_trials
                        assert not node.output_without_responses
                        assert child.own_content == trial.answer
