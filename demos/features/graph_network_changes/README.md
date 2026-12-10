# README

A `GraphChainTrialMaker` whose network changes on a fixed schedule. It starts
as a 2 × 2 grid, gains a third row at generation 2 and loses its top-left
corner at generation 3. Each participant sees the numbers of one vertex and
its neighbours and enters their average.

The trial maker overrides `plan_generation`, which PsyNet calls once per
generation before that generation's first node is created. The bot checks show
what the changes mean:

- the new row starts at generation 2 from the row above, and its vertices
  only see each other from generation 3;
- the removed corner takes no trials at generation 3, but its last trials
  still feed its neighbours' generation 3 nodes.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
