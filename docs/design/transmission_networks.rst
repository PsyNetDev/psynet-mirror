.. _concept_transmission_networks:

Social transmission networks
============================

Most of what people believe, say and make, they got from a few other people,
who got it from others in turn. Who learns from whom therefore shapes how
culture changes: what spreads, what is lost, whether groups converge or split
apart, and whether shared knowledge improves or degrades.

A **social transmission network** is a set of :doc:`chains <chains>` that
learn from each other. In an ordinary chain, such as the transmission chains
of serial reproduction (Bartlett, 1932; Mesoudi & Whiten, 2008) and iterated
learning (Griffiths & Kalish, 2007), each new node is made from the chain's
previous node alone. In a network, each chain also learns from some of the
other chains, and you choose which, so you decide who learns from whom.
Cultural evolution researchers also call these networked transmission
chains.

In PsyNet you build one with a graph chain trial maker (see
:doc:`/code/writing_a_network_experiment`). To see how the choices on this
page combine in a real study, see the `Three example studies`_ at the end, and
the `Demos`_ that run them.

From chains to networks
-----------------------

Everything on the :doc:`chains` page still applies: a chain is a sequence of
nodes, a node is the chain's current state, participants respond to it in
trials, and a rule makes the next node from those responses. A network adds
one thing: the chains linked to a chain are its **sources**, and each of its
nodes is made from the previous nodes of its sources as well as its own.

.. figure:: ../_static/images/design/networks/chains_to_network.svg
   :alt: Three chains A, B and C over generations 0 to 3. On the left they
      are independent: each node leads only to the next node of its own chain.
      On the right, A is linked to B and B to C, so each node of A also leads
      to the next node of B, and each node of B to the next node of C.

- A **link** goes from a source to a learner. A pair of links, one in each
  direction, makes a mutual relationship. Chains without links are ordinary,
  independent chains.
- A **generation** is a position along the chains: a chain's node at
  generation 5 is its fifth node after the start. Each chain's node at
  generation 0 holds its starting content, which the first participants
  respond to, and its node at generation 5 is made from the nodes at
  generation 4 of its own chain and of its sources. Different chains needn't
  reach a generation at the same moment (see `How a network grows`_).

A participant at a node sees what came down the chain and what came in along
the links, and responds; how they combine the two is what you study.

Links are the only route between chains: content travels along them, from
one generation to the next, and in no other way. The links therefore say
whose responses each participant saw, and each node can be analysed on its
own record. Much of this page follows from this rule. Participants interact
live only inside a node (see `Groups and live games`_). A participant who
answers several chains would carry content between them (see `What
participants know about their sources`_). Your rules for changing the
network may look at the whole previous generation: those changes are the
experimenter's, not the participants', and each one is recorded (see
`Changing the network`_).

Networks are drawn as graphs, with a circle for each chain and an arrow for
each link. In code, each chain is a *vertex* and each link an *edge*. Beware
that graph theory also calls vertices "nodes": a graph's node is a whole
chain, while a PsyNet node is one chain at one generation.

.. figure:: ../_static/images/design/networks/graph_and_unrolled.svg
   :alt: On the left, a network of three chains: A and B learn from each
      other, and C learns from B. On the right, the same network over
      generations 0 to 3, with node B2 highlighted and the two nodes it is
      made from, B1 and A1, marked.

Two ways to run a network
-------------------------

What a chain stands for depends on who answers its nodes, and there are two
possibilities.

**Different people at each step.** Each node is answered by participants
who are new to that chain, who arrive whenever they arrive and respond to
stored outputs. This is the default. A chain then stands for a **lineage**: a
village, a household, a workshop or a role, through which a story, a recipe
or a technique passes from person to person, while neighbouring lineages
influence each other. This is the setting of cultural transmission models.
It needs no coordination, so it scales to hundreds of chains with ordinary
online recruitment.

