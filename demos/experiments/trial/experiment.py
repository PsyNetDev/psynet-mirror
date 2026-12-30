import random

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import ModularPage, PushButtonControl
from psynet.timeline import Module, Timeline, for_loop
from psynet.trial.main import Trial

WORDS = [
    "holiday",
    "exam",
    "sunrise",
    "traffic",
    "birthday",
    "homework",
]


class RateTrial(Trial):
    time_estimate = 3

    def show_trial(self, experiment, participant):
        word = self.definition["word"]

        return ModularPage(
            "rate_trial",
            Markup(
                '<p class="psynet-eyebrow">How happy is this word?</p>'
                '<p class="word">{}</p>'
            ).format(word),
            PushButtonControl(
                ["Not at all", "A little", "Very much"],
                arrange_vertically=False,
            ),
            css=[
                ".word { font-size: clamp(3rem, 14vw, 5rem); font-weight: 600; "
                "line-height: 1.1; letter-spacing: -0.03em; text-align: center; }"
            ],
        )


word_ratings = Module(
    "word_ratings",
    # Randomly sample three words from the word list.
    for_loop(
        iterate_over=lambda: random.sample(WORDS, 3),
        logic=lambda word: RateTrial.cue(
            {
                "word": word,
            }
        ),
        time_estimate_per_iteration=3,
    ),
)


class Exp(psynet.experiment.Experiment):
    label = "Simple trial demo"

    timeline = Timeline(
        word_ratings,
    )

    test_n_bots = 3

    def test_check_bot(self, bot: Bot, **kwargs):
        assert not bot.failed
        trials = bot.all_trials
        assert len(trials) == 3
        assert len(set([t.definition["word"] for t in trials])) == 3
        assert all([t.definition["word"] in WORDS for t in trials])
        assert all([t.complete for t in trials])
        assert all([t.finalized for t in trials])
