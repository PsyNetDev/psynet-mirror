"""The dashboard page of a graph chain trial maker: its network at each generation.

:class:`~psynet.trial.graph.GraphChainTrialMaker` declares this page through
the trial maker dashboard hooks
(:attr:`~psynet.trial.main.TrialMaker.dashboard_page_title`), so it appears
under the Monitor menu once per graph chain trial maker. The page
(``templates/dashboard_graph_chain.html``) loads
:func:`graph_chain_dashboard_data` once per refresh, and the browser
(``resources/scripts/dashboard_graph_chain.js``) draws any population and
generation from it without asking the server again, so the data covers every
population and generation.

Node states are display rules derived here from stored state. Why a ready
vertex can't grow comes from
:meth:`~psynet.trial.graph.GraphChainTrialMaker._growth_blockers`, which
shares its conditions with network growth; don't reimplement them here.
"""

from dallinger.models import timenow
from sqlalchemy import inspect, select
from sqlalchemy.orm import defer, lazyload, undefer

from psynet.data import db
from psynet.field import PythonObject
from psynet.sync import SyncGroup
from psynet.trial.chain import (
    _answer_count,
    _trial_status,
    _viable_trial_count_expression,
)
from psynet.trial.graph import GraphChainEdge, GraphChainGeneration, GraphChainVertex
from psynet.trial.held_graph import HeldGraphChainTrialMaker
from psynet.trial.main import Trial
from psynet.utils import get_logger

SUMMARY_LENGTH = 80
# Node contents and answers can be large, and the page shows only the start of
# each. So load them this many at a time, and keep the text of settled ones.
CONTENT_BATCH = 50
logger = get_logger()


def graph_chain_dashboard_data(trial_maker):
    """
    Return the trial maker's topology and node states over all populations and generations.

    Returns
    -------
    dict
        ``plans_generations``, whether generations wait for
        :meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation`;
        ``waits_for_previous_generation``, whether planning waits for the
        whole previous generation; ``n_generations``; ``counts_groups``,
        whether trial counts are in sync groups (``groups_per_node``);
        ``vertex_holders``, whether groups hold the vertices, as with
        :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`; and
        ``populations``, one entry per population, with its ``number``,
        ``label`` and ``sync_group_id``, its ``vertices`` and ``edges`` with
        the generations they apply to, ``planned_generations``,
        ``unfinished_vertices`` by generation for pending plans and scores, ``nodes``
        with one entry per node (and per added vertex that hasn't started)
        and ``max_generation``.
    """
    held = isinstance(trial_maker, HeldGraphChainTrialMaker)
    planned = _by_population(
        db.session.execute(
            select(GraphChainGeneration.population, GraphChainGeneration.generation)
            .where(GraphChainGeneration.trial_maker_id == trial_maker.id)
            .order_by(GraphChainGeneration.generation)
        ),
        lambda row: row.generation,
    )
    vertices = _by_population(
        GraphChainVertex.query.filter_by(trial_maker_id=trial_maker.id).order_by(
            GraphChainVertex.vertex_id
        )
    )
    edges = _by_population(
        GraphChainEdge.query.filter_by(trial_maker_id=trial_maker.id).order_by(
            GraphChainEdge.origin_vertex_id, GraphChainEdge.target_vertex_id
        )
    )
    populations = {p.number: p for p in trial_maker.populations}
    ended, short = _group_states(populations.values()) if held else (set(), {})
    nodes = _node_states(trial_maker, populations, ended, planned)
    _show_newcomer_waits(nodes, short)
    return {
        "trial_maker_id": trial_maker.id,
        "plans_generations": trial_maker.plans_generations and not held,
        "waits_for_previous_generation": trial_maker.wait_for_previous_generation
        and not held,
        "n_generations": trial_maker.n_generations,
        "counts_groups": trial_maker._counts_groups,
        "vertex_holders": held,
        "populations": [
            _population_data(
                trial_maker,
                population,
                nodes.get(population.number, []),
                vertices.get(population.number, []),
                edges.get(population.number, []),
                planned.get(population.number, []),
            )
            for population in populations.values()
        ],
    }


def _by_population(rows, value=lambda row: row):
    grouped = {}
    for row in rows:
        grouped.setdefault(row.population, []).append(value(row))
    return grouped


