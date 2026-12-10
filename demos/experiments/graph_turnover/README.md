# README

Lineage turnover in a network of transmission chains, loosely after the
replacement design of Jacobs and Campbell (1961), where an exaggerated
estimate was seeded in a group and members were replaced over generations.

Four lineages start in a ring, all seeded with an exaggerated estimate of a
line's length. Each participant sees the previous estimates of their lineage
and its neighbours, and gives their own. After each generation, the lineage
whose estimate strayed furthest from the group's mean ends, and a newcomer
lineage starts. The newcomer has no estimate of its own and learns from two
randomly chosen lineages.

The choice depends on the whole previous generation, so the trial maker sets
`wait_for_previous_generation=True`. No lineage starts a generation until
every lineage has finished the one before. Then `plan_generation` reads the
answers with `get_nodes` and returns the change, giving the newcomer no
starting estimate with `"seed": None`. The `GraphChainGeneration` table in the export
records each generation's change.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
