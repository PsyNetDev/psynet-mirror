Writing a chain experiment
==========================

The examples on this page come from ``demos/experiments/chain_trial_maker``,
a serial-reproduction task in which each participant retells the previous
participant's story. To run it from a PsyNet source checkout:

.. code-block:: console

    cd demos/experiments/chain_trial_maker
    psynet debug local

How a chain grows
-----------------

Start nodes are built in a function, like the nodes of a static experiment:

.. literalinclude:: ../../demos/experiments/chain_trial_maker/experiment.py
   :pyobject: get_start_nodes

The rule for making the next node is the node class's
:meth:`~psynet.trial.chain.ChainNode.make_next_definition` method. PsyNet calls
it on the current node once that node has all its usable trials (see
``trials_per_node`` and ``groups_per_node`` below),
and uses the returned dictionary as the next node's definition. In the demo,
the next story is the previous participant's retelling:

.. literalinclude:: ../../demos/experiments/chain_trial_maker/experiment.py
   :pyobject: CustomChainNode

Inside the method:

- ``self.definition`` is the current node's definition;
- ``self.completed_and_processed_trials`` lists the trials to build on: those
  that are complete, finalized (so any recording analysis has finished), and
  not failed, excluding repeat trials;
- ``self.degree`` is the current node's position in the chain, starting at 0;
  the new node will have degree ``self.degree + 1``;
- ``participant`` is the participant whose trial completed the node.

With several trials per node, combine their answers, and carry forward any
fields the next node still needs:

.. code-block:: python

    import statistics

    class RatingNode(ChainNode):
        def make_next_definition(self, experiment, participant):
            return {
                "question": self.definition["question"],
                "mean_rating": statistics.mean(
                    float(t.answer) for t in self.completed_and_processed_trials
                ),
            }

The trial is a subclass of :class:`~psynet.trial.chain.ChainTrial` and works
like a static trial:

.. literalinclude:: ../../demos/experiments/chain_trial_maker/experiment.py
   :pyobject: CustomTrial

If a node needs new media, for example a sound synthesized from the previous
participant's answer, override the node's ``async_on_deploy`` method and call
``self.add_assets`` there. It runs in the background after the node is
created, and participants cannot visit the node until it finishes. Also set
``async_on_deploy_cpu_heavy`` on the node class (see :ref:`async_job_cpu_heavy`).

Within and across participants
------------------------------

The :class:`~psynet.trial.chain.ChainTrialMaker` goes in the timeline:

.. literalinclude:: ../../demos/experiments/chain_trial_maker/experiment.py
   :pyobject: get_timeline

``chain_type`` is ``"across"`` or ``"within"``. For within-participant chains,
``start_nodes`` must be a function that creates fresh nodes; it may take a
``participant`` argument. Without ``start_nodes``, set
``chains_per_experiment`` (across) or ``chains_per_participant`` (within).

Choosing the next chain
-----------------------

- ``allow_revisiting_networks_in_across_chains`` (default ``False``) lets
  participants return to a chain they have already contributed to.
- ``block_order`` and ``chain_order`` set the order of blocks and of chains
  within a block. They work like ``block_order`` and ``node_order`` in
  :ref:`trial_order`, except that ``chain_order`` defaults to ``"random"``,
  ``"balanced"`` favours the shortest chains and then the heads with the
  fewest trials, and ``"listed"`` follows the order of the start nodes. In
  within-participant chains, where participants can have different blocks, a
  ``block_order`` list skips blocks the participant does not have. A
  ``chain_order`` function takes any of ``participant``, ``experiment``,
  ``block`` and ``chains``, by name. Each chain is a
  :class:`~psynet.trial.chain.ChainNetwork` in start-node order; its start
  node's ``context`` is ``chain.context`` and its current node is
  ``chain.head``. For example, to run each chain to the end, easiest first
  (see ``interleave_chains`` below):

  .. code-block:: python

      chain_order=lambda chains: sorted(chains, key=lambda chain: chain.context["difficulty"]),
      interleave_chains=False,

  With a planned order, the participant takes the planned chains in turn, one
  trial each, skipping any that are busy, until none can give them another
  trial. If every remaining planned chain is busy at once, the participant
  waits with ``wait_for_networks=True``; otherwise the block ends. Create-and-rate trial makers support only ``"balanced"`` and
  ``"random"``.
