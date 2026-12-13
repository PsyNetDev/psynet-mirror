import random
from collections import Counter
from typing import List

import numpy as np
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

COLOR_OPTIONS = ["#ce4536", "#18805b", "#305fa8"]
NECKLACE_LENGTH = 9
GRID_SIZE = 3
N_POPULATIONS = 2
N_GENERATIONS = 3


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
        Additional parameters passed to :class:`~psynet.graphics.GraphicObject`.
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
            circles += necklace(f"necklace_{i}", x=46, y=40 + 72 * i, coloring=coloring)
        super().__init__(
            label,
            prompt=GraphicPrompt(
                text=prompt,
                dimensions=[460, 8 + 72 * len(necklace_states)],
                viewport_width=0.9,
                max_viewport_height=0.52,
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
                dimensions=[460, 120],
                viewport_width=0.9,
                max_viewport_height=0.18,
                frames=[
                    Frame(
                        necklace(
                            "necklace",
                            x=46,
                            y=60,
                            coloring=necklace_state,
                            interactive=True,
                        )
                    )
                ],
            ),
            time_estimate=10,
            bot_response=random_necklace,
        )

    def format_answer(self, raw_answer, **kwargs):
        chosen_state = [None for _ in range(len(raw_answer.keys()))]
        for key in raw_answer.keys():
            idx = int(key.split("_")[2])
            chosen_state[idx] = raw_answer[key]["color_index"]
        return chosen_state


def random_necklace():
    """Return a necklace with a random color on each bead."""
    return [random.randrange(len(COLOR_OPTIONS)) for _ in range(NECKLACE_LENGTH)]


def necklace(necklace_id, x, y, coloring, interactive=False):
    """Return a row of circles, one per bead, colored by ``coloring``."""
    return [
        NecklaceCircle(
            id_=f"{necklace_id}_circle_{i}",
            x=x + 46 * i,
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
            prompt="Pick a necklace for your village. Tap a bead in your favourite row and remember the pattern.",
            necklace_states=list(self.contents.values()),
        )

        page_2 = NecklaceInteractivePage(
            label="reproduce",
            prompt="Recreate the pattern from memory. Tap each bead to cycle through red, green and blue.",
            necklace_state=random_necklace(),
        )

        return [page_1, page_2]


class CustomNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return random_necklace()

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
            "You’re a travelling bead maker. At each of three villages, "
            "choose a pattern from the local necklaces and those of nearby "
            "villages. Then make a copy from memory. Your version becomes "
            "part of the tradition the next bead makers inherit.",
            time_estimate=10,
        ),
        GraphChainTrialMaker(
            id_="graph_demo",
            trial_class=CustomTrial,
            node_class=CustomNode,
            # Independent copies of the grid; each participant stays in one.
            network_structure=[grid(GRID_SIZE)] * N_POPULATIONS,
            n_generations=N_GENERATIONS,
            expected_trials_per_participant=GRID_SIZE,
            max_trials_per_participant=GRID_SIZE,
            chains_per_participant=None,
            trials_per_node=1,
            chain_order="balanced",
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            target_n_participants=None,
            max_trials_per_block=1,
            # Each participant takes one column of the grid, a vertex from
            # each row, which max_trials_per_block=1 keeps to one per row.
            choose_participant_group=lambda participant: (
                f"col_{participant.id % GRID_SIZE}"
            ),
        ),
        InfoPage("Thank you for passing on the necklace patterns!", time_estimate=0),
    )

    test_n_bots = GRID_SIZE**2 * N_POPULATIONS

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        populations = Counter(
            trial.node.population for trial in CustomTrial.query.filter_by(failed=False)
        )
        # Every chain of every population took a trial at each generation.
        assert populations == {
            p: GRID_SIZE**2 * N_GENERATIONS for p in range(N_POPULATIONS)
        }
        for node in CustomNode.query.filter_by(has_output=True):
            assert len(node.output) == NECKLACE_LENGTH

    def test_check_bot(self, bot: Bot, **kwargs):
        assert len(bot.alive_trials) == GRID_SIZE

        expected_group = f"col_{bot.id % GRID_SIZE}"
        assert bot.module_states["graph_demo"][-1].participant_group == expected_group
        for trial in bot.alive_trials:
            assert trial.participant_group == expected_group
        assert len({trial.node.population for trial in bot.alive_trials}) == 1
