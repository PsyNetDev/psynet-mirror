# README

Cooperation when people choose their partners, one of the example studies
on the social transmission networks design page. Groups of four play
several rounds with the same people (`vertex_holders=VertexHolders()`), each member holding
one vertex of a ring.

Each round, a member sees how many points they earned last round and what
their neighbours chose, then chooses whether to cooperate: cooperating
costs them 50 points for each neighbour and gives each neighbour 100.
Groups alternate between two conditions. In the "fixed" condition the
network stays a ring. In the "changing" condition, a second page lets
members cut links and ask for new ones. A cut takes effect on its own, and
a new link needs both people to ask for it.

The rewiring happens in `RewiringTrialMaker.plan_generation`, which reads
the last round's choices with `get_outputs` and returns the next round's
network change. Because the change depends on everyone's answers, the
group moves from round to round together.

Among the bots, one always free rides, and the others cooperate when at
least half their neighbours did, cut links to defectors and ask to link
with everyone else. `test_check_bots` checks that the "fixed" networks stay
rings and that the "changing" ones cut the free rider off.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