- ``interleave_chains`` (default ``True``; ``False`` for
  :class:`~psynet.trial.staircase.GeometricStaircaseTrialMaker`). With
  ``False``, the participant stays on one chain until it can give them no
  more trials, then moves to the next chain in ``chain_order``. While their
  chain is busy they wait, and like any wait for a trial this fails them
  after ``max_time_waiting_for_trial`` seconds (default 60). It needs
  ``chain_type="within"`` or
  ``allow_revisiting_networks_in_across_chains=True``.
- ``wait_for_networks`` (default ``False``) decides what happens when every
  chain the participant could take in the current block is busy, either
  waiting on asynchronous processing or on other participants' unfinished
  trials. With ``True`` the participant waits; with ``False`` they finish
  the block early and move to the next one, or leave the trial maker after
  the last block.
- Participant groups work as in :doc:`/code/writing_a_trial_maker`: set ``participant_group`` on
  the start nodes and pass ``choose_participant_group``.
- To choose the chain yourself, override
  :meth:`~psynet.trial.chain.ChainTrialMaker.custom_chain_filter`, which
  removes chains the participant must not receive, and
  :meth:`~psynet.trial.chain.ChainTrialMaker.select_chain`, which picks one of
  the rest. They follow the same rules as the static trial maker's node hooks
  (see :ref:`choosing nodes yourself <custom_node_selection>`); PsyNet then gives the participant the
  selected chain's current node. With many chains, filter and rank them in
  the database with
  :meth:`~psynet.trial.chain.ChainTrialMaker.filter_chains_query` and
  :meth:`~psynet.trial.chain.ChainTrialMaker.chain_priority` instead (see
  :ref:`trial_selection_performance`).

Chain length and trials per node
--------------------------------

- ``trials_per_node`` (default ``1``): responses a node needs before the next
  node is made. Unlike a static ``target_trials_per_node``, this is a hard
  limit: once a node's trials, including those in progress, reach it, no
  other participant is given that node, even if they ask at the same moment.
- ``groups_per_node`` (default ``1``) replaces ``trials_per_node`` when the
  trial maker has ``sync_group_type``: each group gives a node one answer,
  made of a trial from each member. The node's ``summarize_trials`` or
  ``make_next_definition`` sees every member's trial, from every group, so
  group them by ``trial.sync_group_id`` to combine each group's answer
  first. If members' trials fail, for example because they leave mid-trial,
  the node keeps the rest of the group and gets
  ``answered_by_reduced_group``. A group that was already smaller when it
  reached the node isn't marked; compare the number of trials per group with
  the grouper's ``initial_group_size`` to find those.
- ``max_nodes_per_chain``: the chain is full after this many nodes.
- ``expected_trials_per_participant`` and ``max_trials_per_participant``: an
  integer, or ``"n_start_nodes"``.
- ``recruit_mode``: ``"n_participants"`` with ``target_n_participants``
  recruits until that many participants finish; ``"n_trials"`` recruits until
  every chain is full. The default, ``None``, leaves recruitment to the rest
  of the experiment.

Built-in paradigms
------------------

- :class:`~psynet.trial.imitation_chain.ImitationChainTrialMaker`, with
  :class:`~psynet.trial.audio.AudioImitationChainTrialMaker` and
  :class:`~psynet.trial.video.CameraImitationChainTrialMaker` for recorded
  reproductions;
- :class:`~psynet.trial.gibbs.GibbsTrialMaker` and
  :class:`~psynet.trial.media_gibbs.AudioGibbsTrialMaker` (with image, HTML,
  and video variants);
- :class:`~psynet.trial.mcmcp.MCMCPTrialMaker`;
- :class:`~psynet.trial.staircase.GeometricStaircaseTrialMaker`;
- the create-and-rate mixins in ``psynet.trial.create_and_rate`` (see
  :doc:`/code/trials/create_and_rate`);
- :class:`~psynet.trial.graph.GraphChainTrialMaker`.

The ``demos/experiments`` folder has a demo for each, for example
``imitation_chain``, ``gibbs``, ``mcmcp``, ``staircase_pitch_discrimination``,
``create_and_rate``, and ``graph``.

