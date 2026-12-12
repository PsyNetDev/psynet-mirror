"""
Graph chains whose vertices are held by the members of a sync group.

:class:`HeldGraphChainTrialMaker` gives each member of a group one vertex of
the group's own population and runs the population in rounds: every member
answers their vertex's node, then the group's last arrival at the round
barrier ends the generation and starts the next. Planning, growth and the
assignment of vertices therefore happen in that participant request, inside
the barrier's release, rather than in the growth poller, which this trial
maker switches off.

Members keep their vertex for as long as they stay; a vertex leaves the
network with the last member who held it, unless ``replace_leavers`` keeps it
for a newcomer. See :mod:`psynet.trial.graph` for the network structure
tables that both trial makers share.
"""

from contextvars import ContextVar
from typing import Callable, Literal, Optional, Sequence, Type, Union

from dallinger import db
from sqlalchemy import false, func, select

from ..db import forbid_commits, is_transient_transaction_error
from ..sync import (
    LateAction,
    SimpleSyncGroup,
    SyncGroupRound,
    _execute_advisory_xact_lock,
)
from ..utils import (
    NoArgumentProvided,
    call_function_with_context,
    get_logger,
)
from .graph import (
    GraphChainGeneration,
    GraphChainNode,
    GraphChainPopulation,
    GraphChainTrial,
    GraphChainTrialMaker,
    GraphChainVertex,
)
from .main import TrialNode, _record_sync_group

logger = get_logger()


#: Whether a held round is ending, so that ``plan_generation`` can read the
#: outputs of vertices that nobody answered.
_round_ending = ContextVar("held_graph_round_ending", default=False)


def _live_game_refusal(trial_maker_id, trial_class):
    """Return the error for a trial class that plays a live game with vertex holders."""
    return TypeError(
        f"Trial maker {trial_maker_id!r}: {trial_class.__name__} plays a live "
        "game, which would let the vertices held by its players influence "
        "each other within a generation. With vertex holders, influence "
        "passes only along edges, from one generation to the next."
    )


class _PlanFailed(Exception):
    """``score_generation`` or ``plan_generation`` raised, or a plan couldn't be applied, during a round's release."""

    def __init__(self, generation, hook):
        super().__init__(f"{hook} failed for generation {generation}")
        self.generation = generation
        self.hook = hook


