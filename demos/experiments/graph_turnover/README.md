# Lineage turnover

Lineages that end and are replaced in a network of transmission chains,
loosely after the replacement design of Jacobs and Campbell (1961), where an
exaggerated estimate was seeded in a group and members were replaced over
generations.

## What participants do

Each participant sees the previous estimates of a line's length from their
lineage and its neighbours, and gives their own. Four lineages start in a
ring, all seeded with an exaggerated estimate.

## What it shows

- A network change that depends on the answers. After each generation,
  `plan_generation` reads the estimates with `get_outputs`, ends the lineage
  whose estimate strayed furthest from the group's mean, and starts a
  newcomer lineage that learns from two randomly chosen lineages.
- An added vertex without content of its own, with `"seed": None`.
- Because the trial maker overrides `plan_generation`, no lineage starts a
  generation until every lineage has finished the one before.

## Data you get

The node and trial tables, and the `GraphChainGeneration` table, which
records each generation's change: which lineage ended and which started.
`GraphChainVertex` records the generations each lineage ran for.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
