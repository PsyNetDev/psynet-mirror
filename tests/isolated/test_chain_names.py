"""The names that said "network" before PsyNet 15 keep working, with a warning."""

import importlib
import warnings

import pytest
from dallinger import db
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import aliased, joinedload

from psynet.asset import Asset, AssetChain, FileAsset
from psynet.async_job import WorkerAsyncJob
from psynet.error import ErrorRecord
from psynet.experiment import _RENAMED_EXPERIMENT_MEMBERS, Experiment, get_experiment
from psynet.export.names import CHAIN_TYPES
from psynet.pytest_psynet import path_to_test_experiment
from psynet.serialize import serialize, unserialize
from psynet.sync import SyncGroup
from psynet.trial.chain import (
    Chain,
    ChainNode,
    ChainTrial,
    ChainTrialMaker,
    ChainTrialMakerState,
)
from psynet.trial.create_and_rate import (
    CreateAndRateNode,
    CreateAndRateTrialMakerMixin,
    CreateTrialMixin,
    SelectTrialMixin,
)
from psynet.trial.gibbs import GibbsTrialMaker
from psynet.trial.graph import GraphChainTrialMaker
from psynet.trial.imitation_chain import (
    ImitationChainTrial,
    ImitationChainTrialMaker,
)
from psynet.trial.main import (
    _RENAMED_CHAIN_MEMBERS,
    _RENAMED_NODE_MEMBERS,
    _RENAMED_TRIAL_MAKER_MEMBERS,
    BaseChain,
    GenericTrialNode,
)
from psynet.trial.staircase import GeometricStaircaseTrialMaker

RENAMED_CLASSES = [
    ("main", "TrialNetwork", "BaseChain"),
    ("main", "GenericTrialNetwork", "CuedTrialContainer"),
    ("static", "StaticNetwork", "StaticChain"),
    ("chain", "ChainNetwork", "Chain"),
    ("graph", "GraphChainNetwork", "GraphChain"),
    ("gibbs", "GibbsNetwork", "GibbsChain"),
    ("mcmcp", "MCMCPNetwork", "MCMCPChain"),
    ("imitation_chain", "ImitationChainNetwork", "ImitationChain"),
    ("record", "MediaImitationChainNetwork", "MediaImitationChain"),
    ("audio", "AudioImitationChainNetwork", "AudioImitationChain"),
    ("video", "CameraImitationChainNetwork", "CameraImitationChain"),
    ("media_gibbs", "MediaGibbsNetwork", "MediaGibbsChain"),
    ("media_gibbs", "AudioGibbsNetwork", "AudioGibbsChain"),
    ("media_gibbs", "ImageGibbsNetwork", "ImageGibbsChain"),
    ("media_gibbs", "HtmlGibbsNetwork", "HtmlGibbsChain"),
    ("media_gibbs", "VideoGibbsNetwork", "VideoGibbsChain"),
]


@pytest.mark.parametrize("module, old, new", RENAMED_CLASSES)
def test_old_class_names(module, old, new):
    module = importlib.import_module(f"psynet.trial.{module}")
    with pytest.warns(FutureWarning, match=f"{old} has been renamed to {new}") as w:
        cls = getattr(module, old)
    assert w[0].filename == __file__
    assert cls is getattr(module, new)
    # Older exports name the class the old way.
    identity = cls.__mapper__.polymorphic_identity
    assert identity == f"{module.__name__}.{new}"
    assert CHAIN_TYPES[f"{module.__name__}.{old}"] == identity


# Names with no stored type, and those that experiments import from modules that only
# imported them.
REEXPORTED_CLASSES = [
    ("main", "NetworkTrialMaker", "BaseChainTrialMaker"),
    ("main", "NetworkTrialMakerState", "BaseChainTrialMakerState"),
    ("chain", "NetworkTrialMaker", "BaseChainTrialMaker"),
    ("chain", "TrialNetwork", "BaseChain"),
    ("experiment", "TrialNetwork", "BaseChain"),
    ("pytest_psynet", "TrialNetwork", "BaseChain"),
    ("chain", "count_completed_trials_for_network", "count_completed_trials_for_chain"),
    ("audio_gibbs", "AudioGibbsNetwork", "AudioGibbsChain"),
    ("media_gibbs", "GibbsNetwork", "GibbsChain"),
    ("record", "ImitationChainNetwork", "ImitationChain"),
    ("audio", "MediaImitationChainNetwork", "MediaImitationChain"),
    ("video", "MediaImitationChainNetwork", "MediaImitationChain"),
] + [
    (module, "ChainNetwork", "Chain")
    for module in ["gibbs", "graph", "imitation_chain", "mcmcp", "staircase", "static"]
]


