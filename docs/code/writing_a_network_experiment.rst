.. _graph_chains:

Writing a social transmission network
=====================================

A social transmission network is a set of chains that learn from each other
(see :ref:`concept_transmission_networks` for the design and its uses). In
PsyNet you build one with a :class:`~psynet.trial.graph.GraphChainTrialMaker`,
which runs one across-participant chain per vertex of a directed graph. This
page assumes you know how an ordinary chain works (see
:doc:`writing_a_chain_experiment`); everything there applies here too, except
where this page says otherwise.

The design page and the code use different words for the same things:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Design term
     - In code
   * - chain
     - a vertex of the graph, and its
       :class:`~psynet.trial.graph.GraphChainNetwork`
   * - link
     - an edge, from its ``origin`` to its ``target``
   * - a chain's sources
     - the vertex's incoming vertices
   * - generation
     - a node's ``generation``, the same as its ``degree``
   * - population
     - a :class:`~psynet.trial.graph.GraphChainPopulation`; networks and nodes
       record its number as ``population``
   * - round, with the same people throughout
     - a generation

The structure and the node
--------------------------

Give the graph as ``network_structure``:

.. code-block:: python

    network_structure = {
        "vertices": [0, 1, 2],
        "edges": [{"origin": 0, "target": 2}, {"origin": 1, "target": 2}],
    }

For an undirected graph, :func:`~psynet.trial.graph.undirected_edges` turns
vertex pairs into edges in both directions, and
:func:`~psynet.trial.graph.undirected_pairs` turns them back into pairs.
:func:`~psynet.trial.graph.ring`, :func:`~psynet.trial.graph.complete` and
:func:`~psynet.trial.graph.lattice` build common shapes, such as
``lattice(3, 3)`` for a 3 x 3 grid. With ``wrap=True`` the grid joins up at its
edges, so that every vertex has four neighbours.

A vertex's node at generation ``g`` is made from its own node at ``g - 1``
and from the nodes at ``g - 1`` of its incoming vertices. On a node or a
trial:

- ``own_content`` is the vertex's own previous content;
- ``incoming_contents`` gives the incoming vertices' contents, by vertex ID;
- ``contents`` gives both in one dict, own content first;
- ``incoming_nodes`` gives the nodes those contents came from, by vertex ID,
  or ``None`` for a starting content.

The node class says how each vertex starts and what a node passes on:

- ``generate_class_seed(vertex)`` returns the vertex's starting content.
- ``summarize_trials(trials, experiment, participant)`` returns the node's
  **output**: what its trials produced, which becomes its own vertex's next
  ``own_content`` and part of the ``incoming_contents`` of the vertices it
  links to. The default returns the answer of the node's only trial; with
  several trials per node, combine them, for example by averaging. PsyNet
  computes the output once, when the node has all its trials, and stores
  it, so every node made from it gets the same output even when
  ``summarize_trials`` is random.

The ``experiments/network_stories`` demo is the best place to start. Each
vertex holds a short story, and starts with its own version of the same one:

.. literalinclude:: ../../demos/experiments/network_stories/experiment.py
   :pyobject: StoryNode

A participant reads the last stories from their own vertex and its
neighbours, which the trial takes from ``contents``, chooses one, and writes
their own version of it:

.. literalinclude:: ../../demos/experiments/network_stories/experiment.py
   :pyobject: StoryTrial

What they wrote becomes their vertex's next story.

How a network grows
-------------------

A vertex grows its next node as soon as its own node and its incoming
vertices' nodes all have their outputs, without waiting for the rest of the
network. ``n_generations`` is the number of generations that take trials:
with ``n_generations=4``, the nodes at generations 0 to 3 take trials, and
each chain ends with a final node at generation 4, which holds the last
outputs and takes none.

Populations
-----------

To run several independent populations, pass a list of structures, one per
population. Populations are numbered from 0 in list order, never exchange
content, and can reuse vertex IDs. A structure's optional ``"label"`` names
its population's condition, and several populations can share one:

.. code-block:: python

    CENTRALIZED = {"label": "centralized", "vertices": ..., "edges": ...}
    DECENTRALIZED = {"label": "decentralized", "vertices": ..., "edges": ...}

    network_structure = [CENTRALIZED] * 10 + [DECENTRALIZED] * 10

