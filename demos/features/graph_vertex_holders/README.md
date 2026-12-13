# The same people throughout

The smallest `HeldGraphChainTrialMaker` demo: groups of three each get their
own copy of a four-person ring, and each member holds one vertex for the
whole game.

## What participants do

Everyone sees a pattern of dots for 1.5 seconds and estimates the count.
In two further rounds, members can revise their estimates after seeing
their neighbours' previous answers. Animal stickers identify the players;
an estimate carried over without an answer is labelled separately.

## What it shows

- Rounds with the same people throughout: every vertex grows at once when
  the group finishes a round.
- `content_without_responses`: the fourth vertex has nobody on it, so every
  round its node has no responses. An estimate is a state, so the vertex
  keeps it, and its neighbours keep seeing it.

## Data you get

The node and trial tables, with the group that played each trial in
`sync_group_id`, and nodes nobody answered marked `output_without_responses`.
Each group's population is in the `GraphChainPopulation` table.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
