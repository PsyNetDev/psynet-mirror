"""Iterated tapping, adapted from Jacoby & McDermott (2017).

The participant hears a random rhythm of three beats, again and again, and taps
along with it. PsyNet measures the taps in the recording, and they become the
rhythm of the next trial. After a few trials the rhythm has drifted toward one
that the participant's mind prefers.

The trials show no picture of the rhythm, because people could then tap to what
they see. The last page shows how the rhythm changed, as rings that also play.
"""

import json
import re
import warnings
from statistics import mean

import numpy as np
from dominate import tags
from repp.config import ConfigUpdater, sms_tapping

with warnings.catch_warnings():
    # repp.extensions.iterated_tapping imports numpy.matlib (used by
    # randomize_ioi_from_simplex). numpy.matlib emits a
    # PendingDeprecationWarning at import time, which PsyNet's pytest
    # setup escalates to an error.
    warnings.filterwarnings(
        "ignore",
        message=r"Importing from numpy\.matlib is deprecated.*",
        category=PendingDeprecationWarning,
    )
    from repp.extensions.iterated_tapping import (
        REPPAnalysisItap,
        REPPStimulusItap,
        make_stim_onsets_from_ioi_seed,
    )

from scipy.io import wavfile

import psynet.experiment
from psynet.asset import Asset, LocalStorage, S3Storage  # noqa
from psynet.bot import Bot
from psynet.modular_page import AudioPrompt, AudioRecordControl, ModularPage, Prompt
from psynet.page import InfoPage, wait_while
from psynet.prescreen import (
    NumpySerializer,
    REPPMarkersTest,
    REPPTappingCalibration,
    REPPVolumeCalibrationMarkers,
)
from psynet.timeline import PageMaker, ProgressDisplay, ProgressStage, Timeline
from psynet.trial.audio import (
    AudioImitationChainNode,
    AudioImitationChainTrial,
    AudioImitationChainTrialMaker,
)
from psynet.utils import get_logger

logger = get_logger()


# Global parameters
config = ConfigUpdater.create_config(
    sms_tapping,
    {
        "LABEL": "iterated tapping",
        "USE_CLICK_FILENAME": True,
        "PLOTS_TO_DISPLAY": [4, 4],
        "INTERVAL_RHYTHM": 3,
        "REPEATS": 10,
        "TOTAL_DURATION": 2000,
        "PROB_NO_CHANGE": 1 / 3,
        "MIN_RATIO": 150.0 / 1000.0,
        "SLACK_RATIO": 0.95,
        "IS_FIXED_DURATION": True,
    },
)
TIME_ESTIMATE_PER_TRIAL = config.REPEATS * 3
stimulus = REPPStimulusItap("itap", config=config)
analysis_itap = REPPAnalysisItap(config=config)


# failing criteria
PERCENT_BAD_TAPS = 50
MIN_RAW_TAPS = 50
MAX_RAW_TAPS = 200
# within chains
CHAINS_PER_PARTICIPANT = 1  # set to 4 for real experiments
NUM_ITERATION_CHAIN = 5
NUM_TRIALS_PARTICIPANT = CHAINS_PER_PARTICIPANT * NUM_ITERATION_CHAIN
TOTAL_NUM_PARTICIPANTS = 50


# Experiment parts
def save_samples_to_file(samples, filename, fs):
    wavfile.write(filename, rate=fs, data=samples.astype(np.float32))


def as_native_type(x):
    if type(x).__module__ == np.__name__:
        return x.item()
    return x


