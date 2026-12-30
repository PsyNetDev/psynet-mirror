"""Gibbs sampling with chains shared by groups of three.

A :class:`~psynet.sync.SimpleGrouper` forms groups of three, and the
:class:`~psynet.trial.gibbs.GibbsTrialMaker` has ``sync_group_type=GROUP``
and ``chain_type="within"``, so each group follows one chain together: on
each step every member sets the same colour slider for the same target word,
and the members' answers are summarized into the next node.

Each slider page shows the group with a :class:`~psynet.group_prompt.GroupPrompt`,
ticking members off as they submit, and from the second step on a page first
shows each member's colour and slider value from the step before.

A member who drops out can be replaced: ``join_existing_groups`` with
``join_criterion=is_group_joinable`` lets a newcomer join while the group's
leader has more than one trial left. With
``use_admission_points=True`` the newcomer is a pending member
until the trial maker prepares the group's next step, which admits them, so
the group's current step doesn't wait for them. A newcomer still waiting
after ``sync_group_newcomer_max_wait`` seconds is turned away.
"""

import random
from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot, BotDriver, advance_past_wait_pages
from psynet.group_prompt import GroupPrompt
from psynet.modular_page import ModularPage, Prompt, SliderControl
from psynet.page import InfoPage
from psynet.participant import Participant
from psynet.sync import SimpleGrouper, SyncGroup
from psynet.timeline import Timeline, join
from psynet.trial.gibbs import GibbsNode, GibbsTrial, GibbsTrialMaker
from psynet.utils import as_plain_text

GROUP = "gibbs"
TARGETS = ["tree", "rock", "carrot", "banana"]
COLORS = ["red", "green", "blue"]


def color_prompt(target):
    """The target as a picture, which takes the color of the slider."""
    return Markup(
        '<div class="color-box-container"><div class="color-box" id="color-box" '
        "style=\"--picture: url('/static/{}.svg')\"></div></div>"
        '<p class="psynet-eyebrow">Match the color to this word</p>'
        '<p class="psynet-question">{}</p>'
    ).format(target, target)


class ColorSliderPage(ModularPage):
    def __init__(
        self,
        label: str,
        prompt: Prompt,
        selected_idx: int,
        starting_values: List[int],
        reverse_scale: bool,
        directional: bool,
        time_estimate=None,
    ):
        assert 0 <= selected_idx < len(COLORS)
        self.selected_idx = selected_idx
        self.starting_values = starting_values

        not_selected_idxs = list(range(len(COLORS)))
        not_selected_idxs.remove(selected_idx)
        not_selected_colors = [COLORS[i] for i in not_selected_idxs]
        not_selected_values = [starting_values[i] for i in not_selected_idxs]
        hidden_inputs = dict(zip(not_selected_colors, not_selected_values))
        super().__init__(
            label,
            prompt,
            control=SliderControl(
                start_value=starting_values[selected_idx],
                min_value=0,
                max_value=255,
                slider_id=COLORS[selected_idx],
                reverse_scale=reverse_scale,
                directional=directional,
                template_filename="color-slider.html",
                template_args={
                    "hidden_inputs": hidden_inputs,
                },
                continuous_updates=False,
                bot_response=lambda: random.randint(0, 255),
            ),
            time_estimate=time_estimate,
            css_links=["/static/color-slider.css"],
            js_page_modules=["/static/color-slider.js"],
        )


class CustomTrial(GibbsTrial):
    time_estimate = 5

    def show_trial(self, experiment, participant):
        return join(
            self.see_last_trial_responses(participant) if self.degree > 0 else None,
            self.choose_response(participant),
        )

    def choose_response(self, participant: Participant):
        target = self.context["target"]

        return ColorSliderPage(
            "color_trial",
            # Ticks appear as the others submit.
            GroupPrompt(
                color_prompt(target), group=self.sync_group, participant=participant
            ),
            starting_values=self.initial_vector,
            selected_idx=self.active_index,
            reverse_scale=self.reverse_scale,
            directional=False,
        )

    def see_last_trial_responses(self, participant: Participant):
        last_node = self.node.parent
        # Members who joined since have no answer, so they get no bubble.
        answers = {
            t.participant_id: _color_answer(t.updated_vector, t.answer)
            for t in last_node.alive_trials
        }
        color = COLORS[last_node.active_index]
        return ModularPage(
            "last_responses",
            GroupPrompt(
                f"Here is how your group set the {color} slider. "
                f"The summarized response was {round(last_node.var.summarize_trials_output)}.",
                group=self.sync_group,
                participant=participant,
                answers=answers,
            ),
        )


def _color_answer(vector, value):
    """Return a speech bubble showing the colour a member chose and its slider value."""
    r, g, b = (round(x) for x in vector)
    return Markup(
        '<span style="display: inline-block; width: 1em; height: 1em;'
        " vertical-align: middle; border-radius: 0.2em;"
        ' background: rgb({}, {}, {});"></span> {}'
    ).format(r, g, b, round(value))


class CustomNode(GibbsNode):
    vector_length = 3

    def random_sample(self, i):
        return random.randint(0, 255)


