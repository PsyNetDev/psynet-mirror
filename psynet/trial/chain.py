"""Chain-based trial assignment and network growth.

Chain trial makers discover available networks, apply chain eligibility rules,
then select one chain and resolve its head to the node used for trial creation.
Static trial makers reuse the availability checks but adapt candidate networks
to nodes before filtering and selection.

Blocks are strict phases. ``ChainTrialMaker._select_trial_node`` is the only
place that moves a participant between blocks: it searches the current block
and moves on only when ``should_finish_block`` says so or the block has
nothing left to give. Within a block, the ``chain_order`` / ``node_order``
setting is either dynamic (``"balanced"``, ``"random"``: decided by SQL at
each trial) or planned (``"listed"``, a function: decided once when the
participant enters the block and stored on their module state). A planned
item, or the current chain when ``interleave_chains=False``, is the
participant's focus; selection waits for it when it is busy rather than
moving on.
"""

import inspect
import random
from dataclasses import dataclass
from typing import (
    Any,
    Callable,
    Iterable,
    List,
    Literal,
    Optional,
    Sequence,
    Type,
    Union,
)

from dallinger import db
from dallinger.models import Vector
from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    and_,
    case,
    false,
    func,
    or_,
    true,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.associationproxy import association_proxy
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import contains_eager, defer, relationship
from sqlalchemy.sql.expression import not_, select
from tqdm import tqdm

from ..data import SQLMixinDallinger
from ..db import forbid_commits
from ..field import PythonList, PythonObject, VarStore
from ..page import wait_while
from ..participant import Participant
from ..sync import LateAction, SyncGroup
from ..timeline import is_list_of
from ..utils import (
    NoArgumentProvided,
    call_function_with_context,
    deep_copy,
    get_logger,
    is_method_overridden,
    log_time_taken,
    negate,
)
from .main import (
    NetworkTrialMaker,
    NetworkTrialMakerState,
    Selection,
    Trial,
    TrialNetwork,
    TrialNode,
)

logger = get_logger()


@dataclass(frozen=True)
class Candidate:
    """Connect a selection-hook value to its already-loaded network.

    ``value`` is the paradigm-specific object exposed to experiment authors:
    a network for chain trial makers and a node for static trial makers.
    ``network`` is the backing object used internally for capacity, asynchronous
    state, and block checks.

    Keeping both references together is intentional. In particular, static
    discovery must not recover the network through ``node.network``: that
    reverse ORM relationship is not populated when ``network.head`` is loaded
    and would issue lazy queries for every candidate.
    """

    value: Any
    network: "ChainNetwork"


def _trial_status(trial, *, held=False, output_without_responses=False):
    """Classify an assignment, independently of whether it is a repeat.

    Works on both trials and selected rows. A held round can discard a
    response even after an earlier barrier recorded that the holder stayed.
    Only held rounds discard timeouts; ordinary chains can summarize them.
    """
    if trial.failed:
        return "failed"
    if held and (
        trial.left_sync_group_mid_trial
        or (output_without_responses and not trial.finalized)
    ):
        return "abandoned"
    if trial.finalized:
        return "timed out" if trial.time_limit_reached else "complete"
    if trial.complete or trial.async_post_trial_pending or trial.asset_deposit_pending:
        return "processing"
    return "in progress"


def _viable_answer(trial=Trial):
    """SQL: a non-repeat assignment reserves capacity until it fails."""
    return and_(trial.is_repeat_trial.is_(False), trial.failed.is_(False))


def _submitted_answer(trial=Trial):
    """SQL: recruitment credits a response even while it is processing."""
    return and_(_viable_answer(trial), trial.complete.is_(True))


def _finalized_answer(trial=Trial):
    """SQL: chain growth requires processing to have finished too."""
    return and_(_submitted_answer(trial), trial.finalized.is_(True))


def _answer_key(trial_table):
    """Return a SQL expression with one value per answer: the trial's group, or the trial itself if it has none."""
    return func.coalesce(trial_table.c.sync_group_id, -trial_table.c.id)


def _answer_count(by_group):
    """Return a SQL count of trials, or of the groups that made them."""
    if by_group:
        return func.count(_answer_key(Trial.__table__).distinct())
    return func.count()


def _count_viable_trials_for_nodes(
    node_ids: Iterable[int], by_group: bool = False
) -> dict[int, int]:
    """Return viable trial counts keyed by node ID, or group counts with ``by_group``."""

    ids = list(dict.fromkeys(node_id for node_id in node_ids if node_id is not None))
    if not ids:
        return {}
    rows = (
        db.session.query(Trial.node_id, _answer_count(by_group))
        .filter(Trial.node_id.in_(ids), _viable_answer())
        .group_by(Trial.node_id)
        .all()
    )
    return {node_id: count for node_id, count in rows}


def count_viable_trials_for_nodes(node_ids: Iterable[int]) -> dict[int, int]:
    """Return viable trial counts keyed by node id.

    A viable trial is non-failed and not a repeat trial.
    """
    return _count_viable_trials_for_nodes(node_ids)


def _trial_selection_docs_url():
    from .. import __version__
    from ..local_docs import published_docs_url

    return (
        f"{published_docs_url(__version__)}code/writing_a_trial_maker.html"
        "#trial-selection-performance"
    )


_DYNAMIC_ORDERS = ("balanced", "random")
_PLANNED_ORDERS = ("listed",)
# Simultaneous balanced selections beyond this many share a node.
_UNCLAIMED_POOL_SIZE = 20


def _trial_order_docs_url():
    from .. import __version__
    from ..local_docs import published_docs_url

    return (
        f"{published_docs_url(__version__)}code/writing_a_trial_maker.html#trial-order"
    )


def _reject_removed_balance_argument(name, value, replacement):
    if value is None:
        return
    new_value = "balanced" if value else "random"
    raise TypeError(
        f"{name} was removed in PsyNet 14. Pass {replacement}={new_value!r} instead. "
        f"See {_trial_order_docs_url()}."
    )


def _validate_block_order(value):
    if value in ("random", "listed") or callable(value):
        return value
    if (
        isinstance(value, (list, tuple))
        and value
        and all(isinstance(b, str) for b in value)
    ):
        return list(value)
    raise ValueError(
        "block_order must be 'random', 'listed', a non-empty list of block names, or a "
        f"function returning one; got {value!r}."
    )


def _order_setting_values(value):
    """Return the orders in a node_order / chain_order setting, which may be a per-block dict."""
    return list(value.values()) if isinstance(value, dict) else [value]


def _validate_order_setting(value, argument_name):
    """Check a node_order / chain_order value, including every value of a dict."""
    for item in _order_setting_values(value):
        if not (item in _DYNAMIC_ORDERS or item in _PLANNED_ORDERS or callable(item)):
            raise ValueError(
                f"{argument_name} must be 'balanced', 'random', 'listed', a function, "
                f"or a dict mapping every block to one of these; got {item!r}."
            )
    return value


# Arguments that call_function_with_context can supply to any order function.
_CONTEXT_ARGUMENTS = ("participant", "experiment", "assets", "trial_maker")


def _check_order_function(function, argument_name, item_argument):
    """Reject order functions with required arguments PsyNet cannot supply."""
    allowed = (*_CONTEXT_ARGUMENTS, item_argument)
    if argument_name != "block_order":
        allowed += ("block",)
    unknown = [
        name
        for name, parameter in inspect.signature(function).parameters.items()
        if name not in allowed
        and parameter.default is inspect.Parameter.empty
        and parameter.kind
        not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]
    if unknown:
        raise TypeError(
            f"The {argument_name} function takes {', '.join(unknown)}, which PsyNet "
            f"cannot supply. It may take any of {', '.join(allowed)}, by name. "
            f"See {_trial_order_docs_url()}."
        )


def _is_planned_order(value):
    return value in _PLANNED_ORDERS or callable(value)


def _uses_planned_order(setting):
    """Whether a node_order / chain_order setting plans any block."""
    return any(_is_planned_order(value) for value in _order_setting_values(setting))


def _network_needs_trials(network):
    """Return whether a busy network will still need trials once it is free.

    The in-memory form of the check in
    :meth:`ChainTrialMaker._busy_candidates_need_trials`.
    """
    head = network.head
    if network.async_post_grow_network_pending or (
        head is not None and head.async_on_deploy_pending
    ):
        return True
    return (
        head is not None
        and bool(head.can_spawn)
        and (network.max_size is None or head.degree + 1 < network.max_size)
    )


def _viable_trial_count_expression(node_id, by_group=False):
    """Return a correlated expression counting viable trials for a node ID.

    ``count(*)`` keeps the count answerable from ``ix_trial_viable_node_id``
    alone; balanced selection evaluates it once per candidate node. With
    ``by_group``, it counts the groups that made the trials instead.
    """

    return (
        select(_answer_count(by_group))
        .select_from(Trial)
        .where(Trial.node_id == node_id, _viable_answer())
        .scalar_subquery()
    )


def count_viable_trials_for_node(node_id: int, by_group: bool = False) -> int:
    """Return the number of viable trials for one node, or of groups with ``by_group``."""
    return _count_viable_trials_for_nodes([node_id], by_group).get(node_id, 0)


def count_completed_trials_for_networks(
    network_ids: Iterable[int],
) -> dict[int, int]:
    """Return completed trial counts keyed by network id.

    Counts completed, non-failed, non-repeat trials.
    """
    ids = [network_id for network_id in network_ids if network_id is not None]
    if not ids:
        return {}
    rows = (
        db.session.query(Trial.network_id, func.count(Trial.id))
        .filter(Trial.network_id.in_(ids), _submitted_answer())
        .group_by(Trial.network_id)
        .all()
    )
    return {network_id: count for network_id, count in rows}


def count_completed_trials_for_network(network_id: int) -> int:
    """Count completed, non-failed, non-repeat trials in a network."""
    return count_completed_trials_for_networks([network_id]).get(network_id, 0)


def count_participant_trials_in_trial_maker(module_state_id: int) -> int:
    """Count trials owned by a chain trial-maker module state."""
    return (
        db.session.query(func.count(Trial.id))
        .filter(Trial.module_state_id == module_state_id)
        .scalar()
    )


def count_participant_trials_in_block(module_state_id: int, block_position: int) -> int:
    """Count trials for a module state at a given block position.

    ``block_position`` is defined on :class:`ChainTrial`, not the base Trial.
    """
    return (
        db.session.query(func.count(ChainTrial.id))
        .filter(
            ChainTrial.module_state_id == module_state_id,
            ChainTrial.block_position == block_position,
        )
        .scalar()
    )


# class HasSeed:
#     # Mixin class that provides a 'seed' slot.
#     # See https://docs.sqlalchemy.org/en/14/orm/inheritance.html#resolving-column-conflicts
#     @declared_attr
#     def seed(cls):
#         return cls.__table__.c.get(
#             "seed", Column(JSONB, server_default="{}", default=lambda: {})
#         )
#
#     __extra_vars__ = {}
#     register_extra_var(__extra_vars__, "seed", field_type=dict)

# Vector.type = Column(String(50))
# Vector.__mapper_args__ = {"polymorphic_on": Vector.type, "polymorphic_identity": "vector"}


class ChainVector(SQLMixinDallinger, Vector):
    def __init__(self, origin, destination):
        """
        Patched version of ``dallinger.models.Vector`` that does not assume that
        ``origin`` or ``destination`` have been committed to the database yet.
        """
        self.origin = origin
        self.destination = destination
        self.network = self.origin.network


