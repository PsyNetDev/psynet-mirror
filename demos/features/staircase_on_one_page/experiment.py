import random

from dominate import tags

import psynet.experiment
from psynet.page import InfoPage, JSPage
from psynet.timeline import PageMaker, Timeline
from psynet.trial.staircase import (
    GeometricStaircaseNode,
    GeometricStaircaseTrial,
    GeometricStaircaseTrialMaker,
)

GAPS = (48, 32, 24, 16, 10, 6, 4)
START_GAP = 24
N_TRIALS = 8


class ContrastNode(GeometricStaircaseNode):
    k = 1

    def increase_difficulty(self, parameter):
        return GAPS[min(GAPS.index(parameter) + 1, len(GAPS) - 1)]

    def decrease_difficulty(self, parameter):
        return GAPS[max(GAPS.index(parameter) - 1, 0)]


class ContrastTrial(GeometricStaircaseTrial):
    time_estimate = 2

    def finalize_definition(self, definition, experiment, participant):
        # Draw the brighter side once, so a reload shows the assigned pair.
        delta = random.choice((-1, 1)) * (definition["parameter"] // 2)
        return {**definition, "left": 128 + delta, "right": 128 - delta}

    def score_answer(self, answer, definition):
        other = "right" if answer == "left" else "left"
        return int(definition[answer] > definition[other])

    def show_trial(self, experiment, participant):
        pair = self.definition
        width = "width:min(30vw, 180px)"
        row = "display:flex;justify-content:center;gap:8%"
        return JSPage(
            "contrast",
            tags.div(
                tags.p(
                    id="trial-counter", cls="text-muted small", style="min-height:1.5em"
                ),
                tags.p("Which patch is brighter?"),
                tags.div(
                    *[
                        tags.span(id=f"{side}-patch", style=f"{width};aspect-ratio:1")
                        for side in ("left", "right")
                    ],
                    id="patches",
                    style=f"{row};visibility:hidden",
                ),
                tags.div(
                    tags.span("← Left", id="left-label", style=width),
                    tags.span("Right →", id="right-label", style=width),
                    cls="mt-3",
                    style=row,
                ),
                cls="text-center",
            ),
            # The page's HTML stays the same from trial to trial, so the
            # trial number comes with the pair.
            contents={
                "left": pair["left"],
                "right": pair["right"],
                "trial": self.position + 1,
                "n_trials": N_TRIALS,
            },
            module="/static/contrast.js",
            bot_response="left" if pair["left"] > pair["right"] else "right",
            time_estimate=self.time_estimate,
        )


def feedback(participant):
    trials = (
        ContrastTrial.query.filter_by(
            participant_id=participant.id,
            trial_maker_id="contrast_round",
            complete=True,
        )
        .order_by(ContrastTrial.position)
        .all()
    )
    gaps = [t.parameter for t in trials]
    return InfoPage(
        tags.div(
            tags.p(
                f"You got {sum(t.score for t in trials):.0f} of {len(trials)} correct."
            ),
            tags.p("Brightness differences, in order: " + " → ".join(map(str, gaps))),
        ),
        time_estimate=4,
    )


class Exp(psynet.experiment.Experiment):
    label = "Adaptive brightness comparison"
    timeline = Timeline(
        InfoPage(
            "Which patch is brighter? Press the left or right arrow key. Each correct answer makes the next pair more similar, until you reach the smallest difference.",
            time_estimate=5,
        ),
        GeometricStaircaseTrialMaker(
            id_="contrast_round",
            trial_class=ContrastTrial,
            node_class=ContrastNode,
            start_nodes=lambda participant: [ContrastNode(parameter=START_GAP)],
            max_nodes_per_chain=N_TRIALS,
            # Everyone completes the round, including players with no reversals.
            check_performance_at_end=False,
            expected_trials_per_participant=N_TRIALS,
        ),
        PageMaker(feedback, time_estimate=4),
    )

    def test_check_bot(self, bot, **kwargs):
        trials = sorted(bot.all_trials, key=lambda t: t.position)
        assert [t.position for t in trials] == list(range(N_TRIALS))
        assert all(t.complete and t.finalized and t.score == 1 for t in trials)
        assert len({t.network_id for t in trials}) == 1
        assert [t.parameter for t in trials] == [24, 16, 10, 6, 4, 4, 4, 4]