trial_maker = GibbsTrialMaker(
    id_="gibbs_demo",
    start_nodes=lambda: [CustomNode(context={"target": random.choice(TARGETS)})],
    sync_group_type=GROUP,
    trial_class=CustomTrial,
    node_class=CustomNode,
    chain_type="within",
    expected_trials_per_participant=4,
    max_trials_per_participant=4,
    max_nodes_per_chain=4,
    chains_per_participant=1,
    recruit_mode="n_participants",
    target_n_participants=3,
    # propagate_failure means that when a trial fails the chain is aggressively pruned
    # such that no nodes are 'contaminated' by the failed trial. This is often desirable,
    # but if we want to make maximum use of participant trials, we can set propagate_failure=False.
    propagate_failure=False,
    wait_for_networks=True,
    sync_group_waiting_message="Waiting for the rest of your group",
    sync_group_newcomer_max_wait=300,
)


def is_group_joinable(group: SyncGroup, participant: Participant):
    """Let a newcomer join while the group's leader has more than one trial left."""
    leader = group.leader
    if leader.module_id != trial_maker.id:
        return False
    n_trials_left = trial_maker.max_trials_per_participant - len(
        trial_maker.get_participant_trials(leader)
    )
    return n_trials_left > 1


class Exp(psynet.experiment.Experiment):
    label = "Gibbs within sync demo"

    timeline = Timeline(
        InfoPage("Welcome to the experiment!", time_estimate=5),
        SimpleGrouper(
            group_type=GROUP,
            initial_group_size=3,
            quorum=3,
            join_existing_groups=True,
            use_admission_points=True,
            target_group_size=3,
            join_criterion=is_group_joinable,
            waiting_message="Waiting for more people to join your group",
        ),
        trial_maker,
    )

    test_n_bots = 4

    def test_serial_run_bots(self, bots: List[BotDriver]):
        original_bots = bots[:3]

        for bot in original_bots:
            assert bot.get_current_page().content == "Welcome to the experiment!"
            bot.take_page()

        # The last arriver skips the grouper hold; refresh drivers off that page.
        advance_past_wait_pages(original_bots)

        # Trial 1 (degree = 0)
        for bot, response in zip(original_bots, [100, 110, 120]):
            page = bot.get_current_page()
            assert page.label == "color_trial"
            bot.take_page(response=response)

        # Going now to the next trial;
        # Trial 2 (degree = 1)
        advance_past_wait_pages(original_bots)

        # Check that the trials have been aggregated appropriately
        page = bots[0].get_current_page()
        assert "The summarized response was 110." in as_plain_text(page.prompt.text)
        answers = [as_plain_text(page.prompt.answers[bot.id]) for bot in original_bots]
        assert [a.strip() for a in answers] == ["100", "110", "120"]

        # Now one of the bots drops out during a trial
        bots[0].drop_out()
        group = SyncGroup.query.one()
        assert group.n_active_participants < group.quorum

        # Bring in a new bot to replace the failed one
        new_bot = bots[3]
        assert new_bot.get_current_page().content == "Welcome to the experiment!"

        # If we send the new bot into the trial maker, it should be able to join the group
        new_bot.take_page()

        # Need to refresh the group to get the latest state
        group = SyncGroup.query.one()
        assert Bot.query.get(new_bot.id) in group.participants

        # Now the participant should be waiting, still pending, at the
        # prepare_trial barrier, which will admit them.
        assert group.pending_participants == [Bot.query.get(new_bot.id)]
        # The other two bots need to finish the previous trial before this new trial can begin
        assert new_bot.is_waiting
        assert trial_maker.with_namespace("prepare_trial") in new_bot.active_barriers

        # Let's have them finish the trial, then
        for bot in [bots[1], bots[2]]:
            page = bot.get_current_page()
            assert page.label == "last_responses"
            bot.take_page()

            page = bot.get_current_page()
            assert page.label == "color_trial"
            bot.take_page()

        # Now all bots should be ready for the next trial
        # Trial 3 (degree = 2)
        bots = [bots[1], bots[2], new_bot]

        advance_past_wait_pages(bots)

        for bot in bots:
            assert bot.current_trial is not None
            assert bot.get_current_page().label == "last_responses"

        # They should all be assigned to the same node
        assert len(set([bot.current_node.id for bot in bots])) == 1

        # Great, the new bot has successfully joined the team! They can go ahead and finish the experiment now.
        # There should be two more trials to complete, including this one, because max_nodes_per_chain == 4.
        # We want to keep an eye out for the new bot, and make sure it follows the other two bots in finishing the
        # trial maker, which will mean it only taking three trials instead of four.

        for remaining_nodes in range(2):
            for bot in bots:
                page = bot.get_current_page()
                assert page.label == "last_responses", (
                    f"Bot {bot.id} unexpectedly saw {page} instead of the last responses, on remaining_nodes = {remaining_nodes}."
                )
                bot.take_page()

                page = bot.get_current_page()
                assert page.label == "color_trial"
                bot.take_page()
            advance_past_wait_pages(bots)

        for bot in bots:
            page = bot.get_current_page()
            text = as_plain_text(page.prompt.text)
            assert "That's the end!" in text
