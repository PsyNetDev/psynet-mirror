# Teams at each step

A `GraphChainTrialMaker` whose nodes are answered by teams playing a live
game, so that each chain stands for a lineage of teams.

## What participants do

Participants play in teams of two. A team sees its own chain's previous
estimate and the linked chain's, and each teammate guesses a number. The
team's estimate, the mean guess, goes down its chain and along its link to
the other chain's next team.

## What it shows

- `sync_group_type="team"` with `groups_per_node=1`, so one team answers each
  node.
- A trial whose `show_trial` returns a `PlayLiveGame` with settings from the
  node's content.
- A `summarize_trials` that turns the teammates' answers, which are all the
  game's outcome, into the team's estimate.

## Data you get

The node and trial tables, with each trial's `sync_group_id` identifying the
team, and the live game's own records of each game.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