**The same people throughout.** A group of participants takes part
together, and each member holds one chain for the whole run. Each
generation is a round: every member sees their own last response and their
sources' last responses, and responds within a time limit. A chain then
stands for a **person**, whose view changes as they hear from the people they
are linked to. This is the setting of models of opinion change and social
influence, and of network experiments that keep the same participants for the
whole session, such as those of Derex & Boyd (2016), Becker et al. (2017) and
Moussaïd et al. (2017).

Each possibility comes with a further choice:

- With different people at each step, each node can take **several
  responses**, which the rule combines, for example by averaging. Several
  people answering one node independently are like a committee whose members
  vote. They can instead answer it together, as a **team** that deliberates
  or plays a live game, so that the chain stands for a lineage of teams (see
  `Groups and live games`_).
- With the same people throughout, you decide what a round without a
  response means for a chain, and the node records that nobody answered it.
  When the content is a state, such as an opinion, the member keeps it; when
  it is something done each round, such as a contribution, the round records
  that nothing was done. A member who leaves the group takes their chain with
  them: it leaves the network, and its last response still reaches the
  chains it was linked to. Instead, you can let a **newcomer take over** the
  leaver's chain. For a society whose members retire in turn, without
  chains, see the ``microsociety`` demo (:ref:`design-rounds-society`).

To change who learns from whom with the same people throughout, rewire the
links rather than moving people between chains: a person who moves carries
what they know to chains that aren't linked.

How a network grows
-------------------

In both cases, each node is made only from nodes of the previous generation.
What differs is when the next generation starts.

**With different people at each step**, a chain grows its next node as soon as
its own node *and* its sources' nodes have all their responses. It doesn't
wait for the rest of the network, so while the experiment runs, some chains
are ahead of others. Because each node still uses only the previous
generation, running ahead changes when participants see their inputs, not
what they see. Its cost is that a slow node holds up every chain downstream
of it, one more link per generation. The exception is a network whose changes
depend on the previous generation's responses: then you make every chain
wait for each generation to finish (see `Changing the network`_).

**With the same people throughout**, the whole network moves *in lockstep*:
every chain is at the same generation. Once all remaining members finish
their trials and their responses have been processed, every chain grows at
once. To limit how long a member can take, set a trial time limit or
:ref:`configure how to handle late members <graph_chains_vertex_holders>`.
A barrier's waiting limit applies to the people waiting, not to the person
still answering.

.. figure:: ../_static/images/design/networks/growth.svg
   :alt: An animation of four chains in a line, A to B to C to D, growing
      over generations 0 to 4, where some responses are slow, starting with
      B1. On the left, with different people at each step, chain A runs ahead
      while B waits for B1, then C and D wait one generation later each. On
      the right, with the same people throughout, all chains answer each
      generation together, and each round lasts as long as its slowest
      response, so the right-hand network finishes later.

Either way, influence travels at most one link per generation: to find
everything that could have shaped a node, follow its links back one
generation at a time. You set how many generations the network runs for, and
a chain that joins during the run (see `Changing the network`_) stops at the
same generation as the others.

Populations
-----------

A **population** is one copy of the network. A study usually runs several:
independent populations never exchange content, so each one is a separate
observation of how the network behaves, in the way each group is one
observation in a group experiment. Running one large population gives you
many chains but only one observation of the population as a whole.

Populations can have different networks, which is how you compare conditions:
for example, ten populations with a centralized network and ten with a
decentralized one (Becker et al., 2017), or an even and a clustered
network in the melody study below. Each population has its own chains
and its own changes to the network. With different people at each step,
participants can be kept to one population or allowed to visit several; with
the same people throughout, each group is one population.

What passes down a chain and along a link
-----------------------------------------

What comes down a chain and what comes along a link often differ: a teacher
passes on their reasoning, while others see only the answer; a family keeps
its recipe, while the village tastes the dish. Cultural evolution researchers
call transmission from parents **vertical**, from other members of the
previous generation **oblique**, and between peers **horizontal**. Down a
chain is vertical. Along a link it is oblique when chains stand for lineages,
and horizontal, with a delay of one round, when they stand for people.

