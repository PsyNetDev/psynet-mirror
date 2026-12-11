# README

A `GraphChainTrialMaker` run with the same people throughout, using
`vertex_holders=VertexHolders()`. Groups of three each get their own copy of a four-person
ring, and each member holds one vertex for the whole game. Every round, each
member sees their own last estimate and their neighbours', and gives a new
one. Once the whole group has answered, every vertex grows at once.

The fourth vertex has nobody on it, so every round its node has no
responses. `EstimateNode.content_without_responses` says what happens then:
an estimate is a state, so the vertex keeps it, and its neighbours keep
seeing it. The node is marked `output_without_responses`.

## Usage

For instructions on how to run PsyNet experiments like this one, visit the
[PsyNet documentation](https://psynetdev.gitlab.io/PsyNet/).
