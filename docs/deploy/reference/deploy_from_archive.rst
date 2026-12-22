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

When launching an archive redeploy, PsyNet sizes the initial recruitment batch
from the restored database and the experiment's recruitment criteria (such as
:meth:`~psynet.trial.main.TrialMaker.n_participants_criterion` and
:meth:`~psynet.trial.main.TrialMaker.n_trials_criterion`), capped at
``initial_recruitment_size``. Restored ``working`` participants are not counted
as filled places when sizing that initial batch, because they were in progress
on the previous deployment and typically cannot resume on the new one:

- If the restored experiment already needs no more participants (or has reached
  ``soft_max_experiment_payment``), PsyNet skips opening recruitment instead of
  creating a new study or survey.
- If fewer than ``initial_recruitment_size`` participants are still needed,
  only that remaining number of places is requested.
- If the experiment has no PsyNet recruitment criteria, or uses a custom
  :class:`~psynet.timeline.RecruitmentCriterion` whose remaining participant
  count cannot be inferred, PsyNet falls back to ``initial_recruitment_size``.
  Lower ``initial_recruitment_size`` in ``config.txt`` before redeploying if
  you want a smaller first batch in that case.