A node's content can hold both, for example as a private part and a public
part, and the trial decides what to show: the private part to the next
participant on the same chain, and only the public part to learners on linked
chains. With the same people throughout, the private part is what a person
remembers and the public part is what they say. For a design without
vertical transmission, the trial shows only the sources.

What participants know about their sources
------------------------------------------

Besides each source's content, the trial knows which chain it came from, and
can show whatever else the design calls for: how successful that chain has
been, how many chains learn from it, or, with the same people throughout,
the pseudonym of the member who holds it. Designs in which participants
choose whom to copy, such as copying the most successful, rely on this, as
does the cooperation study below, whose members decide whom to cut off from
what each neighbour did before.

With different people at each step, a participant doesn't answer the same
chain twice by default, but they can answer several chains. They then carry
what they saw on one chain to the others, whether or not those are linked,
and their earlier output can come back to them along a link. To keep the
links the only route between chains, give each participant one trial, as
the melody study below does, or keep them to separate parts of the network.

Changing the network
--------------------

The network can change between generations: chains can join and leave, and
links can be added, removed or rewired. A chain that leaves, for example a
lineage that dies out, takes no more responses, but its last node still
reaches the chains it was linked to. A chain that joins, for example a
migrant, starts from what its sources produced in the previous generation,
and reaches others from the next generation.

You decide each generation's change before that generation starts, from a
fixed schedule, from chance, or from what has happened so far. If the change
depends on the previous generation's responses, for example linking chains
whose stories have become similar, you make the network wait until every
chain has finished that generation. In network science, this makes it an *adaptive*
network, in which the structure and the content shape each other, as in the
cooperation study below. With the
same people throughout, every generation is finished before the next begins,
so any change can depend on it.

Groups and live games
---------------------

A social transmission network can use PsyNet's :doc:`group <groups>`
features in two places: for the whole population, or inside a single node.

**The whole population as a group.** With the same people throughout, the
population is a group: a grouper, the step of the timeline that forms groups,
forms it, each generation is a :doc:`round <rounds>` between barriers, where
members wait for each other, and everything on the :doc:`groups` page applies, such as waiting for enough people, late members, pseudonyms
and members who leave or join. What the network adds is that each member
sees only their sources' responses, not the whole group's.

**A group inside a node.** With different people at each step, the
participants who answer a node can do so together, as a group that discusses
in a chatroom, decides in rounds, or plays a :doc:`live game <live_games>`.
The node's content sets up their interaction, for example as the live game's
settings, and the result is the node's response, which goes down the chain and
along its links. A team solving a puzzle together, whose solution is handed to
the teams linked to theirs in the next generation, works this way. This
combines the two timescales of cultural change: live interaction within a
community, and slower transmission between communities and generations.

A group whose members play live with their neighbours in a network, each
seeing their neighbours' moves while the game runs, breaks the rule in
`From chains to networks`_: content moves within a generation, and between
members who aren't linked, through the ones in between. That isn't a social
transmission network, and a graph chain with the same people throughout
refuses a trial class that plays a live game. Build such a study as one
live game whose state holds the network and which shows each player only
their neighbours (see :doc:`live_games`).

When a trial fails
------------------

If a trial fails before the node stores its output, its answer doesn't
count. An ordinary chain waits for enough valid answers. With the same
people throughout, the group moves on at the end of the round. A vertex
with no valid answer then uses the fallback you chose, such as keeping its
previous estimate.

In both designs a later failure leaves the stored output intact. PsyNet
marks its source and the nodes that received it directly, so you can trace
its influence in the export. See :ref:`graph_chain_failed_trials`.

Why this design identifies influence
------------------------------------

In observational network data, influence is hard to tell apart from people
choosing similar friends or sharing an environment (Shalizi & Thomas, 2011),
and from people influencing each other at the same time, the reflection
problem (Manski, 1993). A social transmission network addresses both: you
assign the links, so participants don't choose whom they learn from, and
every response is made from recorded inputs of the previous generation, so
influence has a direction in time. Changes to the network that depend on
content, such as linking chains whose stories have become similar, or
members cutting off those who didn't cooperate in the cooperation study
below, bring selection back, and need to be analysed as such.

