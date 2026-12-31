# Cooperation when people choose their partners

Does cooperation last when people can cut their ties to those who exploit
them? This is a small version of Rand, Arbesman and Christakis,
[Dynamic social networks promote cooperation in experiments with humans](https://doi.org/10.1073/pnas.1108243108)
(*PNAS*, 2011). It is one of the example studies on the
[social transmission networks](https://psynetdev.gitlab.io/PsyNet/design/transmission_networks.html)
design page.

## The comparison

Groups of four alternate between two conditions. In the "fixed" condition the
network stays a ring. In the "changing" condition, members can cut links and
ask for new ones after every round.

## What participants do

A group plays several rounds together, and nobody is told when the last one
is. Each round, a member sees a picture of all the links in the group, how many
points they have earned and what their neighbours chose last round. They then
choose whether to cooperate: cooperating costs them 50 points for each
neighbour and gives each neighbour 100. Someone who answers too late leaves the
group, and counts as not cooperating in that round. The last page shows each
member's total. In the
"changing" condition a second page shows the links. A cut takes effect on its
own, and a new link needs both people to ask for it.

## What it shows

- `HeldGraphChainTrialMaker`, with groups alternating between conditions
  through a `network_structure` function.
- `score_generation`, which computes each member's points from a whole round
  once, and stores them as the nodes' scores for the next round to show.
- An adaptive network: `RewiringTrialMaker.plan_generation` reads the last
  round's choices with `get_outputs` and returns the next round's network.
- Bots with a strategy: one always free rides, and `test_check_bots` checks
  that the "changing" networks cut it off.

## What the demo simplifies

| | This demo | The study |
| --- | --- | --- |
| Group size | 4 | About 20 |
| First network | A ring | A fifth of all possible links, at random |
| Ending | Always 4 rounds, and people aren't told | After each round, an 80% chance of another, and people were told so |
| Which links can change | All of them, after every round | A random 10% or 30% of pairs each round |
| Who decides | Either person can cut a link; both must agree to a new one | One of the two, picked at random, both to cut and to link |

The study also had a condition in which links were redrawn at random.

## Running it

A group starts once four people are waiting. Someone who waits five minutes
without a full group is failed and leaves. To recruit more people than
the first batch, give the trial maker a `target_n_participants`.

## Data you get

The node and trial tables, with each node's choice, its `score` (the
member's points) and the group that played it, the `GraphChainPopulation`
table with each group's condition as its label, and the
`GraphChainGeneration` table with each round's rewiring.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
