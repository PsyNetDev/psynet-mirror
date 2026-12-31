=========
PsyNet 15
=========

PsyNet 15 is in development. This page collects its highlights as they land.
The `changelog <https://gitlab.com/PsyNetDev/PsyNet/-/blob/master/CHANGELOG.md>`_
lists every change.

Pages without waiting for the server
------------------------------------

**The next page appears as soon as the participant answers**, where PsyNet
can tell what it is, and the answer is sent in the background:

- A page that comes straight after another page in the timeline, with no
  code in between, is rendered in advance. Nothing to change; opt a page out
  with ``render_in_advance=False`` if it shows something the previous answer
  changes (see :ref:`showing_the_next_page_without_waiting`).
- Such pages get a **Back** button when the earlier page collects no answer,
  as in a run of instruction pages. Hide it with ``show_back_button=False``
  (see :ref:`going_back_to_the_previous_page`).
- ``StaticTrialMaker(prepare_trials_in_advance=True)`` prepares a
  participant's trials in order, shows the next trial's page as soon as the
  participant answers and downloads the next trials' files early (see
  :ref:`showing_the_next_trials_without_waiting`).
- The new :class:`~psynet.page.JSPage` is a page written as your own HTML
  and one JavaScript module. Consecutive trials share one page, which suits
  fast tasks such as reaction time tasks (see
  :doc:`/code/trials/keeping_a_task_on_one_page`).

Code that relied on the old behaviour may notice that page UUIDs now follow
from the participant and the page rather than being random, and that the
undocumented ``psynet.nextPagePending`` is now
``psynet.pageState.submitting``.

Page configuration
------------------

**``js_vars`` is now ``page_config``.** A page's JavaScript gets three kinds
of data, each with its own name:

- ``page_config``, read as ``psynet.pageConfig``, configures the page, such as
  a task's timings or a slider's range. It is the same for every trial the
  page shows.
- ``contents``, read as ``psynet.page.contents``, holds what the page shows,
  such as a trial's stimulus, and can change from trial to trial; on a page
  that shows several trials, each ``update()`` receives it (see
  :doc:`/code/trials/keeping_a_task_on_one_page`).
- PsyNet's own state for the page, such as its page UUID, is internal and no
  longer mixed into the page's configuration.

Rename these in your experiment:

.. list-table::
   :header-rows: 1

   * - Before
     - Now
   * - ``Page(js_vars=...)``, ``ModularPage(js_vars=...)``
     - ``page_config=...``
   * - ``get_js_vars()``
     - ``get_page_config()``
   * - ``psynet.var``
     - ``psynet.pageConfig``
   * - ``vars`` in a page module's ``activate()``
     - ``config``

The old names keep working until PsyNet 16, with a warning in Python that
points at the line to change, and a console warning when ``psynet.var``
reads one of PsyNet's internal values. See :doc:`/code/pages/custom_front_ends`.

While renaming, check what you pass: a value that differs from trial to
trial, such as a stimulus or a condition's parameter, belongs in the page's
``contents``, and one that differs between rounds of a live game belongs in
the game's settings and views. The page's configuration is for what stays
the same.

CPU-heavy async jobs
--------------------

**CPU-heavy async jobs, such as recording analyses, run in their own CPU
workers.** A worker process runs many jobs at once, but they only take turns
while they wait, so a job that computes for seconds used to stall the others,
including jobs holding a participant's database lock. Each worker process now
starts ``cpu_processes_per_worker`` CPU workers beside it (default ``1``),
which run CPU-heavy jobs one at a time (see :ref:`async_job_cpu_heavy`).

