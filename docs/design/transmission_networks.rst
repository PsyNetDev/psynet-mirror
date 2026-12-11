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

In PsyNet you build one with a graph chain trial maker (:ref:`graph_chains`).
The demos include examples (see :doc:`/demos/index`): ``graph`` (a lattice),
``graph_network_changes`` (a grid that grows and shrinks on a schedule),
``graph_turnover`` (chains that end and are replaced),
``graph_live_game`` (teams that answer each node by playing a live game) and
``graph_seated`` (the same people throughout, one vertex each). To see how
the choices on this page combine in a real study, see the
`Three example studies`_ at the end.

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
together, and by default each member holds one chain for the whole run. Each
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
  vote. For a committee that deliberates, see `Groups and live games`_.
- With the same people throughout, you decide what a round without a
  response means for a chain, and the node records that nobody answered it.
  When the content is a state, such as an opinion, the member keeps it; when
  it is something done each round, such as a contribution, the round records
  that nothing was done. A member who leaves the group takes their chain with
  them: it leaves the network, and its last response still reaches the
  chains it was linked to. Instead, you can let a **newcomer take over** the
  leaver's chain, or retire members after a fixed number of rounds so that
  the group's culture outlives its founders, as in the ``microsociety`` demo
  (see :ref:`design-rounds-society`).

To change who learns from whom with the same people throughout, rewire the
links. Moving people between chains is for designs in which a chain stands
for a place rather than a person (see `People moving between places`_).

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
depend on the previous generation's responses: then every chain waits for
each generation to finish (see `Changing the network`_).

**With the same people throughout**, the whole network moves *in lockstep*:
every chain is at the same generation. A round ends when every member has
responded or the time limit has run out, and then every chain grows at once.
Each round waits for its slowest member, but never longer than the time
limit.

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
decentralized one (Becker et al., 2017), or lattices and fully connected
networks in the melody study below. Each population has its own chains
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

Participants can also meet their own work. With different people at each
step, a participant doesn't answer the same chain twice by default, but if they answer
several chains, their earlier output can reach them along a link from a
chain they answered before. Decide whether that matters; if it does, keep
each participant to one chain, or to separate parts of the network.

Changing the network
--------------------

The network can change between generations: chains can join and leave, and
links can be added, removed or rewired. A chain that leaves, for example a
lineage that dies out, takes no more responses, but its last node still
reaches the chains it was linked to. A chain that joins, for example a
migrant, starts from what its sources produced in the previous generation,
and reaches others from the next generation.

.. Figure (planned): three generations of a small network in which one chain
   leaves and a newcomer joins, showing when each link starts and stops
   carrying content.

You decide each generation's change before that generation starts, from a
fixed schedule, from chance, or from what has happened so far. If the change
depends on the previous generation's responses, for example linking chains
whose stories have become similar, the network waits until every chain has
finished that generation. In network science, this makes it an *adaptive*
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

Networks whose members interact live, so that each player sees only their
neighbours while the game runs, have no generations. They aren't social
transmission networks, but a live game can still limit what each player sees
to their neighbours in a network of your choosing (see :doc:`live_games`).

A possible extension is one live game that runs across the generations of a
network with the same people throughout, for a group that plays on a network
that changes while they play. Each generation would then be a stretch of
play under one network, ending when something happens, such as the network
changing or a member leaving, rather than on a timer. PsyNet doesn't support
this yet; `issue 1270 <https://gitlab.com/PsyNetDev/PsyNet/-/work_items/1270>`__
describes how it could.

.. _transmission_networks_movement:

People moving between places
----------------------------

Besides a lineage and a person, a chain can stand for a third thing: a
**place** that keeps its own state, such as a patch of land, a village's
customs or a shared document, while people move between places. The place's state is the chain's content, and what a person
knows travels with them. The links say which places are next to each other:
what a person can see from where they are, and where they can go next.

People move in both ways of running a network:

- **With different people at each step**, a participant answers several
  chains in turn. Instead of PsyNet choosing their next chain, they can
  choose it from the places linked to the last one they answered, or the
  design can choose it from their responses, for example moving them towards
  richer land. They can be allowed to return to a place they have been
  before.
