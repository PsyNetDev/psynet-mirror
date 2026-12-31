# Melodies in networks of different shapes

Does the shape of a network change the melodies that people pass on through
it? This is a small version of Marjieh, Anglada-Tort, Griffiths and Jacoby,
[Characterizing the interaction of cultural evolution mechanisms in experimental social networks](https://arxiv.org/abs/2502.12847)
(2025), which was run with PsyNet. It is one of the example studies on the
[social transmission networks](https://psynetdev.gitlab.io/PsyNet/design/transmission_networks.html)
design page.

## The comparison

Two networks of eight places start with the same melodies. In both, every
place has three neighbours, so only the shape differs:

- **even:** the places form a ring, and opposite places are linked too;
- **clustered:** two groups of four, with only two links between them.

## What participants do

Each participant is given one place in one network. They hear its current
melody and its three neighbours' melodies, and choose their favourite. A
melody can only be chosen once it has been played, and the melodies are never
shown, so the next step tests memory. Then they play the chosen melody back on
a row of pads, and what they play becomes that place's next melody.
Each participant plays once, so melodies spread only along the links.

## What it shows

- Two populations, from a list of two network structures.
- A custom response page (`templates/melody-pads.html`,
  `static/melody-pads.js`).

## What the demo simplifies

| | This demo | The study |
| --- | --- | --- |
| Response | 5 notes, each on one of 8 pads | Sung, at any pitch |
| Networks | Even and clustered | Lattice, random and modular |
| Places in each | 8, with 3 neighbours | 49, with 4 neighbours |
| Trials for each person | 1 | 3 in each network |
| Participants | 48, for 3 generations | 1,931 singers |

Singing leaves every pitch open, but pads need a fixed set. A piano keyboard
would favour people with Western musical training, so the pads are plain, with
no note names, and divide the octave into seven equal steps rather than a
Western scale. To use other pitches, change `PITCHES`.

The study also ran each network three times, compared networks with single
chains, removed people's biases in choosing or in singing to see what each
contributed, and had 473 other people rate the melodies.

## Data you get

The node and trial tables, with each node's melody as pad numbers from 0,
the lowest, its `population` and
its `degree` (generation), and the `GraphChainPopulation` table, whose labels
say which network was which. Comparing how quickly melodies become alike in
each network, and within and between the clusters, answers the question.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
