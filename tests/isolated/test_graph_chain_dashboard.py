import pytest

from psynet.pytest_psynet import path_to_demo_feature
from psynet.utils import get_authenticated_session


@pytest.mark.parametrize(
    "experiment_directory",
    [path_to_demo_feature("graph_network_changes")],
    indirect=True,
)
def test_graph_chain_trial_maker_gets_a_dashboard_page(launched_experiment):
    base_url = launched_experiment.base_url
    session = get_authenticated_session(base_url)

    index = session.get(f"{base_url}/dashboard/index").text
    page_url = "/dashboard/trial_maker?trial_maker_id=growing_grid"
    assert page_url in index
    assert "Graph: growing_grid" in index

    page = session.get(f"{base_url}{page_url}")
    page.raise_for_status()
    assert "cytoscape.min.js" in page.text

    data = session.get(
        f"{base_url}/dashboard/trial_maker/data?trial_maker_id=growing_grid"
    )
    (population,) = data.json()["populations"]
    assert [v["id"] for v in population["vertices"]] == [0, 1, 2, 3]
    assert (
        session.get(f"{base_url}/dashboard/trial_maker?trial_maker_id=nope").status_code
        == 404
    )