A :class:`~psynet.trial.staircase.GeometricStaircaseTrialMaker` runs
within-participant staircases. Subclass
:class:`~psynet.trial.staircase.GeometricStaircaseNode` to set ``k`` (the
number of consecutive correct answers needed before the task gets harder;
default ``2``) and define the ``increase_difficulty`` and
``decrease_difficulty`` methods; the ``staircase_pitch_discrimination`` demo
multiplies or divides the parameter by a fixed ``step``. The trial maker takes ``max_nodes_per_chain`` and optionally
``max_reversals_per_chain``, where a reversal is a node at which the
difficulty changes direction. At the end, it scores each staircase as the mean
parameter at its reversals and passes or fails the participant against
``min_passing_score`` and ``max_passing_score`` if you set them.

.. _graph_chains:

Graph chains
~~~~~~~~~~~~

A :class:`~psynet.trial.graph.GraphChainTrialMaker` runs one across-participant
chain per vertex of a directed graph, given as ``network_structure``:

.. code-block:: python

    network_structure = {
        "vertices": [0, 1, 2],
        "edges": [{"origin": 0, "target": 2}, {"origin": 1, "target": 2}],
    }

A vertex's node at generation (degree) ``g`` is built from its own node at
``g - 1`` and from the nodes at ``g - 1`` of the vertices with an edge into
it. On a node or trial, ``own_content`` gives the vertex's own previous
content and ``incoming_contents`` gives its neighbours' contents by vertex ID;
``contents`` gives both in one dict, own content first.
``incoming_nodes`` gives the nodes those contents came from, also by vertex
ID, or ``None`` for a starting content.
A vertex grows once all of these nodes have their trials.
Implement ``generate_class_seed(vertex)`` on the node class to give each
vertex its starting content. For an undirected graph,
:func:`~psynet.trial.graph.undirected_edges` turns vertex pairs into edges
in both directions, and :func:`~psynet.trial.graph.undirected_pairs` turns
them back into pairs. :func:`~psynet.trial.graph.ring`,
:func:`~psynet.trial.graph.complete` and :func:`~psynet.trial.graph.lattice`
build common shapes, such as ``lattice(3, 3)`` for a 3 x 3 grid.

To run several independent populations, pass a list of structures, one per
population. Populations are numbered from 0 in list order, never exchange
content, and can reuse vertex IDs. A structure's optional ``"label"`` names
its population's condition, and several populations can share one:

.. code-block:: python

    CENTRALIZED = {"label": "centralized", "vertices": ..., "edges": ...}
    DECENTRALIZED = {"label": "decentralized", "vertices": ..., "edges": ...}

    network_structure = [CENTRALIZED] * 10 + [DECENTRALIZED] * 10

