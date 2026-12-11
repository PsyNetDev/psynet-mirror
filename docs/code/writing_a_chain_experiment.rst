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
it on the current node once that node has ``trials_per_node`` usable trials,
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
content and ``incoming_contents`` gives its neighbours' contents by vertex ID.
``incoming_nodes`` gives the nodes those contents came from, also by vertex
ID, or ``None`` for a starting content.
A vertex grows once all of these nodes have their trials.
Implement ``generate_class_seed(vertex)`` on the node class to give each
vertex its starting content. For an undirected graph,
:func:`~psynet.trial.graph.undirected_edges` turns vertex pairs into edges
in both directions.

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
record their population's number as ``population``, and ``population_label``
gives its label.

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

By default PsyNet plans a generation as soon as any vertex is ready to start
it, so ``plan_generation`` may run while other vertices are still finishing
the previous one. If the change depends on the previous generation's answers,
pass ``wait_for_previous_generation=True``: then no vertex starts a
generation until every vertex has finished the one before.
:meth:`~psynet.trial.graph.GraphChainTrialMaker.get_outputs` then returns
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

The ``features/graph_network_changes`` demo grows and shrinks a grid on a
fixed schedule. The ``experiments/graph_turnover`` demo ends the most
deviant lineage each generation and starts a newcomer.

When a chain stands for a place that people move between (see
:ref:`transmission_networks_movement`), PsyNet needs no extra option. Keep
the chains linked to the participant's last one in
:meth:`~psynet.trial.chain.ChainTrialMaker.custom_chain_filter`, and pick
among them in :meth:`~psynet.trial.chain.ChainTrialMaker.select_chain`,
for example from a "Where next?" page in the participant's last trial. The
participant waits if no linked chain is free. This filter lets people move
along an edge in either direction:

.. code-block:: python

    class ForageTrialMaker(GraphChainTrialMaker):
        def custom_chain_filter(self, chains, participant, experiment):
            trials = self.get_participant_trials(participant)
            if not trials:
                return chains
            here = trials[-1].node
            linked = {
                *here.network.get_incoming_vertex_ids(here.degree),
                *here.network.get_outgoing_vertex_ids(here.degree + 1),
            }
            return [chain for chain in chains if chain.vertex_id in linked]

        def select_chain(self, chains, participant, experiment):
            trials = self.get_participant_trials(participant)
            if not trials:
                return chains[0]
            choice = trials[-1].answer["move"]
            return next((c for c in chains if c.vertex_id == choice), chains[0])

Pass ``allow_revisiting_networks_in_across_chains=True`` if people may
return to a place. Keep what a person carries with them, such as what they
remember, in their own participant variables, and show it in the trial next
to the place's content.

.. _graph_chains_seated:

The same people throughout
^^^^^^^^^^^^^^^^^^^^^^^^^^

Pass ``seats=Seats()`` and a ``sync_group_type`` to run the network with the
same people throughout (see :ref:`concept_transmission_networks`). Each
group that reaches the trial maker gets its own population, built from
``network_structure``. It can also be a function that takes ``group`` or
``population_number``, the number the group's population will get,
counting from 0, so that the network fits whoever turned up, or so that
groups alternate between conditions:

.. code-block:: python

    def ring(group, population_number):
        n = len(group.participants)
        return {
            "label": ["fixed", "changing"][population_number % 2],
            "vertices": list(range(n)),
            "edges": undirected_edges([(i, (i + 1) % n) for i in range(n)]),
        }

Each member holds a vertex,
and every generation is a round: each member answers their vertex's node,
and once the whole group has finished, every vertex grows at once. The
trials, participants and chains are decided by the seats, so leave out
``expected_trials_per_participant``, ``max_trials_per_participant``,
``chains_per_participant``, ``trials_per_node`` and ``recruit_mode``.

.. literalinclude:: ../../demos/features/graph_seated/experiment.py
   :language: python
   :pyobject: EstimateNode

The node class must define ``content_without_responses``: what a node
becomes when nobody answered it, because its member's trial ended on its
time limit or nobody was seated at its vertex. Return ``self.own_content``
when the content is a state that persists, such as an estimate, and a "no
action" value, such as ``None``, when it is something done each round, such
as a contribution. Either way the node is marked
``output_without_responses``.

A member who leaves the group takes their vertex with them: it leaves the
network at the next generation, and its last node still reaches its
neighbours. Use ``sync_group_late_after`` with
``sync_group_late_action="leave_group"`` to remove members who stop
coming back, which also limits how long members wait for each other at the
end of a round. Three settings of :class:`~psynet.trial.graph.Seats` change
who holds the vertices:

