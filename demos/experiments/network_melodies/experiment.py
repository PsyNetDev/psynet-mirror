import random
from collections import Counter
from statistics import median_low
from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import Control, ModularPage
from psynet.page import InfoPage
from psynet.timeline import FailedValidation, Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainPopulation,
    GraphChainTrial,
    GraphChainTrialMaker,
    undirected_edges,
)

# The white keys from middle C to the C above, as MIDI note numbers.
SCALE = [60, 62, 64, 65, 67, 69, 71, 72]
NOTE_NAMES = ["C", "D", "E", "F", "G", "A", "B", "C'"]
MELODY_LENGTH = 5
VILLAGES = ["A", "B", "C", "D"]
N_GENERATIONS = 3
SINGERS_PER_MELODY = 3
TRIALS_PER_PARTICIPANT = len(VILLAGES)

# Two populations of four villages: on the ring each village hears two
# others, and in the fully connected population it hears all three.
RING = {
    "label": "ring",
    "vertices": [0, 1, 2, 3],
    "edges": undirected_edges([(0, 1), (1, 2), (2, 3), (3, 0)]),
}
FULLY_CONNECTED = {
    "label": "fully connected",
    "vertices": [0, 1, 2, 3],
    "edges": undirected_edges([(a, b) for a in range(4) for b in range(a + 1, 4)]),
}
POPULATIONS = [RING, FULLY_CONNECTED]


def get_timeline():
    return Timeline(
        InfoPage(
            Markup(
                "<p>You'll hear short melodies from a few villages, each passed "
                "down by people like you. Each time, choose your favourite, then "
                "play it back from memory on a keyboard.</p>"
            ),
            time_estimate=5,
        ),
        GraphChainTrialMaker(
            id_="melodies",
            node_class=MelodyNode,
            trial_class=MelodyTrial,
            network_structure=POPULATIONS,
            chain_type="across",
            expected_trials_per_participant=TRIALS_PER_PARTICIPANT,
            max_trials_per_participant=TRIALS_PER_PARTICIPANT,
            chains_per_participant=None,
            trials_per_node=SINGERS_PER_MELODY,
            chain_order="balanced",
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            n_generations=N_GENERATIONS,
        ),
        InfoPage("Thank you, you finished the experiment!", time_estimate=0),
    )


def random_melody():
    return [random.choice(SCALE) for _ in range(MELODY_LENGTH)]


class MelodyNode(GraphChainNode):
    """A village's current melody, as MIDI note numbers."""

    @staticmethod
    def generate_class_seed(vertex=None):
        return random_melody()

    def summarize_trials(self, trials: list, experiment, participant):
        # Each note of the next melody is the median of the players' notes.
        return [
            median_low(trial.answer["melody"][i] for trial in trials)
            for i in range(MELODY_LENGTH)
        ]


class MelodyTrial(GraphChainTrial):
    """Choose a favourite among the village's melody and its neighbours', then play it from memory."""

    accumulate_answers = True
    time_estimate = 40

    def show_trial(self, experiment, participant):
        own = VILLAGES[self.node.vertex_id]
        melodies = {self.node.vertex_id: self.own_content, **self.incoming_contents}
        sources = [
            {
                "vertex": vertex,
                "label": (
                    f"Your village, {own}"
                    if vertex == self.node.vertex_id
                    else f"Village {VILLAGES[vertex]}"
                ),
            }
            for vertex in melodies
        ]
        return [
            ModularPage(
                "choose",
                Markup(
                    f"<p>You live in village <strong>{own}</strong>. Listen to "
                    "these melodies and choose your favourite. Next, you'll play "
                    "it back from memory, so listen carefully.</p>"
                ),
                MelodyChoice(sources, melodies),
                time_estimate=20,
                bot_response=lambda: random.choice(list(melodies)),
            ),
            ModularPage(
                "melody",
                f"Play your favourite melody from memory: {MELODY_LENGTH} notes.",
                MelodyKeyboard(),
                time_estimate=20,
                bot_response=lambda participant: remembered_melody(
                    melodies[participant.answer["choose"]]
                ),
            ),
        ]


def remembered_melody(melody):
    """A bot's reproduction of a melody, with occasional slips of one step."""
    remembered = []
    for note in melody:
        if random.random() < 0.15:
            step = SCALE.index(note) + random.choice([-1, 1])
            note = SCALE[min(max(step, 0), len(SCALE) - 1)]
        remembered.append(note)
    return remembered


class MelodyChoice(Control):
    """Play each source melody, without showing it, and choose one."""

    macro = "melody_choice"
    external_template = "melody-keyboard.html"

    def __init__(self, sources, melodies):
        super().__init__()
        self.melodies = melodies
        self.config = {
            "sources": [
                {**source, "melody": melodies[source["vertex"]]} for source in sources
            ]
        }

    def get_js_page_modules(self):
        return ["/static/melody-keyboard.js"]

    def get_css_links(self):
        return ["/static/melody-keyboard.css"]

    def validate(self, response, **kwargs):
        if response.answer not in self.melodies:
            return FailedValidation("Please listen to the melodies and choose one.")
        return None


class MelodyKeyboard(Control):
    """Enter a melody on an on-screen keyboard."""

    macro = "melody_keyboard"
    external_template = "melody-keyboard.html"

    def __init__(self):
        super().__init__()
        self.config = {
            "scale": SCALE,
            "noteNames": NOTE_NAMES,
            "length": MELODY_LENGTH,
        }

    def get_js_page_modules(self):
        return ["/static/melody-keyboard.js"]

    def get_css_links(self):
        return ["/static/melody-keyboard.css"]

    def validate(self, response, **kwargs):
        melody = response.answer
        if (
            not isinstance(melody, list)
            or len(melody) != MELODY_LENGTH
            or any(note not in SCALE for note in melody)
        ):
            return FailedValidation(f"Please play exactly {MELODY_LENGTH} notes.")
        return None


class Exp(psynet.experiment.Experiment):
    label = "Melodies spreading between villages"

    timeline = get_timeline()

    test_n_bots = (
        len(POPULATIONS)
        * len(VILLAGES)
        * N_GENERATIONS
        * SINGERS_PER_MELODY
        // TRIALS_PER_PARTICIPANT
    )
    test_time_factor = 0.02

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        populations = {
            p.number: p.label
            for p in GraphChainPopulation.query.filter_by(trial_maker_id="melodies")
        }
        assert sorted(populations.values()) == ["fully connected", "ring"]

        nodes = MelodyNode.query.filter_by(trial_maker_id="melodies").all()
        trials = Counter(t.node_id for t in MelodyTrial.query.filter_by(failed=False))
        for trial in MelodyTrial.query.filter_by(failed=False):
            # Each player chose their own village's melody or a neighbour's.
            assert trial.answer["choose"] in [
                trial.node.vertex_id,
                *trial.node.incoming_vertex_ids,
            ]
        for node in nodes:
            if node.degree < N_GENERATIONS:
                assert trials[node.id] == SINGERS_PER_MELODY
            # Ring villages hear two others; fully connected ones hear three.
            expected = 2 if populations[node.population] == "ring" else 3
            assert len(node.incoming_contents) == expected
            if node.degree > 0:
                answers = [t.answer["melody"] for t in node.parent.viable_trials]
                assert node.own_content == [
                    median_low(a[i] for a in answers) for i in range(MELODY_LENGTH)
                ]