Each participant stays in the population of their first chain, so that
populations are independent observations; pass ``stay_in_population=False``
to let them contribute to several. The
:class:`~psynet.trial.graph.GraphChainPopulation` table in the export records
each population's number, label and starting structure; networks and nodes
record their population's number as ``population``. In code,
``network.population_label`` and ``node.population_label`` give the label;
in the exported CSV files, join on ``trial_maker_id`` and ``population`` (the
population table's ``number``) to get it.

To change the network during the experiment, override
:meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation`. PsyNet
calls it once per population and generation, with the
:class:`~psynet.trial.graph.GraphChainPopulation`, before the generation's
first node is created in that population, and applies the returned change to
every node of that generation and later:

.. literalinclude:: ../../demos/features/graph_network_changes/experiment.py
   :start-at: CHANGES = {
   :end-at: 3: {"remove_vertices": [0]},

- A removed vertex takes no trials from that generation. Its last trials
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
the previous generation's answers. If the changes are fixed in advance, as in
this demo, pass ``wait_for_previous_generation=False``: then PsyNet plans a
generation as soon as any vertex is ready to start it, while other vertices
may still be finishing the previous one. If ``plan_generation`` raises, the
error appears on the dashboard's errors page, the researcher is notified
once, and PsyNet tries again on every poll; that population's next
generation waits until the plan succeeds, but other populations carry on.
:meth:`~psynet.trial.graph.GraphChainTrialMaker.get_outputs` returns
what each node of a generation produced, by vertex ID, so
``self.get_outputs(generation - 1, population)`` gives the previous
generation's outputs: what its nodes' ``summarize_trials`` made of their
answers. :meth:`~psynet.trial.graph.GraphChainTrialMaker.get_nodes` returns
the nodes themselves, and
:meth:`~psynet.trial.graph.GraphChainTrialMaker.get_network_structure`
the structure at a given generation. All three can leave out
``population`` when there is only one. The
:class:`~psynet.trial.graph.GraphChainVertex`,
:class:`~psynet.trial.graph.GraphChainEdge` and
:class:`~psynet.trial.graph.GraphChainGeneration` tables in the export record which generations each
vertex and edge applied to, and what each plan changed.

To watch a graph chain while it runs, open **Monitor > Graph: <trial maker
ID>** in the dashboard. Its slider moves through the generations, drawing the
network as it was at each, coloured by each vertex's state there: collecting
trials, waiting to grow, complete, final or failed. Clicking a vertex shows
its content and trials, and, if it is waiting, which incoming vertices it is
waiting for, or whether ``plan_generation`` still has to decide the next
generation's changes. The table
under the graph shows every vertex at every generation, so a stalled vertex
shows up as a row that stops changing. Override :meth:`~psynet.trial.graph.GraphChainNode.dashboard_summary` on the
node class to change how a node's content is described there. Other trial
makers can add a page of their own in the same way by setting
:attr:`~psynet.trial.main.TrialMaker.dashboard_page_title` and implementing
:meth:`~psynet.trial.main.TrialMaker.dashboard_page`.

The ``features/graph_network_changes`` demo grows and shrinks a grid on a
fixed schedule. The ``experiments/graph_turnover`` demo ends the most
deviant lineage each generation and starts a newcomer.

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
^^^^^^^^^^^^^^^^^^^^^^^^^^

Use :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`, with a
``sync_group_type``, to run the network with the same people throughout (see :ref:`concept_transmission_networks`). Each
group that reaches the trial maker gets its own population, built from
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

Each member holds a vertex,
and every generation is a round: each member answers their vertex's node,
and once the whole group has finished, every vertex grows at once. The
group decides who answers which node, so the trial maker has no settings
for trials per participant or chains, and recruits only by
``target_n_participants``.
Members influence each other only along edges, from one round to the next,
so the trial class can't play a live game (see
:ref:`concept_transmission_networks`).

.. literalinclude:: ../../demos/features/graph_vertex_holders/experiment.py
   :language: python
   :pyobject: EstimateNode

The node class must define ``content_without_responses``: what a node
becomes when nobody answered it, because its member's trial ended on its
time limit or nobody held its vertex. Return ``self.own_content``
when the content is a state that persists, such as an estimate, and a "no
action" value, such as ``None``, when it is something done each round, such
as a contribution. Either way the node is marked
``output_without_responses``.

A member who leaves the group takes their vertex with them: it leaves the
network at the next generation, and its last node still reaches its
neighbours. Use ``sync_group_late_after`` with
``sync_group_late_action="leave_group"`` to remove members who stop
coming back, which also limits how long members wait for each other at the
end of a round. Two settings keep the vertex for a newcomer instead:

- ``replace_leavers=True`` keeps a leaver's vertex in the network, vacant
  for a newcomer;
- ``tenure=3`` retires members after three rounds, so that they move on in
  the timeline and a newcomer takes their vertex.