def _population_data(trial_maker, population, nodes, vertices, edges, generations):
    number = population.number
    started = {node["vertex_id"] for node in nodes}
    for vertex in vertices:
        if vertex.vertex_id not in started:
            nodes.append(
                _unstarted_vertex_state(trial_maker, population, vertex, generations)
            )

    max_generation = max(
        [node["generation"] for node in nodes]
        + [vertex.first_generation for vertex in vertices]
        + generations
        + [0]
    )
    # Share the planner's membership check. A removed vertex may still
    # have a pending repeat but no longer hold up the next generation.
    waiting = {
        node["generation"]
        for node in nodes
        if trial_maker.wait_for_previous_generation
        and (reason := node["waiting_for"])
        and (reason.get("unplanned") or reason.get("unscored"))
    }
    return {
        "number": number,
        "label": population.label,
        "sync_group_id": population.sync_group_id,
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
        "planned_generations": generations,
        "unfinished_vertices": {
            g: sorted(
                db.session.scalars(trial_maker._missing_generation_outputs(number, g))
            )
            for g in waiting
        },
        "nodes": nodes,
    }


def _group_states(populations):
    """Return the populations whose group has closed, and those whose group waits for newcomers.

    The first is a set of population numbers. The second gives, by population
    number, how many members the group has and how many it waits for at the
    round barrier: see :func:`psynet.sync._group_barrier_outcome`, whose
    ``top_up_wait`` this ignores.
    """
    groups = {
        group.id: group
        for group in SyncGroup.query.filter(
            SyncGroup.id.in_([p.sync_group_id for p in populations if p.sync_group_id]),
            SyncGroup.active.is_(True),
        )
    }
    ended, short = set(), {}
    for population in populations:
        group = groups.get(population.sync_group_id)
        if group is None:
            ended.add(population.number)
        elif group.accepts_top_ups:
            members = group.n_active_participants
            needed = max(group.quorum or 1, group.target_group_size or 0)
            if members < needed:
                short[population.number] = {"members": members, "needed": needed}
    return ended, short


def _show_newcomer_waits(nodes, short):
    """Say that a population waits for newcomers once no member is still answering."""
    for number, counts in short.items():
        states = nodes.get(number, [])
        if any(state["status"] in ("collecting", "processing") for state in states):
            continue
        for state in states:
            if state["status"] == "waiting":
                state["waiting_for"] = {"incoming": [], "newcomers": counts}


