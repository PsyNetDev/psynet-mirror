import random
from collections import defaultdict
from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import AudioPrompt, ModularPage, NullControl, PushButtonControl
from psynet.timeline import Event, PageMaker, Timeline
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
STATIONS = ["Harbour", "Cliffs", "Orchard", "Mill", "Meadow", "Lake"]
# The words to choose from for each radio message, and the word that was said.
CHOICES = [
    ["Boat", "Coat", "Goat"],
    ["Light", "Night", "Right"],
    ["Bear", "Fair", "Pear"],
    ["Hand", "Land", "Sand"],
    ["Gate", "Late", "Weight"],
    ["Sheep", "Sheet", "Ship"],
]
ACTUAL_WORDS = ["Boat", "Light", "Pear", "Sand", "Gate", "Sheep"]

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


# See static/radio.css.
LIGHT_UP_WHILE_PLAYING = {
    name: Event(
        is_triggered_by=trigger,
        js=f"document.getElementById('audio-prompt-controls').classList.{action}('playing')",
    )
    for name, trigger, action in [
        ("lightsOn", "promptStart", "add"),
        ("lightsOff", "promptEnd", "remove"),
    ]
}


def listening_page(label, text, audio, play, control, **kwargs):
    """A page whose sound plays once, when asked, before the participant can go on."""
    return ModularPage(
        label,
        AudioPrompt(f"/static/{audio}.mp3", text, controls={"Play": play}),
        control,
        start_trial_automatically=False,
        css_links=["/static/radio.css"],
        events={
            "playOnce": Event(
                is_triggered_by="promptStart",
                js="document.getElementById('audio-prompt-play').disabled = true",
            ),
            **LIGHT_UP_WHILE_PLAYING,
            "responseEnable": Event(is_triggered_by="promptEnd"),
            "submitEnable": Event(is_triggered_by="promptEnd"),
        },
        **kwargs,
    )


class LogNode(GraphChainNode):
    """A station's log: one word for each message."""

    @staticmethod
    def generate_class_seed(vertex=None):
        # The first logs are guesses.
        return [random.choice(words) for words in CHOICES]

    def summarize_trials(self, trials, experiment, participant):
        (trial,) = trials
        return trial.final_words


class ListeningTrial(GraphChainTrial):
    accumulate_answers = True
    time_estimate = 110

    def show_trial(self, experiment, participant):
        pages = []
        for i in range(len(CHOICES)):
            pages += [self.first_listen(i), self.second_listen(i)]
        return pages

    def first_listen(self, i):
        return self.message_page(
            f"first_{i}",
            i,
            Markup(
                "<h3>Which word did you hear?</h3>"
                "<p>Listen first, then give your best guess.</p>"
            ),
            "Play message",
        )

    def second_listen(self, i):
        logs = (
            self.station_logs(i)
            if self.shows_logs(i)
            else "The logs are hidden for this message. "
            "Listen again, then keep your choice or change it."
        )
        # A PageMaker waits for the first answer before making the page.
        return PageMaker(
            lambda participant: self.message_page(
                f"final_{i}",
                i,
                Markup(
                    "<h3>What will you log?</h3>"
                    "<p>You first chose <strong>{}</strong>. {}</p>"
                ).format(participant.answer[f"first_{i}"], logs),
                "Listen again",
            ),
            time_estimate=8,
        )

    def message_page(self, label, i, text, play):
        station = self.node.vertex_id
        return listening_page(
            label,
            Markup('<p class="text-muted">{} station · Message {} of {}</p>{}').format(
                STATIONS[station], i + 1, len(CHOICES), text
            ),
            f"{STATIONS[station].lower()}-{i + 1}",
            play,
            PushButtonControl(CHOICES[i], arrange_vertically=False),
            time_estimate=8,
            bot_response=lambda: random.choice(CHOICES[i]),
        )

    def shows_logs(self, i):
        """
        Hide the logs for two of the six messages.

        Listening twice may help on its own; these messages show how much.
        Every message has its turn at each station that runs for three rounds.
        """
        return (i + self.node.vertex_id + self.node.generation) % 3 != 0

    def station_logs(self, i):
        rows = Markup("").join(
            Markup(
                '<div class="d-flex justify-content-between border-bottom py-2">'
                "<span>{}{}</span><strong>{}</strong></div>"
            ).format(
                STATIONS[vertex],
                " (your station)" if vertex == self.node.vertex_id else "",
                log[i],
            )
            for vertex, log in self.contents.items()
        )
        return Markup(
            "Here’s what the stations logged before your shift. They may be "
            "wrong. Listen again, then keep your choice or change it.</p>"
            '<div class="mx-auto" style="max-width: 20rem">{}</div><p>'
        ).format(rows)

    @property
    def first_words(self):
        return [self.answer[f"first_{i}"] for i in range(len(CHOICES))]

    @property
    def final_words(self):
        return [self.answer[f"final_{i}"] for i in range(len(CHOICES))]

    def show_feedback(self, experiment, participant):
        if self.failed:
            return None
        rows = Markup("").join(
            Markup(
                "<tr><td>{}</td><td>{}</td><td>{}</td><td><strong>{}</strong></td></tr>"
            ).format(
                i + 1,
                self.first_words[i],
                self.final_words[i] + ("" if self.shows_logs(i) else "*"),
                ACTUAL_WORDS[i],
            )
            for i in range(len(CHOICES))
        )
        return ModularPage(
            "results",
            AudioPrompt(
                "/static/clear.mp3",
                Markup(
                    "<h3>What came through?</h3>"
                    "<p>You got <strong>{}</strong> of {} right on the first listen "
                    "and <strong>{}</strong> of {} in your final log.</p>"
                    '<table class="table table-sm mx-auto" style="max-width: 28rem">'
                    "<thead><tr><th>Message</th><th>First</th><th>Final</th>"
                    "<th>Actual</th></tr></thead><tbody>{}</tbody></table>"
                    "<p>* The logs were hidden for these messages. They show how much "
                    "listening twice helps on its own, without the logs. Your final "
                    "words are now in your station’s log.</p>"
                ).format(
                    n_correct(self.first_words),
                    len(CHOICES),
                    n_correct(self.final_words),
                    len(CHOICES),
                    rows,
                ),
                controls={"Play": "Play the words without static"},
            ),
            NullControl(),
            start_trial_automatically=False,
            css_links=["/static/radio.css"],
            events={
                "submitEnable": Event(is_triggered_by="pageReady"),
                **LIGHT_UP_WHILE_PLAYING,
            },
            time_estimate=14,
        )