class CustomTrialAnalysis(AudioImitationChainTrial):
    def analyze_recording(self, audio_file: str, output_plot: str):
        info_stimulus = self.origin.var.info_stimulus
        title_in_graph = "Participant {}".format(self.participant_id)
        output, analysis, is_failed, output_iteration = analysis_itap.do_analysis(
            info_stimulus,
            info_stimulus["random_seed"],
            audio_file,
            title_in_graph,
            output_plot,
        )
        new_seed = output_iteration["new_ioi_seed"]
        old_seed = output_iteration["old_ioi_seed"]
        failed = output_iteration["seed_needs_change"]
        reason = output_iteration["seed_needs_change_reason"]
        ratios_reps = output_iteration["resp_onsets_complete"]
        ratios_reps = json.dumps(ratios_reps, cls=NumpySerializer)
        output_iteration = json.dumps(output_iteration, cls=NumpySerializer)
        ioi_new_seed = [as_native_type(value) for value in new_seed]
        ioi_old_seed = [as_native_type(value) for value in old_seed]
        return {
            "failed": failed,
            "reason": reason,
            "ioi_new_seed": ioi_new_seed,
            "ioi_old_seed": ioi_old_seed,
            "ratios_reps": ratios_reps,
            "output_iteration": output_iteration,
        }


class CustomTrial(CustomTrialAnalysis):
    time_estimate = TIME_ESTIMATE_PER_TRIAL

    def show_trial(self, experiment, participant):
        assert not self.origin.failed
        assert self.origin.async_on_deploy_requested
        assert self.origin.async_on_deploy_complete

        info_stimulus = self.origin.var.info_stimulus
        duration_rec_sec = info_stimulus["duration_rec"]
        trial_number = self.position + 1
        n_trials = self.trial_maker.expected_trials_per_participant

        return ModularPage(
            "tapping_page",
            AudioPrompt(
                self.assets["stimulus"],
                tags.div(
                    tags.p("Tap in time with the rhythm", cls="psynet-question"),
                    tags.p(f"Rhythm {trial_number} of {n_trials}", cls="psynet-hint"),
                ),
            ),
            AudioRecordControl(
                duration=duration_rec_sec,
                show_meter=False,
                controls=False,
                auto_advance=False,
                bot_response_media="example_trial.wav",
            ),
            time_estimate=duration_rec_sec + 5,
            progress_display=ProgressDisplay(
                show_bar=True,  # set to False to hide progress bar in movement
                stages=[
                    ProgressStage(
                        3.5,
                        "Wait in silence",
                        "red",
                    ),
                    ProgressStage(
                        [3.5, (duration_rec_sec - 6)],
                        "Tap along",
                        "green",
                    ),
                    ProgressStage(
                        3.5,
                        "Click Next when you are ready",
                        "red",
                        persistent=True,
                    ),
                ],
            ),
        )


class CustomNode(AudioImitationChainNode):
    def summarize_trials(self, trials: list, experiment, participant):
        new_rhythm = [trial.analysis["ioi_new_seed"] for trial in trials]
        return [mean(x) for x in zip(*new_rhythm)]

    def synthesize_target(self, output_file):
        logger.info("Synthesizing target for node %s", self.id)
        random_seed = self.definition
        stim_onsets = make_stim_onsets_from_ioi_seed(random_seed, config.REPEATS)
        stim, stim_onset_info, _ = stimulus.prepare_stim_from_onsets(stim_onsets)
        info_stimulus = {
            "duration_rec": len(stim) / config.FS,
            "markers_onsets": [
                as_native_type(value) for value in stim_onset_info["markers_onsets"]
            ],
            "stim_shifted_onsets": [
                as_native_type(value)
                for value in stim_onset_info["stim_shifted_onsets"]
            ],
            "onset_is_played": [
                as_native_type(value) for value in stim_onset_info["onset_is_played"]
            ],
            "random_seed": random_seed,
        }
        self.var.info_stimulus = info_stimulus
        save_samples_to_file(stim, output_file, config.FS)

    def create_initial_seed(self, experiment, participant):
        ioi_seed = stimulus.make_ioi_seed(config.IS_FIXED_DURATION)
        random_seed = [as_native_type(value) for value in ioi_seed]
        return random_seed


def tapping_trials(participant):
    return (
        CustomTrial.query.filter_by(participant_id=participant.id, failed=False)
        .order_by(CustomTrial.id)
        .all()
    )


