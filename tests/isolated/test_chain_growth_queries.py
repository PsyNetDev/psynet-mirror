import uuid
from types import SimpleNamespace

import pytest
from dallinger import db
from dallinger.models import Node
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import OperationalError

from psynet.dashboard import graph_chain
from psynet.dashboard.graph_chain import graph_chain_dashboard_data
from psynet.error import ErrorRecord
from psynet.experiment import get_experiment
from psynet.live_game import LiveGame, LiveGamePage, PlayLiveGame
from psynet.participant import Participant
from psynet.perf_test.measure import busy_early_finish_stats
from psynet.pytest_psynet import path_to_test_experiment
from psynet.sqlalchemy_profiling import assert_query_count
from psynet.sync import (
    GroupBarrier,
    GroupCloser,
    Regrouper,
    SimpleGrouper,
    SimpleSyncGroup,
)
from psynet.timeline import Timeline
from psynet.trial.chain import ChainNetwork, ChainNode, ChainTrial, ChainTrialMaker
from psynet.trial.create_and_rate import (
    CreateAndRateAssignmentPending,
    CreateAndRateTrialMakerMixin,
)
from psynet.trial.graph import (
    GraphChainEdge,
    GraphChainGeneration,
    GraphChainNetwork,
    GraphChainNode,
    GraphChainPopulation,
    GraphChainTrial,
    GraphChainTrialMaker,
    GraphChainVertex,
    complete,
    lattice,
    ring,
    undirected_edges,
    undirected_pairs,
)
from psynet.trial.held_graph import HeldGraphChainTrialMaker
from psynet.trial.main import TrialNode
from psynet.trial.static import StaticNetwork, StaticNode, StaticTrial, StaticTrialMaker


class GrowthQueryTrial(ChainTrial):
    time_estimate = 1

    def make_definition(self, experiment, participant):
        return self.node.definition


class GrowthQueryStaticTrial(StaticTrial):
    time_estimate = 1


class GrowthQueryNode(ChainNode):
    def create_initial_seed(self, experiment, participant):
        return {"x": 0}

    def summarize_trials(self, trials, experiment, participant):
        return {"x": trials[0].answer}

    def create_definition_from_seed(self, seed, experiment, participant):
        return seed


class GrowthQueryGraphTrial(GraphChainTrial):
    time_estimate = 1


class GrowthQueryGraphNode(GraphChainNode):
    @staticmethod
    def generate_class_seed(vertex=None):
        return [{"vertex_id": vertex, "content": vertex, "is_center": True}]


class GrowthQueryGraphTrialMaker(GraphChainTrialMaker):
    pass


class CountingGraphNode(GrowthQueryGraphNode):
    """A node whose summary differs on every call, like a random one."""

    n_calls = 0

    def summarize_trials(self, trials, experiment, participant):
        CountingGraphNode.n_calls += 1
        return CountingGraphNode.n_calls


@pytest.fixture
def participant(db_session):
    return new_participant()


def new_participant():
    exp = get_experiment()
    participant = Participant(
        experiment=exp,
        recruiter_id="hotair",
        worker_id=str(uuid.uuid4()),
        hit_id=str(uuid.uuid4()),
        assignment_id=str(uuid.uuid4()),
        mode="debug",
    )
    db.session.add(participant)
    db.session.flush()
    return participant


def chain_trial_maker(maker_class=ChainTrialMaker, **kwargs):
    args = dict(
        id_="growth_query",
        node_class=GrowthQueryNode,
        trial_class=GrowthQueryTrial,
        chain_type="across",
        expected_trials_per_participant=1,
        max_trials_per_participant=1,
        chains_per_experiment=1,
        max_nodes_per_chain=2,
        recruit_mode="n_trials",
    )
    return maker_class(**{**args, **kwargs})


def create_chain_network(
    trial_maker, experiment, *, network_class=ChainNetwork, participant=None
):
    start_node = trial_maker.node_class(definition={"x": 0})
    network = network_class(
        trial_maker_id=trial_maker.id,
        start_node=start_node,
        experiment=experiment,
        chain_type=trial_maker.chain_type,
        trials_per_node=trial_maker.answers_per_node,
        target_n_nodes=trial_maker.max_nodes_per_chain,
        participant=participant,
    )
    db.session.add(network)
    db.session.flush()
    return network


def static_trial_maker(
    *, target_trials_per_node, maker_class=StaticTrialMaker, **kwargs
):
    args = dict(
        id_="static_growth_query",
        trial_class=GrowthQueryStaticTrial,
        nodes=[StaticNode(definition={"x": 0})],
        expected_trials_per_participant=1,
        max_trials_per_participant=1,
        target_trials_per_node=target_trials_per_node,
        recruit_mode=None if target_trials_per_node is None else "n_trials",
        node_order="random",
    )
    return maker_class(**{**args, **kwargs})


def initialize_trial_maker_state(trial_maker, participant):
    state = trial_maker.state_class(trial_maker, participant)
    state.participant_group = "default"
    state.participated_networks = []
    state.block_order = ["default"]
    state.set_block_position(0)
    participant.module_state = state
    db.session.add(state)
    db.session.flush()


