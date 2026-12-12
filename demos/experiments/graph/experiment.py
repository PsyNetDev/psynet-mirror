import random
from collections import Counter
from typing import List

import numpy as np
from markupsafe import Markup
from scipy import stats

import psynet.experiment
from psynet.bot import Bot
from psynet.consent import MainConsent
from psynet.graphics import Circle, Frame, GraphicPrompt
from psynet.modular_page import ModularPage
from psynet.page import InfoPage
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
    lattice,
)
from psynet.utils import get_logger

logger = get_logger()


COLOR_OPTIONS = ["red", "green", "blue"]
NECKLACE_LENGTH = 9
N_POPULATIONS = 2


class NecklaceCircle(Circle):
    """
    A Necklace circle object.

    Parameters
    ----------

    id_
        A unique identifier for the object.

    x
        x coordinate.

    y
        y coordinate.

    radius
        The circle's radius.

    **kwargs
        Additional parameters passed to :class:`~psynet.graphic.GraphicObject`.
    """

    def __init__(
        self,
        id_: str,
        x: int,
        y: int,
        radius: int,
        color_options: List[str],
        initial_color: int,
        interactive: bool,
        **kwargs,
    ):
        self.color_options = color_options
        self.initial_color = initial_color
        self.interactive = interactive
        super().__init__(id_, x, y, radius, click_to_answer=not interactive, **kwargs)

    @property
    def js_init(self):
        return [
            *super().js_init,
            f"""
            let initial_color = {self.initial_color};
            let color_options = {self.color_options};
            this.raphael.attr({{"stroke": color_options[initial_color], "fill": color_options[initial_color]}});

            if (psynet.response.staged.rawAnswer == undefined) {{
                psynet.response.staged.rawAnswer = {{}};
            }}

            let stage_color = function(index, circle_id) {{
                psynet.response.staged.rawAnswer[circle_id] = {{
                    color_index: index,
                    color_value: color_options[index]
                }};
            }};

            stage_color(initial_color, "{self.id}");

            this.raphael.click(function () {{
                if ("{self.interactive}" == "True") {{
                    let currentColor = this.attrs.fill;
                    let targetIdx = (color_options.findIndex(element => element == currentColor) + 1) % color_options.length
                    this.attr({{"stroke": color_options[targetIdx], "fill": color_options[targetIdx]}});
                    stage_color(targetIdx, "{self.id}");
                }}
            }});
            """,
        ]


class NecklaceNAFCPage(ModularPage):
    """Show several necklaces and let the participant click the one they like most."""

    def __init__(self, label: str, prompt: str, necklace_states: List[List[int]]):
        circles = []
        for i, coloring in enumerate(necklace_states):
            circles += necklace(
                f"necklace_{i}", x=150, y=100 + 75 * i, coloring=coloring
            )
        super().__init__(
            label,
            prompt=GraphicPrompt(
                text=prompt,
                dimensions=[640, 480],
                viewport_width=0.7,
                frames=[Frame(circles, activate_control_submit=False)],
                prevent_control_submit=True,
            ),
            time_estimate=10,
            bot_response=lambda: random.choice(range(len(necklace_states))),
        )

    def format_answer(self, raw_answer, **kwargs):
        return int(raw_answer["clicked_object"].split("_")[1])


class NecklaceInteractivePage(ModularPage):
    """Let the participant recolor a necklace by clicking its circles."""

    def __init__(self, label: str, prompt: str, necklace_state: List[int]):
        super().__init__(
            label,
            prompt=GraphicPrompt(
                text=prompt,
                dimensions=[640, 480],
                viewport_width=0.7,
                frames=[
                    Frame(
                        necklace(
                            "necklace",
                            x=140,
                            y=150,
                            coloring=necklace_state,
                            interactive=True,
                        )
                    )
                ],
            ),
            time_estimate=10,
            bot_response=lambda: random.choice(range(len(COLOR_OPTIONS))),
        )

    def format_answer(self, raw_answer, **kwargs):
        chosen_state = [None for _ in range(len(raw_answer.keys()))]
        for key in raw_answer.keys():
            idx = int(key.split("_")[2])
            chosen_state[idx] = raw_answer[key]["color_index"]
        return chosen_state


