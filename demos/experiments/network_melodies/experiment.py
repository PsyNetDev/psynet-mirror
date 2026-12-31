import random
from collections import Counter
from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import Control, ModularPage
from psynet.page import InfoPage
from psynet.timeline import FailedValidation, Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
    undirected_edges,
)

# The white keys from middle C to the C above, as MIDI note numbers.
SCALE = [60, 62, 64, 65, 67, 69, 71, 72]
NOTE_NAMES = ["C", "D", "E", "F", "G", "A", "B", "C'"]
MELODY_LENGTH = 5
N_PLACES = 8
N_GENERATIONS = 3

# Two networks in which every place has three neighbours, so that only the
# shape differs: a ring whose opposite places are linked too, and two clusters
# of four with two links between them.
SHAPES = {
    "even": [(i, (i + 1) % 8) for i in range(8)] + [(i, i + 4) for i in range(4)],
    "clustered": [
        *[(0, 2), (0, 3), (1, 2), (1, 3), (2, 3)],
        *[(4, 6), (4, 7), (5, 6), (5, 7), (6, 7)],
        *[(0, 4), (1, 5)],
    ],
}
POPULATIONS = [
    {
        "vertices": list(range(N_PLACES)),
        "edges": undirected_edges(pairs),
        "label": label,
    }
    for label, pairs in SHAPES.items()
]


def get_timeline():
    return Timeline(
        InfoPage(
            Markup(
                "<p>You'll hear four short melodies, passed on by people like "
                "you. Choose your favourite, then play it back from memory on a "
                "keyboard.</p>"
            ),
            time_estimate=5,
        ),
        GraphChainTrialMaker(
            id_="melodies",
            node_class=MelodyNode,
            trial_class=MelodyTrial,
            network_structure=POPULATIONS,
            chain_type="across",
            # One trial each, so that what a participant heard reaches other
            # places only through the melody they play.
            expected_trials_per_participant=1,
            max_trials_per_participant=1,
            chains_per_participant=1,
            trials_per_node=1,
            chain_order="balanced",
            check_performance_at_end=False,
            check_performance_every_trial=False,
            recruit_mode="n_trials",
            # When every place is busy, wait for one to come free.
            wait_for_networks=True,
            n_generations=N_GENERATIONS,
        ),
        InfoPage("Thank you, you finished the experiment!", time_estimate=0),
    )


class MelodyNode(GraphChainNode):
    """A place's current melody, as MIDI note numbers."""

    @staticmethod
    def generate_class_seed(vertex=None):
        # The same melody at the same place in both networks, as in the study.
        return random.Random(vertex).choices(SCALE, k=MELODY_LENGTH)

    def summarize_trials(self, trials: list, experiment, participant):
        return trials[0].answer["melody"]


class MelodyTrial(GraphChainTrial):
    """Choose a favourite among the place's melody and its neighbours', then play it from memory."""

    accumulate_answers = True
    time_estimate = 40

    def show_trial(self, experiment, participant):
        melodies = self.contents
        sources = [
            {"vertex": vertex, "label": f"Melody {i}"}
            for i, vertex in enumerate(melodies, start=1)
        ]
        return [
            ModularPage(
                "choose",
                "Listen to these melodies and choose your favourite. Next, you'll "
                "play it back from memory, so listen carefully.",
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
    label = "Melodies in networks of different shapes"

    timeline = get_timeline()

    test_n_bots = len(POPULATIONS) * N_PLACES * N_GENERATIONS

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        trial_maker = self.timeline.get_trial_maker("melodies")
        populations = {p.number: p.label for p in trial_maker.populations}
        assert sorted(populations.values()) == sorted(SHAPES)

        nodes = MelodyNode.query.filter_by(trial_maker_id="melodies").all()
        trials = Counter(t.node_id for t in MelodyTrial.query.filter_by(failed=False))
        participants = Counter(
            t.participant_id for t in MelodyTrial.query.filter_by(failed=False)
        )
        assert set(participants.values()) == {1}
        for trial in MelodyTrial.query.filter_by(failed=False):
            # Each player chose their own place's melody or a neighbour's.
            assert trial.answer["choose"] in [
                trial.node.vertex_id,
                *trial.node.incoming_vertex_ids,
            ]
        for node in nodes:
            if node.generation < N_GENERATIONS:
                assert trials[node.id] == 1
            # Every place hears three others, whatever the network's shape.
            assert len(node.incoming_contents) == 3
            if node.generation > 0:
                (trial,) = node.parent.viable_trials
                assert node.own_content == trial.answer["melody"]