class ChainNetwork(TrialNetwork):
    """
    Implements a network in the form of a chain.
    Intended for use with :class:`~psynet.trial.chain.ChainTrialMaker`.
    Typically the user won't have to override anything here,
    but they can optionally override :meth:`~psynet.trial.chain.ChainNetwork.validate`.

    Parameters
    ----------

    experiment
        An instantiation of :class:`psynet.experiment.Experiment`,
        corresponding to the current experiment.

    chain_type
        Either ``"within"`` for within-participant chains,
        or ``"across"`` for across-participant chains.

    trials_per_node
        Number of satisfactory trials to be received by the last node
        in the chain before another chain will be added.
        Most paradigms have this equal to 1.

    target_n_nodes
        Indicates the target number of nodes for that network.
        In a network with one trial per node, the total number of nodes will generally
        be one greater than the total number of trials. This is because
        we start with one node, representing the random starting location of the
        chain, and each new trial takes us to a new node.

    participant
        Optional participant with which to associate the network.

    id_within_participant
        If ``participant is not None``, then this provides an optional ID for the network
        that is unique within a given participant.

    sync_group_type : Optional[str]
        The ``sync_group_type`` attribute of the trial maker that owns this network.

    sync_group : Optional[SyncGroup]
        The SyncGroup that owns this network (normally only relevant for within-style chains).


    Attributes
    ----------

    target_n_trials : int or None
        Indicates the target number of trials for that network.
        Left empty by default, but can be set by custom ``__init__`` functions.

    var : :class:`~psynet.field.VarStore`
        A repository for arbitrary variables; see :class:`~psynet.field.VarStore` for details.

    participant_id : int
        The ID of the associated participant, or ``None`` if there is no such participant.
        Set by default in the ``__init__`` function.

    id_within_participant
        If ``participant is not None``, then this provides an optional ID for the network
        that is unique within a given participant.
        Set by default in the ``__init__`` function.

    chain_type
        Either ``"within"`` for within-participant chains,
        or ``"across"`` for across-participant chains.
        Set by default in the ``__init__`` function.

    trials_per_node
        Number of satisfactory trials to be received by the last node
        in the chain before another chain will be added.
        Most paradigms have this equal to 1.
        Set by default in the ``__init__`` function.
    """

    nodes_can_spawn = True

    chain_type = Column(String)
    head_id = Column(Integer, ForeignKey("node.id"))
    trials_per_node = Column(Integer)
    definition = Column(PythonObject)
    context = Column(PythonObject)
    block = Column(String, index=True)

    head = relationship(
        "ChainNode", foreign_keys=[head_id], post_update=True, lazy="joined"
    )

    def __init__(
        self,
        trial_maker_id: str,
        start_node,
        experiment,
        chain_type: str,
        trials_per_node: int,
        target_n_nodes: int,
        participant=None,
        id_within_participant: Optional[int] = None,
        sync_group_type: Optional[str] = None,
        sync_group: Optional[SyncGroup] = None,
    ):
        super().__init__(
            trial_maker_id,
            experiment,
            sync_group_type=sync_group_type,
            sync_group=sync_group,
        )
        db.session.add(self)

        if participant is not None:
            self.id_within_participant = id_within_participant
            self.participant_id = participant.id
            self.participant = participant

        self.chain_type = chain_type
        self.trials_per_node = trials_per_node
        self.target_n_nodes = target_n_nodes
        self.target_n_trials = (target_n_nodes - start_node.degree) * trials_per_node

        self.definition = self.make_definition()
        self.block = start_node.block

        if start_node.participant_group:
            self.participant_group = start_node.participant_group
        elif isinstance(self.definition, dict):
            try:
                self.participant_group = self.definition["participant_group"]
            except KeyError:
                pass
        else:
            self.participant_group = "default"

        db.session.add(start_node)
        self.add_node(start_node)
        start_node.check_on_deploy()

        self.validate()

    def validate(self):
        """
        Runs at the end of the constructor function to check that the
        network object has a legal structure. This can be useful for
        checking that the user hasn't passed illegal argument values.
        """
        pass

    def make_definition(self):
        """
        Derives the definition for the network.
        This definition represents some collection of attributes
        that is shared by all nodes/trials in a network,
        but that may differ between networks.

        Suppose one wishes to have multiple networks in the experiment,
        each characterised by a different value of an attribute
        (e.g. a different color).
        One approach would be to sample randomly; however, this would not
        guarantee an even distribution of attribute values.
        In this case, a better approach is to use the
        :meth:`psynet.trial.chain.ChainNetwork.balance_across_networks`
        method, as follows:

        ::

            colors = ["red", "green", "blue"]
            return {
                "color": self.balance_across_networks(colors)
            }

        See :meth:`psynet.trial.chain.ChainNetwork.balance_across_networks`
        for details on how this balancing works.

        Returns
        -------

        object
            By default this returns an empty dictionary,
            but this can be customised by subclasses.
            The object should be suitable for serialisation to JSON.
        """
        return {}

    def balance_across_networks(self, values: list):
        """
        Chooses a value from a list, with choices being balanced across networks.
        Relies on the fact that network IDs are guaranteed to be consecutive.
        sequences of integers.

        Suppose we wish to assign our networks to colors,
        and we want to balance color assignment across networks.
        We might write the following:

        ::

            colors = ["red", "green", "blue"]
            chosen_color = self.balance_across_networks(colors)

        In across-participant chain designs,
        :meth:`~psynet.trial.chain.ChainNetwork.balance_across_networks`
        will ensure that the distribution of colors is maximally uniform across
        the experiment by assigning
        the first network to red, the second network to green, the third to blue,
        then the fourth to red, the fifth to green, the sixth to blue,
        and so on. This is achieved by referring to the network's
        :attr:`~psynet.trial.chain.ChainNetwork.id`
        attribute.
        In within-participant chain designs,
        the same method is used but within participants,
        so that each participant's first network is assigned to red,
        their second network to green,
        their third to blue,
        then their fourth, fifth, and sixth to red, green, and blue respectively.

        Parameters
        ----------

        values
            The list of values from which to choose.

        Returns
        -------

        Object
            An object from the provided list.
        """
        # This ensures that ``self.id`` is available even if the object has yet to be committed to the database
        db.session.flush()

        if self.chain_type == "across":
            id_to_use = self.id
        elif self.chain_type == "within":
            id_to_use = self.id_within_participant
        else:
            raise RuntimeError(f"Unexpected chain_type: {self.chain_type}")

        return values[id_to_use % len(values)]

    @property
    def target_n_nodes(self):
        return self.max_size

    @target_n_nodes.setter
    def target_n_nodes(self, target_n_nodes):
        self.max_size = target_n_nodes

    @property
    def degree(self):
        if self.head is None:
            return 0
        else:
            return self.head.degree

    def add_node(self, node):
        previous_head = self.head
        node.set_network(self)
        # ``can_spawn`` is structural: it says whether this node is ever allowed
        # to create a child. Dynamic readiness is computed live from trials.
        node.can_spawn = self.nodes_can_spawn and node.degree < self.max_size
        # A start node usually has degree 0, but can start later, for example
        # when a graph vertex joins at a later generation.
        if previous_head is None:
            self.context = node.context
        else:
            vector = ChainVector(origin=previous_head, destination=node)
            db.session.add(vector)
            previous_head.child = node
            node.parent = previous_head
        if node.degree >= self.max_size:
            # Setting full=True means that no participants will be assigned to the final node,
            # and it'll just be used as a summary of the chain's final state.
            #
            # Note: We avoid calling self.calculate_full because it involves a database query.
            self.full = True
        self.head = node

    @property
    def n_trials_still_required(self):
        """How many more answers this chain needs: trials, or groups with ``groups_per_node``."""
        assert self.target_n_trials is not None
        if self.full or self.failed:
            return 0
        return self.trial_maker._n_answers_still_required_in_networks([self.id])

    @hybrid_property
    def ready_to_spawn(self):
        raise AttributeError(
            "ChainNetwork.ready_to_spawn has been removed. Network growth now "
            "uses live readiness queries; use the trial maker's "
            "ready_to_grow_network_query() helper instead."
        )

    @ready_to_spawn.expression
    def ready_to_spawn(cls):
        raise AttributeError(
            "ChainNetwork.ready_to_spawn has been removed. Network growth now "
            "uses live readiness queries; use the trial maker's "
            "ready_to_grow_network_query() helper instead."
        )

    @hybrid_property
    def n_viable_trials_at_head(self):
        if self.head is None:
            return 0
        return _count_viable_trials_for_nodes([self.head.id]).get(self.head.id, 0)

    @n_viable_trials_at_head.expression
    def n_viable_trials_at_head(cls):
        return _viable_trial_count_expression(cls.head_id)


class ChainNode(TrialNode):
    """
    Represents a node in a chain network.
    In an experimental context, the node represents a state in the experiment;
    in particular, the last node in the chain represents a current state
    in the experiment.

    This class is intended for use with :class:`~psynet.trial.chain.ChainTrialMaker`.
    It subclasses :class:`dallinger.models.Node`.

    The most important attribute is :attr:`~psynet.trial.chain.ChainNode.definition`.
    This is the core information that represents the current state of the node.
    In a transmission chain of drawings, this might be an (encoded) drawing;
    in a Markov Chain Monte Carlo with People paradigm, this might be the current state
    from the proposal is sampled.

    The user is required to override the following abstract methods:

    * :meth:`~psynet.trial.chain.ChainNode.create_definition_from_seed`,
      which creates a node definition from the seed passed from the previous
      source or node in the chain;

    * :meth:`~psynet.trial.chain.ChainNode.summarize_trials`,
      which summarizes the trials at a given node to produce a seed that can
      be passed to the next node in the chain.

    Parameters
    ----------

    seed
        The seed which is used to initialize the node, potentially stochastically.
        This seed typically comes from either a :class:`~psynet.trial.chain.ChainSource`
        or from another :class:`~psynet.trial.chain.ChainNode`
        via the :meth:`~psynet.trial.chain.ChainNode.create_seed` method.
        For example, in a transmission chain of drawings, the seed might be
        a serialised version of the last drawn image.

    degree
        The position of the node in the chain,
        where 0 indicates the source,
        where 1 indicates the first node,
        2 the second node, and so on.

    network
        The network with which the node is to be associated.

    experiment
        An instantiation of :class:`psynet.experiment.Experiment`,
        corresponding to the current experiment.

    propagate_failure
        If ``True``, the failure of a trial is propagated to other
        parts of the experiment (the nature of this propagation is left up
        to the implementation).

    participant
        Optional participant with which to associate the node.

    Attributes
    ----------

    degree
        See the ``__init__`` function.

    child_id
        See the ``__init__`` function.

    seed
        See the ``__init__`` function.

    definition
        This is the core information that represents the current state of the node.
        In a transmission chain of drawings, this might be an (encoded) drawing;
        in a Markov Chain Monte Carlo with People paradigm, this might be the current state
        from the proposal is sampled.
        It is set by the :meth:`~psynet.trial.chain.ChainNode:create_definition_from_seed` method.

    propagate_failure
        See the ``__init__`` function.

    var : :class:`~psynet.field.VarStore`
        A repository for arbitrary variables; see :class:`~psynet.field.VarStore` for details.

    child
        The node's child (i.e. direct descendant) in the chain, or
        ``None`` if no child exists.

    target_n_trials
        The target number of trials for the node,
        set from :attr:`psynet.trial.chain.ChainNetwork.trials_per_node`.

    can_spawn
        Returns ``True`` if the node is structurally allowed to spawn a child.
        Dynamic readiness is computed live from trial state.

    complete_and_processed_trials
        Returns all completed trials associated with the node,
        excluding those that are awaiting some asynchronous processing.
        excludes failed nodes.

    completed_trials
        Returns all completed trials associated with the node.
        Excludes failed nodes and repeat trials.

    n_completed_trials
        Counts the number of completed trials associated with the node.
        Excludes failed nodes and repeat_trials.

    all_trials : list
        A list of all trials owned by that node.

    alive_trials : list
        A list of all non-failed trials owned by that node.

    failed_trials : list
        A list of all failed trials owned by that node.

    viable_trials
        Returns all viable trials associated with the node,
        i.e. all trials that have not failed.

    answered_by_reduced_group
        With ``groups_per_node``, ``True`` if a group that answered the node
        had some of its members' trials fail, so that its answer comes from
        fewer members than it started the node with. Set when the chain
        grows from the node. A group that was already smaller when it reached
        the node isn't marked.
    """

    key = Column(String, index=True)
    degree = Column(Integer)
    target_n_trials = Column(Integer)
    can_spawn = Column(Boolean, default=False, index=True)
    child_id = Column(Integer, ForeignKey("node.id"), index=True)
    parent_id = Column(Integer, ForeignKey("node.id"), index=True)
    seed = Column(PythonObject, default=lambda: {})
    context = Column(PythonObject)
    participant_group = Column(String, index=True)
    block = Column(String, index=True)
    propagate_failure = Column(Boolean)
    answered_by_reduced_group = Column(Boolean, default=False)

    child = relationship(
        "ChainNode",
        foreign_keys=[child_id],
        remote_side=TrialNode.id,
        uselist=False,
        post_update=True,
    )
    parent = relationship(
        "ChainNode",
        foreign_keys=[parent_id],
        remote_side=TrialNode.id,
        uselist=False,
        post_update=True,
    )

    @property
    def chain(self):
        return self.network

    @chain.setter
    def chain(self, value):
        self.network = value

    def __init__(
        self,
        *,
        definition=None,
        context=None,
        seed=None,
        parent=None,
        participant_group=None,
        block=None,
        assets=None,
        degree=None,
        module_id=None,
        network=None,
        experiment=None,
        participant=None,
        propagate_failure=False,
    ):
        # Read before super().__init__ adds the node to the session: a later
        # autoflush applies the column default, so self.definition becomes {}.
        preset_definition = self.definition
        super().__init__(network=network, participant=participant)

        assert not (definition and seed)

        if participant_group is None:
            if parent:
                participant_group = parent.participant_group
            else:
                participant_group = "default"

        if block is None:
            if parent:
                block = parent.block
            else:
                block = "default"

        if not isinstance(block, str):
            raise ValueError(f"block must be a string (got {block}).")

        if degree is None:
            if parent:
                degree = parent.degree + 1
            else:
                degree = 0

        self.degree = degree
        self.can_spawn = False

        if module_id is None:
            if parent:
                module_id = parent.module_id

        if context is None:
            if parent:
                context = parent.context

        if assets is None:
            assets = {}

        # This is the legacy interface -- if we are using the new interface (make_next_definition),
        # then definition will have been provided.
        if definition is None and preset_definition is None:
            if seed is None:
                if degree == 0:
                    seed = self.create_initial_seed(experiment, participant)
                else:
                    assert parent is not None
                    seed = parent.create_seed(experiment, participant)
            definition = self.create_definition_from_seed(seed, experiment, participant)

        if definition is not None:
            self.definition = definition

        self.assets = assets
        self.block = block
        self.participant_group = participant_group
        self.module_id = module_id
        self.seed = seed
        self.context = context
        self.propagate_failure = propagate_failure
        self._staged_assets = assets

        if parent:
            parent.child = self
            self.parent = parent

    def make_next_definition(self, experiment, participant) -> dict:
        """
        Creates the definition for the next node in the chain.

        Parameters
        ----------

        experiment
            An instantiation of :class:`psynet.experiment.Experiment`,
            corresponding to the current experiment.

        participant
            The participant who initiated the creation of the node
            (if relevant).

        Returns
        -------

        dict
            The definition for the next node in the chain.
        """
        # The default make_next_definition uses the legacy ``create_seed`` and
        # ``create_definition_from_seed`` methods for back-compatibility.
        # We encourage users to avoid using ``create_seed`` and ``create_definition_from_seed``,
        # and instead put their full logic in ``make_next_definition``.
        seed = self.create_seed(experiment, participant)
        definition = self.create_definition_from_seed(seed, experiment, participant)
        self.seed = seed
        return definition

    def set_network(self, network):
        super().set_network(network)
        self.target_n_trials = network.trials_per_node

    def create_initial_seed(self, experiment, participant):
        """Return the seed of a chain's first node when no definition was given."""
        raise NotImplementedError(
            f"{type(self).__name__} was created without a definition. Pass "
            "definition=... (for example definition={}) when creating start "
            "nodes, or implement create_initial_seed."
        )

    def stage_assets(self, experiment):
        # self.assets = {}

        for local_key, asset in self._staged_assets.items():
            asset.update_metadata(
                self,
                local_key,
                definition=self.definition,
                module_id=self.module_id,
            )

            experiment.assets.stage(asset)
            self.assets[local_key] = asset

    def create_definition_from_seed(self, seed, experiment, participant):
        """
        Creates a node definition from a seed.
        The seed comes from the previous node in the chain.
        In many cases (e.g. iterated reproduction) the definition
        will be trivially equal to the seed,
        but in some cases we may introduce some kind of stochastic alteration
        to produce the definition.

        Parameters
        ----------

        seed : object
            The seed, passed from the previous state in the chain.

        experiment
            An instantiation of :class:`psynet.experiment.Experiment`,
            corresponding to the current experiment.

        participant
            The participant who initiated the creation of the node.

        Returns
        -------

        object
            The derived definition. Should be suitable for serialisation to JSON.
        """
        raise NotImplementedError

    def summarize_trials(self, trials: list, experiment, participant):
        """
        Summarizes the trials at the node to produce a seed that can
        be passed to the next node in the chain.

        Parameters
        ----------

        trials
            Trials to be summarized. By default only trials that are completed
            (i.e. have received a response) and processed
            (i.e. aren't waiting for an async job)
            are provided here.

        experiment
            An instantiation of :class:`psynet.experiment.Experiment`,
            corresponding to the current experiment.

        participant
            The participant who initiated the creation of the node.

        Returns
        -------

        object
            The derived seed. Should be suitable for serialisation to JSON.
        """
        raise NotImplementedError

    def create_seed(self, experiment, participant):
        trials = self.completed_and_processed_trials
        return self.summarize_trials(trials, experiment, participant)

    def _reload_trials(self, *, lock=False):
        """Reload this node's trials, replacing copies this session loaded before another transaction finalized or failed them."""
        # Reloading would discard the trials' unflushed changes.
        db.session.flush()
        query = Trial.query.filter(Trial.node_id == self.id).populate_existing()
        if lock:
            query = query.order_by(Trial.id).with_for_update(of=Trial.__table__)
        query.all()
        db.session.expire(self, ["all_trials"])

    def _note_reduced_groups(self, trials):
        """Set ``answered_by_reduced_group`` if a group answering with ``trials`` lost members' trials."""
        groups = {t.sync_group_id for t in trials} - {None}
        self.answered_by_reduced_group = bool(groups) and any(
            t.failed and not t.is_repeat_trial and t.sync_group_id in groups
            for t in self.all_trials
        )

    @property
    def var(self):
        return VarStore(self)

    @property
    def completed_and_processed_trials(self):
        """Finalized answers, including timeouts for ordinary chains."""
        return [
            t
            for t in self.all_trials
            if t.complete
            and not t.is_repeat_trial
            and _trial_status(t) in ("complete", "timed out")
        ]

    @hybrid_property
    def n_completed_and_processed_trials(self):
        return len(self.completed_and_processed_trials)

    @n_completed_and_processed_trials.expression
    def n_completed_and_processed_trials(cls):
        return (
            select(func.count(Trial.id))
            .where(Trial.node_id == TrialNode.id, _finalized_answer())
            .scalar_subquery()
        )

    @property
    def reached_target_n_trials(self):
        """Whether this node has all the answers it needs, as its trial maker decides when growing the chain."""
        node_cls = type(self)
        condition = self.trial_maker._head_answered_condition(node_cls)
        return bool(db.session.scalar(select(condition).where(node_cls.id == self.id)))

    def update_status(self):
        super().update_status()

    def check_ready_to_spawn(self):
        raise AttributeError(
            "ChainNode.check_ready_to_spawn() has been removed. Node readiness "
            "is computed live by ChainTrialMaker.ready_to_grow_network_query()."
        )

    def _ready_to_spawn(self):
        raise AttributeError(
            "ChainNode._ready_to_spawn() has been removed. Node readiness is "
            "computed live by ChainTrialMaker.ready_to_grow_network_query()."
        )

    @property
    def viable_trials(self):
        return [t for t in self.alive_trials if not t.is_repeat_trial]

    @property
    def is_start_node(self):
        """Whether this node starts its chain (it has no parent)."""
        return self.parent_id is None and self.parent is None

    def fail(self, reason=None):
        if self.network.head == self:
            # A cascade fails ancestors before reaching the head. None of
            # those failed nodes can be assigned a replacement trial.
            survivor = self.parent
            while survivor is not None and survivor.failed:
                survivor = survivor.parent
            self.network.head = survivor
            self.network.full = False
        if self.is_start_node:
            self.network.fail(reason=f"Start node failed (reason: {reason})")
        super().fail(reason)

    @property
    def failure_cascade(self):
        to_fail = []
        if self.propagate_failure:
            to_fail.append(lambda: self.alive_trials)
            if self.child:
                to_fail.append(lambda: [self.child])
        return to_fail


