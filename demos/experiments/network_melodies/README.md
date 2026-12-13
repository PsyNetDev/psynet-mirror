# Melodies spreading between villages

One of the example studies on the
[social transmission networks](https://psynetdev.gitlab.io/PsyNet/design/transmission_networks.html)
design page. Each of four villages has a melody of five notes, held by one
chain of a `GraphChainTrialMaker`.

## What participants do

First the participant hears the current melody of their own village and of
the villages linked to it, and chooses their favourite. A melody can only be
chosen once it has been played, and the melodies are never shown, so the next
step tests memory. Then they play the chosen melody back from memory on an
on-screen keyboard. Each participant plays once, for one village.

## What it shows

- Two populations, from a list of two structures: a ring, where each village
  hears two others, and a fully connected one, where each village hears all
  three.
- Keeping links the only route between chains, by giving each participant
  one trial.
- A custom response page (`templates/melody-keyboard.html`,
  `static/melody-keyboard.js`).

## Data you get

The node and trial tables, with each node's melody, its `population` and
its `degree` (generation), and the `GraphChainPopulation` table, whose labels say
which population was the ring. Comparing how quickly melodies become alike
in each population answers the study's question.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
