.. _deploy_from_archive:
.. highlight:: shell

======================
Deploying from archive
======================

A PsyNet experiment can be redeployed with the data from an earlier export,
for example after the server was shut down because of a problem that you have
since fixed. Pass the export to the usual deploy command with ``--archive``:

.. code:: bash

    psynet deploy ssh --app my-experiment --archive exports/latest
    # or: --archive export.zip
    # or: --archive path/to/database

``psynet export`` writes the export to ``exports/latest/`` in the experiment
directory, and the dashboard's Export tab downloads it as ``<deployment ID>__export.zip``.
``--archive`` also accepts the ``database/`` directory itself.

Only the table CSVs under ``database/`` are sent to the server. PsyNet re-packs
whatever you pass to ``--archive`` before deploying it, so the recruiter
identifier sidecars and any exported asset files in an ``export.zip`` stay on
your computer.

The deployment uses the code currently in your experiment directory, so you
can fix small bugs before redeploying. The database structure depends on the
PsyNet version, so don't upgrade PsyNet between exporting and redeploying
unless you know that the structure hasn't changed. The deployment reuses the
assets uploaded previously; changing the asset generation code and
redeploying does not create new assets.

``psynet debug`` accepts ``--archive`` in the same way, for example:

.. code:: bash

    psynet debug local --archive export.zip

Recruitment
-----------

Redeploying from an archive restores only the database tables into the new
deployment's database; it does not restore Redis recruiter state such as a
previous Prolific study ID or Lucid survey number. As a result, redeploying
from an archive cannot resume an existing study or survey on an external
recruitment platform. If more participants are still needed, the redeployed
experiment opens a **new** study or survey, so pause or close any previous
study or survey before redeploying to avoid recruiting into both at once.

PsyNet decides how many places to request from the restored database:

- **Nobody is needed**, because all recruitment targets are met or the
  experiment has reached ``soft_max_experiment_payment``: PsyNet does not
  create a study or survey, and it does not open one later.
- **The number still needed is certain**: PsyNet requests that many places, up
  to ``initial_recruitment_size``. For example, it requests one place if 9 of
  10 participants had finished. This applies to trial makers with
  ``recruit_mode="n_participants"`` that count participants when they finish
  the whole experiment.
- **Otherwise** PsyNet requests ``initial_recruitment_size`` places, as for a
  new deployment. This applies to trial targets (``recruit_mode="n_trials"``),
  ``n_participants_completion="trial_maker"``, custom recruitment criteria, and
  timelines with groups or other barriers. To request fewer, lower
  ``initial_recruitment_size``, or the platform quota if you set one, before
  redeploying.

An explicit platform quota
(``prolific_recruitment_config["total_available_places"]`` on Prolific or
``lucid_recruitment_config["survey"]["Quota"]`` on Lucid) replaces
``initial_recruitment_size``, even if it is larger. PsyNet lowers it to the
number still needed if that is certain, and otherwise leaves it unchanged. If
``initial_recruitment_size`` is 0 or less, PsyNet opens no study or survey, even
with an explicit quota.

PsyNet cannot tell when your own code makes participants depend on each other
or counts them differently, for example if
:meth:`~psynet.trial.chain.ChainTrialMaker.before_selection` waits for a
partner, or a trial maker overrides ``n_complete_participants`` to count only
one condition. The first batch can then be too small. Check the number of
places after launch and add more on the platform if needed.

Participants who were still ``working`` when you exported are not counted when
PsyNet sizes the first batch, because they typically cannot continue on the new
deployment. They do count afterwards, when PsyNet decides whether to recruit
more people, so each of them takes up a place that nobody will fill. With
``auto_recruit`` on, recruitment can therefore stop short of the target by up to
that many people, if the first batch was smaller than the number still needed or
if new participants fail or leave. In that case, add places on the platform
yourself. A custom recruitment criterion that counts ``working`` participants
can also conclude that nobody is needed, so that no study or survey is opened.

To recruit more people than the exported experiment needed, change the target
before redeploying:

- Raise ``target_n_participants`` in your experiment code.
- Raise ``soft_max_experiment_payment`` on the dashboard before you export. The
  database stores this limit, so the archive restores the exported value. This
  is only possible while the original server is still running.
- Trial targets, such as ``target_trials_per_node``, are stored with each
  network in the database. Changing them in your code does not affect restored
  networks.