- **With the same people throughout**, members are assigned to chains at the
  start of every round. By default each member keeps their own chain, but the
  design can move them, put several members on one chain, or leave a chain
  empty.

A place visited by several people combines their responses, as a node with
several responses does, and a place nobody visits keeps its state. The trial
shows a person both the place's state and what they know themselves: what
they remember, or what the design stores for them.

People who move carry information between places that aren't linked. In a
movement design this is the point, but it means that the links alone no
longer say who could have influenced whom: the record of who was where, in
the trial table, does.

When a trial fails
------------------

A trial that fails before its node grows doesn't count towards the node,
which waits for another response instead (see :doc:`chains`). A trial that
fails after its node has grown changes nothing: the nodes already made from
it, down its chain and along its links, stay, and are marked as made from a
failed trial. Unlike in a single chain, failure never travels downstream,
because downstream in a network soon means most of the network. The rule is
the same in both ways of running a network, and the export records the
marks, so you can trace their influence or leave them out of an analysis.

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
   generation. When people move between places, what they carry with them
   isn't part of :math:`x(t)`, so a model of such a design has to add it to
   the state.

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

These three studies show how the choices on this page combine. They differ
in who answers the nodes, when influence arrives, and whether the network
changes.

**Melodies spreading between villages.** Does the shape of a network decide
whether a musical culture stays diverse or settles on a few tunes? Each chain
is a village's singing tradition, and each node a melody. A participant hears
the last melody of their own village and of the villages linked to it,
chooses the one they like best, and sings or plays it back from memory; what
they produce becomes their village's next melody. Choosing lets the
melodies people prefer spread, as well as the ones they remember well.
Different people sing at each step, so ordinary online
recruitment can fill many populations: some on a lattice, where each village
hears only its neighbours, and some fully connected, where every village
hears every other. Each node can take several singers, and the next melody
can take, for example, the median of each note. How quickly melodies become
alike within and between villages, in each kind of population, answers the
question. The study extends the iterated singing experiments of Anglada-Tort
et al. (2023) from chains to networks, and asks of melodies what Derex &
Boyd (2016) asked of tools.

**Cooperation when people choose their partners.** Does cooperation last
when people can cut their ties to those who exploit them? A group plays
together, each member holding one chain, and each node is a member's choice
in one round: whether or not to pay to benefit everyone they are linked to.
Every member sees what their neighbours chose in the last round, under the
neighbours' pseudonyms. After each round, some members may break a link or
propose a new one, which the other person accepts or refuses, and the next
round's network follows. Because each change depends on the last round's
choices, this is an adaptive network. Rand et al. (2011) found that
cooperation lasted only when links could change often, which comparing
populations with fixed and changing links tests again. With tenure, members
retire after a fixed number of rounds and newcomers take over their chains,
which asks whether a norm of cooperation outlives the people who set it.

**A colouring game.** How quickly can a group solve a problem when each
member sees only their neighbours? Each member holds a chain and chooses a
colour, and the group succeeds when no two linked members share one. Unlike
in the other two studies, members influence each other while the round
runs: each sees their neighbours' colours change and keeps adjusting until
the puzzle is solved or time runs out. The links are therefore live, carrying
choices within the round rather than the last round's responses, and each
node is the colour its member ended the round with. Kearns et al. (2006)
found that the network's structure changed how quickly groups found a
solution, and that seeing more of the network sometimes helped and
sometimes hurt. Several rounds give a group several attempts, each starting
from where the last one ended, or from scratch on a new network. The
``network_colouring`` demo plays it in groups of four, each round one live
game (see :ref:`graph_chains_seated_live`).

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
- Kearns, M., Suri, S., & Montfort, N. (2006). An experimental study of the
  coloring problem on human subject networks. *Science*, 313(5788),
  824–827.
- Manski, C. F. (1993). Identification of endogenous social effects: The
  reflection problem. *Review of Economic Studies*, 60(3), 531–542.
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