def _import(module):
    package = "psynet" if module in ("experiment", "pytest_psynet") else "psynet.trial"
    return importlib.import_module(f"{package}.{module}")


@pytest.mark.parametrize("module, old, new", REEXPORTED_CLASSES)
def test_old_class_names_where_they_were_reexported(module, old, new):
    module = _import(module)
    with pytest.warns(FutureWarning, match=f"{old} has been renamed to {new}"):
        assert getattr(module, old) is getattr(module, new)


def test_unknown_module_attribute():
    with pytest.raises(AttributeError, match="no attribute 'NoSuchName'"):
        importlib.import_module("psynet.trial.chain").NoSuchName


class NameNode(ChainNode):
    def create_initial_seed(self, experiment, participant):
        return {}

    def summarize_trials(self, trials, experiment, participant):
        return {}

    def create_definition_from_seed(self, seed, experiment, participant):
        return seed


class NameTrial(ChainTrial):
    time_estimate = 1


class OwnChainNode(NameNode):
    """An experiment's node that already stored something called ``chain``."""

    chain = Column(String)
    chain_id = Column(Integer)


class OldAsset(FileAsset):
    """Overrides ``get_ancestors`` as it was in PsyNet 14."""

    def get_ancestors(self):
        return {
            "network": 7,
            "node": 8,
            "degree": 0,
            "trial": None,
            "participant": None,
        }


class Creator(CreateTrialMixin, ImitationChainTrial):
    time_estimate = 1


class Rater(SelectTrialMixin, ImitationChainTrial):
    time_estimate = 1


class CreateAndRateMaker(CreateAndRateTrialMakerMixin, ImitationChainTrialMaker):
    pass


def _maker(cls=ChainTrialMaker, **kwargs):
    args = dict(
        id_="names",
        node_class=NameNode,
        trial_class=NameTrial,
        chain_type="across",
        expected_trials_per_participant=1,
        max_trials_per_participant=1,
        chains_per_experiment=1,
        max_nodes_per_chain=2,
        recruit_mode="n_trials",
    )
    return cls(**{**args, **kwargs})


with pytest.warns(FutureWarning) as definition_warnings:

    class OldHooks(Chain):
        calls = []

        async_post_grow_cpu_heavy = False
        run_async_post_grow_network = True

        def async_post_grow_network(self):
            super().async_post_grow_network()
            self.calls.append("old hook")

        def balance_across_networks(self, values):
            return ["mine", super().balance_across_networks(values)]


class NewHooks(OldHooks):
    """Overrides, under the new names, what its parent class has under the old ones."""

    def async_post_grow(self):
        super().async_post_grow()
        self.calls.append("new hook")


class BothHooks(Chain):
    """Works with PsyNet 14 and 15, as a package might."""

    async_post_grow_cpu_heavy = False

    def async_post_grow(self):
        pass

    async_post_grow_network = async_post_grow


class PlainMixin:
    def async_post_grow_network(self):
        return "mixin"


with pytest.warns(FutureWarning, match="PlainMixin.async_post_grow_network"):

    class MixedIn(PlainMixin, Chain):
        async_post_grow_cpu_heavy = False


class OldNameMixin:
    def async_post_grow_network(self):
        super().async_post_grow_network()
        self.ran.append("old mixin")


class NewNameMixin:
    def async_post_grow(self):
        super().async_post_grow()
        self.ran.append("new mixin")


with pytest.warns(FutureWarning, match="async_post_grow_network has been renamed"):

    class OldThenNewMixin(OldNameMixin, NewNameMixin, Chain):
        async_post_grow_cpu_heavy = False
        ran = []

        def async_post_grow(self):
            super().async_post_grow()
            self.ran.append("class")

    class NewThenOldMixin(NewNameMixin, OldNameMixin, Chain):
        async_post_grow_cpu_heavy = False
        ran = []

        def async_post_grow_network(self):
            super().async_post_grow_network()
            self.ran.append("class")


class StaticMethod(Chain):
    @staticmethod
    def balance_across_chains(values):
        return values


class ClassMethod(Chain):
    @classmethod
    def balance_across_chains(cls, values):
        return cls, values


class ClassValued(GibbsTrialMaker):
    default_chain_class = BothHooks


