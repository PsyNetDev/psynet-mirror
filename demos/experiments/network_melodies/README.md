# README

Melodies spreading between villages, one of the example studies on the
social transmission networks design page. Each of four villages has a
melody of five notes, held by one chain of a `GraphChainTrialMaker`.

Each trial has two pages. First the participant hears the current melody of
their own village and of the villages linked to it, and chooses their
favourite. A melody can only be chosen once it has been played, and the
melodies are never shown, so the next step tests memory. Then they play the
chosen melody back from memory on an on-screen keyboard
(`templates/melody-keyboard.html`, `static/melody-keyboard.js`).

Each participant sings once, for one village, so what they heard reaches
other villages only through the melody they sing, and the melody they sing
becomes their village's next one. There are two populations: a ring, where
each village hears two others, and a fully connected one, where each
village hears all three. Comparing how quickly melodies become alike in
each population answers the study's question.

The bots choose a melody at random and reproduce it with occasional slips,
and `test_check_bots` checks that each participant sang once and that every
node's melody is the one sung for the node before it.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
