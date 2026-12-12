from typing import List

from markupsafe import Markup, escape

import psynet.experiment
from psynet.bot import Bot
from psynet.modular_page import CheckboxControl, ModularPage, PushButtonControl
from psynet.page import InfoPage
from psynet.sync import SimpleGrouper
from psynet.timeline import Timeline
from psynet.trial.graph import (
    GraphChainNode,
    GraphChainPopulation,
    GraphChainTrial,
    undirected_edges,
)
from psynet.trial.held_graph import HeldGraphChainTrialMaker

GROUP_SIZE = 4
N_GROUPS = 2
N_ROUNDS = 4
PLAYERS = ["A", "B", "C", "D"]
COST = 50
BENEFIT = 100
# Groups alternate between a network that stays a ring and one whose
# members can cut and form links between rounds.
CONDITIONS = ["changing", "fixed"]
RING = undirected_edges([(0, 1), (1, 2), (2, 3), (3, 0)])
# What a round without a choice means: nobody cooperated or changed a link.
NO_ACTION = {"cooperate": False, "cut": [], "link": []}
# The bots' free rider, who never cooperates, so that the others cut it off.
FREE_RIDER = 0


def get_timeline():
    return Timeline(
        InfoPage(
            Markup(
                "<p>You'll play several rounds with the same group. Each round, "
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
        ),
        InfoPage("Thank you, you finished the experiment!", time_estimate=0),
    )


def network_for_group(population_number):
    """Start every group on a ring, alternating between the two conditions."""
    return {
        "label": CONDITIONS[population_number % len(CONDITIONS)],
        "vertices": list(range(GROUP_SIZE)),
        "edges": RING,
    }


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
        round_ = self.node.degree
        neighbours = self.incoming_contents
        pages = [
            ModularPage(
                "choice",
                Markup(
                    f"<p><strong>Round {round_ + 1} of {N_ROUNDS}.</strong> You "
                    f"are Player {PLAYERS[me]}.</p>"
                    f"{self.last_round_summary()}"
                    f"{neighbour_list(neighbours)}"
                    f"<p>Cooperating costs you {COST} points for each neighbour "
                    f"and gives each of them {BENEFIT} points. Do you cooperate "
                    "this round?</p>"
                ),
                PushButtonControl(
                    ["cooperate", "keep"], ["Cooperate", "Don't cooperate"]
                ),
                time_estimate=15,
                bot_response=lambda: bot_choice(me, neighbours),
            )
        ]
        if self.node.population_label == "changing":
            others = [v for v in range(GROUP_SIZE) if v != me and v not in neighbours]
            choices = [f"cut_{v}" for v in neighbours] + [f"link_{v}" for v in others]
            labels = [f"Cut my link with Player {PLAYERS[v]}" for v in neighbours] + [
                f"Ask to link with Player {PLAYERS[v]}" for v in others
            ]
            pages.append(
                ModularPage(
                    "links",
                    "Before the next round, you can cut your link with any "
                    "neighbour, and ask to link with anyone else. A new link forms "
                    "when both of you ask for it. Tick any you want, or none.",
                    CheckboxControl(choices, labels),
                    time_estimate=15,
                    bot_response=lambda: bot_links(me, neighbours, others),
                )
            )
        return pages

    def last_round_summary(self):
        """Say what the participant chose last round and how many points it earned."""
        if self.node.degree == 0:
            return ""
        cooperated = self.own_content["cooperate"]
        # What everyone chose last round, and the neighbours who played it.
        choices = self.trial_maker.get_outputs(
            self.node.degree - 1, self.node.population
        )
        last_neighbours = [
            v for v in self.node.parent.incoming_vertex_ids if v in choices
        ]
        n_cooperators = sum(bool(choices[v]["cooperate"]) for v in last_neighbours)
        points = BENEFIT * n_cooperators - (
            COST * len(last_neighbours) if cooperated else 0
        )
        verb = "cooperated" if cooperated else "didn't cooperate"
        return f"<p>Last round you {verb} and earned {points} points.</p>"


def neighbour_list(neighbours):
    if not neighbours:
        return "<p>You have no neighbours this round.</p>"
    rows = []
    for vertex, action in neighbours.items():
        if action["cooperate"] is None:
            status = "hasn't played yet"
        elif action["cooperate"]:
            status = "cooperated last round"
        else:
            status = "didn't cooperate last round"
        rows.append(f"<li>Player {PLAYERS[vertex]}: {escape(status)}</li>")
    return f"<p>Your neighbours:</p><ul>{''.join(rows)}</ul>"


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
    def plan_generation(self, experiment, population, generation):
        """In the changing condition, apply last round's cuts and mutual link requests."""
        if population.label != "changing":
            return None
        actions = self.get_outputs(generation - 1, population)
        edges = self.get_network_structure(generation - 1, population)["edges"]
        linked = {tuple(sorted((e["origin"], e["target"]))) for e in edges}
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

    timeline = get_timeline()

    test_n_bots = GROUP_SIZE * N_GROUPS
    test_mode = "parallel"

    def test_check_bots(self, bots: List[Bot]):
        super().test_check_bots(bots)
        trial_maker = self.timeline.get_trial_maker("cooperation")
        populations = GraphChainPopulation.query.filter_by(
            trial_maker_id="cooperation"
        ).all()
        assert sorted(p.label for p in populations) == sorted(CONDITIONS)

        def links(population, generation):
            edges = trial_maker.get_network_structure(generation, population)["edges"]
            return {tuple(sorted((e["origin"], e["target"]))) for e in edges}

        ring = links(populations[0], 0)
        for population in populations:
            if population.label == "fixed":
                assert all(links(population, g) == ring for g in range(N_ROUNDS + 1))
            else:
                # After round 1, B and D ask for each other; after round 2,
                # A's neighbours cut it off for not cooperating.
                assert links(population, 1) == ring | {(1, 3)}
                assert links(population, 2) == {(1, 2), (2, 3), (1, 3)}
