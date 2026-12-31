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
a response generation is created before it is planned. The growth poller
(:meth:`GraphChainTrialMaker.prepare_to_grow`) plans ordinary populations;
held populations plan at the end of each round. Both store each output once
under the node lock and score finished generations before planning the next.
"""

import traceback
from collections import Counter
from functools import partial
from typing import Callable, Literal, Optional, Sequence, Type, Union

from dallinger import db
from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    and_,
    func,
    inspect,
    or_,
    select,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import aliased

from ..data import SQLBase, SQLMixin, register_table
from ..db import _call_after_commit, forbid_commits, is_transient_transaction_error
from ..field import PythonObject
from ..sync import LateAction
from ..utils import (
    NoArgumentProvided,
    get_logger,
    is_method_overridden,
    warn_from_caller,
)
from .chain import ChainNetwork, ChainNode, ChainTrial, ChainTrialMaker, _trial_status
from .main import Trial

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

    With :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`, each sync group is one population, created
    when the group first reaches the trial maker. ``sync_group_id`` records the group,
    and ``generation`` is the generation its members are answering.
    ``n_generations_scored`` counts the generations that
    :meth:`~psynet.trial.graph.GraphChainTrialMaker.score_generation` has scored.
    """

    __tablename__ = "graph_chain_population"

    id = Column(Integer, primary_key=True, autoincrement=True)
    trial_maker_id = Column(String, index=True)
    number = Column(Integer)
    label = Column(String)
    structure = Column(PythonObject)
    sync_group_id = Column(Integer, ForeignKey("sync_group.id"), index=True)
    generation = Column(Integer)
    n_generations_scored = Column(Integer, default=0, nullable=False)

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
    the population's network structure that the plan made, or ``{}`` if it
    made none.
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


def undirected_edges(pairs) -> list:
    """
    Return edges in both directions between each pair of vertices, without duplicates.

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
    directed = dict.fromkeys(
        (origin, target) for a, b in pairs for origin, target in [(a, b), (b, a)]
    )
    return [{"origin": origin, "target": target} for origin, target in directed]


def undirected_pairs(edges) -> set:
    """
    Return the pairs of vertices that edges join, ignoring direction.

    The inverse of :func:`undirected_edges`.

    Parameters
    ----------
    edges :
        Edges such as ``network_structure["edges"]``.

    Returns
    -------
    set
        Pairs of vertex IDs as sorted tuples, such as ``{(0, 1), (1, 2)}``.
    """
    return {tuple(sorted((edge["origin"], edge["target"]))) for edge in edges}


def ring(n: int, label: Optional[str] = None) -> dict:
    """
    Return a network structure of ``n`` vertices in a ring, each linked both ways to its two neighbours.

    Parameters
    ----------
    n :
        The number of vertices, numbered from 0.

    label :
        The population's condition label, if any.

    Returns
    -------
    dict
        A ``network_structure`` for :class:`GraphChainTrialMaker`.
    """
    pairs = [(v, (v + 1) % n) for v in range(n)] if n > 1 else []
    return _structure(range(n), pairs, label)


def complete(n: int, label: Optional[str] = None) -> dict:
    """
    Return a network structure of ``n`` vertices, each linked both ways to every other.

    Parameters
    ----------
    n :
        The number of vertices, numbered from 0.

    label :
        The population's condition label, if any.

    Returns
    -------
    dict
        A ``network_structure`` for :class:`GraphChainTrialMaker`.
    """
    return _structure(
        range(n), [(a, b) for a in range(n) for b in range(a + 1, n)], label
    )


def lattice(
    rows: int, cols: int, label: Optional[str] = None, wrap: bool = False
) -> dict:
    """
    Return a network structure of a grid, each vertex linked both ways to the vertices beside, above and below it.

    Parameters
    ----------
    rows, cols :
        The grid's size. Vertices are numbered row by row from 0, so the
        vertex in row ``r`` and column ``c`` is ``r * cols + c``.

    label :
        The population's condition label, if any.

    wrap :
        If ``True``, each edge of the grid joins the opposite edge, so that
        every vertex has four neighbours. Needs at least three rows and three
        columns.

    Returns
    -------
    dict
        A ``network_structure`` for :class:`GraphChainTrialMaker`. Add
        ``"blocks"`` or ``"participant_groups"`` to it as needed.
    """
    if wrap and min(rows, cols) < 3:
        raise ValueError("A lattice that wraps needs at least 3 rows and 3 columns.")
    pairs = []
    for r in range(rows):
        for c in range(cols):
            v = r * cols + c
            if wrap or c + 1 < cols:
                pairs.append((v, r * cols + (c + 1) % cols))
            if wrap or r + 1 < rows:
                pairs.append((v, (r + 1) % rows * cols + c))
    return _structure(range(rows * cols), pairs, label)


def _check_structure(trial_maker_id, structure):
    """Raise ``ValueError`` if a ``network_structure`` contradicts itself."""

    def refuse(problem):
        raise ValueError(f"Trial maker {trial_maker_id!r}: {problem}")

    vertices = Counter(structure["vertices"])
    repeated = sorted(v for v, n in vertices.items() if n > 1)
    if repeated:
        refuse(f"the network structure repeats the vertices {repeated}.")
    pairs = Counter((e["origin"], e["target"]) for e in structure["edges"])
    for origin, target in pairs:
        if origin == target:
            refuse(f"can't add an edge from vertex {origin} to itself.")
        for vertex_id in (origin, target):
            if vertex_id not in vertices:
                refuse(
                    f"the edge from {origin!r} to {target!r} uses vertex "
                    f"{vertex_id!r}, which isn't in the network structure."
                )
    repeated = sorted(pair for pair, n in pairs.items() if n > 1)
    if repeated:
        refuse(f"the network structure repeats the edges {repeated}.")
    for key in ("blocks", "participant_groups"):
        unknown = [v for v in structure.get(key) or {} if v not in vertices]
        if unknown:
            refuse(
                f"{key!r} names vertices {unknown}, which aren't in the "
                "network structure."
            )


def _structure(vertices, pairs, label):
    structure = {"vertices": list(vertices), "edges": undirected_edges(pairs)}
    if label is not None:
        structure["label"] = label
    return structure


class _SeedBundleMixin:
    """Read a graph chain definition, which lists the vertex's own content first and then its incoming vertices'."""

    @property
    def own_content(self):
        """The content of this vertex's own previous node (or its starting content)."""
        (item,) = [item for item in self.definition if item["is_center"]]
        return item["content"]

    @property
    def contents(self) -> dict:
        """The vertex's own previous content and its incoming vertices', by vertex ID, its own first."""
        center = next(item for item in self.definition if item["is_center"])
        return {center["vertex_id"]: center["content"], **self.incoming_contents}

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


