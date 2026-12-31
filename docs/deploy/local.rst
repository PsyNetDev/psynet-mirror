Local deployments
=================

Use a local deployment to collect data on one computer, for example in a
laboratory or in the field. You start the study with one command, and
participants take part on that computer. PsyNet saves the study as it goes, so
you can stop at the end of the day, or lose power, and carry on later. When you
export, you get a folder with all the answers and recordings.

Run a study
-----------

This example runs a study called ``gibbs``. The experiment must use the generic
recruiter (``recruiter = generic`` in ``config.txt``). Run every command in the
experiment directory.

**1. Start the study.** Choose an ID for it, using lowercase letters, digits
and dashes:

.. code-block:: bash

    psynet deploy local --id gibbs

When the study is ready, PsyNet opens the dashboard and a participant page for
you to check, and prints a link to each. For real participants, open the
participant link in your own browser on this computer. Open it again for each
new participant.

Participants can't use their own phones, or other computers on the network, even
if the link opens there: browsers block the microphone and camera on such links.
To use several devices, deploy to a server instead (see
:doc:`how_deployment_works`).

**2. Stop the study.** Press Ctrl-C in the terminal, and wait until the command
finishes. PsyNet saves a snapshot, which is a copy of the study's database, if
the latest one is out of date.

**3. Resume the study.** Run the same command again:

.. code-block:: bash

    psynet deploy local --id gibbs

PsyNet lists the ten most recent snapshots and asks which one to resume. Press
Enter to choose the latest one. A participant who was partway through can
reload their page and continue. Don't use the participant link for this, because
it starts a new participant.

To skip the question, for example in a script, add ``--snapshot latest``, or
the number in the **Snapshot** column, such as ``--snapshot 4``.

**4. Export the data.** You can do this after you have stopped the study, or
while it is running, from a second terminal:

.. code-block:: bash

    psynet export local --id gibbs

The answers and recordings are saved in ``exports/latest/``. See :ref:`data` for
what the folder contains. This works even if you have run or debugged something
else since: PsyNet then exports the study's latest snapshot.

**5. Copy the export to another disk or computer.** Do this after each day of
testing. The export is your backup: it is complete, whereas the snapshots stay on
this computer and leave out recordings. It contains participants' data, so keep
the copy somewhere secure.

Common situations
-----------------

Start again with an empty database
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

For example, you might do this after a pilot. Choose ``0`` when PsyNet asks
which snapshot to resume, or run:

.. code-block:: bash

    psynet deploy local --id gibbs --snapshot none

This doesn't delete the earlier snapshots. You can still resume them, but the
new run becomes the default, both for resuming and for exporting. Export the
earlier data first if you want to keep it.

Collect a second wave of participants
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

To collect the second wave in a new, empty database, use a new ID:

.. code-block:: bash

    psynet deploy local --id gibbs-wave2

You can then export or resume either wave by its ID. With the same ID and
``--snapshot none``, you could add new participants to the wrong wave by mistake.

Move or rename the experiment directory
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Stop the study first. The snapshots are inside the directory, so they move with
it. Then run the same command in the new location. You can't move a study to
another computer in this way, because snapshots don't contain recordings. Export
it, and finish it on this computer.

If you moved it while the study was running, stop the study now, and run the
same command in the new location. PsyNet can't save snapshots in between, and
shows an error when you stop. The data is still in the database, and is saved
when you run the command in the new location. Don't create a new directory at
the old location until then.

Upgrade PsyNet
^^^^^^^^^^^^^^

Finish the study with the PsyNet version you started it with, or export the
data before you upgrade. A new version may not be able to open snapshots from
an older one.

If you have already upgraded, PsyNet tells you when it can't open a snapshot,
and names the version that the study was started with. Your data is not
changed. Install the version that you last ran the study with, and then resume
or export it.

If something goes wrong
-----------------------

The computer crashed or lost power
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Run the same command again:

.. code-block:: bash

    psynet deploy local --id gibbs

PsyNet first saves what is still in the database, and then offers it as the
latest snapshot.

"Another local PsyNet experiment is already running"
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Only one experiment at a time can use the local database. The message shows
the ID and directory of the one that is running. Press Ctrl-C in its terminal,
wait until it finishes, and run your command again.

