from markupsafe import Markup

import psynet.experiment
import psynet.media
from psynet.timeline import Timeline
from psynet.trial.media_gibbs import (
    ImageGibbsNetwork,
    ImageGibbsNode,
    ImageGibbsTrial,
    ImageGibbsTrialMaker,
)
from psynet.utils import get_logger

from . import custom_synth

logger = get_logger()

# Custom parameters, change these as you like!
TARGETS = ["cheerful", "elegant"]
HUE_RANGE = [0.0, 1.0]
PETAL_LENGTH_RANGE = [0.18, 0.46]
PETAL_WIDTH_RANGE = [0.15, 0.9]
VECTOR_RANGES = [HUE_RANGE, PETAL_LENGTH_RANGE, PETAL_WIDTH_RANGE]
DIMENSIONS = len(VECTOR_RANGES)
GRANULARITY = 25  # 25 different slider positions
SNAP_SLIDER = True
AUTOPLAY = True
DEBUG = False
NUM_ITERATIONS_PER_CHAIN = DIMENSIONS * 2

NUM_CHAINS_PER_EXPERIMENT = 2
NUM_CHAINS_PER_PARTICIPANT = 2
NUM_TRIALS_PER_PARTICIPANT = 2


class CustomTrial(ImageGibbsTrial):
    snap_slider = SNAP_SLIDER
    autoplay = AUTOPLAY
    debug = DEBUG
    minimal_time = 3.0
    minimal_interactions = 1
    time_estimate = 5.0
    continuous_updates = True
    disable_slider_on_change = "never"
    media_width = "min(320px, 80vw)"
    media_height = "min(320px, 80vw)"
    layout = ["media", "prompt", "progress", "control", "buttons"]

    def get_prompt(self, experiment, participant):
        # The image follows the slider while it moves. Next becomes available after
        # three seconds and one change.
        return Markup(
            "<p class='psynet-question'>Make the flower look as <em>{}</em> as possible.</p>"
        ).format(self.context["target"])


class CustomNode(ImageGibbsNode):
    vector_length = DIMENSIONS
    vector_ranges = VECTOR_RANGES
    granularity = GRANULARITY
    n_jobs = 8  # <--- Parallelize stimulus synthesis into 8 parallel processes at each worker node

    def synth_function(self, vector, output_path, chain_definition):
        custom_synth.synth_stimulus(vector, output_path, {})


class CustomGibbsNetwork(ImageGibbsNetwork):
    modality = "image"


class CustomGibbsTrialMaker(ImageGibbsTrialMaker):
    @property
    def default_network_class(self):
        return CustomGibbsNetwork


trial_maker = CustomGibbsTrialMaker(
    id_="gibbs_image_demo",
    trial_class=CustomTrial,
    node_class=CustomNode,
    chain_type="across",  # can be "within" or "across"
    expected_trials_per_participant=NUM_TRIALS_PER_PARTICIPANT,
    max_trials_per_participant=NUM_TRIALS_PER_PARTICIPANT,
    max_nodes_per_chain=NUM_ITERATIONS_PER_CHAIN,
    start_nodes=lambda: [CustomNode(context={"target": target}) for target in TARGETS],
    chains_per_experiment=NUM_CHAINS_PER_EXPERIMENT,  # set to None if chain_type="within"
    trials_per_node=1,
    chain_order="balanced",
    check_performance_at_end=False,
    check_performance_every_trial=False,
    propagate_failure=False,
    recruit_mode="n_trials",
    target_n_participants=None,
    wait_for_networks=True,
)


class Exp(psynet.experiment.Experiment):
    label = "Image Gibbs sampling demo"

    timeline = Timeline(
        trial_maker,
    )
