# Cooperation when people choose their partners

One of the example studies on the
[social transmission networks](https://psynetdev.gitlab.io/PsyNet/design/transmission_networks.html)
design page. Groups of four play several rounds with the same people, each
member holding one vertex of a ring.

## What participants do

Each round, a member sees how many points they earned last round and what
their neighbours chose, then chooses whether to cooperate: cooperating costs
them 50 points for each neighbour and gives each neighbour 100. Groups
alternate between two conditions. In the "fixed" condition the network stays
a ring. In the "changing" condition, a second page lets members cut links and
ask for new ones. A cut takes effect on its own, and a new link needs both
people to ask for it.

## What it shows

- `HeldGraphChainTrialMaker`, with groups alternating between conditions
  through a `network_structure` function.
- `score_generation`, which computes each member's points from a whole round
  once, and stores them as the nodes' scores for the next round to show.
- An adaptive network: `RewiringTrialMaker.plan_generation` reads the last
  round's choices with `get_outputs` and returns the next round's network.
- Bots with a strategy: one always free rides, and `test_check_bots` checks
  that the "changing" networks cut it off.

## Data you get

The node and trial tables, with each node's choice, its `score` (the
member's points) and the group that played it, the `GraphChainPopulation`
table with each group's condition as its label, and the
`GraphChainGeneration` table with each round's rewiring.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
