"""The names that said "network" before PsyNet 15 keep working, with a warning."""

import importlib
import warnings

import pytest
from dallinger import db
from sqlalchemy import Column, String, text
from sqlalchemy.orm import aliased, joinedload

from psynet.experiment import get_experiment
from psynet.pytest_psynet import path_to_test_experiment
from psynet.serialize import serialize, unserialize
from psynet.trial.chain import Chain, ChainNode, ChainTrial, ChainTrialMaker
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
from psynet.trial.main import GenericTrialNode, TrialNetwork
from psynet.trial.staircase import GeometricStaircaseTrialMaker

RENAMED_CLASSES = [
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
    # Stored rows, and so exports from every version, name the class like this.
    assert cls.__mapper__.polymorphic_identity == f"{module.__name__}.{old}"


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
    assert TrialNetwork.run_async_post_grow_network is None
    assert BothHooks.async_post_grow is BothHooks.async_post_grow_network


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


def test_old_arguments_of_a_create_and_rate_trial_maker():
    with pytest.warns(FutureWarning, match="wait_for_networks"):
        maker = CreateAndRateMaker(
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
            wait_for_networks=True,
        )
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

    def test_rows_and_references_keep_their_names(self, db_session):
        chain = _chain(_maker())
        stored = db.session.execute(
            text("SELECT type FROM network WHERE id = :id"), {"id": chain.id}
        ).scalar_one()
        assert stored == "psynet.trial.chain.ChainNetwork"
        reference = serialize(chain)
        assert unserialize(reference) is chain
        with pytest.warns(FutureWarning, match="ChainNetwork"):
            old = reference.replace("chain.Chain", "chain.ChainNetwork")
            assert unserialize(old) is chain

    def test_the_old_growth_hook_runs(self, db_session):
        maker = _maker(chain_class=NewHooks)
        chain = _chain(maker, NewHooks)
        assert chain.async_post_grow_network_required is True
        OldHooks.calls.clear()
        with pytest.warns(FutureWarning, match="TrialNetwork.async_post_grow_network"):
            chain.call_async_post_grow_network()
        assert OldHooks.calls == ["old hook", "new hook"]
        with pytest.warns(FutureWarning, match="Chain.balance_across_networks"):
            assert chain.balance_across_chains(["a"]) == ["mine", "a"]
