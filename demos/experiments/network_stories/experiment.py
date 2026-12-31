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

# A 3 x 3 grid for three generations. The study used 5 x 5 for 25.
NETWORK = lattice(3, 3)
N_GENERATIONS = 3
MIN_WORDS, MAX_WORDS = 15, 80

# Every place in the network starts from the same story.
FIRST_STORY = (
    "Mina opened the old piano to find out why one key made no sound. Behind it "
    "lay a folded map of her own street, with a red cross on the house next door. "
    "Nobody had lived there for years, but tonight the lights were on."
)
STORY_STYLE = (
    "width: 100%; max-width: 40rem; text-align: left; color: #222; background: white"
)


class StoryNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return FIRST_STORY

    def summarize_trials(self, trials, experiment, participant):
        (trial,) = trials
        return trial.answer["story"].strip()


class StoryTrial(GraphChainTrial):
    accumulate_answers = True
    time_estimate = 180

    @property
    def stories(self):
        """The last stories from this place and its neighbours, without repeats."""
        return list(dict.fromkeys(self.contents.values()))

    def show_trial(self, experiment, participant):
        return [
            self.choose_page(),
            # A PageMaker waits for the choice before making the page.
            PageMaker(
                lambda participant: self.write_page(
                    self.stories[int(participant.answer["choice"])]
                ),
                time_estimate=120,
            ),
        ]

    def choose_page(self):
        return ModularPage(
            "choice",
            "Tap the story you would like to build on.",
            PushButtonControl(
                choices=list(range(len(self.stories))),
                labels=self.stories,
                style=STORY_STYLE,
            ),
            time_estimate=60,
            bot_response=lambda: random.randrange(len(self.stories)),
        )

    def write_page(self, story):
        return ModularPage(
            "story",
            Markup(
                '<blockquote class="border-start border-3 ps-3">{}</blockquote>'
                "<p>Creatively elaborate on this story, adding your own details "
                "and ideas. Write the whole story, in {} to {} words. The next "
                "people will read your version.</p>"
            ).format(story, MIN_WORDS, MAX_WORDS),
            TextControl(one_line=False, width="100%", height="12rem"),
            time_estimate=120,
            validate=check_length,
            bot_response=lambda: new_ending(story),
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


def new_ending(story):
    """A bot's version of a story, with a new last sentence."""
    return f"{beginning(story)}. {random.choice(BOT_SENTENCES)}"


def beginning(story):
    """Return a story without its last sentence."""
    return story.rsplit(". ", 1)[0]


class Exp(psynet.experiment.Experiment):
    label = "Stories in a network"

    timeline = Timeline(
        InfoPage(
            "You will read one or more short stories, then write your own "
            "version of the one you like best. Other people will build on what "
            "you write.",
            time_estimate=5,
        ),
        GraphChainTrialMaker(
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
        InfoPage("Thank you for taking part!", time_estimate=0),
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
                assert set(node.contents.values()) == {FIRST_STORY}
            else:
                # People read the last stories from their place and its neighbours.
                assert node.contents == {
                    v: nodes[v, generation - 1].output
                    for v in [vertex, *node.incoming_vertex_ids]
                }
        for trial in trials:
            chosen = trial.stories[int(trial.answer["choice"])]
            assert trial.node.output == trial.answer["story"]
            assert trial.node.output.startswith(beginning(chosen))