def test_overrides_under_old_names_warn_where_they_are_defined():
    messages = [str(w.message) for w in definition_warnings]
    assert {w.filename for w in definition_warnings} == {__file__}
    assert messages == [
        "OldHooks.async_post_grow_network has been renamed to async_post_grow. "
        "The old name works until PsyNet 16.",
        "OldHooks.run_async_post_grow_network has been renamed to "
        "run_async_post_grow. The old name works until PsyNet 16.",
        "OldHooks.balance_across_networks has been renamed to "
        "balance_across_chains. The old name works until PsyNet 16.",
    ]


def test_overrides_under_old_names_are_used():
    assert OldHooks.run_async_post_grow is True
    assert MixedIn.async_post_grow(None) == "mixin"
    with pytest.warns(FutureWarning, match="BaseChain.run_async_post_grow_network"):
        assert BaseChain.run_async_post_grow_network is None
    assert BothHooks.async_post_grow is BothHooks.async_post_grow_network


def _members(base, renames):
    return [(base, old, new) for old, new in renames.items()]


@pytest.mark.parametrize(
    "base, old, new",
    _members(ChainTrialMaker, _RENAMED_TRIAL_MAKER_MEMBERS)
    + _members(Chain, _RENAMED_CHAIN_MEMBERS)
    + _members(NameNode, _RENAMED_NODE_MEMBERS)
    + _members(Experiment, _RENAMED_EXPERIMENT_MEMBERS),
)
def test_every_renamed_member_can_be_overridden_by_its_old_name(base, old, new):
    override = object()
    with pytest.warns(FutureWarning, match=f"Override.{old} has been renamed to {new}"):
        cls = type(base)("Override", (base,), {old: override, "__module__": old})
    assert getattr(cls, new) is override
    with pytest.warns(FutureWarning, match=f"Override.{old} has been renamed to {new}"):
        assert getattr(cls, old) is override


with pytest.warns(FutureWarning) as growth_warnings:

    class OldGrowthMaker(ChainTrialMaker):
        """Overrides the hooks around growth as an experiment for PsyNet 14 did."""

        calls = []

        def create_network(self, experiment, *args, **kwargs):
            self.calls.append("create_network")
            return super().create_network(experiment, *args, **kwargs)

        def network_is_ready_to_grow(self, network):
            self.calls.append("network_is_ready_to_grow")
            return super().network_is_ready_to_grow(network=network)

        def network_ready_to_grow_condition(self, network_cls=None, node_cls=None):
            self.calls.append("network_ready_to_grow_condition")
            return super().network_ready_to_grow_condition(network_cls=network_cls)

        def grow_network(self, network, experiment, check_readiness=True):
            self.calls.append("grow_network")
            return super().grow_network(
                network=network, experiment=experiment, check_readiness=check_readiness
            )

    class OldConstructorNode(NameNode):
        """Names the argument of Dallinger's constructor, as PsyNet 14 did."""

        def __init__(self, *args, network=None, **kwargs):
            super().__init__(*args, network=network, **kwargs)
            self.got_network = network

        def set_network(self, network):
            super().set_network(network)
            self.set_network_ran = True

    class OldExperiment(Experiment):
        grown = []

        @staticmethod
        def grow_networks():
            OldExperiment.grown.append(True)

        @classmethod
        def grow_network(cls, network_id):
            return "grown", network_id


def test_old_definitions_around_growth_warn():
    messages = " ".join(str(w.message) for w in growth_warnings)
    assert "OldGrowthMaker.grow_network has been renamed to grow_chain" in messages
    assert "The network argument of OldConstructorNode has been renamed" in messages
    assert "OldExperiment.grow_networks has been renamed to grow_chains" in messages


def test_an_old_experiment_growth_hook_is_polled():
    assert OldExperiment.grow_chains is not Experiment.grow_chains
    OldExperiment.grow_chains()
    assert OldExperiment.grown == [True]
    # The route passes the argument by its new name.
    assert OldExperiment.grow_chain(chain_id=1) == ("grown", 1)


def test_trial_maker_overrides_under_old_names():
    with pytest.warns(FutureWarning, match="has been renamed to") as w:

        class OldMaker(GibbsTrialMaker):
            randomize_dimension_order_per_network = True

            @property
            def default_network_class(self):
                assert issubclass(super().default_network_class, Chain)
                return OldHooks

    assert len(w) == 2
    assert OldMaker.randomize_dimension_order_per_chain is True
    maker = OldMaker.__new__(OldMaker)
    with pytest.warns(FutureWarning, match="GibbsTrialMaker.default_network_class"):
        assert maker.default_chain_class is OldHooks


