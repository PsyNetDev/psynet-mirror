"""
Graph chains: one chain per vertex of a directed graph.

Each vertex of the graph owns one chain (a :class:`GraphChainNetwork`). A
vertex's node at generation (degree) ``g`` is built from its own node at
``g - 1`` and from the nodes at ``g - 1`` of the vertices with an edge into
it, so a vertex can only grow once all of its incoming neighbours have
finished the previous generation.

A trial maker can run several independent populations, one per structure in
``network_structure``, each recorded in :class:`GraphChainPopulation` with its
optional label. Every vertex, edge, planned generation, network and node
records its population's number as ``population``, and every query that follows edges or
looks up a vertex's chain matches on it, so populations never exchange
content and vertex IDs are only unique within one.

The network structure lives in the :class:`GraphChainVertex` and
:class:`GraphChainEdge` tables, so readiness to grow is one SQL query. The
structure can change during the experiment: each vertex and edge records the
generations it applies to, and :meth:`GraphChainTrialMaker.plan_generation`
lets the experiment change the structure from a given generation onwards.
Changes never apply to a generation that already has nodes, so every node of
a generation is built with the same structure. When generations are planned,
:class:`GraphChainGeneration` records each planned generation, and no node of
a generation is created before it is planned. Planning happens only in the
growth poller (:meth:`GraphChainTrialMaker.prepare_to_grow`), which is what
keeps a plan from racing with growth in participant requests.

With :class:`Seats`, a group's population grows only in its members'
requests, holding the population's row lock: at each round's barrier, or,
with ``Seats(wait_for="neighbours")``, whenever a member asks for their next
trial. There, a member who leaves takes their vertex out from the generation
after its current node, which other vertices may already have reached; that
is safe, because removing a vertex at ``g`` doesn't change how nodes at
``g`` are built.
"""

from dataclasses import dataclass
from typing import Callable, Literal, Optional, Sequence, Type, Union

from dallinger import db
from dallinger.models import timenow
from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    and_,
    false,
    func,
    or_,
    select,
)
from sqlalchemy.orm import aliased

from ..data import SQLBase, SQLMixin, register_table
from ..db import forbid_commits
from ..field import PythonObject
from ..sync import (
    LateAction,
    SyncGroup,
    SyncGroupRound,
    _execute_advisory_xact_lock,
    _lock_free_participants,
)
from ..timeline import CodeBlock, conditional
from ..utils import (
    NoArgumentProvided,
    call_function_with_context,
    get_logger,
    is_method_overridden,
    warn_from_caller,
)
from .chain import ChainNetwork, ChainNode, ChainTrial, ChainTrialMaker
from .main import _record_sync_group

logger = get_logger()


@register_table
class GraphChainPopulation(SQLBase, SQLMixin):
    """
    Stores the independent populations of a graph chain trial maker.

    There is one row per structure in the trial maker's ``network_structure``.
    ``number`` counts from 0 in list order and is what the other graph tables,
    networks and nodes store as ``population``. ``label`` is the structure's
    optional ``"label"``, which several populations can share, for example
    the condition they belong to. ``structure`` is the structure at
    generation 0.

    With :class:`Seats`, each sync group is one population, created when the
    group first reaches the trial maker. ``sync_group_id`` records the group,
    and ``generation`` is the generation its members are answering, or with
    ``Seats(wait_for="neighbours")`` the earliest one any vertex is at.
    """

    __tablename__ = "graph_chain_population"

    id = Column(Integer, primary_key=True, autoincrement=True)
    trial_maker_id = Column(String, index=True)
    number = Column(Integer)
    label = Column(String)
    structure = Column(PythonObject)
    sync_group_id = Column(Integer, ForeignKey("sync_group.id"), index=True)
    generation = Column(Integer)

    __table_args__ = (
        UniqueConstraint(
            "trial_maker_id",
            "number",
            name="unique_graph_chain_population",
        ),
    )


def _population_label(trial_maker_id, number):
    return db.session.scalar(
        select(GraphChainPopulation.label).where(
            GraphChainPopulation.trial_maker_id == trial_maker_id,
            GraphChainPopulation.number == number,
        )
    )


@register_table
class GraphChainVertex(SQLBase, SQLMixin):
    """
    Stores the vertices of a graph chain trial maker.

    Graph topology is normalized into vertices and edges so graph readiness can
    be queried efficiently in SQL instead of relying on serialized Python lists.

    A vertex has nodes from degree ``first_generation`` to
    ``last_generation``. ``last_generation`` is ``None`` while the vertex runs
    until ``n_generations``; a vertex removed at generation ``g`` ends,
    like any chain, with a final node at ``g`` that takes no trials.
    Vertex IDs are unique within a ``population``.

    With ``Seats(wait_for="neighbours")``, ``seat_holder_id`` is the
    participant who holds the vertex, or ``None`` while it is vacant.
    """

    __tablename__ = "graph_chain_vertex"

    id = Column(Integer, primary_key=True, autoincrement=True)
    trial_maker_id = Column(String, index=True)
    population = Column(Integer, default=0, nullable=False)
    vertex_id = Column(Integer, index=True)
    block = Column(String, index=True)
    participant_group = Column(String, index=True)
    first_generation = Column(Integer, default=0)
    last_generation = Column(Integer)
    seed = Column(PythonObject)
    seat_holder_id = Column(Integer, ForeignKey("participant.id"), index=True)

    __table_args__ = (
        UniqueConstraint(
            "trial_maker_id",
            "population",
            "vertex_id",
            name="unique_graph_chain_vertex",
        ),
    )


@register_table
class GraphChainEdge(SQLBase, SQLMixin):
    """
    Stores directed dependencies between graph-chain vertices.

    The target vertex's node at generation ``g`` is built from the origin
    vertex's node at ``g - 1``, for every ``g`` from ``first_generation`` to
    ``last_generation`` (``None`` means no end). The target can only grow to
    ``g`` once the origin's node at ``g - 1`` is ready.
    """

    __tablename__ = "graph_chain_edge"

    id = Column(Integer, primary_key=True, autoincrement=True)
    trial_maker_id = Column(String, index=True)
    population = Column(Integer, default=0, nullable=False)
    origin_vertex_id = Column(Integer, index=True)
    target_vertex_id = Column(Integer, index=True)
    first_generation = Column(Integer, default=0)
    last_generation = Column(Integer)

    __table_args__ = (
        Index(
            "ix_graph_chain_edge_trial_target_origin",
            "trial_maker_id",
            "population",
            "target_vertex_id",
            "origin_vertex_id",
        ),
    )


@register_table
class GraphChainGeneration(SQLBase, SQLMixin):
    """
    Records each generation that a graph chain trial maker has planned, per population.

    Only used by trial makers that plan generations (see
    :meth:`GraphChainTrialMaker.plan_generation`). ``change`` is the change to
    the population's network structure that the plan made, if any.
    """

    __tablename__ = "graph_chain_generation"

    id = Column(Integer, primary_key=True, autoincrement=True)
    trial_maker_id = Column(String, index=True)
    population = Column(Integer, default=0, nullable=False)
    generation = Column(Integer)
    change = Column(PythonObject)

    __table_args__ = (
        UniqueConstraint(
            "trial_maker_id",
            "population",
            "generation",
            name="unique_graph_chain_generation",
        ),
    )


@dataclass(frozen=True)
class Seats:
    """
    Run a graph chain trial maker with the same people throughout.

    Pass ``seats=Seats()`` to :class:`GraphChainTrialMaker`, together with
    ``sync_group_type``. Each sync group then gets its own population, built
    from ``network_structure`` when the group first reaches the trial maker,
    and each member holds a vertex. Every generation is a round: each member
    answers their vertex's node, and once the whole group has finished, every
    vertex grows at once. See :ref:`graph_chains_seated`.

    By default, a member who leaves the group takes their vertex out of the
    network. Newcomers admitted to the group at the start of a round take any
    vacant vertices (see :meth:`GraphChainTrialMaker.assign_seats`).

    A round can be one live game played by the whole group across the
    network: the trial class sets ``live_game_class``, and its ``show_trial``
    returns a :class:`~psynet.live_game.PlayLiveGame` with
    :meth:`GraphChainTrial.round_network` as its settings and
    :meth:`GraphChainTrial.round_seats` as its player settings. The game
    waits for every member, so a member left without a vertex doesn't sit
    out the round: they leave the group as ``"finished"`` and move on.

    Parameters
    ----------
    tenure :
        If set, members retire after answering this many rounds: they leave
        the group and move on in the timeline, and their vertex stays, vacant,
        for a newcomer. Members who joined together retire together.

    replace_leavers :
        If ``True``, the vertex of a member who leaves the group stays, vacant,
        for a newcomer, instead of leaving the network.

    max_missed_rounds :
        If set, a member whose trials ended on their time limit this many
        rounds in a row is removed from the group, as if late, and their
        vertex is treated like a leaver's.

    wait_for :
        ``"group"`` (default) runs the generations in lockstep, as described
        above. ``"neighbours"`` starts the group's first round together, but
        then gives each member their next trial as soon as the vertices they
        read from have finished the previous generation, so members wait
        only for those neighbours, and parts of the network can be a few
        generations apart. Members keep their vertex, a newcomer is admitted
        as soon as a vertex is vacant, and
        :meth:`GraphChainTrialMaker.plan_generation` is called when the
        first vertex reaches a generation, so it can't read
        :meth:`GraphChainTrialMaker.get_outputs`. See
        :ref:`graph_chains_seated_neighbours`.
    """

    tenure: Optional[int] = None
    replace_leavers: bool = False
    max_missed_rounds: Optional[int] = None
    wait_for: str = "group"

    def __post_init__(self):
        if self.wait_for not in ("group", "neighbours"):
            raise ValueError(
                'Seats wait_for must be "group" or "neighbours", got '
                f"{self.wait_for!r}."
            )
        for name in ["tenure", "max_missed_rounds"]:
            value = getattr(self, name)
            if value is not None and (not isinstance(value, int) or value < 1):
                raise ValueError(
                    f"Seats {name} must be a positive integer, got {value!r}."
                )


def undirected_edges(pairs) -> list:
    """
    Return edges in both directions between each pair of vertices.

    Parameters
    ----------
    pairs :
        Pairs of vertex IDs, such as ``[(0, 1), (1, 2)]``.

    Returns
    -------
    list
        Edges in the form that ``network_structure`` and
        :meth:`GraphChainTrialMaker.plan_generation` take, for example
        ``[{"origin": 0, "target": 1}, {"origin": 1, "target": 0}, ...]``.
    """
    return [
        {"origin": origin, "target": target}
        for a, b in pairs
        for origin, target in [(a, b), (b, a)]
    ]