def _n_viable_trials(node):
    """Return the current viable-trial count for a node."""

    return _count_viable_trials_for_nodes([node.id]).get(node.id, 0)


TrialNode.n_viable_trials = hybrid_property(
    _n_viable_trials,
    expr=lambda cls: _viable_trial_count_expression(cls.id),
)


UniqueConstraint(ChainNode.module_id, ChainNode.key)


class ChainTrial(Trial):
    """
    Represents a trial in a :class:`~psynet.trial.chain.ChainNetwork`.
    The user is expected to override the following methods:

    * :meth:`~psynet.trial.chain.ChainTrial.make_definition`,
      responsible for deciding on the content of the trial.
    * :meth:`~psynet.trial.chain.ChainTrial.show_trial`,
      determines how the trial is turned into a webpage for presentation to the participant.
    * :meth:`~psynet.trial.chain.ChainTrial.show_feedback`.
      defines an optional feedback page to be displayed after the trial.

    The user must also override the ``time_estimate`` class attribute,
    providing the estimated duration of the trial in seconds.
    This is used for predicting the participant's reward
    and for constructing the progress bar.

    The user may also wish to override the
    :meth:`~psynet.trial.chain.ChainTrial.async_post_trial` method
    if they wish to implement asynchronous trial processing.

    This class subclasses :class:`~psynet.trial.main.Trial`.
    Trials are stored in the physical ``trial`` table, not Dallinger's
    ``info`` table. Custom trial classes use single-table polymorphism
    within ``trial``.

    Instances can be retrieved using *SQLAlchemy*; for example, the
    following command retrieves the ``ChainTrial`` object with an ID of 1:

    ::

        ChainTrial.query.filter_by(id=1).one()

    Parameters
    ----------

    experiment:
        An instantiation of :class:`psynet.experiment.Experiment`,
        corresponding to the current experiment.

    node:
        An object of class :class:`dallinger.models.Node` to which the
        :class:`~dallinger.models.Trial` object should be attached.
        Complex experiments are often organised around networks of nodes,
        but in the simplest case one could just make one :class:`~dallinger.models.Network`
        for each type of trial and one :class:`~dallinger.models.Node` for each participant,
        and then assign the :class:`~dallinger.models.Trial`
        to this :class:`~dallinger.models.Node`.
        Ask us if you want to use this simple use case - it would be worth adding
        it as a default to this implementation, but we haven't done that yet,
        because most people are using more complex designs.

    participant:
        An instantiation of :class:`psynet.participant.Participant`,
        corresponding to the current participant.

    propagate_failure : bool
        Whether failure of a trial should be propagated to other
        parts of the experiment depending on that trial
        (for example, subsequent parts of a transmission chain).

    run_async_post_trial : bool
        Set this to ``True`` if you want the :meth:`~psynet.trial.main.Trial.async_post_trial`
        method to run after the user responds to the trial.

    Attributes
    ----------

    time_estimate : numeric
        The estimated duration of the trial (including any feedback), in seconds.
        This should generally correspond to the (sum of the) ``time_estimate`` parameters in
        the page(s) generated by ``show_trial``, plus the ``time_estimate`` parameter in
        the page generated by ``show_feedback`` (if defined).
        This is used for predicting the participant's reward
        and for constructing the progress bar.

    node
        The class:`dallinger.models.Node` to which the :class:`~dallinger.models.Trial`
        belongs.

    participant_id : int
        The ID of the associated participant.
        The user should not typically change this directly.
        Stored in ``property1`` in the database.

    answer : Object
        The response returned by the participant. This is serialised
        to JSON, so it shouldn't be too big.
        The user should not typically change this directly.
        Stored in ``details`` in the database.

    propagate_failure : bool
        Whether failure of a trial should be propagated to other
        parts of the experiment depending on that trial
        (for example, subsequent parts of a transmission chain).

    var : :class:`~psynet.field.VarStore`
        A repository for arbitrary variables; see :class:`~psynet.field.VarStore` for details.

    definition : Object
        An arbitrary Python object that somehow defines the content of
        a trial. Often this will be a dictionary comprising a few
        named parameters.
        The user should not typically change this directly,
        as it is instead determined by
        :meth:`~psynet.trial.main.Trial.make_definition`.

    """

    participant_group = association_proxy("node", "participant_group")
    degree = association_proxy("node", "degree")
    context = association_proxy("node", "context")

    block_position = Column(Integer, index=True)
    block = Column(String, index=True)

    @property
    def chain(self):
        return self.network

    @chain.setter
    def chain(self, value):
        self.network = value

    def __init__(self, experiment, node, participant, *args, **kwargs):
        super().__init__(experiment, node, participant, *args, **kwargs)
        if participant.in_module and hasattr(
            participant.module_state, "block_position"
        ):
            self.block_position = participant.module_state.block_position
            self.block = participant.module_state.block

    def make_definition(self, experiment, participant):
        for k, v in self.node.assets.items():
            self.assets[k] = v
        return deep_copy(self.node.definition)

    # @property
    # @extra_var(__extra_vars__)
    # def degree(self):
    #     return self.node.degree
    #
    # @property
    # def node(self):
    #     return self.origin

    def fail(self, reason=None):
        super().fail(reason)
        self.node.update_status()

    @property
    def failure_cascade(self):
        """Fail ``node.child`` when this trial is finalized and already has one."""
        to_fail = []
        if self.propagate_failure and self.finalized and self.node.child:
            to_fail.append(lambda: [self.node.child])
        return to_fail

    @property
    def trial_maker(self) -> "ChainTrialMaker":
        return self.node.trial_maker

    def on_finalized(self):
        super().on_finalized()
        self.node.update_status()
        if self.trial_maker and self.trial_maker.grows_when_ready:
            # This is a latency fast path. The scheduled growth poller is still
            # responsible for eventual growth correctness if this callback is
            # missed or races with other work.
            self.trial_maker._grow_after_finalized(self.node)


class ChainTrialMakerState(NetworkTrialMakerState):
    block_order = Column(PythonList)
    block_position = Column(Integer)
    participated_networks = Column(PythonList, default=lambda: [])
    # The chain the participant is working through when interleave_chains=False.
    current_chain_id = Column(Integer)
    # The planned sequence of network IDs for the current block, when the
    # block's order is "listed" or a callable; None otherwise.
    planned_network_ids = Column(PythonList)
    plan_position = Column(Integer)
    # Blocks the participant finished early because every eligible chain or
    # node was busy, one still needed trials, and wait_for_networks=False;
    # performance tests report it.
    blocks_ended_busy = Column(Integer, default=0)
    # Set during one selection when discovery found every candidate busy.
    _candidates_were_busy = False

    @property
    def block(self):
        if self.block_order is None or self.block_position is None:
            return None
        return self.block_order[self.block_position]

    @property
    def n_blocks(self):
        return len(self.block_order)

    @property
    def is_last_block(self):
        return self.block_position >= len(self.block_order) - 1

    def set_block_position(self, i):
        """Move to block ``i`` and clear the previous block's chain and plan."""
        self.block_position = i
        self.current_chain_id = None
        self.planned_network_ids = None
        self.plan_position = None


ChainTrialMakerState.n_participant_trials_in_trial_maker = property(
    lambda self: count_participant_trials_in_trial_maker(self.id)
)

ChainTrialMakerState.n_participant_trials_in_block = property(
    lambda self: count_participant_trials_in_block(self.id, self.block_position)
)


