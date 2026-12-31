Local deployments
=================

Use a local deployment when collecting data on a computer in a laboratory or
in the field. Unlike disposable local debugging, every local deployment has a
required ID:

.. code-block:: bash

    psynet deploy local --id gibbs

The ID contains lowercase letters, digits, and dashes. It is scoped to the
experiment directory and identifies a history of database snapshots under
``data/snapshots/<id>/``.

A local deployment supports one computer only: participants take part on the
computer that runs the experiment. Other devices on the network are not
supported, even where they can open the experiment, as they can with
``--legacy``. Browsers block the microphone and camera on those devices,
because the connection isn't secure. To use several devices, deploy to a
server instead (see :doc:`how_deployment_works`).

Managed local snapshots currently support the standard and ``--legacy`` local
runners, but not ``--docker``.

Only one local experiment can use a given PostgreSQL database at a time.
Two experiments pointed at different databases can run together, including
the parallel tests in CI. PsyNet compares the host, port and name in
``DATABASE_URL``, so it recognizes the same database when one URL leaves out
the default port 5432 or uses another login. Starting a second
``psynet deploy local`` against the same database while another is still
running asks you to stop the running experiment first. Sequential launches
after a normal stop do not hit this error; they offer the previous snapshot
history instead.

Snapshots
---------

PsyNet creates a database snapshot when a participant finishes, every ten
minutes when the database has changed since the last snapshot, after a
normal shutdown (when needed), and before resetting the local database to
start another experiment. Snapshots are private, non-anonymized recovery
files for resuming on the same machine. They do not include assets or
replace a full :ref:`data export <data>`. PsyNet writes ``.gitignore`` files
in ``data/`` and ``data/snapshots/`` so that they are not committed to Git.

Before that recovery snapshot, ``psynet deploy local`` and ``psynet prepare``
stop leftover PsyNet worker processes, the ``flask run`` development server of
a local experiment using this database, and any
``python -m psynet.local_deployment`` snapshot copy. Other Flask applications
on the computer are left alone: PsyNet only stops a server that Dallinger
started. The snapshot copy is a child of the dev server. Killing the server
does not stop it, and it keeps PostgreSQL locks until the archive finishes.
If one of these processes is still running, the command refuses to reset the
database, so a writer cannot commit into a database the archive does not
contain. An experiment's server whose environment cannot be read, for example
because another account on this machine started it, is treated the same way.
If nothing shows whether such a server belongs to an experiment, the command
refuses only while someone is connected to the database.
Stopping the running deployment with Ctrl-C or SIGTERM writes the shutdown
snapshot before the process exits. A second Ctrl-C during that copy does not
leave a numbered archive without its metadata.

The ten-minute timer writes the first archive even when the ``response``
table is empty, so participants, trials, and assets are recoverable before
anyone answers. Later ticks skip a backup when the response watermark has
not grown and a fingerprint of every public table still matches the last
archive. That fingerprint changes when any row is inserted, updated, or
deleted, not only when a new response id appears. If the watermark or the
fingerprint cannot be read, the timer still writes a snapshot. Long-running
experiments therefore do not accumulate identical backups during quiet
periods.

Finish-time snapshots are on by default for managed local live deployments.
The copy runs in a separate process, so the local web server keeps serving
while PostgreSQL is archived. Disable them in ``config.txt`` or
``Experiment.config`` if they are too costly on the machine you are using::

    snapshot_on_participant_finish = false

If the last snapshot was taken because a participant finished, and no later
participant started, PsyNet skips the shutdown snapshot when that archive's
database fingerprint still matches the live database. Shutdown still
snapshots when a participant is in progress, when finish-time snapshots are
disabled, when nobody has finished yet, or when any table has changed since
the last archive.

While a deployment runs, PsyNet removes its old snapshots so that they don't
fill the disk. It keeps the 20 most recent ones and the last one of every
launch. Snapshots contain the whole database, so the ones that are left still
have all the data that was collected; what you give up is going back to an
earlier moment. Change the number in ``config.txt``, or keep every snapshot by
setting it to 0::

    snapshots_to_keep = 0

An archive without its metadata, metadata without its archive, or metadata
that cannot be read is not offered as a resume point. ``psynet deploy local``
stops and tells you to repair or remove that pair, rather than resuming from
an older snapshot and leaving the newer one behind. A newer broken pair also
forces a recovery snapshot before the database is reset.

Running the same command again displays the ten most recent snapshots and asks
which one to resume. The latest is selected by default. Scripts can bypass the
prompt:

.. code-block:: bash

    psynet deploy local --id gibbs --snapshot latest
    psynet deploy local --id gibbs --snapshot 4

To use the same ID with a new, empty database, choose ``0`` at the prompt or
pass ``--snapshot none``:

.. code-block:: bash

    psynet deploy local --id gibbs --snapshot none

This doesn't delete anything. PsyNet still saves an interrupted deployment
first, and the earlier snapshots remain available.

If you may go back to the earlier data, for example to collect a second wave
of participants, use a new ID instead, such as ``--id gibbs-wave2``. Within one
ID, the default is always the most recent snapshot. Resuming the first wave
to export it therefore makes the first wave the default again, and new
participants would be added to it.

Before resetting the shared local PostgreSQL database, PsyNet checks whether it
contains an interrupted managed deployment. If so, PsyNet saves a recovery
snapshot in the owning experiment directory. A failed recovery prevents the
new deployment from starting.

Stop a deployment before you rename or move its experiment directory. Its
snapshots move with it, and running the same command in the new location carries
on as before. While a deployment runs in a directory that was renamed, PsyNet
can't save snapshots. The data stays in the database, and is saved when you run
the same command in the new location.

If PsyNet can't tell where the directory went, or you deleted it, no local
experiment can start until the data in the database is saved. Save it in the
current experiment directory under an ID that you haven't used yet:

.. code-block:: bash

    psynet deploy local --id rescued --adopt-existing

This also resumes the saved data. If it belongs to a different experiment from
the one in the current directory, add ``--snapshot none``. PsyNet refuses to
adopt data under an ID that already has snapshots, because that would mix two
sets of data.

A database left behind by ``psynet debug local`` is discarded without
prompting, because debugging runs are disposable. The same applies to a
database that was only prepared and never launched. Any other mode, including
``bot``, is kept.

A local database from a live or sandbox run that PsyNet cannot account for,
such as one created before this snapshot system, is never discarded silently.
Adopt it explicitly after checking that the current experiment directory
contains the matching source:

.. code-block:: bash

    psynet deploy local --id gibbs --adopt-existing

Upgrading PsyNet during a study
-------------------------------

Finish a study with the PsyNet version you started it with, or export its data
before you upgrade. A new version can store data differently, and then it
can't resume a snapshot or archive from the old one. PsyNet checks this before
it resets the database, and names the version that the study was started with.
To use the data, install the version you last ran it with and export it, or pass
the snapshot file to ``psynet deploy local --archive``. To start with a new
database in the new version, pass ``--snapshot none``.

Deployment history
------------------

Local deploy and snapshot events are recorded in
``data/deployment-events.jsonl``. The same file also covers remote deploy,
sandbox, export, destroy, and operator comments. See
:doc:`history` for ``--comment``, ``psynet comment``, and
``psynet history``.
