"""The dashboard's Resources page: how busy the server is.

Every minute, the experiment's clock process stores an ``ExperimentStatus`` row.
This module turns these rows into series for
``resources/scripts/dashboard_resources.js``, which draws one plot for each
measure. The page asks for newer rows (``?since=<milliseconds>``) once a minute,
so that it can stay open while an experiment runs.
"""

import datetime

import psutil
from flask import jsonify, render_template, request

from ..utils import get_config

WINDOW = datetime.timedelta(hours=48)

# The columns of ExperimentStatus to plot. ``disk_usage_pct`` holds the *free*
# share of the disk, despite its name.
SERIES = {
    "cpu": "cpu_usage_pct",
    "memory": "ram_usage_pct",
    "disk": "disk_usage_pct",
    "participants": "n_working_participants",
    "requests": "requests_per_minute",
    "response_time": "median_response_time",
}


def report_resource_use():
    since = request.args.get("since", type=int)
    if since is not None:
        return jsonify(summarize_resource_use(since))
    return render_template(
        "dashboard_resources.html",
        title="Resources",
        data=summarize_resource_use(),
        limits=resource_limits(),
        specs=server_specs(),
    )


def summarize_resource_use(since=None):
    """Return the recorded values of the last 48 hours, oldest first.

    ``since`` (milliseconds since 1970) leaves out the rows up to that time.
    The result has a list for each measure, and the list ``time``.
    """
    from psynet.experiment import ExperimentStatus, db

    start = datetime.datetime.now() - WINDOW
    if since is not None:
        # Times are rounded down to milliseconds, so skip the rest of that one.
        newer = datetime.datetime.fromtimestamp((since + 1) / 1000)
        start = max(start, newer)

    columns = [getattr(ExperimentStatus, column) for column in SERIES.values()]
    rows = (
        db.session.query(ExperimentStatus.creation_time, *columns)
        .filter(ExperimentStatus.creation_time >= start)
        .order_by(ExperimentStatus.creation_time)
        .all()
    )
    data = {"time": [int(row[0].timestamp() * 1000) for row in rows]}
    for i, name in enumerate(SERIES, start=1):
        data[name] = [None if row[i] is None else round(row[i], 3) for row in rows]
    # Without page loads, the recorded loading time is 0.
    data["response_time"] = [
        time if n_requests else None
        for time, n_requests in zip(data["response_time"], data["requests"])
    ]
    return data


def resource_limits():
    """Return when PsyNet warns about each resource, as percentages.

    These are the limits of the notifications, see
    ``Experiment.get_hardware_status``.
    """
    config = get_config()
    usage = {
        "warning": config.get("resource_warning_pct") * 100,
        "danger": config.get("resource_danger_pct") * 100,
    }
    disk = psutil.disk_usage("/")
    gb = 100 * 1024**3 / (disk.used + disk.free)
    return {
        "cpu": usage,
        "memory": usage,
        "disk": {
            "warning": config.get("minimal_disk_space_warning_gb") * gb,
            "danger": config.get("minimal_disk_space_danger_gb") * gb,
        },
    }


def server_specs():
    """Return the size of the server, as the experiment recorded it."""
    from psynet.experiment import ExperimentStatus

    status = ExperimentStatus.query.order_by(ExperimentStatus.id.desc()).first()
    info = (status.extra_info or {}) if status else {}
    return {
        "cpu": info.get("cpu_specs"),
        "memory": info.get("ram_specs"),
        "disk": info.get("disk_specs"),
    }
