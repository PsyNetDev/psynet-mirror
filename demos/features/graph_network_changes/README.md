# A network that changes on a schedule

A `GraphChainTrialMaker` whose network starts as a 2 × 2 grid, gains a third
row at generation 2 and loses its top-left corner at generation 3. It is the
smallest graph chain demo to start from.

## What participants do

The town is planning an outdoor concert. Will it rain before sunset?
Each participant gets a local weather observation and sees earlier forecasts
from their station and its neighbours. They choose “Rain” or “No rain”.
Their answer becomes their station’s next forecast.

## What it shows

- `plan_generation`, which PsyNet calls once per generation before that
  generation's first node is created, returning a fixed schedule of changes.
- `wait_for_previous_generation=False`, because the changes don't depend on
  the answers, so each vertex starts a generation as soon as its neighbours
  are ready.
- What the changes mean, in the bot checks: the new row starts at
  generation 2 from the row above, and its vertices see each other from
  generation 3; the removed corner takes no trials at generation 3, but its
  last answers still feed its neighbours' generation 3 nodes.

## Data you get

The node and trial tables, and the `GraphChainVertex`, `GraphChainEdge` and
`GraphChainGeneration` tables, from which you can rebuild the grid at each
generation.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