class ChainTrialMaker(NetworkTrialMaker):
    """
    Administers a sequence of trials in a chain-based paradigm.

    :meth:`~psynet.trial.chain.ChainTrialMaker.find_chains` applies PsyNet's
    eligibility checks and returns all remaining chains.
    :meth:`~psynet.trial.chain.ChainTrialMaker.select_chain` then chooses one.
    Override ``select_chain`` to change assignment among eligible chains;
    override ``custom_chain_filter`` to change eligibility. Do not override
    ``find_chains`` unless you need to replace that whole procedure.

    Parameters
    ----------

    node_class
        The class object for the networks used by this maker.
        This should subclass :class:`~psynet.trial.chain.ChainNode`.

    trial_class
        The class object for trials administered by this maker
        (should subclass :class:`~psynet.trial.chain.ChainTrial`).

    network_class
        The class object for the networks used by this maker.
        This should subclass :class:`~psynet.trial.chain.ChainNetwork`.

    chain_type
        Either ``"within"`` for within-participant chains,
        or ``"across"`` for across-participant chains.

    expected_trials_per_participant
        Expected number of trials that each participant will complete, not
        counting repeat trials: the ``n_repeat_trials`` are added on top.
        This can either be an integer, or the string ``"n_start_nodes"``,
        which will be read as referring to the number of start nodes with
        which the trial maker is initialized
        (i.e. ``len(start_nodes)``, ``chains_per_experiment``,
        or ``chains_per_participant`` as appropriate).
        This is used for timeline/progress estimation purposes.

    max_trials_per_participant
        Maximum number of trials that each participant may complete (optional),
        not counting repeat trials, which follow once it is reached.
        Once this number is reached, the participant will move on
        to the next stage in the timeline.
        This can either be an integer, or the string ``"n_start_nodes"``,
        which will be read as referring to the number of start nodes with
        which the trial maker is initialized
        (i.e. ``len(start_nodes)``, ``chains_per_experiment``,
        or ``chains_per_participant`` as appropriate).

    chains_per_participant
        Number of chains to be created for each participant;
        only relevant if ``chain_type="within"``.
        Not required if ``start_nodes`` is provided.

    chains_per_experiment
        Number of chains to be created for the entire experiment;
        only relevant if ``chain_type="across"``.
        Not required if ``start_nodes`` is provided.

    max_nodes_per_chain
        Specifies chain length in terms of the
        number of data-collection iterations that are required to complete a chain.
        The number of successful participant trials required to complete the chain then
        corresponds to ``trials_per_node * max_nodes_per_chain``.

    max_nodes_per_chain
        Maximum number of nodes in the chain before the chain is marked as full and no more nodes will be added.

    trials_per_node
        Number of satisfactory trials to be received by the last node
        in the chain before another chain will be added.
        Most paradigms have this equal to 1, the default. With
        ``sync_group_type``, pass ``groups_per_node`` instead.

    groups_per_node
        With ``sync_group_type``, the number of groups that answer each node,
        1 by default, and always 1 for within chains, which belong to one
        group. A group never answers the same node twice. Each group gives a node one answer, made of a trial
        from each member, and a node keeps its group if some members drop
        out; it then gets ``answered_by_reduced_group``. Recruitment with
        ``recruit_mode="n_trials"`` counts each answer still needed as a
        trial from each member of a group of the grouper's
        ``initial_group_size``, so it can overestimate when groups shrink or
        start smaller.

    block_order
        The order in which the participant works through blocks: ``"random"``
        (the default), ``"listed"`` (the order in which blocks first appear
        among the start nodes), a list of block names, or a function
        returning such a list. The function may take any of ``participant``,
        ``experiment`` and ``blocks``. See :ref:`trial_order`.

    chain_order
        The order in which the participant receives chains within a block:
        ``"random"`` (the default), ``"balanced"`` (chains with the fewest
        trials first), ``"listed"`` (the order of ``start_nodes``), a function
        returning the planned chains, or a dict giving one of these values
        for every block. The function may take any of ``participant``,
        ``experiment``, ``block`` and ``chains`` (the block's
        :class:`~psynet.trial.chain.ChainNetwork` objects in start-node
        order). See :ref:`trial_order`.

    interleave_chains
        If ``True`` (the default), consecutive trials may come from different
        chains. If ``False``, the participant stays on one chain until it can
        give them no more trials, then moves to the next, waiting whenever that
        chain is busy. Needs ``chain_type="within"`` or
        ``allow_revisiting_networks_in_across_chains=True``.

    start_nodes
        A list of nodes that are used to initialize the chains.
        In an across-participant trial maker, this should be a simple list of instances of the class ``node_class``.
        In a within-participant trial maker, a fresh set of nodes should be created for each new participant.
        To achieve this, ``start_nodes`` should be a lambda function that returns a list of newly created nodes.
        This lambda function may accept ``participant`` as one of its arguments.

    check_performance_at_end
        If ``True``, the participant's performance
        is evaluated at the end of the series of trials.

    check_performance_every_trial
        If ``True``, the participant's performance
        is evaluated after each trial, or after the trials chosen by
        :meth:`~psynet.trial.main.TrialMaker.should_check_performance_after`.

    recruit_mode
        Selects a recruitment criterion for determining whether to recruit
        another participant. The built-in criteria are ``"n_participants"``
        and ``"n_trials"``. ``"n_participants"`` needs
        ``target_n_participants``, and giving ``target_n_participants`` with
        any other mode raises an error;
        ``"n_trials"`` recruits until every chain is full. Defaults to ``None``,
        which leaves recruitment to the rest of the experiment, for example for
        a practice trial maker.

    target_n_participants
        Target number of participants to recruit for the experiment. Requires
        ``recruit_mode="n_participants"``; passing it with ``None`` or
        ``"n_trials"`` raises an error. Which completions fill the quota is
        controlled by ``n_participants_completion``.

    n_participants_completion
        Which kind of completion counts toward ``target_n_participants``.
        ``"experiment"`` (default) counts participants who successfully
        finish the whole experiment. ``"trial_maker"`` counts participants
        who finish this TrialMaker, even if they later leave before the
        experiment end page. In-progress participants still occupy a slot
        in both cases, including people who have not yet reached this
        TrialMaker, so PsyNet does not immediately recruit a replacement.
        ``"trial_maker"`` raises an error with ``recruit_mode=None`` or ``"n_trials"``.

    fail_trials_on_premature_exit
        See :class:`~psynet.trial.main.TrialMaker`.

    fail_trials_on_participant_performance_check
        See :class:`~psynet.trial.main.TrialMaker`. Defaults to ``False``
        because failing completed trials can invalidate large amounts of
        downstream chain data.

    propagate_failure
        If ``True``, the failure of a trial is propagated to other
        parts of the experiment (the nature of this propagation is left up
        to the implementation).

    n_repeat_trials
        Number of repeat trials to present to the participant. These trials
        are typically used to estimate the reliability of the participant's
        responses. A synchronized group repeats only rounds that all current
        members completed in this run. Each member repeats their own trial.
        If a newcomer joins during repeats, the group ends the repeat phase.
        Defaults to ``0``.

    wait_for_networks
        If ``True``, then the participant will be made to wait if there are
        still more networks to participate in, but these networks are pending async jobs.

    allow_revisiting_networks_in_across_chains : bool
        If this is set to ``True``, then participants can revisit the same network
        in across-participant chains. The default is ``False``.

    choose_participant_group
        Only relevant if the trial maker uses nodes with non-default participant groups.
        In this case the experimenter is expected to supply a function that takes participant as an argument
        and returns the chosen participant group for that trial maker.
        For example, to randomly assign participants to one of two groups called g1 and g2, one could write::

            choose_participant_group=lambda participant: random.choice(["g1", "g2"])

        Similarly, to alternate participants between two groups, one could write::

            choose_participant_group=lambda participant: ["g1", "g2"][participant.id % 2]

    sync_group_type
        Optional SyncGroup type to use for synchronizing participant allocation to nodes.
        When this is set, then the ordinary node allocation logic will only apply to the 'leader'
        of each SyncGroup. The other members of this SyncGroup will follow that leader around,
        so that in every given trial the SyncGroup works on the same node together.
        The other ``sync_group_*`` options raise an error without it.

    sync_group_max_wait_time
        Acts on members waiting for their group at the trial maker's own barriers: the longest
        each may wait, in seconds, counted from their arrival, before
        ``sync_group_max_wait_action`` is applied to them. Defaults to 45 seconds, or to no limit
        with ``sync_group_late_after``, which then moves slow members on; passing a number or a
        function together with ``sync_group_late_after`` raises an error. ``None`` means no limit.

    sync_group_max_wait_action
        What happens to a member who waits longer than ``sync_group_max_wait_time``: ``"fail"``
        (default) fails them and sends them to the end of the experiment; ``"leave_group"`` removes them
        from the group, and they get no more trials from this trial maker, or skip the rest of it if
        they haven't finished a trial (see :ref:`sync-leaving-a-group`).

    sync_group_late_after
        Acts on members who haven't reached the trial maker's barrier yet: the longest each may
        take to reach it, in seconds, counted from the group's previous barrier pass or from when
        they joined the group, whichever is later, before ``sync_group_late_action`` is applied
        to them. ``None`` (default) never treats anyone as late. See ``late_after`` in
        :class:`~psynet.sync.GroupBarrier`.

    sync_group_late_action
        What happens to a member who is later than ``sync_group_late_after``, which requires it:
        ``"fail"`` fails them; ``"leave_group"`` removes them from the group, so the rest can go on
        without them (see :ref:`sync-leaving-a-group`). See ``late_action`` in
        :class:`~psynet.sync.GroupBarrier`.

    sync_group_also_leave
        With ``sync_group_late_action="leave_group"``, the other group types a late member also
        leaves, for example ``["cohort"]``. See ``also_leave`` in :class:`~psynet.sync.GroupBarrier`.

    sync_group_waiting_message
        Message on the waiting indicator at the trial maker's own sync-group wait
        (trial preparation). If omitted, participants see "Waiting for other
        participants…". :class:`~psynet.sync.Grouper` and :class:`~psynet.sync.GroupBarrier`
        elements use their own ``waiting_message``; pass the same text to them if the messages
        should match.

    sync_group_newcomer_max_wait
        See :class:`~psynet.trial.main.TrialMaker`.

    Attributes
    ----------

    check_timeout_interval_sec : float
        How often to check for trials that have timed out, in seconds (default = 30).
        Users are invited to override this.

    response_timeout_sec : float or None
        How long until a trial's response times out, in seconds (default = 300),
        or ``None`` for no limit
        (i.e. how long PsyNet will wait for the participant's response to a trial).
        This is a lower bound on the actual timeout
        time, which depends on when the timeout daemon next runs,
        which in turn depends on :attr:`~psynet.trial.main.TrialMaker.check_timeout_interval_sec`.
        Users are invited to override this.

    async_timeout_sec : float
        How long an async job may run before it times out, in seconds
        (default = 300), counted from when the job starts running, not
        from when it is queued.
        This is a lower bound on the actual timeout
        time, which depends on when the timeout daemon next runs,
        which in turn depends on :attr:`~psynet.trial.main.TrialMaker.check_timeout_interval_sec`.
        Users are invited to override this.

    network_query : sqlalchemy.orm.Query
        An SQLAlchemy query for retrieving all networks owned by the current trial maker.
        Can be used for operations such as the following: ``self.network_query.count()``.

    n_networks : int
        Returns the number of networks owned by the trial maker.

    networks : list
        Returns the networks owned by the trial maker.

    performance_threshold : float
        Threshold for the built-in performance check chosen by ``performance_check_type``,
        defaults to -1.0. The participant passes when the score (the summed trial scores,
        the proportion of non-failed trials, or the consistency) is at least this value.

    end_performance_check_waits : bool
        If ``True`` (default), then the final performance check waits until all trials no
        longer have any pending async jobs, and until trials that are ready
        to finalize have been finalized (so their scores are set).
    """

    state_class = ChainTrialMakerState

    def __init__(
        self,
        *,
        id_,
        trial_class: Type[ChainTrial],
        node_class: Type[ChainNode],
        network_class: Optional[Type[ChainNetwork]] = None,
        chain_type: str,
        expected_trials_per_participant: int | str,
        max_trials_per_participant: Optional[int | str] = None,
        max_trials_per_block: Optional[int] = None,
        max_nodes_per_chain: Optional[int] = None,
        chains_per_participant: Optional[int] = None,
        chains_per_experiment: Optional[int] = None,
        trials_per_node: Optional[int] = None,
        groups_per_node: Optional[int] = None,
        n_repeat_trials: int = 0,
        target_n_participants: Optional[int] = None,
        n_participants_completion: Literal["experiment", "trial_maker"] = "experiment",
        start_nodes: Optional[Union[callable, List[ChainNode]]] = None,
        block_order: Union[str, list, callable] = "random",
        chain_order: Union[str, callable, dict] = "random",
        interleave_chains: bool = True,
        balance_across_chains=None,
        check_performance_at_end: bool = False,
        check_performance_every_trial: bool = False,
        recruit_mode: Optional[str] = None,
        fail_trials_on_premature_exit: bool = False,
        fail_trials_on_participant_performance_check: bool = False,
        propagate_failure: bool = True,
        wait_for_networks: bool = False,
        allow_revisiting_networks_in_across_chains: bool = False,
        assets=None,
        choose_participant_group: Optional[callable] = None,
        sync_group_type: Optional[str] = None,
        sync_group_max_wait_time: Optional[Union[float, Callable]] = NoArgumentProvided,
        sync_group_max_wait_action: Literal["fail", "leave_group"] = "fail",
        sync_group_late_after: Optional[float] = None,
        sync_group_late_action: Optional[LateAction] = None,
        sync_group_also_leave: Optional[Sequence[str]] = None,
        sync_group_waiting_message=None,
        sync_group_newcomer_max_wait: Optional[float] = None,
    ):
        if sync_group_type is not None and not self._supports_sync_groups:
            raise ValueError(
                f"Trial maker {id_!r}: {type(self).__name__} makes each node "
                "from one participant's answers, so it doesn't support "
                "sync_group_type."
            )
        if network_class is None:
            network_class = self.default_network_class

        assert chain_type in ["within", "across"]
        _reject_removed_balance_argument(
            "balance_across_chains", balance_across_chains, "chain_order"
        )

        if node_class is not None:
            node_class._check_async_on_deploy_cpu_heavy()
        self.node_class = node_class
        assert isinstance(expected_trials_per_participant, (int, float, str))
        if isinstance(expected_trials_per_participant, str):
            assert expected_trials_per_participant == "n_start_nodes"

        assert max_trials_per_participant is None or isinstance(
            max_trials_per_participant, (int, float, str)
        )
        if isinstance(max_trials_per_participant, str):
            assert max_trials_per_participant == "n_start_nodes"

        if (
            chain_type == "across"
            and expected_trials_per_participant
            and chains_per_experiment
            and expected_trials_per_participant > chains_per_experiment
            and not allow_revisiting_networks_in_across_chains
        ):
            raise ValueError(
                "In across-participant chain experiments, <expected_trials_per_participant> "
                "cannot exceed <chains_per_experiment> unless ``allow_revisiting_networks_in_across_chains`` "
                "is ``True``."
            )

        if chain_type == "within" and recruit_mode == "n_trials":
            raise ValueError(
                "In within-chain experiments the 'n_trials' recruit method is not available."
            )

        if chain_type == "within":
            assert start_nodes is None or callable(start_nodes)
            assert not (start_nodes is None and chains_per_participant is None)
            assert (
                max_trials_per_participant is not None
                or max_trials_per_block is not None
                or max_nodes_per_chain is not None
            )
        elif chain_type == "across":
            assert (
                start_nodes is None
                or callable(start_nodes)
                or is_list_of(start_nodes, ChainNode)
            )
            if allow_revisiting_networks_in_across_chains and (
                max_trials_per_participant is None and max_trials_per_block is None
            ):
                raise ValueError(
                    "allow_revisiting_networks_in_across_chains=True needs "
                    "max_trials_per_participant or max_trials_per_block, so that "
                    "participants do not revisit chains forever."
                )
        else:
            raise ValueError(f"Unrecognized chain type: {chain_type}")

        if isinstance(start_nodes, list):
            self._validate_start_nodes(start_nodes)
            for node in start_nodes:
                if node.trial_maker_id is not None and node.trial_maker_id != id_:
                    raise RuntimeError(
                        "Nodes cannot belong to multiple modules/trial makers. "
                        "Please make a separate node list for each one."
                    )
                node.trial_maker_id = id_

        self.start_nodes = start_nodes

        if chain_type == "across":
            # Using a pre-deploy constant allows us to count the nodes once on the local deployment machine,
            # and use this same value on the deployed web server.
            # This is helpful when using nodes generated from a directory, because this directory
            # is not necessarily going to be available on the deployed web server.
            from psynet.experiment import pre_deploy_constant

            if chains_per_experiment is not None:
                self.n_start_nodes = chains_per_experiment
            else:
                self.n_start_nodes = pre_deploy_constant(
                    ("trial_maker", id_, "n_start_nodes"),
                    lambda: self.count_start_nodes(),
                )
        else:
            assert chain_type == "within"
            if chains_per_participant is None and "n_start_nodes" in [
                expected_trials_per_participant,
                max_trials_per_participant,
            ]:
                raise ValueError(
                    "Can't use 'n_start_nodes' parameter with within-participant chain trial-makers "
                    "without specifying chains_per_participant."
                )
            self.n_start_nodes = chains_per_participant

        if expected_trials_per_participant == "n_start_nodes":
            expected_trials_per_participant = self.n_start_nodes

        if max_trials_per_participant == "n_start_nodes":
            max_trials_per_participant = self.n_start_nodes

        if (
            not interleave_chains
            and chain_type == "across"
            and not allow_revisiting_networks_in_across_chains
        ):
            raise ValueError(
                "interleave_chains=False keeps a participant on one chain for consecutive "
                "trials, so it needs chain_type='within' or "
                "allow_revisiting_networks_in_across_chains=True."
            )
        self.block_order = _validate_block_order(block_order)
        if callable(block_order):
            _check_order_function(block_order, "block_order", "blocks")
        self._order_setting = _validate_order_setting(chain_order, self._order_argument)
        for order in _order_setting_values(chain_order):
            if callable(order):
                _check_order_function(
                    order, self._order_argument, self._order_items_name
                )
        self.interleave_chains = interleave_chains

        self.trial_class = trial_class
        self.chain_type = chain_type
        self.max_trials_per_participant = max_trials_per_participant
        self.max_trials_per_block = max_trials_per_block
        self.chains_per_participant = chains_per_participant
        self.chains_per_experiment = chains_per_experiment
        self.max_nodes_per_chain = max_nodes_per_chain
        if sync_group_type is not None and self._answers_are_groups:
            if trials_per_node is not None:
                raise ValueError(
                    f"Trial maker {id_!r} has sync_group_type, so each group "
                    "gives a node one answer: pass groups_per_node instead of "
                    "trials_per_node."
                )
            groups_per_node = 1 if groups_per_node is None else groups_per_node
            answers_per_node = groups_per_node
        elif groups_per_node is not None:
            raise ValueError(
                f"Trial maker {id_!r}: groups_per_node needs sync_group_type."
            )
        else:
            trials_per_node = 1 if trials_per_node is None else trials_per_node
            answers_per_node = trials_per_node
        if answers_per_node < 1:
            raise ValueError(
                f"Trial maker {id_!r}: trials_per_node and groups_per_node "
                f"must be at least 1, got {answers_per_node!r}."
            )
        if (
            chain_type == "within"
            and groups_per_node is not None
            and groups_per_node > 1
        ):
            raise ValueError(
                f"Trial maker {id_!r}: a within chain belongs to one group, so "
                "groups_per_node can't be more than 1."
            )
        self.trials_per_node = trials_per_node
        self.groups_per_node = groups_per_node
        self.answers_per_node = answers_per_node
        self.check_performance_at_end = check_performance_at_end
        self.check_performance_every_trial = check_performance_every_trial
        self.propagate_failure = propagate_failure
        self.allow_revisiting_networks_in_across_chains = (
            allow_revisiting_networks_in_across_chains
        )
        self.choose_participant_group = choose_participant_group

        super().__init__(
            id_=id_,
            trial_class=trial_class,
            network_class=network_class,
            expected_trials_per_participant=expected_trials_per_participant
            + n_repeat_trials,
            check_performance_at_end=check_performance_at_end,
            check_performance_every_trial=check_performance_every_trial,
            fail_trials_on_premature_exit=fail_trials_on_premature_exit,
            fail_trials_on_participant_performance_check=fail_trials_on_participant_performance_check,
            propagate_failure=propagate_failure,
            recruit_mode=recruit_mode,
            target_n_participants=target_n_participants,
            n_repeat_trials=n_repeat_trials,
            wait_for_networks=wait_for_networks,
            assets=assets,
            sync_group_type=sync_group_type,
            sync_group_max_wait_time=sync_group_max_wait_time,
            sync_group_max_wait_action=sync_group_max_wait_action,
            sync_group_late_after=sync_group_late_after,
            sync_group_late_action=sync_group_late_action,
            sync_group_also_leave=sync_group_also_leave,
            sync_group_waiting_message=sync_group_waiting_message,
            sync_group_newcomer_max_wait=sync_group_newcomer_max_wait,
            n_participants_completion=n_participants_completion,
        )

        if isinstance(start_nodes, list) and None not in start_nodes:
            self._check_order_setting_blocks(
                {node.block for node in start_nodes}, all_blocks_known=True
            )
        self.check_initialization()

    def count_start_nodes(self):
        self.resolve_start_nodes()
        return len(self.start_nodes)

    def resolve_start_nodes(self):
        if callable(self.start_nodes):
            self.start_nodes = call_function_with_context(self.start_nodes)
            self._validate_start_nodes(self.start_nodes)

    def _start_nodes_param_name(self) -> str:
        return "start_nodes"

    def _validate_start_nodes(self, nodes):
        if not isinstance(nodes, list):
            return
        param_name = self._start_nodes_param_name()
        for index, node in enumerate(nodes):
            if node is None:
                continue
            if not isinstance(node, self.node_class):
                raise ValueError(
                    f"{param_name} must be instances of "
                    f"{self.node_class.__name__} (or subclasses). "
                    f"Got {type(node).__name__} at index {index}."
                )
            type(node)._check_async_on_deploy_cpu_heavy()

    def _selection_hook_overrides(self):
        return [
            *self._generic_removed_selection_hooks(
                "Override find_chains(participant, experiment) instead.",
                "The selected chain's head is now resolved automatically.",
            ),
            (
                ChainTrialMaker,
                "prioritize_networks",
                "Override select_chain(chains, participant, experiment) instead.",
            ),
            (
                ChainTrialMaker,
                "find_nodes",
                "Chain trial makers now use find_chains(participant, experiment).",
            ),
            (
                ChainTrialMaker,
                "select_node",
                "Chain trial makers now use select_chain(chains, participant, experiment).",
            ),
            (
                ChainTrialMaker,
                "custom_node_filter",
                "Chain trial makers now use custom_chain_filter(chains, participant, experiment).",
            ),
            (
                ChainTrialMaker,
                "filter_nodes_query",
                "Chain trial makers use filter_chains_query(query, participant, experiment).",
            ),
            (
                ChainTrialMaker,
                "node_priority",
                "Chain trial makers use chain_priority(participant, experiment).",
            ),
        ]

    def _deprecated_selection_hooks(self):
        return [
            (
                ChainTrialMaker,
                "custom_network_filter",
                # TODO: remove this deprecation once downstream packages
                # (notably psynet-step, https://github.com/pmcharrison/STEP/pull/5)
                # ship custom_chain_filter for PsyNet 14.
                "Override custom_chain_filter(chains, participant, experiment) instead.",
            ),
        ]

    def check_initialization(self):
        super().check_initialization()
        if _uses_planned_order(self._order_setting):
            ranking_hooks = [*self._list_selection_hooks, self._query_hooks[1]]
            overridden = [
                name for name in ranking_hooks if self._hook_is_overridden(name)
            ]
            if overridden:
                raise TypeError(
                    f"{type(self).__name__} plans its {self._order_items_name} with "
                    f"{self._order_argument} but also overrides {', '.join(overridden)}. "
                    "A planned order already decides which item comes next; filter "
                    f"with {self._query_hooks[0]} or {self._python_filter_hooks[0]} "
                    f"instead, or use a 'balanced' or 'random' {self._order_argument}. "
                    f"See {_trial_order_docs_url()}."
                )
        if is_method_overridden(self, ChainTrialMaker, "should_finish_block"):
            signature = inspect.signature(self.should_finish_block)
            try:
                signature.bind(None, None)
                takes_participant_and_block = "block_position" not in (
                    signature.parameters
                )
            except TypeError:
                takes_participant_and_block = False
            if not takes_participant_and_block:
                raise TypeError(
                    f"{type(self).__name__}.should_finish_block must now take "
                    "(participant, block). Read trial counts from "
                    "participant.module_state.n_participant_trials_in_block and "
                    "participant.module_state.n_participant_trials_in_trial_maker. "
                    f"See {_trial_order_docs_url()}."
                )
        if self.block_order != "random" and is_method_overridden(
            self, ChainTrialMaker, "choose_block_order"
        ):
            raise TypeError(
                f"{type(self).__name__} overrides choose_block_order and also passes "
                "block_order. Use only the block_order argument."
            )

    def check_participant_groups(self, participant_groups):
        """Require ``choose_participant_group`` when networks use non-default groups."""
        for group in participant_groups:
            if group != "default" and self.choose_participant_group is None:
                raise ValueError(
                    f"Since the Trial Maker's starting nodes contain a non-default participant_group "
                    f"({group}), you must provide a value for the choose_participant_groups "
                    "argument. This should be a function that takes 'participant' as an argument and returns "
                    "the participant group chosen for that Trial Maker."
                )

    @property
    def default_network_class(self):
        return ChainNetwork

    def init_participant(self, experiment, participant):
        super().init_participant(experiment, participant)
        participant.module_state.participated_networks = []
        self._init_chain_selection(experiment, participant)

    def _init_chain_selection(self, experiment, participant):
        """Set up the blocks and participant groups used to select chains."""
        sync_group = self._active_sync_group(participant)
        if self.sync_group_type is not None and sync_group is None:
            # Removed from their group: they leave before their first trial,
            # so they need no networks or block order.
            return
        is_follower = participant != sync_group.leader if sync_group else False
        _, run = self._group_run(participant)
        copies_block_order = run is not None and "block_order" in run

        if not (is_follower and copies_block_order):
            if self.chain_type == "within":
                networks = self.create_networks_within(experiment, participant)
                rows = [(n.block, n.participant_group) for n in networks]
            else:
                network = self.network_class
                rows = (
                    self.network_query.with_entities(
                        network.block, network.participant_group
                    )
                    .group_by(network.block, network.participant_group)
                    .order_by(func.min(network.id))
                    .all()
                )
                if not rows:
                    raise RuntimeError(
                        f"Couldn't find any networks for the trial maker '{participant.module_state.module_id}'. "
                        "A common reason for this is deploying your experiment using 'dallinger deploy' instead of "
                        "'psynet deploy'. "
                        "Another common reason is reloading the experiment in debug mode after adding a new trial maker. "
                        "In the latter case you need to restart the debug session before continuing."
                    )
            self.check_participant_groups({group for _, group in rows})

        if copies_block_order:
            participant.module_state.block_order = list(run["block_order"])
            participant.module_state.set_block_position(run["block_position"])
        else:
            # Blocks are in network creation order, which "listed" block orders follow.
            blocks = list(dict.fromkeys(block for block, _ in rows))
            self.init_block_order(experiment, participant, blocks)
            if run is not None:
                self._update_group_run(
                    sync_group,
                    block_order=list(participant.module_state.block_order),
                    block_position=0,
                )

    def init_block_order(self, experiment, participant, blocks):
        """Choose and store the participant's block order.

        ``blocks`` lists the trial maker's blocks in the order they first
        appear among its networks.
        """
        block_order = call_function_with_context(
            self.choose_block_order,
            experiment=experiment,
            participant=participant,
            blocks=blocks,
        )
        if (
            not block_order
            or not set(block_order) <= set(blocks)
            or len(set(block_order)) != len(block_order)
        ):
            raise ValueError(
                f"The block order for trial maker {self.id!r} must list some of its "
                f"blocks, each at most once. Blocks: {sorted(blocks)}; "
                f"got {block_order!r}."
            )
        self._check_order_setting_blocks(blocks)
        participant.module_state.block_order = list(block_order)
        participant.module_state.set_block_position(0)

    def choose_block_order(self, experiment, participant, blocks):
        """Return the participant's block order.

        Pass ``block_order`` to the constructor rather than overriding this
        method. The default applies that argument: ``"random"`` shuffles the
        blocks, ``"listed"`` keeps the order in which they first appear among
        the start nodes, a list is used as given, and a function is called
        with any of ``participant``, ``experiment`` and ``blocks``. In
        within-participant chains, which can give participants different
        blocks, a list skips blocks this participant does not have.
        """
        if self.block_order == "random":
            return random.sample(list(blocks), len(blocks))
        if self.block_order == "listed":
            return list(blocks)
        if callable(self.block_order):
            return call_function_with_context(
                self.block_order,
                experiment=experiment,
                participant=participant,
                trial_maker=self,
                blocks=list(blocks),
            )
        if self.chain_type == "within":
            return [block for block in self.block_order if block in blocks]
        return list(self.block_order)

    def _check_order_setting_blocks(self, blocks, *, all_blocks_known=False):
        """Check per-block order settings against the trial maker's blocks.

        A per-block order dict must name every block. When ``blocks`` are all
        the trial maker's blocks (start node lists, at construction), it must
        name no others, and a listed ``block_order`` may only name these
        blocks. Otherwise ``blocks`` are one participant's blocks, which can
        be a subset for within-participant chains.
        """
        blocks = set(blocks)
        if isinstance(self._order_setting, dict):
            keys = set(self._order_setting)
            if not blocks <= keys or (all_blocks_known and keys != blocks):
                raise ValueError(
                    f"{self._order_argument} must give an order for every block of "
                    f"trial maker {self.id!r} and no others. Blocks: {sorted(blocks)}; "
                    f"{self._order_argument} keys: {sorted(keys)}."
                )
        if all_blocks_known and isinstance(self.block_order, list):
            unknown = set(self.block_order) - blocks
            if unknown:
                raise ValueError(
                    f"block_order names blocks that trial maker {self.id!r} does not "
                    f"have: {sorted(unknown)}. Blocks: {sorted(blocks)}."
                )

    def _order_for_block(self, block):
        if isinstance(self._order_setting, dict):
            return self._order_setting[block]
        return self._order_setting

    def should_finish_block(self, participant, block):
        """Return ``True`` to end the current block before it runs out of trials.

        The default ends the block once the participant has had
        ``max_trials_per_block`` trials in it. Override this for other rules;
        ``participant.module_state.n_participant_trials_in_block`` and
        ``participant.module_state.n_participant_trials_in_trial_maker`` give
        the participant's trial counts.
        """
        if self.max_trials_per_block is None:
            return False
        state = participant.module_state
        return state.n_participant_trials_in_block >= self.max_trials_per_block

    @property
    def introduction(self):
        if self.chain_type == "within":
            return wait_while(
                negate(self.all_participant_networks_ready),
                expected_wait=5.0,
                log_message="Waiting for participant networks to be ready.",
                max_wait_time=self.max_time_waiting_for_trial,
            )
        return None

    def all_participant_networks_ready(self, participant):
        cls = self.network_class
        return (
            db.session.query(func.count(cls.id))
            .join(self.node_class, cls.head_id == self.node_class.id)
            .filter(
                cls.participant_id == participant.id,
                cls.trial_maker_id == self.id,
                or_(
                    cls.async_post_grow_network_pending,
                    self.node_class.async_on_deploy_pending,
                ),
            )
            .scalar()
            == 0
        )

    @property
    def n_trials_still_required(self):
        """Return how many more participant trials the chains need.

        With ``sync_group_type``, each answer a node still needs takes a
        trial from every member. Estimate this using the last matching
        grouper before this trial maker (``initial_group_size`` for a
        simple grouper, ``group_size`` for a regrouper).
        """
        return self._n_answers_still_required() * self._group_size()

    def _group_size(self):
        """Return how many trials one answer to a node takes."""
        if not self._counts_groups:
            return 1
        from ..experiment import get_experiment
        from ..sync import _grouper_before_module

        # A group type can be closed and reused at a different size.
        grouper = _grouper_before_module(
            get_experiment().timeline, self.id, self.sync_group_type
        )
        size = getattr(grouper, "initial_group_size", None) or getattr(
            grouper, "group_size", None
        )
        if size:
            return size
        logger.warning(
            "Trial maker %r found no preceding grouper with a known size for "
            "group type %r, so recruitment counts each group as one participant.",
            self.id,
            self.sync_group_type,
        )
        return 1

    def _n_answers_still_required(self):
        """Return how many more answers the open chains' nodes need: trials, or groups with ``sync_group_type``."""
        assert self.chain_type == "across"
        return self._n_answers_still_required_in_networks()

    def _n_answers_still_required_in_networks(self, network_ids=None):
        """Return how many more answers the nodes of these open networks need, or of all this trial maker's networks."""
        network = self.network_class
        viable = (Trial.trial_maker_id == self.id, _submitted_answer())
        if self._counts_groups:
            answers = (
                select(Trial.network_id, Trial.node_id, _answer_key(Trial.__table__))
                .where(*viable)
                .distinct()
                .subquery()
            )
            completed = (
                select(answers.c.network_id, func.count().label("n"))
                .group_by(answers.c.network_id)
                .subquery()
            )
        else:
            completed = (
                select(Trial.network_id, func.count(Trial.id).label("n"))
                .where(*viable)
                .group_by(Trial.network_id)
                .subquery()
            )
        credited = self._answers_credited_without_trials(viable)
        n_without_target, still_required = db.session.execute(
            select(
                func.count(network.id).filter(network.target_n_trials.is_(None)),
                # Static nodes can exceed their target; surplus trials on one
                # node must not offset a shortfall on another. Failed networks
                # are never offered again, so their shortfall cannot be filled.
                func.sum(
                    func.greatest(
                        network.target_n_trials
                        - func.coalesce(completed.c.n, 0)
                        - func.coalesce(credited.c.n, 0),
                        0,
                    )
                ).filter(network.full.is_(False), network.failed.is_(False)),
            )
            .outerjoin(completed, completed.c.network_id == network.id)
            .outerjoin(credited, credited.c.network_id == network.id)
            .where(
                network.trial_maker_id == self.id,
                true() if network_ids is None else network.id.in_(network_ids),
            )
        ).one()
        assert n_without_target == 0
        return int(still_required or 0)

    def _answers_credited_without_trials(self, viable):
        """
        Select, by network, the answers that nodes needing no more answers are still short of.

        Such nodes, for example graph nodes whose output has been computed,
        count as fully answered even if some of their trials have since failed.
        """
        node = self.node_class
        answer = _answer_key(Trial.__table__) if self._counts_groups else Trial.id
        n_viable = (
            select(func.count(answer.distinct()))
            .where(Trial.node_id == node.id, *viable)
            .correlate(node)
            .scalar_subquery()
        )
        return (
            select(
                node.network_id,
                func.sum(func.greatest(node.target_n_trials - n_viable, 0)).label("n"),
            )
            .where(
                node.failed.is_(False),
                node.target_n_trials.is_not(None),
                self._answered_without_trials_condition(node),
            )
            .group_by(node.network_id)
            .subquery()
        )

    #########################
    # Participated networks #
    #########################

    def pre_deploy_routine(self, experiment):
        if self.chain_type == "across":
            self.create_networks_across(experiment)

    def create_networks_within(self, experiment, participant: Participant):
        if self.start_nodes:
            nodes = call_function_with_context(
                self.start_nodes, experiment=experiment, participant=participant
            )
            self._validate_start_nodes(nodes)
            if self.chains_per_participant is not None:
                assert len(nodes) == self.chains_per_participant, (
                    f"Problem with trial maker {self.id}: "
                    f"The number of nodes generated by start_nodes ({len(nodes)} did not equal "
                    f"chains_per_participant ({self.chains_per_participant})."
                )
        else:
            nodes = [None for _ in range(self.chains_per_participant)]

        networks = []
        for i, node in enumerate(nodes):
            network = self.create_network(
                experiment, participant, id_within_participant=i, start_node=nodes[i]
            )
            # self.call_grow_network(network, experiment)  # not necessary any more!
            networks.append(network)
            if node:
                node.check_on_deploy()

        return networks

    def create_networks_across(self, experiment):
        if self.start_nodes:
            self.resolve_start_nodes()
            nodes = self.start_nodes
            assert isinstance(nodes, list)
            if self.chains_per_experiment:
                assert len(nodes) == self.chains_per_experiment, (
                    f"Problem with trial maker {self.id}: "
                    f"The number of nodes provided by start_nodes ({len(nodes)}) did not equal 0 or "
                    f"chains_per_experiment ({self.chains_per_experiment})."
                )
        else:
            nodes = [None for _ in range(self.chains_per_experiment)]

        if len(nodes) == 0:
            raise ValueError(f"No nodes provided for trial maker {self.id}")

        # leave=False: a finished bar is cleared rather than left as a blank line.
        for node in tqdm(nodes, desc="Creating networks", disable=None, leave=False):
            self.create_network(experiment, start_node=node)

        db.session.flush()

        for node in tqdm(nodes, desc="Staging assets", disable=None, leave=False):
            if node is not None:
                node.stage_assets(experiment)

    def create_network(
        self, experiment, participant=None, id_within_participant=None, start_node=None
    ):
        if not start_node:
            start_node = self.node_class(
                network=None, experiment=experiment, participant=participant
            )

        if participant is not None and self.sync_group_type is not None:
            sync_group = participant.active_sync_groups[self.sync_group_type]
        else:
            sync_group = None

        network = self.network_class(
            trial_maker_id=self.id,
            start_node=start_node,
            experiment=experiment,
            chain_type=self.chain_type,
            trials_per_node=self.answers_per_node,
            target_n_nodes=self.max_nodes_per_chain,
            participant=participant,
            id_within_participant=id_within_participant,
            sync_group_type=self.sync_group_type,
            sync_group=sync_group,
        )
        db.session.add(network)
        start_node.set_network(network)
        return network

    @log_time_taken
    def find_chains(self, participant, experiment):
        """Find eligible chains for the participant's next trial.

        This method applies PsyNet's built-in eligibility checks (the
        participant's current block, capacity, async jobs, and
        :meth:`~psynet.trial.chain.ChainTrialMaker.custom_chain_filter`).
        Override ``select_chain`` to change which eligible chain is assigned.
        To wait, exit, or drop candidates after those built-in checks, override
        this method, call ``super().find_chains``, then filter or return
        ``"wait"`` / ``"exit"``. ``select_chain`` cannot return those outcomes.
        Overriding this method loads every eligible chain on each trial;
        :meth:`~psynet.trial.chain.ChainTrialMaker.before_selection` and
        :meth:`~psynet.trial.chain.ChainTrialMaker.filter_chains_query` keep
        selection in the database.

        Parameters
        ----------
        participant
            The participant receiving the next trial.
        experiment
            The current experiment.

        Returns
        -------
        "exit", "wait", or list of chains
            An empty list finishes the participant's current block; ``"exit"``
            leaves the trial maker, skipping any remaining blocks.
        """
        return self._find_eligible_candidates(participant, experiment)

    _candidate_label = "chain"
    _list_selection_hooks = ("find_chains", "select_chain")
    _python_filter_hooks = ("custom_chain_filter", "custom_network_filter")
    _query_hooks = ("filter_chains_query", "chain_priority")

    #: Maximum number of eligible candidates passed to Python selection hooks
    #: such as ``select_chain``. ``None`` passes all of them. When set, PsyNet
    #: passes only the highest-ranked candidates, using the order described in
    #: :ref:`trial_selection_performance`.
    selection_pool_size = None

    _many_candidates_threshold = 1000

    def before_selection(self, participant, experiment):
        """Decide whether to look for a trial at all.

        PsyNet calls this hook before it searches the database for candidates.
        Return ``"wait"`` to show the waiting page, ``"exit"`` to leave the
        trial maker, or ``None`` to continue with selection. Use it for
        decisions that depend only on the participant, such as waiting until
        a partner has finished, so that selection can stay in the database.
        It runs before PsyNet moves on from a finished block, so
        ``participant.module_state.block`` may be the block the participant
        is about to leave.

        Parameters
        ----------
        participant
            The participant receiving the next trial.
        experiment
            The current experiment.

        Returns
        -------
        None, "wait", or "exit"
        """
        return None

    def filter_chains_query(self, query, participant, experiment):
        """Narrow the database query that finds candidate chains.

        Override this to remove chains in SQL rather than in Python. ``query``
        selects ``self.network_class`` joined to the chain's head node
        (``self.node_class``) and already applies PsyNet's built-in checks.
        Add conditions with ``query.filter(...)`` on columns of either class
        and return the result. Unlike
        :meth:`~psynet.trial.chain.ChainTrialMaker.custom_chain_filter`,
        this keeps selection fast when there are many chains.
        """
        return query

    def chain_priority(self, participant, experiment):
        """Return SQL expressions that rank eligible chains.

        PsyNet only considers chains in the participant's current block. It
        orders them by these expressions (ascending; use ``.desc()`` to
        reverse), then by balancing when ``chain_order="balanced"``, then
        randomly. The default ``select_chain`` takes the first chain in that
        order. Expressions may use columns of ``self.network_class`` and
        ``self.node_class``. Planned chain orders (``"listed"`` or a function)
        cannot be combined with this hook.
        """
        return []

    def _filter_candidate_query(self, query, participant, experiment):
        return self.filter_chains_query(query, participant, experiment)

    def _candidate_priority(self, participant, experiment):
        return self.chain_priority(participant, experiment)

    def _candidate_value(self, network):
        return network

    def _hook_is_overridden(self, method_name):
        """Return whether this trial maker or its class overrides ``method_name``."""
        return method_name in vars(self) or is_method_overridden(
            self, ChainTrialMaker, method_name
        )

    def _filters_candidates_in_python(self):
        return any(
            self._hook_is_overridden(name)
            for name in (*self._python_filter_hooks, "_filter_eligible_candidates")
        )

    def _uses_list_selection_hooks(self):
        """Return whether selection must load candidates for Python hooks."""
        return self._filters_candidates_in_python() or any(
            self._hook_is_overridden(name) for name in self._list_selection_hooks
        )

    def _find_eligible_candidates(
        self, participant, experiment, *, limit=None, for_selection=False
    ):
        """Return the current block's eligible candidates in selection order, or ``"wait"``.

        Built-in eligibility, capacity, and ordering are evaluated in one SQL
        query. Unless a Python eligibility filter is overridden, only the
        returned candidates are loaded. An empty list means that the block
        has nothing more to give the participant. ``for_selection`` marks the
        query whose first result is given to the participant.
        """
        logger.debug(
            "Looking for eligible %ss for participant %i in block %r.",
            self._candidate_label,
            participant.id,
            participant.module_state.block,
        )
        query = self._candidate_query(participant, experiment)
        available = self._candidate_is_available(participant)
        order_by = self._candidate_order(participant, experiment)

        if self._filters_candidates_in_python():
            return self._filter_candidates_in_python(
                query, available, order_by, participant, experiment
            )

        limit = limit or self.selection_pool_size
        spread = for_selection and self._spreads_concurrent_selections(participant)
        if spread:
            networks = self._select_unclaimed_candidate(query, available, order_by)
            if networks:
                return [self._candidate_value(network) for network in networks]
        networks = query.filter(available).order_by(*order_by).limit(limit).all()
        if not networks:
            if db.session.query(query.exists()).scalar():
                return self._when_candidates_are_busy(participant, experiment)
            return []
        if spread:
            logger.debug(
                "No unlocked %s is available, probably because the others are "
                "being given to other participants; sharing one.",
                self._candidate_label,
            )
        if limit is None:
            self._warn_if_many_candidates(len(networks))
        return [self._candidate_value(network) for network in networks]

    def _when_candidates_are_busy(self, participant, experiment, busy_networks=None):
        """Decide between waiting and finishing the block when every candidate is busy.

        Candidates are busy when they await an async job or, in
        chains, have no trial capacity left for now. A participant committed
        to one chain or planned node waits for it; otherwise
        ``wait_for_networks`` decides. Finishing the block is noted for
        :meth:`_select_in_block` if a busy candidate still needs trials (see
        :meth:`_busy_candidates_need_trials`). ``busy_networks`` are the busy
        candidates' networks when discovery loaded them for a Python filter.
        """
        state = participant.module_state
        if self._focus_network_id(state) is not None:
            logger.debug("Will wait for the current %s.", self._candidate_label)
            return "wait"
        if self.wait_for_networks:
            logger.debug("Will wait for an eligible %s.", self._candidate_label)
            return "wait"
        logger.info(
            "Every eligible %s in block %r is busy and wait_for_networks=False; "
            "finishing the block.",
            self._candidate_label,
            state.block,
        )
        # Assigned rather than set, because a Python filter's discovery can
        # reach here twice, first with a partial pool and then with every
        # candidate.
        state._candidates_were_busy = self._busy_candidates_need_trials(
            participant, experiment, busy_networks
        )
        return []

    def _note_candidates_busy(self, participant):
        """Note that discovery found every candidate busy, for :meth:`_select_in_block`.

        The note lives on the module state for this request only. The block
        counts towards ``blocks_ended_busy`` only if it then finishes, so an
        overridden ``find_chains`` or ``find_nodes`` that returns ``"wait"``
        instead does not.
        """
        participant.module_state._candidates_were_busy = True

    def _busy_candidates_need_trials(self, participant, experiment, busy_networks=None):
        """Return whether a busy candidate will still need trials once it is free.

        A candidate awaiting an asynchronous process does. One that is only
        out of trial capacity does unless its head is the chain's last node
        to take trials, since once those trials finish the chain is full:
        near the end of data collection the participant would get nothing
        from it anyway.

        With ``busy_networks``, the networks that passed the Python filter,
        they are checked in memory, so chains the filter rejected don't count.
        Otherwise discovery applied no Python filter, and the SQL candidate
        query is the participant's whole eligibility; an overridden
        ``find_chains`` only sees the empty result, not the busy chains.
        """
        if busy_networks is not None:
            return any(_network_needs_trials(n) for n in busy_networks)
        busy_with_demand = and_(
            not_(self._candidate_is_available(participant)),
            or_(not_(self._candidate_is_not_pending()), self._has_playable_successor()),
        )
        query = self._candidate_query(participant, experiment).filter(busy_with_demand)
        return db.session.query(query.exists()).scalar()

    def _has_playable_successor(self):
        """SQL: can the head grow another trial-taking node, not just a final summary?"""
        network, node = self.network_class, self.node_class
        return and_(
            node.can_spawn.is_(True),
            or_(network.max_size.is_(None), node.degree + 1 < network.max_size),
        )

    def _focus_network_id(self, state):
        """Return the network the participant is committed to in this block, if any."""
        if state.planned_network_ids is not None:
            if self._plan_wraps:
                return None
            if state.plan_position < len(state.planned_network_ids):
                return state.planned_network_ids[state.plan_position]
            return None
        return state.current_chain_id

    def _candidate_query(self, participant, experiment, *, focused=True):
        """Query the current block's networks that pass the built-in checks.

        Networks are outer-joined to their heads. With ``focused``, the query
        is narrowed to the chain or planned item the participant is
        committed to, if any.
        """
        network = self.network_class
        module_state = participant.module_state
        query = network.query.filter_by(
            trial_maker_id=self.id,
            full=False,
            failed=False,
            participant_group=module_state.participant_group,
            block=module_state.block,
        )
        focus = self._focus_network_id(module_state) if focused else None
        if focus is not None:
            query = query.filter(network.id == focus)
        elif focused and self._rotating_plan(module_state) is not None:
            query = query.filter(network.id.in_(module_state.planned_network_ids))

        if self.chain_type == "within":
            if self.sync_group_type is not None:
                sync_group = participant.active_sync_groups[self.sync_group_type]
                assert sync_group.id is not None
                query = query.filter_by(sync_group_id=sync_group.id)
                if self._counts_groups:
                    # A within chain has no replacement team. If the only
                    # team's entire answer failed, waiting cannot help.
                    assigned = self._group_assignments(sync_group)
                    query = query.filter(
                        ~assigned.exists()
                        | assigned.filter(Trial.failed.is_(False)).exists()
                    )
            else:
                query = self.filter_by_participant_id(query, participant)
        elif not self.allow_revisiting_networks_in_across_chains:
            query = self.exclude_participated(query, participant)

        # A failed recording must not silently turn into another capture of the
        # same answer. Exclude only this participant's failed head, leaving it
        # available to other participants and preserving other retry policies.
        failed_recording_answer = (
            db.session.query(Trial.id)
            .filter(
                Trial.node_id == network.head_id,
                Trial.participant_id == participant.id,
                Trial.failed,
                Trial.failed_reason.startswith("recording_", autoescape=True),
            )
            .exists()
        )
        query = query.filter(~failed_recording_answer)

        # An outer join keeps headless networks, which are data errors, so
        # that selection raises on them instead of silently skipping them.
        query = query.outerjoin(
            self.node_class, network.head_id == self.node_class.id
        ).options(
            contains_eager(network.head.of_type(self.node_class)),
            # Dallinger's per-network count properties (such as n_alive_nodes)
            # are correlated subqueries on the node table; with node joined
            # they would correlate to the head instead. Selection does not
            # need them, and they load on access if anything else does.
            *(
                defer(getattr(network, prop.key))
                for prop in sa_inspect(network).column_attrs
                if not isinstance(prop.expression, Column)
            ),
        )
        if self.chain_type == "across" and self._counts_groups:
            # Once this team has seen the last playable node, the chain is
            # exhausted for them. Release any focus instead of waiting on it.
            group = participant.active_sync_groups[self.sync_group_type]
            query = query.filter(
                self._has_playable_successor()
                | ~self._group_assignments(group).exists()
            )
        return self._filter_candidate_query(query, participant, experiment)

    def _candidate_is_not_pending(self):
        """Return a SQL condition for candidates not awaiting an async job."""
        return and_(
            # The pending flags are nullable; NULL means not pending.
            self.network_class.async_post_grow_network_pending.is_not(True),
            self.node_class.async_on_deploy_pending.is_not(True),
        )

    def _group_assignments(self, group):
        """Return this team's history on the candidate head, including failed trials."""
        return db.session.query(Trial.id).filter(
            Trial.node_id == self.network_class.head_id,
            Trial.sync_group_id == group.id,
            Trial.is_repeat_trial.is_(False),
        )

    def _candidate_is_available(self, participant):
        """Return a SQL condition for candidates that can take a trial from ``participant`` now."""
        conditions = [
            self._candidate_is_not_pending(),
            ~self._answered_without_trials_condition(self.node_class),
        ]
        if self.chain_type == "across" and self._counts_groups:
            # Assignment history is permanent. Failure frees capacity for
            # another group, but this group must wait for the next node.
            sync_group = participant.active_sync_groups[self.sync_group_type]
            conditions.append(~self._group_assignments(sync_group).exists())
        if self._enforces_node_capacity:
            # Counting viable trials, not only finalized ones, includes the
            # trial submitted in this same request.
            conditions.append(
                _viable_trial_count_expression(self.node_class.id, self._counts_groups)
                < self.answers_per_node
            )
        return and_(*conditions)

    def _candidate_order(self, participant, experiment):
        """Return ORDER BY expressions: custom priority, then the block's order setting."""
        plan = self._rotating_plan(participant.module_state)
        if plan:
            # Rank planned chains by how many turns away they are.
            position = participant.module_state.plan_position
            turns = {
                network_id: (index - position) % len(plan)
                for index, network_id in enumerate(plan)
            }
            return [case(turns, value=self.network_class.id)]
        priority = self._candidate_priority(participant, experiment)
        if not isinstance(priority, (list, tuple)):
            priority = [priority]
        order_by = list(priority)
        if self._order_for_block(participant.module_state.block) == "balanced":
            order_by.extend(
                [
                    self.node_class.degree,
                    _viable_trial_count_expression(
                        self.node_class.id, self._counts_groups
                    ),
                ]
            )
        order_by.append(func.random())
        return order_by

    def _spreads_concurrent_selections(self, participant):
        """Whether simultaneous requests should be given different nodes.

        Only uncapped balanced orders need this: chains already lock and
        recount the chosen node, and random or planned orders take no account
        of what other participants receive. A custom priority is never
        overridden, because skipping a locked node could pass over one it
        ranks strictly higher.
        """
        return (
            not self._enforces_node_capacity
            and not self._hook_is_overridden(self._query_hooks[1])
            and self._order_for_block(participant.module_state.block) == "balanced"
        )

    def _select_unclaimed_candidate(self, query, available, order_by):
        """Select and row-lock the best candidate that no concurrent request has locked.

        The best ``_UNCLAIMED_POOL_SIZE`` candidates are ranked without locks,
        then their heads are locked with ``SKIP LOCKED`` in a separate query on
        the node table, which works whatever ``filter_nodes_query`` adds. Nodes
        that simultaneous requests are giving out are passed over, so those
        participants receive the next least-used node instead. The lock lasts
        until the trial is committed, by which time it counts towards balance.
        ``FOR NO KEY UPDATE`` does not conflict with the key-share locks taken
        when trials referencing the node are inserted. Returns an empty list
        if every ranked candidate is locked, or if the chosen one stopped
        being available in between; its lock then lasts until the request
        commits, which only delays other requests from receiving that node.
        Headless networks, which are data errors, sort last and are only
        reported if they are among the ranked candidates.
        """
        network, node = self.network_class, self.node_class
        ranked = (
            query.filter(available)
            .order_by(*order_by)
            .limit(_UNCLAIMED_POOL_SIZE)
            .with_entities(network.id, node.id)
            .all()
        )
        headless = [network_id for network_id, head_id in ranked if head_id is None]
        if headless:
            chosen = headless[0]
        else:
            if not ranked:
                return []
            rank = {}
            for index, (_, head_id) in enumerate(ranked):
                rank.setdefault(head_id, index)
            locked_id = (
                db.session.query(node.id)
                .filter(node.id.in_(rank))
                .order_by(case(rank, value=node.id))
                .limit(1)
                .with_for_update(key_share=True, skip_locked=True)
                .scalar()
            )
            if locked_id is None:
                return []
            chosen = ranked[rank[locked_id]][0]
        return query.filter(network.id == chosen, available).all()

    def _filter_candidates_in_python(
        self, query, available, order_by, participant, experiment
    ):
        """Load candidates for a Python eligibility filter.

        The filter sees unavailable candidates too, so that the wait decision
        only considers candidates it accepts. ``selection_pool_size`` is
        applied before the filter; if the filter accepts no available
        candidate from a full pool, every candidate is loaded and filtered
        again, so filters must be free of side effects.
        """
        pool_size = self.selection_pool_size
        if pool_size is not None:
            order_by = [available.desc(), *order_by]
        rows = (
            query.add_columns(available.label("available"))
            .order_by(*order_by)
            .limit(pool_size)
            .all()
        )
        if pool_size is None:
            self._warn_if_many_candidates(len(rows))
        selected = self._filter_rows_in_python(rows, participant, experiment)
        if (
            not (isinstance(selected, list) and selected)
            and pool_size is not None
            and len(rows) == pool_size
        ):
            logger.debug(
                "The custom filter accepted no available %s among the first %i; "
                "loading every candidate.",
                self._candidate_label,
                pool_size,
            )
            rows = (
                query.add_columns(available.label("available"))
                .order_by(*order_by)
                .all()
            )
            self._warn_if_many_candidates(len(rows))
            selected = self._filter_rows_in_python(rows, participant, experiment)
        return selected

    def _filter_rows_in_python(self, rows, participant, experiment):
        """Apply the Python eligibility filter to ``(network, available)`` rows."""
        is_available = {network.id: available for network, available in rows}
        candidates = self._build_candidates(
            [network for network, _ in rows],
            participant=participant,
            experiment=experiment,
        )
        selectable = [
            candidate.value
            for candidate in candidates
            if is_available[candidate.network.id]
        ]
        logger.debug(
            "%i of %i %ss accepted by the custom filter can take a trial now.",
            len(selectable),
            len(candidates),
            self._candidate_label,
        )
        if selectable:
            return selectable
        if candidates:
            return self._when_candidates_are_busy(
                participant,
                experiment,
                busy_networks=[candidate.network for candidate in candidates],
            )
        return []

    def _warn_if_many_candidates(self, n_candidates):
        if n_candidates < self._many_candidates_threshold or getattr(
            self, "_warned_about_many_candidates", False
        ):
            return
        self._warned_about_many_candidates = True
        overridden = [
            name
            for name in (*self._python_filter_hooks, *self._list_selection_hooks)
            if self._hook_is_overridden(name)
        ]
        logger.warning(
            "Trial maker %r loaded %i %ss to choose each trial because it "
            "overrides %s. Selection gets slower as the number of %ss grows. "
            "Filter and rank in the database with %s and %s instead, or set "
            "selection_pool_size to pass fewer candidates. See %s.",
            self.id,
            n_candidates,
            self._candidate_label,
            ", ".join(overridden),
            self._candidate_label,
            *self._query_hooks,
            _trial_selection_docs_url(),
        )

    def _build_candidates(self, discovered_chains, participant, experiment):
        """Build internal records for chain selection candidates."""

        chains = self._filter_eligible_candidates(
            discovered_chains,
            participant=participant,
            experiment=experiment,
        )
        return [Candidate(value=chain, network=chain) for chain in chains]

    #: Whether each planned item gives the participant exactly one trial.
    #: True for static nodes; chains give trials until they are exhausted.
    _plan_entries_are_single_trials = False
    #: Whether a node stops taking trials once it has ``trials_per_node``.
    #: Chains need this to grow correctly; static targets only drive recruitment.
    _enforces_node_capacity = True

    #: Whether, with ``sync_group_type``, a node's answer is a group's
    #: trials rather than one trial.
    _answers_are_groups = True
    #: Whether the paradigm can be played in sync groups at all. Set it to
    #: ``False`` where nodes are made from one participant's trials, for
    #: example because the next node reads ``parent.trial``.
    _supports_sync_groups = True
    #: Whether PsyNet grows networks as soon as they are ready, from the
    #: growth poller and when a trial is finalized. Set it to ``False`` in a
    #: trial maker that grows its networks itself, for example at the end of
    #: a round.
    grows_when_ready = True

    @property
    def _counts_groups(self):
        """Whether nodes count answers in sync groups rather than trials."""
        return self._answers_are_groups and self.sync_group_type is not None

    _find_hook_name = "find_chains"
    _select_hook_name = "select_chain"
    _order_argument = "chain_order"
    _order_items_name = "chains"

    def _select_trial_node(self, participant, experiment):
        """Work through the participant's blocks until a node is selected, or wait or exit."""
        state = participant.module_state
        if (
            self.max_trials_per_participant is not None
            and state.n_completed_trials >= self.max_trials_per_participant
        ):
            logger.debug(
                "N completed trials (%i) >= N trials per participant (%i), skipping forward",
                state.n_completed_trials,
                self.max_trials_per_participant,
            )
            return "exit"

        outcome = self.before_selection(participant, experiment)
        if outcome is not None:
            if outcome not in ("wait", "exit"):
                raise ValueError(
                    "before_selection must return None, 'wait', or 'exit'; "
                    f"got {outcome!r}"
                )
            logger.debug("before_selection returned %r.", outcome)
            return outcome

        while True:
            if self.should_finish_block(participant, state.block):
                logger.debug("Block %r is finished.", state.block)
            else:
                self._plan_block(participant, experiment)
                found = self._select_in_block(participant, experiment)
                if found is not None:
                    return found
                if self._move_past_focus(participant):
                    continue
            if state.is_last_block:
                return "exit"
            self._go_to_next_block(participant)

    def _select_in_block(self, participant, experiment):
        """Return a ``Selection``, ``"wait"``, ``"exit"``, or ``None`` when nothing is left here."""
        state = participant.module_state
        if (
            state.planned_network_ids is not None
            and not self._plan_wraps
            and self._focus_network_id(state) is None
        ):
            return None
        state._candidates_were_busy = False
        if self._uses_list_selection_hooks():
            discovered = getattr(self, self._find_hook_name)(participant, experiment)
        else:
            discovered = self._find_eligible_candidates(
                participant, experiment, limit=1, for_selection=True
            )
        if isinstance(discovered, str):
            if discovered not in ("wait", "exit"):
                raise ValueError(
                    f"{self._find_hook_name} must return a list, 'wait', or 'exit'; "
                    f"got {discovered!r}"
                )
            return discovered
        if not isinstance(discovered, list):
            raise TypeError(
                f"{self._find_hook_name} must return a list of eligible values, "
                "'wait', or 'exit'; it must not return None"
            )
        if not discovered:
            if state._candidates_were_busy:
                # Sync-group followers copy the leader's decision.
                for member_state in self._group_states(participant):
                    member_state.blocks_ended_busy = (
                        member_state.blocks_ended_busy or 0
                    ) + 1
            return None
        selection = self._coerce_selection(
            getattr(self, self._select_hook_name)(discovered, participant, experiment),
            allowed_values=discovered,
            method_name=self._select_hook_name,
        )
        return self._selection_to_node(selection)

    def _selection_to_node(self, selection):
        chain = selection.value
        if chain.head is None:
            raise RuntimeError(f"Selected chain {chain.id} has no head")
        return Selection(value=chain.head, context=selection.context)

    def _move_past_focus(self, participant):
        """Leave the current chain or planned item once it can give nothing more.

        Returns ``False`` if the participant was not committed to anything,
        and ``True`` after moving on.
        """
        state = participant.module_state
        focus = self._focus_network_id(state)
        if focus is None:
            return False
        if state.planned_network_ids is None:
            logger.debug("Chain %i is finished for this participant.", focus)
            self._update_group_states(participant, current_chain_id=None)
            return True
        if self._plan_entries_are_single_trials:
            logger.warning(
                "Skipping planned node in network %i for participant %i: it "
                "failed or no longer passes the eligibility checks.",
                focus,
                participant.id,
            )
        else:
            logger.debug("Planned chain %i is finished for this participant.", focus)
        self._update_group_states(participant, plan_position=state.plan_position + 1)
        return True

    def _rotating_plan(self, state):
        """Return the planned chains when they are taken in turn, else ``None``."""
        if self._plan_wraps:
            return state.planned_network_ids
        return None

    @property
    def _plan_wraps(self):
        return self.interleave_chains and not self._plan_entries_are_single_trials

    def _on_node_claimed(self, node, participant):
        state = participant.module_state
        plan = state.planned_network_ids
        if plan is not None:
            if self._plan_wraps:
                position = (plan.index(node.network_id) + 1) % len(plan)
                self._update_group_states(participant, plan_position=position)
            elif self._plan_entries_are_single_trials:
                self._update_group_states(
                    participant, plan_position=state.plan_position + 1
                )
        elif not self.interleave_chains:
            self._update_group_states(participant, current_chain_id=node.network_id)

    def _plan_block(self, participant, experiment):
        """Plan the current block's sequence on entry when its order is planned."""
        state = participant.module_state
        order = self._order_for_block(state.block)
        if state.planned_network_ids is not None or not _is_planned_order(order):
            return
        networks = (
            self._candidate_query(participant, experiment, focused=False)
            .order_by(self.network_class.id)
            .all()
        )
        if self._filters_candidates_in_python():
            candidates = [
                candidate.value
                for candidate in self._build_candidates(
                    networks, participant=participant, experiment=experiment
                )
            ]
        else:
            candidates = [self._candidate_value(network) for network in networks]
        if order == "listed":
            planned = candidates
        else:
            planned = call_function_with_context(
                order,
                experiment=experiment,
                participant=participant,
                trial_maker=self,
                block=state.block,
                **{self._order_items_name: candidates},
            )
            self._validate_plan(planned, candidates)
        network_ids = [self._candidate_network_id(value) for value in planned]
        self._warn_if_plan_length_is_unexpected(len(network_ids), state)
        logger.debug(
            "Planned %i %ss for participant %i in block %r.",
            len(network_ids),
            self._candidate_label,
            participant.id,
            state.block,
        )
        self._update_group_states(
            participant, planned_network_ids=network_ids, plan_position=0
        )

    def _warn_if_plan_length_is_unexpected(self, n_planned, state):
        """Warn once when a single-block static plan cannot match the expected trial count."""
        if not self._plan_entries_are_single_trials or state.n_blocks != 1:
            return
        expected = self.expected_trials_per_participant - self.n_repeat_trials
        for cap in (self.max_trials_per_participant, self.max_trials_per_block):
            if cap is not None:
                n_planned = min(n_planned, cap)
        if n_planned == expected or getattr(self, "_warned_about_plan_length", False):
            return
        self._warned_about_plan_length = True
        logger.warning(
            "Trial maker %r planned %i %ss for a participant, but "
            "expected_trials_per_participant is %s. Progress bars and payment "
            "estimates use expected_trials_per_participant.",
            self.id,
            n_planned,
            self._candidate_label,
            expected,
        )

    def _validate_plan(self, planned, candidates):
        name = f"The {self._order_argument} function"
        if not isinstance(planned, list):
            raise TypeError(
                f"{name} must return a list of the {self._order_items_name} it was "
                f"given; got {type(planned).__name__}."
            )
        allowed = {id(value) for value in candidates}
        if any(id(value) not in allowed for value in planned):
            raise ValueError(
                f"{name} must return only {self._order_items_name} it was given "
                "(the same objects, not re-queried copies)."
            )
        repeats_allowed = (
            self._plan_entries_are_single_trials
            and self.allow_revisiting_networks_in_across_chains
        )
        if not repeats_allowed and len({id(value) for value in planned}) != len(
            planned
        ):
            raise ValueError(
                f"{name} returned the same item twice. "
                + (
                    "Pass allow_repeated_nodes=True to plan repeats."
                    if self._plan_entries_are_single_trials
                    else "Each chain can appear only once."
                )
            )

    def _candidate_network_id(self, value):
        return value.id

    def _group_states(self, participant):
        """Return the module states that move together: the participant's, or the sync group's."""
        if self.sync_group_type:
            group = participant.active_sync_groups[self.sync_group_type]
            # Members who have left, or not yet reached this trial maker, are
            # in another module, so their current state isn't for this one.
            return [
                member.module_state
                for member in group.active_participants
                if member.module_state is not None
                and member.module_state.module_id == self.id
            ]
        return [participant.module_state]

    def _update_group_states(self, participant, **values):
        for state in self._group_states(participant):
            for key, value in values.items():
                setattr(state, key, value)

    def _go_to_next_block(self, participant):
        for state in self._group_states(participant):
            state.set_block_position(state.block_position + 1)
        group, run = self._group_run(participant)
        if run is not None:
            self._update_group_run(
                group, block_position=participant.module_state.block_position
            )
        logger.debug(
            "Participant %i moved to block %r.",
            participant.id,
            participant.module_state.block,
        )

    def _claim_node_capacity(self, node):
        """Lock the node and recount its trials so concurrent participants cannot overfill it.

        ``FOR NO KEY UPDATE`` serializes claims on the same node without
        conflicting with the key-share locks taken when trials referencing it
        are inserted. A successful claim holds the lock until the caller's
        transaction ends. A failed claim rolls back its savepoint, which
        releases the lock, so a request never holds a lock on a node it does
        not use; otherwise two requests reselecting at once could deadlock.
        """
        if not self._enforces_node_capacity:
            return True
        savepoint = db.session.begin_nested()
        node_cls = self.node_class
        # Postgres rechecks the condition once it holds the lock, so a node
        # answered without trials in the meantime isn't claimed.
        unanswered = db.session.scalar(
            select(node_cls.id)
            .where(
                node_cls.id == node.id,
                ~self._answered_without_trials_condition(node_cls),
            )
            .with_for_update(key_share=True)
        )
        n_answers = count_viable_trials_for_node(node.id, self._counts_groups)
        if unanswered is not None and n_answers < self.answers_per_node:
            savepoint.commit()
            return True
        savepoint.rollback()
        return False

    def select_chain(self, chains, participant, experiment):
        """Select from a nonempty list of eligible chains.

        Return a chain from ``chains`` or ``Selection(value, context)``.
        Returning ``None`` raises ``TypeError``. The returned chain must be
        one of the objects in ``chains``, not a re-queried copy.
        """
        return chains[0]

    def prioritize_networks(self, networks, participant, experiment):
        """Removed selection hook.

        :meta private:
        """
        self._raise_unsupported_selection_hook("prioritize_networks")

    def _filter_eligible_candidates(self, chains, participant, experiment):
        """Apply chain eligibility before wait/exit checks."""
        return self._validate_selection_subset(
            self.custom_chain_filter(chains, participant, experiment),
            allowed_values=chains,
            method_name="custom_chain_filter",
        )

    def custom_chain_filter(self, chains, participant, experiment):
        """Filter eligible chains before selection.

        Override this to remove chains the participant must not receive.
        The default returns the original list, or applies a deprecated
        ``custom_network_filter`` override when that is the only filter present.
        Ranking among eligible chains belongs in ``select_chain``.
        """
        return self._apply_deprecated_network_filter(
            chains,
            participant,
            replacement_method="custom_chain_filter",
        )

    def custom_network_filter(self, candidates, participant):
        """Deprecated list-based eligibility hook.

        Chain trial makers should override
        :meth:`~psynet.trial.chain.ChainTrialMaker.custom_chain_filter` instead.
        Static trial makers should override
        :meth:`~psynet.trial.static.StaticTrialMaker.custom_node_filter`.
        This method still receives candidate networks as keyword arguments
        (``candidates`` and ``participant``) and must return a subset of those
        objects.
        """
        return candidates

    def find_nodes(self, participant, experiment):
        """Wrong-paradigm selection hook.

        :meta private:
        """
        self._raise_unsupported_selection_hook("find_nodes")

    def select_node(self, nodes, participant, experiment):
        """Wrong-paradigm selection hook.

        :meta private:
        """
        self._raise_unsupported_selection_hook("select_node")

    def custom_node_filter(self, nodes, participant, experiment):
        """Wrong-paradigm selection hook.

        :meta private:
        """
        self._raise_unsupported_selection_hook("custom_node_filter")

    def filter_nodes_query(self, query, participant, experiment):
        """Wrong-paradigm selection hook.

        :meta private:
        """
        self._raise_unsupported_selection_hook("filter_nodes_query")

    def node_priority(self, participant, experiment):
        """Wrong-paradigm selection hook.

        :meta private:
        """
        self._raise_unsupported_selection_hook("node_priority")

    @staticmethod
    def filter_by_participant_id(chains, participant):
        return chains.filter_by(participant_id=participant.id)

    def exclude_participated(self, chains, participant):
        return chains.filter(
            not_(
                self.network_class.id.in_(
                    participant.module_state.participated_networks
                )
            )
        )

    def _completed_trial_count_for_node(self, node_cls):
        trial_table = Trial.__table__
        return (
            select(_answer_count(self._counts_groups))
            .select_from(trial_table)
            .where(
                trial_table.c.node_id == node_cls.id, _finalized_answer(trial_table.c)
            )
            .correlate_except(trial_table)
            .scalar_subquery()
        )

    @staticmethod
    def _pending_trials_for_node(node_cls):
        """Select the IDs of the node's trials that are neither finalized nor failed."""
        trial_table = Trial.__table__
        return (
            select(trial_table.c.id)
            .select_from(trial_table)
            .where(
                trial_table.c.node_id == node_cls.id,
                trial_table.c.failed.is_(False),
                trial_table.c.finalized.is_(False),
            )
            .correlate_except(trial_table)
        )

    @staticmethod
    def _has_pending_trials_for_node(node_cls):
        return ChainTrialMaker._pending_trials_for_node(node_cls).exists()

    def local_head_ready_condition(self, node_cls=None):
        """
        SQL expression for the standard chain readiness condition.

        This is the live replacement for the old ``ready_to_spawn`` cache:
        the head must be structurally able to spawn, have enough finalized
        non-repeat trials, and have no alive unfinished trials.
        """
        if node_cls is None:
            node_cls = self.node_class
        return and_(
            node_cls.can_spawn.is_(True),
            self._head_answered_condition(node_cls),
            ~self._has_pending_trials_for_node(node_cls),
            node_cls.async_on_deploy_pending.is_(False),
        )

    def _head_answered_condition(self, node_cls):
        """SQL condition for a node having all the answers it needs."""
        return or_(
            self._answered_without_trials_condition(node_cls),
            and_(
                node_cls.target_n_trials.is_not(None),
                self._completed_trial_count_for_node(node_cls)
                >= node_cls.target_n_trials,
            ),
        )

    def _answered_without_trials_condition(self, node_cls):
        """SQL condition for a node that needs no more answers, whatever its trials."""
        return false()

    def network_ready_to_grow_condition(self, network_cls=None, node_cls=None):
        if network_cls is None:
            network_cls = self.network_class
        if node_cls is None:
            node_cls = self.node_class
        return and_(
            self._growth_target_condition(network_cls, node_cls),
            self.local_head_ready_condition(node_cls),
        )

    def _growth_target_condition(self, network_cls, node_cls):
        """Check the destination before resolving any inputs for the next node."""
        return and_(
            network_cls.failed.is_(False),
            network_cls.full.is_(False),
            network_cls.async_post_grow_network_pending.is_(False),
        )

    def ready_to_grow_network_id_select(
        self, network_ids: Optional[Iterable[int]] = None
    ):
        """Select networks eligible for automatic growth."""
        query = self._growable_network_ids(network_ids)
        return query if self.grows_when_ready else query.where(false())

    def _growable_network_ids(self, network_ids):
        """Check readiness independently of who schedules growth."""
        query = (
            select(self.network_class.id)
            .select_from(self.network_class)
            .join(self.node_class, self.network_class.head_id == self.node_class.id)
            .where(self.network_class.trial_maker_id == self.id)
            .where(self.network_ready_to_grow_condition())
        )
        if network_ids is not None:
            query = query.where(self.network_class.id.in_(list(network_ids)))
        return query

    def ready_to_grow_network_query(self, network_ids: Optional[Iterable[int]] = None):
        """
        Return a query for networks that are ready to grow.

        The scheduler uses the corresponding ID select as the authoritative
        growth check for both within- and across-chain networks.
        """
        return self.network_class.query.filter(
            self.network_class.id.in_(self.ready_to_grow_network_id_select(network_ids))
        ).populate_existing()

    def prepare_to_grow(self, experiment):
        """
        Update state that network growth depends on.

        The growth poller calls this before it looks for networks that are
        ready to grow, in its own savepoint. Does nothing by default.
        """
        pass

    def get_networks_ready_to_grow(self, network_ids: Optional[Iterable[int]] = None):
        # Lock only the network IDs first. Loading full polymorphic network
        # objects can introduce DISTINCT clauses, which PostgreSQL does not
        # allow with FOR UPDATE. ``skip_locked`` keeps the poller non-blocking.
        id_rows = db.session.execute(
            self.ready_to_grow_network_id_select(network_ids).with_for_update(
                of=self.network_class, skip_locked=True
            )
        ).all()
        network_ids = [row[0] for row in id_rows]
        if not network_ids:
            return []
        return (
            self.network_class.query.filter(self.network_class.id.in_(network_ids))
            .populate_existing()
            .all()
        )

    def network_is_ready_to_grow(self, network):
        """
        Whether ``network`` is ready to grow, by the same query the growth poller uses.

        Like the poller, it locks the network, skipping it if another
        transaction is growing it, and then reloads it, so that two
        transactions can't both grow the same head.
        """
        return self._lock_growth_head(network, check_readiness=True) is not None

    def _lock_growth_head(self, network, check_readiness):
        """Lock the exact head requested, never a successor that happens to be ready."""
        # This runs for every finalized trial, so rule out networks that
        # can't grow, such as static ones, before querying and locking.
        head = network.head
        if network.failed or network.full or head is None or not head.can_spawn:
            return None
        db.session.flush()
        cls = self.network_class
        if check_readiness:
            query = self.ready_to_grow_network_id_select([network.id])
        else:
            # Manual graph growth may still need to store outputs. Held
            # rounds must wait for the lock rather than skip a vertex.
            query = (
                select(cls.id)
                .join(self.node_class, cls.head_id == self.node_class.id)
                .where(
                    cls.id == network.id,
                    cls.trial_maker_id == self.id,
                    self._growth_target_condition(cls, self.node_class),
                )
            )
        query = query.where(cls.head_id == head.id).with_for_update(
            of=cls, skip_locked=check_readiness
        )
        if db.session.scalar(query) is None:
            return None
        db.session.refresh(network)
        return network.head

    def _fail_after_grow_error(self, network):
        """Fail what made ``network`` ready to grow, after growing it raised, so that it isn't grown again."""
        if network.head is None:
            return
        if network.head.is_start_node:
            for trial in network.head.all_trials:
                trial.fail()
        else:
            network.head.fail()

    def _grow_after_finalized(self, node):
        """Grow the networks that a trial finalized at ``node`` may have made ready."""
        self.call_grow_network(node.network)

    def call_grow_network(self, network, check_readiness=True):
        from psynet.experiment import get_experiment

        experiment = get_experiment()
        with forbid_commits(f"{type(self).__name__}.grow_network"):
            grown = self.grow_network(
                network, experiment, check_readiness=check_readiness
            )
        assert isinstance(grown, bool)
        if grown:
            self._check_run_async_post_grow_network(network)
        return grown

    @log_time_taken
    def grow_network(self, network, experiment, check_readiness=True):
        """Grow one head. Manual growth bypasses scheduling, not input or generation checks."""
        head = self._lock_growth_head(network, check_readiness)
        if head is None:
            return False
        sources = self._growth_sources(head, experiment)
        if not sources:
            return False
        # A trial can fail between selection and locking its inputs. Recheck
        # readiness (including scoring and planning) against this same head.
        ready = self._growable_network_ids([network.id]).where(
            self.network_class.head_id == head.id
        )
        if db.session.scalar(ready) is None:
            return False
        node = self._build_child(sources, experiment)
        if node is None:  # The set of inputs changed while taking the locks.
            return False
        db.session.add(node)
        network.add_node(node)
        node.check_on_deploy()
        return True

    def _growth_sources(self, head, experiment):
        """Lock the inputs for growth, head first in the returned list."""
        head._reload_trials(lock=True)
        return [head]

    def _build_child(self, sources, experiment):
        """Build the next node from the locked answers."""
        (head,) = sources
        if self.sync_group_type is not None:
            head._note_reduced_groups(head.completed_and_processed_trials)
        # Dallinger disallows creating nodes for participants who have finished.
        if is_method_overridden(head, ChainNode, "make_next_definition"):
            definition = head.make_next_definition(experiment, None)
            seed = None
        else:
            definition = None
            seed = head.create_seed(experiment, None)
        return self.node_class(
            seed=seed,
            definition=definition,
            parent=head,
            network=head.network,
            experiment=experiment,
            propagate_failure=self.propagate_failure,
            participant=None,
        )

    def finalize_trial(self, answer, trial, experiment, participant):
        super().finalize_trial(answer, trial, experiment, participant)
        participated = participant.module_state.participated_networks
        if trial.network_id not in participated:
            participated.append(trial.network_id)
