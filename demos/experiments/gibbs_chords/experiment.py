"""Gibbs Sampling with People on chords, after Marjieh et al. (2024).

A chord has three notes, so it is two numbers: the gap between the two lower
notes and the gap between the two upper notes, in semitones. A gap can have any
size, not only those on a piano. Each trial has a slider for one of the gaps, and
the participant moves it until the chord sounds most pleasant. The next
participant goes on from there with the other gap.

The browser makes the sound, in ``static/chord.js``, so it follows the slider at
once and there are no sound files. During a trial the page shows a figure that
walks along with the slider, and nothing about chords or other people's answers,
which could sway the participant. Only the last page shows them: a landscape
that is high where people stopped most often.

Each chain has room for ``NODES_PER_CHAIN`` answers, so the experiment can take 250
participants before its chains are full.
"""

import random

from dominate import tags
from dominate.util import text

import psynet.experiment
from psynet.modular_page import ModularPage, Prompt, SliderControl
from psynet.page import InfoPage
from psynet.timeline import PageMaker, Timeline
from psynet.trial.gibbs import GibbsNode, GibbsTrial, GibbsTrialMaker

# The smallest and largest gap between two notes, in semitones.
MIN_GAP = 0.5
MAX_GAP = 8.0
N_CHAINS = 10
NODES_PER_CHAIN = 200
TRIALS_PER_PARTICIPANT = 8
# The last page draws the landscape from this many answers at most, the latest.
MAX_ANSWERS_SHOWN = 1000


def random_gap():
    return random.uniform(MIN_GAP, MAX_GAP)


def chord_page(label, content, config, control=None, **kwargs):
    """A page with the 3D scene behind it. ``config`` goes to
    ``static/chord-page.js``."""
    return ModularPage(
        label,
        Prompt(
            tags.div(
                tags.canvas(
                    id="chord-scene",
                    # Fills the window behind the page.
                    cls="psynet-backdrop",
                    role="img",
                    aria_label="An island",
                ),
                content,
            )
        ),
        control,
        js_page_modules=["/static/chord-page.js"],
        css_links=["/static/chord-page.css"],
        page_config={"chords": {"min_gap": MIN_GAP, "max_gap": MAX_GAP, **config}},
        **kwargs,
    )


class ChordTrial(GibbsTrial):
    # The slider starts at a random place, not at the last answer.
    resample_free_parameter = True
    time_estimate = 12

    def show_trial(self, experiment, participant):
        return chord_page(
            "chord_trial",
            tags.div(
                tags.p("Find the most pleasant chord", cls="psynet-question"),
                tags.p("Move the slider to change the sound.", cls="psynet-hint"),
            ),
            {"chord": self.initial_vector, "active_index": self.active_index},
            control=SliderControl(
                start_value=self.initial_vector[self.active_index],
                min_value=MIN_GAP,
                max_value=MAX_GAP,
                reverse_scale=self.reverse_scale,
                directional=False,
                minimal_interactions=1,
                bot_response=random_gap,
            ),
            time_estimate=self.time_estimate,
        )


class ChordNode(GibbsNode):
    vector_length = 2

    def random_sample(self, i):
        return random_gap()


def answers(query):
    """The chords that participants settled on, as pairs of gaps."""
    trials = query.filter_by(failed=False, complete=True).order_by(ChordTrial.id.desc())
    return [
        [round(gap, 2) for gap in trial.updated_vector]
        for trial in trials.limit(MAX_ANSWERS_SHOWN)
    ]


def result_page(participant):
    """Show everybody's chords as a landscape, and the participant's as flags."""
    own = answers(ChordTrial.query.filter_by(participant_id=participant.id))
    if not own:
        return InfoPage("Thank you for taking part.", time_estimate=5)
    everybody = answers(ChordTrial.query)
    if len(everybody) > len(own):
        source = f"It is high where people often stopped, in {len(everybody)} trials."
    else:
        source = "You are the first, so it is high where you stopped."
    return chord_page(
        "result",
        tags.div(
            tags.p("The land of pleasant chords", cls="psynet-question"),
            tags.p(
                source,
                tags.br(),
                text("The flags are yours. Tap the land to hear a chord."),
                cls="psynet-hint",
            ),
        ),
        {"answers": everybody, "own": own},
        time_estimate=20,
    )


trial_maker = GibbsTrialMaker(
    id_="chords",
    start_nodes=lambda: [ChordNode() for _ in range(N_CHAINS)],
    trial_class=ChordTrial,
    node_class=ChordNode,
    chain_type="across",
    expected_trials_per_participant=TRIALS_PER_PARTICIPANT,
    max_trials_per_participant=TRIALS_PER_PARTICIPANT,
    # Participants may meet a chain again after others have moved it on.
    allow_revisiting_networks_in_across_chains=True,
    max_nodes_per_chain=NODES_PER_CHAIN,
    trials_per_node=1,
    chain_order="balanced",
    check_performance_at_end=False,
    check_performance_every_trial=False,
    propagate_failure=False,
    recruit_mode="n_participants",
    target_n_participants=50,
)


class Exp(psynet.experiment.Experiment):
    label = "Gibbs chords demo"

    timeline = Timeline(
        InfoPage(
            tags.div(
                tags.p(
                    "You will hear chords of three notes. Move a slider to change "
                    "the chord until it sounds as pleasant as possible to you."
                ),
                tags.p("Please use headphones, and set a comfortable volume."),
            ),
            time_estimate=8,
        ),
        trial_maker,
        PageMaker(result_page, time_estimate=20),
    )

    def test_check_bot(self, bot, **kwargs):
        own = answers(ChordTrial.query.filter_by(participant_id=bot.id))
        assert len(own) == TRIALS_PER_PARTICIPANT
        assert all(MIN_GAP <= gap <= MAX_GAP for chord in own for gap in chord)