def n_correct(words):
    return sum(word == actual for word, actual in zip(words, ACTUAL_WORDS))


class GrowingGridTrialMaker(GraphChainTrialMaker):
    def plan_generation(self, experiment, population, generation):
        return CHANGES.get(generation)


class Exp(psynet.experiment.Experiment):
    label = "Radio relay"

    timeline = Timeline(
        listening_page(
            "sound_check",
            Markup(
                "<h3>Can you hear through the static?</h3>"
                "<p>Your radio station and its neighbours picked up the same six "
                "messages, each with different interference. Every message begins "
                "“The word is…”. Can you catch what comes next?</p>"
                "<p>You’ll hear each message twice. Pick the word you hear, then "
                "listen again and choose the word for your station’s log. Before "
                "the second listen you’ll usually see what the stations have "
                "logged so far.</p>"
                "<p>Try this sample at a comfortable volume. "
                "Listen for “river”.</p>"
            ),
            "sample",
            "Play sample",
            NullControl(),
            time_estimate=20,
        ),
        GrowingGridTrialMaker(
            id_="growing_grid",
            node_class=LogNode,
            trial_class=ListeningTrial,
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
        for trial in ListeningTrial.query.filter_by(failed=False).all():
            assert trial.node.output == trial.final_words
            assert sum(trial.shows_logs(i) for i in range(len(CHOICES))) == 4
            trial_vertices[trial.node.generation].append(trial.node.vertex_id)
        assert {g: sorted(v) for g, v in trial_vertices.items()} == (
            EXPECTED_TRIAL_VERTICES
        )

        nodes = {
            (node.vertex_id, node.generation): node
            for node in LogNode.query.filter_by(trial_maker_id="growing_grid").all()
        }
        # Every node was built from the neighbours that its generation's
        # network gives it, and from what they logged.
        for (vertex, generation), node in nodes.items():
            assert list(node.incoming_contents) == node.incoming_vertex_ids
            if generation > 0:
                for source, log in node.incoming_contents.items():
                    assert log == nodes[source, generation - 1].output

        # The new row starts from the row above; its edges from each other
        # apply from the next generation.
        assert nodes[4, 2].incoming_vertex_ids == [2]
        assert nodes[4, 3].incoming_vertex_ids == [2, 5]
        # Vertex 0's last trials still feed its neighbours at generation 3.
        assert nodes[1, 3].incoming_vertex_ids == [0, 3]
        assert nodes[1, 4].incoming_vertex_ids == [3]
