"""The stag hunt demo's rules: who catches what, and where the animals go."""

import random

import pytest

from psynet.experiment import import_local_experiment
from psynet.live_game import Reject
from psynet.live_game.testing import LocalGame
from psynet.pytest_psynet import path_to_demo_experiment


@pytest.mark.parametrize(
    "experiment_directory", [path_to_demo_experiment("stag_hunt_live")], indirect=True
)
@pytest.mark.usefixtures("in_experiment_directory")
class TestStagHuntLive:
    @pytest.fixture
    def demo(self):
        return import_local_experiment()["module"]

    @pytest.fixture
    def game(self, demo):
        """A game in which nobody stands near anything."""
        game = LocalGame(demo.StagHunt, players=2)
        game.state.update(
            hunters=[[0, 8], [8, 8]],
            targets=[[0, 8], [8, 8]],
            stag=[4, 0],
            rabbits=[[0, 0], [8, 0]],
        )
        return game

    def test_a_hunter_walks_a_square_a_tick_and_stops_at_the_chosen_one(
        self, demo, game
    ):
        game.send(0, demo.Go(x=2, y=8))
        for n, x in enumerate([1, 2, 2]):
            game.tick(n + 1)
            assert game.state["hunters"] == [[x, 8], [8, 8]]

    def test_nobody_can_leave_the_meadow(self, demo, game):
        with pytest.raises(Reject, match="outside the meadow"):
            game.send(0, demo.Go(x=9, y=0))

    def test_a_rabbit_goes_to_the_hunter_who_steps_on_it(self, demo, game):
        game.state["rabbits"][0] = [1, 8]
        game.send(0, demo.Go(x=1, y=8))
        game.tick(1)
        assert game.state["points"] == [demo.RABBIT_POINTS, 0]
        assert game.state["rabbits_caught"] == [1, 0]
        assert game.state["rabbits"][0] != [1, 8]

    def test_the_stag_takes_two_hunters_at_the_same_moment(self, demo, game):
        state = game.state
        # The one hunter next to it gets nothing.
        state.update(hunters=[[4, 1], [8, 8]], targets=[[4, 1], [8, 8]])
        game.tick(1)
        assert state["points"] == [0, 0]
        state["stag"] = [4, 0]
        state.update(hunters=[[4, 1], [5, 0]], targets=[[4, 1], [5, 0]])
        game.tick(2)
        assert state["points"] == [demo.STAG_POINTS] * 2
        assert state["stags_caught"] == [1, 1]
        assert state["latest"]["hunters"] == [0, 1]

    def test_animals_run_from_hunters_and_stay_on_free_squares(self, demo, game):
        random.seed(20261224)
        state = game.state
        state["hunters"][0] = [4, 2]
        assert (
            demo.animal_step([4, 4], state) == [4, 5]
            or demo.distance(demo.animal_step([4, 4], state), [4, 2]) == 3
        )
        for n in range(235):
            for player in range(2):
                message = game.bot(player, now=n / 4)
                if message is not None:
                    game.send(player, message, now=n / 4)
            game.tick(n / 4)
            animals = [state["stag"], *state["rabbits"]]
            assert all(demo.on_meadow(square) for square in animals)
            assert len({tuple(square) for square in animals}) == len(animals)
        assert (
            sum(state["points"])
            == sum(state["rabbits_caught"]) * (demo.RABBIT_POINTS)
            + sum(state["stags_caught"]) * demo.STAG_POINTS
        )
        assert min(state["stags_caught"]) > 0

    def test_the_outcome_pays_each_player_their_own_points(self, demo, game):
        game.state.update(points=[7, 5], rabbits_caught=[2, 0], stags_caught=[1, 1])
        outcome = game.outcome()
        assert game.answer(0)["points"] == 7
        reward = demo.StagHunt().performance_reward
        assert reward(outcome, "finished", 1) == pytest.approx(5 * demo.BONUS_PER_POINT)