def _node_states(trial_maker, populations, ended, planned):
    """Return the shown node states, by population number."""
    network_cls, node_cls = trial_maker.network_class, trial_maker.node_class
    n_pending = (
        trial_maker._pending_trials_for_node(node_cls)
        .where(Trial.__table__.c.is_repeat_trial.is_(False))
        .with_only_columns(_answer_count(trial_maker._counts_groups))
        .scalar_subquery()
    )
    # A team with one finalized member and one still playing is in progress,
    # not both in progress and done. Count each viable answer just once.
    n_answers = _viable_trial_count_expression(node_cls.id, trial_maker._counts_groups)
    # Selecting whole node entities here would break the correlation of the
    # trial-count subqueries, so select IDs and load the objects afterwards.
    rows = db.session.execute(
        select(
            node_cls.id,
            network_cls.id,
            n_answers,
            n_pending,
            trial_maker.local_head_ready_condition(node_cls),
            trial_maker._candidate_is_not_pending(),
        )
        .join(network_cls, node_cls.network_id == network_cls.id)
        .where(network_cls.trial_maker_id == trial_maker.id)
        .order_by(node_cls.degree, network_cls.vertex_id)
    ).all()
    if not rows:
        return {}
    # Heads would bring their contents, which _load_nodes loads in batches.
    networks = _by_id(network_cls, {row[1] for row in rows}, lazyload(network_cls.head))
    nodes, contents = _load_nodes(
        node_cls,
        [row[0] for row in rows],
        heads={network.head_id for network in networks.values()},
    )
    holders = isinstance(trial_maker, HeldGraphChainTrialMaker)
    trials = _trials_by_node(nodes, holders)

    # A failed node's replacement has the same vertex and generation; show
    # the live node, or else the latest failed one.
    shown = {}
    for row in rows:
        node, network = nodes[row[0]], networks[row[1]]
        key = (network.population, network.vertex_id, node.degree)
        rank = (not (node.failed or network.failed), node.id)
        if key not in shown or rank > shown[key][0]:
            shown[key] = (rank, row)

    head_generations = {
        network.id: nodes[network.head_id].degree
        for network in networks.values()
        if network.head_id in nodes
    }
    states = {}
    for _, (node_id, network_id, total, n_pending, ready, available) in shown.values():
        node, network = nodes[node_id], networks[network_id]
        if network.population not in populations:
            # Created during this refresh; include it on the next one.
            continue
        answers = trials.get(node.id, [])
        # Held nodes have at most one assignment. Keep its history even
        # when it can no longer contribute to the round.
        if holders and answers and answers[0]["status"] in ("abandoned", "timed out"):
            total = n_pending = 0
        jobs = sorted({t["job"] for t in answers if t["job"]})
        pending_repeats = sum(
            t["is_repeat_trial"] and t["status"] in ("in progress", "processing")
            for t in answers
        )
        state = {
            "id": node.id,
            "vertex_id": network.vertex_id,
            "generation": node.degree,
            "network_failed": network.failed,
            "n_completed_trials": total - n_pending,
            "n_pending_trials": n_pending,
            "target_n_trials": node.target_n_trials,
            "summary": contents[node.id][0],
            "output": contents[node.id][1],
            "output_without_responses": node.output_without_responses,
            "trials": answers,
            # Failing the answer doesn't release the holder's assignment.
            "holder": answers[0]["participant_id"] if holders and answers else None,
            "waiting_for": None,
        }
        if node.failed or network.failed:
            state["status"] = "failed"
            if not network.failed:
                # The chain fell back to an earlier node, which will replace this one.
                state["replaced_from_generation"] = head_generations.get(network.id)
        elif node.id != network.head_id:
            state["status"] = "complete"
        elif network.full:
            state["status"] = "final"
        elif network.population in ended:
            state["status"] = "ended"
        elif not available:
            state["status"] = "processing"
            state["job"] = (
                "async_on_deploy"
                if node.async_on_deploy_pending
                else "async_post_grow_network"
            )
        elif (
            pending_repeats
            and not n_pending
            and (node.has_output or total >= node.target_n_trials)
        ):
            # Repeats don't contribute to the target but do block growth.
            state["status"] = "waiting"
            state["waiting_for"] = {"incoming": [], "repeats": pending_repeats}
        elif (
            jobs
            and total >= node.target_n_trials
            and not any(t["status"] == "in progress" for t in answers)
        ):
            state["status"] = "processing"
            state["job"] = ", ".join(jobs)
        elif (
            holders
            and not n_pending
            and not any(t["status"] == "complete" for t in answers)
        ):
            state["status"] = "waiting"
            state["waiting_for"] = {
                "incoming": [],
                "unplanned": False,
                "round": True,
                "vacant": not answers,
                "no_answer": bool(answers),
            }
        elif not ready:
            state["status"] = "collecting"
        else:
            state["status"] = "waiting"
            state["waiting_for"] = _waiting_for(
                trial_maker,
                populations[network.population],
                network.vertex_id,
                node.degree + 1,
                planned.get(network.population, []),
            )
        states.setdefault(network.population, []).append(state)
    return states


def _waiting_for(trial_maker, population, vertex_id, generation, planned):
    if isinstance(trial_maker, HeldGraphChainTrialMaker):
        # Every vertex grows together, once the group finishes its round.
        return {"incoming": [], "unplanned": False, "round": True}
    return {
        **trial_maker._growth_blockers(population, vertex_id, generation, planned),
        "round": False,
    }


def _by_id(cls, ids, *options):
    query = cls.query.options(*options).filter(cls.id.in_(list(ids)))
    return {obj.id: obj for obj in query}


def _load_nodes(node_cls, ids, heads):
    """Return the nodes by ID, without their contents, and a summary of each one's content and output."""
    columns = [
        getattr(node_cls, attr.key)
        for attr in inspect(node_cls).column_attrs
        if isinstance(attr.columns[0].type, PythonObject)
    ]
    query = node_cls.query.options(*[defer(column) for column in columns])
    nodes = {node.id: node for node in query.filter(node_cls.id.in_(ids))}

    def load(batch):
        full = (
            node_cls.query.options(*[undefer(column) for column in columns])
            .filter(node_cls.id.in_(batch))
            .populate_existing()
        )
        for node in full:
            yield (
                node.id,
                (
                    _summarize_content(node),
                    _summarize_output(node.output) if node.has_output else None,
                ),
            )
            # Free the content before loading the next batch.
            db.session.expire(node, [column.key for column in columns])

    # A chain's earlier nodes no longer change; its head still can.
    contents = _summaries(nodes.values(), lambda node: node.id not in heads, load)
    return nodes, contents


