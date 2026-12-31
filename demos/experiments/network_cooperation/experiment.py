from typing import List

from markupsafe import Markup

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import CheckboxControl, ModularPage, PushButtonControl
from psynet.page import InfoPage
from psynet.sync import SimpleGrouper
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainTrial,
    ring,
    undirected_edges,
    undirected_pairs,
)
from psynet.trial.held_graph import HeldGraphChainTrialMaker

GROUP_SIZE = 4
N_GROUPS = 2
# Participants aren't told how many rounds there are.
N_ROUNDS = 4
COST = 50
BENEFIT = 100
# Groups alternate between a network that stays a ring and one whose
# members can cut and form links between rounds.
CONDITIONS = ["changing", "fixed"]
# What a round without a choice means: nobody cooperated or changed a link.
NO_ACTION = {"cooperate": False, "cut": [], "link": []}
# The bots' free rider, who never cooperates, so that the others cut it off.
FREE_RIDER = 0


def get_timeline():
    return Timeline(
        InfoPage(
            Markup(
                "<p>You'll play several rounds with the same group. We won't tell "
                "you when the last round is. Each round, "
                "you choose whether to cooperate with the people you are linked "
                f"to. Cooperating costs you {COST} points for each of them, and "
                f"gives each of them {BENEFIT} points.</p><p>In some groups, you "
                "can also cut links and ask for new ones between rounds.</p>"
            ),
            time_estimate=10,
        ),
        SimpleGrouper(
            group_type="society",
            initial_group_size=GROUP_SIZE,
            quorum=1,
            below_quorum="continue_without_group",
            # Someone still without a group after this long is failed and leaves.
            max_wait_time=300,
            waiting_message="Waiting for other players to join…",
        ),
        RewiringTrialMaker(
            id_="cooperation",
            node_class=ChoiceNode,
            trial_class=ChoiceTrial,
            network_structure=network_for_group,
            check_performance_at_end=False,
            check_performance_every_trial=False,
            n_generations=N_ROUNDS,
            sync_group_type="society",
            # Someone who stops answering leaves the group, and the rest carry on.
            sync_group_late_after=120,
            sync_group_late_action="leave_group",
        ),
        InfoPage("Thank you, you finished the experiment!", time_estimate=0),
    )


def network_for_group(group, population_number):
    """Start every group on a ring, alternating between the two conditions."""
    # Someone may have left since the group formed. An empty place on the ring
    # would cost its neighbours points for someone they can't see.
    return ring(
        len(group.participants),
        label=CONDITIONS[population_number % len(CONDITIONS)],
    )


def to_action(answer):
    """Turn a trial's answers into a round's action."""
    links = answer.get("links") or []
    return {
        "cooperate": answer["choice"] == "cooperate",
        "cut": [int(c.removeprefix("cut_")) for c in links if c.startswith("cut_")],
        "link": [int(c.removeprefix("link_")) for c in links if c.startswith("link_")],
    }


class ChoiceNode(GraphChainNode):
    """A member's action in one round: whether they cooperated, and their link requests."""

    @staticmethod
    def generate_class_seed(vertex=None):
        # Before the first round, nobody has chosen anything yet.
        return {"cooperate": None, "cut": [], "link": []}

    def content_without_responses(self, experiment):
        return NO_ACTION

    def summarize_trials(self, trials: list, experiment, participant):
        (trial,) = trials
        return to_action(trial.answer)


class ChoiceTrial(GraphChainTrial):
    accumulate_answers = True
    time_estimate = 30

    def show_trial(self, experiment, participant):
        me = self.node.vertex_id
        # The roster is fixed for this round, even if someone leaves mid-page.
        players = {
            t.node.vertex_id: t.participant.pseudonym for t in self.group_round.trials
        }
        neighbours = {
            v: action for v, action in self.incoming_contents.items() if v in players
        }
        pages = [
            ModularPage(
                "choice",
                Markup(
                    f"<h3>Round {self.node.generation + 1}</h3>"
                    "<p>You are {}.</p>{}{}"
                    f"<p>Cooperating costs you <strong>{COST * len(neighbours)} points</strong> "
                    f"in total and gives each neighbour {BENEFIT} points.</p>"
                ).format(
                    identity(players[me]),
                    self.last_round_summary(),
                    neighbour_list(neighbours, players),
                ),
                PushButtonControl(
                    ["cooperate", "keep"], ["Cooperate", "Don't cooperate"]
                ),
                time_estimate=15,
                bot_response=lambda: bot_choice(me, neighbours),
            )
        ]
        if self.node.population_label == "changing":
            # Shown in the last round too, so that it doesn't give the ending away.
            others = [v for v in players if v != me and v not in neighbours]
            choices = [f"cut_{v}" for v in neighbours] + [f"link_{v}" for v in others]
            labels = [
                Markup("Cut my link with {}").format(identity(players[v]))
                for v in neighbours
            ] + [
                Markup("Ask to link with {}").format(identity(players[v]))
                for v in others
            ]
            pages.append(
                ModularPage(
                    "links",
                    "You can now cut your link with any neighbour, and ask to link "
                    "with anyone else. A new link forms when both of you ask for it. "
                    "Changes apply from the next round, if there is one. Tick any you "
                    "want, or none.",
                    CheckboxControl(choices, labels),
                    time_estimate=15,
                    bot_response=lambda: bot_links(me, neighbours, others),
                )
            )
        return pages

    def last_round_summary(self):
        """Say what the participant chose last round and how many points it earned."""
        if self.node.generation == 0:
            return ""
        verb = "cooperated" if self.own_content["cooperate"] else "didn't cooperate"
        return Markup(
            "<p>Last round you {} and earned <strong>{} points</strong>.</p>"
        ).format(verb, self.node.parent.score)


