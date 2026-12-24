"""Within-participant Gibbs Sampling with People, with a creature drawn in 3D.

Each participant shapes their own creature so that it looks like a word, such
as "friendly". A creature is eight numbers between 0 and 1, and each trial has
one slider for one of them, so after eight trials the participant has decided
every number once. They aren't told what the slider changes: they see it.

The browser draws the creature from the numbers, in ``static/creature.js``.
Only the numbers are stored, so the analysis works on them directly.
"""

import random

from dominate import tags

import psynet.experiment
from psynet.modular_page import ModularPage, Prompt, SliderControl
from psynet.page import InfoPage
from psynet.timeline import PageMaker, Timeline
from psynet.trial.gibbs import GibbsNode, GibbsTrial, GibbsTrialMaker

TARGETS = ["friendly", "scary", "clever", "shy"]
# What the creature's eight numbers stand for, in the order creature.js takes them.
DIMENSIONS = [
    "body width",
    "height",
    "eye size",
    "brow",
    "horns",
    "mouth",
    "teeth",
    "color",
]


def creature_page(label, text, vectors, active_index=None, control=None, **kwargs):
    """A page with a creature. With an ``active_index``, the page's slider
    changes that number of the only vector. Without one, the page replays the
    ``vectors`` one after another."""
    return ModularPage(
        label,
        Prompt(
            tags.div(
                tags.canvas(
                    id="creature",
                    # Fills the window behind the page.
                    cls="psynet-backdrop",
                    role="img",
                    aria_label="The creature",
                ),
                text,
            )
        ),
        control,
        js_page_modules=["/static/creature-page.js"],
        page_config={"creature": {"vectors": vectors, "active_index": active_index}},
        **kwargs,
    )


class CreatureTrial(GibbsTrial):
    # The slider starts at a random place, not at the last answer.
    resample_free_parameter = True
    time_estimate = 8

    def show_trial(self, experiment, participant):
        return creature_page(
            "creature_trial",
            tags.p(
                "Make it look ",
                tags.strong(self.context["target"]),
                cls="psynet-question",
            ),
            [self.initial_vector],
            active_index=self.active_index,
            control=SliderControl(
                start_value=self.initial_vector[self.active_index],
                min_value=0,
                max_value=1,
                reverse_scale=self.reverse_scale,
                directional=False,
                bot_response=random.random,
            ),
            time_estimate=self.time_estimate,
        )


class CreatureNode(GibbsNode):
    vector_length = len(DIMENSIONS)

    def random_sample(self, i):
        return random.random()


def result_page(participant):
    """Replay the participant's creature, from its random start."""
    trials = (
        CreatureTrial.query.filter_by(participant_id=participant.id, failed=False)
        .order_by(CreatureTrial.id)
        .all()
    )
    trials = [trial for trial in trials if trial.answer is not None]
    if not trials:
        return InfoPage("Thank you for taking part.", time_estimate=5)
    return creature_page(
        "result",
        tags.div(
            tags.p(
                f"Your {trials[0].context['target']} creature", cls="psynet-question"
            ),
            tags.p(
                "It began at random, and each slider changed one thing.",
                cls="psynet-hint",
            ),
        ),
        [trials[0].initial_vector] + [trial.updated_vector for trial in trials],
        time_estimate=10,
    )


class CreatureTrialMaker(GibbsTrialMaker):
    randomize_dimension_order_per_network = True


trial_maker = CreatureTrialMaker(
    id_="creatures",
    start_nodes=lambda: [CreatureNode(context={"target": random.choice(TARGETS)})],
    trial_class=CreatureTrial,
    node_class=CreatureNode,
    chain_type="within",  # can be "within" or "across"
    expected_trials_per_participant=len(DIMENSIONS),
    max_trials_per_participant=len(DIMENSIONS),
    max_nodes_per_chain=len(DIMENSIONS),
    chains_per_participant=1,  # set to None if chain_type="across"
    chains_per_experiment=None,  # set to None if chain_type="within"
    trials_per_node=1,
    chain_order="balanced",
    check_performance_at_end=False,
    check_performance_every_trial=False,
    propagate_failure=False,
    recruit_mode="n_participants",
    target_n_participants=1,
)


class Exp(psynet.experiment.Experiment):
    label = "Gibbs within demo"

    timeline = Timeline(
        InfoPage(
            "You will shape a creature with eight sliders, one after another. "
            "Each slider changes one thing about it.",
            time_estimate=5,
        ),
        trial_maker,
        PageMaker(result_page, time_estimate=10),
    )