def _vertex_takes_trials_at(generation):
    """SQL condition for vertices whose node at ``generation`` takes trials.

    A vertex removed at ``generation`` still has a node there, its final
    node, which takes none.
    """
    return and_(
        GraphChainVertex.first_generation <= generation,
        or_(
            GraphChainVertex.last_generation.is_(None),
            GraphChainVertex.last_generation > generation,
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
            GraphChainNetwork.failed.is_(False),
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

    @property
    def failure_cascade(self):
        """Fail nothing else: a graph chain never remakes a node because a trial failed."""
        return []

    def fail(self, reason=None):
        """
        Fail the trial.

        Before its node's output is computed, a failed trial just doesn't
        count. Ordinary nodes wait for enough valid responses; held vertices
        use their fallback at round end if no usable answer remains. Afterwards nothing
        is remade: the node is marked ``output_includes_failed_trial``, and
        the nodes made directly from it, down its chain and along its links,
        are marked ``made_from_failed_trial``.
        """
        if inspect(self).persistent:
            # Another request may have finalized the trial since it was loaded.
            db.session.flush()
            db.session.refresh(self, ["failed", "finalized"], with_for_update=True)
        if not self.failed and self.finalized and not self.is_repeat_trial:
            # The node's lock orders this with computing its output, so the
            # output either leaves this trial out or gets marked.
            self.node._lock()
        contributed = (
            not self.failed
            and self.finalized
            and not self.is_repeat_trial
            and self.node.has_output
            # Such an output came from content_without_responses, not trials.
            and not self.node.output_without_responses
        )
        super().fail(reason)
        if contributed:
            self.node.mark_output_includes_failed_trial()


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
            # Graph chains mark the nodes made from a failed trial instead.
            propagate_failure=False,
            participant=participant,
            participant_group=participant_group,
            block=block,
        )

    @hybrid_property
    def generation(self) -> int:
        """The node's generation: its position along the chain, the same as ``degree``."""
        return self.degree

    @staticmethod
    def generate_class_seed(vertex=None):
        """Return the starting content of ``vertex``, the vertex ID; node classes must override it."""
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
    score = Column(PythonObject)

    @property
    def failure_cascade(self):
        """Fail only this node's trials, not the nodes made from it."""
        return [lambda: self.alive_trials]

    def fail(self, reason=None):
        """
        Fail the node.

        Once its output has been computed, other nodes may already be made
        from it, and nothing will remake it, so the vertex's chain fails too:
        the vertices it feeds then go on without it, as with any failed chain.
        A held chain can't replay an earlier round, so it always fails too.
        """
        super().fail(reason)
        if self.network.failed:
            return
        # A neighbour may have consumed this node since we loaded it.
        # Refresh even if no live trial remained to take the lock for us.
        self._lock()
        if (
            self.has_output
            or db.session.scalar(
                select(GraphChainPopulation.sync_group_id).where(
                    GraphChainPopulation.trial_maker_id == self.trial_maker_id,
                    GraphChainPopulation.number == self.population,
                )
            )
            is not None
        ):
            self.network.fail(
                reason=f"Node {self.id} cannot be replayed (reason: {reason})"
            )

    def _lock(self):
        """Lock this node's row and reload it."""
        # Refreshing would discard the node's unflushed changes.
        db.session.flush()
        db.session.refresh(self, with_for_update=True)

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

    def create_seed(self, experiment, participant):
        """
        Return what this node produced, summarizing its trials only once.

        The next node of this chain and the next nodes of the chains it is
        linked to all read this, so it is computed once, when the node finishes
        its trials, and stored, and they all get the same output even when
        :meth:`summarize_trials` is random or expensive. Trials that fail
        afterwards don't change it. Raises ``RuntimeError`` if the node
        isn't ready yet. With
        :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`, trials
        that timed out or were answered after removal don't count.
        A node with no usable trials gets
        :meth:`content_without_responses` instead.
        """
        return self.trial_maker._node_output(self, experiment, participant)

    def _compute_output(self, experiment, participant, *, with_holders=False):
        """Summarize a locked, finished node or supply the vacant round's content."""
        if not self.has_output:
            self._reload_trials()
            trials = self.completed_and_processed_trials
            if with_holders:
                trials = [
                    t for t in trials if _trial_status(t, held=True) == "complete"
                ]
                if not trials:
                    self.output = self.content_without_responses(experiment)
                    self.output_without_responses = True
            if not self.output_without_responses:
                self._note_reduced_groups(trials)
                self.output = self.summarize_trials(trials, experiment, participant)
            self.has_output = True
            db.session.flush()
        return self.output

    def content_without_responses(self, experiment):
        """
        Return the output when a held vertex has no usable answer.

        A node has no usable response when its holder left before answering,
        the trial failed or timed out, or nobody held the vertex. Node
        classes used with :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker` must override this method, because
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

    def dashboard_summary(self) -> str:
        """Return a short description of this node's content for the graph chain dashboard.

        This runs for the last node of every chain at each refresh, and once for
        earlier ones, whose descriptions are kept. Don't query the database
        here: it would be slow, and a failed query would break the page.
        """
        return repr(self.own_content)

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

    propagate_failure
        Deprecated and ignored. A trial that fails before its node's output
        is computed doesn't count. Ordinary nodes wait for enough valid
        responses; held vertices use their fallback at round end.
        One that fails afterwards changes nothing but marks: its node gets
        ``output_includes_failed_trial``, and the nodes made directly from it,
        down its chain and along its links, get ``made_from_failed_trial``.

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
        :meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation` and
        :meth:`get_outputs` see the whole previous generation. If ``False``,
        each vertex grows as soon as its incoming neighbours are ready, and
        ``plan_generation`` runs as soon as the first vertex is ready, so its
        changes must not depend on the previous generation's responses, as
        with a fixed schedule. Defaults to ``True`` when ``plan_generation``
        or ``score_generation`` is overridden, and ``False`` otherwise;
        ``score_generation`` requires ``True``.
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
        trials_per_node: Optional[int] = None,
        groups_per_node: Optional[int] = None,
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
        wait_for_previous_generation: Optional[bool] = None,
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
    ):
        if node_class.create_seed is not GraphChainNode.create_seed:
            raise TypeError(
                f"{node_class.__name__} overrides create_seed. Override "
                "summarize_trials(trials, experiment, participant) instead so "
                "all neighbours receive the same stored output."
            )
        if chain_type == "within":
            raise ValueError(
                f"Trial maker {id_!r}: graph chains run across participants, so "
                'chain_type must be "across".'
            )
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
        if n_generations < 1:
            raise ValueError(f"Trial maker {id_!r}: n_generations must be at least 1.")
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
        }
        missing = [k for k, v in per_participant.items() if v is NoArgumentProvided]
        if missing:
            raise TypeError(f"Trial maker {id_!r} needs {', '.join(missing)}.")
        if wait_for_previous_generation is None:
            wait_for_previous_generation = self.scores_generations or (
                is_method_overridden(self, GraphChainTrialMaker, "plan_generation")
            )
        if self.scores_generations and not wait_for_previous_generation:
            raise ValueError(
                f"Trial maker {id_!r} overrides score_generation, which needs "
                "wait_for_previous_generation=True so that each generation is "
                "scored before the next one starts."
            )
        self.network_structure = network_structure
        self.network_structures = self._starting_structures(id_, network_structure)
        chains_per_experiment = sum(
            len(structure["vertices"]) for structure in self.network_structures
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
            groups_per_node=groups_per_node,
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
    def _starting_structures(id_, network_structure):
        """Return the structures of the populations created when the experiment launches."""
        if callable(network_structure):
            raise ValueError(
                f"Trial maker {id_!r}: only HeldGraphChainTrialMaker takes a "
                "function as network_structure."
            )
        if not isinstance(network_structure, (list, tuple)):
            network_structure = [network_structure]
        if not network_structure:
            raise ValueError(
                f"Trial maker {id_!r}: network_structure is an empty list, so "
                "there are no populations to run."
            )
        for structure in network_structure:
            _check_structure(id_, structure)
        return list(network_structure)

    @property
    def n_generations(self):
        """How many generations take responses."""
        return self.max_nodes_per_chain

    @property
    def default_network_class(self):
        return GraphChainNetwork

    dashboard_page_title = "Graph"

    def dashboard_page(self):
        """Show the network at each generation, and why vertices are waiting."""
        return self.render_dashboard_template("dashboard_graph_chain.html")

    def dashboard_data(self):
        """Return the topology and node states that the dashboard page draws."""
        from ..dashboard.graph_chain import graph_chain_dashboard_data

        return graph_chain_dashboard_data(self)

    @property
    def n_populations(self) -> int:
        """How many independent populations the trial maker runs."""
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
            trials_per_node=self.answers_per_node,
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
        _check_structure(self.id, network_structure)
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

    def get_network_structure(
        self, generation: int, population: Optional[int] = None
    ) -> dict:
        """
        Return a population's network structure at ``generation``.

        The result has the same form as the ``network_structure`` argument:
        ``"vertices"`` lists the vertices with a node at ``generation``, and
        ``"edges"`` lists the edges used to build those nodes. This includes
        a vertex removed at ``generation``, whose final node is there; its
        last answers still reach its neighbours. Inside
        :meth:`plan_generation`, ``get_network_structure(generation,
        population)`` is the structure before the plan's change, so its
        vertices are the ones that the plan can remove.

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
            The non-failed nodes at ``generation``, by vertex ID. A vertex
            removed at ``generation`` is left out: its node there is the final
            node that ends its chain, not part of that generation.
        """
        population = self._population(population)
        nodes = (
            self.node_class.query.join(
                GraphChainNetwork, self.node_class.network_id == GraphChainNetwork.id
            )
            .join(
                GraphChainVertex,
                _same_vertex(
                    GraphChainNetwork,
                    GraphChainVertex.trial_maker_id,
                    GraphChainVertex.population,
                    GraphChainVertex.vertex_id,
                ),
            )
            .filter(
                GraphChainNetwork.trial_maker_id == self.id,
                GraphChainNetwork.population == population,
                GraphChainNetwork.failed.is_(False),
                self.node_class.degree == generation,
                self.node_class.failed.is_(False),
                _vertex_takes_trials_at(generation),
            )
            .all()
        )
        return {node.vertex_id: node for node in nodes}

    def get_outputs(self, generation: int, population: Optional[int] = None) -> dict:
        """
        Return what a population's nodes at ``generation`` produced, by vertex ID.

        Each output is what the next nodes are made from: the node's
        :meth:`~GraphChainNode.summarize_trials`, or, with
        :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`, its
        :meth:`~GraphChainNode.content_without_responses` if nobody
        answered. Inside :meth:`plan_generation`,
        ``get_outputs(generation - 1, population)`` gives the previous
        generation's outputs, so that a change can depend on them. An output
        is stored once, when its node finishes, so the nodes made from it
        get the same one.

        It needs the whole generation to have finished, so it needs
        ``wait_for_previous_generation``, which is on by default when
        :meth:`plan_generation` is overridden.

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

        Raises
        ------
        RuntimeError
            If a vertex of ``generation`` hasn't finished its trials yet.
        """
        if not self.wait_for_previous_generation:
            raise RuntimeError(
                f"Trial maker {self.id!r}: get_outputs needs the whole "
                "generation to have finished, so it doesn't work with "
                "wait_for_previous_generation=False."
            )
        from ..experiment import get_experiment

        if generation >= self.n_generations:
            raise ValueError(
                f"Trial maker {self.id!r}: only generations 0 to "
                f"{self.n_generations - 1} have outputs. The final nodes, at "
                f"generation {self.n_generations}, take no trials; read their "
                "own_content instead."
            )

        experiment = get_experiment()
        nodes = self.get_nodes(generation, population)
        self._store_outputs(nodes.values(), experiment)
        unfinished = self._unfinished_vertices(generation, population, nodes)
        if unfinished:
            raise RuntimeError(
                f"Trial maker {self.id!r}: get_outputs needs generation "
                f"{generation} to have finished, but vertices {unfinished} "
                "haven't finished it yet."
            )
        return {vertex_id: node.output for vertex_id, node in nodes.items()}

    def _outputs(self, nodes, experiment):
        """Return the outputs of ``nodes``, a dict of finished nodes by vertex ID."""
        if not self._store_outputs(nodes.values(), experiment):
            raise RuntimeError(
                f"Trial maker {self.id!r}: some of the nodes {sorted(nodes)} "
                "haven't finished their trials."
            )
        return {vertex_id: node.output for vertex_id, node in nodes.items()}

    def _unfinished_vertices(self, generation, population, nodes):
        """Return the vertices of ``generation`` without a node that has an output."""
        node_cls = self.node_class
        finished = set(
            db.session.scalars(
                select(node_cls.id).where(
                    node_cls.id.in_([node.id for node in nodes.values()]),
                    node_cls.has_output.is_(True),
                )
            )
        )
        network = aliased(self.network_class)
        vertices = db.session.scalars(
            self._live_vertices(self._population(population), generation, network)
        )
        return sorted(
            v for v in vertices if v not in nodes or nodes[v].id not in finished
        )

    def _candidate_query(self, participant, experiment, *, focused=True):
        query = super()._candidate_query(participant, experiment, focused=focused)
        if self.stay_in_population and self.n_populations > 1:
            # Incompatible histories leave no eligible population for this team.
            for population in self._prior_populations(participant):
                query = query.filter(self.network_class.population == population)
        return query

    def _prior_populations(self, participant):
        """Return populations already visited by this group or any current member."""
        # From the database, not the module state, so that it holds across
        # runs of the trial maker and for a group's new leader.
        group = self._active_sync_group(participant)
        if group is None:
            takers = Trial.participant_id == participant.id
        else:
            takers = or_(
                Trial.sync_group_id == group.id,
                Trial.participant_id.in_([p.id for p in group.active_participants]),
            )
        return db.session.scalars(
            select(self.network_class.population)
            .join(Trial, Trial.network_id == self.network_class.id)
            .where(self.network_class.trial_maker_id == self.id, takers)
            .distinct()
            .limit(2)
        )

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
        which take no trials, are built with the last planned structure. By
        default, PsyNet calls it once the population's whole previous
        generation has finished. With ``wait_for_previous_generation=False``,
        it calls it as soon as any of the population's vertices is ready to
        start the generation, when others may still be finishing the previous
        one. If it raises, the error is recorded and the researcher notified
        once, and PsyNet tries again on every poll, while the population's
        next generation waits.

        With :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`, it is called at the start of
        each round after the first, once the whole group has finished the previous one,
        while the group is being released for the round. There an error, or
        a change that can't be applied, is recorded and notified the same
        way, but ends the population: its group's members are failed and the
        group closes. It sees the vertices of
        members who have just left, which are removed after its change is
        applied.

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

    def score_generation(
        self, experiment, population: "GraphChainPopulation", generation: int, outputs
    ) -> Optional[dict]:
        """
        Optionally score each vertex of a finished generation.

        Override this method to compute something from a whole generation once,
        such as each player's payoff in a network game, instead of
        recomputing it wherever it is needed. PsyNet calls it once for each
        population and each generation from 0 to ``n_generations - 1``, as
        soon as the generation has finished and before the next generation
        is planned, and stores each vertex's score as its node's ``score``.
        :meth:`plan_generation` can then read the previous generation's
        scores, and a trial can read its node's ``parent.score``. Overriding
        it turns on ``wait_for_previous_generation`` by default, so that the
        scores are stored before the next generation starts, and passing
        ``wait_for_previous_generation=False`` raises an error.

        If it raises, the error appears on the dashboard's errors page, and
        PsyNet retries without planning the population's next generation. With
        :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`, it runs
        when the group finishes the round, and an error fails the group.

        Parameters
        ----------
        experiment :
            The experiment.

        population :
            The population whose generation finished.

        generation :
            The generation that finished.

        outputs :
            What each node of the generation produced, by vertex ID, as
            :meth:`get_outputs` returns it.

        Returns
        -------
        dict or None
            Scores by vertex ID, for some or all of the generation's
            vertices; a vertex left out keeps ``score = None``.

        Examples
        --------
        ::

            def score_generation(self, experiment, population, generation, outputs):
                # A vertex removed at this generation still has edges here,
                # but no output.
                edges = self.get_network_structure(generation, population)["edges"]
                return {
                    v: sum(
                        outputs[e["origin"]]
                        for e in edges
                        if e["target"] == v and e["origin"] in outputs
                    )
                    for v in outputs
                }
        """
        return None

    @property
    def scores_generations(self) -> bool:
        """Whether :meth:`score_generation` is overridden."""
        return is_method_overridden(self, GraphChainTrialMaker, "score_generation")

    def _score_generation(self, experiment, population, generation):
        """Score a finished generation and store each vertex's score on its node."""
        nodes = self.get_nodes(generation, population)
        outputs = self._outputs(nodes, experiment)
        scores = self.score_generation(experiment, population, generation, outputs)
        scores = scores or {}
        unknown = sorted(set(scores) - set(nodes))
        if unknown:
            raise ValueError(
                f"Trial maker {self.id!r}: score_generation returned scores for "
                f"vertices {unknown}, which have no node at generation {generation}."
            )
        for vertex_id, score in scores.items():
            nodes[vertex_id].score = score
        population.n_generations_scored = generation + 1

    def _score_finished_generations(self, experiment, population):
        """Score each of the population's generations that has finished since the last call, in order."""
        while population.n_generations_scored < self.n_generations:
            generation = population.n_generations_scored
            nodes = self.get_nodes(generation, population)
            # A population whose chains have all failed or been removed has
            # nothing more to score.
            if not nodes or self._unfinished_vertices(generation, population, nodes):
                return
            self._score_generation(experiment, population, generation)

    @property
    def plans_generations(self) -> bool:
        """Whether generations wait to be planned before they start."""
        return self.wait_for_previous_generation or is_method_overridden(
            self, GraphChainTrialMaker, "plan_generation"
        )

    def prepare_to_grow(self, experiment):
        """Store finished nodes' outputs, score finished generations and plan each population's next generation when it is due, then start any added vertices that are ready."""
        self._store_finished_outputs()
        if not (self.plans_generations or self.scores_generations):
            return
        locked = []
        for population in self.populations:
            # Another process growing this population, such as the growth
            # poller during a manual grow, would plan the same generation or
            # start the same vertex. Reload the row, which it may have changed.
            population = db.session.scalars(
                select(GraphChainPopulation)
                .where(GraphChainPopulation.id == population.id)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            ).first()
            if population is None:
                continue
            locked.append(population.number)
            if self.scores_generations and not self._try_growth_step(
                f"{type(self).__name__}.score_generation",
                lambda: self._score_finished_generations(experiment, population),
                f"Trial maker {self.id!r} could not score generation "
                f"{population.n_generations_scored} of population "
                f"{population.number} ({population.label!r}); retrying on the "
                "next poll.",
            ):
                continue
            if not self.plans_generations:
                continue
            generation = self._next_unplanned_generation(population.number)
            if generation is None or not self._generation_is_due(
                population.number, generation
            ):
                continue
            if self.scores_generations and population.n_generations_scored < generation:
                # The last answers arrived after scoring looked.
                continue
            self._try_growth_step(
                f"{type(self).__name__}.plan_generation",
                lambda: self._plan_generation(experiment, population, generation),
                f"Trial maker {self.id!r} could not plan generation "
                f"{generation} of population {population.number} "
                f"({population.label!r}); retrying on the next poll.",
            )
        self._start_added_vertices(experiment, locked)

    def _try_growth_step(self, name, step, message, **parents):
        """Run ``step`` in a savepoint, reporting an error with ``message`` instead of raising it.

        One population's failing step must not hold back the others. ``parents``
        are the objects to link the error record to, such as ``network``.
        Returns whether the step succeeded.
        """
        try:
            with db.session.begin_nested():
                with forbid_commits(name):
                    step()
        except Exception as error:
            if is_transient_transaction_error(error):
                raise
            self._report_growth_error(error, message, **parents)
            return False
        return True

    def _report_growth_error(self, error, message, **parents):
        """Record an error that holds back a population, notifying the researcher the first time.

        The poller retries every few seconds, so later errors of the same type
        in the same step are only logged briefly. Each process keeps its own
        list of what it has reported.
        """
        from ..experiment import Experiment

        reported = self.__dict__.setdefault("_reported_growth_errors", set())
        key = (message, type(error))
        if key in reported:
            logger.warning("%s (%s: %s)", message, type(error).__name__, error)
            return
        logger.error(message)
        token, log_line_number = Experiment._record_error(error, **parents)
        notify = partial(
            Experiment.log_to_notifier,
            token,
            log_line_number,
            formatted_traceback=traceback.format_exc(),
        )

        def after_commit():
            # Only once the error record is saved, so a rolled-back poll
            # reports the error again.
            reported.add(key)
            notify()

        _call_after_commit(after_commit)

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
        """Select the IDs of a population's networks whose head at ``generation`` has its output."""
        network, node = aliased(self.network_class), aliased(self.node_class)
        return (
            select(network.id)
            .join(node, network.head_id == node.id)
            .where(
                network.trial_maker_id == self.id,
                network.population == population,
                network.failed.is_(False),
                node.degree == generation,
                node.has_output.is_(True),
            )
        )

    def _live_vertices(self, population, generation, network):
        """Select the vertices that take trials at ``generation``, joined to their chain ``network``, leaving out failed chains.

        A failed chain never finishes, so it must not hold a generation back.
        A vertex removed at ``generation`` has its final node there, which
        takes no trials. A vertex whose chain hasn't started has ``network.id``
        ``None``.
        """
        return (
            select(GraphChainVertex.vertex_id)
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
                _vertex_takes_trials_at(generation),
                or_(network.id.is_(None), network.failed.is_(False)),
            )
        )

    def _generation_is_due(self, population, generation):
        """Whether ``generation`` should be planned now in ``population``."""
        ready = self._ready_head_network_ids(population, generation - 1)
        if not self.wait_for_previous_generation:
            return db.session.scalar(select(ready.exists()))
        # Every vertex taking trials at the previous generation must have
        # finished it, and a population with no chain left plans nothing.
        if not db.session.scalar(select(ready.exists())):
            return False
        waiting = self._missing_generation_outputs(population, generation - 1)
        return not db.session.scalar(select(waiting.exists()))

    def _missing_generation_outputs(self, population, generation):
        """Select the live vertices whose outputs the next plan still needs."""
        ready = self._ready_head_network_ids(population, generation)
        network = aliased(self.network_class)
        return self._live_vertices(population, generation, network).where(
            or_(network.id.is_(None), network.id.not_in(ready))
        )

    def _plan_generation(self, experiment, population, generation, leavers=()):
        """Apply and record the change that :meth:`plan_generation` returns for ``generation``.

        ``leavers`` are vertices that leave the network at ``generation``
        whatever the plan, because their holders left, and are recorded
        with the plan's removals.
        """
        change = self.plan_generation(experiment, population, generation) or {}
        self._apply_network_structure_change(population.number, generation, change)
        removed = list(change.get("remove_vertices", []))
        leavers = sorted(set(leavers) - set(removed))
        if leavers:
            self._apply_network_structure_change(
                population.number, generation, {"remove_vertices": leavers}
            )
            change = {**change, "remove_vertices": leavers + removed}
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
            unknown = set(spec) - {"vertex_id", "block", "participant_group", "seed"}
            if unknown:
                raise ValueError(
                    f"Unknown keys in the vertex {spec!r} added at generation "
                    f"{generation} of trial maker {self.id!r}: {sorted(unknown)}."
                )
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

        # Before removing vertices, which close their edges at this
        # generation, so that a plan can also cut a removed vertex's edges.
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

    def _start_added_vertices(self, experiment, populations):
        """Create the networks of the given populations' added vertices whose incoming neighbours are ready."""
        ready_vertices = (
            self._vertices_without_networks()
            .filter(
                GraphChainVertex.population.in_(populations),
                ~self._missing_ready_incoming(
                    GraphChainVertex.population,
                    GraphChainVertex.vertex_id,
                    GraphChainVertex.first_generation,
                )
                .correlate(GraphChainVertex)
                .exists(),
            )
            .order_by(GraphChainVertex.population, GraphChainVertex.vertex_id)
            .all()
        )
        for vertex in ready_vertices:
            self._try_growth_step(
                f"{type(self).__name__} starting a vertex",
                partial(self._start_vertex, experiment, vertex),
                f"Trial maker {self.id!r} could not start vertex "
                f"{vertex.vertex_id} of population {vertex.population}; "
                "retrying on the next poll.",
            )

    def _start_vertex(self, experiment, vertex):
        """Start an added vertex, returning False if its inputs are not ready."""
        generation = vertex.first_generation
        target = (self.id, vertex.population, vertex.vertex_id, generation)
        sources = _get_incoming_nodes(*target)
        if not self._store_outputs(
            sources, experiment
        ) or sources != _get_incoming_nodes(*target):
            return False
        seed = self._seed_bundle(vertex.vertex_id, vertex.seed, sources)
        start_node = self.node_class(
            seed=seed,
            degree=generation,
            network=None,
            experiment=experiment,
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
            target_n_nodes=self._last_generation(vertex),
        )
        logger.info(
            "Trial maker %r started vertex %i of population %i at generation %i.",
            self.id,
            vertex.vertex_id,
            vertex.population,
            generation,
        )
        return True

    def _n_answers_still_required(self):
        n_answers = super()._n_answers_still_required()
        for vertex in self._vertices_without_networks():
            n_generations = self._last_generation(vertex) - vertex.first_generation
            n_answers += max(0, n_generations) * self.answers_per_node
        return n_answers

    def _last_generation(self, vertex):
        """Return the generation of ``vertex``'s final node, which takes no trials."""
        if vertex.last_generation is None:
            return self.n_generations
        return vertex.last_generation

    def call_grow_network(self, network, check_readiness=True):
        # The head's output is already stored, so failing its trials would not
        # stop the network being grown again. Keep the data and retry instead.
        if network.head is None:  # Every node has failed.
            return False
        grown = False

        def grow():
            nonlocal grown
            grown = super(GraphChainTrialMaker, self).call_grow_network(
                network, check_readiness=check_readiness
            )

        vertex_id, population = network.vertex_id, network.population
        generation = network.head.degree + 1
        succeeded = self._try_growth_step(
            f"{type(self).__name__} growing a vertex",
            grow,
            f"Trial maker {self.id!r} could not grow vertex {vertex_id} of "
            f"population {population} to generation {generation}; retrying on the "
            "next poll.",
            network=network,
        )
        return succeeded and grown

    def _grow_after_finalized(self, node):
        """Grow the networks that a newly finalized node has made ready."""
        # Graph chains have cross-network dependencies, so a finalized trial can
        # make outgoing graph vertices growable. Keep this request-path fast by
        # checking only targets that depend on this finalized node's vertex and
        # degree; the scheduled poller remains the correctness backstop.
        db.session.flush()
        self._store_finished_outputs([node.id])
        network_ids = [
            node.network_id,
            *self.get_candidate_network_ids_after_finalized_node(node),
        ]
        for network in self.get_networks_ready_to_grow(network_ids):
            self.call_grow_network(network, check_readiness=False)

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

    def _growth_sources(self, head, experiment):
        """Lock the head and its incoming neighbours and fix their outputs."""
        sources = [head, *head.get_incoming_nodes()]
        return sources if self._store_outputs(sources, experiment) else None

    def _build_child(self, sources, experiment):
        """Build the next generation from the same sources that passed readiness."""
        head, *incoming = sources
        # Readiness checks the live graph. A neighbour may have advanced or
        # failed since we chose the rows to lock. Retry with the new set
        # rather than mixing its readiness with the old inputs.
        if incoming != head.get_incoming_nodes():
            return None
        network = head.network
        if is_method_overridden(self, GraphChainTrialMaker, "create_seed_bundle"):
            seed_bundle = self.create_seed_bundle(head, experiment, None)
        else:
            seed_bundle = self._seed_bundle(network.vertex_id, head.output, incoming)
        node = self.node_class(
            seed_bundle,
            head.degree + 1,
            network,
            experiment,
            network.vertex_id,
            participant=None,
            block=network.block,
            participant_group=network.participant_group,
            population=network.population,
        )
        node.made_from_failed_trial = any(
            source.output_includes_failed_trial for source in sources
        )
        return node

    def _node_output(self, node, experiment, participant):
        """Return what ``node`` produced, for the nodes made from it."""
        self._store_output(node, experiment, participant)
        if not node.has_output:
            raise RuntimeError(f"Node {node.id} is not ready to produce an output.")
        return node.output

    def create_seed_bundle(self, head, experiment, participant):
        """Return the center and incoming contents for the next node."""
        incoming_nodes = head.get_incoming_nodes()
        for node in sorted([head, *incoming_nodes], key=lambda node: node.id):
            self._node_output(node, experiment, participant)
        return self._seed_bundle(head.network.vertex_id, head.output, incoming_nodes)

    def _store_finished_outputs(self, node_ids=None):
        """Store the output of each chain head of this trial maker that has finished its trials.

        Everything that waits for a node, such as the nodes made from it,
        planning and scoring, waits for its output, which never changes once
        stored. So a trial failing at any moment either counts before the
        output is stored, or only marks it afterwards.
        """
        from ..experiment import Experiment, get_experiment

        network, node = self.network_class, self.node_class
        query = (
            select(node)
            .join(network, network.head_id == node.id)
            .where(
                network.trial_maker_id == self.id,
                network.failed.is_(False),
                node.failed.is_(False),
                node.has_output.is_(False),
                self.local_head_ready_condition(node),
            )
            .order_by(node.id)
        )
        if node_ids is not None:
            query = query.where(node.id.in_(node_ids))
        experiment = get_experiment()
        for head in db.session.scalars(query).all():
            Experiment._run_batch_item(
                partial(self._store_output, head, experiment),
                fail=partial(self._fail_after_grow_error, head.network),
                network=head.network,
            )

    def _store_outputs(self, nodes, experiment):
        """Store the outputs of those of ``nodes`` that have finished their trials, and return whether they all have one.

        Storing an output locks the node's row, so taking them in ID order
        stops two requests growing linked vertices from deadlocking, and
        orders the reads with trials failing at the same time.
        """
        nodes = sorted(nodes, key=lambda node: node.id)
        for node in nodes:
            self._store_output(node, experiment)
        return all(node.has_output for node in nodes)

    def _store_output(self, node, experiment, participant=None):
        """Lock ``node`` and store its output if it has finished its trials."""
        node._lock()
        if node.has_output:
            return
        node_cls = type(node)
        finished = and_(
            node_cls.failed.is_(False), self.local_head_ready_condition(node_cls)
        )
        if db.session.scalar(select(finished).where(node_cls.id == node.id)):
            node._compute_output(experiment, participant)

    def _seed_bundle(self, vertex_id, center_content, incoming_nodes):
        """Package already stored outputs, preserving incoming vertex order."""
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
                "content": p.output,
                "is_center": False,
            }
            for p in incoming_nodes
        ]

    def _missing_ready_incoming(self, population, target_vertex_id, generation):
        """
        Select the origins of edges into the target at ``generation`` that are not ready.

        The origin is ready when its node at ``generation - 1`` has its
        output, which a later failed trial doesn't take away. A failed origin
        never will, so its edge is ignored, as :meth:`_generation_is_due`
        ignores it. Growth correlates the select and tests that it is empty;
        :meth:`_growth_blockers` runs it to list the origins.
        """
        source = aliased(self.network_class)
        node = aliased(self.node_class)
        has_output = (
            select(node.id)
            .where(
                node.network_id == source.id,
                node.degree == generation - 1,
                node.failed.is_(False),
                node.has_output.is_(True),
            )
            .correlate_except(node)
            .exists()
        )
        # Look up each origin by its full vertex key. Before PostgreSQL has
        # statistics, a left join can scan the whole population once per edge.
        resolved = (
            select(source.id)
            .where(
                _same_vertex(
                    source,
                    GraphChainEdge.trial_maker_id,
                    GraphChainEdge.population,
                    GraphChainEdge.origin_vertex_id,
                ),
                or_(source.failed.is_(True), has_output),
            )
            .correlate(GraphChainEdge)
            .exists()
        )
        return select(GraphChainEdge.origin_vertex_id).where(
            GraphChainEdge.trial_maker_id == self.id,
            GraphChainEdge.population == population,
            GraphChainEdge.target_vertex_id == target_vertex_id,
            _edge_applies_at(generation),
            ~resolved,
        )

    def _answered_without_trials_condition(self, node_cls):
        # Once computed, a node's output stays even if its trials fail, so
        # the node needs no more answers.
        return node_cls.has_output.is_(True)

    def network_ready_to_grow_condition(self, network_cls=None, node_cls=None):
        if network_cls is None:
            network_cls = self.network_class
        if node_cls is None:
            node_cls = self.node_class

        generation = node_cls.degree + 1
        return and_(
            super().network_ready_to_grow_condition(network_cls, node_cls),
            node_cls.has_output.is_(True),
            ~self._missing_ready_incoming(
                network_cls.population, network_cls.vertex_id, generation
            )
            .correlate(network_cls, node_cls)
            .exists(),
        )

    def _growth_target_condition(self, network_cls, node_cls):
        # Even manual growth must see a committed plan before reading its
        # edges. A plan arriving after that read could change the sources.
        generation = node_cls.degree + 1
        conditions = [super()._growth_target_condition(network_cls, node_cls)]
        if self.scores_generations:
            # Even the final nodes must see their parents' scores, although
            # they have no generation plan to wait for.
            conditions.append(
                select(GraphChainPopulation.id)
                .where(
                    GraphChainPopulation.trial_maker_id == self.id,
                    GraphChainPopulation.number == network_cls.population,
                    GraphChainPopulation.n_generations_scored >= generation,
                )
                .correlate(network_cls, node_cls)
                .exists()
            )
        if self.plans_generations:
            # The final generation takes no trials, so it isn't planned.
            conditions.append(
                or_(
                    generation >= self.n_generations,
                    self._generation_planned(network_cls.population, generation)
                    .correlate(network_cls, node_cls)
                    .exists(),
                )
            )
        return and_(*conditions)

    def _generation_planned(self, population, generation):
        """Select the row recording that a population's ``generation`` has been planned."""
        return select(GraphChainGeneration.id).where(
            GraphChainGeneration.trial_maker_id == self.id,
            GraphChainGeneration.population == population,
            GraphChainGeneration.generation == generation,
        )

    def _growth_blockers(self, population, vertex_id, generation, planned_generations):
        """
        Say what, apart from its own trials, stops a vertex from starting ``generation``.

        Uses the same conditions as :meth:`network_ready_to_grow_condition`
        and :meth:`_start_added_vertices`. ``planned_generations`` holds the
        population's generations that have a :class:`GraphChainGeneration`
        row, which callers load once for every vertex.

        Returns
        -------
        dict
            ``"incoming"``: the incoming vertices whose node at
            ``generation - 1`` isn't ready yet; ``"unplanned"``: whether
            ``generation`` still waits for :meth:`plan_generation`;
            ``"unscored"``: whether the previous generation still needs scores.
        """
        incoming = db.session.scalars(
            self._missing_ready_incoming(population.number, vertex_id, generation)
        ).all()
        unplanned = (
            self.plans_generations
            and generation < self.n_generations
            and generation not in planned_generations
        )
        return {
            "incoming": sorted(set(incoming)),
            "unplanned": unplanned,
            "unscored": self.scores_generations
            and population.n_generations_scored < generation,
        }

    def generate_source_seed_bundles(self, network_structure):
        """Return each vertex's starting definition in ``network_structure``, by vertex ID."""
        contents = {
            v: self.node_class.generate_class_seed(v)
            for v in network_structure["vertices"]
        }
        incoming = {v: [] for v in network_structure["vertices"]}
        for edge in network_structure["edges"]:
            incoming[edge["target"]].append(edge["origin"])
        return {
            v: [{"vertex_id": v, "content": contents[v], "is_center": True}]
            + [
                {"vertex_id": u, "content": contents[u], "is_center": False}
                for u in sorted(incoming[v])
            ]
            for v in network_structure["vertices"]
        }