def result_page(participant):
    """Show how the participant's first rhythm changed from trial to trial."""
    trials = [trial for trial in tapping_trials(participant) if trial.analysis]
    if not trials:
        return InfoPage("Thank you for taking part.", time_estimate=5)
    # The participant's first chain, from its random start.
    trials = [trial for trial in trials if trial.network_id == trials[0].network_id]
    rhythms = [trials[0].analysis["ioi_old_seed"]]
    rhythms += [trial.analysis["ioi_new_seed"] for trial in trials]
    return ModularPage(
        "result",
        Prompt(
            tags.div(
                tags.p("How your rhythm changed", cls="psynet-question"),
                tags.p(
                    "The inner ring is the rhythm you started with, and the outer "
                    "ring is where your taps took it. Each dot is a beat.",
                    cls="psynet-hint",
                ),
                tags.div(id="rings"),
                tags.div(
                    tags.button(
                        "Play the start", type="button", cls="btn", data_ring="0"
                    ),
                    tags.button(
                        "Play the end",
                        type="button",
                        cls="btn",
                        data_ring=str(len(rhythms) - 1),
                    ),
                    id="ring-buttons",
                ),
            )
        ),
        js_page_modules=["/static/rings.js"],
        css_links=["/static/rings.css"],
        page_config={"rhythms": rhythms},
        time_estimate=15,
    )


class Exp(psynet.experiment.Experiment):
    label = "Iterated tapping demo"

    # asset_storage = S3Storage("psynet-tests", "iterated-tapping")

    timeline = Timeline(
        REPPVolumeCalibrationMarkers(),  # calibrate volume for markers
        REPPTappingCalibration(),  # calibrate tapping
        REPPMarkersTest(),  # pre-screening filtering participants based on recording test (markers)
        InfoPage(
            tags.div(
                tags.p(
                    f"You will hear {NUM_TRIALS_PARTICIPANT} rhythms. Tap along with "
                    "each one on the surface of your laptop."
                ),
                tags.ul(
                    tags.li("Start as soon as the rhythm starts, and tap every beat."),
                    tags.li(
                        "Each rhythm begins and ends with three beeps. Do not tap "
                        "while they sound."
                    ),
                ),
            ),
            time_estimate=5,
        ),
        AudioImitationChainTrialMaker(
            id_="trial_maker_iterated_tapping",
            trial_class=CustomTrial,
            node_class=CustomNode,
            chain_type="within",
            expected_trials_per_participant=NUM_TRIALS_PARTICIPANT,
            max_trials_per_participant=NUM_TRIALS_PARTICIPANT,
            max_nodes_per_chain=NUM_ITERATION_CHAIN,  # only relevant in within chains
            chains_per_participant=CHAINS_PER_PARTICIPANT,  # set to None if chain_type="across"
            chains_per_experiment=None,  # set to None if chain_type="within"
            trials_per_node=1,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            propagate_failure=False,
            recruit_mode="n_participants",
            target_n_participants=TOTAL_NUM_PARTICIPANTS,
            wait_for_networks=True,
        ),
        wait_while(
            lambda participant: any(
                not trial.finalized for trial in tapping_trials(participant)
            ),
            expected_wait=5,
            max_wait_time=60,
            # Then the last page leaves out what isn't measured yet.
            fail_on_timeout=False,
        ),
        PageMaker(result_page, time_estimate=15),
    )

    def test_check_bot(self, bot: Bot, **kwargs):
        trial_1_html = str(self.node_visualization_html("Trial", 1))

        assert "response-visualization" in trial_1_html
        assert "visualize-audio-response" in trial_1_html
        plot_src = re.search(r'img src="([^"]+)"', trial_1_html)
        assert plot_src is not None
        assert Asset.query.filter_by(url=plot_src.group(1)).count() == 1

        trials = CustomTrial.query.filter_by(participant_id=bot.id).all()
        assert len(trials) == NUM_TRIALS_PARTICIPANT

        for t in trials:
            if t.failed:
                assert t.failed_reason == "analysis"
