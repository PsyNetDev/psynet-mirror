Writing a static trial maker
============================

Most examples on this page come from ``demos/pipelines/simple_rating``, in
which participants rate instrument sounds on two scales. To run it from a
PsyNet source checkout:

.. code-block:: console

    cd demos/pipelines/simple_rating
    psynet debug local

How it works
------------

Nodes are usually built in a ``get_nodes`` function. Here, one
:class:`~psynet.trial.static.StaticNode` is created per audio file in
``static/instrument_sounds``, and the file's URL is stored in the definition:

.. literalinclude:: ../../demos/pipelines/simple_rating/experiment.py
   :pyobject: get_nodes

The trial is a subclass of :class:`~psynet.trial.static.StaticTrial`. It needs
a ``time_estimate`` in seconds and a ``show_trial`` method that returns the
page. The trial's definition is available as ``self.definition``:

.. literalinclude:: ../../demos/pipelines/simple_rating/experiment.py
   :pyobject: CustomTrial

The :class:`~psynet.trial.static.StaticTrialMaker` goes in the timeline:

.. literalinclude:: ../../demos/pipelines/simple_rating/experiment.py
   :pyobject: get_timeline

To collect several responses in one trial, return several pages from
``show_trial()`` with ``join(...)``, give each page its own label, and set
``accumulate_answers = True`` on the trial class. The trial's answer is then
a dictionary with one entry per page label, as in
:download:`the two-rating example <../../demos/features/accumulate_answers/experiment.py>`.
To present several trials on one page instead, see
:doc:`/code/trials/keeping_a_task_on_one_page`.

What the trial adds
-------------------

Override :meth:`~psynet.trial.main.Trial.finalize_definition`. It receives a
copy of the node's definition and returns the trial's definition. In
``demos/experiments/static``, each trial draws a random text color:

.. literalinclude:: ../../demos/experiments/static/experiment.py
   :pyobject: AnimalTrial.finalize_definition

The method runs once, when the trial is created, so random draws belong here.
Variation that only changes how existing files are presented, such as the
order of response options, needs no new files. To generate a new media file
for each trial, see :doc:`/code/trials/assets`.

For dense paradigms, where each trial samples a stimulus from a continuous
space, :mod:`psynet.trial.dense` provides trial classes that do the sampling,
such as :class:`~psynet.trial.dense.SingleStimulusTrial`. The
``demos/features/dense_color`` demo shows one in use.

Choosing the next node
----------------------

Allocation is set with arguments to
:class:`~psynet.trial.static.StaticTrialMaker`:

- ``expected_trials_per_participant`` and ``max_trials_per_participant``:
  an integer, or ``"n_nodes"`` for one per node.
- ``block_order`` (default ``"random"``) and ``node_order`` (default
  ``"balanced"``); see :ref:`trial_order`.
- ``allow_repeated_nodes`` (default ``False``) and ``n_repeat_trials``
  (default ``0``).
- ``max_trials_per_block``.

Blocks are set on the nodes. The ``demos/experiments/static`` demo puts each
animal in three blocks:

