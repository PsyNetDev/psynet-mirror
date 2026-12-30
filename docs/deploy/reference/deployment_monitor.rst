Deployment monitor
==================

.. _experiment_dashboard:

The experiment dashboard
------------------------

Every deployed or debugged experiment has its own dashboard. This is
your main tool for tracking and managing a single study while it is
running. The deploy or debug command prints its URL and user name (see
:doc:`/deploy/running_a_study`). For SSH deployments, the password is saved in
``launch-info.json`` rather than printed (see :ref:`ssh_server_launch_info`).

The menu on the left lists the dashboard's pages. On a phone, open it with the
**Menu** button. The dashboard is light or dark, following your device's
setting.

Key features:

- **Config (home page):** The experiment configuration, including the
  **auto_recruit** switch, which turns automatic recruitment on or off
  while the experiment runs.
- **Monitor > Networks:** A plot of the networks. Each network is a tile with
  its nodes in the order in which they grew. The dashed lines lead to each
  node's trials and say which participant took them. Drag the plot to move it
  and scroll to zoom. Select a network, node, trial, participant or arrow for
  its details, such as the participant's answer and the trial's page.
  You can search, sort and filter the networks. In very large experiments,
  **Fit all** gives an overview in which failed trials are red; click a place
  in it to zoom in there. See :ref:`dashboard_networks` for the comparison of
  networks and for the flags.
- **Monitor > Timeline:** Track participant counts, completions, and
  failures. See how many participants started, finished and left each module;
  select a module for its details. The page also shows the amount spent and
  the spending limits, which you can change here (see
  :doc:`/code/participants/payment`).
- **Monitor > Participants:** Look up a participant by their recruiter ID in
  the Worker ID field. The participant page shows their status and
  payments and a **Link for resuming session**. Participants whose bonus
  PsyNet could not confirm are listed under **Needs payment review**, with
  options to pay or dismiss the bonus.
- **Monitor > Errors:** Every recorded error with its stack trace; see
  :doc:`Error logging </deploy/reference/errors>`.
- **Monitor > Logger:** A live stream of log output.
- **Monitor > Resources:** The server's CPU, memory and free disk space, the
  number of working participants, and how many pages load and how fast. The
  page updates every minute and marks values beyond the limits at which PsyNet
  sends a warning (see :doc:`/reference/configuration`). Point at a plot to
  read the values of that time in all of them, or drag across it to zoom in.
- **Database:** Browse the database tables. Long values are cut short; select
  a row to see them in full.
- **Basic data:** A preview of the experiment's basic data, if
  ``get_basic_data`` is implemented.
- **Export:** Export the data. See
  :doc:`/data/exporting_data` for the full export reference.
- **Recruiter > Lucid:** CINT survey status and metrics, for CINT
  experiments; see :doc:`/deploy/recruiters/cint`.

This single-experiment dashboard is different from the deployment
monitor described below, which shows *all* of your deployments at once.

.. _dashboard_networks:

Comparing networks
^^^^^^^^^^^^^^^^^^

The **Networks** page has two views, which you choose at the top right.
**Tiles** shows how nodes, trials and participants are connected.
**Iterations** is a table with a row for each network and a column for each
iteration, to compare networks and iterations:

- A bar next to each network shows how far it has come, so networks that grow
  slowly have short bars. Without iterations, the bar counts finished trials.
- The heading of each kind of network says how many of them have reached each
  iteration.
- Next to each node is its definition. Values that are the same as in the
  iteration before are pale. Lists of numbers, such as those of Gibbs sampling,
  are drawn as bars; point at the node to read the numbers.
- Below each node are its trials, with the participants' IDs.

Above the plot, the page lists unusual networks. Click a flag to see only
these networks, and click a network for the reason. A network is flagged for:

- **Slow growth:** It is far behind the median of the networks of the same kind
  (trial maker, role, block and participant group): by a third of the median,
  and by 1.5 times its square root, because small numbers vary by chance. For
  example, a chain is flagged at iteration 1 if the median is 4. This needs at
  least four networks. Networks that are full are never flagged, and those of a
  single participant are compared once the participant is approved. Without
  iterations, finished trials are compared.
- **Failed nodes:** At least two of its nodes, and a fifth of them, failed.
- **Failed trials:** At least three of its trials, and a third of them, failed.
- **Abandoned trials:** A trial is still open, but its participant no longer
  takes part.

Failed nodes and trials do not count in networks of a single participant who
failed. A flag is a hint, not an error: a slow network can also be the result of
chance.

The deployment monitor
----------------------

.. note::

    The dashboard currently hides the deployment monitor's tab, because on
    servers set up with ``psynet deploy ssh`` it finds no deployments. The
    page is still at ``/dashboard/deployments`` on your experiment's
    dashboard.

PsyNet allows you to monitor not only the progress of your own experiments, but also the status of other experiments.

