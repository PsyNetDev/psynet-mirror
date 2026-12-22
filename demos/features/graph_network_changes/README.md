# A network that changes on a schedule

A `GraphChainTrialMaker` whose network starts as a 2 × 2 grid, gains a third
row at generation 2 and loses its top-left corner at generation 3.

## What participants do

Each participant works a shift at a radio station. The station and its
neighbours picked up the same six messages, each through different static.
For each message, the participant picks the word they hear. Then they listen
again and choose the word for their station’s log, usually after seeing what
their station and its neighbours logged before. At the end they see which
words were right. Their final words become their station’s log for the next
participants. It takes about two minutes, and needs sound.

## What it shows

- A node that holds a list. All six messages belong to one trial, so a longer
  task still counts as one step in the network.
- `plan_generation`, which PsyNet calls once per generation before that
  generation's first node is created, returning a fixed schedule of changes.
- `wait_for_previous_generation=False`, because the changes don't depend on
  the answers, so each vertex starts a generation as soon as its neighbours
  are ready.
- What the changes mean, in the bot checks: the new row starts at
  generation 2 from the row above, and its vertices see each other from
  generation 3; the removed corner takes no trials at generation 3, but its
  last answers still feed its neighbours' generation 3 nodes.
- A comparison within the trial. Listening twice may help on its own, so the
  logs are hidden for two of the six messages, in rotation across stations
  and generations.

## Data you get

The node and trial tables, and the `GraphChainVertex`, `GraphChainEdge` and
`GraphChainGeneration` tables, from which you can rebuild the grid at each
generation. Each trial's `answer` has the word chosen on each first listen
(`first_0` to `first_5`) and each second listen (`final_0` to `final_5`).
`ListeningTrial.shows_logs` says which messages showed the logs.

## The audio

`generate_audio.py` made the files in `static/`, using a text-to-speech voice
trained on public-domain recordings. The levels of static are a starting
point: pilot them with real listeners before using the task for research.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