# The summaries of settled nodes and trials, by class, ID and creation time.
_settled_summaries = {}


def _summaries(rows, is_settled, load):
    """Return a summary of each row by ID, loading only those not kept from an earlier refresh.

    ``load`` takes a list of IDs and yields pairs of ID and summary.
    """
    keys = {row.id: (type(row), row.id, row.creation_time) for row in rows}
    settled = {row.id for row in rows if is_settled(row)}
    summaries = {
        id_: _settled_summaries[key]
        for id_, key in keys.items()
        if id_ in settled and key in _settled_summaries
    }
    missing = [id_ for id_ in keys if id_ not in summaries]
    for i in range(0, len(missing), CONTENT_BATCH):
        for id_, summary in load(missing[i : i + CONTENT_BATCH]):
            summaries[id_] = summary
            if id_ in settled:
                _settled_summaries[keys[id_]] = summary
    return summaries


def _load_answers(ids):
    for id_, answer in db.session.execute(
        select(Trial.id, Trial.answer).where(Trial.id.in_(ids))
    ):
        yield id_, _summarize_answer(answer)


def _trials_by_node(nodes, holders):
    now = timenow()
    trials = {}
    query = db.session.execute(
        select(
            Trial.id,
            Trial.node_id,
            Trial.participant_id,
            Trial.left_sync_group_mid_trial,
            Trial.is_repeat_trial,
            Trial.failed,
            Trial.finalized,
            Trial.complete,
            Trial.time_limit_reached,
            Trial.async_post_trial_pending.label("async_post_trial_pending"),
            Trial.asset_deposit_pending.label("asset_deposit_pending"),
            Trial.creation_time,
            Trial.failed_reason,
        )
        .where(Trial.node_id.in_(list(nodes)))
        .order_by(Trial.id)
    ).all()
    answers = _summaries(query, lambda trial: trial.finalized, _load_answers)
    for trial in query:
        status = _trial_status(
            trial,
            held=holders,
            output_without_responses=nodes[trial.node_id].output_without_responses,
        )
        job = None
        if status == "processing":
            if trial.async_post_trial_pending:
                job = "async_post_trial"
            elif trial.asset_deposit_pending:
                job = "asset deposit"
            else:
                job = "trial finalization"
        trials.setdefault(trial.node_id, []).append(
            {
                "id": trial.id,
                "participant_id": trial.participant_id,
                "is_repeat_trial": bool(trial.is_repeat_trial),
                "status": status,
                "job": job,
                "seconds_since_start": max(
                    0, int((now - trial.creation_time).total_seconds())
                ),
                "answer": answers[trial.id],
                "failed_reason": trial.failed_reason if trial.failed else None,
            }
        )
    return trials


def _summarize_output(output):
    if isinstance(output, str):
        return _truncate(output)
    try:
        return _truncate(repr(output))
    except Exception as error:
        _warn_once(type(output), f"Could not show a {type(output)}", error)
        return None


def _summarize_answer(answer):
    if answer is None:
        return None
    return _summarize_output(answer)


def _truncate(text):
    if len(text) > SUMMARY_LENGTH:
        return text[: SUMMARY_LENGTH - 1] + "…"
    return text


def _unstarted_vertex_state(trial_maker, population, vertex, planned):
    return {
        "id": None,
        "vertex_id": vertex.vertex_id,
        "generation": vertex.first_generation,
        "n_completed_trials": 0,
        "n_pending_trials": 0,
        "target_n_trials": None,
        "summary": None,
        "output": None,
        "output_without_responses": False,
        "trials": [],
        "status": "not_started",
        "holder": None,
        "waiting_for": _waiting_for(
            trial_maker, population, vertex.vertex_id, vertex.first_generation, planned
        ),
    }


def _summarize_content(node):
    if node.definition is None:
        return None
    try:
        summary = node.dashboard_summary()
        return None if summary is None else _truncate(str(summary))
    except Exception as error:
        _warn_once(type(node), f"Could not summarize node {node.id}", error)
        return None


# Classes whose content has already failed to display, so that one broken
# method doesn't log a traceback per node on every refresh.
_warned_classes = set()


def _warn_once(cls, message, error):
    if cls not in _warned_classes:
        _warned_classes.add(cls)
        logger.warning(
            "%s for the dashboard. Further failures for this class aren't logged.",
            message,
            exc_info=error,
        )