@pytest.mark.parametrize(
    "cls, order",
    [
        (OldThenNewMixin, ["new mixin", "old mixin", "class"]),
        (NewThenOldMixin, ["old mixin", "new mixin", "class"]),
    ],
)
@pytest.mark.parametrize("name", ["async_post_grow", "async_post_grow_network"])
@pytest.mark.filterwarnings("ignore:.*has been renamed to:FutureWarning")
def test_mixins_and_classes_may_use_different_names(cls, order, name):
    cls.ran.clear()
    getattr(cls.__new__(cls), name)()
    assert cls.ran == order


def test_old_names_of_plain_attributes_can_be_set_and_read_on_instances():
    maker = GibbsTrialMaker.__new__(GibbsTrialMaker)
    with pytest.warns(FutureWarning, match="randomize_dimension_order_per_network"):
        maker.randomize_dimension_order_per_network = True
    assert maker.randomize_dimension_order_per_chain is True
    maker.randomize_dimension_order_per_chain = "changed"
    with pytest.warns(FutureWarning, match="randomize_dimension_order_per_network"):
        assert maker.randomize_dimension_order_per_network == "changed"


def test_old_names_see_methods_replaced_on_an_instance():
    chain = Chain.__new__(Chain)
    chain.__dict__["balance_across_chains"] = lambda values: "replaced"
    with pytest.warns(FutureWarning, match="balance_across_networks"):
        assert chain.balance_across_networks([1]) == "replaced"


def test_class_defaults_under_old_argument_names():
    with pytest.warns(FutureWarning, match="WithDefault.wait_for_networks"):

        class WithDefault(ChainTrialMaker):
            wait_for_networks = False

    assert WithDefault.wait_for_chains is False
    maker = _maker(WithDefault, wait_for_chains=True)
    with pytest.warns(FutureWarning, match="WithDefault.wait_for_networks"):
        assert maker.wait_for_networks is True


def test_every_kind_of_member_works_by_its_old_name():
    with pytest.warns(FutureWarning, match="StaticMethod.balance_across_networks"):
        assert StaticMethod.__new__(StaticMethod).balance_across_networks([1]) == [1]
    with pytest.warns(FutureWarning, match="ClassMethod.balance_across_networks"):
        assert ClassMethod.balance_across_networks([1]) == (ClassMethod, [1])
    maker = ClassValued.__new__(ClassValued)
    with pytest.warns(FutureWarning, match="ClassValued.default_network_class"):
        assert maker.default_network_class is BothHooks


OLD_ARGUMENTS = [
    ("network_class", "chain_class", OldHooks),
    ("wait_for_networks", "wait_for_chains", True),
    (
        "allow_revisiting_networks_in_across_chains",
        "allow_revisiting_chains",
        True,
    ),
]


@pytest.mark.parametrize("old, new, value", OLD_ARGUMENTS)
def test_old_arguments(old, new, value):
    match = f"{old} has been renamed to {new}"
    with pytest.warns(FutureWarning, match=match) as w:
        maker = _maker(**{old: value})
    assert len(w) == 1 and w[0].filename == __file__
    assert getattr(maker, new) is value
    with pytest.warns(FutureWarning, match=match):
        assert getattr(maker, old) is value
    with pytest.warns(FutureWarning, match=match):
        setattr(maker, old, None)
    assert getattr(maker, new) is None
    with pytest.raises(TypeError, match=f"both {old} and {new}"):
        _maker(**{old: value, new: value})


def test_old_arguments_of_a_subclass_that_passes_them_on():
    class PassesOn(ChainTrialMaker):
        def __init__(self, *, wait_for_networks=True, **kwargs):
            super().__init__(wait_for_networks=wait_for_networks, **kwargs)

    with pytest.warns(FutureWarning, match="wait_for_networks"):
        assert _maker(PassesOn).wait_for_chains is True


@pytest.mark.parametrize(
    "maker_class, old",
    [
        (GraphChainTrialMaker, "wait_for_networks"),
        (GraphChainTrialMaker, "allow_revisiting_networks_in_across_chains"),
        (GeometricStaircaseTrialMaker, "network_class"),
    ],
)
def test_every_constructor_that_names_an_argument_takes_its_old_name(maker_class, old):
    # Other arguments are missing, which is reported only once the old name is accepted.
    with pytest.warns(FutureWarning, match=old):
        with pytest.raises(TypeError, match="missing .* required"):
            maker_class(**{old: None})


