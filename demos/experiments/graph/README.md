# Necklaces on a lattice

A graph chain on a 3 x 3 lattice, run as two independent populations.

## What participants do

Each trial shows the necklace of colored beads on one vertex and the
necklaces of its neighbours. The participant chooses the one they like most,
then recolors a random necklace to match it. Their copy becomes the vertex's
next necklace.

## What it shows

- `GraphChainTrialMaker` with a `lattice` network structure, and
  `summarize_trials` combining a node's answers into its output.
- Two populations, from a list of two structures. Each participant stays in
  one population.
- Blocks and participant groups on a graph: each row of the grid is a block
  and each column a participant group, so each participant answers one
  vertex in each row of their column. These vertices are linked, so
  participants can also carry ideas between them in memory. If your study
  needs chains to influence each other only along the links, give each
  participant one trial.

## Data you get

The node and trial tables, with each node's `population`, `vertex_id` and
`degree` (its generation), and the `GraphChainPopulation`,
`GraphChainVertex` and `GraphChainEdge` tables, from which you can rebuild
each population's network.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
