"""The dashboard page of a graph chain trial maker: its network at each generation.

:class:`~psynet.trial.graph.GraphChainTrialMaker` declares this page through
the trial maker dashboard hooks
(:attr:`~psynet.trial.main.TrialMaker.dashboard_page_title`), so it appears
under the Monitor menu once per graph chain trial maker. The page loads
:func:`graph_chain_dashboard_data` once per refresh, and the browser
(``resources/scripts/dashboard_graph_chain.js``) draws any generation from
it without asking the server again, so the data covers every generation.

Node states are display rules derived here from stored state. Why a ready
vertex can't grow comes from
:meth:`~psynet.trial.graph.GraphChainTrialMaker._growth_blockers`, which
shares its conditions with network growth; don't reimplement them here.
"""

from flask import render_template
from sqlalchemy import func, select

from psynet.data import db
from psynet.trial.graph import GraphChainEdge, GraphChainGeneration, GraphChainVertex
from psynet.trial.main import Trial
from psynet.utils import get_logger

TEMPLATE_NAME = "dashboard_graph_chain.html"
SUMMARY_LENGTH = 80
logger = get_logger()


def render_graph_chain_page(trial_maker):
    """Render the page, embedding its first data so that it draws without waiting."""
    return render_template(
        TEMPLATE_NAME,
        title=f"{trial_maker.dashboard_page_title}: {trial_maker.id}",
        trial_maker_id=trial_maker.id,
        data=graph_chain_dashboard_data(trial_maker),
    )


def graph_chain_dashboard_data(trial_maker):
    """
    Return the trial maker's topology and node states over all generations.

    Returns
    -------
    dict
        ``vertices`` and ``edges`` with the generations they apply to,
        ``generations`` with each planned change, ``nodes`` with one entry
        per node (and per added vertex that hasn't started) and
        ``max_generation``.
    """
    vertices = (
        GraphChainVertex.query.filter_by(trial_maker_id=trial_maker.id)
        .order_by(GraphChainVertex.vertex_id)
        .all()
    )
    edges = (
        GraphChainEdge.query.filter_by(trial_maker_id=trial_maker.id)
        .order_by(GraphChainEdge.origin_vertex_id, GraphChainEdge.target_vertex_id)
        .all()
    )
    generations = (
        GraphChainGeneration.query.filter_by(trial_maker_id=trial_maker.id)
        .order_by(GraphChainGeneration.generation)
        .all()
    )
    nodes = _node_states(trial_maker)
    started = {node["vertex_id"] for node in nodes}
    for vertex in vertices:
        if vertex.vertex_id not in started:
            nodes.append(_unstarted_vertex_state(trial_maker, vertex))

    max_generation = max(
        [node["generation"] for node in nodes]
        + [vertex.first_generation for vertex in vertices]
        + [generation.generation for generation in generations]
        + [0]
    )
    return {
        "trial_maker_id": trial_maker.id,
        "plans_generations": trial_maker.plans_generations,
        "max_generation": max_generation,
        "vertices": [
            {
                "id": vertex.vertex_id,
                "first_generation": vertex.first_generation,
                "last_generation": vertex.last_generation,
            }
            for vertex in vertices
        ],
        "edges": [
            {
                "origin": edge.origin_vertex_id,
                "target": edge.target_vertex_id,
                "first_generation": edge.first_generation,
                "last_generation": edge.last_generation,
            }
            for edge in edges
        ],
        "generations": {
            generation.generation: _summarize_change(generation.change)
            for generation in generations
        },
        "nodes": nodes,
    }