Each participant stays in the population of their first chain. If you
regroup participants, all members must be eligible for the same population.
For example, a team with one member from each condition above has no
eligible chain. Pass ``stay_in_population=False`` to let people contribute
to several populations. ``network.population_label`` and
``node.population_label`` give the label.

Changing the network
--------------------

To change the network during the experiment, override
:meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation`. PsyNet
calls it once per population and generation, with the
:class:`~psynet.trial.graph.GraphChainPopulation`, before the generation's
first node is created in that population, and applies the returned change to
every node of that generation and later:

.. code-block:: python

    CHANGES = {
        2: {
            "add_vertices": [4],
            "add_edges": undirected_edges([(2, 4), (3, 4)]),
        },
        3: {"remove_vertices": [0]},
    }

    class ChangingTrialMaker(GraphChainTrialMaker):
        def plan_generation(self, experiment, population, generation):
            return CHANGES.get(generation)

- A removed vertex takes no trials from that generation. Its last outputs
  still feed its neighbours, and its chain ends with a final node, like a
  chain that reaches ``n_generations``.
- An added vertex starts at that generation, from its incoming neighbours'
  previous nodes. Its own starting content is the entry's ``"seed"`` if
  given (for example ``{"vertex_id": 7, "seed": None}`` for a newcomer with
  no content of its own), and otherwise comes from ``generate_class_seed``.
  Its own edges out apply from the next generation.
- Added and removed edges change how the generation's nodes are built.

When ``plan_generation`` is overridden, no vertex starts a generation until
every vertex has finished the one before, so that the change can depend on
the previous generation's answers. If the changes are fixed in advance, as
here, pass ``wait_for_previous_generation=False``: then PsyNet plans a
generation as soon as any vertex is ready to start it, while other vertices
may still be finishing the previous one. If ``plan_generation`` raises, the
error appears on the dashboard's errors page, the researcher is notified the
first time (or once from each server process that meets it), and PsyNet tries again on every poll; that population's next
generation waits until the plan succeeds, but other populations carry on.
An error while making a vertex's next node is handled in the same way: the
vertex keeps its answers and waits, and so do the vertices that depend on it.
Until you fix the error, their remaining trials still count as needed, so
recruitment by ``n_trials`` stays open. An error in ``summarize_trials`` is
different: it fails the trials being summarized, and their vertex collects new
ones.

Inside ``plan_generation``:

- :meth:`~psynet.trial.graph.GraphChainTrialMaker.get_outputs` returns the
  outputs of a generation's nodes, by vertex ID, so
  ``self.get_outputs(generation - 1, population)`` gives the previous
  generation's outputs;
- :meth:`~psynet.trial.graph.GraphChainTrialMaker.get_nodes` returns the
  nodes themselves;
- :meth:`~psynet.trial.graph.GraphChainTrialMaker.get_network_structure`
  returns the structure at a given generation.

All three can leave out ``population`` when there is only one. For example,
this ends the vertex whose estimate strayed furthest from the mean, and
starts a new one that learns from two of the others:

.. code-block:: python

    def plan_generation(self, experiment, population, generation):
        estimates = self.get_outputs(generation - 1, population)
        average = mean(estimates.values())
        leaving = max(estimates, key=lambda v: abs(estimates[v] - average))
        teachers = random.sample([v for v in estimates if v != leaving], 2)
        newcomer = 100 + generation
        return {
            "remove_vertices": [leaving],
            "add_vertices": [{"vertex_id": newcomer, "seed": None}],
            "add_edges": [{"origin": v, "target": newcomer} for v in teachers],
        }

The newcomer has no content of its own, so its ``own_content`` is ``None``,
which its trial must handle.

Scoring generations
-------------------

To compute something from a whole generation once, such as each player's
payoff in a network game, override
:meth:`~psynet.trial.graph.GraphChainTrialMaker.score_generation`. PsyNet
calls it with the generation's outputs as soon as the generation has
finished, before planning the next one, and stores the score it returns
for each vertex as that node's ``score``. ``plan_generation`` can read the
previous generation's scores, and a trial can show its node's
``parent.score``. The ``experiments/network_cooperation`` demo scores each
round's payoffs:

.. literalinclude:: ../../demos/experiments/network_cooperation/experiment.py
   :language: python
   :pyobject: RewiringTrialMaker.score_generation

.. _graph_chains_vertex_holders:

The same people throughout
--------------------------

Use :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`, with a
``sync_group_type``, to run the network with the same people throughout (see
:ref:`concept_transmission_networks`). Each member of a group holds a vertex,
and every generation is a round: each member answers their vertex's node,
and once the whole group has finished, every vertex grows at once. The
group decides who answers which node, so the trial maker has no settings
for trials per participant or chains, and recruits only by
``target_n_participants``. Members influence each other only along edges,
from one round to the next, so the trial class can't play a live game.