The design is also the experimental form of the field's own models. Models of
cultural transmission (Cavalli-Sforza & Feldman, 1981; Boyd & Richerson,
1985) and of social learning (DeGroot, 1974) share one structure: at each
step, the population's new state is made from its previous state, through
who learns from whom. A social transmission network runs that structure with
real people as the update rule, so you measure both how individuals combine
what they receive and what that does to the population.

.. admonition:: For modellers

   For one population, write:

   - :math:`x_v(t)` for the state of chain :math:`v` at generation :math:`t`:
     the content of its node at that generation, such as a story or an
     estimate;
   - :math:`x(t)` for the state of the whole population at generation
     :math:`t`: the states :math:`x_v(t)` of all its chains together;
   - :math:`N_t(v)` for the sources of chain :math:`v` at generation
     :math:`t`: the chains whose nodes at generation :math:`t-1` its node at
     generation :math:`t` is made from;
   - :math:`x_{N_t(v)}(t-1)` for the states of those sources at generation
     :math:`t-1`, which is what a participant sees along the links;
   - :math:`K(\cdot \mid \cdot)` for the update rule: the probability of each
     possible new state of a chain, given its own previous state and its
     sources' previous states.

   Each generation then depends only on the previous one:

   .. math::

      P\big(x(t) \mid x(t-1)\big)
      = \prod_v K\big(x_v(t) \mid x_v(t-1),\, x_{N_t(v)}(t-1)\big)

   The product over chains says that, given the previous generation, chains
   produce their new states independently: nobody sees another chain's
   response from the same generation, so the probability of the whole new
   generation is the product of each chain's probability. This is also why
   running ahead doesn't change the result: within a generation, the order in
   which chains are answered doesn't matter. The independence needs nothing
   else to connect two chains within a generation: it fails if one
   participant answers two chains in the same generation, and, with the same
   people throughout, a person may remember more than their last response.

   The participants are the update rule :math:`K`. With different people at
   each step, this is a cultural transmission model with non-overlapping
   generations; with the same people throughout, and :math:`K` a weighted
   average of the inputs, it is DeGroot learning. :math:`N_t` changes when the network changes, and
   depends on the states so far when the change waits for the previous
   generation.

What the data records
---------------------

As well as the usual node and trial tables, the export records each
population, the generations each chain and link applied to, and the change
made at each generation. From these you can rebuild any population's network
at any generation and trace any node back to the nodes it was made from.
With the same people throughout, each trial also records which member held
the chain in that round.

Three example studies
---------------------

These studies show how the choices on this page combine. They differ in who
answers the nodes and whether the network changes.

**Stories passed through a network.** What happens to a story as people
retell it? Each place on a grid starts with a version of the same story. A participant
reads the last stories from one place and its neighbours, chooses one, and
writes their own version, which becomes that place's next story. Each
person takes part once. Shiiku et al. (2026) ran this with PsyNet, and
compared networks of people, of AI agents, and of both. The AI agents wrote
the most creative stories, but these soon became alike; the people's stayed
closer to the original and grew more diverse; the mixed networks combined
both strengths.

**Melodies in networks of different shapes.** Does the shape of a network
decide whether a musical culture stays diverse or settles on a few tunes?
Each chain is a place in the network, and each node a melody. A participant
hears the last melody of one place and of the places linked to it, chooses the
one they like best, and sings or plays it back from memory; what they produce
becomes that place's next melody. Choosing lets the melodies people prefer
spread, as well as the ones they remember well. Different people sing at each
step, so ordinary online recruitment can fill many populations: some whose
links are spread evenly, and some split into clusters with few links between
them. Every place has the same number of neighbours in both, so that people
hear equally many melodies and only the shape differs. Each participant sings
once, so what they heard reaches other places only through the melody they
sing. How quickly melodies become alike, within and between clusters, answers
the question. Marjieh et al. (2025) ran a study of this kind with PsyNet: 1,931
people chose and sang back melodies from their neighbours. The melodies became
more complex and more pleasant than in single chains, and differed between
network shapes, but less so once biases in choosing or in reproducing the
melodies were removed. The design extends the iterated singing experiments of
Anglada-Tort et al. (2023) from chains to networks, and asks of melodies what
Derex & Boyd (2016) asked of tools.

