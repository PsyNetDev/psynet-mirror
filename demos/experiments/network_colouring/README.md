# README

A colouring game played live across a network, one of the example studies
on the social transmission networks design page. Groups of four play three
rounds with the same people (`seats=Seats()`), each member holding one vertex
of a ring with one chord, which needs all three colours.

Each round is one live game for the whole group (`Colouring`). Players pick
a colour and see only their own and their neighbours' colours, which change
as the others play. The round ends once no two linked players share a
colour, which pays everyone a bonus, or after 60 seconds.

`ColouringTrial.show_trial` returns a `PlayLiveGame` whose settings hold
the round's network, from `GraphChainTrial.round_network`, and whose
`player_settings`, from `GraphChainTrial.round_seats`, tell the game which
vertex each player holds. Each player's final colour is the answer to their
trial, and the node it makes is where the next round starts.

The bots pick a colour that none of their neighbours has. When two
neighbours clash, only the player later in the alphabet moves, so the
rounds end quickly. `test_check_bots` checks that each player's answer is
their own vertex's colour in the game and that the next round starts from
it.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
