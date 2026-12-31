import random
from collections import Counter
from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import ModularPage, PushButtonControl, TextControl
from psynet.page import InfoPage
from psynet.timeline import PageMaker, Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainTrial,
    GraphChainTrialMaker,
    lattice,
)

# A 3 x 3 grid that wraps around, so every place has four neighbours, for three
# generations. The study used 5 x 5 for 25.
NETWORK = lattice(3, 3, wrap=True)
N_GENERATIONS = 3
MIN_WORDS, MAX_WORDS = 15, 80

# Each place starts with its own version of one story.
FIRST_STORIES = [
    "Mina opened the old piano to find out why one key made no sound. Behind it "
    "lay a folded map of her street, with a red cross on the house next door. "
    "Nobody had lived there for years, but tonight the lights were on.",
    "One key of the piano had never worked. When Mina finally lifted the lid, she "
    "found a map under the strings, and a red cross marked the empty house next "
    "door. That evening, someone was at its window.",
    "On the night of the storm, a piano key fell silent. Mina reached inside and "
    "pulled out a map of her own street. The house next door, empty for years, was "
    "marked with a cross, and its door stood open.",
    "The piano tuner left in a hurry, saying only that something was stuck inside. "
    "Mina looked, and found a map with a red cross on the house next door. She had "
    "always been told that nobody lived there.",
    "Her grandmother had warned Mina never to open the piano. But one key was "
    "silent, so she did. A folded map fell out, with a cross on the empty house "
    "next door. Its lights came on as she read.",
    "Hidden behind a silent piano key, a map had waited for sixty years. Mina "
    "unfolded it on the floor. The red cross was on the house next door, where "
    "nobody lived, and where somebody had just lit a candle.",
    "It began with a missing note. Mina took the piano apart to look for it and "
    "found a map of her street instead. A red cross marked the empty house next "
    "door, and through the wall she heard the note.",
    "Every evening Mina played the same tune, and every evening one key stayed "
    "silent. Behind it she found a map, with a cross on the empty house next door. "
    "That night, somebody there played the tune back.",
    "Why would anyone hide a map in a piano? Mina found it behind a key that made "
    "no sound. A red cross marked the house next door. It had been empty for "
    "years, but there were fresh footprints on the path.",
]
STORY_STYLE = (
    "width: 100%; max-width: 40rem; text-align: left; font-weight: normal; "
    "color: #222; background: white"
)
# Close up the space around the text box.
LESS_SPACE = "#text-input-container { padding: 0 0 8px } .vspace { display: none }"


# A turn is choosing one of the stories and writing the next one. The task's
# words and rules are kept apart from the pages, which only show them.
CHOOSE = "Tap the story you like best."
WRITE = (
    "Creatively elaborate on this story, adding your own details and ideas. Write "
    f"the whole story, in {MIN_WORDS} to {MAX_WORDS} words. The next people will "
    "read your version."
)


class StoryNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return FIRST_STORIES[vertex]

    def summarize_trials(self, trials, experiment, participant):
        (trial,) = trials
        return trial.answer["story"].strip()


class StoryTrial(GraphChainTrial):
    accumulate_answers = True
    time_estimate = 180

    def show_trial(self, experiment, participant):
        # The last stories from this place and its neighbours, by place.
        stories = self.contents
        return [
            self.choose_page(stories),
            # A PageMaker waits for the choice before making the page.
            PageMaker(
                lambda participant: self.write_page(
                    stories[int(participant.answer["choice"])]
                ),
                time_estimate=120,
            ),
        ]

    def choose_page(self, stories):
        return ModularPage(
            "choice",
            CHOOSE,
            PushButtonControl(
                choices=list(stories),
                labels=list(stories.values()),
                style=STORY_STYLE,
            ),
            time_estimate=60,
            bot_response=lambda: bot_choice(stories),
        )

    def write_page(self, story):
        return ModularPage(
            "story",
            Markup(
                '<blockquote class="border-start border-3 ps-3">{}</blockquote>'
                "<p>{}</p>"
            ).format(story, WRITE),
            TextControl(one_line=False, width="100%", height="12rem"),
            css=[LESS_SPACE],
            js_page_modules=["/static/word-count.js"],
            page_config={"minWords": MIN_WORDS, "maxWords": MAX_WORDS},
            time_estimate=120,
            validate=check_length,
            bot_response=lambda: bot_story(story),
        )


def check_length(answer):
    """Return what is wrong with the length of a story, or ``None``."""
    n_words = len(answer.split())
    if n_words < MIN_WORDS:
        return f"Your story has {n_words} words. Please write at least {MIN_WORDS}."
    if n_words > MAX_WORDS:
        return f"Your story has {n_words} words. Please keep it to {MAX_WORDS}."
    return None


BOT_SENTENCES = [
    "A dog began to bark.",
    "She knocked, and the door opened by itself.",
    "Somebody inside was playing the missing note.",
]


def bot_choice(stories):
    """Return the place whose story a bot builds on."""
    return random.choice(list(stories))


def bot_story(story):
    """Return a bot's version of a story, with a new last sentence."""
    return f"{beginning(story)}. {random.choice(BOT_SENTENCES)}"


def beginning(story):
    """Return a story without its last sentence."""
    return story.rsplit(". ", 1)[0]


class StoryTrialMaker(GraphChainTrialMaker):
    # Writers have 15 minutes, as in the study. After that their trial fails and
    # somebody else is given the place.
    response_timeout_sec = 15 * 60


class Exp(psynet.experiment.Experiment):
    label = "Stories in a network"

    timeline = Timeline(
        InfoPage(
            "You will read five short stories, then write your own version of "
            "the one you like best. Other people will build on what you write.",
            time_estimate=5,
        ),
        StoryTrialMaker(
            id_="stories",
            node_class=StoryNode,
            trial_class=StoryTrial,
            network_structure=NETWORK,
            chain_type="across",
            # Each person writes once, so stories travel only along the links.
            expected_trials_per_participant=1,
            max_trials_per_participant=1,
            chains_per_participant=None,
            trials_per_node=1,
            n_generations=N_GENERATIONS,
            recruit_mode="n_trials",
            # When every place is busy, wait for one to come free.
            wait_for_networks=True,
            check_performance_at_end=False,
            check_performance_every_trial=False,
        ),
    )

    test_n_bots = len(NETWORK["vertices"]) * N_GENERATIONS

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        trials = StoryTrial.query.filter_by(failed=False).all()
        # Each person wrote one story, and each place got one per generation.
        assert Counter(t.participant_id for t in trials) == {b.id: 1 for b in bots}
        assert Counter((t.node.vertex_id, t.node.generation) for t in trials) == {
            (v, g): 1 for v in NETWORK["vertices"] for g in range(N_GENERATIONS)
        }
        nodes = {(n.vertex_id, n.generation): n for n in StoryNode.query.all()}
        for (vertex, generation), node in nodes.items():
            if generation == 0:
                assert node.own_content == FIRST_STORIES[vertex]
                assert len(node.contents) == 5
            else:
                # People read the last stories from their place and its neighbours.
                assert node.contents == {
                    v: nodes[v, generation - 1].output
                    for v in [vertex, *node.incoming_vertex_ids]
                }
        for trial in trials:
            chosen = trial.contents[int(trial.answer["choice"])]
            assert trial.node.output == trial.answer["story"]
            assert trial.node.output.startswith(beginning(chosen))