- ``Seats(replace_leavers=True)`` keeps a leaver's vertex in the network,
  vacant for a newcomer;
- ``Seats(tenure=3)`` retires members after three rounds, so that they move
  on in the timeline and a newcomer takes their vertex, as in the
  ``microsociety`` demo;
- ``Seats(max_missed_rounds=2)`` removes a member whose trials ended on
  their time limit two rounds in a row, as if they had left, so that their
  vertex doesn't stay frozen.

Newcomers join at the start of a round, so the grouper must admit them to
running groups (see :ref:`sync-admission-points`).
:meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation`
runs at the start of every round, after the leavers' vertices have gone, and
:meth:`~psynet.trial.graph.GraphChainTrialMaker.assign_seats` then chooses
each member's vertex for the round. By default members keep their vertex,
and members without one take the vacant vertices in order. A member it
leaves out sits out the round. The ``features/graph_seated`` demo runs
groups of three on a ring of four, so one vertex is always empty.

.. _graph_chains_seated_live:

Rounds played as live games
"""""""""""""""""""""""""""

A round can be one live game played by the whole group across the network,
such as a colouring game in which each member sees their neighbours'
colours change as they play (see :doc:`/code/multiplayer/live_games`). Set
the trial class's ``live_game_class``, and return a
:class:`~psynet.live_game.PlayLiveGame` from ``show_trial`` with two
helpers that give every member's trial the same values:

- :meth:`~psynet.trial.graph.GraphChainTrial.round_network` as part of the
  settings: the round's vertices, with the content each holds going into the
  round, and its edges;
- :meth:`~psynet.trial.graph.GraphChainTrial.round_seats` as the player
  settings, so that the game's ``initial_state`` learns which vertex each
  player holds.

.. literalinclude:: ../../demos/experiments/network_colouring/experiment.py
   :language: python
   :pyobject: ColouringTrial.show_trial

The game's ``answer`` gives each player their own vertex's result, which is
their trial's answer, and the next round starts from it. The game waits for
the whole group, so a member left without a vertex can't sit the round
out: they leave the group as ``"finished"`` and move on, with a warning in
the log. Make ``network_structure`` a function of the group, so that there
is a vertex for everyone. Rounds need the group together, so live rounds
need the default ``wait_for="group"``. The ``network_colouring`` demo plays
three rounds of a colouring game in groups of four.

.. _graph_chains_seated_neighbours:

Waiting only for neighbours
"""""""""""""""""""""""""""

In a round, everyone waits for the slowest member of the group. In a large
group, or one whose trials vary in length, pass
``Seats(wait_for="neighbours")`` instead: the group starts its first round
together, and then each member gets their next trial as soon as the
vertices they read from have finished the previous generation. On a ring,
a member waits for their two neighbours, not the whole group, and parts of
the network can be a few generations apart, at most one generation per step
from a slow member. A vacant vertex grows as soon as its neighbours let it.

Some things need the whole group at the same point, so they work
differently:

- Members keep their vertex, so the trial maker can't override
  :meth:`~psynet.trial.graph.GraphChainTrialMaker.assign_seats`. A newcomer
  is admitted as soon as a vertex is vacant and its current node hasn't
  been read yet, and is turned away after ``sync_group_newcomer_max_wait``.
- :meth:`~psynet.trial.graph.GraphChainTrialMaker.plan_generation` runs when
  the first vertex reaches a generation, so it can't read
  :meth:`~psynet.trial.graph.GraphChainTrialMaker.get_outputs`. Use the
  default ``wait_for="group"`` when the network changes in response to
  answers, as in the ``network_cooperation`` demo.
- ``sync_group_late_after`` counts from when a member's trial started, and
  ``sync_group_max_wait_time`` limits how long a member waits for their
  neighbours.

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

Graph chains never fail nodes downstream, and their trial maker ignores
``propagate_failure``. A trial that fails before its node's output is
computed doesn't count, so the node waits for another response. Once the
output exists, nothing is remade. Instead the node is marked
``output_includes_failed_trial``, and every node made from that output, down
its chain or along its edges, is marked ``made_from_failed_trial``, including
nodes made later. Filter on these columns in your analysis if you need to.

Where the data goes
-------------------

Nodes, trials, and chains are database rows:

.. code-block:: python

    CustomChainNode.query.filter_by(trial_maker_id="stories").order_by(CustomChainNode.degree)
    node.network      # the chain
    node.child        # the next node, if any
    node.all_trials

.. seealso::

   :doc:`/reference/api/trial/chain` in the API reference.

   The :doc:`/skills/make-experiment-adaptive` skill describes how to plan,
   simulate and check an adaptive chain.