def _node_states(trial_maker):
    network_cls, node_cls = trial_maker.network_class, trial_maker.node_class
    trial = Trial.__table__
    n_pending = (
        select(func.count(trial.c.id))
        .where(
            trial.c.node_id == node_cls.id,
            trial.c.failed.is_(False),
            trial.c.finalized.is_(False),
        )
        .correlate_except(trial)
        .scalar_subquery()
    )
    # Selecting whole node entities here would break the correlation of the
    # trial-count subqueries, so select IDs and load the objects afterwards.
    rows = db.session.execute(
        select(
            node_cls.id,
            network_cls.id,
            trial_maker._completed_trial_count_for_node(node_cls),
            n_pending,
            trial_maker.local_head_ready_condition(node_cls),
        )
        .join(network_cls, node_cls.network_id == network_cls.id)
        .where(network_cls.trial_maker_id == trial_maker.id)
        .order_by(node_cls.degree, network_cls.vertex_id)
    ).all()
    if not rows:
        return []
    nodes = _by_id(node_cls, [row[0] for row in rows])
    networks = _by_id(network_cls, {row[1] for row in rows})
    trials = _trials_by_node(trial_maker.trial_class, nodes)

    # A failed node's replacement has the same vertex and generation; show
    # the live node, or else the latest failed one.
    shown = {}
    for row in rows:
        node, network = nodes[row[0]], networks[row[1]]
        key = (network.vertex_id, node.degree)
        rank = (not (node.failed or network.failed), node.id)
        if key not in shown or rank > shown[key][0]:
            shown[key] = (rank, row)

    states = []
    for _, (node_id, network_id, n_completed, n_pending, ready) in shown.values():
        node, network = nodes[node_id], networks[network_id]
        state = {
            "id": node.id,
            "vertex_id": network.vertex_id,
            "generation": node.degree,
            "n_completed_trials": n_completed,
            "n_pending_trials": n_pending,
            "target_n_trials": node.target_n_trials,
            "summary": _summarize_content(node),
            "trials": trials.get(node.id, []),
            "waiting_for": None,
        }
        if node.failed or network.failed:
            state["status"] = "failed"
        elif node.id != network.head_id:
            state["status"] = "complete"
        elif network.full:
            state["status"] = "final"
        elif not ready:
            state["status"] = "collecting"
        else:
            state["status"] = "waiting"
            state["waiting_for"] = trial_maker._growth_blockers(
                network.vertex_id, node.degree + 1
            )
        states.append(state)
    return states


def _by_id(cls, ids):
    return {obj.id: obj for obj in cls.query.filter(cls.id.in_(list(ids)))}


def _trials_by_node(trial_cls, nodes):
    trials = {}
    query = trial_cls.query.filter(trial_cls.node_id.in_(list(nodes))).order_by(
        trial_cls.id
    )
    for trial in query:
        if trial.failed:
            status = "failed"
        elif trial.finalized:
            status = "complete"
        else:
            status = "in progress"
        trials.setdefault(trial.node_id, []).append(
            {
                "id": trial.id,
                "participant_id": trial.participant_id,
                "status": status,
                "answer": None
                if trial.answer is None
                else _truncate(repr(trial.answer)),
            }
        )
    return trials


def _truncate(text):
    if len(text) > SUMMARY_LENGTH:
        return text[: SUMMARY_LENGTH - 1] + "…"
    return text


def _unstarted_vertex_state(trial_maker, vertex):
    return {
        "id": None,
        "vertex_id": vertex.vertex_id,
        "generation": vertex.first_generation,
        "n_completed_trials": 0,
        "n_pending_trials": 0,
        "target_n_trials": None,
        "summary": None,
        "trials": [],
        "status": "not_started",
        "waiting_for": trial_maker._growth_blockers(
            vertex.vertex_id, vertex.first_generation
        ),
    }


def _summarize_content(node):
    if node.definition is None:
        return None
    try:
        summary = node.dashboard_summary()
    except Exception:
        logger.warning(
            "Could not summarize node %s for the dashboard.", node.id, exc_info=True
        )
        return None
    return None if summary is None else _truncate(str(summary))


def _summarize_change(change):
    """Reduce a planned change to vertex IDs, since seeds may not be JSON-serializable."""

    def vertex_id(spec):
        return spec["vertex_id"] if isinstance(spec, dict) else spec

    def edge(spec):
        return [spec["origin"], spec["target"]]

    change = change or {}
    return {
        "add_vertices": [vertex_id(spec) for spec in change.get("add_vertices", [])],
        "remove_vertices": list(change.get("remove_vertices", [])),
        "add_edges": [edge(spec) for spec in change.get("add_edges", [])],
        "remove_edges": [edge(spec) for spec in change.get("remove_edges", [])],
    }