To share the status of an experiment across multiple deployments, all relevant experiments must use the same ``artifact_storage``.
Artifacts can be backed up data exports of an experiment or files describing the current status of the experiment.
You can choose between two storage backends:

- ``LocalArtifactStorage``: Stores artifacts on the local filesystem (default).
  This is useful for local development or when multiple experiments run on the same server.
- ``S3ArtifactStorage``: Stores artifacts in an Amazon S3 bucket. This is ideal for sharing experiment status across different servers
  or for using cloud-based infrastructure.

Your experiment is registered with the deployment monitor when you deploy it with a
``psynet deploy`` subcommand. As the note above says, deployments made with
``psynet deploy ssh`` don't currently appear in the monitor.

.. warning::

    Running ``psynet debug`` will **not** register your experiment with the deployment monitor.


User interface
--------------

The deployment monitor displays experiments in a table grouped by recruiter. For each recruiter, the table shows specific metrics
such as the median time to complete a task and the real wage per hour (e.g., in Prolific).

Below each recruiter group, a cost summary is shown for all associated experiments.

You can filter the table by experiment name, experimenter name, recruiter name, or experiment status. This helps quickly identify issues
like budget overruns by recruiter or experimenter.

The table includes the following columns:

- **Study**: Shows the experiment’s label and current status (indicated by a traffic light icon). Click the experiment name to view more details such as repository URL, deployed Git commit, clean or dirty working-tree state, title, and description.
- **Recruitment**: Displays the recruitment status (e.g., "Published", "Draft", "Completed"). Click to view recruitment details, including the number of participants recruited and completed, and recruiter costs.
- **Experimenter**: The name of the experimenter who created the experiment. We recommend setting this in your ``.dallingerconfig`` file, see :doc:`Slack integration </deploy/reference/setting_up_slack>`.
- **Runtime**: Indicates how long the experiment has been running (relevant for the provisioning cost) and the start time. Click for more details.
- **Cost**: Displays the experiment’s cost, based on actual recruiter expenses. If PsyNet's internal cost estimate differs from the true cost, a warning icon is shown. Click for more information.
- **Duration**: The median experiment duration based on completion times. If this differs from PsyNet's internal estimate (via ``psynet estimate``), the real duration is shown in red.
- **Server**: Indicates where the experiment is hosted (``local`` or ``ssh``). Clicking shows the server's latest resource usage (CPU, memory, disk, etc.). Warnings and failures are flagged if resource limits are exceeded. Slack notifications are triggered if :doc:`configured </deploy/reference/setting_up_slack>`.
- **Errors**: Displays the number of errors that occurred. Click to view error types and counts. Slack alerts are sent if :doc:`Slack integration </deploy/reference/setting_up_slack>` is enabled, with direct links to error details and stack traces.
- **Participants**: Shows the number of completed participants. A checkmark means recruitment has ended. A warning appears if the completion counts differ between PsyNet and the recruiter. Click for details.
- **Actions**: Provides quick-access icons for managing the experiment (see below).

Actions
~~~~~~~

- **Comment**  Add a comment to the experiment. This is useful for logging deployment issues or observations during deployment.

If the experiment is **running**, you can:

- **Access the dashboard**: Click the icon to open the experiment dashboard in a new browser tab.
- **Access the data endpoint**: Click the icon to view the experiment’s :doc:`basic data endpoint </data/basic_data>` in a new tab.

If the experiment is **not running**, you can:

- **Archive the experiment**: Click to move the experiment to the archive. This is recommended for test runs or experiments that collected no data. Archived experiments can be accessed and restored via the "Show Archived Experiments" button in the top left corner.
- **Refresh recruiter metrics**: If participants are compensated after the experiment has ended (e.g., due to time estimation errors), recruiter metrics may become outdated. Use this action to refresh the metrics and update the experiment's total cost accordingly.

External availability checks
----------------------------

Every PsyNet experiment exposes an unauthenticated ``GET /health`` endpoint for
external availability monitors. It returns ``200`` when the web process can
reach PostgreSQL and Redis:

.. code-block:: json

    {
      "status": "ok",
      "title": "Melody Origin Classification",
      "label": "melody-origin",
      "experimenter_name": "David Whyatt",
      "recruitment_status": "recruiting",
      "requests_last_hour": 17
    }

``requests_last_hour`` counts participant-facing page requests already stored
by PsyNet, not status-page probes of ``/health``. If PostgreSQL or Redis is
unavailable, the endpoint returns ``503`` with ``{"status": "unavailable"}``
and no extra fields. Docker-ssh hibernation treats ``/health`` as idle: a
sleeping app stays asleep, and probes do not reset the idle timer.

The response never includes participant counts, costs, errors, dashboard URLs,
or exception details. Metadata collection is best-effort: a failure there still
leaves ``{"status": "ok"}`` if the required services are reachable.