class ExplicitMaker(ImitationChainTrialMaker):
    """An experiment's own trial maker, which names an argument the old way."""

    def __init__(
        self,
        *,
        id_,
        node_class,
        trial_class,
        chain_type,
        max_nodes_per_chain,
        trials_per_node=None,
        wait_for_networks=False,
    ):
        super().__init__(
            id_=id_,
            node_class=node_class,
            trial_class=trial_class,
            chain_type=chain_type,
            trials_per_node=trials_per_node,
            max_nodes_per_chain=max_nodes_per_chain,
            wait_for_networks=wait_for_networks,
            expected_trials_per_participant=1,
            max_trials_per_participant=1,
            chains_per_experiment=1,
            recruit_mode="n_trials",
        )


class CreateAndRateExplicitMaker(CreateAndRateTrialMakerMixin, ExplicitMaker):
    pass


@pytest.mark.parametrize(
    "maker_class, argument",
    [
        (CreateAndRateMaker, "wait_for_networks"),
        (CreateAndRateExplicitMaker, "wait_for_networks"),
        (CreateAndRateExplicitMaker, "wait_for_chains"),
    ],
)
def test_old_arguments_of_a_create_and_rate_trial_maker(maker_class, argument):
    kwargs = dict(
        id_="names",
        n_creators=2,
        n_raters=2,
        node_class=CreateAndRateNode,
        creator_class=Creator,
        rater_class=Rater,
        rate_mode="select",
        include_previous_iteration=False,
        target_selection_method="all",
        start_nodes=[CreateAndRateNode(context={}, seed={})],
        chain_type="across",
        expected_trials_per_participant=1,
        max_trials_per_participant=1,
        chains_per_experiment=1,
        max_nodes_per_chain=2,
        recruit_mode="n_trials",
    )
    with pytest.warns(FutureWarning, match="wait_for_networks"):
        maker = maker_class(**kwargs, **{argument: True})
    assert maker.wait_for_chains is True


def test_new_names_do_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _maker(chain_class=NewHooks, wait_for_chains=True, allow_revisiting_chains=True)


def _chain(maker, chain_class=Chain, node_class=NameNode):
    chain = chain_class(
        trial_maker_id=maker.id,
        start_node=node_class(definition={}),
        experiment=get_experiment(),
        chain_type="across",
        trials_per_node=1,
        target_n_nodes=2,
    )
    db.session.flush()
    return chain


def _trial(node, participant):
    trial = NameTrial(
        experiment=get_experiment(),
        node=node,
        participant=participant,
        propagate_failure=False,
        is_repeat_trial=False,
    )
    db.session.add(trial)
    db.session.flush()
    return trial


