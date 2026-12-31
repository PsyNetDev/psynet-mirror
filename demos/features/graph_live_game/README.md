# Teams at each step

A `GraphChainTrialMaker` whose nodes are answered by teams playing a live
game, so that each chain stands for a lineage of teams.

## What participants do

Two teammates see opposite views of the same jar of jelly beans. They see
the two starting estimates or, later, the two previous teams' estimates.
Each guesses the total privately. They then learn their team's rounded mean
and the actual count. Both chains receive the team estimate, not the count.
If a team runs out of time before anyone guesses, its chain keeps the previous
team's estimate.

## What it shows

- `sync_group_type="team"` with `groups_per_node=1`, so one team answers each
  node.
- A trial whose `show_trial` returns a `PlayLiveGame` with settings from the
  node's content.
- A `summarize_trials` that turns the teammates' answers, which are all the
  game's outcome, into the team's estimate.

## Data you get

The node and trial tables, with each trial's `sync_group_id` identifying the
team, and the live game's own records of each game. A trial whose answer has
an `estimate` of `None` belongs to a team that didn't guess.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