def add_trial(
    trial_class,
    node,
    participant,
    *,
    answer=1,
    finalized=True,
    failed=False,
    propagate_failure=False,
):
    trial = trial_class(
        experiment=get_experiment(),
        node=node,
        participant=participant,
        propagate_failure=propagate_failure,
        is_repeat_trial=False,
    )
    trial.answer = answer
    trial.complete = finalized
    trial.finalized = finalized
    trial.failed = failed
    db.session.add(trial)
    db.session.flush()
    return trial


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_find_chains_is_one_query_that_skips_full_chains(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker(
        chains_per_experiment=20,
        max_trials_per_participant=None,
    )
    networks = [create_chain_network(trial_maker, exp) for _ in range(20)]
    initialize_trial_maker_state(trial_maker, participant)
    add_trial(GrowthQueryTrial, networks[0].head, participant)

    with assert_query_count(max_queries=1):
        eligible = trial_maker.find_chains(participant, exp)

    assert {chain.id for chain in eligible} == {chain.id for chain in networks[1:]}


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_static_trial_targets_do_not_cap_selection(db_session, participant):
    exp = get_experiment()
    trial_maker = static_trial_maker(
        target_trials_per_node=1, max_trials_per_participant=None
    )
    networks = [
        create_chain_network(trial_maker, exp, network_class=StaticNetwork)
        for _ in range(20)
    ]
    initialize_trial_maker_state(trial_maker, participant)
    add_trial(GrowthQueryStaticTrial, networks[0].head, new_participant())

    with assert_query_count(max_queries=1):
        eligible = trial_maker.find_nodes(participant, exp)

    assert {node.id for node in eligible} == {network.head.id for network in networks}
    assert trial_maker._claim_node_capacity(networks[0].head)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_custom_finish_policy_ends_the_block(db_session, participant):
    class OneTrialPerBlock(StaticTrialMaker):
        def should_finish_block(self, participant, block):
            return participant.module_state.n_participant_trials_in_block >= 1

    exp = get_experiment()
    trial_maker = static_trial_maker(
        target_trials_per_node=None,
        max_trials_per_participant=None,
        maker_class=OneTrialPerBlock,
    )
    blocks = ["A", "A", "B"]
    networks = [
        create_chain_network(trial_maker, exp, network_class=StaticNetwork)
        for _ in blocks
    ]
    for network, block in zip(networks, blocks):
        network.block = network.head.block = block
    initialize_trial_maker_state(trial_maker, participant)
    participant.module_state.block_order = ["A", "B"]
    participant.module_state.set_block_position(0)
    db.session.flush()

    first, _ = trial_maker.prepare_trial(exp, participant)
    second = trial_maker._select_trial_node(participant, exp)

    assert first.node.block == "A"
    assert participant.module_state.block == "B"
    assert second.value.block == "B"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_unlimited_static_nodes_skip_viable_trial_counts(
    db_session, participant, monkeypatch
):
    import psynet.trial.chain as chain_module

    exp = get_experiment()
    trial_maker = static_trial_maker(target_trials_per_node=None)
    networks = [
        create_chain_network(trial_maker, exp, network_class=StaticNetwork)
        for _ in range(20)
    ]
    initialize_trial_maker_state(trial_maker, participant)
    monkeypatch.setattr(
        chain_module,
        "_count_viable_trials_for_nodes",
        lambda node_ids: pytest.fail("Unlimited nodes should not query trial counts."),
    )
    participant_id = participant.id
    expected_node_ids = {network.head.id for network in networks}
    db.session.commit()
    db.session.remove()
    participant = db.session.get(Participant, participant_id)
    participant.module_state

    with assert_query_count(min_queries=2, max_queries=5):
        eligible = trial_maker.find_nodes(participant, exp)

    assert {node.id for node in eligible} == expected_node_ids
    assert "n_viable_trials" not in inspect(StaticNode).attrs
    assert StaticNode.query.filter(StaticNode.n_viable_trials == 0).count() == len(
        expected_node_ids
    )


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_chain_node_filled_after_selection_is_not_overfilled(db_session, participant):
    class RacedChainTrialMaker(ChainTrialMaker):
        def select_chain(self, chains, participant, experiment):
            chain = chains[-1]
            if not raced:
                raced.append(chain.head)
                add_trial(GrowthQueryTrial, chain.head, other_participant)
            return chain

    exp = get_experiment()
    raced = []
    other_participant = new_participant()
    trial_maker = chain_trial_maker(
        chains_per_experiment=2, maker_class=RacedChainTrialMaker
    )
    for _ in range(2):
        create_chain_network(trial_maker, exp)
    initialize_trial_maker_state(trial_maker, participant)

    trial, status = trial_maker.prepare_trial(exp, participant)

    assert status == "available"
    assert trial.node is not raced[0]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.parametrize("static", [False, True])
@pytest.mark.usefixtures("in_experiment_directory")
def test_headless_chain_raises_instead_of_being_skipped(
    db_session, participant, static
):
    exp = get_experiment()
    if static:
        trial_maker = static_trial_maker(
            target_trials_per_node=None, node_order="balanced"
        )
        network, healthy = (
            create_chain_network(trial_maker, exp, network_class=StaticNetwork)
            for _ in range(2)
        )
        add_trial(GrowthQueryStaticTrial, healthy.head, new_participant())
    else:
        trial_maker = chain_trial_maker()
        network = create_chain_network(trial_maker, exp)
    initialize_trial_maker_state(trial_maker, participant)
    network.head = None
    db.session.flush()

    with pytest.raises(RuntimeError, match="has no head"):
        trial_maker._select_trial_node(participant, exp)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_only_successful_capacity_claims_keep_their_node_lock(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker(chains_per_experiment=2)
    full, free = [create_chain_network(trial_maker, exp).head for _ in range(2)]
    add_trial(GrowthQueryTrial, full, participant)
    db.session.commit()

    assert not trial_maker._claim_node_capacity(full)
    assert not _locked_elsewhere(full)
    assert trial_maker._claim_node_capacity(free)
    assert _locked_elsewhere(free)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("regroup", [False, True])
def test_recruitment_uses_the_team_answering_the_chain(
    db_session, monkeypatch, regroup
):
    exp = get_experiment()
    maker = chain_trial_maker(sync_group_type="team", max_nodes_per_chain=1)
    teams = (
        Regrouper("team", group_size=4, every=30)
        if regroup
        else SimpleGrouper("team", initial_group_size=4, quorum=4)
    )
    timeline = Timeline(
        SimpleGrouper("team", initial_group_size=2),
        GroupCloser("team"),
        teams,
        maker,
        GroupCloser("team", id_="close_teams"),
        SimpleGrouper("team", initial_group_size=3, quorum=3),
    )
    monkeypatch.setattr(exp, "timeline", timeline)
    create_chain_network(maker, exp)
    assert maker.n_trials_still_required == 4


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_a_sync_group_takes_one_place_on_a_node(db_session, participant):
    trial_maker = chain_trial_maker(
        sync_group_type="main", groups_per_node=2, max_nodes_per_chain=1
    )
    node = create_chain_network(trial_maker, get_experiment()).head

    def add_group_answer(group_id, n_members):
        for _ in range(n_members):
            add_trial(GrowthQueryTrial, node, participant).sync_group_id = group_id
        db.session.flush()
        return node.alive_trials[-1]

    dropout = add_group_answer(group_id=1, n_members=3)
    assert trial_maker._claim_node_capacity(node)
    assert trial_maker.n_trials_still_required == 1

    dropout.fail(reason="left")
    add_group_answer(group_id=2, n_members=1)
    assert not trial_maker._claim_node_capacity(node)
    assert trial_maker.n_trials_still_required == 0

    trial_maker.grow_network(node.network, get_experiment(), check_readiness=False)
    assert node.answered_by_reduced_group


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_a_chain_grows_once_every_group_has_answered(
    db_session, participant, monkeypatch
):
    trial_maker = chain_trial_maker(sync_group_type="main", groups_per_node=2)
    monkeypatch.setattr("psynet.experiment.get_trial_maker", lambda _: trial_maker)
    network = create_chain_network(trial_maker, get_experiment())
    head = network.head
    for group_id in (1, 2):
        assert not trial_maker.network_is_ready_to_grow(network)
        assert not head.reached_target_n_trials
        for _ in range(2):
            add_trial(GrowthQueryTrial, head, participant).sync_group_id = group_id
        # The chain's remaining answers count groups, not trials.
        assert network.n_trials_still_required == network.target_n_trials - group_id
    assert head.reached_target_n_trials
    assert trial_maker.network_is_ready_to_grow(network)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("graph", [False, True])
def test_manual_growth_still_requires_answers(db_session, participant, graph):
    exp = get_experiment()
    if graph:
        maker = make_graph_trial_maker(ring(1))
        maker.create_networks_across(exp)
        network = graph_networks(maker)[0]
    else:
        maker = chain_trial_maker()
        network = create_chain_network(maker, exp)
    maker.grows_when_ready = False
    assert not maker.grow_network(network, exp, check_readiness=False)
    start = network.head
    add_trial(maker.trial_class, start, participant)
    assert not maker.get_networks_ready_to_grow()
    assert maker.grow_network(network, exp, check_readiness=False)
    assert network.head.degree == 1

    # A second caller still sees the original head. Even if the new head
    # already has an answer, the old growth request must not reuse it.
    from sqlalchemy.orm.attributes import set_committed_value

    current = network.head
    add_trial(maker.trial_class, current, participant, answer=42)
    maker.prepare_to_grow(exp)
    set_committed_value(network, "head", start)
    set_committed_value(network, "head_id", start.id)
    assert not maker.grow_network(network, exp, check_readiness=False)
    db.session.refresh(network)
    assert network.head == current
    assert maker.grow_network(network, exp, check_readiness=False)
    assert network.full and network.head.parent == current
    assert (network.head.own_content if graph else network.head.definition["x"]) == 42
    assert sorted(n.degree for n in network.alive_nodes) == [0, 1, 2]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_growth_rechecks_answers_after_selection(db_session, participant):
    maker = chain_trial_maker(trials_per_node=2)
    network = create_chain_network(maker, get_experiment())
    add_trial(GrowthQueryTrial, network.head, participant)
    trial = add_trial(GrowthQueryTrial, network.head, participant)
    db.session.commit()
    (ready,) = maker.get_networks_ready_to_grow()
    trial.fail()
    assert not maker.call_grow_network(ready, check_readiness=False)
    assert network.head.degree == 0


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_growth_sees_trials_finalized_by_another_transaction(db_session, participant):
    trial_maker = chain_trial_maker()
    network = create_chain_network(trial_maker, get_experiment())
    head = network.head
    trial = add_trial(GrowthQueryTrial, head, participant, finalized=False)
    trial.complete = True
    assert head.completed_and_processed_trials == []
    # As another transaction would, leaving the session's copy stale.
    table = GrowthQueryTrial.__table__
    db.session.execute(
        table.update().where(table.c.id == trial.id).values(finalized=True)
    )
    assert head.completed_and_processed_trials == []

    head._reload_trials()
    assert head.completed_and_processed_trials == [trial]


@pytest.mark.parametrize(
    "kwargs, message",
    [
        (dict(sync_group_type="main", trials_per_node=1), "pass groups_per_node"),
        (dict(groups_per_node=1), "needs sync_group_type"),
        (
            dict(
                sync_group_type="main",
                groups_per_node=2,
                chain_type="within",
                chains_per_participant=1,
                chains_per_experiment=None,
                recruit_mode="n_participants",
                target_n_participants=1,
            ),
            "belongs to one group",
        ),
    ],
)
def test_groups_per_node_goes_with_sync_groups(kwargs, message):
    with pytest.raises(ValueError, match=message):
        chain_trial_maker(**kwargs)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.parametrize(
    "revisiting", [False, True, None], ids=["once", "revisit", "within"]
)
@pytest.mark.parametrize("all_failed", [False, True])
@pytest.mark.usefixtures("in_experiment_directory")
def test_a_group_does_not_answer_a_node_twice(
    db_session, participant, revisiting, all_failed
):
    exp = get_experiment()
    within = revisiting is None
    maker = chain_trial_maker(
        sync_group_type="main",
        groups_per_node=1 if within else 2,
        chain_type="within" if within else "across",
        chains_per_participant=1 if within else None,
        chains_per_experiment=None if within else 1,
        recruit_mode=None,
        max_trials_per_participant=10,
        allow_revisiting_networks_in_across_chains=bool(revisiting),
        wait_for_networks=True,
    )
    initialize_trial_maker_state(maker, participant)
    follower = new_participant()
    group = SimpleSyncGroup(
        group_type="main",
        initial_group_size=2,
        max_group_size=2,
        quorum=1,
        n_active_participants=2,
        accepts_top_ups=False,
    )
    db_session.add(group)
    for member in (participant, follower):
        group.add_participant(member)
    network = maker.create_network(
        exp,
        participant=participant if within else None,
        start_node=GrowthQueryNode(definition={"x": 0}),
    )
    # Invalidating the last answer frees a place, not the team's history.
    for member, failed in [(participant, True), (follower, all_failed)]:
        trial = add_trial(GrowthQueryTrial, network.head, member, failed=failed)
        trial.sync_group_id = group.id
    db.session.flush()

    if within and all_failed:
        # No other group can rescue this chain, so don't wait indefinitely.
        assert maker.find_chains(participant, exp) == []
        return
    assert maker.find_chains(participant, exp) == "wait"
    if all_failed:
        head = network.head
        for group_id in (group.id + 1, group.id + 2):
            add_trial(
                GrowthQueryTrial, head, new_participant()
            ).sync_group_id = group_id
        assert maker.grow_network(network, exp)
        assert not head.answered_by_reduced_group


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("length", [1, 2])
def test_teams_move_on_only_after_the_last_playable_head(db_session, length):
    exp = get_experiment()
    maker = chain_trial_maker(
        sync_group_type="society",
        groups_per_node=2,
        chains_per_experiment=2,
        max_nodes_per_chain=length,
        max_trials_per_participant=4,
        allow_revisiting_networks_in_across_chains=True,
        interleave_chains=False,
        wait_for_networks=True,
    )
    heads = [create_chain_network(maker, exp).head for _ in range(2)]
    leaders = []
    for head in heads:
        members = [new_participant(), new_participant()]
        group = holders_group(members)
        leaders.append(members[0])
        for member in members:
            initialize_trial_maker_state(maker, member)
            add_trial(GrowthQueryTrial, head, member).sync_group_id = group.id
        maker._on_node_claimed(head, members[0])

    for leader, other in zip(leaders, reversed(heads)):
        choice = maker._select_trial_node(leader, exp)
        if length == 1:
            assert choice.value is other
        else:
            assert choice == "wait"


def fail_trials_before(monkeypatch, obj, method_name, trials):
    """Fail ``trials`` just before ``obj.method_name`` runs, as if another request failed them right after a check."""
    method = getattr(obj, method_name)

    def failing_first(*args, **kwargs):
        for trial in trials:
            if not trial.failed:
                trial.fail()
        return method(*args, **kwargs)

    monkeypatch.setattr(obj, method_name, failing_first)


def _locked_elsewhere(node):
    """Whether another connection would fail to lock the node's row right now."""
    with db.engine.connect() as other, other.begin():
        try:
            other.execute(
                select(Node.id)
                .where(Node.id == node.id)
                .with_for_update(key_share=True, nowait=True)
            )
        except OperationalError:
            return True
    return False


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.parametrize("distinct", [False, True])
@pytest.mark.usefixtures("in_experiment_directory")
def test_balanced_selection_skips_nodes_being_given_out_concurrently(
    db_session, participant, distinct
):
    exp = get_experiment()
    trial_maker = static_trial_maker(
        target_trials_per_node=None,
        max_trials_per_participant=None,
        node_order="balanced",
    )
    if distinct:
        # Postgres cannot row-lock a DISTINCT query directly.
        trial_maker.filter_nodes_query = lambda query, *args: query.distinct()
    networks = networks_in_blocks(
        trial_maker, participant, ["default"] * 2, network_class=StaticNetwork
    )
    least_used, other = (network.head for network in networks)
    add_trial(GrowthQueryStaticTrial, other, new_participant())
    db.session.commit()

    with db.engine.connect() as concurrent, concurrent.begin():
        concurrent.execute(
            select(Node.id)
            .where(Node.id == least_used.id)
            .with_for_update(key_share=True)
        )
        selection = trial_maker._select_trial_node(participant, exp)
        assert selection.value.id == other.id
        db.session.rollback()

        concurrent.execute(
            select(Node.id).where(Node.id == other.id).with_for_update(key_share=True)
        )
        selection = trial_maker._select_trial_node(participant, exp)
        assert selection.value.id == least_used.id
        db.session.rollback()

    selection = trial_maker._select_trial_node(participant, exp)
    assert selection.value.id == least_used.id
    assert _locked_elsewhere(least_used)
    assert not _locked_elsewhere(other)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_custom_priority_is_not_overridden_by_concurrent_selections(
    db_session, participant
):
    exp = get_experiment()
    trial_maker = static_trial_maker(
        target_trials_per_node=None,
        max_trials_per_participant=None,
        node_order="balanced",
    )
    networks = networks_in_blocks(
        trial_maker, participant, ["default"] * 2, network_class=StaticNetwork
    )
    preferred = networks[1].head
    add_trial(GrowthQueryStaticTrial, preferred, new_participant())
    db.session.commit()
    trial_maker.node_priority = lambda *args: (Node.id == preferred.id).desc()

    with db.engine.connect() as concurrent, concurrent.begin():
        concurrent.execute(
            select(Node.id).where(Node.id == preferred.id).with_for_update()
        )
        selection = trial_maker._select_trial_node(participant, exp)
        assert selection.value.id == preferred.id
        db.session.rollback()


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_balanced_selection_ignores_failed_and_repeat_trials(db_session, participant):
    exp = get_experiment()
    trial_maker = static_trial_maker(
        target_trials_per_node=None,
        max_trials_per_participant=None,
        node_order="balanced",
    )
    networks = networks_in_blocks(
        trial_maker, participant, ["default"] * 2, network_class=StaticNetwork
    )
    least_used, other = (network.head for network in networks)
    for node, n_viable in [(least_used, 1), (other, 2)]:
        for _ in range(n_viable):
            add_trial(GrowthQueryStaticTrial, node, new_participant())
    add_trial(GrowthQueryStaticTrial, least_used, new_participant(), failed=True)
    repeat = add_trial(GrowthQueryStaticTrial, least_used, new_participant())
    repeat.is_repeat_trial = True
    db.session.flush()

    assert trial_maker._select_trial_node(participant, exp).value.id == least_used.id


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_viable_trial_counts_use_index_only_scan(db_session, participant):
    """Balanced selection counts trials per candidate node, so it must use an index."""
    trial_maker = static_trial_maker(target_trials_per_node=None)
    network = create_chain_network(
        trial_maker, get_experiment(), network_class=StaticNetwork
    )
    add_trial(GrowthQueryStaticTrial, network.head, participant)
    db.session.commit()
    with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as con:
        # Marks the trial pages all-visible, as autovacuum does in production.
        con.execute(text("VACUUM ANALYZE trial"))

    query = select(TrialNode.id, TrialNode.n_viable_trials)
    sql = str(query.compile(db.engine, compile_kwargs={"literal_binds": True}))
    for scan in ("seqscan", "bitmapscan"):
        db.session.execute(text(f"SET LOCAL enable_{scan} = off"))
    plan = "\n".join(db.session.execute(text(f"EXPLAIN {sql}")).scalars())
    db.session.rollback()

    assert "Index Only Scan using ix_trial_viable_node_id on trial" in plan, plan


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_create_and_rate_phase_queries_are_bounded(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker()
    networks = [create_chain_network(trial_maker, exp) for _ in range(20)]
    add_trial(GrowthQueryTrial, networks[0].head, participant, finalized=True)
    add_trial(GrowthQueryTrial, networks[0].head, participant, finalized=False)
    add_trial(GrowthQueryTrial, networks[1].head, participant, finalized=True)
    add_trial(GrowthQueryTrial, networks[1].head, participant, finalized=True)

    create_and_rate = object.__new__(CreateAndRateTrialMakerMixin)
    create_and_rate.creator_class = GrowthQueryTrial
    create_and_rate.rater_class = object()
    create_and_rate.n_creators = 2
    create_and_rate.wait_for_networks = False

    with assert_query_count(min_queries=2, max_queries=2):
        phases = create_and_rate.get_creation_phases(
            [network.head for network in networks]
        )

    assert phases[networks[0].head.id] == create_and_rate.WAITING_FOR_CREATORS
    assert phases[networks[1].head.id] == create_and_rate.READY_FOR_RATERS
    assert phases[networks[2].head.id] == create_and_rate.NEEDS_CREATORS

    with pytest.raises(CreateAndRateAssignmentPending, match="exit"):
        create_and_rate.get_trial_class(networks[0].head, participant, exp)
    assert (
        create_and_rate.get_trial_class(networks[1].head, participant, exp)
        is create_and_rate.rater_class
    )
    assert (
        create_and_rate.get_trial_class(networks[2].head, participant, exp)
        is create_and_rate.creator_class
    )


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_performance_check_filters_trials_by_maker_in_sql(db_session, participant):
    exp = get_experiment()
    selected_maker = chain_trial_maker(id_="selected_performance")
    other_maker = chain_trial_maker(id_="other_performance")
    selected_network = create_chain_network(selected_maker, exp)
    other_network = create_chain_network(other_maker, exp)
    selected_trials = [
        add_trial(GrowthQueryTrial, selected_network.head, participant)
        for _ in range(2)
    ]
    for _ in range(20):
        add_trial(GrowthQueryTrial, other_network.head, participant)

    with assert_query_count(min_queries=1, max_queries=1) as profiler:
        trials = selected_maker.get_participant_trials(participant)

    # The other trial maker's rows must be excluded by the database rather than
    # hydrated and discarded, and the result must keep a deterministic order.
    assert trials == selected_trials
    statement = profiler.get_stats(top_n=None)[0].statement.lower()
    where_clause = statement.partition(" where ")[2].partition(" order by ")[0]
    assert "participant_id" in where_clause
    assert "trial_maker_id" in where_clause
    assert "order by" in statement


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_ready_to_grow_query_uses_live_trial_state(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker()
    ready_network = create_chain_network(trial_maker, exp)
    pending_network = create_chain_network(trial_maker, exp)

    add_trial(GrowthQueryTrial, ready_network.head, participant, finalized=True)
    add_trial(GrowthQueryTrial, pending_network.head, participant, finalized=False)
    db.session.commit()

    ready_ids = {n.id for n in trial_maker.get_networks_ready_to_grow()}

    assert ready_network.id in ready_ids
    assert pending_network.id not in ready_ids


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_can_spawn_excludes_static_networks_from_growth(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker()
    network = create_chain_network(trial_maker, exp, network_class=StaticNetwork)
    add_trial(GrowthQueryTrial, network.head, participant, finalized=True)
    db.session.commit()

    assert network.head.can_spawn is False
    assert trial_maker.get_networks_ready_to_grow() == []


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_grow_network_uses_live_readiness_not_cached_flag(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker()
    network = create_chain_network(trial_maker, exp)
    add_trial(GrowthQueryTrial, network.head, participant, answer={"x": 1})
    db.session.commit()

    assert trial_maker.grow_network(network, exp) is True
    assert network.head.degree == 1


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_cascade_reopens_chain_at_last_surviving_node(db_session, participant):
    exp = get_experiment()
    maker = chain_trial_maker()
    network = create_chain_network(maker, exp)
    start = network.head
    first = add_trial(
        GrowthQueryTrial, start, participant, answer=1, propagate_failure=True
    )
    assert maker.grow_network(network, exp)
    add_trial(GrowthQueryTrial, network.head, participant, answer=2)
    assert maker.grow_network(network, exp) and network.full
    first.fail(reason="invalid response")
    replacement = new_participant()
    initialize_trial_maker_state(maker, replacement)
    trial, status = maker.prepare_trial(exp, replacement)
    assert status == "available" and trial.node == start
    trial.answer = 3
    trial.complete = trial.finalized = True
    assert maker.grow_network(network, exp)
    assert network.head.definition == {"x": 3} and not network.full
    assert maker.n_trials_still_required == 1


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_failing_the_final_node_reopens_the_chain(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker(max_nodes_per_chain=1)
    network = create_chain_network(trial_maker, exp)
    add_trial(GrowthQueryTrial, network.head, participant, answer={"x": 1})
    db.session.commit()
    assert trial_maker.grow_network(network, exp) is True
    assert network.full

    network.head.fail(reason="test")

    assert not network.full
    assert trial_maker.grow_network(network, exp) is True
    assert network.full and network.head.degree == 1


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_node_grown_from_an_expired_network_uses_its_seed(db_session):
    """Refreshing the network autoflushes the new node, which fills in the
    column default ``definition={}``; that must not count as a definition."""
    exp = get_experiment()
    network = create_chain_network(chain_trial_maker(), exp)
    head = network.head
    db.session.commit()

    node = GrowthQueryNode(seed={"x": 5}, parent=head, network=network, experiment=exp)

    assert node.definition == {"x": 5}


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_ready_to_spawn_access_has_migration_error(db_session):
    exp = get_experiment()
    trial_maker = chain_trial_maker()
    network = create_chain_network(trial_maker, exp)

    with pytest.raises(AttributeError, match="ready_to_spawn has been removed"):
        network.ready_to_spawn

    with pytest.raises(AttributeError, match="check_ready_to_spawn"):
        network.head.check_ready_to_spawn()


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_assignment_returned_does_not_fail_within_chain_start_node(
    db_session, participant
):
    exp = get_experiment()
    within_maker = chain_trial_maker(
        id_="within_growth",
        chain_type="within",
        chains_per_participant=1,
        chains_per_experiment=None,
        recruit_mode="n_participants",
        target_n_participants=1,
    )
    network = within_maker.create_network(
        exp, participant=participant, id_within_participant=0
    )
    start_node = network.head
    assert start_node.degree == 0
    assert start_node.participant_id == participant.id

    completed = add_trial(GrowthQueryTrial, start_node, participant, finalized=True)
    incomplete = add_trial(GrowthQueryTrial, start_node, participant, finalized=False)
    db.session.commit()

    exp.assignment_returned(participant)
    db.session.commit()

    assert participant.failed
    assert "assignment_returned" in participant.failure_tags
    assert "premature_exit" in participant.failure_tags
    assert not network.failed
    assert not start_node.failed
    assert not completed.failed
    assert incomplete.failed


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_incomplete_trial_does_not_fail_child_node(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker()
    network = create_chain_network(trial_maker, exp)
    parent = network.head
    add_trial(GrowthQueryTrial, parent, participant, finalized=True)
    db.session.commit()

    assert trial_maker.grow_network(network, exp) is True
    child = network.head
    assert child.id != parent.id

    incomplete = add_trial(
        GrowthQueryTrial,
        parent,
        participant,
        finalized=False,
        propagate_failure=True,
    )
    incomplete.fail(reason="premature_exit")
    db.session.commit()

    assert incomplete.failed
    assert not incomplete.finalized
    assert not parent.failed
    assert not child.failed
    assert not network.failed


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_finalized_trial_fails_child_node(db_session, participant):
    exp = get_experiment()
    trial_maker = chain_trial_maker()
    network = create_chain_network(trial_maker, exp)
    parent = network.head
    finalized = add_trial(
        GrowthQueryTrial,
        parent,
        participant,
        finalized=True,
        propagate_failure=True,
    )
    db.session.commit()

    assert trial_maker.grow_network(network, exp) is True
    child = network.head
    assert child.id != parent.id

    finalized.fail(reason="performance_check")
    db.session.commit()

    assert finalized.failed
    assert child.failed
    assert not parent.failed
    assert not network.failed


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("chain_type", ["within", "across"])
def test_missing_recording_fails_only_its_trial_and_cannot_seed_growth(
    db_session, participant, tmp_path, chain_type
):
    from datetime import timedelta

    from psynet.asset import LocalStorage
    from psynet.media_upload import _expire_recordings, _reserve_recording, _utcnow
    from psynet.timeline import Response

    exp = get_experiment()
    maker = chain_trial_maker(
        chain_type=chain_type,
        chains_per_participant=1 if chain_type == "within" else None,
        chains_per_experiment=None if chain_type == "within" else 1,
        recruit_mode="n_participants",
        target_n_participants=1,
    )
    network = create_chain_network(
        maker, exp, participant=participant if chain_type == "within" else None
    )
    earlier = add_trial(
        GrowthQueryTrial,
        network.head,
        participant,
        finalized=True,
        answer="saved answer",
    )
    assert maker.grow_network(network, exp)
    affected = add_trial(
        GrowthQueryTrial,
        network.head,
        participant,
        finalized=False,
        propagate_failure=True,
    )
    affected.complete = True
    response = Response(participant=participant, label="video", page_type="ModularPage")
    response.successful_validation = True
    asset, _ = _reserve_recording(
        response=response,
        parent=affected,
        page_uuid="missing-video",
        source="camera",
        local_key="video",
        storage=LocalStorage(str(tmp_path)),
    )
    asset.upload_deadline = _utcnow() - timedelta(seconds=1)
    affected_id, earlier_id, network_id, participant_id = (
        affected.id,
        earlier.id,
        network.id,
        participant.id,
    )
    db.session.commit()
    _expire_recordings()
    affected = db.session.get(GrowthQueryTrial, affected_id)
    earlier = db.session.get(GrowthQueryTrial, earlier_id)
    network = db.session.get(ChainNetwork, network_id)
    assert affected.failed and not affected.finalized
    assert affected.failed_reason == "recording_upload_timeout"
    assert earlier.finalized and not earlier.failed
    assert earlier.answer == "saved answer"
    assert not db.session.get(Participant, participant_id).failed
    assert not network.failed
    assert not maker.grow_network(network, exp)
    died_at = affected.time_of_death
    _expire_recordings()
    assert db.session.get(GrowthQueryTrial, affected_id).time_of_death == died_at


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("chain_type", ["within", "across"])
@pytest.mark.parametrize("reason", ["recording_upload_timeout", "analysis"])
def test_recording_failure_prevents_same_participant_reassignment(
    db_session, participant, chain_type, reason
):
    exp = get_experiment()
    maker = chain_trial_maker(
        chain_type=chain_type,
        chains_per_participant=1 if chain_type == "within" else None,
        chains_per_experiment=None if chain_type == "within" else 1,
        recruit_mode="n_participants",
        target_n_participants=1,
        max_trials_per_participant=10,
        allow_revisiting_networks_in_across_chains=True,
    )
    network = create_chain_network(
        maker, exp, participant=participant if chain_type == "within" else None
    )
    initialize_trial_maker_state(maker, participant)
    trial = add_trial(GrowthQueryTrial, network.head, participant, finalized=False)
    trial.complete = True
    trial.fail(reason=reason)
    db.session.flush()

    eligible = maker.find_chains(participant, exp)
    if reason == "recording_upload_timeout":
        assert eligible == []
    else:
        assert [chain.id for chain in eligible] == [network.id]

    if chain_type == "across":
        other = Participant(
            experiment=exp,
            recruiter_id="hotair",
            worker_id=str(uuid.uuid4()),
            hit_id=str(uuid.uuid4()),
            assignment_id=str(uuid.uuid4()),
            mode="debug",
        )
        db.session.add(other)
        db.session.flush()
        initialize_trial_maker_state(maker, other)
        assert [chain.id for chain in maker.find_chains(other, exp)] == [network.id]


def graph_trial_maker():
    return make_graph_trial_maker(
        {
            "vertices": [1, 2, 3],
            "edges": [
                {"origin": 1, "target": 3},
                {"origin": 2, "target": 3},
            ],
        }
    )


def make_graph_trial_maker(
    network_structure, maker_class=GrowthQueryGraphTrialMaker, **kwargs
):
    args = dict(
        id_="graph_growth_query",
        node_class=GrowthQueryGraphNode,
        trial_class=GrowthQueryGraphTrial,
        network_structure=network_structure,
        chain_type="across",
        expected_trials_per_participant=1,
        max_trials_per_participant=1,
        chains_per_participant=None,
        trials_per_node=1,
        check_performance_at_end=False,
        check_performance_every_trial=False,
        recruit_mode="n_trials",
        target_n_participants=None,
        n_generations=2,
    )
    return maker_class(**{**args, **kwargs})


class PlannedGraphTrialMaker(GrowthQueryGraphTrialMaker):
    changes = {}

    def plan_generation(self, experiment, population, generation):
        self.planned.append(generation)
        return self.changes.get(generation)


def graph_networks(trial_maker):
    return {
        network.vertex_id: network
        for network in GraphChainNetwork.query.filter_by(
            trial_maker_id=trial_maker.id
        ).all()
    }


def finish_heads(trial_maker, participant, vertex_ids):
    networks = graph_networks(trial_maker)
    for vertex_id in vertex_ids:
        add_trial(GrowthQueryGraphTrial, networks[vertex_id].head, participant)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_growth_respects_custom_seed_bundle(db_session, participant):
    class CustomMaker(GrowthQueryGraphTrialMaker):
        def create_seed_bundle(self, head, experiment, participant):
            bundle = super().create_seed_bundle(head, experiment, participant)
            bundle[0]["content"] = "custom"
            return bundle

    maker = make_graph_trial_maker(ring(2), maker_class=CustomMaker)
    maker.create_networks_across(get_experiment())
    finish_heads(maker, participant, [0, 1])
    network = graph_networks(maker)[0]
    assert maker.call_grow_network(network, check_readiness=False)
    assert network.head.own_content == "custom"
    assert network.head.incoming_vertex_ids == [1]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_manual_growth_uses_the_planned_edges(db_session, participant, monkeypatch):
    exp = get_experiment()
    maker = make_graph_trial_maker(
        {"vertices": [0, 1], "edges": []}, maker_class=PlannedGraphTrialMaker
    )
    maker.planned = []
    maker.changes = {1: {"add_edges": [{"origin": 0, "target": 1}]}}
    maker.create_networks_across(exp)
    finish_heads(maker, participant, [0, 1])
    target = graph_networks(maker)[1]
    incoming = target.head.get_incoming_nodes

    def plan_after_read():
        sources = incoming()
        maker.prepare_to_grow(exp)
        return sources

    # Simulate the poller committing a plan just after a premature read.
    with monkeypatch.context() as patch:
        patch.setattr(target.head, "get_incoming_nodes", plan_after_read)
        assert not maker.grow_network(target, exp, check_readiness=False)
    maker.prepare_to_grow(exp)
    assert maker.grow_network(target, exp, check_readiness=False)
    assert target.head.incoming_contents == {0: 1}


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("change", ["advance", "fail"])
def test_growth_retries_when_an_incoming_chain_changes(
    db_session, participant, monkeypatch, change
):
    exp = get_experiment()
    maker = make_graph_trial_maker(
        {"vertices": [0, 1], "edges": [{"origin": 0, "target": 1}]}
    )
    maker.create_networks_across(exp)
    finish_heads(maker, participant, [0, 1])
    networks = graph_networks(maker)
    source, target = networks[0], networks[1]
    if change == "advance":
        assert maker.grow_network(target, exp, check_readiness=False)
        finish_heads(maker, participant, [1])
    maker.prepare_to_grow(exp)
    incoming = target.head.get_incoming_nodes

    def change_after_read():
        nodes = incoming()
        monkeypatch.setattr(target.head, "get_incoming_nodes", incoming)
        if change == "fail":
            source.fail()
        else:
            assert maker.grow_network(source, exp)
            add_trial(maker.trial_class, source.head, participant, answer=42)
            maker.prepare_to_grow(exp)
        return nodes

    monkeypatch.setattr(target.head, "get_incoming_nodes", change_after_read)
    assert not maker.grow_network(target, exp, check_readiness=change == "fail")
    assert maker.grow_network(target, exp)
    assert target.head.incoming_contents == ({} if change == "fail" else {0: 42})


def poll_growth(trial_maker):
    """Do what the growth poller does for one trial maker."""
    trial_maker.prepare_to_grow(get_experiment())
    for network in trial_maker.get_networks_ready_to_grow():
        trial_maker.call_grow_network(network, check_readiness=False)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_topology_is_stored_in_normalized_tables(db_session):
    trial_maker = graph_trial_maker()
    trial_maker.create_networks_across(get_experiment())

    assert GraphChainVertex.query.filter_by(trial_maker_id=trial_maker.id).count() == 3
    assert GraphChainEdge.query.filter_by(trial_maker_id=trial_maker.id).count() == 2

    network = GraphChainNetwork.query.filter_by(
        trial_maker_id=trial_maker.id, vertex_id=3
    ).one()
    assert network.incoming_vertex_ids == [1, 2]
    assert network.outgoing_vertex_ids == []


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_readiness_waits_for_all_incoming_heads(db_session, participant):
    trial_maker = graph_trial_maker()
    trial_maker.create_networks_across(get_experiment())
    networks = {
        n.vertex_id: n
        for n in GraphChainNetwork.query.filter_by(trial_maker_id=trial_maker.id).all()
    }

    add_trial(GrowthQueryGraphTrial, networks[3].head, participant, finalized=True)
    db.session.commit()
    trial_maker.prepare_to_grow(get_experiment())
    ready_ids = {n.id for n in trial_maker.get_networks_ready_to_grow()}
    assert networks[3].id not in ready_ids

    add_trial(GrowthQueryGraphTrial, networks[1].head, participant, finalized=True)
    db.session.commit()
    trial_maker.prepare_to_grow(get_experiment())
    ready_ids = {n.id for n in trial_maker.get_networks_ready_to_grow()}
    assert networks[3].id not in ready_ids

    add_trial(GrowthQueryGraphTrial, networks[2].head, participant, finalized=True)
    db.session.commit()
    trial_maker.prepare_to_grow(get_experiment())
    ready_ids = {n.id for n in trial_maker.get_networks_ready_to_grow()}
    assert networks[3].id in ready_ids


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_failed_source_chain_does_not_block_its_targets(db_session, participant):
    trial_maker = graph_trial_maker()
    trial_maker.create_networks_across(get_experiment())
    networks = graph_networks(trial_maker)

    networks[1].fail(reason="test")
    for vertex_id in [2, 3]:
        add_trial(
            GrowthQueryGraphTrial, networks[vertex_id].head, participant, finalized=True
        )
    db.session.commit()
    trial_maker.prepare_to_grow(get_experiment())

    ready_ids = {n.id for n in trial_maker.get_networks_ready_to_grow()}
    assert networks[3].id in ready_ids
    trial_maker.grow_network(networks[3], get_experiment())
    assert list(networks[3].head.incoming_contents) == [2]


def team_repeat_maker(n_rounds, members):
    maker = make_graph_trial_maker(
        ring(n_rounds),
        node_class=CountingGraphNode,
        n_generations=1,
        sync_group_type="society",
        trials_per_node=None,
        groups_per_node=1,
        max_trials_per_participant=n_rounds,
        n_repeat_trials=n_rounds,
    )
    maker.create_networks_across(get_experiment())
    for member in members:
        initialize_trial_maker_state(maker, member)
        member.module_state.trial_maker_initialized = True
    return maker


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_failing_a_team_repeat_does_not_mark_the_original_output(db_session):
    members = [new_participant(), new_participant()]
    maker = team_repeat_maker(1, members)
    group = holders_group(members)
    group.leader = members[0]
    play_round(maker, group, members)
    originals = [p.current_trial for p in members]
    poll_growth(maker)
    child = graph_networks(maker)[0].head
    assert child.degree == 1

    play_round(maker, group, members)
    members[1].current_trial.fail(reason="invalid repeat")
    assert not child.parent.output_includes_failed_trial
    assert not child.made_from_failed_trial
    for member, original in zip(members, originals):
        assert member.current_trial.is_repeat_trial
        assert member.current_trial.parent_trial == original
    assert play_round(maker, group, members) == {}
    assert all(p.trial_status == "exit" for p in members)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("join_after", [1, 2, 3])
def test_team_repeats_only_rounds_shared_with_a_newcomer(db_session, join_after):
    a, b = new_participant(), new_participant()
    maker = team_repeat_maker(2, [a, b])
    group = holders_group([a])
    group.leader = a
    # The first two rounds are originals, the third is already a repeat.
    for _ in range(join_after):
        assert play_round(maker, group, [a])
    group.add_participant(b)
    if join_after == 1:  # Only the second round is shared.
        play_round(maker, group, [a, b])
        second = a.current_trial
        play_round(maker, group, [a, b])
        assert a.current_trial.parent_trial == second
        assert b.current_trial.parent_trial.group_round == second.group_round
    assert play_round(maker, group, [a, b]) == {}
    assert a.trial_status == b.trial_status == "exit"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_trial_failing_after_growth_marks_instead_of_remaking(
    db_session, participant
):
    trial_maker = graph_trial_maker()
    trial_maker.create_networks_across(get_experiment())
    networks = graph_networks(trial_maker)

    def answer(vertex_id):
        node = networks[vertex_id].head
        return add_trial(GrowthQueryGraphTrial, node, participant, answer=vertex_id)

    failing = answer(1)
    answer(3)
    db.session.commit()
    poll_growth(trial_maker)
    child = networks[1].head
    assert child.degree == 1 and networks[3].head.degree == 0

    failing.fail(reason="test")
    # Vertex 3's next node is made later, from vertex 1's marked output.
    answer(2)
    db.session.commit()
    poll_growth(trial_maker)

    assert networks[1].head is child and not child.failed
    assert child.made_from_failed_trial
    assert networks[3].head.made_from_failed_trial
    assert not networks[2].head.made_from_failed_trial
    assert networks[3].head.incoming_contents == {1: 1, 2: 2}
    assert networks[3].head.incoming_nodes[1] is failing.node


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_node_whose_output_was_read_grows_despite_a_failed_trial(
    db_session, participant
):
    trial_maker = make_graph_trial_maker(
        {"vertices": [1, 2], "edges": [{"origin": 1, "target": 2}]}
    )
    trial_maker.create_networks_across(get_experiment())
    networks = graph_networks(trial_maker)
    failing = add_trial(GrowthQueryGraphTrial, networks[1].head, participant)
    add_trial(GrowthQueryGraphTrial, networks[2].head, participant)
    # Vertex 2 grows first, reading vertex 1's output.
    trial_maker.call_grow_network(networks[2], check_readiness=False)

    failing.fail(reason="test")
    # The output stays, so vertex 1 needs no new answer.
    assert trial_maker.network_is_ready_to_grow(networks[1])


class PopulationsTrialMaker(GrowthQueryGraphTrialMaker):
    def plan_generation(self, experiment, population, generation):
        self.planned.append((population.label, generation))


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_populations_grow_and_plan_independently(db_session, participant):
    structure = {"vertices": [1, 2], "edges": [{"origin": 1, "target": 2}]}
    trial_maker = make_graph_trial_maker(
        [{**structure, "label": "a"}, {**structure, "label": "b"}],
        maker_class=PopulationsTrialMaker,
    )
    trial_maker.planned = []
    trial_maker.create_networks_across(get_experiment())
    networks = {
        (n.population, n.vertex_id): n
        for n in GraphChainNetwork.query.filter_by(trial_maker_id=trial_maker.id)
    }
    for vertex_id in [1, 2]:
        add_trial(
            GrowthQueryGraphTrial,
            networks[(0, vertex_id)].head,
            participant,
            answer=f"population 0, vertex {vertex_id}",
        )
    db.session.commit()

    poll_growth(trial_maker)

    assert trial_maker.planned == [("a", 1)]
    assert networks[(1, 2)].head.degree == 0
    assert networks[(1, 2)].head.population_label == "b"
    assert networks[(0, 2)].head.incoming_contents == {1: "population 0, vertex 1"}
    assert set(trial_maker.get_nodes(1, population=0)) == {1, 2}
    assert trial_maker.get_nodes(1, population=trial_maker.populations[1]) == {}
    with pytest.raises(ValueError, match="say which with population="):
        trial_maker.get_nodes(1)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_final_nodes_do_not_wait_for_planning(db_session, participant):
    trial_maker = make_graph_trial_maker(
        graph_trial_maker().network_structure,
        maker_class=PopulationsTrialMaker,
        n_generations=1,
    )
    trial_maker.planned = []
    trial_maker.create_networks_across(get_experiment())
    finish_heads(trial_maker, participant, [1, 2, 3])
    db.session.commit()

    trial_maker.prepare_to_grow(get_experiment())
    assert trial_maker.planned == []
    assert len(trial_maker.get_networks_ready_to_grow()) == 3


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("stay", [True, False])
def test_graph_participants_stay_in_their_first_population(
    db_session, participant, stay
):
    structure = {"vertices": [1, 2], "edges": []}
    trial_maker = make_graph_trial_maker(
        [structure, structure],
        stay_in_population=stay,
        max_trials_per_participant=None,
    )
    trial_maker.create_networks_across(get_experiment())
    initialize_trial_maker_state(trial_maker, participant)
    first = GraphChainNetwork.query.filter_by(
        trial_maker_id=trial_maker.id, population=1, vertex_id=1
    ).one()
    # A trial from an earlier run, which this run's module state doesn't list.
    add_trial(GrowthQueryGraphTrial, first.head, participant)

    chains = trial_maker.find_chains(participant, get_experiment())

    assert {chain.population for chain in chains} == ({1} if stay else {0, 1})


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_regrouping_respects_each_members_population(db_session, participant):
    exp = get_experiment()
    maker = make_graph_trial_maker(
        [ring(2), ring(2)], sync_group_type="society", trials_per_node=None
    )
    maker.create_networks_across(exp)
    initialize_trial_maker_state(maker, participant)
    follower = new_participant()
    add_trial(GrowthQueryGraphTrial, maker.get_nodes(0, 1)[0], follower)
    holders_group([participant, follower])
    assert {n.population for n in maker.find_chains(participant, exp)} == {1}
    add_trial(GrowthQueryGraphTrial, maker.get_nodes(0, 0)[0], participant)
    assert not maker.find_chains(participant, exp)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_n_generations_replaces_max_nodes_per_chain(db_session):
    structure = graph_trial_maker().network_structure
    with pytest.warns(DeprecationWarning, match="n_generations"):
        trial_maker = make_graph_trial_maker(
            structure, n_generations=None, max_nodes_per_chain=3
        )
    assert trial_maker.n_generations == 3
    with pytest.raises(ValueError, match="needs n_generations"):
        make_graph_trial_maker(structure, n_generations=None)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_node_output_is_the_same_for_every_reader(db_session, participant):
    trial_maker = make_graph_trial_maker(
        graph_trial_maker().network_structure, node_class=CountingGraphNode
    )
    trial_maker.create_networks_across(get_experiment())
    networks = graph_networks(trial_maker)
    finish_heads(trial_maker, participant, [1, 2, 3])
    db.session.commit()

    before = CountingGraphNode.n_calls
    poll_growth(trial_maker)
    assert CountingGraphNode.n_calls == before + 3
    assert networks[1].head.degree == networks[3].head.degree == 1
    assert networks[1].head.own_content == networks[3].head.incoming_contents[1]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_finalization_fast_path_is_scoped(db_session, participant, monkeypatch):
    trial_maker = make_graph_trial_maker(
        {
            "vertices": [1, 2, 3, 4],
            "edges": [
                {"origin": 1, "target": 2},
                {"origin": 1, "target": 3},
                {"origin": 4, "target": 3},
            ],
        }
    )
    get_experiment().timeline.trial_makers[trial_maker.id] = trial_maker
    trial_maker.create_networks_across(get_experiment())
    networks = {
        n.vertex_id: n
        for n in GraphChainNetwork.query.filter_by(trial_maker_id=trial_maker.id).all()
    }
    trial = add_trial(
        GrowthQueryGraphTrial, networks[1].head, participant, finalized=False
    )
    trial.answer = 1
    trial.complete = True

    checked_network_ids = []

    def fake_get_networks_ready_to_grow(self, network_ids=None):
        checked_network_ids.append(set(network_ids))
        return []

    monkeypatch.setattr(
        GrowthQueryGraphTrialMaker,
        "get_networks_ready_to_grow",
        fake_get_networks_ready_to_grow,
    )

    trial.on_finalized()

    # Vertex 4's chain doesn't depend on vertex 1.
    assert checked_network_ids == [{networks[v].id for v in [1, 2, 3]}]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_growth_processes_ready_cycle_as_one_wave(db_session, participant):
    trial_maker = make_graph_trial_maker(
        {
            "vertices": [1, 2, 3],
            "edges": [
                {"origin": 1, "target": 2},
                {"origin": 2, "target": 1},
                {"origin": 2, "target": 3},
                {"origin": 3, "target": 2},
            ],
        }
    )
    trial_maker.create_networks_across(get_experiment())
    networks = GraphChainNetwork.query.filter_by(trial_maker_id=trial_maker.id).all()

    for network in networks:
        add_trial(GrowthQueryGraphTrial, network.head, participant, finalized=True)
    db.session.commit()
    trial_maker.prepare_to_grow(get_experiment())

    ready_networks = trial_maker.get_networks_ready_to_grow()
    assert {network.vertex_id for network in ready_networks} == {1, 2, 3}

    for network in ready_networks:
        trial_maker.call_grow_network(network, check_readiness=False)

    assert {network.head.degree for network in networks} == {1}


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_plan_generation_adds_and_removes_vertices(db_session, participant):
    trial_maker = make_graph_trial_maker(
        {
            "vertices": [1, 2, 3],
            "edges": [{"origin": 1, "target": 3}, {"origin": 2, "target": 3}],
        },
        maker_class=PlannedGraphTrialMaker,
        n_generations=3,
    )
    trial_maker.planned = []
    trial_maker.changes = {
        1: {
            "remove_vertices": [2],
            "add_vertices": [{"vertex_id": 4, "seed": None}],
            "add_edges": [{"origin": 1, "target": 4}, {"origin": 4, "target": 3}],
        }
    }
    trial_maker.create_networks_across(get_experiment())

    poll_growth(trial_maker)
    assert trial_maker.planned == []
    assert {n.head.degree for n in graph_networks(trial_maker).values()} == {0}

    finish_heads(trial_maker, participant, [1, 2, 3])
    poll_growth(trial_maker)
    networks = graph_networks(trial_maker)
    assert trial_maker.planned == [1]
    # Vertex 2 ends with a final node; its last trials still feed vertex 3.
    assert networks[2].full and networks[2].head.degree == 1
    assert networks[3].head.incoming_vertex_ids == [1, 2]
    # Vertex 4 starts at generation 1 from its seed and its neighbour's
    # generation-0 node.
    start = trial_maker.get_nodes(1)[4]
    assert start.own_content is None
    assert list(start.incoming_contents) == [1]
    # Vertex 2's final node isn't part of generation 1.
    assert set(trial_maker.get_nodes(1)) == {1, 3, 4}

    finish_heads(trial_maker, participant, [1, 3, 4])
    # Vertex 2's final node takes no trials, so the generation has finished.
    assert set(trial_maker.get_outputs(1)) == {1, 3, 4}
    poll_growth(trial_maker)
    networks = graph_networks(trial_maker)
    assert trial_maker.planned == [1, 2]
    assert networks[3].head.degree == 2
    assert networks[3].head.incoming_vertex_ids == [1, 4]
    assert trial_maker.get_network_structure(2)["vertices"] == [1, 3, 4]
    # Generations 0-2 take trials: vertex 2 took only one, vertex 4 two.
    assert {v: n.target_n_trials for v, n in networks.items()} == {
        1: 3,
        2: 1,
        3: 3,
        4: 2,
    }


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_dashboard_counts_teams(db_session, participant):
    maker = make_graph_trial_maker(
        ring(1), sync_group_type="main", groups_per_node=2, trials_per_node=None
    )
    maker.create_networks_across(get_experiment())
    node = maker.get_nodes(0)[0]
    # One finished team, and one with a member still answering.
    for group_id, done in [(1, True), (1, True), (2, True), (2, False)]:
        trial = add_trial(GrowthQueryGraphTrial, node, participant, finalized=done)
        trial.sync_group_id = group_id
    processing = add_trial(GrowthQueryGraphTrial, node, participant, finalized=False)
    processing.sync_group_id = 2
    processing.complete = True
    data = maker.dashboard_data()
    assert data["counts_groups"]
    (state,) = data["populations"][0]["nodes"]
    assert state["status"] == "collecting"
    assert state["trials"][-1]["status"] == "processing"
    assert state["n_completed_trials"] == state["n_pending_trials"] == 1
    assert state["target_n_trials"] == 2


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_dashboard_distinguishes_processing_and_failed_chains(db_session):
    maker = make_graph_trial_maker(ring(3))
    maker.create_networks_across(get_experiment())
    nodes = maker.get_nodes(0)
    nodes[0].async_on_deploy_requested = True
    nodes[1].network.async_post_grow_network_requested = True
    nodes[2].network.fail()
    states = maker.dashboard_data()["populations"][0]["nodes"]
    assert [s["status"] for s in states] == ["processing", "processing", "failed"]
    assert states[2]["network_failed"]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_dashboard_points_from_a_failed_node_to_the_one_replacing_it(
    db_session, participant
):
    """A pending repeat delays the replacement, so the page must lead there."""
    maker = make_graph_trial_maker(
        {"vertices": [1, 2], "edges": [{"origin": 1, "target": 2}]}, n_generations=4
    )
    maker.create_networks_across(get_experiment())
    first = graph_networks(maker)[1].head
    finish_heads(maker, participant, [1, 2])
    poll_growth(maker)
    repeat = add_trial(GrowthQueryGraphTrial, first, participant, finalized=False)
    repeat.is_repeat_trial = True
    graph_networks(maker)[1].head.fail("test")
    db.session.flush()
    poll_growth(maker)
    nodes = {
        (n["vertex_id"], n["generation"]): n
        for n in maker.dashboard_data()["populations"][0]["nodes"]
    }
    failed = nodes[1, 1]
    assert (failed["status"], failed["network_failed"]) == ("failed", False)
    assert failed["replaced_from_generation"] == 0
    assert nodes[1, 0]["waiting_for"]["repeats"] == 1


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_dashboard_survives_a_broken_summary(db_session, monkeypatch):
    """One warning per class, not a traceback per node on every refresh."""

    class Unprintable:
        def __str__(self):
            raise ValueError("no text")

    maker = make_graph_trial_maker({"vertices": [1, 2], "edges": []}, n_generations=2)
    maker.create_networks_across(get_experiment())
    monkeypatch.setattr(graph_chain, "_warned_classes", set())
    monkeypatch.setattr(
        maker.node_class, "dashboard_summary", lambda self: Unprintable()
    )
    for _ in range(2):
        nodes = maker.dashboard_data()["populations"][0]["nodes"]
        assert [n["summary"] for n in nodes] == [None, None]
    assert graph_chain._warned_classes == {maker.node_class}


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_dashboard_summarizes_earlier_nodes_only_once(
    db_session, participant, monkeypatch
):
    maker = make_graph_trial_maker({"vertices": [1, 2], "edges": []}, n_generations=2)
    maker.create_networks_across(get_experiment())
    finish_heads(maker, participant, [1])
    maker.prepare_to_grow(get_experiment())
    for network in maker.get_networks_ready_to_grow():
        maker.call_grow_network(network)
    db.session.commit()
    summarized = []

    def summary(node):
        summarized.append((node.network.vertex_id, node.degree))
        return f"content {node.degree}"

    monkeypatch.setattr(maker.node_class, "dashboard_summary", summary)
    first, second = (maker.dashboard_data()["populations"][0] for _ in range(2))
    assert first["nodes"] == second["nodes"]
    assert [n["summary"] for n in first["nodes"]] == [
        "content 0",
        "content 0",
        "content 1",
    ]
    assert first["nodes"][0]["trials"][0]["answer"] is not None
    # The heads can still change, so they are read again.
    assert sorted(summarized) == [(1, 0), (1, 1), (1, 1), (2, 0), (2, 0)]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_dashboard_data_explains_waiting(db_session, participant):
    trial_maker = make_graph_trial_maker(
        {"vertices": [1, 2], "edges": [{"origin": 2, "target": 1}]},
        maker_class=PlannedGraphTrialMaker,
    )
    trial_maker.planned = []
    trial_maker.changes = {
        1: {"add_vertices": [3], "add_edges": [{"origin": 2, "target": 3}]}
    }
    trial_maker.create_networks_across(get_experiment())

    def population():
        (data,) = graph_chain_dashboard_data(trial_maker)["populations"]
        return data

    def states():
        return {(n["vertex_id"], n["generation"]): n for n in population()["nodes"]}

    finish_heads(trial_maker, participant, [1])
    assert states()[2, 0]["status"] == "collecting"
    repeat = add_trial(
        GrowthQueryGraphTrial, trial_maker.get_nodes(0)[1], participant, finalized=False
    )
    repeat.is_repeat_trial = True
    blocked = states()[1, 0]
    assert blocked["status"] == "waiting" and blocked["waiting_for"]["repeats"] == 1
    assert blocked["trials"][-1]["is_repeat_trial"]
    assert blocked["n_completed_trials"] == 1 and not blocked["n_pending_trials"]
    repeat.complete = repeat.finalized = True
    assert states()[1, 0]["status"] == "waiting"
    assert states()[1, 0]["waiting_for"] == {
        "incoming": [2],
        "unplanned": True,
        "unscored": False,
        "round": False,
    }

    finish_heads(trial_maker, participant, [2])
    poll_growth(trial_maker)
    nodes = states()
    assert nodes[1, 0]["status"] == "complete"
    assert {nodes[v, 1]["status"] for v in [1, 2, 3]} == {"collecting"}
    data = population()
    assert data["planned_generations"] == [1]
    assert data["max_generation"] == 1

    failed_id = nodes[1, 1]["id"]
    trial_maker.get_nodes(1)[1].fail("test")
    poll_growth(trial_maker)
    shown = [
        n for n in population()["nodes"] if (n["vertex_id"], n["generation"]) == (1, 1)
    ]
    assert len(shown) == 1
    assert shown[0]["id"] != failed_id
    assert shown[0]["status"] == "collecting"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_dashboard_excludes_retired_vertices_from_planning(db_session, participant):
    maker = make_graph_trial_maker(
        {"vertices": [0, 1, 2], "edges": []},
        maker_class=PlannedGraphTrialMaker,
        n_generations=3,
    )
    maker.planned = []
    maker.changes = {1: {"remove_vertices": [0]}}
    maker.create_networks_across(get_experiment())
    finish_heads(maker, participant, [0, 1, 2])
    maker.prepare_to_grow(get_experiment())
    repeat = add_trial(
        GrowthQueryGraphTrial, maker.get_nodes(0)[0], participant, finalized=False
    )
    repeat.is_repeat_trial = True
    poll_growth(maker)
    finish_heads(maker, participant, [1])
    poll_growth(maker)
    (population,) = maker.dashboard_data()["populations"]
    assert population["unfinished_vertices"] == {1: [2]}
    finish_heads(maker, participant, [2])
    poll_growth(maker)
    assert maker.planned == [1, 2] and not repeat.finalized


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_waits_for_an_incoming_vertex_that_has_not_started(
    db_session, participant
):
    maker = make_graph_trial_maker(
        {"vertices": [1, 2], "edges": []},
        maker_class=PlannedGraphTrialMaker,
        wait_for_previous_generation=False,
    )
    maker.planned = []
    maker.changes = {
        1: {
            "add_vertices": [3],
            "add_edges": [{"origin": 1, "target": 3}, {"origin": 3, "target": 2}],
        }
    }
    maker.create_networks_across(get_experiment())
    # Vertex 2 reaches generation 1 before vertex 3 can start from vertex 1.
    finish_heads(maker, participant, [2])
    poll_growth(maker)
    assert 3 not in graph_networks(maker)
    finish_heads(maker, participant, [2])
    maker.prepare_to_grow(get_experiment())
    assert not maker.get_networks_ready_to_grow()

    finish_heads(maker, participant, [1])
    poll_growth(maker)
    finish_heads(maker, participant, [3])
    poll_growth(maker)
    assert graph_networks(maker)[2].head.incoming_vertex_ids == [3]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_wait_for_previous_generation(db_session, participant):
    # Overriding plan_generation waits for the whole previous generation by default.
    trial_maker = make_graph_trial_maker(
        {"vertices": [1, 2], "edges": []}, maker_class=PlannedGraphTrialMaker
    )
    trial_maker.planned = []
    trial_maker.create_networks_across(get_experiment())

    finish_heads(trial_maker, participant, [1])
    poll_growth(trial_maker)
    assert trial_maker.planned == []
    assert graph_networks(trial_maker)[1].head.degree == 0

    finish_heads(trial_maker, participant, [2])
    poll_growth(trial_maker)
    assert trial_maker.planned == [1]
    assert {n.head.degree for n in graph_networks(trial_maker).values()} == {1}


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_plan_can_remove_a_vertex_and_its_edge(db_session, participant):
    trial_maker = make_graph_trial_maker(
        {
            "vertices": [1, 2, 3],
            "edges": [{"origin": 1, "target": 3}, {"origin": 2, "target": 3}],
        },
        maker_class=PlannedGraphTrialMaker,
    )
    trial_maker.planned = []
    trial_maker.changes = {
        1: {"remove_vertices": [2], "remove_edges": [{"origin": 2, "target": 3}]}
    }
    trial_maker.create_networks_across(get_experiment())
    finish_heads(trial_maker, participant, [1, 2, 3])
    poll_growth(trial_maker)

    # Cutting the edge too stops vertex 2's last answer reaching vertex 3.
    assert graph_networks(trial_maker)[3].head.incoming_vertex_ids == [1]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_invalid_plan_holds_back_only_its_population(
    db_session, participant, caplog
):
    class OneInvalidPlan(GrowthQueryGraphTrialMaker):
        def plan_generation(self, experiment, population, generation):
            return {"add_vertices": [2]} if population.label == "bad" else None

    trial_maker = make_graph_trial_maker(
        [
            {"vertices": [1], "edges": [], "label": "good"},
            {"vertices": [2], "edges": [], "label": "bad"},
        ],
        maker_class=OneInvalidPlan,
    )
    trial_maker.create_networks_across(get_experiment())
    finish_heads(trial_maker, participant, [1, 2])

    n_errors = ErrorRecord.query.count()
    trial_maker.prepare_to_grow(get_experiment())
    db.session.commit()
    trial_maker.prepare_to_grow(get_experiment())

    planned = GraphChainGeneration.query.filter_by(trial_maker_id=trial_maker.id)
    assert [g.population for g in planned] == [0]
    assert "can't be reused" in caplog.text
    # Recorded for the dashboard once, not on every poll.
    assert ErrorRecord.query.count() == n_errors + 1


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_output_counts_as_answered_after_its_trial_fails(
    db_session, participant, monkeypatch
):
    trial_maker = make_graph_trial_maker(
        {"vertices": [1], "edges": []}, wait_for_previous_generation=True
    )
    monkeypatch.setattr("psynet.experiment.get_trial_maker", lambda _: trial_maker)
    trial_maker.create_networks_across(get_experiment())
    (network,) = graph_networks(trial_maker).values()
    required = network.n_trials_still_required
    trial = add_trial(GrowthQueryGraphTrial, network.head, participant)
    output = trial_maker._node_output(network.head, get_experiment(), None)
    trial.fail(reason="late failure")
    add_trial(GrowthQueryGraphTrial, network.head, new_participant(), finalized=False)
    db.session.flush()

    assert network.head.has_output
    assert network.n_trials_still_required == required - 1
    assert trial_maker.n_trials_still_required == required - 1
    # Its output is final: an unfinished trial doesn't hold it back, and
    # nobody else is given the node.
    assert trial_maker.get_outputs(0) == {1: output}
    assert not trial_maker._claim_node_capacity(network.head)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_cannot_freeze_a_partial_output(db_session, participant):
    maker = make_graph_trial_maker(ring(1), trials_per_node=2)
    exp = get_experiment()
    exp.timeline.trial_makers[maker.id] = maker
    maker.create_networks_across(exp)
    node = maker.get_nodes(0)[0]
    add_trial(GrowthQueryGraphTrial, node, participant)
    with pytest.raises(RuntimeError, match="not ready"):
        node.create_seed(exp, None)
    assert not node.has_output


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_failures_and_output_reads_lock_the_node(db_session, participant):
    exp = get_experiment()
    trial_maker = make_graph_trial_maker({"vertices": [1], "edges": []})
    trial_maker.create_networks_across(exp)
    head = graph_networks(trial_maker)[1].head
    trial = add_trial(GrowthQueryGraphTrial, head, participant)
    trial_maker._node_output(head, exp, None)
    db.session.commit()

    # This session loaded the trial before another request finalized it.
    from sqlalchemy.orm.attributes import set_committed_value

    set_committed_value(trial, "finalized", False)
    # Failing a trial that may be in the output waits for whoever computes it.
    trial.fail(reason="late failure")
    assert _locked_elsewhere(head) and head.output_includes_failed_trial
    db.session.commit()
    # Reading the output waits for a trial failing at the same time.
    trial_maker._node_output(head, exp, None)
    assert _locked_elsewhere(head)


class ScoredGraphTrialMaker(GrowthQueryGraphTrialMaker):
    def score_generation(self, experiment, population, generation, outputs):
        return {v: (generation, v) for v in outputs}

    def plan_generation(self, experiment, population, generation):
        nodes = self.get_nodes(generation - 1, population)
        self.planned.append({v: node.score for v, node in nodes.items()})


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_final_nodes_wait_for_scores(db_session, participant):
    trial_maker = make_graph_trial_maker(
        {"vertices": [1, 2], "edges": []},
        maker_class=ScoredGraphTrialMaker,
        n_generations=1,
    )
    trial_maker.create_networks_across(get_experiment())
    finish_heads(trial_maker, participant, [1])
    poll_growth(trial_maker)
    assert not trial_maker.get_nodes(1)
    nodes = trial_maker.dashboard_data()["populations"][0]["nodes"]
    waiting = next(n for n in nodes if n["vertex_id"] == 1)
    assert waiting["waiting_for"]["unscored"]

    finish_heads(trial_maker, participant, [2])
    poll_growth(trial_maker)
    assert set(trial_maker.get_nodes(1)) == {1, 2}
    assert trial_maker.get_nodes(0)[1].score == (0, 1)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_generation_is_scored_before_the_next_is_planned(db_session, participant):
    trial_maker = make_graph_trial_maker(
        {"vertices": [1, 2], "edges": []},
        maker_class=ScoredGraphTrialMaker,
        n_generations=3,
    )
    trial_maker.planned = []
    trial_maker.create_networks_across(get_experiment())
    (population,) = trial_maker.populations

    finish_heads(trial_maker, participant, [1])
    poll_growth(trial_maker)
    assert population.n_generations_scored == 0 and trial_maker.planned == []
    # Even explicit growth must not advance a head past an unplanned generation.
    assert not trial_maker.grow_network(
        graph_networks(trial_maker)[1], get_experiment(), check_readiness=False
    )

    finish_heads(trial_maker, participant, [2])
    poll_growth(trial_maker)
    assert population.n_generations_scored == 1
    assert trial_maker.planned == [{1: (0, 1), 2: (0, 2)}]

    # A failed chain doesn't hold back the generation or its score.
    graph_networks(trial_maker)[1].fail()
    finish_heads(trial_maker, participant, [2])
    poll_growth(trial_maker)
    assert population.n_generations_scored == 2
    assert trial_maker.planned[-1] == {2: (1, 2)}

    # A population with no chain left has nothing more to score.
    graph_networks(trial_maker)[2].fail()
    poll_growth(trial_maker)
    assert population.n_generations_scored == 2

    with pytest.raises(ValueError, match="wait_for_previous_generation"):
        make_graph_trial_maker(
            {"vertices": [1], "edges": []},
            maker_class=ScoredGraphTrialMaker,
            wait_for_previous_generation=False,
        )


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_population_being_planned_elsewhere_is_skipped(db_session, participant):
    trial_maker = make_graph_trial_maker(
        {"vertices": [1], "edges": []}, maker_class=PlannedGraphTrialMaker
    )
    trial_maker.planned = []
    trial_maker.create_networks_across(get_experiment())
    finish_heads(trial_maker, participant, [1])
    (population,) = trial_maker.populations
    db.session.commit()
    n_errors = ErrorRecord.query.count()

    with db.engine.connect() as other, other.begin():
        other.execute(
            select(GraphChainPopulation.id)
            .where(GraphChainPopulation.id == population.id)
            .with_for_update()
        )
        trial_maker.prepare_to_grow(get_experiment())
        assert trial_maker.planned == []

    trial_maker.prepare_to_grow(get_experiment())
    assert trial_maker.planned == [1]
    assert ErrorRecord.query.count() == n_errors


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_plan_that_commits_is_rolled_back(db_session, participant):
    class CommittingPlan(GrowthQueryGraphTrialMaker):
        def plan_generation(self, experiment, population, generation):
            population.label = "changed"
            db.session.commit()

    trial_maker = make_graph_trial_maker(
        [{"vertices": [1], "edges": [], "label": "kept"}],
        maker_class=CommittingPlan,
    )
    trial_maker.create_networks_across(get_experiment())
    finish_heads(trial_maker, participant, [1])
    n_errors = ErrorRecord.query.count()

    trial_maker.prepare_to_grow(get_experiment())

    assert ErrorRecord.query.count() == n_errors + 1
    assert not GraphChainGeneration.query.filter_by(
        trial_maker_id=trial_maker.id
    ).count()
    db.session.expire_all()
    assert trial_maker.populations[0].label == "kept"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_growth_stays_in_the_callers_transaction(db_session, participant):
    trial_maker = graph_trial_maker()
    trial_maker.create_networks_across(get_experiment())
    network = GraphChainNetwork.query.filter_by(
        trial_maker_id=trial_maker.id, vertex_id=1
    ).one()
    add_trial(GrowthQueryGraphTrial, network.head, participant, finalized=True)
    db.session.commit()

    trial_maker.call_grow_network(network, check_readiness=False)
    db.session.rollback()

    assert network.head.degree == 0


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_growth_waits_when_an_answer_fails_before_the_output(
    db_session, participant, monkeypatch
):
    exp = get_experiment()
    trial_maker = graph_trial_maker()
    trial_maker.create_networks_across(exp)
    network = GraphChainNetwork.query.filter_by(
        trial_maker_id=trial_maker.id, vertex_id=1
    ).one()
    trial = add_trial(GrowthQueryGraphTrial, network.head, participant)
    assert trial_maker.network_is_ready_to_grow(network) is False
    fail_trials_before(monkeypatch, trial_maker, "_store_output", [trial])

    assert not trial_maker.grow_network(network, exp, check_readiness=False)
    assert network.head.degree == 0
    assert not network.head.has_output


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_output_is_not_stored_when_an_answer_fails_after_the_check(
    db_session, participant, monkeypatch
):
    trial_maker = make_graph_trial_maker(
        {"vertices": [1], "edges": []},
        maker_class=PlannedGraphTrialMaker,
        n_generations=2,
    )
    trial_maker.planned = []
    trial_maker.changes = {
        1: {"add_vertices": [4], "add_edges": [{"origin": 1, "target": 4}]}
    }
    trial_maker.create_networks_across(get_experiment())
    head = graph_networks(trial_maker)[1].head
    trial = add_trial(GrowthQueryGraphTrial, head, participant)
    fail_trials_before(monkeypatch, trial_maker, "_store_output", [trial])
    n_errors = ErrorRecord.query.count()

    trial_maker.prepare_to_grow(get_experiment())

    assert ErrorRecord.query.count() == n_errors
    assert not head.has_output
    # Nothing that waits for the node went ahead.
    assert trial_maker.planned == []
    assert 4 not in graph_networks(trial_maker)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_failing_a_graph_node_whose_output_was_read_fails_its_chain(
    db_session, participant
):
    exp = get_experiment()
    trial_maker = graph_trial_maker()
    trial_maker.create_networks_across(exp)
    network = graph_networks(trial_maker)[1]
    for _ in range(2):
        add_trial(GrowthQueryGraphTrial, network.head, participant)
        assert trial_maker.grow_network(network, exp, check_readiness=False)

    # A stale session saw the node before its output was used. No live
    # trial remains whose failure could incidentally refresh the node.
    from sqlalchemy.orm.attributes import set_committed_value

    parent = network.head.parent
    parent.alive_trials[0].fail()
    db.session.flush()
    set_committed_value(parent, "has_output", False)
    parent.fail()

    # Its targets would otherwise wait forever for a node at its generation.
    assert network.failed


@pytest.mark.parametrize(
    "structure, message",
    [
        ({"edges": [{"origin": 1, "target": 2}] * 2}, "repeats the edges"),
        ({"edges": [{"origin": 1, "target": 1}]}, "itself"),
        ({"edges": [{"origin": 1, "target": 5}]}, "vertex 5, which isn't in"),
        ({"vertices": [1, 1]}, "repeats the vertices"),
        ({"blocks": {"1": "a"}}, "'blocks' names vertices"),
        ({"participant_groups": {3: "a"}}, "'participant_groups' names vertices"),
    ],
)
@pytest.mark.parametrize("held", [False, True])
def test_graph_network_structure_refuses_mistakes(structure, message, held):
    structure = {"vertices": [1, 2], "edges": [], **structure}
    with pytest.raises(ValueError, match=message):
        if held:
            held_trial_maker(network_structure=structure)
        else:
            make_graph_trial_maker([ring(2), structure])


def test_graph_needs_at_least_one_population():
    with pytest.raises(ValueError, match="no populations"):
        make_graph_trial_maker([])


def test_graph_needs_at_least_one_generation():
    with pytest.raises(ValueError, match="n_generations"):
        make_graph_trial_maker(ring(2), n_generations=0)


def test_graph_rejects_overrides_that_bypass_stored_outputs(monkeypatch):
    monkeypatch.setattr(GrowthQueryGraphNode, "create_seed", lambda *args: "custom")
    with pytest.raises(TypeError, match="summarize_trials"):
        make_graph_trial_maker(ring(2))


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_growth_error_keeps_the_data_and_is_retried(
    db_session, participant, monkeypatch
):
    exp = get_experiment()
    trial_maker = graph_trial_maker()
    trial_maker.create_networks_across(exp)
    network = GraphChainNetwork.query.filter_by(
        trial_maker_id=trial_maker.id, vertex_id=1
    ).one()
    trial = add_trial(GrowthQueryGraphTrial, network.head, participant)
    trial_maker.prepare_to_grow(exp)
    first = network.head

    def broken(*args, **kwargs):
        raise OSError("storage is down")

    with monkeypatch.context() as patch:
        patch.setattr(GrowthQueryGraphNode, "create_definition_from_seed", broken)
        for _ in range(2):
            assert not trial_maker.call_grow_network(network)
            db.session.commit()

        # A different type of error is reported too.
        patch.setattr(
            GrowthQueryGraphNode, "create_definition_from_seed", lambda *a, **k: 1 / 0
        )
        assert not trial_maker.call_grow_network(network)
        db.session.commit()

    # Each reported once, for this network, with the answers kept.
    assert (
        ErrorRecord.query.filter_by(
            kind="ZeroDivisionError", network_id=network.id
        ).count()
        == 1
    )
    assert (
        ErrorRecord.query.filter(ErrorRecord.message.contains("storage")).count() == 1
    )
    assert not network.failed and not trial.failed and network.head is first
    assert network in trial_maker.get_networks_ready_to_grow()

    assert trial_maker.call_grow_network(network)
    assert network.head.degree == first.degree + 1

    # A chain with no nodes left can't grow, such as from the dashboard.
    network.head = None
    assert not trial_maker.call_grow_network(network)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_n_trials_still_required_counts_completed_trials_in_open_networks(
    db_session, participant
):
    exp = get_experiment()
    trial_maker = chain_trial_maker(chains_per_experiment=3, max_nodes_per_chain=3)
    started, full, empty = [create_chain_network(trial_maker, exp) for _ in range(3)]
    full.full = True
    initialize_trial_maker_state(trial_maker, participant)
    add_trial(GrowthQueryTrial, started.head, participant)
    add_trial(GrowthQueryTrial, started.head, participant, failed=True)
    add_trial(GrowthQueryTrial, started.head, participant, finalized=False)
    add_trial(GrowthQueryTrial, full.head, participant)

    with assert_query_count(max_queries=1):
        assert trial_maker.n_trials_still_required == (3 - 1) + 3


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_static_surplus_trials_do_not_offset_other_nodes_shortfall(
    db_session, participant, monkeypatch
):
    exp = get_experiment()
    trial_maker = static_trial_maker(target_trials_per_node=1)
    monkeypatch.setattr("psynet.experiment.get_trial_maker", lambda _: trial_maker)
    surplus, empty, failed = [
        create_chain_network(trial_maker, exp, network_class=StaticNetwork)
        for _ in range(3)
    ]
    for _ in range(3):
        add_trial(GrowthQueryStaticTrial, surplus.head, new_participant())
    failed.head.fail(reason="stimulus generation failed")

    assert trial_maker.n_trials_still_required == 1
    assert surplus.n_trials_still_required == 0
    assert failed.n_trials_still_required == 0


class PythonFilteredStaticTrialMaker(StaticTrialMaker):
    def custom_node_filter(self, nodes, participant, experiment):
        return nodes


def static_selection_fixture(
    participant, maker_class=StaticTrialMaker, wait_for_networks=False
):
    """Return a static trial maker and its nodes, the first three unavailable."""
    exp = get_experiment()
    trial_maker = static_trial_maker(
        target_trials_per_node=1,
        max_trials_per_participant=None,
        maker_class=maker_class,
    )
    trial_maker.wait_for_networks = wait_for_networks
    networks = [
        create_chain_network(trial_maker, exp, network_class=StaticNetwork)
        for _ in range(6)
    ]
    nodes = [network.head for network in networks]
    initialize_trial_maker_state(trial_maker, participant)
    participant.module_state.participated_networks = [networks[0].id]
    nodes[1].async_on_deploy_requested = True
    networks[2].participant_group = "other"
    db.session.flush()
    return trial_maker, nodes


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("wait_for_networks", [False, True])
def test_database_and_python_filter_paths_agree(
    db_session, participant, wait_for_networks
):
    exp = get_experiment()
    results = {}
    for maker_class in (StaticTrialMaker, PythonFilteredStaticTrialMaker):
        trial_maker, nodes = static_selection_fixture(
            participant, maker_class, wait_for_networks=wait_for_networks
        )
        eligible = trial_maker.find_nodes(participant, exp)
        available = {node.id for node in eligible} - {node.id for node in nodes[3:]}
        for node in nodes[3:]:
            node.async_on_deploy_requested = True
        db.session.flush()
        results[maker_class] = (
            len(eligible),
            available,
            trial_maker.find_nodes(participant, exp),
        )
        db.session.rollback()
        participant = new_participant()

    assert results[StaticTrialMaker] == results[PythonFilteredStaticTrialMaker]
    assert results[StaticTrialMaker] == (
        3,
        set(),
        "wait" if wait_for_networks else [],
    )


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_query_hooks_filter_and_rank_nodes(db_session, participant):
    class RankedTrialMaker(StaticTrialMaker):
        def filter_nodes_query(self, query, participant, experiment):
            return query.filter(self.node_class.id != highest_id)

        def node_priority(self, participant, experiment):
            return self.node_class.id.desc()

    trial_maker, nodes = static_selection_fixture(participant, RankedTrialMaker)
    highest_id = nodes[-1].id

    selection = trial_maker._select_trial_node(participant, get_experiment())

    assert selection.value is nodes[-2]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_before_selection_can_wait_or_exit_before_discovery(db_session, participant):
    class GatedTrialMaker(StaticTrialMaker):
        def before_selection(self, participant, experiment):
            return outcome

    trial_maker, _ = static_selection_fixture(participant, GatedTrialMaker)
    exp = get_experiment()

    outcome = "wait"
    with assert_query_count(max_queries=0):
        assert trial_maker._select_trial_node(participant, exp) == "wait"

    outcome = "later"
    with pytest.raises(ValueError, match="before_selection must return"):
        trial_maker._select_trial_node(participant, exp)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("filter_in_python", [False, True])
def test_selection_pool_limits_candidates_to_available_ones(
    db_session, participant, filter_in_python
):
    base = PythonFilteredStaticTrialMaker if filter_in_python else StaticTrialMaker

    class PooledTrialMaker(base):
        selection_pool_size = 2

        def select_node(self, nodes, participant, experiment):
            seen.append(nodes)
            return nodes[0]

    seen = []
    trial_maker, nodes = static_selection_fixture(participant, PooledTrialMaker)

    trial_maker._select_trial_node(participant, get_experiment())

    (pool,) = seen
    assert len(pool) == 2
    assert {node.id for node in pool} <= {node.id for node in nodes[3:]}


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_selection_pool_falls_back_when_the_filter_rejects_it(db_session, participant):
    class PooledTrialMaker(StaticTrialMaker):
        selection_pool_size = 2

        def node_priority(self, participant, experiment):
            return self.node_class.id

        def custom_node_filter(self, candidates, participant, experiment):
            return [node for node in candidates if node.id == accepted_id]

    trial_maker, nodes = static_selection_fixture(participant, PooledTrialMaker)
    accepted_id = nodes[-1].id

    selection = trial_maker._select_trial_node(participant, get_experiment())

    assert selection.value.id == accepted_id


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_python_filters_warn_once_when_loading_many_candidates(
    db_session, participant, caplog
):
    trial_maker, _ = static_selection_fixture(
        participant, PythonFilteredStaticTrialMaker
    )
    trial_maker._many_candidates_threshold = 3
    exp = get_experiment()

    trial_maker.find_nodes(participant, exp)
    trial_maker.find_nodes(participant, exp)

    warnings = [r for r in caplog.records if "selection_pool_size" in r.message]
    assert len(warnings) == 1
    assert "custom_node_filter" in warnings[0].message
    assert "filter_nodes_query" in warnings[0].message


def networks_in_blocks(trial_maker, participant, blocks, network_class=ChainNetwork):
    """Create one network per entry of ``blocks`` and start the participant in the first block."""
    exp = get_experiment()
    networks = [
        create_chain_network(trial_maker, exp, network_class=network_class)
        for _ in blocks
    ]
    for network, block in zip(networks, blocks):
        network.block = network.head.block = block
    initialize_trial_maker_state(trial_maker, participant)
    participant.module_state.block_order = list(dict.fromkeys(blocks))
    participant.module_state.set_block_position(0)
    db.session.flush()
    return networks


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize(
    "case, ended_busy",
    [
        ("wait_for_networks", 0),
        ("busy", 1),
        ("full", 0),
        # Busy only with its last trials, so it needs no more.
        ("last_node", 0),
        # Its last node still awaits an async process, so it needs trials.
        ("last_node_awaiting_async", 1),
        ("committed_to_chain", 0),
        ("override_waits", 0),
        # The only busy chain that still needs trials is one it can't join.
        ("filter_rejects_growing", 0),
    ],
)
def test_busy_block_waits_or_finishes_early(db_session, participant, case, ended_busy):
    trial_maker = chain_trial_maker(
        chains_per_experiment=2,
        max_trials_per_participant=None,
        wait_for_networks=case == "wait_for_networks",
    )
    blocks = ["A", "A", "B"] if case == "filter_rejects_growing" else ["A", "B"]
    first, *rejected, free = networks_in_blocks(trial_maker, participant, blocks)
    if case == "full":
        first.full = True
    else:
        for network in [first, *rejected]:
            add_trial(
                GrowthQueryTrial, network.head, new_participant(), finalized=False
            )
    if case in ("last_node", "last_node_awaiting_async", "filter_rejects_growing"):
        first.max_size = 1
    if case == "last_node_awaiting_async":
        first.head.async_on_deploy_requested = True
    if rejected:
        trial_maker.custom_chain_filter = lambda chains, p, e: [
            chain for chain in chains if chain not in rejected
        ]
    if case == "committed_to_chain":
        participant.module_state.current_chain_id = first.id
    if case == "override_waits":
        find_chains = trial_maker.find_chains
        trial_maker.find_chains = lambda p, e: find_chains(p, e) or "wait"

    outcome = trial_maker._select_trial_node(participant, get_experiment())

    if case in ("wait_for_networks", "committed_to_chain", "override_waits"):
        assert outcome == "wait"
        assert participant.module_state.block == "A"
    else:
        assert outcome.value is free.head
        assert participant.module_state.block == "B"
    assert (participant.module_state.blocks_ended_busy or 0) == ended_busy
    finishes = busy_early_finish_stats(after_participant_id=0)
    if ended_busy:
        assert finishes[trial_maker.id]["participants"] == 1
        assert finishes[trial_maker.id]["median_trials"] == 0
    else:
        assert trial_maker.id not in finishes


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_busy_block_counts_once_for_every_sync_group_member(db_session, participant):
    trial_maker = chain_trial_maker(
        chains_per_experiment=2,
        max_trials_per_participant=None,
        sync_group_type="main",
    )
    first, free = networks_in_blocks(trial_maker, participant, ["A", "B"])
    follower = new_participant()
    initialize_trial_maker_state(trial_maker, follower)
    follower.module_state.block_order = ["A", "B"]
    follower.module_state.set_block_position(0)
    group = SimpleSyncGroup(
        group_type="main",
        initial_group_size=2,
        max_group_size=2,
        quorum=1,
        n_active_participants=2,
        accepts_top_ups=False,
    )
    db_session.add(group)
    for member in (participant, follower):
        group.add_participant(member)
    group.leader = participant
    add_trial(GrowthQueryTrial, first.head, new_participant(), finalized=False)

    outcome = trial_maker._select_trial_node(participant, get_experiment())

    assert outcome.value is free.head
    for member in (participant, follower):
        assert member.module_state.block == "B"
        assert member.module_state.blocks_ended_busy == 1


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_without_interleaving_participant_waits_for_current_chain(
    db_session, participant
):
    trial_maker = chain_trial_maker(
        chains_per_experiment=2,
        max_trials_per_participant=10,
        interleave_chains=False,
        allow_revisiting_networks_in_across_chains=True,
    )
    first, _ = networks_in_blocks(trial_maker, participant, ["default", "default"])
    trial_maker._on_node_claimed(first.head, participant)
    add_trial(GrowthQueryTrial, first.head, new_participant(), finalized=False)

    assert trial_maker._select_trial_node(participant, get_experiment()) == "wait"


def _reverse_and_drop_last(nodes):
    return list(reversed(nodes))[:-1]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize(
    "node_order, expected_positions",
    [("listed", [0, 1, 2]), (_reverse_and_drop_last, [2, 1])],
)
def test_planned_node_order_is_followed_then_exits(
    db_session, participant, node_order, expected_positions
):
    trial_maker = static_trial_maker(
        target_trials_per_node=None,
        max_trials_per_participant=None,
        node_order=node_order,
    )
    exp = get_experiment()
    networks = networks_in_blocks(
        trial_maker, participant, ["default"] * 3, network_class=StaticNetwork
    )

    received = []
    while True:
        trial, status = trial_maker.prepare_trial(exp, participant)
        if trial is None:
            break
        received.append(trial.node)

    assert status == "exit"
    assert received == [networks[i].head for i in expected_positions]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_planned_node_order_ignores_trial_targets(db_session, participant):
    trial_maker = static_trial_maker(
        target_trials_per_node=1,
        max_trials_per_participant=None,
        node_order="listed",
    )
    finished, in_progress = networks_in_blocks(
        trial_maker, participant, ["default"] * 2, network_class=StaticNetwork
    )
    other_participant = new_participant()
    add_trial(GrowthQueryStaticTrial, finished.head, other_participant)
    add_trial(
        GrowthQueryStaticTrial, in_progress.head, other_participant, finalized=False
    )
    exp = get_experiment()

    received = []
    while True:
        trial, status = trial_maker.prepare_trial(exp, participant)
        if trial is None:
            break
        received.append(trial.node)

    assert status == "exit"
    assert received == [finished.head, in_progress.head]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_planned_node_waits_while_pending_and_is_skipped_once_failed(
    db_session, participant, caplog
):
    trial_maker = static_trial_maker(
        target_trials_per_node=None,
        max_trials_per_participant=None,
        node_order="listed",
    )
    first, second = networks_in_blocks(
        trial_maker, participant, ["default"] * 2, network_class=StaticNetwork
    )
    trial_maker._plan_block(participant, get_experiment())
    first.head.async_on_deploy_requested = True
    db.session.flush()

    assert trial_maker._select_trial_node(participant, get_experiment()) == "wait"

    first.failed = True
    db.session.flush()
    selection = trial_maker._select_trial_node(participant, get_experiment())

    assert selection.value is second.head
    assert any("Skipping planned node" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_planned_chains_skip_a_busy_chain_when_interleaving(db_session, participant):
    trial_maker = chain_trial_maker(
        chains_per_experiment=2,
        max_trials_per_participant=10,
        chain_order="listed",
    )
    busy, free = networks_in_blocks(trial_maker, participant, ["default", "default"])
    add_trial(GrowthQueryTrial, busy.head, new_participant(), finalized=False)

    selection = trial_maker._select_trial_node(participant, get_experiment())

    assert selection.value is free.head


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("chain_order", ["random", "listed"])
def test_without_interleaving_participant_moves_on_once_chain_is_full(
    db_session, participant, chain_order
):
    trial_maker = chain_trial_maker(
        chains_per_experiment=2,
        max_trials_per_participant=10,
        interleave_chains=False,
        allow_revisiting_networks_in_across_chains=True,
        chain_order=chain_order,
        trials_per_node=10,
    )
    networks = networks_in_blocks(trial_maker, participant, ["default", "default"])
    exp = get_experiment()

    first = trial_maker._select_trial_node(participant, exp).value
    trial_maker._on_node_claimed(first, participant)
    assert trial_maker._select_trial_node(participant, exp).value is first

    first.network.full = True
    db.session.flush()
    second = trial_maker._select_trial_node(participant, exp).value

    assert {first, second} == {network.head for network in networks}
    if chain_order == "listed":
        assert first is networks[0].head


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_listed_chain_order_rotates_through_chains(db_session, participant):
    trial_maker = chain_trial_maker(
        chains_per_experiment=2,
        max_trials_per_participant=10,
        chain_order="listed",
        allow_revisiting_networks_in_across_chains=True,
        trials_per_node=10,
    )
    first, second = networks_in_blocks(trial_maker, participant, ["default", "default"])
    exp = get_experiment()

    received = []
    for _ in range(3):
        selection = trial_maker._select_trial_node(participant, exp)
        trial_maker._on_node_claimed(selection.value, participant)
        received.append(selection.value)

    assert received == [first.head, second.head, first.head]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_nodes_on_deploy_marks_nodes_and_queues_only_pending_async_work(
    db_session, monkeypatch
):
    exp = get_experiment()
    trial_maker = chain_trial_maker()
    plain, unset, needs_async, already_requested = [
        create_chain_network(trial_maker, exp).head for _ in range(4)
    ]
    unset.on_deploy_complete = None
    unset.async_on_deploy_required = None
    needs_async.async_on_deploy_required = True
    already_requested.async_on_deploy_required = True
    already_requested.async_on_deploy_requested = True
    ids = [plain.id, unset.id, needs_async.id, already_requested.id]
    checked, queued = [], []
    check_on_deploy = TrialNode.check_on_deploy
    monkeypatch.setattr(
        TrialNode,
        "check_on_deploy",
        lambda node: checked.append(node.id) or check_on_deploy(node),
    )
    monkeypatch.setattr(
        TrialNode, "queue_async_on_deploy", lambda node: queued.append(node.id)
    )
    monkeypatch.setattr("psynet.experiment.in_deployment_package", lambda: True)

    exp._nodes_on_deploy()

    assert sorted(checked) == sorted(ids[2:])
    assert queued == [ids[2]]
    complete = dict(
        db.session.query(TrialNode.id, TrialNode.on_deploy_complete).filter(
            TrialNode.id.in_(ids)
        )
    )
    assert complete == {node_id: True for node_id in ids}


class HeldGraphNode(GrowthQueryGraphNode):
    def content_without_responses(self, experiment):
        return "kept"


class HeldGraphTrialMaker(HeldGraphChainTrialMaker):
    changes = {2: {"add_vertices": [9], "add_edges": [{"origin": 0, "target": 9}]}}

    def plan_generation(self, experiment, population, generation):
        self.outputs_seen[generation] = self.get_outputs(generation - 1, population)
        return self.changes.get(generation)


def test_undirected_edges_of_a_two_vertex_ring_are_not_repeated():
    assert undirected_edges([(0, 1), (1, 0)]) == [
        {"origin": 0, "target": 1},
        {"origin": 1, "target": 0},
    ]


def test_network_shapes():
    assert undirected_pairs(ring(4)["edges"]) == {(0, 1), (1, 2), (2, 3), (0, 3)}
    assert ring(1) == {"vertices": [0], "edges": []}
    assert undirected_pairs(complete(3, label="all")["edges"]) == {
        (0, 1),
        (0, 2),
        (1, 2),
    }
    grid = lattice(2, 3)
    assert grid["vertices"] == list(range(6)) and "label" not in grid
    assert undirected_pairs(grid["edges"]) == {
        (0, 1),
        (1, 2),
        (3, 4),
        (4, 5),
        (0, 3),
        (1, 4),
        (2, 5),
    }
    torus = undirected_pairs(lattice(3, 4, wrap=True)["edges"])
    assert {(0, 3), (0, 8), (0, 1), (0, 4)} == {pair for pair in torus if 0 in pair}
    assert len(torus) == 24 and all(sum(v in p for p in torus) == 4 for v in range(12))
    with pytest.raises(ValueError, match="at least 3 rows"):
        lattice(2, 3, wrap=True)


def test_graph_outputs_need_a_finished_generation():
    trial_maker = make_graph_trial_maker({"vertices": [0], "edges": []})
    with pytest.raises(RuntimeError, match="wait_for_previous_generation"):
        trial_maker.get_outputs(0)


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_graph_outputs_refuse_a_generation_still_collecting(db_session, participant):
    trial_maker = make_graph_trial_maker(
        {"vertices": [1, 2], "edges": []}, maker_class=PlannedGraphTrialMaker
    )
    trial_maker.create_networks_across(get_experiment())
    finish_heads(trial_maker, participant, [1])

    with pytest.raises(RuntimeError, match=r"vertices \[2\]"):
        trial_maker.get_outputs(0)


def test_vertex_holders_needs_content_without_responses():
    with pytest.raises(TypeError, match="content_without_responses"):
        HeldGraphChainTrialMaker(
            id_="held",
            node_class=GrowthQueryGraphNode,
            trial_class=GrowthQueryGraphTrial,
            network_structure={"vertices": [0], "edges": []},
            check_performance_at_end=False,
            check_performance_every_trial=False,
            n_generations=2,
            sync_group_type="society",
        )


def held_trial_maker(**kwargs):
    trial_maker = HeldGraphTrialMaker(
        **{
            "id_": "held",
            "node_class": HeldGraphNode,
            "trial_class": GrowthQueryGraphTrial,
            "network_structure": {
                "vertices": [0, 1, 2],
                "edges": undirected_edges([(0, 1), (1, 2), (2, 0)]),
            },
            "check_performance_at_end": False,
            "check_performance_every_trial": False,
            "n_generations": 3,
            "sync_group_type": "society",
            **kwargs,
        }
    )
    trial_maker.outputs_seen = {}
    return trial_maker


def holders_group(members):
    group = SimpleSyncGroup(
        group_type="society", initial_group_size=len(members), quorum=1
    )
    db.session.add(group)
    for member in members:
        group.add_participant(member)
    db.session.flush()
    return group


def play_round(trial_maker, group, members, timed_out=(), unfinished=()):
    """Release the members from the round barrier, then answer their trials."""
    for member in members:
        if member.module_state is None:
            member.module_state = trial_maker.state_class(trial_maker, member)
            db.session.add(member.module_state)
    trial_maker._try_to_prepare_trial_group(group, members)
    holders = {}
    for member in members:
        trial = member.current_trial
        if trial is not None and member not in unfinished:
            trial.answer = member.id
            trial.complete = trial.finalized = True
            trial.time_limit_reached = member in timed_out
            holders[member] = trial.node.vertex_id
    db.session.flush()
    return holders


def held_node(generation, vertex_id):
    return HeldGraphNode.query.filter_by(degree=generation, vertex_id=vertex_id).one()


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_held_assignments_use_trial_hooks_and_ignore_other_groups_blocks(db_session):
    maker = held_trial_maker()
    maker.changes = {
        1: {"add_vertices": [{"vertex_id": 4, "participant_group": "custom"}]}
    }
    selected, created = [], []

    def choose(node, participant, experiment):
        selected.append(participant)
        return GrowthQueryGraphTrial

    maker.get_trial_class = choose
    maker.on_trial_created = lambda trial, **kwargs: created.append(trial.participant)
    a, b, c = new_participant(), new_participant(), new_participant()
    group = holders_group([a, b])
    play_round(maker, group, [a, b])
    play_round(maker, group, [a, b])
    play_round(maker, holders_group([c]), [c])
    assert selected == created == [a, b, a, b, c]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_failed_held_head_does_not_block_other_vertices(db_session):
    maker = held_trial_maker()
    a, b = new_participant(), new_participant()
    group = holders_group([a, b])
    play_round(maker, group, [a, b])
    play_round(maker, group, [a, b])
    node = held_node(1, 1)
    node.fail(reason="manual failure")
    assert node.network.failed
    assert play_round(maker, group, [a, b]) == {a: 0}
    assert maker.get_outputs(1) == {0: a.id, 2: "kept"}


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("size", [2, 3])
def test_held_trials_reject_extra_group_barriers(db_session, monkeypatch, size):
    maker = held_trial_maker(network_structure=ring(2))
    monkeypatch.setitem(get_experiment().timeline.trial_makers, maker.id, maker)
    members = [new_participant() for _ in range(size)]
    group = holders_group(members)
    # One member is still answering; the other is already on feedback.
    play_round(maker, group, members, unfinished=[members[0]])
    if size == 3:
        assert members[2].trial_status == "wait"

    # Arrival also catches barriers created dynamically by a nested PageMaker.
    barrier = GroupBarrier("answered", group_type="society", max_wait_time=None)
    for holder in members[:2]:
        with pytest.raises(ValueError, match="answered.*sit out"):
            barrier.receive_participant(holder)
        assert "answered" not in holder.active_barriers


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_vertex_holders_rounds(db_session):
    trial_maker = held_trial_maker(
        # A ring with one vertex per member of the group.
        network_structure=lambda group, population_number: {
            "label": f"population {population_number}",
            "vertices": list(range(len(group.participants))),
            "edges": undirected_edges([(0, 1), (1, 2), (2, 0)]),
        },
    )
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b, c])

    def play(members, timed_out=()):
        return play_round(trial_maker, group, members, timed_out)

    node = held_node

    assert play([a, b, c], timed_out=[b]) == {a: 0, b: 1, c: 2}
    # A round's outputs wait for the round to end, even when asked for.
    with pytest.raises(RuntimeError, match="haven't finished"):
        trial_maker.get_outputs(0)
    assert not node(0, 0).has_output
    assert play([a, b, c]) == {a: 0, b: 1, c: 2}
    # b's time-out counts as no response, so vertex 1 kept its content.
    assert node(0, 1).output_without_responses
    assert node(1, 1).own_content == "kept"
    assert node(1, 0).own_content == a.id
    assert node(1, 0).population_label == "population 0"
    assert {n.vertex_id for n in HeldGraphNode.query.filter_by(generation=1)} == {
        0,
        1,
        2,
    }
    # The plan for each round sees what the round before produced.
    assert trial_maker.outputs_seen[1] == {0: a.id, 1: "kept", 2: c.id}
    # The dashboard shows who holds each vertex, and that answered vertices
    # wait for the rest of the group.
    (population,) = graph_chain_dashboard_data(trial_maker)["populations"]
    assert population["sync_group_id"] == group.id
    heads = {n["vertex_id"]: n for n in population["nodes"] if n["generation"] == 1}
    assert heads[0]["holder"] == a.id
    assert heads[0]["status"] == "waiting" and heads[0]["waiting_for"]["round"]
    # It also shows what each finished node passed on.
    done = {n["vertex_id"]: n for n in population["nodes"] if n["generation"] == 0}
    assert done[0]["output"] == repr(a.id)
    assert done[1]["output"] == "kept" and done[1]["output_without_responses"]

    # b has left: vertex 1 leaves with them, and the plan adds vertex 9.
    assert play([a, c]) == {a: 0, c: 2}
    assert node(2, 1).network.target_n_nodes == 2
    (generation,) = GraphChainGeneration.query.filter_by(
        trial_maker_id="held", generation=2
    )
    assert generation.change["remove_vertices"] == [1]
    assert trial_maker.outputs_seen[2] == {0: a.id, 1: b.id, 2: c.id}
    assert node(2, 9).incoming_contents == {0: a.id}
    # The dashboard says that nobody holds vertex 9 this round.
    (population,) = graph_chain_dashboard_data(trial_maker)["populations"]
    heads = {n["vertex_id"]: n for n in population["nodes"] if n["generation"] == 2}
    assert heads[9]["status"] == "waiting" and heads[9]["waiting_for"]["vacant"]

    assert play([a, c]) == {}
    assert a.trial_status == c.trial_status == "exit"
    # Nobody held vertex 9, so its final node keeps its content.
    assert node(3, 9).own_content == "kept"
    assert node(3, 0).own_content == a.id


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("replace", [True, False])
def test_held_round_advances_when_a_late_member_leaves_mid_trial(db_session, replace):
    maker = held_trial_maker(
        replace_leavers=replace, sync_group_late_action="leave_group"
    )
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b, c])
    play_round(maker, group, [a, b, c], unfinished=[b])
    group.remove_participant(b, reason="late")
    assert not b.current_trial.failed and not b.current_trial.complete

    holders = {a: 0, c: 2}
    if replace:
        newcomer = new_participant()
        group.add_participant(newcomer)
        holders[newcomer] = 1
    members = list(holders)
    assert play_round(maker, group, members) == holders
    assert held_node(1, 1).own_content == "kept"
    states = maker.dashboard_data()["populations"][0]["nodes"]
    left = next(n for n in states if n["generation"] == 0 and n["vertex_id"] == 1)
    assert left["holder"] == b.id and left["output_without_responses"]
    assert left["n_pending_trials"] == left["n_completed_trials"] == 0
    assert left["trials"][0]["status"] == "abandoned"
    assert play_round(maker, group, members) == holders
    assert play_round(maker, group, members) == {}
    assert all(held_node(3, v).own_content == p.id for p, v in holders.items())


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("earlier_barrier", [False, True])
@pytest.mark.parametrize(
    "at_release", ["unfinished", "processing", "finalized", "failed"]
)
def test_held_round_ignores_a_response_submitted_after_removal(
    db_session, earlier_barrier, at_release
):
    maker = held_trial_maker(replace_leavers=True)
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b, c])
    play_round(maker, group, [a, b, c], unfinished=[b])
    first = a.current_trial
    first.finalized = False
    if earlier_barrier:
        # An earlier barrier in the trial has already recorded "stayed".
        b.current_trial.group_round._close(
            [a.current_trial, b.current_trial, c.current_trial]
        )
    group.remove_participant(b, reason="late")
    group.remove_participant(c, reason="finished")  # already answered
    maker._try_to_prepare_trial_group(group, [a])
    assert a.trial_status == "wait"
    late = b.current_trial
    assert late.sync_group_outcome == ("stayed" if earlier_barrier else "late")
    if at_release != "unfinished":
        late.answer, late.complete = 4321, True
        late.finalized = at_release == "finalized"
    if at_release == "failed":
        late.fail(reason="invalid response")
    first.finalized = True
    assert play_round(maker, group, [a]) == {a: 0}
    if at_release in ("unfinished", "processing"):
        late.answer, late.complete, late.finalized = 4321, True, True
        db.session.flush()
    assert {n.head.degree for n in graph_networks(maker).values()} == {1}
    assert held_node(0, 1).output_without_responses
    assert maker.outputs_seen[1] == {0: a.id, 1: "kept", 2: c.id}
    assert held_node(1, 0).incoming_contents == {1: "kept", 2: c.id}
    states = maker.dashboard_data()["populations"][0]["nodes"]
    left = next(n for n in states if n["id"] == late.node_id)
    assert left["n_pending_trials"] == left["n_completed_trials"] == 0
    assert left["trials"][0]["status"] == ("failed" if late.failed else "abandoned")


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_vertex_holders_newcomers_take_vacant_vertices(db_session):
    trial_maker = held_trial_maker(replace_leavers=True, n_generations=4)
    a, b, c, d, e = [new_participant() for _ in range(5)]
    group = holders_group([a, b, c])

    def play(members):
        return play_round(trial_maker, group, members)

    assert play([a, b, c]) == {a: 0, b: 1, c: 2}
    # b and c left. Their vertices stay, and the newcomer d takes the first.
    group.add_participant(d)
    assert play([a, d]) == {a: 0, d: 1}
    # a leaves too, and the newcomer e takes vertex 0.
    group.remove_participant(a, reason="left_experiment")
    group.add_participant(e)
    assert play([d, e]) == {d: 1, e: 0}
    # No vertex left the network; the plan added vertex 9.
    assert trial_maker.get_network_structure(3, 0)["vertices"] == [0, 1, 2, 9]
    # Nobody held vertex 2 since c left.
    assert held_node(2, 2).own_content == "kept"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_vertex_holders_never_move_to_another_vertex(db_session):
    trial_maker = held_trial_maker(
        network_structure={"vertices": [0, 1, 2], "edges": []}
    )
    trial_maker.changes = {1: {"remove_vertices": [1], "add_vertices": [9]}}
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b, c])

    assert play_round(trial_maker, group, [a, b, c]) == {a: 0, b: 1, c: 2}
    # The plan removed b's vertex, so b finishes instead of taking vertex 9.
    assert play_round(trial_maker, group, [a, b, c]) == {a: 0, c: 2}
    assert b.trial_status == "exit"
    assert b.sync_group_removal_reason("society") == "finished"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_vertex_holders_plan_can_change_a_leavers_edges(db_session):
    trial_maker = held_trial_maker()
    trial_maker.changes = {1: {"remove_edges": [{"origin": 1, "target": 0}]}}
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b, c])

    play_round(trial_maker, group, [a, b, c])
    # b has left, but the plan, which saw b's last answer, can still cut b's edge.
    assert play_round(trial_maker, group, [a, c]) == {a: 0, c: 2}
    assert trial_maker.get_network_structure(1)["vertices"] == [0, 1, 2]
    assert held_node(1, 0).incoming_vertex_ids == [2]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_vertex_holders_newcomers_play_after_the_plan_removes_every_member(db_session):
    trial_maker = held_trial_maker()
    trial_maker.changes = {1: {"remove_vertices": [0, 1]}}
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b])
    group.accepts_top_ups = True

    assert play_round(trial_maker, group, [a, b]) == {a: 0, b: 1}
    # The plan removes both members' vertices, so both finish.
    assert play_round(trial_maker, group, [a, b]) == {}
    assert group.n_active_participants == 0
    nodes = trial_maker.dashboard_data()["populations"][0]["nodes"]
    (head,) = [n for n in nodes if n["generation"] == 1 and n["vertex_id"] == 2]
    assert head["waiting_for"]["newcomers"] == {"members": 0, "needed": 1}
    # A newcomer who was pending meanwhile plays the round nobody played.
    group.add_participant(c)
    assert play_round(trial_maker, group, [c]) == {c: 2}
    assert c.current_trial.node.degree == 1


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("setting", ["quorum", "target_group_size"])
def test_dashboard_says_when_a_short_group_waits_for_newcomers(db_session, setting):
    trial_maker = held_trial_maker(replace_leavers=True)
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b, c])
    group.accepts_top_ups = True
    setattr(group, setting, 2)

    def waits():
        nodes = trial_maker.dashboard_data()["populations"][0]["nodes"]
        return [(n["waiting_for"] or {}).get("newcomers") for n in nodes]

    play_round(trial_maker, group, [a, b, c], unfinished=[a, b, c])
    group.remove_participant(b, reason="late")
    group.remove_participant(c, reason="late")
    # a is still answering, so the round isn't waiting for anyone else yet.
    assert waits() == [None, None, None]
    trial = a.current_trial
    trial.answer = a.id
    trial.complete = trial.finalized = True
    db.session.flush()
    assert waits() == [{"members": 1, "needed": 2}] * 3
    group.add_participant(new_participant())
    group.check_numbers()
    assert waits() == [None, None, None]


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_failed_held_trial_uses_fallback_at_release(db_session):
    maker = held_trial_maker()
    a, b = new_participant(), new_participant()
    group = holders_group([a, b])
    play_round(maker, group, [a, b])
    b.current_trial.fail(reason="invalid response")
    assert play_round(maker, group, [a, b]) == {a: 0, b: 1}
    assert held_node(0, 1).output_without_responses
    assert held_node(1, 1).own_content == "kept"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_vertex_holders_wait_for_async_post_trial(db_session):
    trial_maker = held_trial_maker()
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b, c])

    play_round(trial_maker, group, [a, b, c])
    trial = b.current_trial
    trial.finalized, trial.async_post_trial_requested = False, True
    c.current_trial.fail(reason="invalid response")
    db.session.flush()

    trial_maker._try_to_prepare_trial_group(group, [a, b, c])
    assert {m.trial_status for m in [a, b, c]} == {"wait"}
    assert not held_node(0, 1).has_output
    _, processing, failed = trial_maker.dashboard_data()["populations"][0]["nodes"]
    assert processing["status"] == "processing"
    assert processing["job"] == "async_post_trial"
    assert processing["trials"][0]["status"] == "processing"
    assert failed["holder"] == c.id
    assert failed["status"] == "waiting" and failed["waiting_for"]["no_answer"]
    assert not failed["waiting_for"]["vacant"]

    # The job has succeeded, but the trial isn't finalized yet.
    trial.async_post_trial_complete = True
    db.session.flush()
    trial_maker._try_to_prepare_trial_group(group, [a, b, c])
    assert not held_node(0, 1).has_output
    assert (
        trial_maker.dashboard_data()["populations"][0]["nodes"][1]["job"]
        == "trial finalization"
    )

    trial.finalized = True
    assert play_round(trial_maker, group, [a, b, c]) == {a: 0, b: 1, c: 2}
    assert held_node(1, 1).own_content == b.id


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("transient", [True, False])
def test_vertex_holders_setup_failure(db_session, transient):
    def structure(group):
        if transient:
            raise OperationalError("", {}, SimpleNamespace(pgcode="40P01"))
        return {"vertices": [0], "edges": [{"origin": 0, "target": 0}]}

    maker = held_trial_maker(network_structure=structure)
    members = [new_participant(), new_participant()]
    group = holders_group(members)
    n_errors = ErrorRecord.query.count()
    if transient:
        with pytest.raises(OperationalError):
            play_round(maker, group, members)
        assert group.active and not any(m.failed for m in members)
        assert ErrorRecord.query.count() == n_errors
    else:
        assert play_round(maker, group, members) == {}
        assert not group.active and all(m.failed for m in members)
        assert ErrorRecord.query.count() == n_errors + 1
    assert not maker.populations


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize("failure", ["plan", "growth", "new vertex", "assignment"])
def test_vertex_holders_round_error_fails_the_group(db_session, failure, monkeypatch):
    trial_maker = held_trial_maker()
    if failure == "plan":
        trial_maker.changes = {1: {"add_vertices": [0]}}
    elif failure == "new vertex":
        trial_maker.changes = {1: {"add_vertices": [9]}}
        create = HeldGraphNode.create_definition_from_seed

        def reject_new_vertex(self, seed, experiment, participant):
            if seed[0]["vertex_id"] == 9:
                raise ValueError("invalid starting content")
            return create(self, seed, experiment, participant)

        monkeypatch.setattr(
            HeldGraphNode, "create_definition_from_seed", reject_new_vertex
        )
    a, b, c = [new_participant() for _ in range(3)]
    group = holders_group([a, b, c])
    n_errors = ErrorRecord.query.count()

    play_round(trial_maker, group, [a, b, c])
    if failure == "growth":
        # The first vertex has already grown when the second refuses.
        held_node(0, 1).can_spawn = False
    elif failure == "assignment":

        def reject_second_holder(participant, **kwargs):
            if participant == b:
                raise ValueError("cannot assign this holder")

        monkeypatch.setattr(trial_maker, "on_trial_created", reject_second_holder)
    assert play_round(trial_maker, group, [a, b, c]) == {}

    assert all(m.failed and m.trial_status == "exit" for m in [a, b, c])
    assert not group.active
    assert ErrorRecord.query.count() == n_errors + 1
    assert not held_node(0, 0).has_output
    assert not trial_maker.get_nodes(1)
    # The dashboard shows that the population ended, not that it waits.
    (population,) = graph_chain_dashboard_data(trial_maker)["populations"]
    assert {n["status"] for n in population["nodes"]} == {"ended"}


