# README

A stag hunt, played live in 3D. Two participants walk around a meadow. Anyone
can catch a rabbit alone, for one point. The stag is worth five points to each
hunter, but it takes two of them next to it at the same moment. So each player
keeps deciding whether to trust the other to join, or to take the safe rabbit.

The game records every catch with the time and everyone's squares, and every
second where everyone is, so you can study how two people come to cooperate
without talking. The numbers at the top of `experiment.py` set the
size of the meadow, the number of animals, what they are worth, and how many
players a group has.

It shows a live game in which the server moves the animals and the players on
each tick, `record` for its history, and a 3D page drawn with
PsyNet's `scene-3d.js`. A browser without 3D graphics shows a message instead of the meadow.

## Usage

Run `psynet debug local --legacy` and open the participant link in two browser
windows. Tap a square to walk there, or use the arrow keys.
`psynet test local` plays with bots.