This is a breaking change: **say whether each of your async jobs is
CPU-heavy**, i.e. computes for long, as an audio analysis or model fit does,
rather than mostly waiting, as a web API call does. Without the declaration,
PsyNet raises an error that explains the choice. Search for
``AsyncCodeBlock(``, ``WorkerAsyncJob(``, ``WorkerAsyncProcess(``,
``def async_post_trial``, ``def async_post_grow_network`` (now
``async_post_grow``, see :ref:`chains_not_networks`) and
``def async_on_deploy``, then:

- pass ``cpu_heavy=True`` or ``cpu_heavy=False`` to each ``WorkerAsyncJob``,
  ``AsyncCodeBlock`` and deprecated ``WorkerAsyncProcess``:

  .. code-block:: python

      from psynet.async_job import WorkerAsyncJob

      WorkerAsyncJob(
          function=analyse, arguments={"trial": trial}, cpu_heavy=True
      ).enqueue()

- set ``async_post_trial_cpu_heavy = True`` or ``False`` on each trial class
  that defines ``async_post_trial``, unless it inherits it from a recording
  trial such as ``AudioRecordTrial``, which declares ``True``;
- set ``async_post_grow_cpu_heavy`` on each chain class that
  defines ``async_post_grow``, and ``async_on_deploy_cpu_heavy`` on
  each node class that defines ``async_on_deploy``. Media imitation-chain and
  media Gibbs nodes, which synthesize stimuli there, declare ``True``.

``psynet test local`` warns when a job's measured CPU time contradicts its
declaration. CPU workers need a Dallinger version with
``cpu_processes_per_worker``; the performance test counts them and sizes
``worker_processes`` for them too (see :doc:`/test/scalability`).

.. _chains_not_networks:

Chains are called chains
------------------------

**PsyNet's names now say "chain" where they said "network".** A "network" was
how PsyNet stored a chain, and the word also suggested a social network. The
old names keep working until PsyNet 16, with a warning that points at the
line to change. These uses need changing now:

- set a renamed class attribute, such as ``run_async_post_grow_network``, in
  the class body rather than on the finished class;
- write ``relationship("psynet.trial.chain.Chain")`` instead of
  ``relationship("ChainNetwork")`` in a table of your own, and the new name of
  any other renamed class that a ``relationship`` names;
- import a chain class by name if you relied on ``import *``, for example
  ``from psynet.trial.gibbs import GibbsChain``;
- rename a method or attribute of your own trial maker if it now has the name
  of one of PsyNet's, such as ``chains``, ``n_chains`` or ``create_chain``.

Rename these in your experiment:

.. list-table::
   :header-rows: 1

   * - Before
     - Now
   * - ``ChainNetwork``, ``GraphChainNetwork``, ``ImitationChainNetwork``,
       ``MediaImitationChainNetwork``, ``AudioImitationChainNetwork``,
       ``CameraImitationChainNetwork``
     - ``Chain``, ``GraphChain``, ``ImitationChain``,
       ``MediaImitationChain``, ``AudioImitationChain``,
       ``CameraImitationChain``
   * - ``GibbsNetwork``, ``MediaGibbsNetwork``, ``AudioGibbsNetwork``,
       ``ImageGibbsNetwork``, ``HtmlGibbsNetwork``, ``VideoGibbsNetwork``
     - ``GibbsChain``, ``MediaGibbsChain``, ``AudioGibbsChain``,
       ``ImageGibbsChain``, ``HtmlGibbsChain``, ``VideoGibbsChain``
   * - ``MCMCPNetwork``
     - ``MCMCPChain``
   * - ``network_class=...``, ``default_network_class``
     - ``chain_class=...``, ``default_chain_class``
   * - ``wait_for_networks=...``
     - ``wait_for_chains=...``
   * - ``allow_revisiting_networks_in_across_chains=...``
     - ``allow_revisiting_chains=...``
   * - ``async_post_grow_network``, ``run_async_post_grow_network``
     - ``async_post_grow``, ``run_async_post_grow``
   * - ``balance_across_networks``
     - ``balance_across_chains``
   * - ``randomize_dimension_order_per_network``
     - ``randomize_dimension_order_per_chain``

Few experiments use these, but they have changed too:

.. list-table::
   :header-rows: 1

   * - Before
     - Now
   * - ``grow_network``, ``call_grow_network``, ``network_is_ready_to_grow``,
       ``get_networks_ready_to_grow``, ``network_ready_to_grow_condition``,
       ``queue_async_post_grow_network`` on trial makers
     - ``grow_chain``, ``call_grow_chain``, ``chain_is_ready_to_grow``,
       ``get_chains_ready_to_grow``, ``chain_ready_to_grow_condition``,
       ``queue_async_post_grow``
   * - ``networks``, ``n_networks``, ``network_query``, ``create_network``,
       ``create_networks_within``, ``create_networks_across`` on trial makers
     - ``chains``, ``n_chains``, ``chain_query``, ``create_chain``,
       ``create_chains_within``, ``create_chains_across``
   * - ``grow_networks``, ``grow_network`` on ``Experiment``
     - ``grow_chains``, ``grow_chain``
   * - ``call_async_post_grow_network`` on chains and ``Experiment``
     - ``call_async_post_grow``
   * - ``TrialNetwork``, ``NetworkTrialMaker``, ``NetworkTrialMakerState``,
       ``StaticNetwork``, ``AssetNetwork``
     - ``BaseChain``, ``BaseChainTrialMaker``, ``BaseChainTrialMakerState``,
       ``StaticChain``, ``AssetChain``
   * - ``GenericTrialNetwork``, which holds the nodes of ``Trial.cue`` and
       isn't a chain
     - ``CuedTrialContainer``
   * - ``set_network``, ``add_default_network``, ``get_default_network`` on
       nodes
     - ``set_chain``, ``add_container``, ``get_container``
   * - ``network`` and ``network_id`` on assets, async jobs and errors;
       ``networks`` on assets and sync groups
     - ``chain`` and ``chain_id``; ``chains``
   * - ``network=...`` in any of these methods, and when creating a node, a
       ``WorkerAsyncJob`` or a ``LocalAsyncJob``
     - ``chain=...``

A method that your experiment overrides under its old name is still called.

For example:

.. code-block:: python

    # Before
    class ColorNetwork(GibbsNetwork):
        def make_definition(self):
            return {"color": self.balance_across_networks(COLORS)}

    GibbsTrialMaker(network_class=ColorNetwork, wait_for_networks=True, ...)

    # Now
    class ColorChain(GibbsChain):
        def make_definition(self):
            return {"color": self.balance_across_chains(COLORS)}

    GibbsTrialMaker(chain_class=ColorChain, wait_for_chains=True, ...)

You don't have to rename your own classes, such as ``ColorNetwork`` above. The
database and exports record each chain's class by name, so if you will load
data collected before the change (``psynet load`` or ``--archive``), keep the
old class name: PsyNet can't match the stored chains to a renamed class.

Use ``node.chain`` and ``trial.chain`` for a node's or trial's chain, and
``chain_id`` for its ID. They also work in queries, such as
``MyTrial.query.filter_by(chain=chain)``. ``node.network`` and
``trial.network`` stay, without a warning.

**Exports say "chain" too, so analysis scripts that read their files need
changing.** These names are different in exports made with PsyNet 15:

.. list-table::
   :header-rows: 1

   * - File
     - Before
     - Now
   * - ``database/``
     - ``network.csv``
     - ``chain.csv``
   * - ``database/``
     - ``asset_network.csv``
     - ``asset_chain.csv``
   * - ``asset.csv``, ``asset_chain.csv``, ``async_job.csv``, ``error.csv``,
       ``info.csv``, ``node.csv``, ``transformation.csv``,
       ``transmission.csv``, ``trial.csv``, ``vector.csv``, and
       ``assets/manifest.csv``
     - ``network_id``
     - ``chain_id``
   * - ``chain.csv``
     - ``async_post_grow_network_required``, ``..._requested``,
       ``..._complete``, ``..._failed``
     - ``async_post_grow_required``, ``..._requested``, ``..._complete``,
       ``..._failed``
   * - ``chain.csv``, ``type`` column
     - ``psynet.trial.chain.ChainNetwork``, and the same for the other
       renamed classes
     - ``psynet.trial.chain.Chain``
   * - ``module_state.csv``
     - ``participated_networks``, ``planned_network_ids``
     - ``participated_chains``, ``planned_chain_ids``
   * - Names of files in ``assets/``
     - ``network_3__degree_1__...``
     - ``chain_3__degree_1__...``, for assets created with PsyNet 15

``manifest.json`` uses the new names as well. ``load_export_table`` gives
older exports the new names, so a script that uses it can read both. If your
experiment defines its own ``chain`` table, or a ``chain_id`` column on one of
these tables, the old name stays for that one.

``chain.csv`` has some rows that aren't chains. They hold the nodes of trials
made with :meth:`Trial.cue <psynet.trial.main.Trial.cue>`, and a module can
have several: usually one for each node that you give the module. Their
``type`` is ``psynet.trial.main.CuedTrialContainer`` and their
``trial_maker_id`` is empty.

The live database keeps the ``network`` table and the ``network_id`` columns of
nodes and trials, which belong to Dallinger, so SQL queries on those tables
still use the old names. To use the new ones, query the read-only views in
``psynet_views`` instead, such as ``psynet_views.chain`` (see
:ref:`database_views`). PsyNet's own tables have changed: ``asset_network`` is
now ``asset_chain``, and ``asset``, ``async_job`` and ``error`` have a
``chain_id`` column. In Python, chain nodes and trials (subclasses of
``ChainNode`` and ``ChainTrial``) also have ``chain_id``, but the base
``Trial`` has only ``network_id``.

The dashboard's Networks tab is now called Chains, though the page itself comes
from Dallinger and still says "network". The routes that grow a chain are
``/chain/<id>/grow`` and ``/chain/<id>/call_async_post_grow``; the old
addresses work until PsyNet 16.

``psynet load`` and ``--archive`` accept the old names. The database's other
columns differ between versions too, though, so archives from PsyNet 14 don't
load. Finish a study with the PsyNet version that it started with: don't move
a running one to PsyNet 15 with ``--update``, which keeps its database.

The graph trial maker's ``network_structure`` keeps its name, because it does
describe a network.

Timeline constructs without labels
----------------------------------

**Timeline constructs no longer need labels.** The old forms keep working,
with a warning that names the arguments to delete:

- Delete the label that ``conditional`` and ``switch`` took as their first
  argument, so that ``conditional("is_adult", lambda participant: ...,
  logic)`` becomes ``conditional(lambda participant: ..., logic)``, and
  delete ``label=`` from ``for_loop``, ``sequence`` and ``randomize``.
- ``while_loop`` still accepts a label, as ``label=...``, which names its
  ``while_loop:<label>`` failure tag on timeout. If an analysis reads that
  tag, change ``while_loop("rounds", ...)`` to
  ``while_loop(..., label="rounds")``; otherwise delete the label. Without
  one, a lambda condition gives a tag such as
  ``while_loop:lambda@experiment.py:42``, which changes when the file is
  edited.
- ``participant.branch_log`` is gone, and ``log_chosen_branch`` is ignored
  with a warning; delete it, whether passed by keyword or by position. By
  position it is the third ``True``/``False`` after the branches, so
  ``conditional(condition, a, b, True, True, False, 7)`` becomes
  ``conditional(condition, a, b, True, True, 7)``. If an analysis needs to
  know which branch a participant took, store it with ``participant.var`` in
  a ``CodeBlock``.

See :doc:`/code/writing_a_timeline`.
