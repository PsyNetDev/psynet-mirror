import pytest
from dallinger import db

from psynet.pytest_psynet import path_to_test_experiment
from psynet.trial.main import BaseChain


def make_mcmcp_node(cls, experiment):
    seed = {"age": 55}
    chain = BaseChain(
        trial_maker_id="mcmcp",
        experiment=experiment,
    )
    chain.trials_per_node = (
        3  # This is a hack but it's a simple way to make the tests work
    )
    return cls(
        seed=seed,
        degree=1,
        chain=chain,
        experiment=experiment,
        propagate_failure=False,
        participant=None,
    )


def make_mcmcp_trial(cls, experiment, node, participant, answer):
    t = cls(
        experiment,
        node,
        participant=participant,
        propagate_failure=False,
        is_repeat_trial=False,
    )
    t.answer = answer
    return t


def summarize_trials(trial_class, experiment_object, node, participant, answers):
    trials = [
        make_mcmcp_trial(
            trial_class, experiment_object, node, participant=participant, answer=answer
        )
        for answer in answers
    ]
    return node.summarize_trials(trials, experiment_object, participant)


@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("mcmcp")], indirect=True
)
def test_trial_to_dict(experiment_module, experiment_object, participant):
    node = make_mcmcp_node(experiment_module.CustomNode, experiment_object)
    trial_class = experiment_module.CustomTrial
    trial = make_mcmcp_trial(
        trial_class,
        experiment_object,
        node,
        participant=participant,
        answer=[{"role": "proposal"}],
    )
    trial_dict = trial.to_dict()

    # Test that the definition is unpacked into separate columns
    assert trial_dict["current_state"] == trial.definition["current_state"]
    assert trial_dict["proposal"] == trial.definition["proposal"]
    assert trial_dict["ordered"] == trial.definition["ordered"]

    # Unpacking a dictionary that contains the 'answer' field should not clobber the original answer column
    trial_2 = make_mcmcp_trial(
        trial_class,
        experiment_object,
        node,
        participant=participant,
        answer={"answer": "123"},
    )
    trial_dict_2 = trial_2.to_dict()
    assert trial_dict_2["answer"] == {"answer": "123"}


@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("mcmcp")], indirect=True
)
def test_trial_accessors(experiment_module, experiment_object, participant):
    node = make_mcmcp_node(experiment_module.CustomNode, experiment_object)
    trial_class = experiment_module.CustomTrial
    trial = make_mcmcp_trial(
        trial_class,
        experiment_object,
        node,
        participant=participant,
        answer=[{"role": "proposal"}],
    )
    db.session.commit()

    assert node.chain.all_trials[0].id == trial.id
    assert node.chain.alive_trials[0].id == trial.id
    assert len(node.chain.failed_trials) == 0

    trial.fail()
    db.session.commit()

    assert node.chain.all_trials[0].id == trial.id
    assert len(node.chain.alive_trials) == 0
    assert len(node.chain.failed_trials) == 1


@pytest.mark.usefixtures("in_experiment_directory")
@pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("mcmcp")], indirect=True
)
def test_summarize(experiment_module, experiment_object, participant):
    node = make_mcmcp_node(experiment_module.CustomNode, experiment_object)

    trial_class = experiment_module.CustomTrial

    assert (
        summarize_trials(
            trial_class,
            experiment_object,
            node,
            participant,
            answers=[{"role": "proposal"}],
        )
        == node.definition["proposal"]
    )

    assert (
        summarize_trials(
            trial_class,
            experiment_object,
            node,
            participant,
            answers=[{"role": "current_state"}],
        )
        == node.definition["current_state"]
    )

    assert (
        summarize_trials(
            trial_class,
            experiment_object,
            node,
            participant,
            answers=[
                {"role": "proposal"},
                {"role": "proposal"},
                {"role": "current_state"},
            ],
        )
        == node.definition["proposal"]
    )

    assert (
        summarize_trials(
            trial_class,
            experiment_object,
            node,
            participant,
            answers=[
                {"role": "proposal"},
                {"role": "current_state"},
                {"role": "current_state"},
            ],
        )
        == node.definition["current_state"]
    )

    assert summarize_trials(
        trial_class,
        experiment_object,
        node,
        participant,
        answers=[{"role": "proposal"}, {"role": "current_state"}],
    ) in [node.definition["current_state"], node.definition["proposal"]]