class _SeedBundleMixin:
    """Read a graph chain definition, which lists the vertex's own content first and then its incoming vertices'."""

    @property
    def own_content(self):
        """The content of this vertex's own previous node (or its starting content)."""
        (item,) = [item for item in self.definition if item["is_center"]]
        return item["content"]

    @property
    def incoming_contents(self) -> dict:
        """The contents of the incoming vertices' previous nodes, by vertex ID."""
        return {
            item["vertex_id"]: item["content"]
            for item in self.definition
            if not item["is_center"]
        }

    @property
    def incoming_nodes(self) -> dict:
        """
        The incoming vertices' previous nodes, by vertex ID.

        These are the nodes that :attr:`incoming_contents` came from, so a
        trial can show more about its sources than their content, such as
        their chain's ``vertex_id`` or ``population_label``, or a score of
        the design's own. A vertex's starting content has no node, so its
        entry is ``None``.
        """
        node_ids = {
            item["vertex_id"]: item.get("node_id")
            for item in self.definition
            if not item["is_center"]
        }
        nodes = {
            node.id: node
            for node in GraphChainNode.query.filter(
                GraphChainNode.id.in_([i for i in node_ids.values() if i is not None])
            )
        }
        return {vertex_id: nodes.get(i) for vertex_id, i in node_ids.items()}


def _edge_applies_at(generation):
    """SQL condition for edges used to build nodes at ``generation``."""
    return and_(
        GraphChainEdge.first_generation <= generation,
        or_(
            GraphChainEdge.last_generation.is_(None),
            GraphChainEdge.last_generation >= generation,
        ),
    )


def _vertex_exists_at(generation):
    """SQL condition for vertices that have a node at ``generation``."""
    return and_(
        GraphChainVertex.first_generation <= generation,
        or_(
            GraphChainVertex.last_generation.is_(None),
            GraphChainVertex.last_generation >= generation,
        ),
    )


def _same_vertex(network, trial_maker_id, population, vertex_id):
    """SQL condition for ``network`` being the chain of one vertex of one population."""
    return and_(
        network.trial_maker_id == trial_maker_id,
        network.population == population,
        network.vertex_id == vertex_id,
    )


def _get_incoming_nodes(trial_maker_id, population, target_vertex_id, generation):
    """Return the nodes at ``generation - 1`` that feed the target's node at ``generation``."""
    return (
        db.session.query(GraphChainNode)
        .join(GraphChainNetwork, GraphChainNode.network_id == GraphChainNetwork.id)
        .join(
            GraphChainEdge,
            _same_vertex(
                GraphChainNetwork,
                GraphChainEdge.trial_maker_id,
                GraphChainEdge.population,
                GraphChainEdge.origin_vertex_id,
            ),
        )
        .filter(
            GraphChainEdge.trial_maker_id == trial_maker_id,
            GraphChainEdge.population == population,
            GraphChainEdge.target_vertex_id == target_vertex_id,
            _edge_applies_at(generation),
            GraphChainNode.degree == generation - 1,
            GraphChainNode.failed.is_(False),
        )
        .order_by(GraphChainNetwork.vertex_id)
        .all()
    )


class GraphChainNetwork(ChainNetwork):
    """
    A Network class for graph chains. A graph chain corresponds to the evolution of
    a vertex within a graph.

    Parameters (for now stating the new ones)
    -----------------------------------------

    vertex_id
        The id of the vertex that the network is representing within the graph.

    population
        The population, numbered from 0, that the vertex belongs to.

    source_seed
        Source seed to use when initializing the graph in the trialmaker.

    """

    vertex_id = Column(Integer)
    population = Column(Integer)
    source_seed = Column(PythonObject)

    def __init__(
        self,
        trial_maker_id: str,
        experiment,
        start_node: "GraphChainNode",
        chain_type: str,
        trials_per_node: int,
        target_n_nodes: int,
        participant=None,
        id_within_participant: Optional[int] = None,
    ):
        self.vertex_id = start_node.vertex_id
        self.population = start_node.population
        self.source_seed = start_node.seed

        super().__init__(
            trial_maker_id=trial_maker_id,
            start_node=start_node,
            experiment=experiment,
            chain_type=chain_type,
            trials_per_node=trials_per_node,
            target_n_nodes=target_n_nodes,
            participant=participant,
            id_within_participant=id_within_participant,
        )

    def get_incoming_vertex_ids(self, generation):
        """Return the vertices whose nodes at ``generation - 1`` feed this vertex's node at ``generation``."""
        return [
            edge.origin_vertex_id
            for edge in GraphChainEdge.query.filter(
                GraphChainEdge.trial_maker_id == self.trial_maker_id,
                GraphChainEdge.population == self.population,
                GraphChainEdge.target_vertex_id == self.vertex_id,
                _edge_applies_at(generation),
            )
            .order_by(GraphChainEdge.origin_vertex_id)
            .all()
        ]

    def get_outgoing_vertex_ids(self, generation):
        """Return the vertices whose nodes at ``generation`` are fed by this vertex's node at ``generation - 1``."""
        return [
            edge.target_vertex_id
            for edge in GraphChainEdge.query.filter(
                GraphChainEdge.trial_maker_id == self.trial_maker_id,
                GraphChainEdge.population == self.population,
                GraphChainEdge.origin_vertex_id == self.vertex_id,
                _edge_applies_at(generation),
            )
            .order_by(GraphChainEdge.target_vertex_id)
            .all()
        ]

    @property
    def population_label(self):
        """The label of this chain's population, from its structure's ``"label"``."""
        return _population_label(self.trial_maker_id, self.population)

    @property
    def incoming_vertex_ids(self):
        """The vertices that fed this vertex's current head."""
        return self.get_incoming_vertex_ids(self.degree)

    @property
    def outgoing_vertex_ids(self):
        """The vertices whose next nodes this vertex's current head feeds."""
        return self.get_outgoing_vertex_ids(self.degree + 1)

    def end_at_generation(self, generation):
        """Make the node at ``generation`` this chain's final node, which takes no trials."""
        if generation >= self.target_n_nodes:
            return
        self.target_n_trials -= (
            self.target_n_nodes - generation
        ) * self.trials_per_node
        self.target_n_nodes = generation


Index(
    "ix_graph_chain_network_trial_maker_vertex",
    GraphChainNetwork.trial_maker_id,
    GraphChainNetwork.population,
    GraphChainNetwork.vertex_id,
)


class GraphChainTrial(_SeedBundleMixin, ChainTrial):
    """
    A Trial class for graph chains.

    :attr:`own_content` and :attr:`incoming_contents` read the trial's
    definition, which is its node's definition.
    """

    def make_definition(self, experiment, participant):
        """
        (Built-in)
        In a graph chain, the trial's definition equals the definition of
        the node that created it.

        Parameters
        ----------

        experiment
            An instantiation of :class:`psynet.experiment.Experiment`,
            corresponding to the current experiment.

        participant
            Optional participant with which to associate the trial.

        Returns
        -------

        object
            The trial's definition, equal to the node's definition.
        """
        return self.node.definition

    def round_network(self) -> dict:
        """
        Return the whole network of this trial's round, with :class:`Seats`.

        Every member's trial in a round returns the same value, so it can be
        a :class:`~psynet.live_game.PlayLiveGame`'s ``settings``, for a live
        game that the whole group plays across the network.

        Returns
        -------
        dict
            ``"generation"``, the round's generation; ``"vertices"``, a list
            of ``{"vertex": vertex_id, "content": content}`` with each
            vertex's content going into the round, as :attr:`own_content`
            gives it for the vertex's own trial; and ``"edges"``, a list of
            ``[origin, target]`` pairs that apply in the round.
        """
        trial_maker = self._seated_trial_maker("round_network")
        generation, population = self.node.degree, self.node.population
        nodes = trial_maker.get_nodes(generation, population)
        structure = trial_maker.get_network_structure(generation, population)
        return {
            "generation": generation,
            "vertices": [
                {"vertex": vertex_id, "content": nodes[vertex_id].own_content}
                for vertex_id in structure["vertices"]
                if vertex_id in nodes
            ],
            "edges": [[e["origin"], e["target"]] for e in structure["edges"]],
        }

    def round_seats(self) -> dict:
        """
        Return the vertex each member answers in this trial's round, by participant ID, with :class:`Seats`.

        Pass it as a :class:`~psynet.live_game.PlayLiveGame`'s
        ``player_settings``, so that the game's ``initial_state`` gets each
        player's vertex in player order.
        """
        self._seated_trial_maker("round_seats")
        return {
            trial.participant_id: trial.node.vertex_id
            for trial in self.group_round.trials
            if not trial.failed
        }

    def _seated_trial_maker(self, method):
        trial_maker = self.trial_maker
        if trial_maker.seats is None or trial_maker.seats.wait_for != "group":
            raise RuntimeError(
                f"{type(self).__name__}.{method} needs rounds, so the trial "
                'maker needs seats=Seats() with the default wait_for="group".'
            )
        return trial_maker

    @property
    def failure_cascade(self):
        """Fail nothing else: a graph chain never remakes a node because a trial failed."""
        return []

    def fail(self, reason=None):
        """
        Fail the trial.

        Before its node's output is computed, a failed trial just doesn't
        count, and the node waits for another response. Afterwards nothing
        is remade: the node is marked ``output_includes_failed_trial``, and
        the nodes made from it, down its chain and along its links, are
        marked ``made_from_failed_trial``.
        """
        contributed = (
            not self.failed
            and self.finalized
            and not self.is_repeat_trial
            and self.node.has_output
        )
        super().fail(reason)
        if contributed:
            self.node.mark_output_includes_failed_trial()

    def on_finalized(self):
        super().on_finalized()
        # Graph chains have cross-network dependencies, so a finalized trial can
        # make outgoing graph vertices growable. Keep this request-path fast by
        # checking only targets that depend on this finalized node's vertex and
        # degree; the scheduled poller remains the correctness backstop.
        if not self.trial_maker or self.trial_maker.seats is not None:
            return
        db.session.flush()
        network_ids = self.trial_maker.get_candidate_network_ids_after_finalized_node(
            self.node
        )
        for network in self.trial_maker.get_networks_ready_to_grow(network_ids):
            self.trial_maker.call_grow_network(network, check_readiness=False)


