# README

A `GraphChainTrialMaker` whose nodes are answered by teams playing a live
game. Two chains of teams learn from each other: at each generation, a team of
two sees its own chain's previous estimate and the linked chain's, and each
teammate guesses a number. The team's estimate, the mean guess, goes down its
chain and along its link to the other chain's next team.

The trial maker sets `sync_group_type="team"` and `groups_per_node=1`, so
one team answers each node. The trial's `show_trial` returns a `PlayLiveGame` whose
settings come from the node's content, and the node's `summarize_trials`
turns the teammates' answers, which are all the game's outcome, into the
team's estimate.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