class HeldGraphChainTrialMaker(GraphChainTrialMaker):
    """
    A graph chain trial maker that runs the network with the same people throughout.

    Each group of ``sync_group_type`` gets its own population, built from
    ``network_structure`` when the group first reaches the trial maker, and
    each member holds a vertex. Every generation is a round: each member
    answers their vertex's node, and once the whole group has finished, every
    vertex grows at once. See :ref:`graph_chains_vertex_holders`.

    Members keep their vertex from round to round, and newcomers admitted to
    the group at the start of a round take any vacant vertices. A member never
    moves to another vertex, which would carry what they saw outside the
    network's edges: if :meth:`plan_generation` removes the vertex of a member
    who stays, that member finishes. By default, a member who leaves the group
    takes their vertex out of the network.

    Members influence each other only along edges, from one round to the
    next, so the trial class can't play a live game, which would let them
    influence each other within a round. The node class must define
    :meth:`~GraphChainNode.content_without_responses`.

    The parameters not listed below are as for :class:`GraphChainTrialMaker`.

    Parameters
    ----------
    network_structure
        One structure, as for :class:`GraphChainTrialMaker`, or a function
        that returns one, which is called when a group first reaches the
        trial maker. The function can take ``group``, the sync group, and
        ``population_number``, the number its population will get, counting
        from 0, for example to alternate conditions with
        ``CONDITIONS[population_number % 2]``.

    sync_group_type
        The type of group whose members hold the vertices.

    n_generations
        How many rounds the group plays. The final nodes, at generation
        ``n_generations``, take no trials.

    tenure
        If set, members retire after answering this many rounds: they leave
        the group and move on in the timeline, and their vertex stays, vacant,
        for a newcomer. Members who joined together retire together.

    replace_leavers
        If ``True``, the vertex of a member who leaves the group stays, vacant,
        for a newcomer, instead of leaving the network.
    """

    _answers_are_groups = False

    def __init__(
        self,
        *,
        id_,
        node_class: Type[GraphChainNode],
        trial_class: Type[GraphChainTrial],
        network_structure,
        sync_group_type: str,
        n_generations: int,
        check_performance_at_end: bool,
        check_performance_every_trial: bool,
        tenure: Optional[int] = None,
        replace_leavers: bool = False,
        target_n_participants: Optional[int] = None,
        n_participants_completion: Literal["experiment", "trial_maker"] = "experiment",
        fail_trials_on_premature_exit: bool = False,
        fail_trials_on_participant_performance_check: bool = False,
        sync_group_max_wait_time: Optional[Union[float, Callable]] = NoArgumentProvided,
        sync_group_max_wait_action: Literal["fail", "leave_group"] = "fail",
        sync_group_late_after: Optional[float] = None,
        sync_group_late_action: Optional[LateAction] = None,
        sync_group_also_leave: Optional[Sequence[str]] = None,
        sync_group_waiting_message=None,
        sync_group_newcomer_max_wait: Optional[float] = None,
    ):
        if tenure is not None and (not isinstance(tenure, int) or tenure < 1):
            raise ValueError(
                f"Trial maker {id_!r}: tenure must be a positive integer, got {tenure!r}."
            )
        if sync_group_type is None:
            raise ValueError(
                f"Trial maker {id_!r}: vertex holders are the members of a "
                "sync group, so sync_group_type is required."
            )
        if trial_class.live_game_class is not None:
            raise _live_game_refusal(id_, trial_class)
        if (
            node_class.content_without_responses
            is GraphChainNode.content_without_responses
        ):
            raise TypeError(
                f"{node_class.__name__} is used with vertex holders, so it "
                "must define content_without_responses(experiment): the node's "
                "content when nobody answered this round, because its member "
                "timed out or no member held the vertex.\n"
                "- If the content is a state that persists, such as an estimate "
                "or opinion, return self.own_content to keep it.\n"
                "- If it is an action taken each round, such as a contribution "
                'or vote, return a "no action" value, such as None or 0.'
            )
        if node_class.async_on_deploy is not TrialNode.async_on_deploy:
            raise TypeError(
                f"{node_class.__name__} defines async_on_deploy, which "
                "vertex holders don't support: the next round's trials start "
                "as soon as its nodes exist, before an async job could run."
            )
        self.tenure = tenure
        self.replace_leavers = replace_leavers
        super().__init__(
            id_=id_,
            node_class=node_class,
            trial_class=trial_class,
            network_structure=network_structure,
            expected_trials_per_participant=min(tenure or n_generations, n_generations),
            max_trials_per_participant=n_generations,
            chains_per_participant=None,
            n_generations=n_generations,
            check_performance_at_end=check_performance_at_end,
            check_performance_every_trial=check_performance_every_trial,
            recruit_mode=None if target_n_participants is None else "n_participants",
            target_n_participants=target_n_participants,
            n_participants_completion=n_participants_completion,
            fail_trials_on_premature_exit=fail_trials_on_premature_exit,
            fail_trials_on_participant_performance_check=fail_trials_on_participant_performance_check,
            wait_for_previous_generation=True,
            sync_group_type=sync_group_type,
            sync_group_max_wait_time=sync_group_max_wait_time,
            sync_group_max_wait_action=sync_group_max_wait_action,
            sync_group_late_after=sync_group_late_after,
            sync_group_late_action=sync_group_late_action,
            sync_group_also_leave=sync_group_also_leave,
            sync_group_waiting_message=sync_group_waiting_message,
            sync_group_newcomer_max_wait=sync_group_newcomer_max_wait,
        )

    # Members who sit out a round wait at the round's barrier, whose own
    # settings limit the wait. A class attribute, because the timeline is
    # built during ``__init__``.
    max_time_waiting_for_trial = None

    @staticmethod
    def _starting_structures(id_, network_structure):
        if isinstance(network_structure, (list, tuple)):
            raise ValueError(
                f"Trial maker {id_!r}: each group is one population, so pass "
                "one network structure, or a function that returns one for a "
                "group, not a list."
            )
        return []

    @property
    def n_populations(self) -> int:
        """How many populations the groups have started so far."""
        return GraphChainPopulation.query.filter_by(trial_maker_id=self.id).count()

    def create_networks_across(self, experiment):
        """Do nothing: each group's population is created when the group arrives."""

    grows_from_poller = False

    def prepare_to_grow(self, experiment):
        """Do nothing: each round is planned when the group finishes the previous one."""

    def network_ready_to_grow_condition(self, network_cls=None, node_cls=None):
        """Never grow from the poller: a population grows when its group finishes a round."""
        return false()

    def get_networks_ready_to_grow(self, network_ids=None):
        """Return no networks: a population grows when its group finishes a round."""
        return []

    def _grow_after_finalized(self, node):
        """Do nothing: a population grows when its group finishes a round."""

    def _node_output(self, node, experiment, participant):
        return node.create_seed(experiment, participant, with_holders=True)

    def _store_output(self, node, experiment):
        """Store the node's output whatever its trials: a round ends with the answers it has."""
        node.create_seed(experiment, None, with_holders=True)

    def _try_to_prepare_trial_group(self, group, participants):
        """End the group's last round and start its next one."""
        from ..experiment import get_experiment

        experiment = get_experiment()
        with forbid_commits(f"{type(self).__name__} round with vertex holders"):
            population = (
                GraphChainPopulation.query.filter_by(
                    trial_maker_id=self.id, sync_group_id=group.id
                )
                .with_for_update()
                .one_or_none()
            )
            if population is None:
                population = self._create_group_population(experiment, group)
        self._init_released_members(group, participants, experiment)
        last_round = self._last_round(group)
        if self._still_processing(last_round):
            # The nodes' outputs need these answers, so the group comes back
            # to the barrier once they are processed.
            for member in participants:
                member.current_trial, member.trial_status = None, "wait"
            return
        self._close_group_rounds(group)
        members = sorted(participants, key=lambda p: p.id)
        try:
            with db.session.begin_nested():
                # Inside the savepoint, so that a commit in plan_generation
                # can't release it.
                with forbid_commits(f"{type(self).__name__} round with vertex holders"):
                    self._start_held_round(
                        experiment, group, population, members, last_round
                    )
        except _PlanFailed as failure:
            with forbid_commits(f"{type(self).__name__} round with vertex holders"):
                self._fail_group(group, population, members, failure)
            return
        self._start_group_round(group, members)

    def _fail_group(self, group, population, members, failure):
        """Record a failed plan, notifying the researcher, then fail the group's members and close it.

        Called while handling ``failure``, after the round's changes were rolled back.
        """
        error = failure.__cause__
        label = f" ({population.label})" if population.label else ""
        self._report_growth_error(
            error,
            f"{type(self).__name__} {self.id!r}: {failure.hook} failed for "
            f"population {population.number}{label} at generation "
            f"{failure.generation}, so the population ended and its group's "
            "members were failed.",
        )
        if isinstance(group, SimpleSyncGroup):
            group.waits_when_empty = False
            if group.accepts_top_ups:
                group._close_to_top_ups()
        for member in members:
            group._remove_without_quorum_check(member, "group_dissolved")
            member.fail(f"{failure.hook} failed")
            member.current_trial, member.trial_status = None, "exit"
        group.check_numbers()
        if group.n_active_participants == 0:
            group.close()

    def _create_group_population(self, experiment, group):
        """Create the population of a group reaching the trial maker for the first time."""
        _execute_advisory_xact_lock(
            db.session, f"graph_chain_population:{self.id}", wait=True
        )
        last = db.session.scalar(
            select(func.max(GraphChainPopulation.number)).where(
                GraphChainPopulation.trial_maker_id == self.id
            )
        )
        number = 0 if last is None else last + 1
        structure = self.network_structure
        if callable(structure):
            structure = call_function_with_context(
                structure, group=group, population_number=number
            )
        population = self._create_population(
            experiment, number, structure, sync_group_id=group.id
        )
        # Newcomers can resume the population after every member has left,
        # for example when a whole cohort retires together.
        if isinstance(group, SimpleSyncGroup):
            group.waits_when_empty = True
        db.session.flush()
        return population

    def _start_held_round(self, experiment, group, population, members, last_round):
        """Grow the population past the round just finished, if any, then give the members their vertices for the next one."""
        previous, played = self._previous_holders(last_round)
        if population.generation is None:
            population.generation = 0
        elif played != population.generation:
            # Nobody played the current generation, because every member
            # had left before it started, so it starts now.
            previous = {}
        else:
            if population.generation + 1 < self.n_generations:
                members, retired = self._retire_members(group, members)
            else:
                retired = []
            kept = {m.id for m in members} | {m.id for m in retired}
            if self.replace_leavers:
                kept |= set(previous)
            self._end_held_generation(experiment, population, kept, previous)
            population.generation += 1
        generation = population.generation
        heads = {
            network.vertex_id: network.head
            for network in self.network_class.query.filter_by(
                trial_maker_id=self.id, population=population.number, failed=False
            )
            if network.head is not None
            and network.head.degree == generation
            and network.target_n_nodes > generation
        }
        if not heads:
            # The last generation is over, or no vertex is left to hold, so
            # newcomers would have nothing to join.
            if isinstance(group, SimpleSyncGroup):
                group.waits_when_empty = False
            if group.accepts_top_ups:
                group._close_to_top_ups()
            for member in members:
                if generation < self.n_generations:
                    group.remove_participant(member, reason="finished")
                member.current_trial, member.trial_status = None, "exit"
            return
        # A member never moves to another vertex, so one whose vertex has
        # left the network finishes.
        homeless = [
            m for m in members if m.id in previous and previous[m.id] not in heads
        ]
        for member in homeless:
            group.remove_participant(member, reason="finished")
            member.current_trial, member.trial_status = None, "exit"
        members = [m for m in members if m not in homeless]
        member_ids = {m.id for m in members}
        holders = {
            pid: vertex_id for pid, vertex_id in previous.items() if pid in member_ids
        }
        vacant = [v for v in sorted(heads) if v not in holders.values()]
        for member in members:
            if member.id not in holders and vacant:
                holders[member.id] = vacant.pop(0)
        for member in members:
            if member.id not in holders:
                member.current_trial, member.trial_status = None, "wait"
                continue
            trial = self._create_trial(
                node=heads[holders[member.id]],
                participant=member,
                experiment=experiment,
                trial_class=self.trial_class,
            )
            _record_sync_group(trial, member, group)
            member.current_trial, member.trial_status = trial, "available"

    def _retire_members(self, group, members):
        """Retire members whose tenure is over.

        Returns the members staying for the next round and those who retired.
        """
        tenure = self.tenure
        if tenure is None:
            return members, []
        trials = {}
        for trial in GraphChainTrial.query.filter(
            GraphChainTrial.trial_maker_id == self.id,
            GraphChainTrial.sync_group_id == group.id,
            GraphChainTrial.participant_id.in_([m.id for m in members]),
        ).order_by(GraphChainTrial.id):
            trials.setdefault(trial.participant_id, []).append(trial)
        staying, retired = [], []
        for member in members:
            if len(trials.get(member.id, [])) < tenure:
                staying.append(member)
                continue
            retired.append(member)
            group.remove_participant(member, reason="finished")
            member.current_trial, member.trial_status = None, "exit"
        return staying, retired

    def _unfinished_vertices(self, generation, population, nodes):
        # When a round ends, its vertices have finished even if nobody
        # answered them, because they pass on content_without_responses.
        if _round_ending.get():
            return []
        return super()._unfinished_vertices(generation, population, nodes)

    def _last_round(self, group):
        return (
            SyncGroupRound.query.filter_by(
                sync_group_id=group.id, trial_maker_id=self.id
            )
            .order_by(SyncGroupRound.number.desc())
            .first()
        )

    @staticmethod
    def _still_processing(last_round):
        """
        Whether a trial of the last round has been answered but not finalized yet.

        That covers a pending asset deposit or async post-trial, and the moment
        after an async job succeeds and before its trial is finalized.
        """
        return last_round is not None and any(
            not trial.failed
            and not trial.finalized
            and (
                trial.complete
                or trial.asset_deposit_pending
                or trial.async_post_trial_pending
            )
            for trial in last_round.trials
        )

    @staticmethod
    def _previous_holders(last_round):
        """Return the vertex each member answered in the group's last round, by participant ID, and that round's generation."""
        if last_round is None or not last_round.trials:
            return {}, None
        holders = {
            trial.participant_id: trial.node.vertex_id for trial in last_round.trials
        }
        return holders, last_round.trials[0].node.degree

    def _end_held_generation(self, experiment, population, kept_ids, previous):
        """Fix the next generation's structure, then grow every vertex of the population into it.

        A vertex stays while any member of ``kept_ids`` held it last round.
        """
        generation = population.generation + 1
        ending = _round_ending.set(True)
        hook, hook_generation = "score_generation", generation - 1
        try:
            if self.scores_generations:
                self._score_generation(experiment, population, generation - 1)
            hook, hook_generation = "plan_generation", generation
            if generation < self.n_generations:
                change = self.plan_generation(experiment, population, generation) or {}
                self._apply_network_structure_change(
                    population.number, generation, change
                )
        except Exception as err:
            if is_transient_transaction_error(err):
                raise
            raise _PlanFailed(hook_generation, hook) from err
        finally:
            _round_ending.reset(ending)
        if generation < self.n_generations:
            # A vertex leaves with the last of its members. The plan saw the
            # network as it was, so it may already have removed the vertex.
            leavers = sorted(
                set(previous.values())
                - {v for pid, v in previous.items() if pid in kept_ids}
                - set(change.get("remove_vertices", []))
            )
            self._apply_network_structure_change(
                population.number, generation, {"remove_vertices": leavers}
            )
            if leavers:
                change = {
                    **change,
                    "remove_vertices": leavers
                    + list(change.get("remove_vertices", [])),
                }
            db.session.add(
                GraphChainGeneration(
                    trial_maker_id=self.id,
                    population=population.number,
                    generation=generation,
                    change=change,
                )
            )
        for network in self.network_class.query.filter_by(
            trial_maker_id=self.id, population=population.number, failed=False
        ):
            head = network.head
            if head.degree == generation - 1 and network.target_n_nodes >= generation:
                self.grow_network(network, experiment, check_readiness=False)
        for vertex in self._vertices_without_networks().filter(
            GraphChainVertex.population == population.number,
            GraphChainVertex.first_generation == generation,
        ):
            self._start_vertex(experiment, vertex)
        db.session.flush()