class GraphChainNode(_SeedBundleMixin, ChainNode):
    """
    A Node class for graph chains.

    The node's definition lists the vertex's own content first and then its
    incoming vertices' contents; read them with :attr:`own_content` and
    :attr:`incoming_contents`.

    Parameters (for now stating the new ones)
    -----------------------------------------

    vertex_id
        The id of the vertex that the network is representing within the graph.

    population
        The population, numbered from 0, that the vertex belongs to.

    """

    def __init__(
        self,
        seed,
        degree: int,
        network,
        experiment,
        propagate_failure: bool,
        vertex_id: int,
        participant=None,
        participant_group=None,
        block=None,
        population: int = 0,
    ):
        self.vertex_id = vertex_id
        self.population = population
        super().__init__(
            seed=seed,
            degree=degree,
            network=network,
            experiment=experiment,
            propagate_failure=propagate_failure,
            participant=participant,
            participant_group=participant_group,
            block=block,
        )

    @staticmethod
    def generate_class_seed(vertex=None):
        raise NotImplementedError

    def create_definition_from_seed(self, seed, experiment, participant):
        """
        (Built-in)
        In a graph chain, the next node in the chain
        is a faithful reproduction of the previous iteration.

        Parameters
        ----------

        seed
            The seed being passed to the node.

        experiment
            An instantiation of :class:`psynet.experiment.Experiment`,
            corresponding to the current experiment.

        participant
            Current participant, if relevant.

        Returns
        -------

        object
            The node's new definition, which is a faithful reproduction of the seed
            that it was passed.
        """
        # The next node in the chain is a faithful reproduction of the previous iteration.
        return seed

    def summarize_trials(self, trials: list, experiment, participant):
        """
        (Abstract method, to be overridden)
        This method should summarize the answers to the provided trials.
        A default method is implemented for cases when there is
        just one trial per node; in this case, the method
        extracts and returns the trial's answer, available in ``trial.answer``.
        The method must be extended if it is to cope with multiple trials per node,
        however.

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

        if len(trials) == 1:
            return trials[0].answer
        raise NotImplementedError

    vertex_id = Column(Integer)
    population = Column(Integer)
    output = Column(PythonObject)
    has_output = Column(Boolean, default=False, nullable=False)
    output_includes_failed_trial = Column(Boolean, default=False, nullable=False)
    made_from_failed_trial = Column(Boolean, default=False, nullable=False)
    output_without_responses = Column(Boolean, default=False, nullable=False)

    @property
    def failure_cascade(self):
        """Fail only this node's trials, not the nodes made from it."""
        return [lambda: self.alive_trials]

    def mark_output_includes_failed_trial(self):
        """Mark this node's output, and the nodes already made from it, as including a failed trial."""
        self.output_includes_failed_trial = True
        network = self.network
        vertex_ids = [
            network.vertex_id,
            *network.get_outgoing_vertex_ids(self.degree + 1),
        ]
        readers = (
            GraphChainNode.query.join(
                GraphChainNetwork, GraphChainNode.network_id == GraphChainNetwork.id
            )
            .filter(
                GraphChainNetwork.trial_maker_id == network.trial_maker_id,
                GraphChainNetwork.population == network.population,
                GraphChainNetwork.vertex_id.in_(vertex_ids),
                GraphChainNode.degree == self.degree + 1,
            )
            .all()
        )
        for reader in readers:
            reader.made_from_failed_trial = True

    def create_seed(self, experiment, participant, seated=False):
        """
        Return what this node produced, summarizing its trials only once.

        The next node of this chain and the next nodes of the chains it is
        linked to all read this, so it is computed the first time any of them
        needs it and stored, and they all get the same output even when
        :meth:`summarize_trials` is random or expensive. Trials that fail
        afterwards don't change it. With ``seated``, as with :class:`Seats`,
        trials that ended on their time limit don't count, and a node with
        no other trials gets :meth:`content_without_responses` instead.
        """
        if not self.has_output:
            db.session.refresh(self, with_for_update=True)
        if not self.has_output:
            trials = self.completed_and_processed_trials
            if seated:
                trials = [t for t in trials if not t.time_limit_reached]
                if not trials:
                    self.output = self.content_without_responses(experiment)
                    self.output_without_responses = True
            if not self.output_without_responses:
                self.output = self.summarize_trials(trials, experiment, participant)
            self.has_output = True
            db.session.flush()
        return self.output

    def content_without_responses(self, experiment):
        """
        Return this node's output when nobody answered it, with :class:`Seats`.

        A seated node has no usable response when its member's trial ended
        on its time limit, or when nobody was seated at its vertex. Node
        classes used with :class:`Seats` must override this method, because
        the right answer depends on what the content is:

        - If it is a state that persists, such as an estimate or an opinion,
          return ``self.own_content`` to keep it.
        - If it is an action taken each round, such as a contribution or a
          vote, return a "no action" value, such as ``None`` or ``0``.

        Either way, the node is marked ``output_without_responses``.
        """
        raise NotImplementedError

    @property
    def population_label(self):
        """The label of this node's population, from its structure's ``"label"``."""
        return _population_label(self.trial_maker_id, self.population)

    @property
    def incoming_vertex_ids(self):
        """The vertices whose nodes at the previous generation fed this node."""
        if self.network is None:
            raise AttributeError(
                "GraphChainNode.incoming_vertex_ids is derived from "
                "GraphChainEdge rows and is only available once the node has "
                "been assigned to a network."
            )
        return self.network.get_incoming_vertex_ids(self.degree)

    @property
    def outgoing_vertex_ids(self):
        """The vertices whose nodes at the next generation this node feeds."""
        if self.network is None:
            raise AttributeError(
                "GraphChainNode.outgoing_vertex_ids is derived from "
                "GraphChainEdge rows and is only available once the node has "
                "been assigned to a network."
            )
        return self.network.get_outgoing_vertex_ids(self.degree + 1)

    def get_incoming_nodes(self):
        """Return the nodes at this node's degree that feed this vertex's next node."""
        return _get_incoming_nodes(
            self.network.trial_maker_id,
            self.network.population,
            self.network.vertex_id,
            self.degree + 1,
        )


Index(
    "ix_graph_chain_node_network_degree",
    GraphChainNode.network_id,
    GraphChainNode.degree,
)