def identity(player):
    """Keep the animal sticker and name together on small screens."""
    return Markup(
        '<span class="d-inline-block"><span class="small">{}</span> <strong>{}</strong></span>'
    ).format(player.sticker_html, player.name)


def neighbour_list(neighbours, players):
    if not neighbours:
        return Markup("<p>You have no neighbours this round.</p>")
    rows = []
    for vertex, action in neighbours.items():
        if action["cooperate"] is None:
            status = "hasn't played yet"
        elif action["cooperate"]:
            status = "cooperated last round"
        else:
            status = "didn't cooperate last round"
        rows.append(
            Markup('<li class="py-1">{} {}</li>').format(
                identity(players[vertex]), status
            )
        )
    return Markup(
        '<p class="mb-1">Your neighbours:</p><ul class="list-unstyled">{}</ul>'
    ).format(Markup("").join(rows))


def bot_choice(me, neighbours):
    """Cooperate while at least half of one's neighbours do; the free rider never does."""
    if me == FREE_RIDER:
        return "keep"
    played = [a["cooperate"] for a in neighbours.values() if a["cooperate"] is not None]
    if not played or sum(played) * 2 >= len(played):
        return "cooperate"
    return "keep"


def bot_links(me, neighbours, others):
    """Cut neighbours who didn't cooperate and ask everyone else; the free rider does nothing."""
    if me == FREE_RIDER:
        return []
    return [f"cut_{v}" for v, a in neighbours.items() if a["cooperate"] is False] + [
        f"link_{v}" for v in others
    ]


class RewiringTrialMaker(HeldGraphChainTrialMaker):
    def score_generation(self, experiment, population, generation, actions):
        """Each member's points for the round: what their neighbours gave them, minus what they gave."""
        edges = self.get_network_structure(generation, population)["edges"]
        points = {}
        for v, action in actions.items():
            # A member who left has no action this round.
            neighbours = [
                e["origin"]
                for e in edges
                if e["target"] == v and e["origin"] in actions
            ]
            received = BENEFIT * sum(bool(actions[n]["cooperate"]) for n in neighbours)
            given = COST * len(neighbours) if action["cooperate"] else 0
            points[v] = received - given
        return points

    def plan_generation(self, experiment, population, generation):
        """In the changing condition, apply last round's cuts and mutual link requests."""
        if population.label != "changing":
            return None
        actions = self.get_outputs(generation - 1, population)
        edges = self.get_network_structure(generation - 1, population)["edges"]
        linked = undirected_pairs(edges)
        pairs = [(a, b) for a in actions for b in actions if a < b]
        cut = [
            (a, b)
            for a, b in pairs
            if (a, b) in linked and (b in actions[a]["cut"] or a in actions[b]["cut"])
        ]
        added = [
            (a, b)
            for a, b in pairs
            if (a, b) not in linked
            and b in actions[a]["link"]
            and a in actions[b]["link"]
        ]
        if not cut and not added:
            return None
        return {
            "remove_edges": undirected_edges(cut),
            "add_edges": undirected_edges(added),
        }


class Exp(psynet.experiment.Experiment):
    label = "Cooperation when people choose their partners"
    # The progress bar would show how many rounds are left.
    config = {"show_progress_bar": False}

    timeline = get_timeline()

    test_n_bots = GROUP_SIZE * N_GROUPS
    test_mode = "parallel"

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        trial_maker = self.timeline.get_trial_maker("cooperation")
        populations = trial_maker.populations
        assert sorted(p.label for p in populations) == sorted(CONDITIONS)

        def links(population, generation):
            structure = trial_maker.get_network_structure(generation, population)
            return undirected_pairs(structure["edges"])

        # In round 1 everyone but the free rider pays for two neighbours, and
        # earns from those who cooperated. Later rounds were scored too.
        for population in populations:
            for generation in range(N_ROUNDS):
                scores = {
                    v: node.score
                    for v, node in trial_maker.get_nodes(generation, population).items()
                }
                if generation == 0:
                    assert scores == {FREE_RIDER: 200, 1: 0, 2: 100, 3: 0}
                assert None not in scores.values()

        ring = links(populations[0], 0)
        for population in populations:
            if population.label == "fixed":
                assert all(links(population, g) == ring for g in range(N_ROUNDS + 1))
            else:
                # After round 1, vertices 1 and 3 link up; after round 2,
                # they both cut off the free rider at vertex 0.
                assert links(population, 1) == ring | {(1, 3)}
                assert links(population, 2) == {(1, 2), (2, 3), (1, 3)}