.. literalinclude:: ../../demos/experiments/static/experiment.py
   :start-at: nodes = [
   :end-before: class AnimalTrial

and limits each block to two trials, with three repeat trials at the end:

.. literalinclude:: ../../demos/experiments/static/experiment.py
   :start-at: trial_maker = AnimalTrialMaker(
   :end-before: class Exp

Participant groups are also set on the nodes:

.. code-block:: python

    StaticNode(definition={"instrument": "trumpet"}, participant_group="brass_players")

To assign participant groups, pass ``choose_participant_group``, a function
from the participant to a group name. It is required whenever nodes have
participant groups:

.. code-block:: python

    StaticTrialMaker(
        ...,
        choose_participant_group=lambda participant: participant.var.instrument_family,
    )

To let the trial maker decide when recruitment stops, pass
``recruit_mode="n_participants"`` with ``target_n_participants``, or
``recruit_mode="n_trials"`` with ``target_trials_per_node``. A target without
its matching ``recruit_mode`` raises an error.

With ``"n_participants"``, ``n_participants_completion`` decides who fills the
quota. ``"experiment"`` (the default) counts participants who finish the
whole experiment. ``"trial_maker"`` counts participants who finish this trial
maker, even if they leave before the end page. In both cases, people still
working in the experiment hold a slot so PsyNet does not recruit a
replacement straight away. Passing ``"trial_maker"`` with
``recruit_mode=None`` or ``"n_trials"`` raises an error.

.. _custom_node_selection:

To choose the node yourself, for example in an adaptive design, override two
hooks. :meth:`~psynet.trial.static.StaticTrialMaker.custom_node_filter`
removes nodes the participant must not receive, and
:meth:`~psynet.trial.static.StaticTrialMaker.select_node` picks one of the
rest; blocks, repeat rules, performance checks and trial-based recruitment
keep working. The nodes arrive in selection order (see
:ref:`trial_selection_performance`), and the default ``select_node`` takes
the first. ``select_node`` must return one of the objects it was given, not a
re-queried copy, either directly or wrapped in a
:class:`~psynet.trial.main.Selection` with a ``context``. Returning ``None``
raises ``TypeError``. PsyNet passes the context to
:meth:`~psynet.trial.main.NetworkTrialMaker.on_trial_created` as
``selection_context``:

.. code-block:: python

    class AdaptiveTrialMaker(StaticTrialMaker):
        def select_node(self, nodes, participant, experiment):
            scores = [score_item(node.definition) for node in nodes]
            best = max(range(len(nodes)), key=scores.__getitem__)
            return Selection(value=nodes[best], context={"score": scores[best]})

        def on_trial_created(self, trial, experiment, participant, selection_context=None):
            record = SelectionRecord(participant_id=participant.id, details=selection_context)
            record.trial = trial
            db.session.add(record)

``on_trial_created`` runs in the same database transaction as trial creation,
once per selection, for primary trials only: not for repeat trials or for the
copies given to other members of a synchronized group. Chain trial makers have
the equivalent hooks for chains; see :doc:`/code/writing_a_chain_experiment`.

.. _trial_order:

Trial order
~~~~~~~~~~~

A participant works through their blocks one at a time, and PsyNet only
considers nodes in the current block. The block ends when the participant
reaches ``max_trials_per_block``, when
:meth:`~psynet.trial.chain.ChainTrialMaker.should_finish_block` returns
``True`` (it receives ``participant`` and the block's name), or when the
block has nothing more to give them. PsyNet then moves
to the next block, or leaves the trial maker after the last one.

``block_order`` sets the order of the blocks:

- ``"random"`` (default): a new random order for each participant.
- ``"listed"``: the order in which the blocks first appear in ``nodes``.
- A list of block names, used for every participant. It may name only some
  of the blocks.
- A function that takes any of ``participant``, ``experiment`` and
  ``blocks`` and returns a list of block names. It may leave blocks out to
  give a participant only some of them, but must keep at least one.

``node_order`` sets the order of the nodes within a block. Dynamic orders
are recomputed in the database for each trial:

- ``"balanced"`` (default): nodes with the fewest trials first, counting
  trials in progress, with ties broken at random. Participants requesting
  a trial at the same moment are given different nodes where possible,
  unless node selection runs in Python (see :ref:`trial_selection_performance`).
- ``"random"``: a fresh random draw for each trial. Without
  ``allow_repeated_nodes`` this gives each participant the block's nodes in
  a random order; with it, a node can come up again before others have been
  seen. For a shuffle without such repeats, use a function such as
  ``lambda nodes: random.sample(nodes, len(nodes))``.

A custom :meth:`~psynet.trial.static.StaticTrialMaker.node_priority` sorts
first; a dynamic order only breaks ties among the nodes it ranks equally.

Planned orders are fixed when the participant enters the block:

- ``"listed"``: the order of ``nodes``.
- A function that takes any of ``participant``, ``experiment``, ``block``
  (the block's name) and ``nodes`` (the block's nodes in listed order), by
  name, and returns the nodes in the order to present them. Returning fewer
  nodes gives the participant only those; set
  ``expected_trials_per_participant`` to match, as PsyNet uses it for
  progress and payment estimates. With ``allow_repeated_nodes=True`` (which
  also needs ``max_trials_per_participant`` or ``max_trials_per_block``) it
  may list a node more than once.

To use a different order in each block, pass a dict from block name to
order; it must name every block. For example, to counterbalance the block
order across participants and shuffle the conditions within each block with
at most two trials of the same condition in a row:

.. code-block:: python

    from psynet.utils import shuffle_with_max_run

    StaticTrialMaker(
        ...,
        block_order=lambda participant: ["A", "B"] if participant.id % 2 else ["B", "A"],
        node_order=lambda nodes: shuffle_with_max_run(
            nodes, key=lambda node: node.definition["condition"], max_run=2
        ),
    )

A planned order gives the participant exactly the nodes it lists, however
many trials those nodes already have. If a planned node is waiting for
asynchronous processing, the participant waits for it; if it has failed,
PsyNet skips it and logs a warning. A planned order already decides which node comes next, so it cannot
be combined with ``select_node``, ``node_priority`` or ``find_nodes``; filter
with ``filter_nodes_query`` or ``custom_node_filter`` instead. Repeat trials
come after the last block and are not part of the plan.

Chain trial makers take ``block_order`` too, and ``chain_order`` in place of
``node_order``; see :doc:`/code/writing_a_chain_experiment`.

.. _trial_selection_performance:

Keeping selection fast
~~~~~~~~~~~~~~~~~~~~~~

PsyNet finds each trial's node in the database, without loading the other
candidates. It orders the eligible nodes by any custom priority, then by
balancing (with ``node_order="balanced"``), then randomly, and loads only
the first. With ``"balanced"``, no Python selection hooks and no
``node_priority``, PsyNet locks that node until the trial is saved and skips
nodes that simultaneous requests have locked, so participants arriving
together are spread across the best 20 nodes; beyond that, they share. A
``node_priority`` always wins, so simultaneous participants may share its
top node. Nodes are not eligible if they are waiting
for asynchronous processing, or if they are outside the participant's group
or current block. ``target_trials_per_node`` only decides when
``recruit_mode="n_trials"`` stops recruiting; it never makes a node
ineligible. Planned orders (see :ref:`trial_order`) load the block's nodes
once, when the participant enters the block.

Balancing counts each eligible node's trials for every selection. An index
keeps this cheap, but the cost still grows slowly with the trials collected:
in local tests with 300 nodes it took about 15 ms at 200,000 trials and
50 ms at a million. If one trial maker will collect far more trials than
that, ``node_order="random"``, which counts nothing, stays fast.

``custom_node_filter``, ``select_node`` and ``find_nodes`` run in Python, so
overriding them makes PsyNet load every eligible node for every trial. With a
few hundred nodes that is fine. With thousands it slows each response, and
PsyNet logs a warning. There are three ways to keep it fast:

- Filter and rank in the database.
  :meth:`~psynet.trial.static.StaticTrialMaker.filter_nodes_query` receives
  the query and returns it with extra conditions.
  :meth:`~psynet.trial.static.StaticTrialMaker.node_priority` returns SQL
  expressions to sort by. Both can use columns of ``self.network_class`` and
  of your node class, including columns you add to it. Refer to those columns
  through your own class (``ColorNode.difficulty`` in the example), because a
  static trial maker's ``self.node_class`` is always ``StaticNode``.
- Decide whether the participant should get a trial at all in
  :meth:`~psynet.trial.chain.ChainTrialMaker.before_selection`. It runs before
  PsyNet looks for nodes and returns ``"wait"``, ``"exit"`` or ``None`` (go
  ahead).
- Set ``selection_pool_size`` to pass only the best-ranked eligible nodes to
  the Python hooks. Nodes outside the pool are ignored for that trial, unless
  ``custom_node_filter`` rejects every available node in the pool; PsyNet then
  loads them all and filters again, so the filter may see the same node twice
  in one selection. Keep filters free of side effects.

.. code-block:: python

    from sqlalchemy import Column, Integer

    class ColorNode(StaticNode):
        difficulty = Column(Integer)

    class ColorTrialMaker(StaticTrialMaker):
        selection_pool_size = 50

        def filter_nodes_query(self, query, participant, experiment):
            return query.filter(ColorNode.difficulty <= participant.var.level)

        def node_priority(self, participant, experiment):
            return [ColorNode.difficulty.desc()]

        def select_node(self, nodes, participant, experiment):
            return max(nodes, key=lambda node: score_item(node.definition))

``filter_nodes_query`` and ``node_priority`` work in SQL, so they cannot read
``node.definition``, which PsyNet stores in encoded form. Store anything you
filter or rank on in its own column. Chain trial makers have the same
hooks under the names ``filter_chains_query`` and ``chain_priority``.

Pages between trials
--------------------

To show a page between trials, such as a break halfway through, override
:meth:`~psynet.trial.main.TrialMaker.show_after_trial`. It receives the trial
that just finished and returns pages to show next, or ``None``:

.. code-block:: python

    class RatingTrialMaker(StaticTrialMaker):
        time_estimate_after_trials = 60

        def show_after_trial(self, trial):
            if trial.position == 24:
                return InfoPage("Take a break.", time_estimate=60)

These pages run once the trial is finalized and its feedback shown, and before
the next trial is prepared, so they don't affect either trial, and recordings
made on them belong to the participant. They are skipped after a failed trial.
The next trial can't be known yet, so check ``trial.position`` rather than showing a page
after every trial, which would include the last one.

Give each page a ``time_estimate``, which is the time credit the participant
earns for it; a page without one raises an error. PsyNet can't tell in advance
how many of these pages a participant will see, so set
:attr:`~psynet.trial.main.TrialMaker.time_estimate_after_trials` to the total
time you expect them to take. It is added to the experiment's duration
estimate, and the progress bar moves on by it when the trial loop ends rather
than during the pages themselves. In trial makers with
sync groups, the rest of the group waits at the next barrier, and the break
counts towards that barrier's ``late_after`` unless the page has a
``time_limit``.

.. _showing_the_next_trials_without_waiting:

Showing the next trials without waiting
---------------------------------------

After each response, the browser normally waits for the server to send the
next trial's page, and then for that page's sound, video or image to
download. When the trial order doesn't depend on the participant's answers,
pass ``prepare_trials_in_advance=True``:

.. code-block:: python

    StaticTrialMaker(
        id_="ratings",
        trial_class=RatingTrial,
        nodes=nodes,
        expected_trials_per_participant=len(nodes),
        prepare_trials_in_advance=True,
    )

The trial maker then keeps the participant's next ``n_upcoming_trials``
trials (two by default) created ahead of the current one, and each trial page
lists the files of those trials' pages.
The browser downloads them while the participant works on the current trial,
so the next page usually opens without waiting for its file. This covers the
page's media, such as an :class:`~psynet.modular_page.AudioPrompt` or
:class:`~psynet.modular_page.VideoPrompt`, and the picture of an
:class:`~psynet.modular_page.ImagePrompt`. A custom page lists any other files
it shows in :attr:`~psynet.timeline.Page.prefetch_urls`. The downloaded files
stay in the browser's memory, so this needs in-place timeline transitions,
which are on by default. An image shows without asking the server again only
if the browser may cache it: files that PsyNet serves as assets are, and so
are files in the experiment's ``static`` folder that an
:class:`~psynet.modular_page.ImagePrompt` shows, whose URLs it gives a content
version (``?v=...``).

Each trial page also carries the next trials' pages, rendered in advance. When
the participant answers, the browser swaps in the next trial's page at once,
and sends the answers to the server in the background, one at a time and in
order. The swapped-in page runs as usual, so trial events and page scripts
need no changes. The server still checks each answer: if it turns one down,
the browser shows its message and loads that trial again, and drops the
answers given after it. If the server's page for a trial differs from the one
swapped in, for example because it shows something that an earlier answer
changed, the browser replaces it with the server's page and logs a warning.

.. _prepared_trials_swapped_in:

Only a :class:`~psynet.modular_page.ModularPage` whose prompt and control
allow it is swapped in (a :class:`~psynet.page.JSPage` stays on screen
instead; see :doc:`trials/keeping_a_task_on_one_page`), which means that they render the same while an
earlier trial is on screen as when the server serves them, and run as usual
when swapped in. The built-in ``Prompt``, ``ImagePrompt``, ``AudioPrompt``,
``ColorPrompt`` and ``MusicNotationPrompt`` allow it, and so do ``NullControl``, ``PushButtonControl``,
``KeyboardPushButtonControl``, ``TextControl``, ``RadioButtonControl``,
``CheckboxControl``, ``DropdownControl``, ``NumberControl``, ``SliderControl``,
``MultiRatingControl`` and ``RatingControl``. A prompt or control of your own
allows it by setting ``can_swap_in_advance = True`` in its class body; a
subclass doesn't inherit the setting, as it may add behaviour that isn't safe.
The server must also accept any answer to the trial page, which would
otherwise be turned down with the next trial already on screen. So a
``RadioButtonControl``, ``CheckboxControl`` or ``DropdownControl`` with
``force_selection=True`` (the default for radio buttons and dropdowns), which
asks for a missing answer, still waits for the server, and so does a
``NumberControl``. The server log says why a trial maker's pages wait.

The browser also waits for the server as before when:

* a trial's ``show_trial`` returns more than one page, or a page with a
  ``time_limit``, recording, a full page reload, a ``session_id`` or
  ``render_in_advance=False``;
* the page has a ``validate`` function or ``check_ready_for_response``;
* an answer includes a recording or another file to upload;
* a trial gives feedback, or ``show_after_trial`` returns a page; the trial
  after it waits for the server;
* ``check_performance_every_trial`` checks a trial (see
  :meth:`~psynet.trial.main.TrialMaker.should_check_performance_after`); the
  trial after it waits for the check, though its files still download early.

Pages directly in the timeline are also shown without waiting; see
:ref:`showing_the_next_page_without_waiting`.

Some trial makers can't prepare trials in advance; see the
``prepare_trials_in_advance`` parameter of
:class:`~psynet.trial.static.StaticTrialMaker`. A page module can keep one
page on screen for all the trials instead; see
:doc:`/code/trials/keeping_a_task_on_one_page`.
:download:`The simple audio rating demo <../../demos/experiments/simple_audio_rating/experiment.py>`
downloads its sounds this way, and
:download:`the rapid ratings with built-in pages demo <../../demos/features/rapid_ratings_built_in/experiment.py>`
swaps in each picture at once.

.. _trial_after_the_response:

After the response
------------------

:meth:`~psynet.trial.main.Trial.score_answer` returns the trial's score, which
is stored as ``self.score``. From ``demos/experiments/static``:

.. literalinclude:: ../../demos/experiments/static/experiment.py
   :pyobject: AnimalTrial.score_answer

:meth:`~psynet.trial.main.Trial.show_feedback` returns a page shown after the
response:

.. code-block:: python

    def show_feedback(self, experiment, participant):
        return InfoPage("Correct!" if self.score else "Incorrect.", time_estimate=3)

For recordings, return a page with an
:class:`~psynet.modular_page.AudioRecordControl` or
:class:`~psynet.modular_page.VideoRecordControl`. To analyze the recording on
the server, inherit from :class:`~psynet.trial.audio.AudioRecordTrial` (or
:class:`~psynet.trial.video.CameraRecordTrial`) *before* the trial class, and
define ``analyze_recording``. With the classes the other way round, the
analysis never runs. The returned dictionary must include ``"failed"``;
``True`` fails the trial. The ``demos/pipelines/tapping`` demo analyzes each
tapping recording:

.. literalinclude:: ../../demos/pipelines/tapping/repp_utils.py
   :pyobject: TapTrial.analyze_recording

The analysis runs in a background process. By default, feedback waits until
the trial is finalized (the analysis has finished and ``on_finalized`` has set
``score``) or has failed, for example because the analysis rejected the
recording. In ``show_feedback``, check ``self.failed`` to tell the two apart.
Results such as ``self.analysis`` exist only if the analysis ran; for
recording trials, ``failed_reason == "analysis"`` means it ran and rejected
the recording.
Set ``wait_for_feedback = False`` on the trial class to skip waiting; feedback
may then see a trial whose analysis is still running.

For a performance check, set ``check_performance_at_end=True`` or
``check_performance_every_trial=True`` and choose a built-in check with
``performance_check_type`` (``"score"``, ``"performance"``, or
``"consistency"``) and ``performance_threshold``. With ``score_answer``
defined, this passes participants whose total score is at least 5:

.. code-block:: python

    class CustomTrialMaker(StaticTrialMaker):
        performance_check_type = "score"
        performance_threshold = 5

    CustomTrialMaker(..., check_performance_at_end=True)

PsyNet raises an error if checks are enabled without a
``performance_check_type`` or a custom check. For other rules, override
:meth:`~psynet.trial.main.NetworkTrialMaker.performance_check` and return a
dictionary with ``score`` and ``passed``. To show a page to participants who
pass, set ``give_end_feedback_passed = True`` and override
:meth:`~psynet.trial.main.TrialMaker.get_end_feedback_passed_page`. The
``demos/experiments/static`` demo does both:

.. literalinclude:: ../../demos/experiments/static/experiment.py
   :pyobject: AnimalTrialMaker

To change what failing participants see, override
:meth:`~psynet.trial.main.TrialMaker.check_fail_logic`.

``fail_trials_on_participant_performance_check`` (default ``True``) controls
whether a failed check also fails the participant's trials in this trial
maker. See :doc:`/code/trials/participant_and_trial_failure`.

Trials without a trial maker
----------------------------

:meth:`~psynet.trial.main.Trial.cue` puts a single trial into the timeline,
with no trial maker. You then choose the trials yourself with timeline
constructs such as :func:`~psynet.timeline.for_loop`. The argument is the
trial's definition as a ``dict``, a function returning one, or a
:class:`~psynet.trial.chain.ChainNode`. In ``demos/experiments/trial``, each
participant rates three randomly sampled words:

.. literalinclude:: ../../demos/experiments/trial/experiment.py
   :start-at: word_ratings = Module(
   :end-before: class Exp

With a node, the trial takes the node's definition and can use its assets
through ``self.node.assets``. Pass the nodes to the enclosing
:class:`~psynet.timeline.Module`; functions inside the module can then take a
``nodes`` argument. From ``demos/experiments/trial_2``:

.. literalinclude:: ../../demos/experiments/trial_2/experiment.py
   :start-at: NODES = [
   :end-before: class Exp

Without nodes, pass trial-specific assets to ``cue`` with ``assets``. This
suits externally hosted and on-demand assets, as in
``demos/experiments/trial_3``:

.. literalinclude:: ../../demos/experiments/trial_3/experiment.py
   :start-at: audio_ratings = Module(
   :end-before: class Exp

To create related database records in the same transaction as the trial, pass
an ``on_trial_created`` callback, and pass request-local values for it through
``creation_context``. Assign relationships in the callback rather than IDs,
because the trial's database ID may not exist until the transaction flushes.
If the callback raises an exception, the trial and the related records are
both rolled back. Passing ``creation_context`` without ``on_trial_created``
raises an error. ``demos/features/trial_cue_adaptive`` uses this for a
participant-level staircase inside a :func:`~psynet.timeline.while_loop`; the
:doc:`/skills/make-experiment-adaptive` skill describes the recommended
approach to adaptive designs.

In group games, cued trials can be the rounds. Set ``sync_group_type`` on
the trial class and cue it inside a :class:`~psynet.timeline.Module`:
``cue`` numbers each group's rounds by itself, and the trials that the
members of a group cue in one round share one
:class:`~psynet.sync.SyncGroupRound`, whose ``var`` holds the group's
results. Each trial records the group, the player's role and the round.
``definition`` can then be a function of ``group`` and ``round``, called
once per group and round. ``round=`` overrides the automatic round in the
rare cases that need it. See :ref:`rounds-cued-trials`.

A trial maker is the better choice when trials should be balanced across
nodes or participants, when chains develop across participants, or when you
need performance checks or trial-based recruitment.

Where the data goes
-------------------

Nodes and trials are database rows, so you can inspect them in the dashboard's
database view while the experiment runs, and query them in code:

.. code-block:: python

    StaticNode.query.filter_by(trial_maker_id="ratings").all()
    trial.node
    node.all_trials
    participant.all_trials

:func:`psynet.experiment.get_trial_maker` returns a trial maker by its
``id_``.

.. _trial_maker_dashboard_pages:

A dashboard page for a trial maker
----------------------------------

A trial maker can add its own page to the dashboard's Monitor menu, for
example to follow how many ratings each stimulus has while the experiment
runs. Set :attr:`~psynet.trial.main.TrialMaker.dashboard_page_title`, return
the page's data from :meth:`~psynet.trial.main.TrialMaker.dashboard_data`,
and render a template in :meth:`~psynet.trial.main.TrialMaker.dashboard_page`
with :meth:`~psynet.trial.main.TrialMaker.render_dashboard_template`.
This example assumes your trial class is called ``RatingTrial``, each
node's definition has a ``"name"`` key, and each answer is a single number:

.. code-block:: python

    class RatingTrialMaker(StaticTrialMaker):
        dashboard_page_title = "Ratings"

        def dashboard_data(self):
            trials = RatingTrial.query.filter_by(
                trial_maker_id=self.id, finalized=True, failed=False
            )
            ratings = {}
            for trial in trials:
                ratings.setdefault(trial.node.definition["name"], []).append(trial.answer)
            return {
                "stimuli": [
                    {"name": name, "n": len(values), "mean": sum(values) / len(values)}
                    for name, values in sorted(ratings.items())
                ]
            }

        def dashboard_page(self):
            return self.render_dashboard_template("ratings_dashboard.html")

The menu then lists **Ratings: <trial maker id>** for each trial maker of
this class. Put the template in the experiment's ``templates`` directory. It
extends ``psynet_dashboard.html`` for the dashboard's menu and styling, and
receives ``title``, ``data`` and ``data_url``, from which the page can fetch
fresh data:

.. code-block:: html+jinja

    {% extends "psynet_dashboard.html" %}
    {% block body %}
        <h1>{{ title }}</h1>
        <table class="table table-sm w-auto" id="ratings"></table>
    {% endblock %}
    {% block scripts %}
        {{ super() }}
        <script>
            function show(data) {
                const table = document.getElementById("ratings");
                const rows = data.stimuli.map((s) => [s.name, s.n, s.mean.toFixed(2)]);
                table.replaceChildren();
                [["Stimulus", "Ratings", "Mean"], ...rows].forEach((row) => {
                    const tr = table.insertRow();
                    row.forEach((value) => (tr.insertCell().textContent = value));
                });
            }
            show({{ data | tojson }});
            const url = new URL({{ data_url | tojson }}, window.location.origin);
            setInterval(async () => show(await (await fetch(url)).json()), 5000);
        </script>
    {% endblock %}

Both the page and its data need a dashboard login. Graph chain trial makers
come with such a page; see :ref:`graph_chains`.

.. seealso::

   :doc:`/reference/api/trial/static` and :doc:`/reference/api/trial/main` in
   the API reference.