def necklace(necklace_id, x, y, coloring, interactive=False):
    """Return a row of circles, one per bead, colored by ``coloring``."""
    return [
        NecklaceCircle(
            id_=f"{necklace_id}_circle_{i}",
            x=x + 41 * i,
            y=y,
            radius=20,
            color_options=COLOR_OPTIONS,
            initial_color=color,
            interactive=interactive,
        )
        for i, color in enumerate(coloring)
    ]


class CustomTrial(GraphChainTrial):
    accumulate_answers = True
    time_estimate = 20

    def show_trial(self, experiment, participant):
        page_1 = NecklaceNAFCPage(
            label="choose",
            prompt="Choose the necklace which you like most.",
            necklace_states=list(self.contents.values()),
        )

        page_2 = NecklaceInteractivePage(
            label="reproduce",
            prompt="Recolor the present necklace like the necklace you just chose.",
            necklace_state=CustomNode.generate_class_seed(),
        )

        return [page_1, page_2]


class CustomNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return [
            random.randint(0, len(COLOR_OPTIONS) - 1) for i in range(NECKLACE_LENGTH)
        ]

    def summarize_trials(self, trials: list, experiment, participant):
        answers = np.array([trial.answer["reproduce"] for trial in trials])
        summary = stats.mode(answers)
        return summary.mode.flatten().tolist()


def grid(size):
    """A square lattice whose rows are blocks and whose columns are participant groups."""
    structure = lattice(size, size)
    structure["blocks"] = {v: f"row_{v // size}" for v in structure["vertices"]}
    structure["participant_groups"] = {
        v: f"col_{v % size}" for v in structure["vertices"]
    }
    return structure


class Exp(psynet.experiment.Experiment):
    label = "Graph demo"

    timeline = Timeline(
        MainConsent(),
        InfoPage(
            Markup(
                """
            <p>
            This experiment implements a simple task on a square lattice.
            This is done by specifying an approppriate dictionary of edges and vertices which in
            turn is passed to <code>GraphChainTrialMaker</code> through <code>network_structure</code>.
            The dictionary should take the following form:
            </p>
            <code>
            {
                "vertices": [1,2],
                "edges": [{"origin": 1, "target": 2}]
            }
            </code>
        """
            ),
            time_estimate=10,
        ),
        InfoPage(
            Markup(
                """
            The task itself consists of choosing a stimulus from one of your neighbours
            on the lattice and replicating it.
        """
            ),
            time_estimate=5,
        ),
        InfoPage("Let's begin!", time_estimate=3),
        GraphChainTrialMaker(
            id_="graph_demo",
            trial_class=CustomTrial,
            node_class=CustomNode,
            # Independent copies of the grid; each participant stays in one.
            network_structure=[grid(3)] * N_POPULATIONS,
            chain_type="across",
            n_generations=3,
            expected_trials_per_participant=3,
            max_trials_per_participant=3,
            chains_per_participant=None,
            trials_per_node=1,
            chain_order="balanced",
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            target_n_participants=None,
            max_trials_per_block=1,
            choose_participant_group=lambda participant: f"col_{participant.id % 3}",
        ),
        InfoPage("You finished the experiment!", time_estimate=0),
    )

    test_n_bots = 9 * N_POPULATIONS

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        populations = Counter(
            trial.node.population for trial in CustomTrial.query.filter_by(failed=False)
        )
        # Every chain of every population took a trial at each generation.
        assert populations == {p: 9 * 3 for p in range(N_POPULATIONS)}

    def test_check_bot(self, bot: Bot, **kwargs):
        assert len(bot.alive_trials) == 3

        expected_group = f"col_{bot.id % 3}"
        assert bot.module_states["graph_demo"][-1].participant_group == expected_group
        for trial in bot.alive_trials:
            assert trial.participant_group == expected_group
        assert len({trial.node.population for trial in bot.alive_trials}) == 1