@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("timeline")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
class TestStoredChains:
    @pytest.fixture
    def participant(self, db_session):
        from psynet.participant import Participant

        participant = Participant(
            experiment=get_experiment(),
            recruiter_id="hotair",
            worker_id="w",
            hit_id="h",
            assignment_id="a",
            mode="debug",
        )
        db.session.add(participant)
        db.session.flush()
        return participant

    def test_queries_by_chain(self, participant):
        maker = _maker()
        chain, other = _chain(maker), _chain(maker)
        for cls, item in [
            (NameNode, chain.head),
            (NameTrial, _trial(chain.head, participant)),
        ]:
            assert item.chain is chain and item.chain_id == chain.id
            assert cls.query.filter_by(chain=chain).one() is item
            assert cls.query.filter_by(chain_id=chain.id).one() is item
            assert cls.query.filter(cls.chain == chain).one() is item
            assert cls.query.join(cls.chain).filter(Chain.id == chain.id).one() is item
            assert cls.query.options(joinedload(cls.chain)).get(item.id) is item
            alias = aliased(cls)
            rows = db.session.query(alias).filter(alias.chain_id == chain.id)
            assert rows.one() is item
            assert "chain" not in item.to_dict() and "chain_id" not in item.to_dict()
        trial = NameTrial.query.one()
        trial.chain = other
        db.session.flush()
        assert trial.network is other and trial.network_id == other.id

    def test_an_experiment_can_store_its_own_chain(self, db_session):
        chain = _chain(_maker(), node_class=OwnChainNode)
        chain.head.chain = "mine"
        db.session.flush()
        db.session.expire_all()
        assert OwnChainNode.query.filter_by(chain="mine").one().network is chain
        assert not hasattr(GenericTrialNode, "chain")

    def test_an_experiments_own_chain_id_does_not_affect_growth(self, db_session):
        maker = _maker(node_class=OwnChainNode)
        chain = maker.create_chain(get_experiment())
        node = chain.head
        node.chain, node.chain_id = "mine", 25
        assert maker.grow_chain(chain, get_experiment(), check_readiness=False)
        assert chain.head is not node and chain.head.network is chain
        chain.head.chain = "mine"
        chain.head.fail(reason="test")
        assert chain.head is node
        node.fail(reason="test")
        assert chain.failed

    def test_asset_ancestors_by_old_names(self, db_session):
        chain = _chain(_maker())
        asset = OldAsset(__file__, local_key="a", parent=chain.head)
        with pytest.warns(FutureWarning, match="The key network"):
            assert asset.generate_key_within_module_child_ids()[0] == "chain_7"
        asset = FileAsset(__file__, local_key="a", parent=chain.head)
        with pytest.warns(FutureWarning, match="The key network"):
            assert asset.get_ancestors()["network"] == chain.id
        with pytest.warns(FutureWarning, match="The key network"):
            assert asset.get_ancestors().get("network") == chain.id
        assert asset.get_ancestors().get("other") is None

    def test_references_by_old_class_names(self, db_session):
        chain = _chain(_maker())
        reference = serialize(chain)
        assert unserialize(reference) is chain
        with pytest.warns(FutureWarning, match="ChainNetwork"):
            old = reference.replace("chain.Chain", "chain.ChainNetwork")
            assert unserialize(old) is chain

    def test_old_names_of_stored_attributes(self, db_session):
        chain = _chain(_maker(chain_class=NewHooks), NewHooks)
        old = "async_post_grow_network_required"
        with pytest.warns(FutureWarning, match=f"{old} has been renamed"):
            assert getattr(chain, old) is True
        with pytest.warns(FutureWarning, match=f"{old} has been renamed"):
            assert Chain.query.filter_by(**{old: True}).one() is chain
        state = ChainTrialMakerState(_maker(), participant=None)
        with pytest.warns(FutureWarning, match="participated_networks"):
            state.participated_networks = [chain.id]
        assert state.participated_chains == [chain.id]

    @pytest.mark.filterwarnings("ignore:.*has been renamed to:FutureWarning")
    def test_growth_runs_overrides_under_old_names(self, db_session):
        maker = _maker(OldGrowthMaker, node_class=OldConstructorNode)
        OldGrowthMaker.calls.clear()
        chain = maker.create_chain(get_experiment())
        assert chain.head.set_network_ran and chain.head.got_network is None
        assert maker.grow_chain(chain, get_experiment(), check_readiness=False)
        db.session.flush()
        assert chain.head.degree == 1 and chain.head.got_network is chain
        assert not maker.chain_is_ready_to_grow(chain)
        assert maker.get_chains_ready_to_grow(network_ids=[chain.id]) == []
        assert OldGrowthMaker.calls == [
            "create_network",
            "grow_network",
            "network_is_ready_to_grow",
            "network_ready_to_grow_condition",
        ]
        assert maker.networks == maker.chains and chain in maker.chains
        assert maker.n_networks == len(maker.chains)

    @pytest.mark.filterwarnings("ignore:.*has been renamed to:FutureWarning")
    def test_assets_jobs_errors_and_groups_by_old_names(self, db_session):
        chain = _chain(_maker())
        for cls, args in [
            (ErrorRecord, {"error": "an error"}),
            (WorkerAsyncJob, {"function": print, "cpu_heavy": False}),
        ]:
            item = cls(**args, network=chain)
            db.session.add(item)
            db.session.flush()
            assert item.chain is item.network is chain
            assert item.chain_id == item.network_id == chain.id
            assert cls.query.filter_by(network_id=chain.id).one() is item
        for cls in (Asset, AssetChain):
            assert cls.network_id is cls.chain_id
        group = SyncGroup()
        chain.sync_group = group
        assert group.networks == group.chains == [chain]

    def test_the_old_growth_hook_runs(self, db_session):
        maker = _maker(chain_class=NewHooks)
        chain = _chain(maker, NewHooks)
        assert chain.async_post_grow_required is True
        OldHooks.calls.clear()
        with pytest.warns(FutureWarning, match="BaseChain.*async_post_grow_network"):
            chain.call_async_post_grow_network()
        assert OldHooks.calls == ["old hook", "new hook"]
        with pytest.warns(FutureWarning, match="Chain.balance_across_networks"):
            assert chain.balance_across_chains(["a"]) == ["mine", "a"]