Newcomers join at the start of a round, so the grouper must admit them to
running groups (see :ref:`sync-admission-points`). Members who joined
together retire together, which can leave the group with no members. Unlike
other groups, it stays open, so the next newcomer is admitted at once and
resumes the population on their own. It waits up to the grouper's
``top_up_wait`` after falling below its quorum, or until the population
finishes if ``top_up_wait`` is ``None``.
:meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation`
runs at the start of every round after the first. It sees the network as it was in the last
round, including the vertices of members who have just left, which PsyNet
removes after applying the plan's change. The members are waiting for their
next round, so if the plan raises, PsyNet records and notifies the error as
above, then ends the population: it fails the group's members and closes the
group.
Members keep their vertex, and newcomers take the vacant vertices in order;
a newcomer left without one sits out the round. A member never moves to
another vertex, because they would carry what they saw outside the
network's edges, so if ``plan_generation`` removes the vertex of a member
who stays, that member finishes. Members who finish this way, and members
who retire, leave the group. So that the group goes on with any number of
members, give the grouper ``quorum=1`` and
``below_quorum="continue_without_group"``, which also works with
``sync_group_late_action="leave_group"``; otherwise the remaining members
are failed at the next barrier as below quorum. A group that takes
newcomers (``join_existing_groups=True``) and removes late members also
needs a ``top_up_wait``, because its barriers then have no other limit on
how long they wait for newcomers:

.. code-block:: python

    SimpleGrouper(
        group_type="society",
        initial_group_size=3,
        quorum=1,
        below_quorum="continue_without_group",
        join_existing_groups=True,
        top_up_wait=300,
    )

The ``features/graph_vertex_holders`` demo runs groups of three on a ring of four, so
one vertex is always empty.

.. _gibbs_participant_groups:

Writing a Gibbs Sampling with People experiment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A Gibbs experiment subclasses three classes from :mod:`psynet.trial.gibbs`:

#. A :class:`~psynet.trial.gibbs.GibbsNode` subclass sets ``vector_length``,
   the number of stimulus dimensions, and defines ``random_sample(i)``, which
   returns a random value for dimension ``i``:

   .. literalinclude:: ../../demos/experiments/gibbs/experiment.py
      :pyobject: CustomNode

   Start nodes can carry a ``context``, which stays fixed within a chain,
   such as the target word, and a ``participant_group``. For
   within-participant chains, ``start_nodes`` is a function that creates
   fresh nodes.

#. A :class:`~psynet.trial.gibbs.GibbsTrial` subclass defines
   ``show_trial``. The page shows the stimulus for ``self.initial_vector``,
   lets the participant change dimension ``self.active_index``, and returns
   the new value of that dimension as the answer. ``self.context`` holds the
   chain's fixed parameters:

   .. literalinclude:: ../../demos/experiments/gibbs/experiment.py
      :pyobject: CustomTrial.show_trial
      :dedent: 4

   ``show_trial`` can return a list of pages and code blocks; the answer
   then comes from the last page.

#. A :class:`~psynet.trial.gibbs.GibbsTrialMaker` combines the node and
   trial classes and goes in the timeline.

When a trial fails
------------------

When a participant leaves early, PsyNet fails their incomplete trials and
keeps their completed ones. ``fail_trials_on_participant_performance_check``
defaults to ``False`` for chains, so completed trials are also kept when a
participant fails a check. ``propagate_failure`` (default ``True``) fails the
nodes that a failed, finalized trial helped to create. See
:doc:`/code/trials/participant_and_trial_failure`.

.. _graph_chain_failed_trials:

Graph chains never fail nodes downstream, and their trial maker ignores
``propagate_failure``. A node's output is computed and stored once, when
the node finishes its trials, and everything that waits for the node waits
for its output. A trial that fails before then doesn't count, so the node
waits for another response. Once the output exists, nothing is remade. Instead the node is marked
``output_includes_failed_trial``, and every node made from that output, down
its chain or along its edges, is marked ``made_from_failed_trial``, including
nodes made later. Only the nodes made directly from that output are marked,
not the generations after them, so to drop everything descended from it,
follow ``incoming_nodes`` and the chain forwards from the marked nodes in
your analysis.

Where the data goes
-------------------

Nodes, trials, and chains are database rows:

.. code-block:: python

    CustomChainNode.query.filter_by(trial_maker_id="stories").order_by(CustomChainNode.degree)
    node.network      # the chain
    node.child        # the next node, if any
    node.all_trials

A few node columns say how a node's content came about, so that you can
filter or check them in your analysis. All are ``False`` unless stated.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Column
     - ``True`` when
   * - ``answered_by_reduced_group``
     - With ``groups_per_node``, some members of a group that answered the
       node had their trials fail, so the answer comes from fewer members.
   * - ``output_includes_failed_trial``
     - Graph chains: a trial that the node's output was computed from failed
       afterwards.
   * - ``made_from_failed_trial``
     - Graph chains: the node was made from an output marked
       ``output_includes_failed_trial``, down its chain or along an edge.
   * - ``output_without_responses``
     - :class:`~psynet.trial.held_graph.HeldGraphChainTrialMaker`: nobody answered
       the node, because its member timed out or nobody held its vertex, so
       its output is ``content_without_responses``.

A graph chain node's output, what the nodes made from it receive, is stored
in ``output`` once ``has_output`` is ``True``.

.. seealso::

   :doc:`/reference/api/trial/chain` in the API reference.

   The :doc:`/skills/make-experiment-adaptive` skill describes how to plan,
   simulate and check an adaptive chain.