class GraphChainTrialMaker(ChainTrialMaker):
    """
    A TrialMaker class for graph chains;
    see the documentation for
    :class:`~psynet.trial.chain.ChainTrialMaker`
    for usage instructions.

    Parameters
    ----------

    network_structure
        A representation of the graph structure to instantiate.
        The representation consistes of a dictionary of vertices and edges.
        E.g. {"vertices": [1,2], "edges": [{"origin": 1, "target": 2}]}

        The "blocks" and "participant_groups" keys are optional and can be used to specify the blocks and participant groups for each vertex.
        E.g. {"vertices": [1,2], "edges": [{"origin": 1, "target": 2}], "blocks": {1: "block1", 2: "block2"], "participant_groups": {1: "group1", 2: "group2"}}

        A list of such dictionaries runs one independent population per
        dictionary, numbered from 0 in list order. Populations never exchange
        content, and vertex IDs only need to be unique within a population.
        An optional ``"label"`` key names the population's condition, and
        several populations can share it. For example, with
        ``CENTRALIZED = {"label": "centralized", ...}`` and a similar
        ``DECENTRALIZED``, ``[CENTRALIZED] * 10 + [DECENTRALIZED] * 10``
        compares two networks with ten populations each. The
        :class:`GraphChainPopulation` table records each population's number,
        label and starting structure.

        This is the structure at generation 0. To change it later, override
        :meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation`.

        With ``seats``, pass one structure, or a function that returns one,
        which is called when a group first reaches the trial maker. The
        function can take ``group``, the sync group, and
        ``population_number``, the number its population will get, counting
        from 0, for example to alternate conditions with
        ``CONDITIONS[population_number % 2]``.

    propagate_failure
        Deprecated and ignored. A trial that fails before its node's output
        is computed doesn't count, and the node waits for another response.
        One that fails afterwards changes nothing but marks: its node gets
        ``output_includes_failed_trial``, and the nodes made from it, down its
        chain and along its links, get ``made_from_failed_trial``.

    stay_in_population
        If ``True`` (the default), a participant only takes trials in the
        population of their first chain, so that each population is an
        independent observation. Set it to ``False`` to let participants
        contribute to several populations.

    n_generations
        How many generations take responses. Each chain's nodes at generations
        ``0`` to ``n_generations - 1`` take trials, and its node at generation
        ``n_generations`` takes none: it holds the chain's final state.

    max_nodes_per_chain
        Deprecated name for ``n_generations``.

    wait_for_previous_generation
        If ``True``, no vertex starts generation ``g`` until every vertex has
        finished generation ``g - 1``, so that
        :meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation`
        sees the whole previous generation. Defaults to ``False``, where each
        vertex grows as soon as its incoming neighbours are ready.

    seats
        Pass :class:`Seats` to run the network with the same people
        throughout: each group of ``sync_group_type`` gets its own
        population, each member holds a vertex, and every generation is a
        round. The node class must then define
        :meth:`~GraphChainNode.content_without_responses`. The seats decide
        ``expected_trials_per_participant``, ``max_trials_per_participant``,
        ``chains_per_participant``, ``trials_per_node`` and ``recruit_mode``,
        so passing them raises an error. See :ref:`graph_chains_seated`.
    """

    def __init__(
        self,
        *,
        id_,
        node_class: Type[GraphChainNode],
        trial_class: Type[GraphChainTrial],
        network_structure,
        chain_type: str = "across",
        expected_trials_per_participant: int | str = NoArgumentProvided,
        max_trials_per_participant: Optional[int | str] = NoArgumentProvided,
        chains_per_participant: Optional[int] = NoArgumentProvided,
        trials_per_node: int = NoArgumentProvided,
        check_performance_at_end: bool,
        check_performance_every_trial: bool,
        recruit_mode: Optional[str] = None,
        target_n_participants: Optional[int] = None,
        n_participants_completion: Literal["experiment", "trial_maker"] = "experiment",
        n_generations: Optional[int] = None,
        max_nodes_per_chain: Optional[int] = None,
        max_trials_per_block: Optional[int] = None,
        block_order="random",
        chain_order="random",
        interleave_chains: bool = True,
        balance_across_chains=None,
        fail_trials_on_premature_exit: bool = False,
        fail_trials_on_participant_performance_check: bool = False,
        propagate_failure=NoArgumentProvided,
        n_repeat_trials: int = 0,
        wait_for_networks: bool = False,
        wait_for_previous_generation: bool = False,
        stay_in_population: bool = True,
        allow_revisiting_networks_in_across_chains: bool = False,
        choose_participant_group: Optional[callable] = None,
        sync_group_type: Optional[str] = None,
        sync_group_max_wait_time: Optional[Union[float, Callable]] = NoArgumentProvided,
        sync_group_max_wait_action: Literal["fail", "leave_group"] = "fail",
        sync_group_late_after: Optional[float] = None,
        sync_group_late_action: Optional[LateAction] = None,
        sync_group_also_leave: Optional[Sequence[str]] = None,
        sync_group_waiting_message=None,
        sync_group_newcomer_max_wait: Optional[float] = None,
        seats: Optional[Seats] = None,
    ):
        if chain_type == "within":
            raise NotImplementedError  # UNCLEAR TO ME HOW TO UNITE THE ON-DEMAND CREATION OF WITHIN CHAINS AND THE PRE-DFINED GRAPH NETWORK STRUCTURE
        if max_nodes_per_chain is not None:
            if n_generations is not None:
                raise ValueError(
                    f"Trial maker {id_!r} got both n_generations and "
                    "max_nodes_per_chain; pass only n_generations."
                )
            warn_from_caller(
                "GraphChainTrialMaker's max_nodes_per_chain is deprecated; "
                "pass n_generations instead.",
                DeprecationWarning,
            )
            n_generations = max_nodes_per_chain
        if n_generations is None:
            raise ValueError(
                f"Trial maker {id_!r} needs n_generations: how many generations "
                "take responses."
            )
        if propagate_failure is not NoArgumentProvided:
            warn_from_caller(
                "GraphChainTrialMaker's propagate_failure is deprecated and "
                "ignored: a trial that fails after its node has grown marks the "
                "nodes made from it instead of remaking them.",
                DeprecationWarning,
            )
        per_participant = {
            "expected_trials_per_participant": expected_trials_per_participant,
            "max_trials_per_participant": max_trials_per_participant,
            "chains_per_participant": chains_per_participant,
            "trials_per_node": trials_per_node,
        }
        if seats is None:
            missing = [k for k, v in per_participant.items() if v is NoArgumentProvided]
            if missing:
                raise TypeError(f"Trial maker {id_!r} needs {', '.join(missing)}.")
            if callable(network_structure):
                raise ValueError(
                    f"Trial maker {id_!r}: network_structure can only be a "
                    "function of the group with seats=Seats()."
                )
        else:
            self._check_seated_settings(
                id_,
                node_class,
                network_structure,
                sync_group_type,
                given=[
                    *(
                        k
                        for k, v in per_participant.items()
                        if v is not NoArgumentProvided
                    ),
                    *(["recruit_mode"] if recruit_mode is not None else []),
                    *(
                        ["balance_across_chains"]
                        if balance_across_chains is not None
                        else []
                    ),
                    *(
                        ["allow_revisiting_networks_in_across_chains"]
                        if allow_revisiting_networks_in_across_chains
                        else []
                    ),
                ],
            )
            expected_trials_per_participant = n_generations
            max_trials_per_participant = n_generations
            chains_per_participant = None
            trials_per_node = 1
        self.seats = seats
        if self._waits_for_neighbours and is_method_overridden(
            self, GraphChainTrialMaker, "assign_seats"
        ):
            raise TypeError(
                f'Trial maker {id_!r}: with Seats(wait_for="neighbours"), '
                "members keep their vertex and newcomers take vacant ones, so "
                f"{type(self).__name__} can't override assign_seats."
            )
        if self._waits_for_neighbours and trial_class.live_game_class is not None:
            raise TypeError(
                f"Trial maker {id_!r}: {trial_class.__name__} plays a live game, "
                "which needs the whole group at once, so use seats=Seats() "
                'with the default wait_for="group".'
            )
        if seats is not None:
            # Members who sit out a round wait at the round's barrier, whose
            # own settings limit the wait.
            self.max_time_waiting_for_trial = None
        self.network_structure = network_structure
        if callable(network_structure):
            self.network_structures = []
        elif isinstance(network_structure, (list, tuple)):
            self.network_structures = list(network_structure)
        else:
            self.network_structures = [network_structure]
        chains_per_experiment = (
            0
            if seats is not None
            else sum(
                len(structure["vertices"]) for structure in self.network_structures
            )
        )
        self.wait_for_previous_generation = wait_for_previous_generation
        self.stay_in_population = stay_in_population
        super().__init__(
            id_=id_,
            node_class=node_class,
            trial_class=trial_class,
            chain_type=chain_type,
            expected_trials_per_participant=expected_trials_per_participant,
            max_trials_per_participant=max_trials_per_participant,
            chains_per_participant=chains_per_participant,
            chains_per_experiment=chains_per_experiment,
            trials_per_node=trials_per_node,
            block_order=block_order,
            chain_order=chain_order,
            interleave_chains=interleave_chains,
            balance_across_chains=balance_across_chains,
            check_performance_at_end=check_performance_at_end,
            check_performance_every_trial=check_performance_every_trial,
            recruit_mode=recruit_mode,
            target_n_participants=target_n_participants,
            n_participants_completion=n_participants_completion,
            max_nodes_per_chain=n_generations,
            max_trials_per_block=max_trials_per_block,
            fail_trials_on_premature_exit=fail_trials_on_premature_exit,
            fail_trials_on_participant_performance_check=fail_trials_on_participant_performance_check,
            propagate_failure=False,
            n_repeat_trials=n_repeat_trials,
            wait_for_networks=wait_for_networks,
            allow_revisiting_networks_in_across_chains=allow_revisiting_networks_in_across_chains,
            choose_participant_group=choose_participant_group,
            sync_group_type=sync_group_type,
            sync_group_max_wait_time=sync_group_max_wait_time,
            sync_group_max_wait_action=sync_group_max_wait_action,
            sync_group_late_after=sync_group_late_after,
            sync_group_late_action=sync_group_late_action,
            sync_group_also_leave=sync_group_also_leave,
            sync_group_waiting_message=sync_group_waiting_message,
            sync_group_newcomer_max_wait=sync_group_newcomer_max_wait,
        )

    @staticmethod
    def _check_seated_settings(
        id_, node_class, network_structure, sync_group_type, given
    ):
        if sync_group_type is None:
            raise ValueError(
                f"Trial maker {id_!r}: seats=Seats() needs sync_group_type, the "
                "type of group whose members hold the vertices."
            )
        if given:
            raise ValueError(
                f"Trial maker {id_!r}: with seats=Seats(), the seats decide "
                f"{', '.join(given)}; leave them out."
            )
        if isinstance(network_structure, (list, tuple)):
            raise ValueError(
                f"Trial maker {id_!r}: with seats=Seats(), each group is one "
                "population, so pass one network structure, or a function "
                "that returns one for a group, not a list."
            )
        if (
            node_class.content_without_responses
            is GraphChainNode.content_without_responses
        ):
            raise TypeError(
                f"{node_class.__name__} is used with seats=Seats(), so it must "
                "define content_without_responses(experiment): the node's "
                "content when nobody answered this round, because its member "
                "timed out or no member was seated.\n"
                "- If the content is a state that persists, such as an estimate "
                "or opinion, return self.own_content to keep it.\n"
                "- If it is an action taken each round, such as a contribution "
                'or vote, return a "no action" value, such as None or 0.'
            )

    @property
    def n_generations(self):
        """How many generations take responses."""
        return self.max_nodes_per_chain

    @property
    def default_network_class(self):
        return GraphChainNetwork

    @property
    def n_populations(self) -> int:
        """How many independent populations the trial maker runs, or has started so far with :class:`Seats`."""
        if self.seats is not None:
            return GraphChainPopulation.query.filter_by(trial_maker_id=self.id).count()
        return len(self.network_structures)

    @property
    def populations(self) -> list:
        """The trial maker's :class:`GraphChainPopulation` rows, in order."""
        return (
            GraphChainPopulation.query.filter_by(trial_maker_id=self.id)
            .order_by(GraphChainPopulation.number)
            .all()
        )

    def _population(self, population):
        """Return a population's number, given it or its row, defaulting to the only one."""
        if isinstance(population, GraphChainPopulation):
            return population.number
        if population is None:
            if self.n_populations > 1:
                raise ValueError(
                    f"Trial maker {self.id!r} has {self.n_populations} "
                    "populations; say which with population=."
                )
            return 0
        if not 0 <= population < self.n_populations:
            raise ValueError(
                f"Trial maker {self.id!r} has no population {population}; "
                f"populations are numbered 0 to {self.n_populations - 1}."
            )
        return population

    def create_networks_across(self, experiment):
        if self.seats is not None:
            return
        if GraphChainVertex.query.filter_by(trial_maker_id=self.id).count() > 0:
            return
        for population, network_structure in enumerate(self.network_structures):
            self._create_population(experiment, population, network_structure)

    def _create_population(
        self, experiment, number, network_structure, sync_group_id=None
    ):
        """Create a population's row, topology and chains at generation 0."""
        population = GraphChainPopulation(
            trial_maker_id=self.id,
            number=number,
            label=network_structure.get("label"),
            structure=network_structure,
            sync_group_id=sync_group_id,
        )
        db.session.add(population)
        blocks = network_structure.get("blocks", dict())
        groups = network_structure.get("participant_groups", dict())
        self.create_graph_topology(network_structure, blocks, groups, number)
        source_seeds = self.generate_source_seed_bundles(network_structure)
        for vertex_id in network_structure["vertices"]:
            start_node = self.node_class(
                seed=source_seeds[vertex_id],
                degree=0,
                network=None,
                experiment=experiment,
                propagate_failure=self.propagate_failure,
                vertex_id=vertex_id,
                participant=None,
                block=blocks.get(vertex_id, None),
                participant_group=groups.get(vertex_id, None),
                population=number,
            )
            self.create_graph_network(experiment, start_node)
        return population

    def create_graph_network(
        self,
        experiment,
        start_node,
        participant=None,
        id_within_participant=None,
        target_n_nodes=None,
    ):
        network = self.network_class(
            trial_maker_id=self.id,
            start_node=start_node,
            experiment=experiment,
            chain_type=self.chain_type,
            trials_per_node=self.trials_per_node,
            target_n_nodes=(
                self.n_generations if target_n_nodes is None else target_n_nodes
            ),
            participant=participant,
            id_within_participant=id_within_participant,
        )
        db.session.add(network)
        db.session.flush()
        return network

    def create_graph_topology(self, network_structure, blocks, groups, population=0):
        for vertex_id in network_structure["vertices"]:
            db.session.add(
                GraphChainVertex(
                    trial_maker_id=self.id,
                    population=population,
                    vertex_id=vertex_id,
                    block=blocks.get(vertex_id, None),
                    participant_group=groups.get(vertex_id, None),
                    first_generation=0,
                )
            )

        for edge in network_structure["edges"]:
            db.session.add(
                GraphChainEdge(
                    trial_maker_id=self.id,
                    population=population,
                    origin_vertex_id=edge["origin"],
                    target_vertex_id=edge["target"],
                    first_generation=0,
                )
            )

    def get_incoming_vertex_ids(self, target, network_structure):
        edges = network_structure["edges"]
        incoming_vertex_ids = [e["origin"] for e in edges if e["target"] == target]
        return incoming_vertex_ids

    def get_outgoing_vertex_ids(self, source, network_structure):
        edges = network_structure["edges"]
        outgoing_vertex_ids = [e["target"] for e in edges if e["origin"] == source]
        return outgoing_vertex_ids

    def get_network_structure(
        self, generation: int, population: Optional[int] = None
    ) -> dict:
        """
        Return a population's network structure at ``generation``.

        The result has the same form as the ``network_structure`` argument:
        ``"vertices"`` lists the vertices with a node at ``generation``, and
        ``"edges"`` lists the edges used to build those nodes. Inside
        :meth:`plan_generation`, this is the structure before the plan's
        change.

        Parameters
        ----------
        generation :
            The generation (node degree) to describe.

        population :
            The population, as a :class:`GraphChainPopulation` or its
            number, which can be left out when there is only one.

        Returns
        -------
        dict
            With keys ``"vertices"``, ``"edges"``, ``"blocks"`` and
            ``"participant_groups"``.
        """
        population = self._population(population)
        vertices = (
            GraphChainVertex.query.filter(
                GraphChainVertex.trial_maker_id == self.id,
                GraphChainVertex.population == population,
                _vertex_exists_at(generation),
            )
            .order_by(GraphChainVertex.vertex_id)
            .all()
        )
        edges = (
            GraphChainEdge.query.filter(
                GraphChainEdge.trial_maker_id == self.id,
                GraphChainEdge.population == population,
                _edge_applies_at(generation),
            )
            .order_by(GraphChainEdge.origin_vertex_id, GraphChainEdge.target_vertex_id)
            .all()
        )
        return {
            "vertices": [v.vertex_id for v in vertices],
            "edges": [
                {"origin": e.origin_vertex_id, "target": e.target_vertex_id}
                for e in edges
            ],
            "blocks": {v.vertex_id: v.block for v in vertices},
            "participant_groups": {v.vertex_id: v.participant_group for v in vertices},
        }

    def get_nodes(self, generation: int, population: Optional[int] = None) -> dict:
        """
        Return a population's nodes at ``generation``.

        Inside :meth:`plan_generation`, ``get_nodes(generation - 1, population)``
        gives the previous generation's nodes, whose trials hold its answers.

        Parameters
        ----------
        generation :
            The generation (node degree).

        population :
            The population, as a :class:`GraphChainPopulation` or its
            number, which can be left out when there is only one.

        Returns
        -------
        dict
            The non-failed nodes at ``generation``, by vertex ID.
        """
        population = self._population(population)
        nodes = (
            self.node_class.query.join(
                GraphChainNetwork, self.node_class.network_id == GraphChainNetwork.id
            )
            .filter(
                GraphChainNetwork.trial_maker_id == self.id,
                GraphChainNetwork.population == population,
                self.node_class.degree == generation,
                self.node_class.failed.is_(False),
            )
            .all()
        )
        return {node.vertex_id: node for node in nodes}

    def get_outputs(self, generation: int, population: Optional[int] = None) -> dict:
        """
        Return what a population's nodes at ``generation`` produced, by vertex ID.

        Each output is what the next nodes are made from: the node's
        :meth:`~GraphChainNode.summarize_trials`, or, with :class:`Seats`,
        its :meth:`~GraphChainNode.content_without_responses` if nobody
        answered. Inside :meth:`plan_generation`,
        ``get_outputs(generation - 1, population)`` gives the previous
        generation's outputs, so that a change can depend on them. An output
        is computed once and stored, so the nodes made from it get the same
        one.

        It needs the whole generation to have finished, so it works with
        :class:`Seats` (except ``wait_for="neighbours"``) or
        ``wait_for_previous_generation=True``.

        Parameters
        ----------
        generation :
            The generation (node degree).

        population :
            The population, as a :class:`GraphChainPopulation` or its
            number, which can be left out when there is only one.

        Returns
        -------
        dict
            The outputs of the non-failed nodes at ``generation``, by vertex ID.
        """
        if self._waits_for_neighbours or (
            self.seats is None and not self.wait_for_previous_generation
        ):
            raise RuntimeError(
                f"Trial maker {self.id!r}: get_outputs needs the whole "
                "generation to have finished, so pass seats=Seats() (with "
                'the default wait_for="group") or '
                "wait_for_previous_generation=True."
            )
        from ..experiment import get_experiment

        experiment = get_experiment()
        return {
            vertex_id: node.create_seed(experiment, None, seated=self.seats is not None)
            for vertex_id, node in self.get_nodes(generation, population).items()
        }

    def _candidate_query(self, participant, experiment, *, focused=True):
        query = super()._candidate_query(participant, experiment, focused=focused)
        participated = participant.module_state.participated_networks
        if self.stay_in_population and self.n_populations > 1 and participated:
            first = aliased(self.network_class)
            query = query.filter(
                self.network_class.population
                == select(first.population)
                .where(first.id == participated[0])
                .scalar_subquery()
            )
        return query

    def plan_generation(
        self, experiment, population: "GraphChainPopulation", generation: int
    ) -> Optional[dict]:
        """
        Optionally change a population's network structure from ``generation`` onwards.

        Override this method to add or remove vertices and edges during the
        experiment. PsyNet calls it once for each population and each
        generation from 1 to ``n_generations - 1``, before the first node of
        that generation is created in that population, so the change applies
        to every node of the generation. The final nodes at ``n_generations``,
        which take no trials, are built with the last planned structure. By default, PsyNet calls it as soon
        as any of the population's vertices is ready to start the
        generation, when others may still be finishing the previous one; set
        ``wait_for_previous_generation=True`` to call it only once the
        population's whole previous generation has finished. With
        :class:`Seats`, it is called at the start of each round, once the
        whole group has finished the previous one, after the vertices of
        members who left have been removed; with
        ``Seats(wait_for="neighbours")``, it is called when the first of the
        group's vertices is ready to start the generation.

        Changes take effect as follows:

        - A removed vertex takes no trials from ``generation`` onwards. Its
          node at ``generation - 1`` still feeds its neighbours' nodes at
          ``generation``, and its chain ends, like any chain, with a final
          node at ``generation``.
        - An added vertex starts at ``generation``. Its first node is built
          from its own starting content and from its incoming neighbours'
          nodes at ``generation - 1``. It is created once those nodes are
          ready.
          Edges out of an added vertex apply from ``generation + 1``, because
          it has no node at ``generation - 1``.
        - An added or removed edge changes how nodes at ``generation`` and
          later are built.

        Vertex IDs can't be reused after a vertex is removed. Added vertices
        should use blocks that already have vertices, because participants
        choose their block order when they start.

        Parameters
        ----------
        experiment :
            The experiment object.

        population :
            The population, a :class:`GraphChainPopulation`. Its ``label``
            says which condition it belongs to, and :meth:`get_outputs`,
            :meth:`get_nodes` and :meth:`get_network_structure` accept it.

        generation :
            The generation about to start.

        Returns
        -------
        dict or None
            ``None`` to keep the structure, or a dict with any of these keys:
            ``"add_vertices"`` (vertex IDs, or dicts with ``"vertex_id"`` and
            optionally ``"block"``, ``"participant_group"`` and ``"seed"``,
            the vertex's starting content, which defaults to
            ``generate_class_seed(vertex_id)``),
            ``"remove_vertices"`` (vertex IDs), and ``"add_edges"`` and
            ``"remove_edges"`` (dicts with ``"origin"`` and ``"target"``).
            Removing a vertex also removes its edges.

        Examples
        --------
        ::

            def plan_generation(self, experiment, population, generation):
                if generation == 2:
                    return {
                        "remove_vertices": [4],
                        "add_vertices": [10],
                        "add_edges": [{"origin": 1, "target": 10}],
                    }
        """
        return None

    def assign_seats(
        self,
        experiment,
        population,
        generation: int,
        members: list,
        previous: dict,
        vertices: list,
    ) -> dict:
        """
        Choose which vertex each member answers in a round, with :class:`Seats`.

        PsyNet calls this at the start of every round, after the round's
        network structure is fixed, so it sees any vertices that
        :meth:`plan_generation` added or that leavers took with them. By
        default, members keep their vertex, and members without one take the
        vacant vertices in order. A member left out of the result sits out
        the round, and a vertex nobody holds gets its node's
        :meth:`~GraphChainNode.content_without_responses`.

        Parameters
        ----------
        experiment :
            The experiment object.

        population :
            The group's :class:`GraphChainPopulation`.

        generation :
            The generation the round answers.

        members :
            The group's members taking part in the round, ordered by ID.

        previous :
            The previous round's vertices, by participant ID, for the members
            and vertices still there.

        vertices :
            The vertices taking answers in the round, in order.

        Returns
        -------
        dict
            The vertex ID each seated member answers, by participant ID.
            Several members can share a vertex.
        """
        seats = dict(previous)
        taken = set(seats.values())
        vacant = [vertex_id for vertex_id in vertices if vertex_id not in taken]
        for member in members:
            if member.id not in seats and vacant:
                seats[member.id] = vacant.pop(0)
        return seats

    @property
    def plans_generations(self) -> bool:
        """Whether generations wait to be planned before they start."""
        return self.wait_for_previous_generation or is_method_overridden(
            self, GraphChainTrialMaker, "plan_generation"
        )

    def prepare_to_grow(self, experiment):
        """Plan each population's next generation when it is due, then start any added vertices that are ready."""
        if not self.plans_generations or self.seats is not None:
            return
        for population in self.populations:
            generation = self._next_unplanned_generation(population.number)
            if generation is not None and self._generation_is_due(
                population.number, generation
            ):
                self._plan_generation(experiment, population, generation)
        self._start_added_vertices(experiment)

    def _next_unplanned_generation(self, population):
        last = db.session.scalar(
            select(func.max(GraphChainGeneration.generation)).where(
                GraphChainGeneration.trial_maker_id == self.id,
                GraphChainGeneration.population == population,
            )
        )
        generation = 1 if last is None else last + 1
        if generation >= self.n_generations:
            return None
        return generation

    def _ready_head_network_ids(self, population, generation):
        """Select the IDs of a population's networks whose head at ``generation`` has finished its trials."""
        network, node = aliased(self.network_class), aliased(self.node_class)
        return (
            select(network.id)
            .join(node, network.head_id == node.id)
            .where(
                network.trial_maker_id == self.id,
                network.population == population,
                network.failed.is_(False),
                node.degree == generation,
                self.local_head_ready_condition(node),
            )
        )

    def _generation_is_due(self, population, generation):
        """Whether ``generation`` should be planned now in ``population``."""
        ready = self._ready_head_network_ids(population, generation - 1)
        if not self.wait_for_previous_generation:
            return db.session.scalar(select(ready.exists()))
        # Every vertex taking trials at the previous generation must have
        # finished it. A failed network never will, so it does not hold the
        # generation back.
        network = aliased(self.network_class)
        previous = generation - 1
        n_waiting = db.session.scalar(
            select(func.count(GraphChainVertex.id))
            .select_from(GraphChainVertex)
            .outerjoin(
                network,
                _same_vertex(
                    network,
                    GraphChainVertex.trial_maker_id,
                    GraphChainVertex.population,
                    GraphChainVertex.vertex_id,
                ),
            )
            .where(
                GraphChainVertex.trial_maker_id == self.id,
                GraphChainVertex.population == population,
                GraphChainVertex.first_generation <= previous,
                or_(
                    GraphChainVertex.last_generation.is_(None),
                    GraphChainVertex.last_generation > previous,
                ),
                or_(
                    network.id.is_(None),
                    and_(network.failed.is_(False), network.id.not_in(ready)),
                ),
            )
        )
        return n_waiting == 0

    def _plan_generation(self, experiment, population, generation):
        change = self.plan_generation(experiment, population, generation) or {}
        self._apply_network_structure_change(population.number, generation, change)
        db.session.add(
            GraphChainGeneration(
                trial_maker_id=self.id,
                population=population.number,
                generation=generation,
                change=change,
            )
        )
        db.session.flush()
        logger.info(
            "Trial maker %r planned generation %i of population %i (change: %r).",
            self.id,
            generation,
            population.number,
            change,
        )

    def _apply_network_structure_change(self, population, generation, change):
        keys = {"add_vertices", "remove_vertices", "add_edges", "remove_edges"}
        unknown = set(change) - keys
        if unknown:
            raise ValueError(
                f"Unknown keys in the network structure change for generation "
                f"{generation} of trial maker {self.id!r}: {sorted(unknown)}. "
                f"Valid keys are {sorted(keys)}."
            )
        vertices = {
            v.vertex_id: v
            for v in GraphChainVertex.query.filter_by(
                trial_maker_id=self.id, population=population
            )
        }

        def present_vertex(vertex_id):
            vertex = vertices.get(vertex_id)
            if vertex is None or vertex.last_generation is not None:
                raise ValueError(
                    f"Vertex {vertex_id} is not in the network of trial maker "
                    f"{self.id!r} at generation {generation}."
                )
            return vertex

        def open_edges(**filters):
            return GraphChainEdge.query.filter_by(
                trial_maker_id=self.id,
                population=population,
                last_generation=None,
                **filters,
            ).all()

        for spec in change.get("add_vertices", []):
            if not isinstance(spec, dict):
                spec = {"vertex_id": spec}
            vertex_id = spec["vertex_id"]
            if vertex_id in vertices:
                raise ValueError(
                    f"Vertex {vertex_id} already exists in trial maker "
                    f"{self.id!r}; vertex IDs can't be reused."
                )
            vertex = GraphChainVertex(
                trial_maker_id=self.id,
                population=population,
                vertex_id=vertex_id,
                block=spec.get("block"),
                participant_group=spec.get("participant_group"),
                first_generation=generation,
                seed=(
                    spec["seed"]
                    if "seed" in spec
                    else self.node_class.generate_class_seed(vertex_id)
                ),
            )
            db.session.add(vertex)
            vertices[vertex_id] = vertex

        for vertex_id in change.get("remove_vertices", []):
            vertex = present_vertex(vertex_id)
            if vertex.first_generation >= generation:
                raise ValueError(
                    f"Can't remove vertex {vertex_id} at generation {generation}, "
                    f"where it starts."
                )
            vertex.last_generation = generation
            network = self.network_class.query.filter_by(
                trial_maker_id=self.id, population=population, vertex_id=vertex_id
            ).one_or_none()
            if network is not None:
                network.end_at_generation(generation)
            for edge in open_edges(origin_vertex_id=vertex_id) + open_edges(
                target_vertex_id=vertex_id
            ):
                if edge.first_generation > generation:
                    db.session.delete(edge)
                else:
                    edge.last_generation = generation

        for spec in change.get("remove_edges", []):
            edges = open_edges(
                origin_vertex_id=spec["origin"], target_vertex_id=spec["target"]
            )
            if not edges:
                raise ValueError(
                    f"There is no edge from {spec['origin']} to {spec['target']} "
                    f"in trial maker {self.id!r} to remove."
                )
            for edge in edges:
                if edge.first_generation >= generation:
                    db.session.delete(edge)
                else:
                    edge.last_generation = generation - 1

        for spec in change.get("add_edges", []):
            origin = present_vertex(spec["origin"])
            target = present_vertex(spec["target"])
            if origin is target:
                raise ValueError(
                    f"Can't add an edge from vertex {origin.vertex_id} to itself."
                )
            if open_edges(
                origin_vertex_id=origin.vertex_id, target_vertex_id=target.vertex_id
            ):
                raise ValueError(
                    f"There is already an edge from {origin.vertex_id} to "
                    f"{target.vertex_id} in trial maker {self.id!r}."
                )
            db.session.add(
                GraphChainEdge(
                    trial_maker_id=self.id,
                    population=population,
                    origin_vertex_id=origin.vertex_id,
                    target_vertex_id=target.vertex_id,
                    first_generation=max(generation, origin.first_generation + 1),
                )
            )
        db.session.flush()

    def _vertices_without_networks(self):
        network = aliased(self.network_class)
        return GraphChainVertex.query.filter(
            GraphChainVertex.trial_maker_id == self.id,
            GraphChainVertex.first_generation > 0,
            ~select(network.id)
            .where(
                _same_vertex(
                    network,
                    GraphChainVertex.trial_maker_id,
                    GraphChainVertex.population,
                    GraphChainVertex.vertex_id,
                )
            )
            .exists(),
        )

    def _start_added_vertices(self, experiment):
        """Create the networks of added vertices whose incoming neighbours are ready."""
        ready_vertices = (
            self._vertices_without_networks()
            .filter(
                ~self._missing_ready_incoming(
                    GraphChainVertex.population,
                    GraphChainVertex.vertex_id,
                    GraphChainVertex.first_generation,
                )
                .correlate(GraphChainVertex)
                .exists()
            )
            .order_by(GraphChainVertex.population, GraphChainVertex.vertex_id)
            .all()
        )
        for vertex in ready_vertices:
            self._start_vertex(experiment, vertex)

    def _start_vertex(self, experiment, vertex):
        """Create the network of an added vertex, from its incoming neighbours' nodes."""
        generation = vertex.first_generation
        sources = _get_incoming_nodes(
            self.id, vertex.population, vertex.vertex_id, generation
        )
        seed = self._seed_bundle(
            vertex.vertex_id, vertex.seed, sources, experiment, participant=None
        )
        start_node = self.node_class(
            seed=seed,
            degree=generation,
            network=None,
            experiment=experiment,
            propagate_failure=self.propagate_failure,
            vertex_id=vertex.vertex_id,
            participant=None,
            block=vertex.block,
            participant_group=vertex.participant_group,
            population=vertex.population,
        )
        start_node.made_from_failed_trial = any(
            source.output_includes_failed_trial for source in sources
        )
        self.create_graph_network(
            experiment,
            start_node,
            target_n_nodes=(
                self.n_generations
                if vertex.last_generation is None
                else vertex.last_generation
            ),
        )
        logger.info(
            "Trial maker %r started vertex %i of population %i at generation %i.",
            self.id,
            vertex.vertex_id,
            vertex.population,
            generation,
        )

    def _try_to_prepare_trial_group(self, group, participants):
        """With :class:`Seats`, end the group's last round and start its next one."""
        if self.seats is None:
            return super()._try_to_prepare_trial_group(group, participants)
        from ..experiment import get_experiment

        experiment = get_experiment()
        with forbid_commits(f"{type(self).__name__} seated round"):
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
        self._close_group_rounds(group)
        members = sorted(participants, key=lambda p: p.id)
        with forbid_commits(f"{type(self).__name__} seated round"):
            self._start_seated_round(experiment, group, population, members)
        if not self._waits_for_neighbours:
            self._start_group_round(group, members)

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
        db.session.flush()
        return population

    def _start_seated_round(self, experiment, group, population, members):
        """Grow the population past the round just finished, if any, then seat the members for the next one."""
        if population.generation is None:
            population.generation = 0
            previous = {}
        else:
            previous = self._previous_seats(group)
            if population.generation + 1 < self.n_generations:
                members, retired = self._remove_departing_members(group, members)
            else:
                retired = []
            kept = {m.id for m in members} | {m.id for m in retired}
            if self.seats.replace_leavers:
                kept |= set(previous)
            self._end_seated_generation(experiment, population, kept, previous)
            population.generation += 1
        generation = population.generation
        if generation >= self.n_generations:
            for member in members:
                member.current_trial, member.trial_status = None, "exit"
            return

        heads = {
            network.vertex_id: network.head
            for network in self.network_class.query.filter_by(
                trial_maker_id=self.id, population=population.number, failed=False
            )
            if network.head is not None
            and network.head.degree == generation
            and network.target_n_nodes > generation
        }
        member_ids = {m.id for m in members}
        previous = {
            pid: vertex_id
            for pid, vertex_id in previous.items()
            if pid in member_ids and vertex_id in heads
        }
        seats = self.assign_seats(
            experiment, population, generation, members, previous, sorted(heads)
        )
        unknown = {v for v in seats.values() if v not in heads} | (
            set(seats) - member_ids
        )
        if unknown:
            raise ValueError(
                f"{type(self).__name__}.assign_seats returned {seats!r}, which "
                f"names members or vertices not in round {generation}: "
                f"{sorted(unknown)}."
            )
        if self._waits_for_neighbours:
            for vertex in self._population_vertices(population):
                vertex.seat_holder_id = next(
                    (pid for pid, v in seats.items() if v == vertex.vertex_id), None
                )
        for member in members:
            if member.id not in seats:
                if self.trial_class.live_game_class is None:
                    member.current_trial, member.trial_status = None, "wait"
                    continue
                # The round's game waits for the whole group, so a member
                # sitting out would hold it up.
                logger.warning(
                    "Trial maker %r: participant %i has no vertex in round %i of "
                    "a live game, so they leave group %i and move on.",
                    self.id,
                    member.id,
                    generation,
                    group.id,
                )
                group.remove_participant(member, reason="finished")
                member.current_trial, member.trial_status = None, "exit"
                continue
            trial = self._create_trial(
                node=heads[seats[member.id]],
                participant=member,
                experiment=experiment,
                trial_class=self.trial_class,
            )
            _record_sync_group(trial, member, group)
            member.current_trial, member.trial_status = trial, "available"

    def _remove_departing_members(self, group, members):
        """Retire members whose tenure is over and remove those who missed too many rounds.

        Returns the members staying for the next round and those who retired.
        """
        seats = self.seats
        if seats.tenure is None and seats.max_missed_rounds is None:
            return members, []
        trials = self._seated_trials(group, members)
        staying, retired = [], []
        for member in members:
            reason = self._departure_reason(trials.get(member.id, []))
            if reason is None:
                staying.append(member)
                continue
            if reason == "finished":
                retired.append(member)
            group.remove_participant(member, reason=reason)
            member.current_trial, member.trial_status = None, "exit"
        return staying, retired

    def _seated_trials(self, group, members):
        """Return the members' trials in the group, oldest first, by participant ID."""
        trials = {}
        for trial in GraphChainTrial.query.filter(
            GraphChainTrial.trial_maker_id == self.id,
            GraphChainTrial.sync_group_id == group.id,
            GraphChainTrial.participant_id.in_([m.id for m in members]),
        ).order_by(GraphChainTrial.id):
            trials.setdefault(trial.participant_id, []).append(trial)
        return trials

    def _departure_reason(self, trials):
        """Return ``"late"`` or ``"finished"`` if a member with these trials must leave, by ``max_missed_rounds`` or ``tenure``."""
        seats = self.seats
        if seats.max_missed_rounds:
            recent = trials[-seats.max_missed_rounds :]
            if len(recent) == seats.max_missed_rounds and all(
                t.time_limit_reached for t in recent
            ):
                return "late"
        if seats.tenure is not None and len(trials) >= seats.tenure:
            return "finished"
        return None

    def _previous_seats(self, group):
        """Return the vertex each member answered in the group's last round, by participant ID."""
        last_round = (
            SyncGroupRound.query.filter_by(
                sync_group_id=group.id, trial_maker_id=self.id
            )
            .order_by(SyncGroupRound.number.desc())
            .first()
        )
        if last_round is None:
            return {}
        return {
            trial.participant_id: trial.node.vertex_id for trial in last_round.trials
        }

    def _end_seated_generation(self, experiment, population, kept_ids, previous):
        """Fix the next generation's structure, then grow every vertex of the population into it.

        A vertex stays while any member of ``kept_ids`` held it last round.
        """
        generation = population.generation + 1
        if generation < self.n_generations:
            # A vertex leaves with the last of its members.
            leavers = sorted(
                set(previous.values())
                - {v for pid, v in previous.items() if pid in kept_ids}
            )
            self._apply_network_structure_change(
                population.number, generation, {"remove_vertices": leavers}
            )
            change = self.plan_generation(experiment, population, generation) or {}
            self._apply_network_structure_change(population.number, generation, change)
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

    @property
    def _waits_for_neighbours(self):
        return self.seats is not None and self.seats.wait_for == "neighbours"

    def _prepare_trial_in_group(self):
        if not self._waits_for_neighbours:
            return super()._prepare_trial_in_group()
        # Only the group's first round goes through the barrier.
        return conditional(
            lambda participant: self._started_population_id(participant) is not None,
            CodeBlock(self._prepare_trial_with_neighbours),
            super()._prepare_trial_in_group(),
        )

    def _trial_wait_timeout(self):
        if not self._waits_for_neighbours:
            return super()._trial_wait_timeout()
        timeout = dict(max_loop_time=self._neighbour_wait_limit)
        if self.sync_group_max_wait_action == "leave_group":
            timeout.update(fail_on_timeout=False, on_timeout=self._stop_waiting)
        return timeout

    def _neighbour_wait_limit(self, participant):
        """Return how long a member may wait for their neighbours; a newcomer waits for a vacancy instead (see :meth:`_claim_vacant_vertex`)."""
        group = participant.active_sync_groups.get(self.sync_group_type)
        if group is not None and group._is_pending(participant):
            return None
        return self.sync_group_max_wait_time

    def _stop_waiting(self, participant):
        """Remove a member who waited too long for their neighbours, with ``sync_group_max_wait_action="leave_group"``."""
        group = participant.active_sync_groups.get(self.sync_group_type)
        if group is not None:
            group.remove_participant(participant, reason="waited_too_long")
        participant.current_trial, participant.trial_status = None, "exit"

    def _started_population_id(self, participant):
        """Return the ID of the population of the participant's group, once its first round has started."""
        group = participant.active_sync_groups.get(self.sync_group_type)
        if group is None:
            return None
        return db.session.scalar(
            select(GraphChainPopulation.id).where(
                GraphChainPopulation.trial_maker_id == self.id,
                GraphChainPopulation.sync_group_id == group.id,
                GraphChainPopulation.generation.is_not(None),
            )
        )

    def _prepare_trial_with_neighbours(self, experiment, participant):
        """With ``Seats(wait_for="neighbours")``, grow what the group can and give the member their next trial, if it is ready."""
        group = participant.active_sync_groups.get(self.sync_group_type)
        if group is None:
            participant.current_trial, participant.trial_status = None, "exit"
            return
        # The barrier takes the group's row before the population's, so do too.
        group = SyncGroup.query.filter_by(id=group.id).with_for_update().one()
        population = (
            GraphChainPopulation.query.filter_by(
                trial_maker_id=self.id, sync_group_id=group.id
            )
            .with_for_update()
            .one()
        )
        with forbid_commits(f"{type(self).__name__} seated trial"):
            self._remove_late_holders(population, group)
            self._vacate_seats_of_leavers(population, group)
            trial, status = self._next_seated_trial(
                experiment, population, group, participant
            )
        participant.current_trial, participant.trial_status = trial, status

    def _population_vertices(self, population):
        return GraphChainVertex.query.filter_by(
            trial_maker_id=self.id, population=population.number
        ).all()

    def _population_networks(self, population):
        return {
            network.vertex_id: network
            for network in self.network_class.query.filter_by(
                trial_maker_id=self.id, population=population.number, failed=False
            )
        }

    def _held_vertex(self, population, participant):
        return GraphChainVertex.query.filter_by(
            trial_maker_id=self.id,
            population=population.number,
            seat_holder_id=participant.id,
        ).one_or_none()

    def _trial_on(self, node, participant):
        return (
            GraphChainTrial.query.filter_by(
                node_id=node.id, participant_id=participant.id
            )
            .order_by(GraphChainTrial.id.desc())
            .first()
        )

    def _remove_late_holders(self, population, group):
        """Apply ``sync_group_late_action`` to holders whose open trial is older than ``sync_group_late_after``."""
        if self.sync_group_late_after is None:
            return
        networks = self._population_networks(population)
        late = []
        for vertex in self._population_vertices(population):
            network = networks.get(vertex.vertex_id)
            if vertex.seat_holder_id is None or network is None:
                continue
            trial = (
                GraphChainTrial.query.filter_by(
                    node_id=network.head.id, participant_id=vertex.seat_holder_id
                )
                .filter(GraphChainTrial.complete.is_(False))
                .first()
            )
            if (
                trial is not None
                and (timenow() - trial.creation_time).total_seconds()
                > self.sync_group_late_after
            ):
                late.append(trial.participant)
        for participant in _lock_free_participants(late):
            logger.info(
                "Trial maker %r: participant %i is late in group %i.",
                self.id,
                participant.id,
                group.id,
            )
            group.remove_participant(participant, reason="late")
            if self.sync_group_late_action == "fail":
                participant.fail("timeout between barriers")
            else:
                for group_type in self.sync_group_also_leave or []:
                    other = participant.active_sync_groups.get(group_type)
                    if other is not None:
                        other.remove_participant(participant, reason="late")

    def _vacate_seats_of_leavers(self, population, group):
        """Vacate the vertices of holders who left the group or failed."""
        active = {p.id for p in group.active_participants}
        for vertex in self._population_vertices(population):
            if (
                vertex.seat_holder_id is not None
                and vertex.seat_holder_id not in active
            ):
                self._vacate(population, vertex, keep=self.seats.replace_leavers)

    def _vacate(self, population, vertex, keep):
        """Leave ``vertex`` without a holder; unless ``keep``, take it out of the network from its next generation."""
        vertex.seat_holder_id = None
        network = self._population_networks(population).get(vertex.vertex_id)
        if keep or network is None or vertex.last_generation is not None:
            return
        generation = network.head.degree + 1
        if generation >= min(self.n_generations, network.target_n_nodes):
            return
        change = {"remove_vertices": [vertex.vertex_id]}
        self._apply_network_structure_change(population.number, generation, change)
        planned = GraphChainGeneration.query.filter_by(
            trial_maker_id=self.id, population=population.number, generation=generation
        ).one_or_none()
        if planned is not None:
            planned.change = {
                **planned.change,
                "remove_vertices": [
                    vertex.vertex_id,
                    *planned.change.get("remove_vertices", []),
                ],
            }

    def _next_seated_trial(self, experiment, population, group, participant):
        """Return the member's next trial and trial status, after growing every vertex that is ready."""
        vertex = self._held_vertex(population, participant)
        if vertex is not None:
            reason = self._own_departure_reason(population, group, participant, vertex)
            if reason is not None:
                group.remove_participant(participant, reason=reason)
                self._vacate(
                    population,
                    vertex,
                    keep=reason == "finished" or self.seats.replace_leavers,
                )
                self._grow_seated_population(experiment, population)
                return None, "exit"
        else:
            vertex = self._claim_vacant_vertex(
                experiment, population, group, participant
            )
        self._grow_seated_population(experiment, population)
        if vertex is None:
            if (
                self._population_finished(population)
                or group._active_link(participant) is None
            ):
                return None, "exit"
            return None, "wait"
        network = self._population_networks(population).get(vertex.vertex_id)
        head = network.head if network is not None else None
        if head is None or head.degree >= min(
            self.n_generations, network.target_n_nodes
        ):
            vertex.seat_holder_id = None
            return None, "exit"
        trial = self._trial_on(head, participant)
        if trial is None:
            trial = self._create_trial(
                node=head,
                participant=participant,
                experiment=experiment,
                trial_class=self.trial_class,
            )
            _record_sync_group(trial, participant, group)
            return trial, "available"
        if not trial.complete:
            return trial, "available"
        return None, "wait"

    def _own_departure_reason(self, population, group, participant, vertex):
        """Return why the member leaves after finishing their trial, by ``tenure`` or ``max_missed_rounds``, or ``None``."""
        network = self._population_networks(population).get(vertex.vertex_id)
        trial = None if network is None else self._trial_on(network.head, participant)
        if trial is None or not trial.complete:
            return None
        return self._departure_reason(
            self._seated_trials(group, [participant]).get(participant.id, [])
        )

    def _claim_vacant_vertex(self, experiment, population, group, participant):
        """Give a member without a vertex the first vacant one whose current node nobody has read yet.

        A pending newcomer is admitted when they get one, or turned away once
        they have waited ``sync_group_newcomer_max_wait``.
        """
        networks = self._population_networks(population)
        for vertex in sorted(
            self._population_vertices(population), key=lambda v: v.vertex_id
        ):
            network = networks.get(vertex.vertex_id)
            if vertex.seat_holder_id is not None or network is None:
                continue
            head = network.head
            if (
                head.degree < min(self.n_generations, network.target_n_nodes)
                and not head.has_output
            ):
                vertex.seat_holder_id = participant.id
                if group._is_pending(participant):
                    group._admit([participant])
                if not self._is_initialized(participant):
                    self.init_participant(experiment, participant)
                return vertex
        if group._is_pending(participant) and self.sync_group_newcomer_max_wait:
            joined = group._active_link(participant).arrival_time
            if (timenow() - joined).total_seconds() > self.sync_group_newcomer_max_wait:
                group._turn_away(participant)
        return None

    def _population_finished(self, population):
        """Whether no vertex of the population takes any more trials."""
        return (
            all(
                network.head.degree >= min(self.n_generations, network.target_n_nodes)
                for network in self._population_networks(population).values()
            )
            and not self._vertices_without_networks()
            .filter(GraphChainVertex.population == population.number)
            .count()
        )

    def _grow_seated_population(self, experiment, population):
        """Grow every vertex whose node is done and whose sources are done, planning generations as they are first reached.

        A node is done once its holder has finished their trial on it, or at
        once if it has no holder. Vacant vertices can grow several
        generations in one call.
        """
        while True:
            networks = self._population_networks(population)
            vertices = {v.vertex_id: v for v in self._population_vertices(population)}

            def done(vertex_id, generation):
                network = networks.get(vertex_id)
                if network is None or network.head is None:
                    return False
                if network.head.degree != generation:
                    return network.head.degree > generation
                holder = vertices[vertex_id].seat_holder_id
                if holder is None:
                    return True
                trial = (
                    GraphChainTrial.query.filter_by(
                        node_id=network.head.id, participant_id=holder
                    )
                    .order_by(GraphChainTrial.id.desc())
                    .first()
                )
                return trial is not None and (
                    trial.failed or (trial.complete and trial.finalized)
                )

            structures = {}

            def sources_done(vertex_id, generation):
                if generation not in structures:
                    structures[generation] = self.get_network_structure(
                        generation, population
                    )
                return all(
                    origin not in networks or done(origin, generation - 1)
                    for origin in self.get_incoming_vertex_ids(
                        vertex_id, structures[generation]
                    )
                )

            grown = False
            for vertex_id, network in sorted(networks.items()):
                head = network.head
                if head.degree >= min(self.n_generations, network.target_n_nodes):
                    continue
                if not done(vertex_id, head.degree):
                    continue
                if self._plan_generations_up_to(
                    experiment, population, head.degree + 1
                ):
                    # The plan may have changed the structure or removed this vertex.
                    structures.clear()
                    network = self._population_networks(population).get(vertex_id)
                    vertices = {
                        v.vertex_id: v for v in self._population_vertices(population)
                    }
                if network is None or not sources_done(vertex_id, head.degree + 1):
                    continue
                self.grow_network(network, experiment, check_readiness=False)
                db.session.flush()
                grown = True
            for vertex in self._vertices_without_networks().filter(
                GraphChainVertex.population == population.number
            ):
                if sources_done(vertex.vertex_id, vertex.first_generation):
                    self._start_vertex(experiment, vertex)
                    db.session.flush()
                    grown = True
            if not grown:
                break
        heads = [
            min(network.head.degree, self.n_generations)
            for network in self._population_networks(population).values()
        ]
        population.generation = min(heads, default=self.n_generations)

    def _plan_generations_up_to(self, experiment, population, generation):
        """Plan the population's generations up to ``generation``, recording the vertices already removed from each.

        Returns whether it planned any.
        """
        planned = False
        while True:
            next_generation = self._next_unplanned_generation(population.number)
            if next_generation is None or next_generation > generation:
                return planned
            planned = True
            removed = [
                v.vertex_id
                for v in self._population_vertices(population)
                if v.last_generation == next_generation
            ]
            change = self.plan_generation(experiment, population, next_generation) or {}
            self._apply_network_structure_change(
                population.number, next_generation, change
            )
            if removed:
                change = {
                    **change,
                    "remove_vertices": removed
                    + list(change.get("remove_vertices", [])),
                }
            db.session.add(
                GraphChainGeneration(
                    trial_maker_id=self.id,
                    population=population.number,
                    generation=next_generation,
                    change=change,
                )
            )
            db.session.flush()

    def _n_answers_still_required(self):
        n_answers = super()._n_answers_still_required()
        for vertex in self._vertices_without_networks():
            last = (
                self.n_generations
                if vertex.last_generation is None
                else vertex.last_generation
            )
            n_answers += max(0, last - vertex.first_generation) * self.trials_per_node
        return n_answers

    def get_candidate_network_ids_after_finalized_node(self, finalized_node):
        """
        Return graph networks that can be newly unlocked by a finalized node.

        A graph node at vertex ``u`` and degree ``d`` can only affect target
        networks ``v`` with an edge ``u -> v`` whose current head is also at
        degree ``d``. The full readiness predicate is applied by the caller.
        """
        network = finalized_node.network
        if network is None:
            return []

        rows = db.session.execute(
            select(self.network_class.id)
            .select_from(GraphChainEdge)
            .join(
                self.network_class,
                _same_vertex(
                    self.network_class,
                    GraphChainEdge.trial_maker_id,
                    GraphChainEdge.population,
                    GraphChainEdge.target_vertex_id,
                ),
            )
            .join(self.node_class, self.network_class.head_id == self.node_class.id)
            .where(
                GraphChainEdge.trial_maker_id == self.id,
                GraphChainEdge.population == network.population,
                GraphChainEdge.origin_vertex_id == network.vertex_id,
                self.node_class.degree == finalized_node.degree,
            )
        ).all()
        return [row[0] for row in rows]

    def grow_network(self, network, experiment, check_readiness=True):
        # We set participant = None because of Dallinger's constraint of not allowing participants
        # to create nodes after they have finished working.
        participant = None
        head = network.head
        if not check_readiness or self.network_is_ready_to_grow(network):
            seed_bundle = self.create_seed_bundle(head, experiment, participant)
            sources = [head, *head.get_incoming_nodes()]
            node = self.node_class(
                seed_bundle,
                head.degree + 1,
                network,
                experiment,
                self.propagate_failure,
                network.vertex_id,
                participant=participant,
                block=network.block,
                participant_group=network.participant_group,
                population=network.population,
            )
            node.made_from_failed_trial = any(
                source.output_includes_failed_trial for source in sources
            )
            db.session.add(node)
            network.add_node(node)
            node.check_on_deploy()
            return True
        return False

    def create_seed_bundle(self, head, experiment, participant):
        return self._seed_bundle(
            head.network.vertex_id,
            head.create_seed(experiment, participant, seated=self.seats is not None),
            head.get_incoming_nodes(),
            experiment,
            participant,
        )

    def _seed_bundle(
        self, vertex_id, center_content, incoming_nodes, experiment, participant
    ):
        return [
            {
                "vertex_id": vertex_id,
                "content": center_content,
                "is_center": True,
            }
        ] + [
            {
                "vertex_id": p.network.vertex_id,
                "node_id": p.id,
                "content": p.create_seed(
                    experiment, participant, seated=self.seats is not None
                ),
                "is_center": False,
            }
            for p in incoming_nodes
        ]

    def _missing_ready_incoming(self, population, target_vertex_id, generation):
        """
        Select edges into the target at ``generation`` whose origin is not ready.

        The origin is ready when its node at ``generation - 1`` has finished
        its trials, or already has an output, which a later failed trial
        doesn't take away. A failed origin never will, so its edge is ignored, as
        :meth:`_generation_is_due` ignores it. Callers correlate the select
        and test that it is empty.
        """
        incoming_network = aliased(self.network_class)
        incoming_head = aliased(self.node_class)
        return (
            select(GraphChainEdge.id)
            .outerjoin(
                incoming_network,
                _same_vertex(
                    incoming_network,
                    GraphChainEdge.trial_maker_id,
                    GraphChainEdge.population,
                    GraphChainEdge.origin_vertex_id,
                ),
            )
            .outerjoin(
                incoming_head,
                and_(
                    incoming_head.network_id == incoming_network.id,
                    incoming_head.degree == generation - 1,
                    incoming_head.failed.is_(False),
                    # Once read, an output stays, even if its trials fail.
                    or_(
                        incoming_head.has_output.is_(True),
                        self.local_head_ready_condition(incoming_head),
                    ),
                ),
            )
            .where(
                GraphChainEdge.trial_maker_id == self.id,
                GraphChainEdge.population == population,
                GraphChainEdge.target_vertex_id == target_vertex_id,
                _edge_applies_at(generation),
                incoming_head.id.is_(None),
                or_(
                    incoming_network.id.is_(None),
                    incoming_network.failed.is_(False),
                ),
            )
        )

    def network_ready_to_grow_condition(self, network_cls=None, node_cls=None):
        if network_cls is None:
            network_cls = self.network_class
        if node_cls is None:
            node_cls = self.node_class

        generation = node_cls.degree + 1
        conditions = [
            super().network_ready_to_grow_condition(network_cls, node_cls),
            ~self._missing_ready_incoming(
                network_cls.population, network_cls.vertex_id, generation
            )
            .correlate(network_cls, node_cls)
            .exists(),
        ]
        if self.seats is not None:
            # Seated populations grow only when their group finishes a round.
            conditions.append(false())
        elif self.plans_generations:
            # The final generation takes no trials, so it isn't planned.
            conditions.append(
                or_(
                    generation >= self.n_generations,
                    select(GraphChainGeneration.id)
                    .where(
                        GraphChainGeneration.trial_maker_id
                        == network_cls.trial_maker_id,
                        GraphChainGeneration.population == network_cls.population,
                        GraphChainGeneration.generation == generation,
                    )
                    .correlate(network_cls, node_cls)
                    .exists(),
                )
            )
        return and_(*conditions)

    def network_is_ready_to_grow(self, network):
        db.session.flush()
        return (
            db.session.execute(
                self.ready_to_grow_network_id_select([network.id])
            ).first()
            is not None
        )

    def generate_source_seed_bundles(self, network_structure):
        """Return each vertex's starting definition in ``network_structure``, by vertex ID."""
        contents = {
            v: self.node_class.generate_class_seed(v)
            for v in network_structure["vertices"]
        }
        return {
            v: [{"vertex_id": v, "content": contents[v], "is_center": True}]
            + [
                {"vertex_id": u, "content": contents[u], "is_center": False}
                for u in self.get_incoming_vertex_ids(v, network_structure)
            ]
            for v in network_structure["vertices"]
        }