The trial maker synchronizes the group between rounds. Don't add a
:class:`~psynet.sync.GroupBarrier` for the same group inside a trial or
its feedback. For example, with three members on ``ring(2)``, two members
would wait at that barrier while the third, who has no vertex, waits for
the next round. PsyNet rejects the extra barrier even if everyone has a
vertex in the current round.

Set ``sync_group_late_after`` to the longest a round's answer should take, in
seconds. Without it, anyone who waits more than 45 seconds for the others is
failed (see ``sync_group_max_wait_time`` in
:doc:`/code/multiplayer/synchronization`). That includes members who finish
early and members without a vertex, who wait for the whole round. With
``sync_group_late_after``, waiting has no limit, and the member who holds up
the round is removed instead. The ``experiments/network_cooperation`` demo sets it.

Each group that reaches the trial maker gets its own population, built from
``network_structure``. It can also be a function that takes ``group`` or
``population_number``, the number the group's population will get,
counting from 0, so that the network fits whoever turned up, or so that
groups alternate between conditions:

.. code-block:: python

    def network_for_group(group, population_number):
        return ring(
            len(group.participants),
            label=["fixed", "changing"][population_number % 2],
        )

The node class must define ``content_without_responses``: what a node
passes on when nobody held the vertex, its member left mid-trial, or the
trial failed or timed out. An answer submitted before the member left still
counts. An answer submitted after removal does not, even if the group is
still waiting for other answers to finish processing.
Return ``self.own_content`` when the
content is a state that persists, such as an estimate, and a "no action"
value, such as ``None``, when it is something done each round, such as a
contribution. Either way the node is marked ``output_without_responses``.

.. code-block:: python

    class EstimateNode(GraphChainNode):
        @staticmethod
        def generate_class_seed(vertex=None):
            return random.randint(20, 100)

        def content_without_responses(self, experiment):
            # Someone who doesn't answer still holds their estimate.
            return self.own_content

:meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation` runs at the
start of every round after the first. Members keep their vertex from round
to round. A member never moves to another vertex, because they would carry
what they saw outside the network's edges, so if ``plan_generation`` removes
the vertex of a member who stays, that member finishes.

If a round cannot start, for example because ``network_structure`` returns
a self-link or ``on_trial_created`` raises an error, PsyNet rolls back the
whole transition, including trials already assigned for that round. It
reports the error, fails the members and closes the group so nobody waits
indefinitely. The same applies to errors computing outputs, scoring, planning
or growing the network. Transient database conflicts are retried.

Leavers and newcomers
~~~~~~~~~~~~~~~~~~~~~

By default, a member who leaves the group takes their vertex with them: it
leaves the network at the next round, and its last output still reaches its
neighbours. ``plan_generation`` still sees the network as it was in the
last round, including the vertices of members who have just left. Choose one
of two set-ups:

**A fixed group, whose leavers' chains end.** Remove members who stop
coming back with ``sync_group_late_after`` and
``sync_group_late_action="leave_group"``, which also limits how long members
wait for each other at the end of a round. So that the group goes on with
fewer members, give the grouper ``quorum=1`` and
``below_quorum="continue_without_group"``; otherwise the remaining members
are failed at the next barrier as below quorum.

**Newcomers replace leavers.** Pass ``replace_leavers=True``, so that a
leaver's vertex stays, vacant, for a newcomer. The grouper must admit
newcomers to running groups (see :ref:`sync-admission-points`), and needs a
``top_up_wait``, because its barriers have no other limit on how long they
wait for newcomers:

.. code-block:: python

    SimpleGrouper(
        group_type="society",
        initial_group_size=3,
        quorum=1,
        below_quorum="continue_without_group",
        join_existing_groups=True,
        use_admission_points=False,
        top_up_wait=300,
    )

With this grouper, newcomers join the group immediately and take vacant
vertices in order at the next round's start. A newcomer left without a
vertex sits out the round, so set ``sync_group_late_after`` as described
above. The group stops accepting newcomers as soon as
the last round has holders. If every member leaves, the group closes, and
later arrivals form a new group with its own population. Members who finish
because their vertex was removed leave the group.

Watching a network run
----------------------

To watch a graph chain while it runs, open **Monitor > Graph: <trial maker
ID>** in the dashboard. Its slider moves through the generations, drawing the
network as it was at each, coloured by each vertex's state there: collecting
trials, waiting to grow, complete, final or failed. Clicking a vertex shows
its content and trials, and, if it is waiting, which incoming vertices it is
waiting for, or whether ``plan_generation`` still has to decide the next
generation's changes. The table under the graph shows every vertex at every
generation, so a stalled vertex shows up as a row that stops changing.
Override :meth:`~psynet.trial.graph.GraphChainNode.dashboard_summary` on the
node class to change how a node's content is described there. Other trial
makers can add a page of their own in the same way by setting
:attr:`~psynet.trial.main.TrialMaker.dashboard_page_title` and implementing
:meth:`~psynet.trial.main.TrialMaker.dashboard_page`.

.. _graph_chain_failed_trials:

When a trial or node fails
--------------------------

Graph chains never fail nodes downstream, and their trial maker ignores
``propagate_failure``. Everything that waits for a node, such as the nodes
made from it, planning and scoring, waits for its output. A trial that fails
before the output is stored doesn't count. Ordinary nodes wait for enough
valid answers. Held vertices don't wait for a replacement: at round end,
a vertex with no usable answer calls
:meth:`~psynet.trial.graph.GraphChainNode.content_without_responses`.

Once the output exists, nothing is remade. Instead the node is
marked ``output_includes_failed_trial``, and every node made from that
output, down its chain or along its edges, is marked
``made_from_failed_trial``, including nodes made later. Only the nodes made
directly from that output are marked, not the generations after them, so to
drop everything descended from it, follow ``incoming_nodes`` and the chain
forwards from the marked nodes in your analysis.

Failing the node itself ends its chain if the node has already produced
an output, is the first node, or belongs to a held population. A held
group can't replay an earlier round. Other vertices continue without the
failed chain.

Where the data goes
-------------------

As well as the node and trial tables, the export has:

- :class:`~psynet.trial.graph.GraphChainPopulation`: each population's
  number, label and starting structure. In the exported CSV files, join on
  ``trial_maker_id`` and ``population`` (the population table's ``number``)
  to get a node's population label.
- :class:`~psynet.trial.graph.GraphChainVertex` and
  :class:`~psynet.trial.graph.GraphChainEdge`: the generations each vertex
  and edge applied to, from which you can rebuild any population's network
  at any generation.
- :class:`~psynet.trial.graph.GraphChainGeneration`: one row for each
  generation that started after a plan, with the change applied.

A node's output is stored in ``output`` once ``has_output`` is ``True``, and
its score, if any, in ``score``. These node columns say how its content came
about; all are ``False`` unless stated:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Column
     - ``True`` when
   * - ``output_includes_failed_trial``
     - A trial that the node's output was computed from failed afterwards.
   * - ``made_from_failed_trial``
     - The node was made from an output marked
       ``output_includes_failed_trial``, down its chain or along an edge.
   * - ``output_without_responses``
     - :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`: the
       vertex had no usable answer at round end, so its output
       came from ``content_without_responses``.

With the same people throughout, each trial also records the group that
answered it in ``sync_group_id``.

.. seealso::

   The demos: ``experiments/network_stories``,
   ``experiments/network_melodies`` and ``experiments/network_cooperation``
   (see :doc:`/demos/index`).

   :doc:`/reference/api/trial/graph` and
   :doc:`/reference/api/trial/held_graph` in the API reference.