class AsyncDeployHeldNode(HeldGraphNode):
    async_on_deploy_cpu_heavy = False

    def async_on_deploy(self):
        pass


def test_vertex_holders_refuse_async_on_deploy():
    with pytest.raises(TypeError, match="async_on_deploy"):
        held_trial_maker(node_class=AsyncDeployHeldNode)


class NetworkGame(LiveGame):
    name = "network_game"

    def initial_state(self, players, settings):
        return {}

    def view(self, state, player):
        return {}

    def bot(self, view, player, now):
        return None


class LiveGameGraphTrial(GrowthQueryGraphTrial):
    live_game_class = NetworkGame


def test_vertex_holders_recruit_by_target_n_participants():
    trial_maker = held_trial_maker(target_n_participants=6)
    assert trial_maker.recruit_mode == "n_participants"


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
def test_vertex_holders_finish_when_no_vertex_is_left(db_session):
    trial_maker = held_trial_maker()
    trial_maker.changes = {1: {"remove_vertices": [0, 1, 2]}}
    a, b, c, d = [new_participant() for _ in range(4)]
    group = holders_group([a, b, c])
    group.accepts_top_ups = True

    play_round(trial_maker, group, [a, b, c])
    group.add_participant(d)
    assert play_round(trial_maker, group, [a, b, c, d]) == {}
    # The newcomer never held a vertex, but finishes rather than waiting.
    assert d.trial_status == "exit"
    # Later newcomers would have nothing to join.
    assert not group.accepts_top_ups


def test_vertex_holders_refuses_live_games():
    with pytest.raises(TypeError, match="influence passes only along edges"):
        held_trial_maker(trial_class=LiveGameGraphTrial)

    # Also when the trial class doesn't name the game it plays.
    class UnnamedGameTrial:
        live_game_class = None
        trial_maker = held_trial_maker()

    page = LiveGamePage("game", "Play.", "/static/game.js", time_estimate=5)
    play = PlayLiveGame("main", NetworkGame, page, settings={}, max_wait_time=60)
    with pytest.raises(TypeError, match="influence passes only along edges"):
        play.barrier._check_trial(UnnamedGameTrial())