To run two studies at once, give the second one its own database, Redis server,
port and development folder, as described in
:ref:`running_several_local_experiments`. Don't use ``--isolated`` to collect
data, because its database is deleted when you stop.

"Leftover PsyNet server, worker, or snapshot processes are still running"
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Something from an earlier run is still using the database, and PsyNet couldn't
stop it. If you share the computer, first check that nobody else is running a
study. The message lists the process numbers (pids). Stop each one with
``kill <pid>`` (this may need an administrator), or restart the computer, and run your
command again. If the process isn't an experiment, close other programs that
use the database, such as pgAdmin.

A snapshot is damaged
^^^^^^^^^^^^^^^^^^^^^

If PsyNet says that a snapshot **is corrupt or incomplete**, resume the newest
one that isn't damaged. For example, if snapshot 12 is damaged:

.. code-block:: bash

    psynet deploy local --id gibbs --snapshot 11

If PsyNet says that the study **has incomplete snapshots**, one of a snapshot's
two files is missing or can't be read. The message gives its number. Move the
files with that number out of ``data/snapshots/gibbs/``, for example
``000012.zip`` and ``000012.json``, and run the command again. Keep them until
you have checked that no data is missing.

"The local database contains an unmanaged PsyNet experiment"
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The database contains data that PsyNet has no snapshots of, for example from an
older version of PsyNet. PsyNet won't delete it without asking. Go to the
directory of the experiment that the data came from, and save it under an ID
that you haven't used yet:

.. code-block:: bash

    psynet deploy local --id rescued --adopt-existing

This saves the data as a snapshot and offers to resume it.

If you no longer have that directory, follow the steps in the next section.

"... whose directory was moved or deleted"
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The database contains data from a study whose directory was moved or deleted.
If you moved it, run that study's usual command in the new location. If you
wanted to start a different study, press Ctrl-C and then start it.

If you deleted only its ``data`` directory, run that study's usual command there
and add ``--adopt-existing``.

If you deleted the whole directory, or these steps don't work, save the data in
another experiment's directory, under an ID that you haven't used yet:

.. code-block:: bash

    psynet deploy local --id rescued --adopt-existing --snapshot none

This also starts that experiment, with an empty database. Don't collect data in
it: press Ctrl-C, and then start your own study with its usual ID.

The rescued data is in ``data/snapshots/rescued/000001.zip``. To open it, go to
a directory with the original experiment's code, and give the full path of that
file:

.. code-block:: bash

    psynet deploy local --id rescued --archive /path/to/000001.zip

How snapshots work
------------------

Each snapshot is a copy of the whole database, in ``data/snapshots/<id>/``.
PsyNet saves one:

- when a participant finishes;
- every ten minutes, if the data has changed;
- when you stop the study, if the latest snapshot is out of date;
- before another experiment replaces the local database, if there is unsaved
  data. If saving fails, the other experiment doesn't start.

Data from ``psynet debug local`` is not saved as a snapshot, even if you started
from one with ``--archive``. The next experiment replaces it without asking. The
exception is ``--adopt-existing``, which saves whatever is in the local
database, so don't add it straight after debugging.

``psynet load`` replaces the local database without saving it first. Stop your
study with Ctrl-C before you use it. The next time you resume the study, the
data you loaded can appear as the latest snapshot, so check the list before you
press Enter.

Snapshots contain participants' data, and are **not anonymized**. PsyNet keeps
them out of Git. They don't contain asset files, such as recordings, which are
stored separately on the same computer (by default in
``~/psynet-data/assets/``). Don't delete those files before you have exported
them.

Without ``--id``, ``psynet export local`` exports whatever is in the local
database, such as a debug run.

You can change two settings in ``config.txt``:

- ``snapshot_on_participant_finish = false`` stops PsyNet saving a snapshot
  whenever a participant finishes. Use it if this makes the computer slow.
- ``snapshots_to_keep = 20`` is how many recent snapshots to keep. PsyNet also
  keeps the last snapshot of every launch, so removing old ones doesn't lose
  collected data. Set it to ``0`` to keep them all.

``--legacy`` works with local deployments, but ``--docker`` doesn't. For a
record of every launch, snapshot and export, see :doc:`history`.