**Cooperation when people choose their partners.** Does cooperation last
when people can cut their ties to those who exploit them? A group plays
together, each member holding one chain, and each node is a member's choice
in one round: whether or not to pay to benefit everyone they are linked to.
Every member sees what their neighbours chose in the last round. After
each round, members may cut a link or ask for a new one, which forms when
both people ask for it, and the next round's network follows. Members aren't
told when the last round is, as knowing it would give them a reason to stop
cooperating. Because each change depends on the last round's
choices, this is an adaptive network. Rand et al. (2011) found that
cooperation lasted only when links could change often, which comparing
populations with fixed and changing links tests again.

Demos
-----

The demos (see :doc:`/demos/index`) cover both ways to run a network.

- **Different people at each step**: ``network_stories`` (the story study, and
  the simplest) and ``network_melodies`` (the melody study);
- **The same people throughout**, each holding one chain:
  ``network_cooperation`` (the cooperation study).

Further reading
---------------

- Anglada-Tort, M., Harrison, P. M. C., Lee, H., & Jacoby, N. (2023).
  Large-scale iterated singing experiments reveal oral transmission
  mechanisms underlying music evolution. *Current Biology*, 33(8),
  1472–1486.
- Bartlett, F. C. (1932). *Remembering*. Cambridge University Press.
- Becker, J., Brackbill, D., & Centola, D. (2017). Network dynamics of social
  influence in the wisdom of crowds. *PNAS*, 114(26), E5070–E5076.
- Boyd, R., & Richerson, P. J. (1985). *Culture and the evolutionary
  process*. University of Chicago Press.
- Cavalli-Sforza, L. L., & Feldman, M. W. (1981). *Cultural transmission and
  evolution*. Princeton University Press.
- DeGroot, M. H. (1974). Reaching a consensus. *Journal of the American
  Statistical Association*, 69(345), 118–121.
- Derex, M., & Boyd, R. (2016). Partial connectivity increases cultural
  accumulation within groups. *PNAS*, 113(11), 2982–2987.
- Griffiths, T. L., & Kalish, M. L. (2007). Language evolution by iterated
  learning with Bayesian agents. *Cognitive Science*, 31(3), 441–480.
- Manski, C. F. (1993). Identification of endogenous social effects: The
  reflection problem. *Review of Economic Studies*, 60(3), 531–542.
- Marjieh, R., Anglada-Tort, M., Griffiths, T. L., & Jacoby, N. (2025).
  Characterizing the interaction of cultural evolution mechanisms in
  experimental social networks. `arXiv:2502.12847
  <https://arxiv.org/abs/2502.12847>`__.
- Mesoudi, A., & Whiten, A. (2008). The multiple roles of cultural
  transmission experiments in understanding human cultural evolution.
  *Philosophical Transactions of the Royal Society B*, 363(1509), 3489–3501.
- Moussaïd, M., Herzog, S. M., Kämmer, J. E., & Hertwig, R. (2017). Reach and
  speed of judgment propagation in the laboratory. *PNAS*, 114(16),
  4117–4122.
- Rand, D. G., Arbesman, S., & Christakis, N. A. (2011). Dynamic social
  networks promote cooperation in experiments with humans. *PNAS*, 108(48),
  19193–19198.
- Shalizi, C. R., & Thomas, A. C. (2011). Homophily and contagion are
  generically confounded in observational social network studies.
  *Sociological Methods & Research*, 40(2), 211–239.
- Shiiku, S., Marjieh, R., Griffiths, T. L., Anglada-Tort, M., & Jacoby, N.
  (2026). Hybrid human–AI societies balance creativity and diversity. *PNAS*,
  123(50), e2610278123. `doi:10.1073/pnas.2610278123
  <https://doi.org/10.1073/pnas.2610278123>`__.
