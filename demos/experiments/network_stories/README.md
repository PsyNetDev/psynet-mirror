# Stories passed through a network

What happens to a story as people in a network retell it? This is a small,
human-only version of Shiiku, Marjieh, Griffiths, Anglada-Tort and Jacoby,
[Hybrid human–AI societies balance creativity and diversity](https://doi.org/10.1073/pnas.2610278123)
(*PNAS*, 2026), which was run with PsyNet
([preprint](https://arxiv.org/abs/2502.17962)). It is the simplest way to
start with networks of chains.

## The question

The study compared networks of people, networks of AI agents, and networks
that mixed them. It asked how creative the stories became, and how different
from each other they stayed. The AI-only networks wrote the most creative
stories, but soon left the original story behind and became alike. The human
ones kept closer to the original and grew more diverse. The mixed ones
combined both strengths.

## What participants do

Every place on a grid holds a story, and the first ones are versions of the
same story. The grid wraps around at its edges, so every place has four
neighbours. Each participant is given one place, reads its last story and its
neighbours' last stories, and chooses a favourite. They then write their own
version, adding details and ideas, which becomes that place's next story. Each
person takes part once, so stories spread only along the links.

## What it shows

- The parts every network of chains needs: a structure (`lattice`), a node
  class with a starting story and an output, and a trial that reads the
  neighbours' stories from `contents`.
- A trial of two pages, where the second depends on the answer to the first.

## Running the full study

| | This demo | The preprint's human-only network |
| --- | --- | --- |
| Grid | 3 × 3 | 5 × 5 |
| Generations | 3 | 25 |
| Participants | 27 | 625 |

Change `lattice(3, 3, wrap=True)` and `N_GENERATIONS`, give every place a first
story in `FIRST_STORIES`, and add your own consent form. The
published paper is larger, with 1,473 people and 8,590 AI agents across all its
parts. Someone who arrives when every place is busy waits up to a minute for
one, then finishes without writing.

This demo leaves out:

- the AI-only and mixed networks. To add AI participants, start from
  PsyNet's agent skill `turn-pure-experiment-to-ai-hybrid`;
- the separate study in which other people rated the stories' creativity,
  and the analysis of how similar they were;
- the memory step: in the study the chosen story disappeared after a minute,
  and people wrote their version from memory. Here it stays on the page;
- the study's own first stories, which an AI model varied from one story.
  These were written for the demo. The limits of 15 to 80 words are the
  demo's too.

## Data you get

The node and trial tables. Each node has its place (`vertex_id`), generation
(`degree`) and story, and each trial records which story was chosen and what
was written. The `GraphChainEdge` table records the links.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
