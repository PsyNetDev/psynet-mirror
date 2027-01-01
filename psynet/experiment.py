import configparser
import hmac
import inspect
import json
import logging
import os
import re
import shutil
import signal
import sys
import tempfile
import threading
import time
import traceback
import uuid
import zipfile
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from functools import cache, lru_cache, partial
from importlib import resources
from os.path import abspath, dirname, exists
from os.path import join as join_path
from pathlib import Path
from platform import python_version
from smtplib import SMTPAuthenticationError
from statistics import median
from typing import Any, List, Optional, Type, Union
from urllib.parse import urlencode, urlsplit

import dallinger.config
import dallinger.experiment
import dallinger.models
import flask
import psutil
import sqlalchemy.orm.exc
from dallinger import db
from dallinger.config import get_config as dallinger_get_config
from dallinger.config import is_valid_json
from dallinger.experiment import experiment_route, scheduled_task
from dallinger.experiment_server.dashboard import (
    DashboardTab,
    dashboard,
    dashboard_tab,
    find_log_line_number,
)
from dallinger.experiment_server.utils import nocache, success_response
from dallinger.notifications import admin_notifier
from dallinger.recruiters import (
    BotRecruiter,
    MockRecruiter,
    MultiRecruiter,
    ProlificRecruiter,
    Recruiter,
    RecruitmentStatus,
)
from dallinger.utils import classproperty
from dallinger.utils import get_base_url as dallinger_get_base_url
from dallinger.version import __version__ as dallinger_version
from flask import (
    current_app,
    flash,
    has_request_context,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask import g as flask_app_globals
from flask_login import login_required
from jinja2.utils import htmlsafe_json_dumps
from markupsafe import escape
from sqlalchemy import Column, Float, Integer, String, func, select, text
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.orm import lazyload, load_only
from sqlalchemy.orm.exc import DetachedInstanceError

from psynet import __version__
from psynet.artifact import LocalArtifactStorage
from psynet.utils import (
    format_bytes,
    get_config,
    get_descendent_class_by_name,
    get_experiment_url,
)

from . import deployment_info
from . import exit as exit_domain
from .asset import Asset, AssetRegistry, LocalStorage, S3Storage
from .async_job import AsyncJob
from .bot import Bot, BotDriver, BotResponse
from .capacity import (
    count_active_participants,
    is_valid_participant_limit,
    recruiter_supports_participant_limits,
    refuse_new_participant_if_full,
    usable_participant_limit,
)
from .command_line import DEFAULT_DEVELOP_PARENT, export_launch_data
from .data import (
    SQLBase,
    SQLMixin,
    ingest_zip,
    mark_database_as_copy,
    register_table,
)
from .db import (
    _call_after_commit,
    _check_external_call_allowed,
    _commit_external_call_state,
    _in_read_only_render,
    _set_transaction_lock_timeout,
    blocking_psycopg,
    forbid_commits,
    is_transient_transaction_error,
    read_only_transaction,
    transaction,
    with_transaction,
)
from .end import RejectedConsentLogic, SuccessfulEndLogic, UnsuccessfulEndLogic
from .error import ErrorRecord
from .field import ImmutableVarStore, PythonDict
from .graphics import PsyNetLogo
from .notifier import Notifier
from .page import InfoPage, WaitPage
from .participant import (
    BONUS_PAY_IN_PROGRESS,
    BONUS_STATUS_CAPPED,
    BONUS_STATUS_DISMISSED,
    BONUS_STATUS_SUCCESS,
    BONUS_STATUS_UNCONFIRMED,
    NO_BONUS_ATTEMPT_RESULT,
    Participant,
    _load_participant_for_update,
    _lock_and_load_participant,
    _unique_ids_allowed_to_fail,
    bonus_is_settled,
    bonus_needs_review,
    bonus_transfer_already_claimed,
    record_bonus_attempt_detail,
    record_platform_base_unpaid,
    review_bonus_pay_in_progress,
)
from .pseudonym import PseudonymScheme
from .recruiters import (  # noqa: F401
    BaseLucidRecruiter,
    CapRecruiter,  # noqa: F401  # Backward compatibility alias
    DevLucidRecruiter,
    LabRecruiter,
    LucidIdentifierMismatch,
    LucidRecruiter,
    PsyNetProlificRecruiterMixin,
    StagingCapRecruiter,  # noqa: F401  # Backward compatibility alias
    StagingLabRecruiter,
    configured_recruiter_class,
    named_recruiter_class,
)
from .redis import redis_vars
from .renames import bridge_renamed_members, renamed_arguments, renamed_classes
from .serialize import serialize, unserialize
from .server_logs import recorded_dozzle_url
from .static_resources import (
    apply_versioned_static_cache_headers,
    get_static_package_extra_files,
)
from .timeline import (
    WEBSOCKET_CHANNEL,
    DatabaseCheck,
    FailedValidation,
    ModuleState,
    Page,
    ParticipantFailRoutine,
    PreDeployRoutine,
    RecruitmentCriterion,
    Response,
    ResponseNotReady,
    Timeline,
    WebSocketElt,
    _ending_released_pass,
    _is_timeline_hold,
    _timeline_step_name,
    _trial_owning_page,
    make_page_uuid,
)
from .translation.check import check_translations
from .translation.translate import create_pot
from .translation.utils import compile_mo, load_po
from .trial.main import BaseChain, Trial, TrialMaker
from .trial.record import (  # noqa -- this is to make sure the SQLAlchemy class is registered
    Recording,
)
from .utils import (
    NoArgumentProvided,
    as_plain_text,
    call_function,
    call_function_with_context,
    disable_logger,
    ensure_experiment_directory_name_does_not_conflict,
    get_arg_from_dict,
    get_authenticated_session,
    get_logger,
    get_translator,
    keep_alive_session,
    loading_experiment_classes,
    log_time_taken,
    render_template_with_translations,
    safe,
    serialise,
    suppress_stdout,
    working_directory,
)

logger = get_logger()

try:
    from dallinger.dev_logging import hide_requests
except ImportError:  # Dallinger releases before the development console.
    pass
else:
    # Assets, the browser's log messages and polling would bury the pages
    # participants take in the development server's console.
    hide_requests(
        "/asset/",
        "/log/",
        "/timeline/arrival_notice",
        "/timeline/group_prompt",
        "/timeline/waiting_status",
        "/live_game/players",
        "/timeline/progress_and_reward",
        "/dashboard/module/progress_info",
        "/dashboard/module/tooltip",
        "/participant_status/",
        "/get_participant_info_for_debug_mode",
        "/request_statistics",
        "/async_job_cpu_time",
    )

# Requests at least this slow log their phase timings at INFO; faster ones at DEBUG.
_SLOW_REQUEST_MS = 1000


def _request_timing_log_level(total_ms):
    """Return the log level for a request timing line that took ``total_ms``."""
    return logging.INFO if total_ms >= _SLOW_REQUEST_MS else logging.DEBUG


database_template_path = ".deploy/database_template.zip"


DEFAULT_LOCALE = "en"
INITIAL_RECRUITMENT_SIZE = 1

BROWSER_CAPABILITY_TOKENS = frozenset(
    {
        "microphone",
        "camera",
        "screen_capture",
        "video_recording",
        "audio_playback",
    }
)

PERMISSION_CAPABILITY_TOKENS = frozenset({"microphone", "camera"})


def validate_browser_capabilities(capabilities):
    """Return ``capabilities`` as a frozenset, raising ValueError for invalid tokens."""
    if capabilities is None:
        raise ValueError(
            "browser_capabilities must be a set of tokens, not None. "
            "Use an empty set if the experiment has no requirements."
        )
    if isinstance(capabilities, str):
        raise ValueError(
            "browser_capabilities must be a set of tokens, not a string. "
            f"Did you mean: {{{capabilities!r}}}"
        )
    capabilities = frozenset(capabilities)
    unknown = capabilities - BROWSER_CAPABILITY_TOKENS
    if unknown:
        raise ValueError(
            f"Unknown browser_capabilities token(s): {sorted(unknown)}. "
            f"Valid tokens: {sorted(BROWSER_CAPABILITY_TOKENS)}"
        )
    return capabilities


@dataclass
class ResponseResult:
    """Carry response state from the write phase to HTTP rendering."""

    payload: dict
    page: Optional[Any] = None
    flask_response: Optional[Any] = None
    skip_write: bool = False
    recording_response_id: Optional[int] = None


@dataclass
class _BarrierFinalizeWalk:
    """Cursor for one last-arrival stacked-barrier finalize.

    ``processed`` is every instance already evaluated. ``rechecked`` is the
    unfilled visits last-arrival may peek a second time. ``wait_this`` is
    whether this pass should wait for the extra-connection claim.
    ``allow_unfilled_recheck`` is the first-pass ``would_release`` gate;
    waiter recovery must not wait on a second pass.
    """

    processed: set
    rechecked: set
    wait_this: bool
    allow_unfilled_recheck: bool


def error_response(*args, **kwargs):
    from dallinger.experiment_server.utils import (
        error_response as dallinger_error_response,
    )

    with disable_logger():
        return dallinger_error_response(*args, **kwargs)


def _recording_receipts(payload):
    """Return the upload receipts an approved recording submission must deliver."""
    return {
        key: payload[key]
        for key in ("recording_uploads", "recording_upload_server_time")
        if key in payload
    }


_FORWARDING_HEADERS = ("X-Forwarded-For", "Forwarded", "X-Real-IP", "CF-Connecting-IP")


def _is_direct_local_request():
    """Return whether the request comes from this machine rather than through a proxy.

    Tunnels such as cloudflared also connect from a loopback address, but
    they add forwarding headers.
    """
    return request.remote_addr in ("127.0.0.1", "::1") and not any(
        header in request.headers for header in _FORWARDING_HEADERS
    )


def _request_carries_unique_id(participant):
    """Return whether the request's ``unique_id`` parameter is ``participant``'s, warning if not."""
    supplied = request.values.get("unique_id", "")
    if hmac.compare_digest(supplied.encode(), participant.unique_id.encode()):
        return True
    logger.warning(
        "Refused %s for participant_id=%s: its unique_id is missing or "
        "belongs to another participant.",
        request.path,
        participant.id,
    )
    return False


def is_experiment_launched():
    """
    Return ``True`` once :meth:`Experiment.on_launch` has finished.

    Useful as a guard in scheduled tasks that should not run before launch.
    """
    return redis_vars.get("launch_finished", default=False)


_PARTICIPANT_ACTIVITY_REDIS_KEY = "psynet:last_participant_activity"
_BARRIER_WORK_REDIS_KEY = "psynet:clock_feature:barriers"
_FAST_FINALIZE_REDIS_KEY = "psynet:fast_finalize"
_PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS = 10.0
_CLOCK_HINT_WRITE_TIMEOUT_SECONDS = 0.1
_CLOCK_IDLE_THRESHOLD_SECONDS = 300.0
_CLOCK_IDLE_POLL_INTERVAL_SECONDS = 30.0
_CLOCK_FEATURE_PROBE_INTERVAL_SECONDS = 2.0
_CLOCK_FEATURE_IDLE_PROBE_INTERVAL_SECONDS = 60.0
_CLOCK_LIVE_GAME_CHECK_INTERVAL_SECONDS = 10.0
_FINALIZE_BACKSTOP_INTERVAL_SECONDS = 5.0
_BARRIER_ACTIVATION_TTL_SECONDS = 30
_FAST_FINALIZE_WINDOW_SECONDS = 30
_REDIS_READ_ERROR = object()
_PARTICIPANT_ACTIVITY_EXACT_PATHS = frozenset(
    {
        "/ad",
        "/consent",
        "/start",
        "/timeline",
        "/response",
        "/error-page",
        "/terminate_participant",
    }
)
_PARTICIPANT_ACTIVITY_PATH_PREFIXES = (
    "/timeline/",
    "/media-upload/",
    "/asset/",
    "/live_game/",
    "/api/",
    "/prepare_early_exit_plan/",
    "/execute_early_exit_plan/",
    "/participant_status/",
    "/log/",
)
# Per-process monotonic times of throttled clock actions, keyed by action.
_clock_last = {}
_clock_feature_enabled = set()
_barriers_had_pending_work = False
_running_live_games = False


def _clock_redis_get(key, label):
    """Read a UTF-8 Redis string, returning ``None`` if absent or ``_REDIS_READ_ERROR`` on failure."""
    try:
        raw = db.redis_conn.get(key)
        return raw.decode("utf-8") if isinstance(raw, bytes) else raw
    except Exception:
        logger.warning("Could not read %s from Redis.", label, exc_info=True)
        return _REDIS_READ_ERROR


def _clock_redis_set(key, value, label, **kwargs):
    """Write a best-effort clock hint without waiting on the shared Redis pool."""
    try:
        _clock_hint_client(db.redis_conn).set(key, value, **kwargs)
    except Exception:
        logger.warning("Could not write %s in Redis.", label, exc_info=True)


def _seconds_since(action):
    """Return seconds since *action* was last recorded in this process."""
    return time.monotonic() - _clock_last.get(action, float("-inf"))


def _clock_throttle(action, interval, force=False):
    """Return True and record *action* unless it was recorded in the last *interval* seconds.

    Recording happens before the caller's I/O, so concurrent callers coalesce
    and a Redis outage stays rate-limited.
    """
    if not force and _seconds_since(action) < interval:
        return False
    _clock_last[action] = time.monotonic()
    return True


def _is_participant_activity_path(path):
    """Return True if *path* represents participant traffic rather than health/admin checks."""
    return bool(path) and (
        path in _PARTICIPANT_ACTIVITY_EXACT_PATHS
        or path.startswith(_PARTICIPANT_ACTIVITY_PATH_PREFIXES)
    )


@lru_cache(maxsize=1)
def _clock_hint_client(shared_client):
    """Keep optional writes from requests and callbacks off Dallinger's waiting pool."""
    from redis import ConnectionPool, Redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    shared_pool = shared_client.connection_pool
    options = {
        **shared_pool.connection_kwargs,
        "socket_connect_timeout": _CLOCK_HINT_WRITE_TIMEOUT_SECONDS,
        "socket_timeout": _CLOCK_HINT_WRITE_TIMEOUT_SECONDS,
        "retry": Retry(NoBackoff(), 0),
    }
    return Redis.from_pool(
        ConnectionPool(
            connection_class=shared_pool.connection_class, max_connections=4, **options
        )
    )


def _record_participant_activity(force=False):
    """Record a throttled last-activity wall-clock timestamp in Redis."""
    if not _clock_throttle(
        "activity", _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS, force
    ):
        return
    _clock_redis_set(
        _PARTICIPANT_ACTIVITY_REDIS_KEY,
        str(time.time()),
        "participant activity timestamp",
    )


def _has_running_live_games():
    """Return True if any LiveGame or listed RealtimeGame session is currently running.

    Live-game frames bypass ``Experiment.handle_websocket_message``. Check the
    same Redis set the runner reads: a stale PostgreSQL row may still say
    ``running`` after the runner has no session to play.
    """
    global _running_live_games
    from .live_game import live_game_classes

    if not (getattr(get_experiment(), "realtime_games", None) or live_game_classes()):
        return False
    if _clock_throttle("live_games", _CLOCK_LIVE_GAME_CHECK_INTERVAL_SECONDS):
        from dallinger.realtime.store import running_sessions

        try:
            _running_live_games = bool(running_sessions())
        except Exception:
            _running_live_games = True
            logger.warning(
                "Could not read running game sessions from Redis.", exc_info=True
            )
    return _running_live_games


def _is_clock_idle():
    """Return True when the experiment has had no participant traffic past the idle threshold."""
    label = "participant activity timestamp"
    raw = _clock_redis_get(_PARTICIPANT_ACTIVITY_REDIS_KEY, label)
    if raw is _REDIS_READ_ERROR:
        return False
    if raw is None:
        # In-place --update skips on_launch(); seed NX so the app backs off after the threshold.
        _clock_redis_set(
            _PARTICIPANT_ACTIVITY_REDIS_KEY, str(time.time()), label, nx=True
        )
        return False
    try:
        last_activity = float(raw)
    except ValueError:
        logger.warning("Invalid participant activity timestamp in Redis: %r", raw)
        return False
    if (time.time() - last_activity) < _CLOCK_IDLE_THRESHOLD_SECONDS:
        return False
    return not _has_running_live_games()


def _should_run_clock_poller(name, interval=0.0):
    """Return whether poller *name* is due: every *interval* seconds, or every 30 s when idle."""
    elapsed = _seconds_since(name)
    if elapsed < interval or (
        elapsed < _CLOCK_IDLE_POLL_INTERVAL_SECONDS and _is_clock_idle()
    ):
        return False
    _clock_last[name] = time.monotonic()
    return True


def _open_fast_finalize_window():
    """Run the finalize backstop every tick for a while, after a finalize re-check gave up."""
    _clock_redis_set(
        _FAST_FINALIZE_REDIS_KEY,
        "1",
        "fast finalize window",
        ex=_FAST_FINALIZE_WINDOW_SECONDS,
    )


def _signal_clock_barrier_arrival():
    """Let the clock discover the first committed arrival without waiting for a probe."""
    if _clock_throttle("barrier_arrival", _PARTICIPANT_ACTIVITY_WRITE_INTERVAL_SECONDS):
        # Only the clock needs to remember activation once it has seen the hint.
        _clock_redis_set(
            _BARRIER_WORK_REDIS_KEY,
            "1",
            "clock barrier activation",
            ex=_BARRIER_ACTIVATION_TTL_SECONDS,
        )


def _has_used_clock_feature(feature_name, static_present, db_probe):
    """Return True if *feature_name* is declared in the timeline or has been used at runtime.

    Runtime use (for example a grouper inside a ``for_loop``) is found by
    *db_probe*, run at most every 2 s (60 s while idle). Once found, the
    feature stays enabled for the life of the clock process.
    """
    if static_present or feature_name in _clock_feature_enabled:
        return True
    interval = (
        _CLOCK_FEATURE_IDLE_PROBE_INTERVAL_SECONDS
        if _is_clock_idle()
        else _CLOCK_FEATURE_PROBE_INTERVAL_SECONDS
    )
    if not _clock_throttle(f"probe:{feature_name}", interval) or not db_probe():
        return False
    _clock_feature_enabled.add(feature_name)
    return True


def _has_active_barrier_work():
    """Return True if any working barrier waiter or active sync group exists."""
    from .sync import ParticipantLinkBarrier

    with transaction(commit=False):
        has_waiter = (
            db.session.query(ParticipantLinkBarrier.id)
            .join(Participant, Participant.id == ParticipantLinkBarrier.participant_id)
            .filter(
                ~ParticipantLinkBarrier.released,
                ~Participant.failed,
                Participant.status == "working",
            )
            .first()
            is not None
        )
        return has_waiter or _has_active_sync_groups()


def _has_active_sync_groups():
    """Return True if any active SyncGroup exists."""
    from .sync import SyncGroup

    with transaction(commit=False):
        return db.session.query(SyncGroup.id).filter_by(active=True).first() is not None


def _has_active_recording_uploads():
    """Return True if any in-flight Recording upload or receipt file exists."""
    from .media_upload import _upload_directory

    directory = _upload_directory()
    if directory.exists() and any(directory.glob("psynet-upload-*")):
        return True
    with transaction(commit=False):
        return (
            db.session.query(Recording.id)
            .filter(
                Recording.upload_status.in_(
                    ("pending", "received", "queued", "processing")
                )
            )
            .first()
            is not None
        )


def _reset_clock_poller_state():
    """Clear in-process clock poller and activity-throttle state (used in tests)."""
    global _barriers_had_pending_work, _running_live_games
    _barriers_had_pending_work = _running_live_games = False
    _clock_last.clear()
    _clock_feature_enabled.clear()


def _should_poll_grow_chains(exp):
    """Return True if *exp* needs periodic chain growth polling."""
    return (
        not isinstance(exp, Experiment)
        or type(exp).grow_chains is not Experiment.grow_chains
        or exp.timeline.has_growable_trial_makers
    )


def _should_poll_barriers(exp):
    """Return True if *exp* defines or has created any barriers or dissolving groups."""
    if not isinstance(exp, Experiment) or exp.timeline.has_barriers:
        return True
    if "barriers" not in _clock_feature_enabled and (
        _clock_redis_get(_BARRIER_WORK_REDIS_KEY, "clock barrier activation") == "1"
    ):
        _clock_feature_enabled.add("barriers")
    return _has_used_clock_feature("barriers", False, _has_active_barrier_work)


def _should_poll_sync_groups(exp):
    """Return True if *exp* needs periodic sync-group maintenance polling."""
    if (
        not isinstance(exp, Experiment)
        or type(exp).check_sync_groups is not Experiment.check_sync_groups
    ):
        return True
    return _has_used_clock_feature(
        "sync_groups", exp.timeline.has_sync_groups, _has_active_sync_groups
    )


def _should_poll_recording_uploads():
    """Return True if any recording upload has been created or is pending."""
    return _has_used_clock_feature("recordings", False, _has_active_recording_uploads)


def json_serial(obj):
    """JSON serializer for objects not serializable by default json code"""
    if isinstance(obj, datetime):
        serial = obj.isoformat()
        return serial
    raise TypeError("Type not serializable")


def _reject_overridden_fail_participant(cls):
    """Reject PsyNet Experiment subclasses that replace fail_participant."""
    if cls.__name__ == "Experiment" and cls.__module__ == "psynet.experiment":
        return

    psy_experiment = None
    for base in cls.__mro__:
        if (
            base.__name__ == "Experiment"
            and getattr(base, "__module__", "") == "psynet.experiment"
        ):
            psy_experiment = base
            break
    if (
        psy_experiment is not None
        and cls.fail_participant is not psy_experiment.fail_participant
    ):
        raise RuntimeError(
            "Do not override Experiment.fail_participant. "
            "That Dallinger hook is not part of PsyNet's failure contract "
            "and used to fail owned nodes. Call Participant.fail() "
            "or register a ParticipantFailRoutine instead."
        )


class _RealtimeGames:
    """The experiment's ``realtime_games``: the games it lists, then every
    :class:`~psynet.live_game.LiveGame` with a ``name``. Worked out
    each time it's read, so a game can be defined anywhere in
    ``experiment.py``, before or after the experiment class."""

    def __get__(self, instance, owner):
        from .live_game import live_game_classes

        listed = owner._listed_realtime_games
        return list(dict.fromkeys([*listed, *live_game_classes()]))


class ExperimentMeta(type):
    def __init__(cls, name, bases, dct):
        cls.assets = AssetRegistry(storage=cls.asset_storage)

        # This allows users to perform in-place alterations to ``css`` and ``css_links`` without
        # inadvertently altering the base class.
        cls.css = cls.css.copy()
        cls.css_links = cls.css_links.copy()

        listed = dct.get("realtime_games", getattr(cls, "_listed_realtime_games", []))
        cls._listed_realtime_games = list(listed)
        cls.realtime_games = _RealtimeGames()

        if hasattr(cls, "test_create_bots"):
            raise RuntimeError(
                "Experiment.test_create_bots has been removed, please do not override it. Instead you should put "
                "any custom bot initialization code inside test_run_bot (before calling super().test_run_bot())."
            )

        if hasattr(cls, "test_run_bots"):
            raise RuntimeError(
                "Experiment.test_run_bots has been renamed to Experiment.test_serial_run_bots. "
                "Please note that this test route is only used if the tests are run in serial mode."
            )

        # Check if __init__signature matches the problematic pattern: def __init__(self, session)
        sig = inspect.signature(cls.__init__)
        params = list(sig.parameters.keys())
        if "session" in params:
            raise RuntimeError(
                """
Your experiment class uses an outdated __init__ signature.
Please update the __init__ signature in your experiment class (see experiment.py)
to something like the following:

def __init__(self, **kwargs):
    # ...
    super().__init__(**kwargs)

Note: in many cases you don't need a custom __init__ method here at all.
For example, if your __init__ method just looks like the following, you can delete it entirely:

def __init__(self, session=None):
    super().__init__(session)
    self.initial_recruitment_size = 1
            """
            )

        _reject_overridden_fail_participant(cls)

        capabilities = validate_browser_capabilities(cls.browser_capabilities)
        # Assigning inherited values here would hide capabilities that a later
        # base class contributes to subclasses with multiple inheritance.
        if "browser_capabilities" in dct:
            cls.browser_capabilities = capabilities
        _process_browser_capability_check(cls)


def _browser_check_spec(cls):
    """Return what determines the browser check that ``cls`` would insert."""
    return (
        validate_browser_capabilities(cls.browser_capabilities),
        getattr(
            cls.get_browser_capability_check,
            "__func__",
            cls.get_browser_capability_check,
        ),
    )


def _process_browser_capability_check(cls):
    """Give ``cls.timeline`` its browser check, once per Timeline object.

    The first class to see a Timeline claims it and inserts its check, whether
    the timeline was defined on the class, a mixin or a base class. Any later
    class using the same Timeline must have the same effective
    ``browser_capabilities`` and ``get_browser_capability_check``. The
    placeholder timeline is never claimed, so that base classes can declare
    capabilities for subclasses that define ``timeline``.
    """
    timeline = cls.timeline
    if not isinstance(timeline, Timeline) or timeline is _PLACEHOLDER_TIMELINE:
        return

    owner = timeline.experiment_class
    if owner is None:
        _insert_browser_capability_check(cls)
        timeline.experiment_class = cls
    elif _browser_check_spec(cls) != _browser_check_spec(owner):
        if issubclass(cls, owner):
            raise ValueError(
                f"{cls.__name__} inherits its timeline from {owner.__name__} but "
                "has different browser_capabilities or "
                "get_browser_capability_check, and the browser check is already "
                f"inserted. Define timeline on {cls.__name__} as well."
            )
        raise ValueError(
            f"{cls.__name__} uses the same Timeline object as {owner.__name__} "
            "but has a different browser check. Give each experiment class its "
            "own Timeline."
        )


def _insert_browser_capability_check(cls):
    """Insert ``cls.get_browser_capability_check()`` at the start of ``cls.timeline``."""
    check = cls.get_browser_capability_check()
    if check is None and not cls.browser_capabilities:
        return

    from .prescreen import BrowserCapabilityCheck

    has_manual_check = any(
        isinstance(m, BrowserCapabilityCheck) for m in cls.timeline.module_list
    )
    if check is None:
        if not has_manual_check:
            logger.warning(
                f"{cls.__name__} declares browser_capabilities, but "
                "get_browser_capability_check returns None and the timeline "
                "contains no BrowserCapabilityCheck, so participants are not "
                "screened for them."
            )
        return
    if has_manual_check:
        raise ValueError(
            f"{cls.__name__}'s timeline already contains a BrowserCapabilityCheck. "
            "PsyNet inserts the module returned by get_browser_capability_check "
            "(by default, a BrowserCapabilityCheck whenever browser_capabilities "
            "is set) at the start of the timeline, so please remove "
            "BrowserCapabilityCheck from your timeline. To customize the check, override "
            "Experiment.get_browser_capability_check; to place it yourself, make "
            "that method return None."
        )
    cls.timeline.insert_at_start(check)


@register_table
class Request(SQLBase, SQLMixin):
    __tablename__ = "request"

    # These fields are removed from the database table as they are not needed.
    failed = None
    failed_reason = None
    time_of_death = None
    vars = None

    id = Column(Integer, primary_key=True)
    # Not a foreign key: the value comes from the request's query string,
    # which may name no participant.
    unique_id = Column(String)
    duration = Column(Float)
    method = Column(String)
    endpoint = Column(String)
    params = Column(PythonDict, default={})
    status_code = Column(Integer)

    def to_dict(self):
        return {
            "id": self.id,
            "duration": self.duration,
            "time": self.creation_time,
            "unique_id": self.unique_id,
            "method": self.method,
            "endpoint": self.endpoint,
            "params": self.params,
        }


def _redacted_asset_request_path(path: str) -> str:
    """Replace ``/asset/<token>...`` with a redacted endpoint for request logs."""
    parts = path.split("/")
    # ['', 'asset', '<token>', ...]
    if len(parts) >= 3 and parts[1] == "asset" and parts[2]:
        parts[2] = "<access_token>"
        return "/".join(parts)
    return path


def _send_file_then_delete_dir(
    path: str, cleanup_dir: str, mimetype: str, download_name: Optional[str] = None
):
    """Return a Flask download response and delete ``cleanup_dir`` after it is sent.

    The file is sent as an attachment, so browsers save it rather than display
    it. Cleanup is registered on the response with ``call_on_close`` so the
    file remains on disk until Flask finishes streaming it.

    Parameters
    ----------
    path : str
        File to send.
    cleanup_dir : str
        Directory to delete once the response is closed.
    mimetype : str
        Content type of the file.
    download_name : str, optional
        File name the browser saves; defaults to the base name of ``path``.
    """
    response = send_file(
        path, mimetype=mimetype, as_attachment=True, download_name=download_name
    )
    response.call_on_close(lambda: shutil.rmtree(cleanup_dir, ignore_errors=True))
    return response


def _trials_as_network_monitor_infos(trial_rows: list) -> list:
    """Adapt trial JSON rows for Dallinger's network monitor ``infos`` slot.

    The monitor draws dashed trial nodes and edges using ``origin_id`` (Info's
    node foreign key). PsyNet trials use ``node_id`` instead, so we alias it.
    """
    infos = []
    for row in trial_rows:
        info = dict(row)
        info["origin_id"] = info.get("node_id")
        infos.append(info)
    return infos


@register_table
class ExperimentStatus(SQLBase, SQLMixin):
    __tablename__ = "experiment_status"

    id = Column(Integer, primary_key=True)
    cpu_usage_pct = Column(Float)
    ram_usage_pct = Column(Float)
    disk_usage_pct = Column(Float)
    median_response_time = Column(Float)
    requests_per_minute = Column(Integer)
    n_working_participants = Column(Integer)
    extra_info = Column(PythonDict, default={})

    def __init__(self, **kwargs):
        named_arguments = {
            key: value for key, value in kwargs.items() if key in self.sql_columns
        }
        super().__init__(**named_arguments)
        self.extra_info = {
            key: value for key, value in kwargs.items() if key not in self.sql_columns
        }

    def to_dict(self):
        return {
            "id": self.id,
            "timestamp": self.creation_time,
            "cpu_usage_pct": self.cpu_usage_pct,
            "ram_usage_pct": self.ram_usage_pct,
            "disk_usage_pct": self.disk_usage_pct,
            "median_response_time": self.median_response_time,
            "requests_per_minute": self.requests_per_minute,
            "n_working_participants": self.n_working_participants,
            "extra_info": self.extra_info,
        }


def _deployment_label_slug(label):
    """Turn an experiment label into the path-safe start of a deployment ID."""
    return re.sub(r"[\W_]+", "-", label.lower()).strip("-") or "experiment"


_UNSAFE_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _is_cross_site_request(req):
    """Return whether the browser says ``req`` was sent by another site.

    ``Sec-Fetch-Site`` is set by the browser and survives reverse proxies, so
    it is checked first. Older browsers fall back to ``Origin`` or ``Referer``,
    whose scheme and host are compared with the request's scheme and ``Host``
    header. A header that is present but empty counts as cross-site.
    Browsers send ``Origin`` with every cross-site POST, so requests with none
    of these headers come from scripts such as the PsyNet CLI and bots, which
    are allowed.
    """
    fetch_site = req.headers.get("Sec-Fetch-Site")
    if fetch_site is not None:
        return fetch_site not in ("same-origin", "none")
    source = req.headers.get("Origin")
    if source is None:
        source = req.headers.get("Referer")
    if source is None:
        return False
    source = urlsplit(source)
    return (source.scheme, source.netloc) != (req.scheme, req.host)


def _refuse_cross_site_dashboard_request():
    """Refuse state-changing dashboard requests sent from another site.

    This protects against cross-site request forgery (CSRF): another site
    cannot make a logged-in researcher's browser fail nodes, pay bonuses or
    archive deployments. It applies to dashboard routes and to every request
    authenticated as the dashboard user, including Dallinger's routes.
    """
    from flask_login import current_user

    if request.method not in _UNSAFE_HTTP_METHODS:
        return None
    if not _is_cross_site_request(request):
        return None
    if not (request.path.startswith("/dashboard") or current_user.is_authenticated):
        return None
    logger.warning(
        "Refused cross-site %s request to %s (Origin: %s).",
        request.method,
        request.path,
        request.headers.get("Origin"),
    )
    return error_response(
        error_text="Cross-site requests to the dashboard are not allowed.",
        status=403,
        simple=True,
    )


def _is_replacement_gunicorn_worker(worker):
    """Return whether gunicorn spawned this worker after the initial boot.

    The arbiter numbers workers by spawn order (``worker.age``), so the first
    ``cfg.workers`` spawns are the initial boot.
    """
    return worker.age > worker.cfg.workers


def _keep_json_key_order(state):
    """Stop Flask's JSON responses and Jinja's ``tojson`` from sorting keys.

    Sorting raises ``TypeError`` for a dictionary whose keys cannot be
    compared, such as ``{12: "rock", "round": 1}``, which stored dictionaries
    can now hold.
    """
    state.app.json.sort_keys = False
    state.app.jinja_env.policies["json.dumps_kwargs"] = {"sort_keys": False}


# Dallinger's server registers this blueprint on its Flask app for PsyNet's routes.
dallinger.experiment.Experiment.experiment_routes.record_once(_keep_json_key_order)


_PLACEHOLDER_TIMELINE = Timeline(InfoPage("Placeholder timeline", time_estimate=5))


_RENAMED_EXPERIMENT_MEMBERS = {
    "grow_networks": "grow_chains",
    "grow_network": "grow_chain",
    "call_async_post_grow_network": "call_async_post_grow",
}


class Experiment(dallinger.experiment.Experiment, metaclass=ExperimentMeta):
    """
    The main experiment class from which to inherit when building experiments.

    Several experiment options can be set through the experiment class.
    For example, the storage back-end can be selected by setting the ``asset_storage`` attribute:

    ::

        class Exp(psynet.experiment.Experiment):

    Config variables can be set here, amongst other places (see online documentation for details):

    ::

        class Exp(psynet.experiment.Experiment):
            config = {
                "min_reward_for_paid_early_exit": 0.15,
                "show_early_exit_button": True,
            }

    Custom CSS stylesheets can be included here, to style the appearance of the experiment:

    ::

        class Exp(psynet.experiment.Experiment):
            css_links = ["static/theme.css"]

    CSS can also be included directly as part of the experiment class via the ``css`` attribute,
    see ``custom_theme`` demo for details.

    There are a number of variables tied to an experiment all of which are documented below.
    They have been assigned reasonable default values which can be overridden when defining an experiment
    (see method ``_default_variables``). Also, they can be enriched with new variables in the following way:

    ::

        import psynet.experiment

        class Exp(psynet.experiment.Experiment):
            variables = {
                "new_variable": "some-value",  # Adding a new variable
            }

    These variables can then be changed in the course of experiment, just like (e.g.) participant variables.

    ::

        from psynet.timeline import CodeBlock

        CodeBlock(lambda experiment: experiment.var.set("custom-variable", 42))

    Default experiment variables accessible through `psynet.experiment.Experiment.var` are:

    max_participant_payment : `float`
        The maximum payment a participant is allowed to get, in the currency set by
        the ``currency`` configuration key. Default: `25.0`.

    soft_max_experiment_payment : `float`
        The recruiting process stops if ``amount_spent()`` (recorded
        ``base_payment`` + ``bonus`` for every participant, including those
        still in progress) exceeds this value. Default: `1000.0`.

    hard_max_experiment_payment : `float`
        Guarantees that in an experiment no more is spent than the value assigned.
        A bonus that would exceed this value is clipped to remaining room
        (or not paid if that remainder is below $0.01). ``planned_bonus``
        stays the decided amount, delivered ``bonus`` is what was sent, and
        ``bonus_status = capped``. Default: `1100.0`.

    big_base_payment : `bool`
        Set this to `True` if you REALLY want to set `base_payment` to a value > 20.

    max_concurrent_participants : `int` or `None`
        The maximum number of participants taking the study at once; newcomers
        over the limit wait on the start page until there is space (see
        :meth:`is_at_capacity`). Only supported with the ``generic`` and
        ``hotair`` recruiters. ``0`` admits nobody new. Default: `None` (no
        limit).

    There are also a few experiment variables that are set automatically and that should,
    in general, not be changed manually:

    psynet_version : `str`
        The version of the `psynet` package.

    dallinger_version : `str`
        The version of the `Dallinger` package.

    python_version : `str`
        The version of the `Python`.

    hard_max_experiment_payment_email_sent : `bool`
        Whether an email to the experimenter has already been sent indicating the `hard_max_experiment_payment`
        had been reached. Default: `False`. Once this is `True`, no more emails will be sent about
        this payment limit being reached.

    soft_max_experiment_payment_email_sent : `bool`
        Whether an email to the experimenter has already been sent indicating the `soft_max_experiment_payment`
        had been reached. Default: `False`. Once this is `True`, no more emails will be sent about
        this payment limit being reached.


    In addition to the config variables in Dallinger, PsyNet adds the following:

    wage_per_hour : `float`
        The payment in currency the participant gets per hour. Default: `9.0`.

    currency : `str`
        The currency in which the participant gets paid. Default: `$`.

    min_reward_for_paid_early_exit : `float`
        Minimum accumulated reward required before a paid recruiter permits
        paid Leave. Below this, the confirmation explains that leaving with payment
        is not yet allowed. Lucid termination is not gated by this value.
        Default: `0.20`.

    show_early_exit_button : `bool`
        If ``True``, participants may leave early for accumulated-reward
        compensation. The timeline footer then includes Leave (unless a page
        sets ``show_early_exit_button=False``). Leave opens an in-page confirmation,
        while the error page provides a fallback if the timeline cannot
        continue. The ad page does not provide an early-exit control, and neither
        do the end-of-experiment pages, where leaving could only reduce the
        participant's payment.
        Confirming fails the participant so Prolific uses the
        unsuccessful/partial-payment route; Lucid terminates the panel
        session. Default ``False``.
        ``Page(show_abort_button=...)`` and ``Page(show_termination_button=...)``
        are deprecated aliases for the per-page override; use
        ``show_early_exit_button`` instead.

    show_reward : `bool`
        If ``True``, then the participant's current estimated reward is displayed
        at the bottom of the page, and the end-of-experiment page reports it.
        If left unset, the recruiter decides: recruiters that pay through a
        platform show the reward, while generic and local recruitment does not.
        See :attr:`~psynet.experiment.Experiment.show_reward`.

    show_footer : `bool`
        If ``True`` (default), then a footer may be displayed at the bottom of the page.
        It holds reward information if `show_reward` resolves to `True`, a 'Comment'
        button if `leave_comments_on_every_page` is set, and Leave if
        `show_early_exit_button` is set or the recruiter requires one (Lucid). The footer is
        omitted when none of these apply, so that an empty bar does not take up space.

    show_progress_bar : `bool`
        If ``True`` (default), then a progress bar is displayed at the top of the page.

    check_participant_opened_devtools : ``bool``
        If ``True``, whenever a participant opens the developer tools in the web browser,
        this is logged as participant.var.opened_devtools = ``True``,
        and the participant is shown a warning alert message.
        Default: ``False``.
        Note: Chrome does not currently expose an official way of checking whether
        the participant opens the developer tools. People therefore have to rely
        on hacks to detect it. These hacks can often be broken by updates to Chrome.
        We've therefore disabled this check by default, to reduce the risk of
        false positives. Experimenters wishing to enable the check for an individual
        experiment are recommended to verify that the check works appropriately
        before relying on it. We'd be grateful for any contributions of updated
        developer tools checks.

    window_width : ``int``
        Determines the width in pixels of the window that opens when the
        participant starts the experiment. Only active if
        recruiter.start_experiment_in_popup_window is True.
        Default: ``1024``.

    window_height : ``int``
        Determines the width in pixels of the window that opens when the
        participant starts the experiment. Only active if
        recruiter.start_experiment_in_popup_window is True.
        Default: ``768``.

    supported_locales : ``list``
        Locales (ISO language codes) that the experiment is translated into, e.g., ``'["de", "nl"]'``.
        Each deployment runs in the single locale set by ``locale``.
        Default: ``'[]'``.

    force_google_chrome : ``bool``
        *Deprecated.* Forces the user to use a Chromium-based browser (Chrome, Edge, Brave,
        Opera). If another browser is used, participants see instructions to install Chrome.
        Default: ``False``.

        Note: when used with Lucid recruitment, the Lucid qualification (QuestionID 1035)
        gates on the Chrome brand only, so Edge/Brave/Opera participants are excluded at
        the recruitment stage even though PsyNet would admit them. This mismatch cannot be
        resolved until Lucid exposes Chromium-based precodes. Prefer ``browser_capabilities``
        for feature requirements; leave this unset to admit all modern browsers.

    leave_comments_on_every_page : ``bool``
        Allows the user to leave comments on every page.
        Default: ``False``.

    force_incognito_mode : ``bool``
        Forces the user to open the experiment in a private browsing (i.e. incognito mode). This is helpful as incognito
        mode prevents the user from accessing their browsing history, which could be used to influence the experiment.
        Furthermore it does not enable addons which can interfere with the experiment. If the user is not using
        incognito mode, it will give detailed instructions on how to open the experiment in incognito mode.
        Default: ``False``.

    allow_mobile_devices : ``bool``
        Allows the user to use mobile devices. If it is set to false it will tell the user to open the experiment on
        their computer.
        Default: ``True``.


    needs_internet_access: ``bool``
        Indicates whether the experiment needs internet access. Can be set to ``False`` for lab or field studies.
        Default: ``True``.

    snapshot_on_participant_finish: ``bool``
        If ``True`` (default), a managed local live deployment snapshots the
        database when a participant finishes. Disable this in ``config.txt`` or
        ``Experiment.config`` if finish-time snapshots are too costly. See
        :doc:`/deploy/local`.

    snapshots_to_keep: ``int``
        How many recent snapshots of a managed local live deployment to keep.
        The last snapshot of each earlier launch is kept as well. Set it to 0
        to keep all snapshots. See :doc:`/deploy/local`.
        Default: ``20``.

    debug_ssh_app : ``bool``
        Marks an SSH app as one that ``psynet debug ssh`` (or ``psynet
        performance-test ssh``) deployed, which sets it. When ``psynet
        destroy ssh`` cannot check such an app for pending async jobs, it
        destroys the app instead of refusing. When the check runs, pending
        jobs are handled as for any other app. Don't set it yourself.
        Default: ``False``.

    performance_test_app : ``bool``
        Marks an SSH app as one that ``psynet performance-test ssh`` may load,
        reset and pre-fill, which means that its data is disposable.
        ``performance-test ssh`` sets it when it deploys an app for its tests,
        and refuses to run on apps without it. Setting it yourself declares
        that the app's data may be deleted.
        Default: ``False``.

    performance_test_local_packages : ``str``
        The packages, ``psynet`` and/or ``dallinger`` separated by commas, that
        ``psynet performance-test ssh`` built into the app's image from local
        checkouts (``--use-local-psynet``, ``--use-local-dallinger``). It sets
        this when it deploys the app, and later updates of the app build them
        in again. Don't set it yourself.
        Default: unset.

    realtime_games : ``list``
        The game types of the experiment's live games (see
        :mod:`psynet.live_game`). PsyNet adds every
        :class:`~psynet.live_game.LiveGame` with a ``name``, whichever
        module defines it, so list only other game types the experiment
        plays.
        Default: ``[]``.


    Parameters
    ----------

    session:
        The experiment's connection to the database.
    """

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        bridge_renamed_members(cls, _RENAMED_EXPERIMENT_MEMBERS)

    # Introduced this as a hotfix for a compatibility problem with macOS 10.13:
    # http://sealiesoftware.com/blog/archive/2017/6/5/Objective-C_and_fork_in_macOS_1013.html
    os.environ["OBJC_DISABLE_INITIALIZE_FORK_SAFETY"] = "YES"

    initial_recruitment_size = INITIAL_RECRUITMENT_SIZE
    logos = []
    max_allowed_base_payment = 30
    browser_capabilities: frozenset = frozenset()
    """Browser features the experiment requires, such as ``{"microphone"}``.

    PsyNet screens participants for these at the start of the timeline; see
    :meth:`get_browser_capability_check` and :doc:`/reference/configuration`.
    """

    timeline = _PLACEHOLDER_TIMELINE

    asset_storage = LocalStorage()
    artifact_storage = LocalArtifactStorage()
    css = []
    css_links = []

    pseudonym_scheme = PseudonymScheme()
    """How participants are named to each other in groups and chat rooms.

    See :class:`~psynet.pseudonym.PseudonymScheme` and
    :doc:`/code/multiplayer/pseudonyms`.
    """

    variables = {}

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        assert isinstance(self.css, list)
        assert isinstance(self.css_links, list)

        for css_link in self.css_links:
            if not css_link.startswith("static/"):
                raise ValueError(
                    "All css_links must point to files in the experiment's static directory "
                    f" (problematic link: '{css_link}')."
                )
            if not Path(css_link).is_file():
                raise ValueError(
                    f"Couldn't find the following CSS file: {css_link}. Check ``Experiment.css_links``."
                )

        config_initial_recruitment_size = self.get_initial_recruitment_size()
        initial_recruitment_size_config_changed = (
            config_initial_recruitment_size != INITIAL_RECRUITMENT_SIZE
        )
        initial_recruitment_size_experiment_changed = (
            self.__class__.initial_recruitment_size != INITIAL_RECRUITMENT_SIZE
        )

        config = get_config()
        if self.base_payment > 10 and not config.get("big_base_payment"):
            logger.warning(f"`base_payment` is set to `{self.base_payment}`!")
        assert self.base_payment <= 20 or config.get("big_base_payment"), (
            f"Are you sure about setting `base_payment = {self.base_payment}`? "
            "You probably forgot to divide `base_payment` by 100. "
            "In the special case you REALLY want to override this behaviour, set `big_base_payment = true`"
        )

        assert not (
            initial_recruitment_size_config_changed
            and initial_recruitment_size_experiment_changed
        ), (
            "You have set the initial recruitment size in both the config file and in your experiment class."
        )

        if initial_recruitment_size_config_changed:
            self.initial_recruitment_size = config_initial_recruitment_size
        elif initial_recruitment_size_experiment_changed:
            raise RuntimeError(
                "You can no longer directly set the initial recruitment size in your experiment class, you need to "
                "specify it in the config.txt file or in experiment.config"
            )
        else:
            assert self.initial_recruitment_size == INITIAL_RECRUITMENT_SIZE

        if not self.label:
            raise RuntimeError(
                "PsyNet now requires you to specify a descriptive label for your experiment "
                "in your Experiment class. For example, you might write: label = 'GSP experiment with faces'"
            )

        self.database_checks = [
            DatabaseCheck("async_job_timeouts", AsyncJob.check_timeouts)
        ]
        self.participant_fail_routines = []
        self.recruitment_criteria = []
        self._websocket_message_handlers = {}

        self.pre_deploy_routines = []
        if self.translation_checks_needed():
            self.pre_deploy_routines.append(
                PreDeployRoutine(
                    "check_experiment_translations",
                    check_translations,
                )
            )

        self.pre_deploy_routines.append(
            PreDeployRoutine(
                "compile_translations_if_necessary",
                self.compile_translations_if_necessary,
                {
                    "locales_dir": os.path.abspath("locales"),
                    "namespace": "experiment",
                },
            )
        )

        self.process_timeline()

    @property
    def authenticated_session(self):
        """Return a dashboard-authenticated session for the current thread.

        ``requests.Session`` is not thread-safe, so each thread keeps its own
        session. The process logs in once per server and every thread's
        session reuses that login's cookies, so bots running in threads don't
        each log in.
        """
        return _thread_dashboard_session(self.base_url)

    @classmethod
    def get_index_html(cls):
        return f"""
<html>
<head>
    <title>PsyNet Experiment</title>
    <link rel="stylesheet" href="/static/css/bootstrap.min.css">
</head>
<body>
<div class="container mt-5">
    <div class="row justify-content-center">
        <div class="col-md-8">
            <h1 class="mb-4">PsyNet Experiment</h1>
            <p class="mb-3">
                If you are a participant, you are in the wrong place, please double-check your URL!
            </p>
            <p>
                If you are an experimenter, please
                <a href="{url_for("dashboard.dashboard_develop")}">click here</a>
                to access the dashboard.
            </p>
        </div>
    </div>
</div>
</body>
</html>
"""

    @classproperty
    def hidden_dashboards(cls):
        is_local_deployment = deployment_info.read("is_local_deployment")
        is_ssh_deployment = deployment_info.read("is_ssh_deployment")
        optional_tabs = [
            "dashboard.dashboard_heroku",
            "dashboard.dashboard_mturk",
            "dashboard.dashboard_lucid",
            "dashboard.dashboard_lifecycle",
            # The deployment monitor finds no deployments on docker-ssh servers;
            # its page is still served at /dashboard/deployments.
            "dashboard.dashboard_deployments",
        ]
        if not (is_local_deployment or is_ssh_deployment):
            optional_tabs.remove(
                "dashboard.dashboard_heroku"
            )  # if it's not local, nor ssh, then it's heroku
        config = get_config()

        try:
            recruiter_name = config.get("recruiter")

            if "lucid" in recruiter_name.lower():
                optional_tabs.remove("dashboard.dashboard_lucid")
        except KeyError:
            # This might happen if the config hasn't fully loaded yet
            pass

        return optional_tabs

    @classmethod
    def rename_dashboard_tabs(cls, tabs):
        route_names = [tab.route_name for tab in tabs]

        def _rename(key, title):
            if key in route_names:
                tabs[route_names.index(key)].title = title

        _rename("monitoring", "Chains")
        return tabs

    @classmethod
    def organize_dashboard_tabs(cls, tabs):
        tab_list = tabs.tabs
        tab_list = cls.rename_dashboard_tabs(tab_list)
        route2tab = {tab.route_name: tab for tab in tab_list}

        server_children = [
            "dashboard.dashboard_heroku",
            "dashboard.dashboard_ec2",
        ]

        recruiter_children = [
            "dashboard.dashboard_lucid",
            "dashboard.dashboard_prolific",
        ]

        monitor_children = [
            "dashboard.dashboard_monitoring",
            "dashboard.dashboard_timeline",
            "dashboard.dashboard_resources",
            "dashboard.dashboard_recordings",
            "dashboard.dashboard_sync_groups",
            "dashboard.dashboard_participants",
            "dashboard.dashboard_logger",
            "dashboard.dashboard_errors",
        ]

        def insert_group(tab_list, title, route_names):
            route_names = [
                route_name for route_name in route_names if route_name in route2tab
            ]
            if len(route_names) == 0:
                return tab_list
            group = DashboardTab(
                title=title,
                route_name=route_names[0],
                children_function=lambda: [
                    route2tab[route_name] for route_name in route_names
                ],
            )
            return tab_list + [group]

        new_tab_list = [route2tab["dashboard.dashboard_index"]]
        new_tab_list = insert_group(new_tab_list, "Server", server_children)
        new_tab_list = insert_group(new_tab_list, "Recruiter", recruiter_children)
        new_tab_list = insert_group(new_tab_list, "Monitor", monitor_children)
        new_tab_list += [route2tab["dashboard.dashboard_data"]]
        new_tab_list += [route2tab["dashboard.dashboard_export"]]
        new_tab_list += [route2tab["dashboard.dashboard_database"]]
        new_tab_list += [route2tab["dashboard.dashboard_develop"]]
        inserted_routes = (
            [tab.route_name for tab in new_tab_list]
            + server_children
            + recruiter_children
            + monitor_children
        )
        missing_routes = [
            tab for tab in tab_list if tab.route_name not in inserted_routes
        ]
        return new_tab_list + missing_routes

    @classproperty
    def launched(cls):
        return is_experiment_launched()

    @property
    def supported_locales(self):
        """
        Returns the list of supported locales for the experiment.

        This can be specified in the config.txt file, or inferred from the locales present in the locales directory.
        """
        config = get_config()
        locale = config.get("locale", "en")
        supported_locales = json.loads(config.get("supported_locales", "[]"))
        supported_locales += [locale, "en"]
        supported_locales = list(set(supported_locales))

        return supported_locales

    def translation_checks_needed(self):
        non_en_locales = [locale for locale in self.supported_locales if locale != "en"]
        return len(non_en_locales) > 0

    @classmethod
    def create_translation_template_from_experiment_folder(
        cls, input_directory, pot_path
    ):
        create_pot(input_directory, pot_path)

    @classmethod
    def _create_translation_template_from_experiment_folder(cls, locales_dir="locales"):
        os.makedirs(locales_dir, exist_ok=True)

        pot_path = os.path.join(locales_dir, "experiment.pot")
        if exists(pot_path):
            os.remove(pot_path)
        cls.create_translation_template_from_experiment_folder(os.getcwd(), pot_path)
        if not exists(pot_path):
            raise FileNotFoundError(f"Could not find pot file at {pot_path}")
        return load_po(pot_path)

    def compile_translations_if_necessary(self, locales_dir, namespace):
        """Compiles translations if necessary."""
        if self.translation_checks_needed():
            for locale in self.supported_locales:
                if locale == "en":
                    continue
                po_path = os.path.join(
                    locales_dir, locale, "LC_MESSAGES", namespace + ".po"
                )
                assert os.path.exists(po_path), f"Could not find po file at {po_path}"
                compile_mo(po_path)
        else:
            assert self.supported_locales == ["en"], (
                "No translations are needed, so the supported locales should be ['en']"
            )

    def compile_psynet_translations_if_necessary(self):
        self.compile_translations_if_necessary(
            join_path(abspath(dirname(__file__)), "locales"), "psynet"
        )

    @classproperty
    def is_deployed_experiment(cls):
        return deployment_info.read("mode") == "live"

    @classproperty
    def needs_internet_access(cls):
        return get_config().get("needs_internet_access")

    @classproperty
    def artifact_storage_available(cls):
        if cls.artifact_storage is None:
            return False
        if not cls.needs_internet_access and isinstance(
            cls.artifact_storage, S3Storage
        ):
            # S3 not available when offline
            return False
        return True

    @classproperty
    def automatic_backups(cls):
        return False
        # TODO: reinstate this once we have fixed automatic backups
        # return cls.is_deployed_experiment and cls.artifact_storage_available

    @classproperty
    def notifier(cls) -> Notifier:
        notifier_name = get_config().get("notifier")
        notifier_class = get_descendent_class_by_name(Notifier, notifier_name)
        return notifier_class()

    @with_transaction
    def on_launch(self):
        self.compile_psynet_translations_if_necessary()
        redis_vars.set("creation_time", datetime.now())
        redis_vars.set("launch_started", True)

        # Dallinger's `get_base_url` only returns an accurate value when called within the context
        # of an HTTP request. We know that `on_launch` is called within the context of an HTTP request,
        # so we take this opportunity to save the base URL to Redis.
        redis_vars.set("base_url", dallinger_get_base_url())

        super().on_launch()
        if not deployment_info.read("redeploying_from_archive"):
            self.on_first_launch()
        self.on_every_launch()
        if deployment_info.read("redeploying_from_archive"):
            self._adjust_initial_recruitment_size_for_archive()

        if self._websocket_message_handlers:
            from dallinger.experiment_server import sockets

            for channel_name in self._websocket_message_handlers:
                sockets.chat_backend.subscribe(self, channel_name)

        db.session.commit()
        redis_vars.set("launch_finished", True)
        _record_participant_activity(force=True)
        self.notifier.on_launch()

        # This log message is used by the testing logic to identify when the experiment has been launched
        logger.info("Experiment launch complete!")

    def log(self, text, key="?????", force=False):
        """Log ``text`` at INFO on the ``psynet`` logger, after ``key``.

        Replaces Dallinger's version, which prints to stdout, so that messages
        such as recruiter notifications get the server's log format and level.

        Parameters
        ----------
        text : str
            The message.
        key : str
            A short tag shown before the message. Tags without letters or
            digits, such as Dallinger's ``-----`` and ``?????``, are left out.
        force : bool
            Log even if ``self.verbose`` is false.
        """
        if force or self.verbose:
            if any(c.isalnum() for c in key):
                logger.info("%s %s", key, text)
            else:
                logger.info("%s", text)

    @classproperty
    def creation_time(cls):  # noqa
        return redis_vars.get("creation_time")

    def on_first_launch(self):
        for trialmaker in self.timeline.trial_makers.values():
            trialmaker.on_first_launch(self)

    def on_every_launch(self):
        # This check is helpful to stop the database from being ingested multiple times
        # if the launch fails the first time
        deployment_db_ingested = redis_vars.get("deployment_db_ingested", False)
        if not deployment_db_ingested:
            # If this stops before the new identity is committed, the database must
            # not pass as that of the study whose snapshot is being restored.
            mark_database_as_copy()
            ingest_zip(database_template_path, db.engine)
            self._stamp_deployment_identity()
            db.session.execute(text("COMMENT ON TABLE experiment IS NULL"))
            db.session.commit()
            redis_vars.set("deployment_db_ingested", True)
            assert ExperimentConfig.query.count() > 0

        self._nodes_on_deploy()

        config = dallinger_get_config()
        local_deployment_id = self._stamp_deployment_identity()
        redis_vars.set("server_working_directory", os.getcwd())
        if deployment_info.read("is_local_deployment"):
            # This is necessary because the local deployment command is blocking and therefore we can't
            # get the launch data from the command-line invocation.
            export_launch_data(
                self.var.deployment_id,
                dashboard_user=config.get("dashboard_user"),
                dashboard_password=config.get("dashboard_password"),
            )
        self.load_deployment_config()
        self.asset_storage.on_every_launch()
        self.record_experiment_status()
        if local_deployment_id is not None:
            from .deployment_events import record_deployment_event

            record_deployment_event(
                deployment_info.read("local_experiment_path"),
                "deploy.ready",
                local_deployment_id,
                deployment_id=self.var.deployment_id,
                dallinger_id=config.get("id"),
            )

    def _stamp_deployment_identity(self):
        """Copy ``deployment_info`` into experiment vars; return local deployment ID."""
        info = deployment_info.read_all()
        if info.get("local_id") is not None:
            from .local_deployment import record_launch

            record_launch(
                info["local_experiment_path"], info["local_id"], info["deployment_id"]
            )
        self.var.deployment_id = info["deployment_id"]
        self.var.label = self.label
        # Set these even if this run has none, as in ``psynet debug local``. The
        # ones restored from an archive would make this run's data look like the
        # original study's, and it would be saved as that study's snapshot.
        local_deployment_id = info.get("local_id")
        self.var.local_deployment_id = local_deployment_id
        self.var.local_experiment_path = info.get("local_experiment_path")
        self.var.git_commit_sha = info.get("git_commit_sha")
        self.var.git_dirty = info.get("git_dirty")
        self.var.git_dirty_paths = info.get("git_dirty_paths")
        return local_deployment_id

    @property
    def protected_routes(self):
        """Dallinger routes PsyNet always protects, plus any the config adds."""
        return [*_protected_routes, *super().protected_routes]

    @staticmethod
    def before_request():
        flask_app_globals.request_start_time = time.monotonic()
        if _is_participant_activity_path(request.path):
            _record_participant_activity()
        return (
            _refuse_cross_site_dashboard_request() or refuse_new_participant_if_full()
        )

    @staticmethod
    def after_request(request, response):
        # Participant URLs carry ?unique_id=, which must not reach other origins
        # through Referer. Embeds such as YouTube still need the bare origin.
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        start_time = getattr(flask_app_globals, "request_start_time", None)
        response = apply_versioned_static_cache_headers(response)
        relevant_endpoints = [
            "/ad",
            "/consent",
            "/response",
            "/start",
            "/timeline",
        ]
        path = request.path
        # Timeline HTML and live JSON snapshots must re-hit the server.
        # Back from exit must not restore a finished timeline from bfcache.
        # A cached arrival notice can hide a partner who arrived during
        # websocket connect; cached progress/reward can freeze the bar.
        if path == "/timeline" or path.startswith("/timeline/"):
            response.headers["Cache-Control"] = "no-store"
        if path.startswith("/asset/"):
            # Media players issue many Range requests while seeking/buffering.
            # Logging each one floods the request table; keep full-file fetches only.
            if request.headers.get("Range"):
                return Experiment._after_request_with_finish_snapshot(response)
            endpoint = _redacted_asset_request_path(path)
        elif path in relevant_endpoints:
            endpoint = path
        else:
            return Experiment._after_request_with_finish_snapshot(response)

        params = dict(request.args)
        request_obj = Request(
            unique_id=params.get("unique_id"),
            duration=None if start_time is None else time.monotonic() - start_time,
            method=request.method,
            endpoint=endpoint,
            params=params,
            status_code=response.status_code,
        )
        db.session.add(request_obj)
        db.session.commit()
        return Experiment._after_request_with_finish_snapshot(response)

    @staticmethod
    @with_transaction
    def gunicorn_on_exit(server):
        exp = get_experiment()
        exp.record_experiment_status(online=False)

    @staticmethod
    def gunicorn_worker_exit(server, worker):
        exp = get_experiment()
        # This function is not called on SIGKILL, however we can still log most such occurrences via
        # `gunicorn_post_worker_init`.
        if worker.exitcode == 0:
            # Occurs when max-requests is reached or when server is reloaded
            return None

        exp.notifier.notify(
            f"A worker (pid: {worker.pid}) was stopped with exit code {worker.exitcode} 🛑"
        )

    @staticmethod
    def gunicorn_post_worker_init(worker):
        if not _is_replacement_gunicorn_worker(worker):
            return
        exp = get_experiment()
        exp.notifier.notify(
            f"A worker restarted (new pid: {worker.pid}). "
            "Please check the logs to find out why ⚠️"
        )

    @classmethod
    def get_request_statistics(cls, lookback_s):
        now = datetime.now()
        lookback = now - timedelta(seconds=lookback_s)
        durations = (
            db.session.execute(
                select(Request.duration).where(Request.creation_time > lookback)
            )
            .scalars()
            .all()
        )
        return {
            "median_response_time": (
                float(median(durations)) if len(durations) > 0 else 0
            ),
            "requests_per_minute": len(durations),
        }

    @staticmethod
    def notify_recruiter_status_change(current_recruitment_status):
        # The status is empty when no study or survey was opened.
        if current_recruitment_status:
            old_recruitment_status = redis_vars.get("recruitment_study_status", None)
            if old_recruitment_status != current_recruitment_status:
                redis_vars.set("recruitment_study_status", current_recruitment_status)
                exp = get_experiment()
                if old_recruitment_status is None:
                    exp.notifier.notify(
                        f"Recruitment status: `{current_recruitment_status}`"
                    )
                else:
                    exp.notifier.notify(
                        f"Recruitment status changed from `{old_recruitment_status}` to `{current_recruitment_status}`"
                    )

    @classmethod
    def format_recruiter_status(cls, status: Union[dict, RecruitmentStatus]) -> dict:
        recruiter_name = None
        if isinstance(status, dict):
            if "recruiter_name" in status:
                recruiter_name = status["recruiter_name"]
        elif isinstance(status, RecruitmentStatus):
            recruiter_name = status.recruiter_name
            status = status.__dict__
        else:
            raise ValueError(
                f"Unknown status type: {type(status)}. Must be one of: dict, RecruitmentStatus"
            )
        status = {
            f"recruitment_{k}": v for k, v in status.items() if k != "recruiter_name"
        }

        exp = get_experiment()

        return {
            **status,
            "recruiter": recruiter_name,
            "need_more_participants": exp.need_more_participants,
        }

    @scheduled_task("interval", seconds=60, max_instances=1)
    @log_time_taken
    @staticmethod
    @with_transaction
    def get_recruiter_status():
        exp = get_experiment()
        status = exp.recruiter.get_status()
        status = exp.format_recruiter_status(status)

        exp.notify_recruiter_status_change(status.get("recruitment_study_status", None))
        exp.artifact_storage.write_recruitment_status(status, exp.deployment_id)

    @classmethod
    def get_hardware_status(cls):
        cpu_freq = psutil.cpu_freq()
        ghz_cpus = "N/A" if cpu_freq is None else f"{cpu_freq.current / 1000:.1f}GHz"
        n_cpus = psutil.cpu_count(logical=False)
        cpu_specs = f"{n_cpus}x @ {ghz_cpus}"
        ram_specs = format_bytes(psutil.virtual_memory().total)
        disk_specs = format_bytes(psutil.disk_usage("/").total)

        config = get_config()
        mute_same_warning_for_n_hours = config.get("mute_same_warning_for_n_hours")
        resource_warning_pct = config.get("resource_warning_pct") * 100
        resource_danger_pct = config.get("resource_danger_pct") * 100

        ram_usage_pct = psutil.virtual_memory().percent
        cpu_usage_pct = psutil.cpu_percent()

        resources = {
            "ram": ram_usage_pct,
            "cpu": cpu_usage_pct,
        }
        for resource_type, pct in resources.items():
            if pct > resource_danger_pct:
                cls.notifier.resource_usage_notification(
                    resource_type,
                    mute_same_warning_for_n_hours,
                    level="danger",
                    usage_pct=pct,
                )
            elif pct > resource_warning_pct:
                cls.notifier.resource_usage_notification(
                    resource_type,
                    mute_same_warning_for_n_hours,
                    level="warning",
                    usage_pct=pct,
                )

        minimal_disk_space_warning_gb = config.get("minimal_disk_space_warning_gb")
        minimal_disk_space_danger_gb = config.get("minimal_disk_space_danger_gb")

        free_disk_usage_gb = psutil.disk_usage("/").free / (1024**3)
        if free_disk_usage_gb < minimal_disk_space_danger_gb:
            cls.notifier.resource_usage_notification(
                "disk", mute_same_warning_for_n_hours, level="danger"
            )
        elif free_disk_usage_gb < minimal_disk_space_warning_gb:
            cls.notifier.resource_usage_notification(
                "disk", mute_same_warning_for_n_hours, level="warning"
            )

        return {
            "cpu_specs": cpu_specs,
            "cpu_usage_pct": cpu_usage_pct,
            "ram_specs": ram_specs,
            "ram_usage_pct": ram_usage_pct,
            "disk_specs": disk_specs,
            "disk_usage_pct": 100 - psutil.disk_usage("/").percent,
        }

    @classproperty
    def base_url(cls):
        return get_experiment_url()

    @classmethod
    def get_artifact_url(cls, deployment_id, filename):
        return f"{cls.base_url}/dashboard/artifact/{deployment_id}/{filename}"

    @classproperty
    def deployment_id(cls):
        return deployment_info.read("deployment_id")

    @classproperty
    def basic_data_url(cls, config=None):
        """
        While it is not considered best practice in general to put authentication parameters in the  URL itself, we
        consider it to be worth it here, because it allows very easy access to the `/basic_data` route from e.g. the web
        browser, R, or Python.

        Note that the /basic_data route should not provide sensitive information anyway so it shouldn't really matter if
        someone accesses it.
        """
        if config is None:
            config = get_config()
        data_params = []
        for keys in ["dashboard_user", "dashboard_password"]:
            data_params.append(f"{keys}={config.get(keys)}")
        data_params = "&".join(data_params)
        return cls.base_url + "/basic_data?" + data_params

    @classproperty
    def dashboard_url(cls):
        return cls.base_url + "/dashboard"

    @staticmethod
    def get_last_n_from_class(
        klass: Type[Union[SQLMixin, SQLBase]], limit: int = 1000
    ) -> List[object]:
        """
        Returns the last n objects from the given class.
        """
        query = klass.query.order_by(klass.id.desc())
        if limit:
            query = query.limit(limit)
        return query.all()

    @classmethod
    def get_all_error_records(cls, limit=1000):
        return cls.get_last_n_from_class(ErrorRecord, limit=limit)

    @classmethod
    def get_experiment_information(cls):
        config = get_config()

        deployment_information = deployment_info.read_all()
        deployment_information["secret"] = str(deployment_information["secret"])
        is_ssh_deployment = deployment_information.get("is_ssh_deployment", False)

        logs_url = None
        if is_ssh_deployment:
            logs_url = recorded_dozzle_url(deployment_information)

        def unpack_export(deployment_id):
            exp = get_experiment()
            storage = exp.artifact_storage
            from psynet.artifact import ArtifactStorage

            filename = ArtifactStorage.EXPORT_FILE
            path = storage.prepare_path(deployment_id, filename)
            try:
                timestamp = (
                    storage.get_modification_date(path)
                    .astimezone()
                    .isoformat(timespec="minutes")
                )
                return {
                    "url": exp.get_artifact_url(deployment_id, filename),
                    "timestamp": timestamp,
                }
            except FileNotFoundError:
                return {
                    "url": None,
                    "timestamp": None,
                }

        deployment_id = deployment_information["deployment_id"]
        export_info = unpack_export(deployment_id)

        error_msgs = [
            f"{error.kind}:{error.message}" for error in cls.get_all_error_records()
        ]
        error_hist = dict(Counter(error_msgs))

        return {
            **deployment_information,
            "asset_storage": cls.asset_storage.__class__.__name__,
            "n_errors": len(error_msgs),
            "error_hist": error_hist,
            "title": config.get("title", None),
            "description": config.get("description", None),
            "label": cls.label,
            "initial_recruitment_size": cls.initial_recruitment_size,
            "auto_recruit": config.get("auto_recruit", None),
            "launch_time": cls.creation_time.astimezone().isoformat(timespec="minutes"),
            "now": datetime.now().astimezone().isoformat(timespec="minutes"),
            "experimenter_name": config.get("experimenter_name", None),
            "currency": config.get("currency", None),
            "dashboard_url": cls.dashboard_url,
            "logs_url": logs_url,
            "basic_data_url": cls.basic_data_url,
            "export_url": export_info["url"],
            "export_timestamp": export_info["timestamp"],
            # Backward-compatible aliases for older dashboard JS.
            "psynet_export_url": export_info["url"],
            "psynet_export_timestamp": export_info["timestamp"],
            "database_export_url": None,
            "database_export_timestamp": None,
        }

    @classmethod
    def get_participant_status(cls):
        # Runs every minute, so it loads only the columns it needs rather than
        # every participant's pickled state.
        complete_participants = (
            Participant.query.filter_by(complete=True)
            .options(
                load_only(
                    Participant.creation_time,
                    Participant.end_time,
                    Participant.time_credit,
                    Participant.performance_reward,
                )
            )
            .all()
        )
        time_taken = [
            (participant.end_time - participant.creation_time).total_seconds()
            for participant in complete_participants
            if participant.end_time is not None
            and participant.creation_time is not None
        ]
        median_time_taken = median(time_taken) if len(time_taken) > 0 else 0
        estimated_duration = cls.estimated_completion_time(
            None
        )  # wage_per_hour is not used
        total_cost = sum(
            participant.calculate_reward() for participant in complete_participants
        )
        participant_status_summary = dict(
            db.session.execute(
                select(Participant.status, func.count()).group_by(Participant.status)
            ).all()
        )
        return {
            "total_cost": total_cost,
            "participant_statuses": participant_status_summary,
            "median_time_taken": median_time_taken,
            "estimated_duration": estimated_duration,
        }

    @classmethod
    def get_status(cls, lookback_s=60):
        return {
            **super().get_status(),
            **cls.get_request_statistics(lookback_s=lookback_s),
            **cls.get_hardware_status(),
            **cls.get_participant_status(),
            **cls.get_experiment_information(),
        }

    @classmethod
    def record_experiment_status(cls, online: bool = True):
        status = cls.get_status(lookback_s=60)  # since we poll every minute
        status["isOffline"] = not online
        # Status rows are exported with the database, so they must not store the
        # dashboard credentials. The artifact copy keeps them for the deployments
        # dashboard.
        row = {
            key: value
            for key, value in status.items()
            if key not in ("basic_data_url", "secret")
        }
        status_obj = ExperimentStatus(**row)
        db.session.add(status_obj)
        if cls.automatic_backups:
            cls.artifact_storage.write_experiment_status(status, cls.deployment_id)

    @scheduled_task("interval", seconds=60, max_instances=1)
    @log_time_taken
    @staticmethod
    @with_transaction
    def status_and_backups():
        # TODO: consider placing these in separate scheduled tasks
        if not is_experiment_launched():
            return
        exp = get_experiment()
        safe(exp.record_experiment_status)()
        if exp.automatic_backups:
            safe(exp.backup_basic_data)()
            safe(exp.backup_database)()

    @staticmethod
    def _managed_local_live_deployment_info():
        """Return deployment info for a managed local live run, else ``None``."""
        if not deployment_info.is_available():
            return None
        from .local_deployment import is_managed_local_live_deployment

        info = deployment_info.read_all()
        if not is_managed_local_live_deployment(info):
            return None
        return info

    def mark_local_snapshot_needed_on_shutdown(self):
        """Remember that shutdown must snapshot: a participant has started."""
        if self._managed_local_live_deployment_info() is None:
            return
        self.var.local_snapshot_needed_on_shutdown = True

    def _has_unfinished_participants(self, excluding=None):
        """Return whether another participant is still collecting data."""
        query = Participant.query.filter_by(
            status="working", failed=False, complete=False
        )
        if excluding is not None and getattr(excluding, "id", None) is not None:
            query = query.filter(Participant.id != excluding.id)
        return query.count() > 0

    @classmethod
    def create_local_deployment_snapshot(cls, reason: str):
        """Create a recovery snapshot for the current managed local live run.

        Then removes old snapshots, as set by ``snapshots_to_keep``.
        """
        info = cls._managed_local_live_deployment_info()
        if info is None:
            return None
        from .local_deployment import create_snapshot, remove_old_snapshots

        snapshot = create_snapshot(
            info["local_experiment_path"],
            info["local_id"],
            reason=reason,
            deployment_id=info["deployment_id"],
            resumed_from=info.get("resumed_from"),
        )
        try:
            remove_old_snapshots(
                info["local_experiment_path"],
                info["local_id"],
                keep=get_config().get("snapshots_to_keep", 20),
            )
        except OSError:
            logger.warning("Could not remove old local snapshots.", exc_info=True)
        return snapshot

    def maybe_snapshot_after_participant_finish(self, participant=None):
        """Snapshot a local live deployment after a participant finishes.

        Controlled by ``snapshot_on_participant_finish`` (default ``True``).
        If nobody else is still collecting data, shutdown can skip a redundant
        termination snapshot.

        During an HTTP request the snapshot is deferred until after the
        request transaction commits, so the archive includes the finishing
        participant's committed response and completion state. Outside a
        request, the current transaction is committed first.
        """
        if get_config().get("snapshot_on_participant_finish", True) is False:
            return None
        if self._managed_local_live_deployment_info() is None:
            return None
        from flask import g, has_request_context

        if has_request_context():
            g.psynet_finish_snapshot_needed = True
            g.psynet_finish_snapshot_participant_id = getattr(participant, "id", None)
            return None
        try:
            db.session.commit()
        except Exception:
            logger.exception(
                "Failed to commit before participant-finish local deployment snapshot."
            )
            return None
        return self._create_participant_finish_snapshot(participant, commit_flag=True)

    def _create_participant_finish_snapshot(
        self, participant=None, *, commit_flag=False
    ):
        """Write the finish snapshot and maybe clear the shutdown-needed flag.

        The flag is committed before the archive is copied. The copy uses
        another connection, so clearing the flag afterwards changes the
        experiment row and the shutdown skip no longer recognizes this archive.
        """
        try:
            if (
                self._managed_local_live_deployment_info() is not None
                and not self._has_unfinished_participants(excluding=participant)
            ):
                self.var.local_snapshot_needed_on_shutdown = False
                if commit_flag:
                    db.session.commit()
            snapshot = self.create_local_deployment_snapshot("participant_finished")
        except Exception:
            logger.exception(
                "Failed to create participant-finish local deployment snapshot."
            )
            return None
        return snapshot

    @classmethod
    def maybe_create_periodic_local_snapshot(cls):
        """Snapshot a managed local live run when the database is not archived.

        The ten-minute timer writes the first archive even if ``response`` is
        still empty, then skips later ticks when the response watermark has
        not grown and the full-database content token still matches. If either
        check cannot be read, snapshot rather than skip a backup.

        Skips a database that this launch has not filled yet. The timer also
        runs after a failed launch, when the database is empty or partly
        restored, and that snapshot would be the one to resume by default.
        """
        info = cls._managed_local_live_deployment_info()
        if info is None:
            return None
        from .local_deployment import (
            list_snapshots,
            read_database_owner,
            read_response_watermark,
            snapshot_content_matches,
        )

        owner = read_database_owner()
        if owner is None or (
            owner.readable and owner.deployment_id != info["deployment_id"]
        ):
            return None
        current = read_response_watermark()
        snapshots = list_snapshots(info["local_experiment_path"], info["local_id"])
        latest = snapshots[-1] if snapshots else None
        if snapshot_content_matches(latest, current_watermark=current):
            return None
        return cls.create_local_deployment_snapshot("periodic")

    @scheduled_task("interval", seconds=600, max_instances=1)
    @staticmethod
    def snapshot_local_deployment():
        """Create a periodic snapshot for a managed local live deployment."""
        try:
            Experiment.maybe_create_periodic_local_snapshot()
        except Exception:
            logger.exception("Failed to create periodic local deployment snapshot.")

    @staticmethod
    def _after_request_with_finish_snapshot(response):
        """Commit pending ORM state, then archive off the request thread.

        Error responses skip the extra commit. The copy itself runs after the
        request transaction commits, on a thread that does not share the
        request's SQLAlchemy session.
        """
        if getattr(response, "status_code", 200) >= 400:
            return response
        from flask import g, has_request_context

        if not has_request_context() or not getattr(
            g, "psynet_finish_snapshot_needed", False
        ):
            return response
        try:
            db.session.commit()
        except Exception:
            logger.exception(
                "Failed to commit before participant-finish local deployment snapshot."
            )
            return response
        g.psynet_finish_snapshot_needed = False
        participant_id = getattr(g, "psynet_finish_snapshot_participant_id", None)
        app = flask.current_app._get_current_object()
        threading.Thread(
            target=Experiment._participant_finish_snapshot_off_request,
            args=(app, participant_id),
            name="psynet-finish-snapshot",
            daemon=True,
        ).start()
        return response

    @staticmethod
    def _participant_finish_snapshot_off_request(app, participant_id):
        """Write a finish snapshot without using the request's database session."""
        with app.app_context():
            db.session.remove()
            try:
                participant = None
                if participant_id is not None:
                    from .participant import Participant

                    participant = Participant.query.get(participant_id)
                get_experiment()._create_participant_finish_snapshot(
                    participant, commit_flag=True
                )
            except Exception:
                logger.exception(
                    "Failed to create participant-finish local deployment snapshot."
                )
            finally:
                db.session.remove()

    @staticmethod
    def _run_deferred_participant_finish_snapshot():
        from flask import g, has_request_context

        if not has_request_context() or not getattr(
            g, "psynet_finish_snapshot_needed", False
        ):
            return None
        g.psynet_finish_snapshot_needed = False
        participant_id = getattr(g, "psynet_finish_snapshot_participant_id", None)
        try:
            db.session.commit()
        except Exception:
            logger.exception(
                "Failed to commit before participant-finish local deployment snapshot."
            )
            return None
        exp = get_experiment()
        participant = None
        if participant_id is not None:
            from .participant import Participant

            participant = Participant.query.get(participant_id)
        return exp._create_participant_finish_snapshot(participant, commit_flag=True)

    @classmethod
    def backup_database(cls):
        """Store a fresh complete export as the deployment's latest artifact."""
        with tempfile.TemporaryDirectory() as tempdir:
            export_dir = os.path.join(tempdir, "export")
            os.makedirs(export_dir)
            cls._export(export_dir)

    @classmethod
    def get_basic_data(
        cls,
        context=None,
        **kwargs,
    ):
        """Return the experiment's basic data, a summary for analysis defined by the experimenter.

        Parameters
        ----------
        context : str, optional
            Where the data is being requested:

            - ``"monitor"``: the dashboard's Basic data tab;
            - ``"route"``: the ``/basic_data`` HTTP endpoint;
            - ``"export"``: ``psynet export``;
            - ``"backup"``: automatic backups.

            The default implementation ignores it; an override can return
            different data depending on the context.
        **kwargs
            Query parameters from the dashboard tab or the ``/basic_data``
            endpoint, including ``dashboard_user`` and ``dashboard_password``
            for the endpoint. Empty for exports and backups.

        Returns
        -------
        dict | None
            A dictionary of JSON-serializable data, saved as ``basic_data.json``
            in exports. When ``context`` is ``"export"``, the values may instead
            be pandas data frames, each saved as a CSV file under
            ``basic_data/``; the other contexts need JSON-serializable data.
            Return ``None`` if the experiment defines no basic data. See
            :doc:`/data/basic_data`.

        Raises
        ------
        DataError
            If the data cannot be retrieved.
        """
        return None

    @classmethod
    def backup_basic_data(cls):
        data = cls.get_basic_data(context="backup")
        if data is not None:
            cls.artifact_storage.write_basic_data(data)

    @staticmethod
    def request_contains_valid_dashboard_credentials(request):
        config = get_config()

        def matches(key):
            expected = config.get(key, None)
            supplied = request.args.get(key)
            return bool(expected) and hmac.compare_digest(
                (supplied or "").encode(), str(expected).encode()
            )

        return matches("dashboard_user") and matches("dashboard_password")

    @experiment_route("/health", methods=["GET"])
    @nocache
    @staticmethod
    def health():
        """Report availability and a small public-safe snapshot of the experiment.

        This endpoint is unauthenticated. It never includes participant counts,
        errors, dashboard URLs, or other internal details.
        """
        try:
            with db.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            if not db.redis_conn.ping():
                raise RuntimeError("Redis ping failed")
        except Exception:
            logger.exception("Experiment health check failed")
            return jsonify({"status": "unavailable"}), 503

        payload = {"status": "ok"}
        try:
            config = get_config()
            lookback = datetime.now() - timedelta(hours=1)
            payload.update(
                {
                    "title": config.get("title", default=None) or None,
                    "label": config.get("label", default=None) or None,
                    "experimenter_name": config.get("experimenter_name", default=None)
                    or None,
                    "recruitment_status": redis_vars.get(
                        "recruitment_study_status", default=None
                    ),
                    "requests_last_hour": Request.query.filter(
                        Request.creation_time > lookback
                    ).count(),
                }
            )
        except Exception:
            logger.exception("Failed to collect public health metadata")
        return jsonify(payload), 200

    @experiment_route("/basic_data", methods=["GET"])
    @nocache
    @staticmethod
    def basic_data():
        try:
            exp = get_experiment()
            if not exp.request_contains_valid_dashboard_credentials(request):
                return error_response(error_text="Invalid credentials", simple=True)

            data = exp.get_basic_data(context="route", **request.args)
            if data is None:
                return []

            return data
        except ValueError as e:
            return error_response(error_text=e.__str__(), simple=True)

    def load_deployment_config(self):
        config = dallinger_get_config()
        if not config.ready:
            config.load()
        # as_dict() resolves each key by source priority, matching what
        # config.get() would return; merging config.data layers manually
        # would resolve by load order instead. as_dict() only excludes
        # keys registered as sensitive, so also apply is_sensitive(),
        # which additionally matches sensitive-looking key names.
        self.var.deployment_config = {
            key: value
            for key, value in config.as_dict().items()
            if not config.is_sensitive(key)
        }

    def _nodes_on_deploy(self):
        """Mark nodes as deployed, queueing ``async_on_deploy`` where required.

        Nodes without ``async_on_deploy`` are marked in one statement, so that
        experiments with many nodes don't load every node at launch.
        """
        from .trial.main import TrialNode

        db.session.commit()

        if not in_deployment_package():
            return

        pending = TrialNode.on_deploy_complete.isnot(True)
        TrialNode.query.filter(
            pending, TrialNode.async_on_deploy_required.isnot(True)
        ).update({TrialNode.on_deploy_complete: True}, synchronize_session=False)

        for node in (
            TrialNode.query.filter(pending)
            .with_for_update(of=TrialNode)
            .populate_existing()
            .all()
        ):
            node.check_on_deploy()

        db.session.commit()

    def participant_constructor(self, *args, **kwargs):
        return Participant(experiment=self, *args, **kwargs)

    def create_participant(self, *args, **kwargs):
        participant = super().create_participant(*args, **kwargs)
        recruiter = self.recruiter
        if hasattr(recruiter, "link_lucid_rid_to_participant"):
            recruiter.link_lucid_rid_to_participant(participant)
        self.mark_local_snapshot_needed_on_shutdown()
        return participant

    def initialize_bot(self, bot):
        """
        This function is called when a bot is created.
        It can be used to set stochastic random parameters corresponding
        to participant latent traits, for example.

        e.g.

        ```bot.var.musician = True``
        """
        pass

    test_n_bots = 1
    test_mode = "serial"
    test_time_factor = 0.0

    def test_experiment(self):
        os.environ["PASSTHROUGH_ERRORS"] = "True"
        self._check_static_spa_contracts()

        if self.test_mode == "serial" or self.test_n_bots == 1:
            self._test_experiment_serial()
        elif self.test_mode == "parallel":
            _run_parallel_test(
                n_bots=self.test_n_bots,
                time_factor=self.test_time_factor,
                stagger_interval_s=self.test_parallel_stagger_interval_s,
                check_bots=self._check_bots,
            )
        else:
            raise ValueError(f"Invalid test mode: {self.test_mode}")

        self._report_request_statistics()
        self._report_async_job_cpu_time()

    def _check_static_spa_contracts(self):
        """Fail fast on static timeline pages that are not SPA-compatible.

        PageMakers are skipped here because their pages do not exist until
        runtime; bots still surface those via richer HTTP 500 details.
        """
        from .timeline import Page
        from .utils import get_config

        config = get_config()
        inplace = config.get("inplace_timeline_transitions")
        pages = [elt for elt in self.timeline.all_elts if isinstance(elt, Page)]
        for page in pages:
            page._check_spa_template_contract(inplace_timeline_transitions=inplace)
        self._check_background_recording_pages()

    def _check_background_recording_pages(self):
        """Check static background-recording pages before launch.

        Runs in the pre-launch checks of ``psynet debug`` and deployments, and
        in bot tests. Pages generated by a ``PageMaker`` are checked when
        rendered.
        """
        from .background_recording import _check_consent_order, _check_environment
        from .timeline import Page

        pages = [elt for elt in self.timeline.all_elts if isinstance(elt, Page)]
        for page in pages:
            _check_environment(page, self)
        _check_consent_order(pages, self)

    # This is how many seconds to wait between invoking parallel bots
    test_parallel_stagger_interval_s = 0.1

    test_duration_minutes = 1

    def _report_request_statistics(self) -> Optional[float]:
        response = self.authenticated_session.get(self.base_url + "/request_statistics")
        response.raise_for_status()
        mean_duration = response.json()["mean_duration"]

        if mean_duration is None:
            logger.info("Found no requests to report statistics for.")
        else:
            logger.info(f"Mean HTTP request duration: {mean_duration:.3f} seconds")

    @experiment_route("/request_statistics", methods=["GET"])
    @classmethod
    @login_required
    @with_transaction
    def request_statistics(cls):
        # Note that we restrict consideration to the key participant-facing requests.
        key_endpoints = ["/timeline", "/response"]

        mean_duration = (
            db.session.query(func.avg(Request.duration))
            .filter(Request.endpoint.in_(key_endpoints))
            .scalar()
        )

        total_requests = (db.session.query(func.count(Request.id)).scalar()) or 0

        return {
            "mean_duration": mean_duration,
            "total_requests": total_requests,
        }

    def _report_async_job_cpu_time(self):
        """Log the CPU and wall time of the async jobs that ran.

        Rows are grouped by where the jobs ran, label, priority and ``cpu_heavy``
        declaration.
        """
        from .async_job import _format_cpu_time_summary

        response = self.authenticated_session.get(self.base_url + "/async_job_cpu_time")
        response.raise_for_status()
        logger.info(_format_cpu_time_summary(response.json()))

    @experiment_route("/async_job_cpu_time", methods=["GET"])
    @classmethod
    @login_required
    @with_transaction
    def async_job_cpu_time(cls):
        from .async_job import _get_cpu_time_summary

        return _get_cpu_time_summary()

    def reason_to_stay_awake(self):
        """Keep a docker-ssh app awake while jobs are pending or trials can finalize.

        Idle hibernation stops the clock, workers and web process, so pending
        :class:`~psynet.async_job.WorkerAsyncJob` and
        :class:`~psynet.async_job.LocalAsyncJob` jobs and trials waiting for
        the finalization backstop would not finish.

        Returns
        -------
        str or None
            A short reason for the deploy logs, or ``None`` to allow sleep.
        """
        parent = getattr(super(), "reason_to_stay_awake", None)
        reason = parent() if parent else None
        if reason:
            return reason
        from .async_job import _describe_pending_jobs, _get_pending_job_summary

        summary = _get_pending_job_summary()
        if summary["total"]:
            return _describe_pending_jobs(summary, precise=False)

        # Match the backstop's candidates without locking rows. An unowned
        # trial cannot be finalized by the backstop.
        ready = Trial.ready_to_finalize_id_select().where(
            Trial.participant_id.is_not(None)
        )
        if db.session.query(ready.exists()).scalar():
            return "trials are ready to finalize"
        return None

    def _test_experiment_serial(self):
        logger.info(f"Testing experiment with {self.test_n_bots} serial bot(s)...")

        bots = [BotDriver() for _ in range(self.test_n_bots)]
        self.test_serial_run_bots(bots)

        # At the checking stage, it's most convenient to test the actual Bot instances
        # rather than the BotDriver instances.
        with transaction():
            bots = Bot.query.all()
            self._check_bots(bots)

    def test_serial_run_bots(self, bots: List[BotDriver]):
        """
        Defines the logic for testing the experiment serially
        (i.e. not running bots in parallel).
        This is useful for testing specific experiment logic,
        but less useful for load-testing.

        By default, this method is very simple: it just iterates over each
        bot in turn, and runs that bot from the beginning to the end
        of the experiment.

        Experiments can override this method to implement more complex logic.
        When doing so, it's worth familiarizing yourself a little with how
        the BotDriver class works. Unlike many other classes in PsyNet,
        it's not a SQLAlchemy model, but rather a utility class that
        wraps an underlying SQLAlchemy model (the Bot class).
        See the class's documentation for more details.
        """
        for bot in bots:
            self.run_bot(bot, time_factor=self.test_time_factor)

    @classmethod
    def run_bot(
        cls,
        bot: Optional[BotDriver] = None,
        render_pages: bool = True,
        time_factor: float = 0.0,
    ):
        if bot is None:
            bot = BotDriver()

        bot.take_experiment(render_pages, time_factor)

    def _check_bots(self, bots: List[Bot]):
        """Run the experiment's bot checks, then PsyNet's own, which can't be overridden."""
        self.test_check_bots(bots)
        for trial_maker in self.timeline.trial_makers.values():
            if getattr(trial_maker, "prepare_trials_in_advance", False):
                for bot in bots:
                    trial_maker._check_trials_shown_in_advance(bot)

    def test_check_bots(self, bots: List[Bot]):
        for b in bots:
            self.test_check_bot(b)

    def test_check_bot(self, bot: Bot, **kwargs):
        """Check one bot at the end of the test.

        By default, the bot must not have failed, unless it dropped out with
        :meth:`~psynet.participant.ParticipantDriver.drop_out` or the test
        called :meth:`~psynet.participant.ParticipantDriver.allow_failure`
        for it, for example for group members failed because a partner
        dropped out. Override this for other checks.
        """
        assert (
            not bot.failed
            or bot.status == "returned"
            or bot.unique_id in _unique_ids_allowed_to_fail
        ), f"Bot {bot.id} failed (failure tags: {bot.failure_tags})."

    @classmethod
    def error_page(
        cls,
        participant=None,
        error_text=None,
        recruiter=None,
        external_submit_url=None,
        locale=DEFAULT_LOCALE,
    ):
        """Prepare any fatal-error recovery plan, then render its page.

        Callers that already prepared recovery (or are rendering a stored plan
        from ``/timeline``) still go through this helper; preparation is
        idempotent. The separate ``/error-page`` route stays untracked.
        Recruiters with nothing to ask skip the interactive recovery page:
        the plan is committed on the server and this helper redirects to
        ``/timeline``, which finalizes the session and still tells the
        participant that an error occurred. Without a ``unique_id`` it
        finalizes worker-complete itself and renders that error page.
        """
        experiment = get_experiment()
        active_recruiter = recruiter or experiment.recruiter
        participant_id = getattr(participant, "id", None)
        unique_id = getattr(participant, "unique_id", None)
        plan = cls._prepare_error_recovery_plan(
            experiment,
            active_recruiter,
            participant,
        )
        if participant_id is not None and cls._skips_error_recovery_ui(
            active_recruiter, plan
        ):
            if unique_id:
                return redirect(f"/timeline?unique_id={unique_id}")
            return cls._render_skipped_error_recovery(
                experiment,
                participant,
                active_recruiter,
                plan,
                error_text=error_text,
                external_submit_url=external_submit_url,
                locale=locale,
            )
        return cls._render_error_page(
            participant=participant,
            plan=plan,
            recruiter=active_recruiter,
            error_text=error_text,
            external_submit_url=external_submit_url,
            locale=locale,
        )

    @classmethod
    def _prepare_error_recovery_plan(
        cls,
        experiment,
        recruiter,
        participant,
    ) -> exit_domain.ExitPlan | None:
        """Return the existing recovery plan or create one when appropriate."""
        if participant is None or participant.complete:
            return None

        plan = exit_domain._stored_exit_plan(participant)
        if plan is not None and (
            plan.context is exit_domain.ExitContext.ERROR_RECOVERY
            or plan.status is exit_domain.ExitPlanStatus.COMMITTED
        ):
            if cls._skips_error_recovery_ui(recruiter, plan):
                return cls._commit_stored_early_exit_plan(
                    experiment, participant, recruiter
                )
            return plan
        if participant.early_exited or experiment.timeline.participant_is_in_end_logic(
            participant
        ):
            return None

        recruiter.prepare_error_recovery(participant)
        plan = experiment.plan_exit(
            participant,
            exit_domain.ExitContext.ERROR_RECOVERY,
        )
        participant.exit_plan = plan.to_dict()
        if not participant.failed:
            participant.fail("error_recovery", redirect_to_end=False)
        if recruiter.shows_error_recovery_page(plan):
            cls._enter_early_exit_release(experiment, participant)
            return plan
        return cls._commit_stored_early_exit_plan(experiment, participant, recruiter)

    @staticmethod
    def _render_error_page(
        *,
        participant,
        plan,
        recruiter,
        error_text,
        external_submit_url,
        locale,
    ):
        """Render an error page without changing participant recovery state.

        The page reports that the experiment failed. The HTTP status is 200
        because this request successfully rendered that page; the original
        crash is a separate failed request.
        """
        from flask import make_response, request

        if error_text is None:
            error_text = ""

        if participant is not None:
            assignment_id = participant.assignment_id
        else:
            assignment_id = request.values.get("assignment_id", "")

        contact_address = get_config().get("contact_email_on_error")
        error_page_presentation = recruiter.error_page_presentation(
            participant=participant,
            plan=plan,
            assignment_id=assignment_id,
            external_submit_url=external_submit_url,
            contact_address=contact_address,
        )
        if isinstance(
            error_page_presentation, exit_domain.ErrorRecoveryPresentation
        ) and not Experiment._error_recovery_handoff_is_live(plan):
            error_page_presentation = error_page_presentation.without_handoff()

        response = make_response(
            render_template_with_translations(
                "psynet_error.html",
                locale=locale,
                error_text=error_text,
                assignment_id=assignment_id,
                automatic_exit_offer_id=(
                    plan.plan_id
                    if Experiment._error_recovery_handoff_is_live(plan)
                    else None
                ),
                error_page_presentation=error_page_presentation,
            ),
            200,
        )
        # The page reports whether the recovery plan has run, so a reload or a
        # Back navigation must ask the server again rather than restore a
        # cached copy.
        response.headers["Cache-Control"] = "no-store"
        return response

    @scheduled_task("interval", minutes=1, max_instances=1)
    @staticmethod
    @with_transaction
    def check_database():
        if not is_experiment_launched():
            return
        exp = get_experiment()
        for c in exp.database_checks:
            c.run()

    @scheduled_task("interval", minutes=1, max_instances=1)
    @staticmethod
    @with_transaction
    def run_recruiter_checks():
        if not is_experiment_launched():
            return
        exp = get_experiment()
        recruiter = exp.recruiter
        logger.info("Running recruiter checks...")
        if hasattr(recruiter, "run_checks"):
            recruiter.run_checks()

    @scheduled_task("interval", seconds=2, max_instances=1)
    @log_time_taken
    @staticmethod
    def _grow_chains():
        if not is_experiment_launched():
            return
        exp = get_experiment()
        if not _should_poll_grow_chains(exp):
            return
        if not _should_run_clock_poller("grow_chains"):
            return
        with transaction():
            exp.grow_chains()

    @staticmethod
    def _fail_grown_chain(chain):
        """Mark a chain's head (or degree-0 trials) failed after a grow error."""
        if chain.head is not None and chain.head.degree > 0:
            chain.head.fail()
        elif chain.head is not None and chain.head.degree == 0:
            for trial in chain.head.all_trials:
                trial.fail()

    @staticmethod
    def grow_chains():
        from psynet.timeline import _is_growable_trial_maker

        # The poller is the authoritative growth backstop for both across- and
        # within-participant chains. Within-chain trial finalization still attempts
        # immediate growth to reduce participant latency, but correctness does
        # not depend on that callback running. The readiness helpers use
        # ``skip_locked=True`` so maintenance can grow other chains rather
        # than waiting behind rows locked by participant requests or manual
        # grow calls.
        chains = []
        exp = get_experiment()
        for trial_maker in exp.timeline.trial_makers.values():
            if _is_growable_trial_maker(trial_maker):
                chains.extend(trial_maker.get_chains_ready_to_grow())

        if len(chains) > 0:
            logger.info("Growing %i chains...", len(chains))
            for chain in chains:
                exp._run_batch_item(
                    partial(
                        chain.trial_maker.call_grow_chain,
                        chain,
                        check_readiness=False,
                    ),
                    fail=partial(Experiment._fail_grown_chain, chain),
                    chain=chain,
                )

            logger.info("Finished growing chains.")

    @scheduled_task("interval", seconds=2, max_instances=1)
    @staticmethod
    def _check_recording_uploads():
        """Resolve received and missing recordings without relying on the browser."""
        if not is_experiment_launched():
            return
        if not _should_poll_recording_uploads():
            return
        if not _should_run_clock_poller("check_recording_uploads"):
            return
        from .media_upload import _expire_recordings, _queue_received_recordings

        _expire_recordings()
        _queue_received_recordings()

    @scheduled_task("interval", seconds=0.5, max_instances=1)
    @log_time_taken
    @staticmethod
    def _finalize_pending_trials():
        if not is_experiment_launched():
            return
        # Event-driven finalize checks remain the fast path. This poller only
        # recovers trials that became ready without those callbacks running:
        # every 5 s, or every tick while a re-check that gave up has opened
        # the fast window.
        fast = _clock_redis_get(_FAST_FINALIZE_REDIS_KEY, "fast finalize window")
        if fast is None and not _should_run_clock_poller(
            "finalize_pending_trials", _FINALIZE_BACKSTOP_INTERVAL_SECONDS
        ):
            return
        with transaction():
            Trial.finalize_pending_trials()

    @scheduled_task("interval", seconds=0.5, max_instances=1)
    @log_time_taken
    @staticmethod
    def _check_barriers():
        global _barriers_had_pending_work
        if not is_experiment_launched():
            return
        exp = get_experiment()
        was_enabled = "barriers" in _clock_feature_enabled
        if not _should_poll_barriers(exp):
            return
        newly_activated = not was_enabled and "barriers" in _clock_feature_enabled
        if (
            not _barriers_had_pending_work
            and not newly_activated
            and not _should_run_clock_poller("check_barriers")
        ):
            return
        from .sync import check_barriers

        _barriers_had_pending_work = bool(check_barriers())

    @scheduled_task("interval", seconds=2.5, max_instances=1)
    @log_time_taken
    @staticmethod
    def _check_sync_groups():
        if not is_experiment_launched():
            return
        exp = get_experiment()
        if not _should_poll_sync_groups(exp):
            return
        if not _should_run_clock_poller("check_sync_groups"):
            return
        exp.check_sync_groups()

    @staticmethod
    def check_sync_groups():
        from .sync import check_sync_groups

        check_sync_groups()

    @property
    def base_payment(self):
        return get_config().get("base_payment")

    @property
    def variable_placeholders(self):
        return {}

    def get_initial_recruitment_size(self):
        return get_config().get("initial_recruitment_size")

    @classproperty
    def label(cls):  # noqa
        return get_config().get("label")

    @staticmethod
    def export_path():
        """Return the default export destination, ``exports/latest``."""
        return str(Path.cwd() / "exports" / "latest")

    @staticmethod
    def rotate_export_history(export_path):
        """Archive a previous export under ``exports/history``.

        Callers must invoke this only once the new export is known to be
        available, so that a failed export cannot discard the previous one.
        Returns the archive directory, or ``None`` if there was nothing to
        archive.
        """
        latest = Path(export_path)
        if not latest.exists():
            return None
        history_root = latest.parent / "history"
        history_root.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y-%m-%d--%H-%M-%S-%f")
        archived = history_root / timestamp
        latest.rename(archived)
        return str(archived)

    @property
    def var(self):
        if self.experiment_config:
            return self.experiment_config.var
        else:
            return ImmutableVarStore(self.variables_initial_values)

    # We persist _experiment_config to avoid garbage collection and hence support database updates
    _experiment_config = None

    @property
    def experiment_config(self):
        self._experiment_config = ExperimentConfig.query.get(1)
        return self._experiment_config

    def register_participant_fail_routine(self, routine):
        self.participant_fail_routines.append(routine)

    def register_recruitment_criterion(self, criterion):
        self.recruitment_criteria.append(criterion)

    def register_database_check(self, task):
        self.database_checks.append(task)

    @classmethod
    def new(cls, session):
        return cls(session)

    @classmethod
    def amount_spent(cls):
        """Return recorded spend across all participants.

        This is the sum of each participant's ``base_payment`` and ``bonus``,
        including people who have started the study but not finished. A
        participant is assigned ``base_payment = experiment.base_payment``
        when they start, so their full study base is already reserved here
        while they are still in progress. Do not add a separate outstanding-
        base term on top of this figure (for example when applying spend
        caps).

        After payment is recorded, ``base_payment`` may be rewritten to the
        platform amount actually used (for example a Prolific screen-out
        reward, or ``0`` for a returned submission). ``bonus`` stays ``None``
        until a transfer succeeds. Planned bonuses that were capped,
        dismissed, or left unconfirmed are not included.
        """
        base_sum, bonus_sum = db.session.query(
            func.coalesce(func.sum(Participant.base_payment), 0.0),
            func.coalesce(func.sum(Participant.bonus), 0.0),
        ).one()
        return float(base_sum) + float(bonus_sum)

    @classmethod
    def estimated_max_reward(cls, wage_per_hour):
        return cls.timeline.estimated_max_reward(wage_per_hour)

    @classmethod
    def estimated_completion_time(cls, wage_per_hour):
        return cls.timeline.estimated_completion_time(wage_per_hour)

    def setup_experiment_config(self):
        if self.experiment_config is None:
            logger.info("Setting up ExperimentConfig.")
            db.session.add(ExperimentConfig())
            db.session.commit()

    @classproperty
    def config(cls):
        return {}

    @classmethod
    def get_experiment_folder_name(cls):
        try:
            return deployment_info.read("folder_name")
        except (KeyError, FileNotFoundError):
            return os.path.basename(os.getcwd())

    @classmethod
    def get_username(cls):
        """Return the account that launched this process.

        ``os.getlogin`` reports the login that started the Docker daemon.
        Inside a container that name is root even when the process uid is
        the SSH user, so the account database and ``USER`` are used instead.
        """
        import getpass

        try:
            return getpass.getuser()
        except (KeyError, OSError):
            return "unknown"

    @classmethod
    def config_defaults(cls):
        """
        Override this classmethod to register new default values for config variables.
        Remember to call super!
        """

        config = {
            **super().config_defaults(),
            "allow_mobile_devices": True,
            "base_payment": 0.10,
            "big_base_payment": False,
            "check_dallinger_version": False,
            "clock_on": True,
            "color_mode": "light",
            # Recording analyses run there; see WorkerAsyncJob's cpu_heavy.
            "cpu_processes_per_worker": 1,
            "currency": "$",
            # Not Dallinger's /tmp/dallinger_develop: Flask's reloader watches
            # every .py file in the development folder's parent.
            "dallinger_develop_directory": f"{DEFAULT_DEVELOP_PARENT}/dallinger_develop",
            "default_translator": "chat_gpt",
            "disable_browser_autotranslate": True,
            "disable_when_duration_exceeded": False,
            "docker_ssh_monitoring_kind": "psynet",
            "docker_ssh_monitoring_path": "/health",
            "docker_volumes": "${HOME}/psynet-data/assets:/psynet-data/assets",
            "duration": 100000000.0,
            "experimenter_name": cls.get_username(),
            "force_google_chrome": False,
            "notifier": "logger",
            "leave_comments_on_every_page": False,
            "force_incognito_mode": False,
            "openai_default_model": "gpt-6-luna",
            "host": "0.0.0.0",
            "initial_recruitment_size": INITIAL_RECRUITMENT_SIZE,
            "label": cls.get_experiment_folder_name(),
            "loglevel": 1,
            "loglevel_worker": 1,
            "min_reward_for_paid_early_exit": 0.20,
            "prolific_is_custom_screening": False,
            "prolific_enable_return_for_bonus": True,
            "prolific_pay_unsuccessful": True,
            "prolific_unsuccessful_topup": True,
            "show_early_exit_button": False,
            "show_footer": True,
            "show_progress_bar": True,
            # show_reward is deliberately absent: leaving it unset means
            # "ask the recruiter". See Experiment.show_reward.
            "inplace_timeline_transitions": True,
            "timeline_lock_timeout_seconds": 5.0,
            "legacy_js_var_globals": "warn",
            "needs_internet_access": True,
            "snapshot_on_participant_finish": True,
            "snapshots_to_keep": 20,
            "check_participant_opened_devtools": False,
            "performance_test_app": False,
            "debug_ssh_app": False,
            "supported_locales": "[]",
            "wage_per_hour": 9.0,
            "window_height": 768,
            "window_width": 1024,
            "mute_same_warning_for_n_hours": 1,
            "resource_warning_pct": 0.9,
            "resource_danger_pct": 0.95,
            "minimal_disk_space_warning_gb": 5,
            "minimal_disk_space_danger_gb": 2,
        }

        return cls._normalize_config_types(config)

    @classmethod
    def config_settings(cls):
        """
        Values set in the experiment's ``config`` dictionary.

        These are the experimenter's explicit decisions: they override the
        user's ``~/.dallingerconfig``. The experiment's ``config.txt``
        formally takes precedence over them (though PsyNet forbids setting
        the same key in both places), followed by environment variables and
        runtime writes.
        """
        return cls._normalize_config_types(
            {
                **super().config_settings(),
                **cls.config,
            }
        )

    @classmethod
    def _normalize_config_types(cls, config):
        """Cast config values to the types Dallinger expects."""
        config_types = dallinger_get_config().types

        for key, value in config.items():
            if not isinstance(value, (bool, int, float, str)):
                # Dallinger expects non-primitive types to be expressed as JSON-encoded strings.
                # We should probably update this behavior in the future.
                value = serialize(value)

            expected_type = config_types.get(key)
            if expected_type is None:
                message = f"{key} is not a valid configuration key."
                if key in cls.config:
                    message += (
                        f" Remove it from {cls.__name__}.config, or use its new "
                        "name if it was renamed."
                    )
                raise KeyError(message)
            value = expected_type(value)

            config[key] = value

        return config

    @property
    def _default_variables(self):
        return {
            "psynet_version": __version__,
            "dallinger_version": dallinger_version,
            "python_version": python_version(),
            "hard_max_experiment_payment_email_sent": False,
            "soft_max_experiment_payment_email_sent": False,
            "hard_max_experiment_payment": 1100.0,
            "soft_max_experiment_payment": 1000.0,
            "max_participant_payment": 25.0,
            "max_concurrent_participants": None,
        }

    @experiment_route("/api/<endpoint>", methods=["GET", "POST"])
    @staticmethod
    @with_transaction
    def custom_route(endpoint):
        from psynet.api import EXPOSED_FUNCTIONS

        if endpoint not in EXPOSED_FUNCTIONS:
            return error_response(
                error_text=f"{endpoint} is not defined. Defined endpoints are: {list(EXPOSED_FUNCTIONS.keys())}",
                simple=True,
            )

        if request.method == "POST":
            data = request.get_json()
        elif request.method == "GET":
            data = request.args
        else:
            return error_response(
                error_text=f"Unsupported request method {request.method}", simple=True
            )
        result = EXPOSED_FUNCTIONS[endpoint](**data)
        if isinstance(result, str):
            # As text/html, a string that echoes its arguments would be reflected XSS.
            return make_response(result, {"Content-Type": "text/plain; charset=utf-8"})
        return result

    @property
    def psynet_logo(self):
        return PsyNetLogo()

    @property
    def start_experiment_in_popup_window(self):
        if self.var.has("start_experiment_in_popup_window"):
            # This is for simulating pop up behaviour in psynet demo tests
            return self.var.get("start_experiment_in_popup_window")
        elif hasattr(self.recruiter, "start_experiment_in_popup_window"):
            return self.recruiter.start_experiment_in_popup_window

        else:
            return False

    @property
    def description(self):
        return get_config().get("description")

    @property
    def variables_initial_values(self):
        for key, value in self.variables.items():
            assert key not in list(get_config().as_dict().keys()), (
                f"Variable {key} is a config variable and should solely be specified in the config.txt or in "
                "experiment.config but NOT as experiment variable."
            )
        return {**self._default_variables, **self.variables}

    @property
    def estimated_duration_in_minutes(self):
        return self.timeline.estimated_time_credit.get_max("time") / 60

    @property
    def estimated_reward_in_dollars(self):
        wage_per_hour = get_config().get("wage_per_hour")
        return round(
            self.timeline.estimated_time_credit.get_max(
                "reward",
                wage_per_hour=wage_per_hour,
            ),
            2,
        )

    def setup_experiment_variables(self):
        # Note: the ExperimentConfig must be set up first before we can set these variables.
        for key, value in self.variables_initial_values.items():
            self.var.set(key, value)

        db.session.commit()

    def process_timeline(self):
        for elt in self.timeline.all_elts:
            if isinstance(elt, DatabaseCheck):
                self.register_database_check(elt)
            if isinstance(elt, ParticipantFailRoutine):
                self.register_participant_fail_routine(elt)
            if isinstance(elt, RecruitmentCriterion):
                self.register_recruitment_criterion(elt)
            if isinstance(elt, Asset):
                elt.deposit_on_the_fly = False
                self.assets.stage(elt)
            if isinstance(elt, PreDeployRoutine):
                self.pre_deploy_routines.append(elt)
            if isinstance(elt, WebSocketElt) and elt.channel is not None:
                if not self._websocket_message_handlers:
                    # First WebSocketElt found: set the global channel so Dallinger
                    # automatically subscribes to dallinger_control on launch.
                    self.channel = WEBSOCKET_CHANNEL
                self._websocket_message_handlers.setdefault(elt.channel, []).append(
                    elt.handle_message
                )

    def send(self, raw_message):
        """Relay ``/chat`` WebSocket frames and record participant activity."""
        if isinstance(raw_message, str) and ":" in raw_message:
            _, message_string = raw_message.split(":", 1)
            try:
                payload = json.loads(message_string)
            except Exception:
                payload = None
            if isinstance(payload, dict) and (
                payload.get("sender")
                or payload.get("participant_id")
                or (
                    isinstance(payload.get("client"), dict)
                    and payload["client"].get("participant_id")
                )
            ):
                _record_participant_activity()
        return super().send(raw_message)

    def receive_message(
        self, message, channel_name=None, participant=None, node=None, receive_time=None
    ):
        """Dispatch incoming WebSocket messages to the ``WebSocketElt`` handlers
        for the given channel.

        This override is activated automatically when any ``WebSocketElt``
        instances are present in the timeline. Handlers are keyed by channel
        name, so each Elt only receives messages from its own channel.
        """
        for handler in self._websocket_message_handlers.get(channel_name, []):
            if handler.__self__.requires_checked_connection:
                logger.warning(
                    "Ignored a message on WebSocket channel %s that did not come "
                    "through /experiment-socket.",
                    channel_name,
                )
                continue
            handler(
                message,
                channel_name=channel_name,
                participant=participant,
                node=node,
                receive_time=receive_time,
                experiment=self,
            )

    def publish_to_participants(self, payload, participant_ids, scope=None):
        """Send a payload to specific participants' WebSocket connections.

        Behaves like Dallinger's
        :meth:`~dallinger.experiment.Experiment.publish_to_participants`, but
        refuses payloads whose ``type`` is one that PsyNet's own pages trust,
        such as ``"timeline_hold_wake"``. Wrap forwarded participant content
        in a message with your own fixed ``type`` instead of forwarding a
        participant's payload unchanged.

        Parameters
        ----------
        payload : object
            The JSON-serializable message to deliver.
        participant_ids : list of int or str, or int or str
            The participants to deliver to.
        scope : str or None
            Deliver only to connections that supplied this scope.

        Raises
        ------
        ValueError
            If ``payload`` is a dict whose ``type`` is reserved by PsyNet.
        """
        from .timeline_hold import RESERVED_DIRECT_MESSAGE_TYPES

        message_type = payload.get("type") if isinstance(payload, dict) else None
        if isinstance(message_type, str) and (
            message_type in RESERVED_DIRECT_MESSAGE_TYPES
        ):
            raise ValueError(
                f"Message type {message_type!r} is reserved for PsyNet's own "
                "directed messages."
            )
        super().publish_to_participants(payload, participant_ids, scope=scope)

    def accept_websocket_connection(self, participant_id, scope):
        """Accept a websocket connection only from one of the participant's own pages.

        PsyNet's pages send :attr:`~psynet.participant.Participant.websocket_scope`
        as the connection's scope. A live game's page adds a ``.``
        and a name for its connection, of up to 64 letters, digits and
        dots, since Dallinger's real-time engine tells a player's open pages
        apart by their scope. PsyNet's own messages to a participant go to
        the connections whose scope is the token alone.
        """
        participant = Participant.query.get(int(participant_id))
        if participant is None or not isinstance(scope, str):
            return False
        token, dot, name = scope.partition(".")
        if dot and not re.fullmatch(r"[A-Za-z0-9.]{1,64}", name):
            return False
        accepted = hmac.compare_digest(
            token.encode(), participant.websocket_scope.encode()
        )
        if accepted:
            _record_participant_activity()
        return accepted

    def handle_websocket_message(
        self,
        message,
        *,
        channel_name,
        participant_id=None,
        scope=None,
        receive_time=None,
    ):
        """Pass ``/experiment-socket`` messages to the channel's ``WebSocketElt`` handlers.

        Handlers with ``requires_checked_connection`` run here, on the web
        process holding the socket, with the participant the connection was
        checked for. If a channel has any such handler, its other handlers
        don't receive ``/experiment-socket`` messages. Messages on other
        channels go to ``receive_message`` as Dallinger's default does.
        """
        _record_participant_activity()
        handlers = [
            handler
            for handler in self._websocket_message_handlers.get(channel_name, [])
            if handler.__self__.requires_checked_connection
        ]
        if not handlers:
            return super().handle_websocket_message(
                message,
                channel_name=channel_name,
                participant_id=participant_id,
                scope=scope,
                receive_time=receive_time,
            )
        participant = Participant.query.get(int(participant_id))
        for handler in handlers:
            handler(
                message,
                channel_name=channel_name,
                participant=participant,
                node=None,
                receive_time=receive_time,
                experiment=self,
            )

    def pre_deploy(self, redeploying_from_archive=False, *, update=False):
        """Prepare the experiment for deployment, on the machine that launches it.

        Assets deposited during this method count as prepared before launch, so they are
        left out of ``psynet export``. Deposit assets from a ``PreDeployRoutine`` rather
        than from an override of this method.

        Parameters
        ----------
        redeploying_from_archive : bool
            Skip asset deposits and the database snapshot.
        update : bool
            Prepare only the image for an in-place SSH update. The running app
            keeps its database and assets, so chains, pre-deploy routines,
            asset deposits and the snapshot are skipped.
        """
        from .asset import _preparing_for_deployment

        with _preparing_for_deployment():
            self._pre_deploy(
                redeploying_from_archive=redeploying_from_archive, update=update
            )

    def _pre_deploy(self, redeploying_from_archive=False, update=False):
        """Run the deployment preparation steps; see :meth:`pre_deploy`."""
        self.update_deployment_id()
        if not update:
            self.setup_experiment_config()
            self.setup_experiment_variables()

        _write_pre_deploy_constant_registry()
        if update:
            return

        for module in self.timeline.modules.values():
            module.prepare_for_deployment(experiment=self)

        for routine in self.pre_deploy_routines:
            logger.info(f"Running pre-deployment routine '{routine.label}'...")
            call_function_with_context(
                routine.function, experiment=self, **routine.args
            )

        # Skip asset preparation and database snapshot when deploying from archive
        if not redeploying_from_archive:
            self.assets.prepare_for_deployment()
            self.create_database_snapshot()

    @classmethod
    def update_deployment_id(cls):
        """Record a new deployment ID, unless ``--update`` is keeping the running one."""
        if deployment_info.read_all().get("keep_deployment_id"):
            return
        deployment_id = cls.generate_deployment_id()
        deployment_info.write(deployment_id=deployment_id)

    @classmethod
    def generate_deployment_id(cls):
        mode = deployment_info.read("mode")
        local_id = deployment_info.read_all().get("local_id")
        id_ = local_id if local_id is not None else _deployment_label_slug(cls.label)
        id_ += (
            "__mode="
            + mode
            + "__launch="
            + datetime.now().strftime("%Y-%m-%d--%H-%M-%S")
        )
        return id_

    @classmethod
    def create_database_snapshot(cls):
        logger.info("Creating a database snapshot...")
        try:
            os.remove(database_template_path)
        except FileNotFoundError:
            pass
        with tempfile.TemporaryDirectory() as temp_dir:
            with working_directory(temp_dir):
                with suppress_stdout(), blocking_psycopg():
                    dallinger.data.export("app", local=True, scrub_pii=False)
            shutil.copyfile(
                os.path.join(temp_dir, "data", "app-data.zip"),
                database_template_path,
            )

    @classmethod
    def check_size(cls, *, heroku: bool = False):
        """Reject deployment plans that exceed the configured package limit."""
        from dallinger.utils import ExperimentFileSource

        from .package_size import get_exp_max_size_mb, package_size_limit_error

        # Megabytes of 10**6 bytes, matching Dallinger's own size check.
        size_in_mb = ExperimentFileSource(os.getcwd()).size / (1000**2)
        logger.info("Experiment deployment size: %.3f MB.", size_in_mb)
        max_size_in_mb = get_exp_max_size_mb(heroku=heroku)
        if size_in_mb > max_size_in_mb:
            raise RuntimeError(
                package_size_limit_error(size_in_mb, max_size_in_mb, heroku=heroku)
            )

    @classmethod
    def check_config(cls):
        config = get_config()

        cls.check_recruiter_support(config)
        cls.check_max_concurrent_participants_support(config)

        if not config.get("clock_on"):
            # We force the clock to be on because it grows the chains.
            raise RuntimeError(
                "PsyNet requires the clock process to be enabled; please set clock_on = true in the "
                + "'[Server]' section of the config.txt."
            )

        if config.get("disable_when_duration_exceeded"):
            raise RuntimeError(
                "PsyNet requires disable_when_duration_exceeded = False; please set disable_when_duration_exceeded = False "
                + " in the '[Recruitment strategy]' section of the config.txt."
            )

        title = config.get("title", None)
        if not title:
            raise RuntimeError(
                "The experiment needs a title, which recruiters show to "
                "participants. Set it in config.txt, for example "
                "'title = Pitch discrimination (Chrome browser, 10 minutes to complete)', "
                "or in Experiment.config."
            )
        n_char_title = len(title)
        if n_char_title > 128:
            raise RuntimeError(
                f"The maximum title length is 128 characters (current = {n_char_title}), please fix this in config.txt."
            )

        cls.check_base_payment(config)
        cls.check_stale_error_page_override()
        cls.check_stale_ad_page_override()
        cls.check_unused_dallinger_quality_checks()
        cls.check_stale_bonus_override()
        cls.check_live_games()
        PsyNetProlificRecruiterMixin.check_screen_out_config(config)

        parser = configparser.ConfigParser()
        parser.read("config.txt")
        config_txt = {}

        for section in parser.sections():
            config_txt.update(dict(parser.items(section)))

        for key in cls.config:
            if key in config_txt:
                raise ValueError(
                    f"Config variable {key} was registered both in config.txt and experiment.py. "
                    f"Please choose just one location."
                )

        cls._warn_about_overridden_experiment_config(config)

        if config.get("force_google_chrome"):
            logger.warning(
                "force_google_chrome is deprecated and will be removed in a future release. "
                "It still works, but consider migrating: use browser_capabilities for "
                "feature-specific requirements (e.g. microphone, screen_capture), or leave "
                "force_google_chrome unset to admit all modern browsers that support CSS :has()."
            )

    @classmethod
    def get_browser_capability_check(cls):
        """Return the module that screens participants' browsers.

        PsyNet inserts the returned module at the very start of the timeline,
        before any consent pages, when the experiment class is defined. The
        default checks
        :attr:`browser_capabilities` and returns ``None`` (no check) if that set
        is empty. Override this method to customize the check, or return
        ``None`` to place :class:`~psynet.prescreen.BrowserCapabilityCheck`
        in the timeline yourself.

        The insertion happens once per timeline, on the first experiment class
        that uses it, even if the timeline comes from a mixin. A subclass whose
        effective :attr:`browser_capabilities` or method differs from its
        parent's, for example through a second base class, must therefore
        define its own ``timeline``.

        Returns
        -------
        Module or None
            The browser-check module, or ``None`` to skip automatic insertion.
        """
        if not cls.browser_capabilities:
            return None
        from .prescreen import BrowserCapabilityCheck

        return BrowserCapabilityCheck(capabilities=cls.browser_capabilities)

    @classmethod
    def check_max_concurrent_participants_support(cls, config):
        """Reject participant limits for recruiters that send paid participants.

        Raises
        ------
        ValueError
            If the class sets an invalid ``max_concurrent_participants``.
        RuntimeError
            If the recruiter named in the configuration (ignoring the
            debug-mode stand-in) is missing, unknown or doesn't support
            participant limits.
        """
        limit = cls.variables.get("max_concurrent_participants")
        if not is_valid_participant_limit(limit):
            raise ValueError(
                "max_concurrent_participants must be a whole number of at least 0, "
                f"or None for no limit, not {limit!r}."
            )
        limits_participants = (
            limit is not None or cls.is_at_capacity is not Experiment.is_at_capacity
        )
        if not limits_participants:
            return
        # The named recruiter, not the debug-mode stand-in, decides: deploy
        # commands run this check while the config is still in debug mode.
        if not recruiter_supports_participant_limits(named_recruiter_class(config)):
            recruiter = config.get("recruiter", None)
            if not recruiter:
                raise RuntimeError(
                    "max_concurrent_participants and is_at_capacity need a named "
                    "recruiter that supports them: set recruiter = generic (or "
                    "hotair) in config.txt or Experiment.config."
                )
            raise RuntimeError(
                f"The {recruiter!r} recruiter doesn't support "
                "max_concurrent_participants or is_at_capacity: only generic and "
                "hotair do, because other recruiters send participants who have "
                "accepted a place and should not be kept waiting. Remove "
                "max_concurrent_participants from Experiment.variables (or set it "
                "to None) and remove any is_at_capacity override. With Prolific, "
                "limit simultaneous participants through initial_recruitment_size "
                "instead."
            )

    def is_at_capacity(self):
        """Return whether the study is too busy to admit a newcomer right now.

        While this returns ``True``, newcomers wait on the start page, which
        tells them that many people are taking part and retries every 20 to
        40 seconds. It is called before each new participant is created,
        including those retries, so keep it cheap; after it returns ``True``,
        each web process skips it for 2 seconds. Returning participants are
        never refused. Use it only for load: the waiting message and retries
        don't suit closing the study (for example outside certain hours).

        By default, the study is at capacity once the experiment variable
        ``max_concurrent_participants`` participants are active (see
        :func:`psynet.capacity.count_active_participants`). Because it is an
        experiment variable, the limit can change while the study runs, for
        example ``experiment.var.max_concurrent_participants = 80``. Override
        this method to measure load differently, for example to count
        participants as active for 30 minutes after their last page::

            from psynet.capacity import count_active_participants

            def is_at_capacity(self):
                limit = self.var.max_concurrent_participants
                return limit is not None and count_active_participants(1800) >= limit

        Only supported with the ``generic`` and ``hotair`` recruiters.

        Returns
        -------
        bool
        """
        limit = usable_participant_limit(
            self.var.get("max_concurrent_participants", None)
        )
        return limit is not None and count_active_participants() >= limit

    @staticmethod
    def check_recruiter_support(config):
        """Reject recruitment platforms that PsyNet no longer supports."""
        configured_recruiters = (
            config.get("recruiter", ""),
            config.get("recruiters", ""),
        )
        if any("mturk" in str(value).lower() for value in configured_recruiters):
            raise RuntimeError(
                "PsyNet no longer supports MTurk recruitment because AWS is "
                "closing the service on September 30, 2026. Use another "
                "recruiter such as Prolific, Lucid, or the Lab Recruiter."
            )
        recruiter_name = str(config.get("recruiter", "")).strip()
        try:
            recruiter_class = configured_recruiter_class(config)
        except NotImplementedError:
            recruiter_class = None
        unsupported = recruiter_class is not None and issubclass(
            recruiter_class, (BotRecruiter, MultiRecruiter)
        )
        recruiter = recruiter_name.lower().split(".")[-1]
        if unsupported or recruiter in {
            "bots",
            "botrecruiter",
            "multi",
            "multirecruiter",
        }:
            raise RuntimeError(
                "PsyNet does not support the Dallinger `bots` or `multi` "
                "recruiters. Use PsyNet's test commands for automated "
                "participants, and deploy each supported recruiter as a "
                "separate experiment."
            )

    @classmethod
    def _warn_about_overridden_experiment_config(cls, config):
        """
        Warn when values set in ``Experiment.config`` lose out to
        higher-priority configuration sources.

        Values set in experiment.py override ``~/.dallingerconfig``, but
        environment variables and runtime writes still take precedence over
        them. This is easy to miss and can lead to confusing behavior (e.g. a
        ``dashboard_user`` set in experiment.py being silently replaced by a
        stale environment variable), so we warn about it loudly at deployment
        time.
        """
        if not cls.config:
            return

        experiment_values = {
            key: value
            for key, value in cls.config_settings().items()
            if key in cls.config
        }

        for key, experiment_value in experiment_values.items():
            resolved_value = config.get(key, None)
            if resolved_value == experiment_value:
                continue
            source = _identify_config_override_source(key)
            if config.is_sensitive(key):
                details = ""
            else:
                details = (
                    f" (experiment.py sets {experiment_value!r}, "
                    f"but the resolved value is {resolved_value!r})"
                )
            logger.warning(
                f"Config variable '{key}' is set in experiment.py but overridden by "
                f"{source}{details}. Values set in experiment.py have lower priority than "
                "environment variables and runtime configuration writes."
            )

    @classmethod
    def _subclass_overridden_names(cls, *names):
        """Return ``names`` defined on subclasses before ``Experiment`` in the MRO."""
        found = []
        for klass in cls.__mro__:
            if klass is Experiment:
                break
            for name in names:
                if name in klass.__dict__ and name not in found:
                    found.append(name)
        return found

    @classmethod
    def check_stale_error_page_override(cls):
        """Fail fast when an experiment overrides a removed error-page hook."""
        stale = cls._subclass_overridden_names(
            "error_page_content",
            "error_page_content__prolific",
        )
        if stale:
            raise RuntimeError(
                f"Overriding `Experiment.{stale[0]}` is no longer supported. "
                "Override `error_page_presentation` on a custom recruiter "
                "class instead."
            )

    @classmethod
    def check_stale_ad_page_override(cls):
        """Fail fast when an experiment overrides removed Lab ad hooks."""
        stale = cls._subclass_overridden_names(
            "ad_requirements",
            "ad_payment_information",
        )
        if stale:
            raise RuntimeError(
                f"Overriding `Experiment.{stale[0]}` is no longer supported. "
                "Provide `templates/ad.html` to customize PsyNet's Lab ad page."
            )

    _UNUSED_DALLINGER_QUALITY_CHECKS = (
        "data_check",
        "attention_check",
        "data_check_failed",
        "attention_check_failed",
    )

    @classmethod
    def check_unused_dallinger_quality_checks(cls):
        """Reject experiment overrides of unused Dallinger quality-check hooks.

        PsyNet fails participants during the timeline (``fail()``,
        ``UnsuccessfulEndPage``) and does not call Dallinger's
        ``data_check`` / ``attention_check`` path, which would otherwise
        set ``bad_data`` / ``did_not_attend``.
        """
        overridden = cls._subclass_overridden_names(
            *cls._UNUSED_DALLINGER_QUALITY_CHECKS
        )
        if overridden:
            names = ", ".join(f"`{name}`" for name in overridden)
            raise RuntimeError(
                "PsyNet no longer uses Dallinger's "
                f"{names} hooks (they would set participant status to "
                "`bad_data` or `did_not_attend`). Fail participants during "
                "the timeline instead, for example with `fail()` or "
                "`UnsuccessfulEndPage`."
            )

    @classmethod
    def check_live_games(cls):
        """Fail fast on mistakes in the experiment's live games: two
        :class:`~psynet.live_game.PlayLiveGame` steps in the timeline with
        one id, which would share a wait, and bots that ``psynet test``
        would run one at a time, so that a group's bots never meet."""
        from .live_game import live_game_classes
        from .live_game.play import _LiveGameBarrier

        # Each barrier, by identity: the timeline's elements link back to the
        # barrier they were resolved from.
        barriers = {}
        for elt in cls.timeline.all_elts:
            barrier = (getattr(elt, "links", None) or {}).get("barrier")
            if isinstance(barrier, _LiveGameBarrier):
                barriers[id(barrier)] = barrier
        ids = [barrier.id for barrier in barriers.values()]
        repeated = sorted({id_ for id_ in ids if ids.count(id_) > 1})
        if repeated:
            raise RuntimeError(
                f"The timeline has more than one PlayLiveGame with the id "
                f"{repeated[0]!r}, so they would share one wait. Give each an "
                f"id_ of its own, such as id_={repeated[0] + '_main'!r}."
            )
        serial = cls.test_mode != "parallel" and not cls._subclass_overridden_names(
            "test_serial_run_bots"
        )
        if live_game_classes() and cls.test_n_bots > 1 and serial:
            raise RuntimeError(
                "The experiment plays live games, whose bots have to play "
                "together, but psynet test runs its bots one at a time. Set "
                'test_mode = "parallel", or drive the bots yourself in '
                "test_serial_run_bots."
            )

    @classmethod
    def check_stale_bonus_override(cls):
        """Fail fast when an experiment overrides removed payment methods.

        Payment amounts are decided by the recruiter's ``decide_payment``
        method; an ``Experiment.bonus`` or ``check_bonus`` override would be
        silently ignored.
        """
        overridden = cls._subclass_overridden_names("bonus", "check_bonus")
        if overridden:
            names = " and ".join(f"`{name}`" for name in overridden)
            raise RuntimeError(
                f"Overriding Experiment.{names} is no longer supported: "
                "PsyNet does not call these methods when paying participants. "
                "Customize payment amounts on the recruiter instead "
                "(see `decide_payment`, `platform_base_for`, and "
                "`total_owed`)."
            )

    @classmethod
    def check_base_payment(cls, config):
        if config.get("base_payment") > cls.max_allowed_base_payment:
            raise ValueError(
                f"Your experiment's `base_payment` exceeds the maximum allowed value of {cls.max_allowed_base_payment}!\n\n"
                "Check that you have the units right; for example, if your currency is dollars, then base payment "
                "should be specified in dollars, not cents. If you're sure you want this large base payment, "
                "then set `Experiment.max_allowed_base_payment` to a larger value in experiment.py."
            )

    @property
    def num_working_participants(self):
        return Participant.query.filter_by(status="working", failed=False).count()

    def recruit(self):
        # The local debug console shows a conclusion once, not again for every
        # participant who finishes, until it changes. Recruiting also ends the
        # repeats of Dallinger's "Recruitment closed." (its "recruitment" topic).
        topic = "psynet recruitment conclusion"
        if self.need_more_participants:
            logger.info(
                "Conclusion: recruiting another participant.",
                extra={"dallinger_console_topic": (topic, "recruitment")},
            )
            self.recruiter.recruit(n=1)
        else:
            logger.info(
                "Conclusion: no recruitment required.",
                extra={"dallinger_console_topic": topic},
            )
            self.recruiter.close_recruitment()

    @property
    def need_more_participants(self):
        if self.amount_spent() >= self.var.soft_max_experiment_payment:
            self.ensure_soft_max_experiment_payment_email_sent()
            return False

        need_more = False
        for i, criterion in enumerate(self.recruitment_criteria):
            logger.debug(
                "Evaluating recruitment criterion %i/%i...",
                i + 1,
                len(self.recruitment_criteria),
            )
            res = call_function(criterion.function, experiment=self)
            assert isinstance(res, bool)
            logger.debug(
                "Recruitment criterion %i/%i ('%s') %s",
                i + 1,
                len(self.recruitment_criteria),
                criterion.label,
                (
                    "returned True (more participants needed)."
                    if res
                    else "returned False (no more participants needed)."
                ),
            )
            if res:
                need_more = True
        return need_more

    @staticmethod
    def _is_standard_trial_maker_criterion(owner, fn) -> bool:
        """Return whether ``fn`` is an unmodified built-in ``TrialMaker`` criterion."""
        from .trial.main import TrialMaker

        if not isinstance(owner, TrialMaker):
            return False
        if getattr(fn, "__name__", None) != "selected_recruit_criterion":
            return False
        if (
            type(owner).selected_recruit_criterion
            is not TrialMaker.selected_recruit_criterion
        ):
            return False
        mode = getattr(owner, "recruit_mode", None)
        if mode not in TrialMaker.recruit_criteria:
            return False
        return owner.recruit_criteria.get(mode) is TrialMaker.recruit_criteria[mode]

    def _archive_remaining_participants_needed(self) -> int | None:
        """Return how many participants an archive redeploy still needs, if certain.

        Returns ``0`` when the restored database satisfies all recruitment
        criteria or has reached ``soft_max_experiment_payment``. Returns
        ``None`` when more participants may be needed but it isn't certain how
        many. That includes timelines with barriers, where a batch that is too
        small could leave participants waiting for partners.

        Restored ``working`` participants are not counted, because they were
        mid-session on the previous deployment and typically cannot finish on
        the new one.
        """
        if self.amount_spent() >= self.var.soft_max_experiment_payment:
            self.ensure_soft_max_experiment_payment_email_sent()
            return 0

        if type(self).need_more_participants is not Experiment.need_more_participants:
            # The override decides, so don't run criteria it may bypass.
            return None if self.need_more_participants else 0

        needed = []
        for criterion in self.recruitment_criteria:
            owner = getattr(criterion.function, "__self__", None)
            if self._is_standard_trial_maker_criterion(owner, criterion.function):
                if owner.recruit_mode is not None:
                    needed.append(owner._n_participants_needed())
            else:
                need_more = call_function(criterion.function, experiment=self)
                assert isinstance(need_more, bool)
                needed.append(None if need_more else 0)

        if not needed:
            return None
        if set(needed) == {0}:
            return 0
        if None in needed or self.timeline.has_barriers:
            return None
        return max(needed)

    def _archive_initial_recruitment_size(self) -> int:
        """Return the first batch size for an archive redeploy.

        This is ``initial_recruitment_size``, or the remaining need if that is
        certain and smaller. It is ``0`` when nobody is needed.
        """
        configured = self.initial_recruitment_size
        if configured <= 0:
            return 0

        remaining = self._archive_remaining_participants_needed()
        if remaining is None:
            return configured

        return min(configured, remaining)

    def _adjust_initial_recruitment_size_for_archive(self) -> None:
        """Adjust ``initial_recruitment_size`` on this launch after an archive restore."""
        configured = self.initial_recruitment_size
        adjusted = self._archive_initial_recruitment_size()
        self.initial_recruitment_size = adjusted
        if adjusted == 0 and configured > 0:
            logger.info(
                "Redeploying from archive: experiment needs no more participants; "
                "skipping initial recruitment (configured initial_recruitment_size=%i).",
                configured,
            )
        elif adjusted < configured:
            logger.info(
                "Redeploying from archive: reducing initial_recruitment_size from %i to %i "
                "based on restored database state.",
                configured,
                adjusted,
            )
        else:
            logger.info(
                "Redeploying from archive: keeping initial_recruitment_size=%i.",
                configured,
            )

    def ensure_hard_max_experiment_payment_email_sent(self):
        if not self.var.hard_max_experiment_payment_email_sent:
            self.send_email_hard_max_payment_reached()
            self.var.hard_max_experiment_payment_email_sent = True

    def send_email_hard_max_payment_reached(self):
        config = get_config()
        template = """Dear experimenter,

            This is an automated email from PsyNet. You are receiving this email because
            the total amount spent in the experiment has reached the HARD maximum of ${hard_max_experiment_payment}.
            Further bonuses are clipped to remaining room under that cap (or
            not paid if the remainder is below $0.01). The decided amount is
            stored as ``planned_bonus`` with bonus status ``capped``.

            The application id is: {app_id}

            To see the logs, use the command "dallinger logs --app {app_id}"
            To pause the app, use the command "dallinger hibernate --app {app_id}"
            To destroy the app, use the command "dallinger destroy --app {app_id}"

            The PsyNet developers.
            """
        message = {
            "subject": "HARD maximum experiment payment reached.",
            "body": template.format(
                hard_max_experiment_payment=self.var.hard_max_experiment_payment,
                app_id=config.get("id"),
            ),
        }
        logger.info(
            f"HARD maximum experiment payment "
            f"of ${self.var.hard_max_experiment_payment} reached!"
        )
        try:
            admin_notifier(config).send(**message)
        except SMTPAuthenticationError as e:
            logger.error(
                f"SMTPAuthenticationError sending 'hard_max_experiment_payment' reached email: {e}"
            )
        except Exception as e:
            logger.error(
                f"Unknown error sending 'hard_max_experiment_payment' reached email: {e}"
            )

    def ensure_soft_max_experiment_payment_email_sent(self):
        if not self.var.soft_max_experiment_payment_email_sent:
            self.send_email_soft_max_payment_reached()
            self.var.soft_max_experiment_payment_email_sent = True

    def send_email_soft_max_payment_reached(self):
        config = get_config()
        template = """Dear experimenter,

            This is an automated email from PsyNet. You are receiving this email because
            the total amount spent in the experiment has reached the soft maximum of ${soft_max_experiment_payment}.
            Recruitment ended.

            The application id is: {app_id}

            To see the logs, use the command "dallinger logs --app {app_id}"
            To pause the app, use the command "dallinger hibernate --app {app_id}"
            To destroy the app, use the command "dallinger destroy --app {app_id}"

            The PsyNet developers.
            """
        message = {
            "subject": "Soft maximum experiment payment reached.",
            "body": template.format(
                soft_max_experiment_payment=self.var.soft_max_experiment_payment,
                app_id=config.get("id"),
            ),
        }
        logger.info(
            f"Recruitment ended. Maximum experiment payment "
            f"of ${self.var.soft_max_experiment_payment} reached!"
        )
        try:
            admin_notifier(config).send(**message)
        except SMTPAuthenticationError as e:
            logger.error(
                f"SMTPAuthenticationError sending 'soft_max_experiment_payment' reached email: {e}"
            )
        except Exception as e:
            logger.error(
                f"Unknown error sending 'soft_max_experiment_payment' reached email: {e}"
            )

    def is_complete(self):
        """Report whether the experiment has finished, as shown by ``/summary``.

        ``psynet debug local --legacy`` stops itself once this returns
        ``True``. Performance tests set ``PSYNET_PERFORMANCE_TEST=1`` to keep
        the server alive between bots, which arrive outside recruitment.
        """
        if os.environ.get("PSYNET_PERFORMANCE_TEST") == "1":
            return False
        return (not self.need_more_participants) and self.num_working_participants == 0

    def assignment_abandoned(self, participant):
        self._handle_premature_exit(participant, "assignment_abandoned")

    def assignment_returned(self, participant):
        self._handle_premature_exit(participant, "assignment_returned")

    def assignment_reassigned(self, participant):
        self._handle_premature_exit(participant, "assignment_reassigned")

    def _handle_premature_exit(self, participant, cause_tag):
        """Fail a still-working participant after a recruiter exit event.

        Recruiter abandonment, return, and reassignment are premature exits.
        See :doc:`/code/trials/participant_and_trial_failure`.
        """
        if participant.complete:
            logger.info(
                "Ignoring recruiter event %s for participant %i; they already completed.",
                cause_tag,
                participant.id,
            )
            return

        if participant.failed:
            participant.append_failure_tags(cause_tag)
            return

        participant.append_failure_tags(cause_tag, "premature_exit")
        participant.fail()

    def fail_participant(self, participant):
        """Fail a participant using PsyNet's participant-failure contract.

        This Dallinger compatibility shim calls
        :meth:`~psynet.participant.Participant.fail` and does not fail owned
        nodes. Do not override it; PsyNet rejects subclasses that do.
        Recruiter premature-exit handling stays on
        :meth:`_handle_premature_exit`.
        """
        participant.fail()

    def data_check_failed(self, participant):
        """Ignore Dallinger's post-submission data check.

        PsyNet quality screening happens during the timeline via
        :meth:`~psynet.trial.main.TrialMaker.performance_check`. Dallinger's
        ``data_check`` runs after the participant has already submitted.
        To fail a participant after they have finished, call
        :meth:`~psynet.participant.Participant.fail`.
        """
        self._warn_unsupported_dallinger_submission_check("data_check", participant)

    def attention_check_failed(self, participant):
        """Ignore Dallinger's post-submission attention check.

        See :meth:`data_check_failed`.
        """
        self._warn_unsupported_dallinger_submission_check(
            "attention_check", participant
        )

    def _warn_unsupported_dallinger_submission_check(self, hook_name, participant):
        logger.warning(
            "PsyNet does not use Dallinger's %s hook for participant %i. "
            "That check runs after the participant has already submitted. "
            "Use TrialMaker.performance_check for in-experiment quality "
            "screening, or Participant.fail() to fail someone after they "
            "have finished. This method does not fail the participant or "
            "their nodes.",
            hook_name,
            participant.id,
        )

    def bonus(self, participant):
        raise NotImplementedError(
            "Experiment.bonus is no longer used. Payment amounts are decided "
            "by the recruiter's decide_payment method."
        )

    def decide_and_record_payment(self, participant) -> exit_domain.PaymentDecision:
        """Decide how the participant should be paid and write it to the ledger."""
        recruiter = participant.recruiter
        decision = recruiter.decide_payment(participant, experiment=self)
        recruiter.record_payment(participant, decision)
        return decision

    def _record_platform_base_refused(self, participant, decision) -> None:
        """Flag a decided platform base that the platform refused to pay.

        ``record_payment`` writes the decided base before the platform is
        asked to pay it, so without this flag a refused study base (for
        example a failed Prolific ``COMPLETE``) leaves a participant who
        looks fully paid. The recorded base stays reserved, because the
        money is still owed. PsyNet retries the native completion on the
        existing recruiter check and does not pay the missing base as a
        bonus: the study reward is the platform's to pay.
        """
        record_platform_base_unpaid(
            participant,
            f"The recruitment platform did not pay the decided study base of "
            f"{decision.platform_base}, so the recorded base above is owed "
            f"rather than paid.",
        )
        logger.error(
            "Platform refused the study base of %s for participant %s "
            "(assignment %s); flagged as unpaid for the Participants dashboard.",
            decision.platform_base,
            participant.id,
            participant.assignment_id,
        )

    def commit_payment_state(self):
        """Persist claimed payment fields so a crash cannot replay a POST.

        Recruiters call this just before posting a payment. Like any commit,
        it raises inside timeline steps, so payments made from experiment
        code belong in an ``AsyncCodeBlock``.
        """
        _commit_external_call_state()

    def _lock_participant_for_payment(self, participant):
        """Reload the participant row with ``FOR UPDATE`` for the pay claim.

        Isolated tests stub this to return the in-memory participant.
        """
        participant_id = getattr(participant, "id", None)
        if participant_id is None:
            return participant
        return type(self).get_participant_from_participant_id(
            int(participant_id), for_update=True
        )

    def clip_bonus_for_spend_caps(
        self, participant, bonus: float, *, record: bool = True
    ) -> tuple[float, bool]:
        """Return ``(payable, hard_capped)`` after experiment spend caps.

        ``hard_capped`` is True when ``hard_max_experiment_payment`` reduced
        the payout. This method does not use ``bonus_status`` as the clip
        signal; ``record=True`` still writes ``planned_bonus`` and sends cap
        emails, but does not set ``capped`` (settlement happens after the
        transfer claim). ``record=False`` is for dashboard Pay, which must
        not settle the participant before the POST.

        The hard cap is evaluated per payout against current
        ``amount_spent()``; it is not latched after the first clip.
        Concurrent payouts can each see the same remainder and together
        spend past the cap. Soft experiment spend limits are enforced
        when recruiting (``need_more_participants``), not here.
        In-progress participants already reserve their study base inside
        ``amount_spent()``; see that method rather than adding a separate
        outstanding-base term here.
        """
        if bonus <= 0:
            return 0.0, False

        decided = bonus
        hard_capped = False
        room = round(self.var.hard_max_experiment_payment - self.amount_spent(), 2)
        if decided > room:
            hard_capped = True
            clipped = round(max(0.0, room), 2)
            if record:
                participant.planned_bonus = decided
                self.ensure_hard_max_experiment_payment_email_sent()
                logger.warning(
                    "Clipping bonus of %s to %s for participant %s: experiment "
                    "spend would exceed hard_max_experiment_payment (%s).",
                    decided,
                    clipped,
                    participant.id,
                    self.var.hard_max_experiment_payment,
                )
            bonus = clipped
            if bonus <= 0:
                return 0.0, True

        already_paid = participant.amount_paid()
        max_payment = self.var.max_participant_payment
        if already_paid + bonus > max_payment:
            reduced = round(max(0.0, max_payment - already_paid), 2)
            if record:
                participant.send_email_max_payment_reached(self, decided, reduced)
            return reduced, hard_capped
        return bonus, hard_capped

    def apply_payment_caps(self, participant, bonus: float) -> float:
        """Return the bonus that may actually be transferred after spend caps.

        If paying ``bonus`` would exceed ``hard_max_experiment_payment``, the
        payout is clipped to remaining room (or ``0`` if none).
        ``planned_bonus`` stays the decided amount and the experimenter is
        emailed once. ``bonus_status`` is not set here; the caller settles
        ``capped`` after the transfer claim. If it would exceed
        ``max_participant_payment``, the bonus is reduced to the remaining
        room under that cap without using ``capped`` unless the hard cap
        already reduced it.
        """
        payable, _hard_capped = self.clip_bonus_for_spend_caps(
            participant, bonus, record=True
        )
        return payable

    def pay_decided_bonus(self, participant, decision, *, reason=None) -> bool:
        """Report the outcome and transfer any bonus after spend-cap checks.

        Returns True if the outcome for this participant is finished
        (reported, paid, capped, or already settled). Returns False if the
        platform rejected the report/transfer or a previous attempt already
        failed. PsyNet calls ``report_submission_outcome`` at most once
        automatically. The participant row is locked, then the attempt is
        claimed by setting ``bonus_status = unconfirmed``, ``planned_bonus``,
        and a last-attempt placeholder before the recruiter call, so a later
        replay will not report or pay again. ``unconfirmed`` skips a second
        automatic POST even on local recruiters. The default skips sub-cent
        bonuses and delegates real transfers to ``reward_bonus``; recruiters
        with ``reports_zero_outcomes`` can report every amount. Sub-cent
        bonuses for other recruiters settle locally without claiming
        ``unconfirmed``. A failed call stays unconfirmed and asks the
        experimenter to review on the Participants dashboard.
        A hard-cap clip keeps ``planned_bonus`` as the decided amount and
        finishes as ``capped`` even when a remainder was sent.

        Does not re-apply caps or send emails when already settled. Raises
        wherever ``_check_external_call_allowed`` does (timeline steps,
        savepoints, rendering), even when there is nothing to pay.
        """
        _check_external_call_allowed()
        participant = self._lock_participant_for_payment(participant)
        if bonus_is_settled(participant):
            logger.info(
                "Bonus will NOT be paid, since participant %s already has "
                "bonus_status=%s (bonus=%s).",
                participant.id,
                participant.bonus_status,
                participant.bonus,
            )
            return True
        if bonus_transfer_already_claimed(participant):
            logger.warning(
                "Bonus will NOT be paid automatically, since participant %s "
                "already has an unconfirmed planned bonus (planned_bonus=%s).",
                participant.id,
                participant.planned_bonus,
            )
            return False
        if participant.bonus is not None:
            logger.info(
                "Bonus will NOT be paid, since participant %s already has "
                "a recorded bonus of %s.",
                participant.id,
                participant.bonus,
            )
            participant.bonus_status = BONUS_STATUS_SUCCESS
            if not (participant.planned_bonus or 0.0):
                participant.planned_bonus = participant.bonus
            return True

        bonus, hard_capped = self.clip_bonus_for_spend_caps(
            participant, decision.bonus, record=True
        )
        bonus = round(bonus, 2)
        planned = participant.planned_bonus if hard_capped else bonus
        reports_zero = getattr(
            type(participant.recruiter), "reports_zero_outcomes", False
        )
        if bonus < 0.01 and not reports_zero:
            participant.planned_bonus = planned
            self._record_payment_outcome_success(
                participant,
                bonus,
                bonus_status=(
                    BONUS_STATUS_CAPPED if hard_capped else BONUS_STATUS_SUCCESS
                ),
                record_delivered=False,
            )
            return True

        # Claim the single automatic platform outcome report and commit it
        # before calling the recruiter, so a crash after a successful POST
        # cannot look like not_due_yet and report or pay twice.
        participant.bonus_status = BONUS_STATUS_UNCONFIRMED
        participant.planned_bonus = planned
        record_bonus_attempt_detail(participant, NO_BONUS_ATTEMPT_RESULT)
        self.commit_payment_state()
        logger.info(
            "Reporting participant %s's outcome to the recruiter (bonus %s).",
            participant.id,
            bonus,
        )
        transferred = participant.recruiter.report_submission_outcome(
            participant,
            bonus,
            self.bonus_reason() if reason is None else reason,
        )
        if transferred is False:
            logger.error(
                "Payment outcome report failed for participant %s; leaving payment "
                "unconfirmed for manual review.",
                participant.id,
            )
            self._notify_payment_outcome_failed(participant, bonus)
            return False

        self._record_payment_outcome_success(
            participant,
            bonus,
            bonus_status=BONUS_STATUS_CAPPED if hard_capped else BONUS_STATUS_SUCCESS,
            record_delivered=bonus >= 0.01,
        )
        return True

    def _record_payment_outcome_success(
        self,
        participant,
        amount: float,
        *,
        bonus_status=BONUS_STATUS_SUCCESS,
        record_delivered=True,
    ) -> None:
        """Record a successful outcome report and any delivered bonus."""
        if record_delivered:
            participant.bonus = amount
        if not (participant.planned_bonus or 0.0):
            participant.planned_bonus = amount
        participant.bonus_status = bonus_status
        participant.bonus_attempt_detail = None

    def pay_review_bonus(self, participant) -> tuple[str, str]:
        """Poll the platform, then retry the remaining payment outcome.

        Re-applies spend caps to ``planned_bonus`` (the decided amount).
        If the platform already reports at least that payable remainder,
        record it and skip the POST. Otherwise POST ``payable - apparent``,
        not the full decided amount. Automatic submission-complete still
        posts at most once; this is the human-gated extra attempt.

        Reloads the participant with ``FOR UPDATE`` and does not commit
        before the platform call, so a second overlapping Pay blocks on
        the row (or is refused if this request already claimed the retry).
        Committing first would drop that lock while status is still
        ``unconfirmed`` and allow two POSTs.
        """
        participant = self._lock_participant_for_payment(participant)
        if not bonus_needs_review(participant):
            return (
                "warning",
                f"Participant {participant.id} is not flagged for payment review.",
            )
        if review_bonus_pay_in_progress(participant):
            return (
                "warning",
                f"A bonus payment is already in progress for participant "
                f"{participant.id}.",
            )
        planned = round(float(participant.planned_bonus or 0.0), 2)
        payable, hard_capped = self.clip_bonus_for_spend_caps(
            participant, planned, record=False
        )
        payable = round(payable, 2)
        settled_status = BONUS_STATUS_CAPPED if hard_capped else BONUS_STATUS_SUCCESS
        recruiter = participant.recruiter
        can_report = recruiter.can_report_apparent_bonus()
        apparent = recruiter.apparent_bonus_paid(participant) if can_report else None
        if can_report and apparent is None:
            return (
                "warning",
                f"Could not read the platform bonus for participant "
                f"{participant.id}. Try again in a moment.",
            )
        already = 0.0 if apparent is None else round(float(apparent), 2)
        accounted = round(min(already, payable), 2)
        if can_report and already + 1e-9 >= payable:
            self._record_payment_outcome_success(
                participant, accounted, bonus_status=settled_status
            )
            return (
                "success",
                f"Platform already reports {already:.2f} paid for "
                f"participant {participant.id}; recorded without posting.",
            )
        to_post = round(max(0.0, payable - already), 2)
        reports_zero = getattr(type(recruiter), "reports_zero_outcomes", False)
        if to_post < 0.01 and not reports_zero:
            self._record_payment_outcome_success(
                participant, accounted, bonus_status=settled_status
            )
            return (
                "success",
                f"No remaining bonus to post for participant {participant.id}.",
            )
        logger.info(
            "Dashboard retry: reporting participant %s's outcome to the recruiter "
            "(bonus %s).",
            participant.id,
            to_post,
        )
        record_bonus_attempt_detail(participant, BONUS_PAY_IN_PROGRESS)
        transferred = recruiter.report_submission_outcome(
            participant, to_post, self.bonus_reason()
        )
        if transferred is False:
            if review_bonus_pay_in_progress(participant):
                record_bonus_attempt_detail(participant, NO_BONUS_ATTEMPT_RESULT)
            return (
                "danger",
                f"Payment outcome POST failed for participant {participant.id}. "
                "Check the platform, then try again if it still looks unpaid.",
            )
        delivered = round(min(already + to_post, payable), 2)
        self._record_payment_outcome_success(
            participant,
            delivered,
            bonus_status=settled_status,
            record_delivered=delivered >= 0.01,
        )
        return (
            "success",
            f"Posted bonus of {to_post:.2f} for participant {participant.id}.",
        )

    def dismiss_review_bonus(self, participant) -> tuple[str, str]:
        """Clear payment review without posting a bonus.

        Marks bonus status dismissed so a later submission-complete replay
        will not POST. ``planned_bonus`` and ``bonus_attempt_detail`` are
        kept as a record of the skipped amount and last pay attempt.
        """
        if not bonus_needs_review(participant):
            return (
                "warning",
                f"Participant {participant.id} is not flagged for payment review.",
            )
        participant.bonus_status = BONUS_STATUS_DISMISSED
        logger.info(
            "Dismissed payment review for participant %s without posting "
            "(planned_bonus=%s).",
            participant.id,
            participant.planned_bonus,
        )
        return (
            "success",
            f"Dismissed payment review for participant {participant.id} "
            "without posting a bonus.",
        )

    def _notify_payment_outcome_failed(self, participant, bonus: float) -> None:
        message = (
            f"Payment outcome report failed for participant {participant.id} "
            f"(assignment {participant.assignment_id}, worker "
            f"{participant.worker_id}). PsyNet will not retry automatically. "
            f"Please open this participant on the Participants dashboard "
            f"(listed under Needs payment review). Compare PsyNet and "
            f"platform status there, then pay {bonus} or dismiss. "
            "bonus_status is unconfirmed."
        )
        logger.error(message)
        try:
            self.notifier.notify(message)
        except Exception:
            logger.exception(
                "Failed to notify experimenter about a bonus transfer "
                "failure for participant %s.",
                participant.id,
            )

    def recruiter_exit_info(self, participant):
        """Ask the recruiter which completion-code type to use for this
        participant's exit URL. Returning ``None`` selects the recruiter's
        default code.

        The code actually issued is stored on
        ``participant.issued_completion_code_type`` so later payment
        decisions and the Prolific ``COMPLETE`` call match what the
        platform should pay, even if the participant is failed afterwards.
        """
        exit_code_type = getattr(participant.recruiter, "exit_code_type", None)
        if exit_code_type is None:
            return None
        code_type = exit_code_type(participant)
        issued = code_type
        if issued is None:
            issued = getattr(participant.recruiter, "default_code_type", None)
        participant.issued_completion_code_type = issued
        self.commit_payment_state()
        return code_type

    def check_recruiter_exit(self, participant):
        """Refuse ``/recruiter-exit`` unless its ``unique_id`` is the participant's.

        An experiment that overrides this method must return the result of
        ``super().check_recruiter_exit(participant)`` whenever it would
        otherwise return ``None``.
        """
        if _request_carries_unique_id(participant):
            return None
        response = make_response(self.error_page())
        response.status_code = 403
        return response

    def check_worker_status(self, participant):
        """Refuse ``/worker_complete`` and ``/worker_failed`` unless their ``unique_id`` is the participant's.

        Dallinger also calls this from ``/handle-error``, which then still
        records the error report but doesn't complete the participant.

        An experiment that overrides this method must return the result of
        ``super().check_worker_status(participant)`` whenever it would
        otherwise return ``None``.
        """
        if _request_carries_unique_id(participant):
            return None
        return error_response(
            error_type=f"{request.path}: unique_id is missing or wrong",
            status=403,
        )

    def on_recruiter_submission_complete(self, participant, event):
        """Record payment fields, complete or approve on the platform, pay the bonus, and recruit.

        PsyNet owns this handler rather than calling Dallinger's
        implementation. Status and platform base are always re-recorded
        (so a Prolific listener replay that reset status to ``submitted``
        is restored). ``bonus_status`` skips a repeat money transfer:
        PsyNet posts a bonus at most once. Recruitment still runs if the
        first bonus transfer fails; a later replay does not recruit again.
        Opening an unconfirmed person polls the platform into
        the participant table and offers Pay bonus or Dismiss.
        If the platform refuses the decided study base, that is flagged on
        the participant so they do not silently look fully paid.
        Dallinger's unused ``data_check`` / ``attention_check`` hooks are
        not run.
        """
        participant = self._lock_participant_for_payment(participant)
        if participant.status not in (
            "submitted",
            "approved",
            "screened_out",
            "returned",
        ):
            logger.warning(
                "Called with unexpected participant status! "
                "participant ID: %s, status: %s, recruiter: %s",
                participant.id,
                participant.status,
                participant.recruiter.nickname,
            )
            return

        if participant.end_time is None:
            timestamp = None if event is None else event.get("timestamp")
            if timestamp is not None:
                participant.end_time = timestamp

        already_handled = bonus_transfer_already_claimed(participant)
        issue_unsuccessful = getattr(
            participant.recruiter, "issue_unsuccessful_completion_code", None
        )
        if issue_unsuccessful is not None:
            issue_unsuccessful(participant)
        decision = self.decide_and_record_payment(participant)
        platform_base_paid = participant.recruiter.approve_hit(
            participant.assignment_id
        )
        if platform_base_paid is False:
            self._record_platform_base_refused(participant, decision)
        if not self.pay_decided_bonus(participant, decision):
            if already_handled:
                logger.error(
                    "Bonus transfer remains unconfirmed for participant %s; "
                    "skipping a second recruitment pass.",
                    participant.id,
                )
            else:
                logger.error(
                    "Payment outcome report failed for participant %s; continuing "
                    "recruitment and leaving payment for manual review.",
                    participant.id,
                )
        if already_handled:
            return
        self.submission_successful(participant=participant)
        self.recruit()

    @property
    def show_reward(self) -> bool:
        """Whether participants are shown their accumulated reward.

        The ``show_reward`` config variable wins when the experiment sets it.
        Otherwise the recruiter decides, through
        :attr:`~psynet.recruiters.PsyNetRecruiterMixin.shows_reward_by_default`:
        recruiters that pay through a platform show the reward, while local and
        generic recruitment does not, since PsyNet cannot pay anyone there.

        This is the only place that decision is made; the footer, the progress
        endpoint, and the debrief page all read it.
        """
        explicit = get_config().get("show_reward", None)
        if explicit is not None:
            return explicit
        return self.recruiter_class.shows_reward_by_default

    @property
    def recruiter_class(self):
        """Return the recruiter's class without building a recruiter.

        Dallinger routes create a new experiment object for every request, so
        instantiating ``self.recruiter`` just to check its type is expensive.
        """
        if "recruiter" in self.__dict__:
            return type(self.__dict__["recruiter"])
        return configured_recruiter_class()

    def with_lucid_recruitment(self):
        """Return whether participants are recruited through Lucid."""
        recruiter_class = self.recruiter_class
        return recruiter_class is not None and issubclass(
            recruiter_class, BaseLucidRecruiter
        )

    def with_prolific_recruitment(self):
        """Return whether participants are recruited through Prolific."""
        recruiter_class = self.recruiter_class
        return recruiter_class is not None and issubclass(
            recruiter_class, ProlificRecruiter
        )

    def _approved_payload(self, participant, page):
        return {
            "submission": "approved",
            "page": page.__json__(participant),
        }

    @staticmethod
    def _stale_page_payload():
        _p = get_translator(context=True)
        return {
            "submission": "rejected",
            "stale_page": True,
            "message": _p(
                "timeline_problem",
                "Synchronization problem detected. "
                "Are you running the same experiment in multiple browser tabs? "
                "Please close all other tabs and refresh the page.",
            ),
        }

    def process_response(
        self,
        participant_id,
        raw_answer,
        blobs,
        metadata,
        page_uuid,
        client_ip_address,
        answer=NoArgumentProvided,
        *,
        timeline_hold_resume=False,
        interrupted=False,
        back=False,
    ):
        """Advance the participant after one ``/response`` write.

        Parameters
        ----------
        back : bool
            Set by the Back button: instead of answering the page, the
            participant goes back to the page before it (see
            ``show_back_button`` on :class:`~psynet.timeline.Page`).
            Keyword-only.
        interrupted : bool
            Set by a barrier's waiting page that ends because the participant
            was released (see ``release_grace`` on
            :class:`~psynet.sync.Barrier`). The page is then not validated and
            its answer is not saved. If the participant has not been released,
            the submission is rejected without a message, so the page keeps
            waiting. Keyword-only.
        timeline_hold_resume : bool
            If True, a still-waiting overlay check does not take ``FOR UPDATE``
            so last-arrival can still lock waiters with ``NOWAIT``. A resume
            that will advance locks the participant with ``NOWAIT`` so it
            cannot sit in ``lock_timeout`` behind that GET. A submitted
            ``page_uuid`` that still matches this participant's hold record is
            a catch-up after a partner already advanced the waiter, for both
            hold-resume and ordinary submits, including leftover overlays
            already on a later hold. Keyword-only; overrides should accept
            ``**kwargs`` or this argument.
        """
        _p = get_translator(context=True)
        logger.debug(
            f"Received a response from participant {participant_id} on page {page_uuid}."
        )
        # Ordinary Next submits wait up to ``timeline_lock_timeout_seconds``.
        # Hold-resume that will write uses ``NOWAIT`` so it cannot freeze a
        # worker behind last-arrival. A still-waiting overlay check skips the
        # row lock entirely: keeping it would fail last-arrival's waiter
        # ``NOWAIT`` query for the whole group.
        query = self._participant_request_query()
        if timeline_hold_resume:
            participant = query.populate_existing().get(participant_id)
        else:
            participant = _lock_and_load_participant(query, participant_id)
        if participant is None:
            return ResponseResult(
                payload={"submission": "rejected"},
                flask_response=Experiment._unknown_participant_response(),
            )

        if answer is not NoArgumentProvided and not isinstance(participant, Bot):
            raise ValueError(
                "Only bots are permitted to submit formatted answers directly "
                "instead of raw answers."
            )

        try:
            metadata = dict(metadata or {})
            recovery_secret = metadata.pop("recording_recovery_secret", None)
            # Use Experiment. so mocked experiment instances still run this
            # guard. Skip-page recovery leaves the trial cursor in place, so
            # a second tab must not keep advancing after the plan is committed.
            if Experiment._skipped_error_recovery_should_render_error_page(
                self, participant
            ):
                return ResponseResult(
                    payload={
                        "submission": "rejected",
                        "message": _p(
                            "timeline_problem",
                            "This session has already ended. Please reload the page.",
                        ),
                    }
                )
            if timeline_hold_resume:
                still_waiting = self._unready_hold_resume_result(participant, page_uuid)
                if still_waiting is not None:
                    return still_waiting
                participant = _lock_and_load_participant(
                    self._participant_request_query(), participant_id, nowait=True
                )
            from .media_upload import _expire_participant_recordings

            _expire_participant_recordings(participant.id)
            if not isinstance(participant, Bot) and page_uuid == participant.page_uuid:
                participant.client_ip_address = client_ip_address
            if recovery_secret is not None and not timeline_hold_resume:
                from .media_upload import _recover_recording_receipt

                recovered = _recover_recording_receipt(
                    participant, page_uuid, recovery_secret
                )
                if recovered is False:
                    return ResponseResult(
                        payload={
                            "submission": "rejected",
                            "message": "This recording submission has already been accepted. Please reload the page.",
                        }
                    )
                if recovered is not None:
                    from .media_upload import _utcnow

                    # Lifetime caps stay as originally issued; the current
                    # server time lets the browser compute what remains of them.
                    recovered["recording_upload_server_time"] = (
                        _utcnow().isoformat() + "Z"
                    )
                    page = self.timeline.get_current_elt(self, participant)
                    # Render the current successor through the normal read-only
                    # phase, without processing or advancing the answer again.
                    recovered["page"] = page.__json__(participant)
                    return ResponseResult(payload=recovered, page=page)
            if Experiment._pending_redirect_replaces_open_page(participant):
                if page_uuid != participant.page_uuid and not (
                    Experiment._settle_stale_hold(participant, page_uuid)
                ):
                    return ResponseResult(payload=self._stale_page_payload())
                self.timeline.advance_page(self, participant)
                page = self._advance_past_ready_holds(
                    participant, self.timeline.get_current_elt(self, participant)
                )
                return ResponseResult(
                    payload=self._approved_payload(participant, page),
                    page=page,
                )
            event = self.timeline.get_current_elt(self, participant)
            if page_uuid != participant.page_uuid:
                page = self._page_for_stale_hold_resume(
                    participant,
                    page_uuid,
                    event,
                )
                if page is not None:
                    return ResponseResult(
                        payload=self._approved_payload(participant, page),
                        page=page,
                    )
                return ResponseResult(payload=self._stale_page_payload())
            if back:
                if self.timeline._page_to_go_back_to(participant, event) is None:
                    return ResponseResult(payload=self._stale_page_payload())
                page = self.timeline.go_back(self, participant)
                return ResponseResult(
                    payload=self._approved_payload(participant, page), page=page
                )
            if _is_timeline_hold(event):
                should_resume = event.prepare_resume_if_ready(self, participant)
                event.account_wait(participant, settle=should_resume)
                if should_resume:
                    from .timeline_hold import holding_next_hold_catchup

                    participant.inc_progress(event.time_estimate)
                    with holding_next_hold_catchup():
                        self.timeline.advance_page(self, participant)
                        page = self.timeline.get_current_elt(self, participant)
                    page = self._advance_past_ready_holds(participant, page)
                else:
                    page = event
                return ResponseResult(
                    payload=self._approved_payload(participant, page),
                    page=page,
                )
            if interrupted:
                from .sync import _end_waiting_page, released_waiting_barrier

                released = released_waiting_barrier(event, participant)
                if released is None:
                    return ResponseResult(
                        payload={"submission": "rejected", "message": ""}
                    )
                Experiment._record_interrupted_response(event, participant, metadata)
                _end_waiting_page(participant)
                participant.inc_time_credit(event.time_estimate)
                participant.inc_progress(event.time_estimate)
                with _ending_released_pass(released.id):
                    self.timeline.advance_page(self, participant)
                page = self._advance_past_ready_holds(
                    participant, self.timeline.get_current_elt(self, participant)
                )
                return ResponseResult(
                    payload=self._approved_payload(participant, page), page=page
                )
            # Pages that only duck-type ``process_response`` have no time limit.
            seconds_to_wait = (
                event._time_limit_seconds_to_wait(metadata, participant)
                if hasattr(event, "_time_limit_seconds_to_wait")
                else None
            )
            if seconds_to_wait is not None:
                # The browser's countdown ended before the server's; it
                # resubmits once the server's deadline arrives.
                return ResponseResult(
                    payload={
                        "submission": "rejected",
                        "message": "",
                        "time_limit_seconds_left": seconds_to_wait,
                    }
                )
            with forbid_commits(
                f"Response processing for {_timeline_step_name(event)}"
            ):
                # Optional, so that a page class that doesn't extend Page
                # still works.
                check_ready = getattr(event, "check_ready_for_response", None)
                not_ready = (
                    None
                    if check_ready is None
                    else check_ready(experiment=self, participant=participant)
                )
                if isinstance(not_ready, ResponseNotReady):
                    return ResponseResult(
                        payload={
                            "submission": "rejected",
                            "message": not_ready.message,
                            "retry_after": not_ready.retry_after,
                        }
                    )
                if not_ready is not None:
                    raise TypeError(
                        f"{type(event).__name__}.check_ready_for_response must "
                        f"return None or a ResponseNotReady, not {not_ready!r}."
                    )
                response = event.process_response(
                    raw_answer=raw_answer,
                    blobs=blobs,
                    metadata=metadata,
                    experiment=self,
                    participant=participant,
                    client_ip_address=client_ip_address,
                    answer=answer,
                )
                # Time-outs skip ``validate``, but an answer from the browser
                # must still be one of the page's choices.
                timed_out = (response.metadata or {}).get("time_limit_reached") is True
                if timed_out and getattr(response, "_server_time_limit_answer", False):
                    validation = None
                else:
                    validation = event._reject_impossible_answer(response.answer)
                    if validation is None and not timed_out:
                        validation = event.validate(
                            response=response,
                            answer=response.answer,
                            raw_answer=raw_answer,
                            participant=participant,
                            experiment=self,
                            page=event,
                        )
                if isinstance(validation, str):
                    validation = FailedValidation(message=validation)

                response.successful_validation = not isinstance(
                    validation, FailedValidation
                )
                if not response.successful_validation:
                    return ResponseResult(
                        payload={
                            "submission": "rejected",
                            "message": validation.message,
                        }
                    )

                recording_uploads = []
                if getattr(response, "_deferred_recording_answer", False) is True:
                    recording_uploads = event.control._accept_recordings(
                        response, participant, page_uuid
                    )
                if event.background_recording is not None:
                    from .background_recording import _accept_background_recordings

                    recording_uploads = _accept_background_recordings(
                        event, response, participant, self, page_uuid
                    )
                event._accept_response(response, self, participant)
            self.timeline._record_back_restore_point(participant, event)
            participant.inc_time_credit(event.time_estimate)
            participant.inc_progress(event.time_estimate)

            self.timeline.advance_page(self, participant)
            page = self._advance_past_ready_holds(
                participant, self.timeline.get_current_elt(self, participant)
            )
            payload = self._approved_payload(participant, page)
            recording_response_id = None
            if (
                getattr(response, "_deferred_recording_answer", False) is True
                or event.background_recording is not None
            ):
                from .media_upload import _utcnow

                payload["recording_uploads"] = recording_uploads
                payload["recording_upload_server_time"] = _utcnow().isoformat() + "Z"
                if recovery_secret is not None:
                    from .media_upload import _save_recording_receipt

                    _save_recording_receipt(
                        response, participant, page_uuid, recovery_secret, payload
                    )
                    recording_response_id = response.id
            return ResponseResult(
                payload=payload,
                page=page,
                recording_response_id=recording_response_id,
            )
        except Exception as err:
            if os.getenv("PASSTHROUGH_ERRORS"):
                raise
            if Experiment._is_transient_transaction_error(err):
                raise
            return ResponseResult(
                payload={},
                flask_response=Experiment._record_fatal_response_error(
                    self, err, participant
                ),
            )

    def _skip_released_waiting_pages(self, participant, barrier):
        """Skip the rest of a released barrier's waiting pages and return the next element.

        A ``while_loop`` only checks its condition before each pass, so the
        pages left in the current pass would otherwise each show briefly
        and then be interrupted. Instead the participant is advanced through
        the rest of the pass without seeing it, until they leave the
        barrier's waiting loop. Each ``while_loop`` in the pass ends at its
        next check, because its condition may wait for answers that skipped
        pages never give. Code blocks, ``for_loop`` iterations and the ends
        of modules, loops and fixed time credit run as usual. Skipped pages
        get no response, time credit or progress, and the trial owning each
        page, including trials created during the walk, is failed.
        ``participant.answer`` is marked as not fresh, as after an interrupt.
        """
        from .sync import (
            _MAX_RELEASE_WALK_STEPS,
            _end_waiting_page,
            released_waiting_barrier,
        )

        participant.answer_is_fresh = False
        for step in range(_MAX_RELEASE_WALK_STEPS + 1):
            page = self.timeline.get_current_elt(self, participant)
            released = released_waiting_barrier(page, participant)
            if released is None or released.id != barrier.id:
                return page
            if step == _MAX_RELEASE_WALK_STEPS:
                break
            _end_waiting_page(participant)
            with _ending_released_pass(barrier.id):
                self.timeline.advance_page(self, participant)
        raise RuntimeError(
            f"Skipping the waiting pages of barrier '{barrier.id}' did not leave "
            f"its waiting loop after {_MAX_RELEASE_WALK_STEPS} pages; is there "
            "a very long for_loop or sequence in waiting_logic?"
        )

    @staticmethod
    def _record_interrupted_response(page, participant, metadata):
        """Store an empty response for a waiting page that a release ended.

        The page's ``on_complete`` doesn't run and ``participant.answer`` is
        not updated, but is marked as not fresh.
        """
        participant.answer_is_fresh = False
        trial = _trial_owning_page(participant)
        response = Response(
            participant=participant,
            label=page.label,
            page_type=type(page).__name__,
            trial=trial,
        )
        if trial is not None:
            trial.response = response
        response.answer = None
        # Only the server may say that a time limit ran out.
        metadata = {k: v for k, v in metadata.items() if k != "time_limit_reached"}
        response.metadata = {**metadata, "interrupted": True}
        response.successful_validation = True
        db.session.add(response)

    @staticmethod
    def _pending_redirect_replaces_open_page(participant):
        """Return whether a queued redirect should replace the open page unbuilt.

        ``Participant.fail()`` queues ``pending_redirect`` when it runs outside
        this participant's request, for example when a partner leaves and
        their sync group closes. The open page belongs to the abandoned flow,
        and its page maker may read state that ``fail()`` removed, so it is
        neither rebuilt nor scored. Timeline holds are still rebuilt, because
        leaving one settles its wait record.
        """
        if getattr(participant, "pending_redirect", None) is None:
            return False
        from .timeline_hold import TimelineHoldRecord

        on_hold = db.session.query(
            TimelineHoldRecord.query.filter_by(
                participant_id=participant.id, page_uuid=participant.page_uuid
            ).exists()
        ).scalar()
        return not on_hold

    def _hold_resume_must_settle(self, participant, event):
        """Return whether a release by failure, redirect, or timeout must take the locked path.

        Missing ``pending_redirect`` / ``failed`` attributes are treated as
        not set. Only an exact ``True`` timeout settles, so a dummy hold
        object without a real timeout method does not take this path.
        """
        if getattr(participant, "pending_redirect", None) is not None:
            return True
        if getattr(participant, "failed", False) and event.failure_releases_hold(
            self, participant
        ):
            return True
        timed_out = getattr(event, "participant_timed_out", None)
        return callable(timed_out) and timed_out(participant) is True

    def _unready_hold_resume_result(self, participant, page_uuid):
        """Return a still-waiting overlay result, or ``None`` if this POST must write.

        Read-only: ``is_ready_to_resume`` does not apply timeout or fail,
        and this path does not call ``account_wait``. Wait credit is recorded
        when the hold actually resumes.

        Timed-out holds fall through so the locked path can settle them. A
        missing hold record is still waiting (``skip_write``); catch-up after
        a partner already advanced this waiter is the ``page_uuid`` mismatch
        path (``_page_for_stale_hold_resume``). Accidental identity-map
        dirties are rolled back when ``route_response`` sees ``skip_write``.
        """
        if Experiment._pending_redirect_replaces_open_page(participant):
            return None
        event = self.timeline.get_current_elt(self, participant)
        on_submitted_hold = page_uuid == participant.page_uuid and _is_timeline_hold(
            event
        )
        if on_submitted_hold and self._hold_resume_must_settle(participant, event):
            return None
        if page_uuid != participant.page_uuid:
            return None
        if not _is_timeline_hold(event):
            return None
        if event.is_ready_to_resume(self, participant):
            return None
        return ResponseResult(
            payload=self._approved_payload(participant, event),
            page=event,
            skip_write=True,
        )

    def _page_for_stale_hold_resume(
        self,
        participant,
        submitted_page_uuid,
        current_page,
    ):
        """Return the live page when a submit still carries a released hold uuid.

        A ready GET skip or this waiter's later request can already have
        advanced the cursor, rotating ``participant.page_uuid``. The client's
        POST still sends the hold page's uuid. If that uuid belongs to this
        participant, settle the old hold if needed and skip any later holds
        that are already clear, instead of treating it as a multi-tab mismatch.
        """
        if not self._settle_stale_hold(participant, submitted_page_uuid):
            return None
        return self._advance_past_ready_holds(participant, current_page)

    @staticmethod
    def _settle_stale_hold(participant, submitted_page_uuid):
        """Settle the hold a catch-up submit came from, if needed.

        Returns
        -------
        bool
            Whether ``submitted_page_uuid`` is a catch-up from one of this
            participant's holds rather than a stale tab.
        """
        from .timeline_hold import TimelineHoldRecord

        record = TimelineHoldRecord.for_stale_hold_resume(
            participant,
            submitted_page_uuid,
        )
        if record is None:
            return False
        if record.resumed_at is None:
            record.settle(participant)
        return True

    def _advance_past_ready_holds(self, participant, page):
        """Skip holds that are already clear after this request's writes.

        Callers must already hold the participant row. Last-arrival uses this
        after the barrier-check commit so this request does not first-paint the
        hold it just released. ``POST /response`` uses it while that write still
        holds the row (``NOWAIT`` on a hold-resume that will advance; a
        still-waiting overlay check does not lock the row); ``GET /timeline``
        uses it only after ``_skip_ready_hold_on_get`` takes blocking
        ``FOR UPDATE``. A hold consumed immediately after skipping a released
        wait is marked silent so the overlay stays a spinner for the first
        ``CATCH_UP_SPINNER_SECONDS``.

        ``page`` must be ``get_current_elt`` read after taking that row lock.
        Hold checks find their record through ``participant.page_uuid``, and
        the lock stops other sessions from moving the cursor, so ``page`` is
        still the live hold when it is not ready. Consecutive holds can share
        a ``hold_id`` (every ``wait_while`` does), so an id is not a visit
        identity. The rest of a released barrier's waiting pass counts as one
        step, so after a nested barrier's pass the enclosing barrier's pass,
        if also released, is skipped as well. After the last allowed skip,
        this walk observes the landing page so settling on the cap still
        succeeds.
        """
        from .sync import (
            _MAX_BARRIER_WALK_PASSES,
            _barrier_walk_budget,
            released_waiting_barrier,
        )
        from .timeline_hold import holding_next_hold_catchup

        for can_work in _barrier_walk_budget():
            released = released_waiting_barrier(page, participant)
            if released is not None:
                if not can_work:
                    break
                page = self._skip_released_waiting_pages(participant, released)
                continue
            if not _is_timeline_hold(page):
                return page
            if not page.prepare_resume_if_ready(self, participant):
                return page
            if not can_work:
                break
            page.account_wait(participant, settle=True)
            participant.inc_progress(page.time_estimate)
            with holding_next_hold_catchup():
                self.timeline.advance_page(self, participant)
                page = self.timeline.get_current_elt(self, participant)
        raise RuntimeError(
            f"Timeline hold skip did not settle after {_MAX_BARRIER_WALK_PASSES} steps."
        )

    def response_rejected(self, message):
        logger.warning(
            "The response was rejected with the following message: '%s'.", message
        )
        return success_response(submission="rejected", message=message)

    @classmethod
    def busy_response(cls):
        """Return HTTP 503 so clients retry instead of treating this as success.

        JSON is the default: bots retry on ``status`` / ``submission``
        ``busy``, and POSTs plus ``mode=json`` stay machine-readable. Browser
        HTML GET requests get a short refresh page instead of raw JSON.
        """
        _ = get_translator()
        message = _("The experiment is temporarily busy. Please try again.")
        if cls._busy_response_should_be_html():
            return cls._html_busy_response(message)
        return (
            jsonify(
                {
                    "status": "busy",
                    "submission": "busy",
                    "message": message,
                }
            ),
            503,
        )

    @classmethod
    def _unknown_participant_response(cls):
        """Answer a participant request whose participant doesn't exist.

        This usually comes from a browser tab opened before the database was
        reset, for example by restarting ``psynet debug local``. The
        participant sees a short "session no longer available" page (JSON for
        POSTs and ``mode=json``), the server logs one warning line, and the
        HTTP status is 404. The log line leaves out the request's IDs, which
        can be recruiter worker IDs.
        """
        logger.warning(
            "%s %s: unknown participant, answered 'session no longer available' "
            "(a browser tab from an earlier session?).",
            request.method,
            request.path,
        )
        _p = get_translator(context=True)
        message = _p(
            "error",
            "This session is no longer available. It may have ended, or the "
            "study may have been restarted since you opened this page.",
        )
        if cls._busy_response_should_be_html():
            # Not error_page(): its recruiter text (such as a promised return
            # to the panel) is about a session that still exists.
            response = make_response(
                render_template_with_translations(
                    "psynet_error.html",
                    error_text=message,
                    error_page_presentation=None,
                ),
                404,
            )
            response.headers["Cache-Control"] = "no-store"
            return response
        return (
            jsonify(
                {
                    "status": "unknown_participant",
                    "submission": "rejected",
                    "message": message,
                }
            ),
            404,
        )

    @classmethod
    def _busy_response_should_be_html(cls):
        """Return whether this request should get an HTML busy page."""
        if not has_request_context():
            return False
        if request.method != "GET":
            return False
        if request.args.get("mode") == "json":
            return False
        return (
            request.accept_mimetypes.best_match(["application/json", "text/html"])
            == "text/html"
        )

    @classmethod
    def _html_busy_response(cls, message):
        """Return an HTML 503 page that refreshes itself."""
        safe_message = escape(message)
        html = (
            "<!DOCTYPE html><html><head>"
            '<meta charset="utf-8">'
            '<meta http-equiv="refresh" content="2">'
            f"<title>{safe_message}</title>"
            "</head><body><p>"
            f"{safe_message} This page will refresh automatically."
            "</p></body></html>"
        )
        response = make_response(html, 503)
        response.mimetype = "text/html"
        return response

    def prepare_voluntary_exit_plan(self, participant) -> exit_domain.ExitPlan:
        """Store one stable Leave plan for the participant's current page."""
        page_uuid = participant.page_uuid
        plan = self.prepared_voluntary_exit_plan(participant)
        if plan is not None:
            return plan

        plan = self.plan_exit(
            participant,
            exit_domain.ExitContext.VOLUNTARY,
        ).for_source_page(page_uuid)
        participant.exit_plan = plan.to_dict()
        return plan

    def plan_exit(
        self,
        participant,
        context: exit_domain.ExitContext,
    ) -> exit_domain.ExitPlan:
        """Delegate one participant exit decision to the active recruiter."""
        return self.recruiter.plan_exit(self, participant, context)

    @staticmethod
    def prepared_voluntary_exit_plan(participant) -> exit_domain.ExitPlan | None:
        """Return the prepared Leave plan for the current page, if present."""
        plan = exit_domain._stored_exit_plan(participant)
        if (
            plan is None
            or plan.status is not exit_domain.ExitPlanStatus.PREPARED
            or plan.context is not exit_domain.ExitContext.VOLUNTARY
            or plan.source_page_uuid != participant.page_uuid
        ):
            return None
        return plan

    def early_exit_allowed(self, participant):
        """Return whether the participant may leave with the paid outcome.

        For paid recruiters this is the configured reward threshold by default.
        Below that threshold, Leave still opens a confirmation that offers
        return without payment. Override this method to customize eligibility
        for the paid recruiter path.
        """
        return self.recruiter.early_exit_allowed(participant)

    def render_exit_message(self, participant):
        """
        This method is currently only called if the 'generic' recruiter is selected.
        We may propagate it to other recruiter methods eventually too.
        If left unchanged, PsyNet's themed thank-you page is shown
        (``psynet_exit_recruiter.html``), with the assignment ID as a reference.
        Otherwise, one can return a custom message in various ways.
        If you return a string, this will be escaped appropriately and presented as text.
        To show HTML that you wrote yourself, return a ``markupsafe.Markup`` string.
        Alternatively, more complex HTML structures can be constructed using the
        Python package ``dominate``, see Examples for details.

        Examples
        --------

        This would be appropriate for experiments with no payment:

        ::

            tags.div(
                tags.p("Thank you for participating in this experiment!"),
                tags.p("Your responses have been saved. You may close this page."),
            )

        This kind of structure could be used for passing participants to a particular
        URL in Prolific:

        ::

            tags.div(
                tags.p("Thank you for participating in this experiment!"),
                tags.p("Please click the following URL to continue back to Prolific:"),
                tags.a("Finish experiment", href="https://prolific.com"),
            )
        """
        return "default_exit_message"

    @classmethod
    def extra_files(cls):
        files = []
        for trialmaker in cls.timeline.trial_makers.values():
            files.extend(trialmaker.extra_files())
        files.extend(get_static_package_extra_files())

        # Warning: Due to the behavior of Dallinger's extra_files functionality, files are NOT
        # overwritten if they exist already in Dallinger. We should try and change this.
        files.extend(
            [
                (
                    # Warning: this won't affect templates that already exist in Dallinger
                    resources.files("psynet") / "templates",
                    "/templates",
                ),
                (
                    resources.files("psynet") / "resources/favicon.png",
                    "/static/favicon.png",
                ),
                (
                    resources.files("psynet") / "resources/favicon.svg",
                    "/static/favicon.svg",
                ),
                (
                    resources.files("psynet") / "resources/logo.png",
                    "/static/images/logo.png",
                ),
                (
                    resources.files("psynet") / "resources/images/psynet.svg",
                    "/static/images/logo.svg",
                ),
                (
                    resources.files("psynet")
                    / "resources/images/princeton-consent.png",
                    "/static/images/princeton-consent.png",
                ),
                (
                    resources.files("psynet") / "resources/images/unity_logo.png",
                    "/static/images/unity_logo.png",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/dashboard_timeline.js",
                    "/static/scripts/dashboard_timeline.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/d3-visualizations.js",
                    "/static/scripts/d3-visualizations.js",
                ),
                (
                    resources.files("psynet") / "resources/scripts/psynet.js",
                    "/static/scripts/psynet.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/background-recording.js",
                    "/static/scripts/background-recording.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/recording-capture.js",
                    "/static/scripts/recording-capture.js",
                ),
                (
                    resources.files("psynet") / "resources/scripts/media-upload.js",
                    "/static/scripts/media-upload.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/websocket-channel.js",
                    "/static/scripts/websocket-channel.js",
                ),
                (
                    resources.files("psynet") / "resources/scripts/live-game.js",
                    "/static/scripts/live-game.js",
                ),
                (
                    resources.files("psynet") / "resources/scripts/vocabtest.js",
                    "/static/scripts/vocabtest.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/psynet.early-exit.js",
                    "/static/scripts/psynet.early-exit.js",
                ),
                (
                    resources.files("psynet") / "resources/scripts/psynet.layout.js",
                    "/static/scripts/psynet.layout.js",
                ),
                (
                    resources.files("psynet") / "static/scripts/chatroom-widget.js",
                    "/static/scripts/chatroom-widget.js",
                ),
                (
                    resources.files("psynet")
                    / "static/scripts/chatroom-history-merge.mjs",
                    "/static/scripts/chatroom-history-merge.mjs",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/execute-front-end-js.js",
                    "/static/scripts/execute-front-end-js.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/browser-capability-check.js",
                    "/static/scripts/browser-capability-check.js",
                ),
                (
                    resources.files("psynet") / "resources/scripts/jspsych-page.js",
                    "/static/scripts/jspsych-page.js",
                ),
                (
                    resources.files("psynet")
                    / "static/scripts/music-notation-prompt.js",
                    "/static/scripts/music-notation-prompt.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/bootstrap/bootstrap.min.css",
                    "/static/css/bootstrap.min.css",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/bootstrap/bootstrap.bundle.min.js",
                    "/static/scripts/bootstrap.bundle.min.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/bootstrap-select/bootstrap-select.min.js",
                    "/static/scripts/bootstrap-select.min.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/bootstrap-select/bootstrap-select.min.css",
                    "/static/css/bootstrap-select.min.css",
                ),
                (
                    resources.files("psynet") / "resources/css/consent.css",
                    "/static/css/consent.css",
                ),
                (
                    resources.files("psynet") / "resources/css/participant.css",
                    "/static/css/participant.css",
                ),
                (
                    resources.files("psynet") / "resources/css/dashboard_timeline.css",
                    "/static/css/dashboard_timeline.css",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/jQuery/jquery-4.0.0.min.js",
                    "/static/scripts/jquery-4.0.0.min.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/platform-1.3.6/platform.min.js",
                    "/static/scripts/platform.min.js",
                ),
                (
                    resources.files("psynet") / "resources/libraries/PrismJS-1.30.0",
                    "/static/scripts/prism",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/fitty-2.2.6/fitty.min.js",
                    "/static/scripts/fitty.min.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/fitty-2.2.6/fitty.min.js",
                    "/static/scripts/fitty.min.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/detectIncognito-1.3.0/detectIncognito.min.js",
                    "/static/scripts/detectIncognito.min.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/raphael-2.3.0/raphael.min.js",
                    "/static/scripts/raphael-2.3.0.min.js",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/jQuery-Knob/js/jquery.knob.js",
                    "/static/scripts/jquery.knob.js",
                ),
                (
                    resources.files("psynet") / "resources/libraries/js-synthesizer",
                    "/static/scripts/js-synthesizer",
                ),
                (
                    resources.files("psynet") / "resources/libraries/JSZip",
                    "/static/scripts/JSZip",
                ),
                (
                    resources.files("psynet") / "resources/libraries/Tonejs",
                    "/static/scripts/Tonejs",
                ),
                (
                    resources.files("psynet") / "resources/libraries/survey-jquery",
                    "/static/scripts/survey-jquery",
                ),
                (
                    resources.files("psynet") / "static/libraries/abc-js",
                    "/static/scripts/abc-js",
                ),
                (
                    resources.files("psynet") / "resources/libraries/d3/d3.v4.js",
                    "/static/scripts/d3.v4.js",
                ),
                (
                    resources.files("psynet") / "resources/libraries/d3/d3-tip.min.js",
                    "/static/scripts/d3-tip.min.js",
                ),
                (
                    resources.files("psynet") / "resources/libraries/d3/d3-tip.css",
                    "/static/css/d3-tip.css",
                ),
                (
                    resources.files("psynet")
                    / "resources/libraries/international-keyboards",
                    "/static/international-keyboards",
                ),
                (
                    resources.files("psynet") / "resources/css/fonts",
                    "/static/css/fonts",
                ),
                (
                    resources.files("psynet")
                    / "resources/scripts/prepare_docker_image.sh",
                    "prepare_docker_image.sh",
                ),
                (
                    resources.files("psynet") / "resources/DEPLOYMENT_PACKAGE",
                    "DEPLOYMENT_PACKAGE",
                ),
                (
                    ".deploy",
                    ".deploy",
                ),
            ]
        )
        return files

    @classmethod
    def extra_parameters(cls):
        """
        Register PsyNet-specific configuration parameters.
        """
        config = dallinger_get_config()

        def legacy_js_var_globals_validator(value):
            """Validate the legacy JavaScript variable global access mode."""
            if value not in {"warn", "error", "off"}:
                raise ValueError(
                    '`legacy_js_var_globals` must be one of: "warn", "error", or "off".'
                )

        config.register("big_base_payment", bool)
        config.register("lab_recruiter_auth_token", str, sensitive=True)
        config.register("lab_recruiter_external_submission_url", str)
        config.register("check_dallinger_version", bool)
        if "docker_ssh_monitoring_kind" not in config.types:
            config.register("docker_ssh_monitoring_kind", str)
        if "docker_ssh_monitoring_path" not in config.types:
            config.register("docker_ssh_monitoring_path", str)
        config.register("check_participant_opened_devtools", bool)
        config.register("performance_test_app", bool)
        config.register("performance_test_local_packages", str)
        config.register("debug_ssh_app", bool)
        config.register("currency", str)
        config.register("default_translator", str)
        config.register("enable_google_search_console", bool)
        # No longer used; still registered so that config files that set them load.
        config.register("google_translate_json_path", str, sensitive=True)
        config.register("google_translate_project_id", str, sensitive=True)
        config.register("initial_recruitment_size", int)
        config.register("openai_api_key", str, sensitive=True)
        config.register("openai_default_model", str)
        config.register("openai_default_temperature", str)
        config.register("label", str)
        config.register("locale", str)
        config.register("lucid_api_key", str, sensitive=True)
        config.register("lucid_recruitment_config", str)
        config.register("lucid_sha1_hashing_key", str, sensitive=True)
        config.register("min_reward_for_paid_early_exit", float)
        config.register("show_early_exit_button", bool)
        config.register("show_footer", bool)
        config.register("show_progress_bar", bool)
        config.register("show_reward", bool)
        config.register("inplace_timeline_transitions", bool)
        config.register("timeline_lock_timeout_seconds", float)
        config.register(
            "legacy_js_var_globals",
            str,
            validators=[legacy_js_var_globals_validator],
        )
        config.register("wage_per_hour", float)
        config.register("window_height", int)
        config.register("window_width", int)

        def is_valid_locale(value):
            from .translation import psynet_supported_locales

            locales = json.loads(value)
            if len(locales) == 0 or locales == ["en"]:
                return

            for locale in json.loads(value):
                if locale == "en":
                    continue
                assert locale in psynet_supported_locales, (
                    f"Locale {locale} not available in PsyNet."
                )

        config.register(
            "supported_locales", str, validators=[is_valid_json, is_valid_locale]
        )
        config.register("force_google_chrome", bool)
        config.register("leave_comments_on_every_page", bool)
        config.register("force_incognito_mode", bool)
        config.register("allow_mobile_devices", bool)
        config.register("notifier", str)
        config.register("experimenter_name", str)
        config.register("slack_channel_name", str)
        config.register("slack_bot_token", str, sensitive=True)
        config.register("needs_internet_access", bool)
        config.register("snapshot_on_participant_finish", bool)
        config.register("snapshots_to_keep", int)

        def is_positive_float(value):
            assert float(value) > 0

        def is_between_0_and_1(value):
            assert 0 <= float(value) <= 1

        config.register(
            "mute_same_warning_for_n_hours", float, validators=[is_positive_float]
        )
        config.register(
            "resource_warning_pct",
            float,
            validators=[is_positive_float, is_between_0_and_1],
        )
        config.register(
            "resource_danger_pct",
            float,
            validators=[is_positive_float, is_between_0_and_1],
        )
        config.register(
            "minimal_disk_space_warning_gb", float, validators=[is_positive_float]
        )
        config.register(
            "minimal_disk_space_danger_gb", float, validators=[is_positive_float]
        )

        def color_mode_validator(value):
            assert value in ["light", "dark", "auto"]

        config.register("color_mode", str, validators=[color_mode_validator])

        config.register("prolific_enable_return_for_bonus", bool)

        def is_positive_int(value):
            assert int(value) > 0

        config.register("prolific_pay_unsuccessful", bool)
        config.register(
            "prolific_unsuccessful_base_payment",
            float,
            validators=[is_positive_float],
        )
        config.register("prolific_unsuccessful_topup", bool)
        config.register("prolific_screen_out_slots", int, validators=[is_positive_int])

    @dashboard_tab("Export")
    @classmethod
    def dashboard_export(cls):
        return render_template(
            "dashboard_export.html",
            title="Export data",
            automatic_backups=cls.automatic_backups,
        )

    @dashboard_tab("Basic data")
    @classmethod
    def dashboard_data(cls):
        data = cls.get_basic_data(context="monitor", **request.args)
        data = json.dumps(data, indent=4)

        return render_template(
            "dashboard_data.html",
            title="Basic data",
            data=data,
            url=cls.basic_data_url,
        )

    @staticmethod
    def _parse_status(params):
        exp = get_experiment()
        deployment_id = params.get("deployment_id", None)
        if deployment_id is None:
            return error_response("No deployment_id specified.")
        status_type = params.get("type", None)

        try:
            archived = params.get("archived", "false") == "true"
            if status_type == "recruitment":
                return exp.artifact_storage.read_recruitment_status(
                    archived, deployment_id
                )
            elif status_type == "experiment":
                return exp.artifact_storage.read_experiment_status(
                    archived, deployment_id
                )
            else:
                return error_response(
                    "Invalid status type specified. Use 'recruitment' or 'experiment'."
                )
        except json.JSONDecodeError:
            logger.exception(f"Failed to decode JSON file: {deployment_id}")
            return error_response("Failed to decode JSON file.")
        except ValueError as exc:
            return error_response(error_text=str(exc), status=400, simple=True)

    @dashboard.route("/status/get")
    @login_required
    # Avoid overriding Experiment.get_status
    def get_experiment_status():  # noqa F811
        exp = get_experiment()
        return exp._parse_status(request.args)

    @dashboard.route("/archive/deployment", methods=["POST"])
    @login_required
    def archive_deployment():  # noqa F811
        try:
            exp = get_experiment()
            if "id" not in request.values:
                return error_response("No id specified.")
            exp.artifact_storage.archive(deployment_id=request.values["id"])

            return success_response()
        except ValueError as exc:
            return error_response(error_text=str(exc), status=400, simple=True)
        except Exception as e:
            return error_response(f"Failed to archive deployment: {str(e)}")

    @dashboard.route("/restore/deployment", methods=["POST"])
    @login_required
    def restore_deployment():  # noqa F811
        try:
            exp = get_experiment()
            if "id" not in request.values:
                return error_response("No id specified.")
            exp.artifact_storage.restore(deployment_id=request.values["id"])

            return success_response()
        except ValueError as exc:
            return error_response(error_text=str(exc), status=400, simple=True)
        except Exception as e:
            return error_response(f"Failed to restore deployment: {str(e)}")

    @dashboard.route("/update/recruitment", methods=["POST"])
    @login_required
    def update_recruitment():  # noqa F811
        try:
            exp = get_experiment()
            params = request.values.to_dict()
            deployment_id = params["deployment_id"]
            params["type"] = "recruitment"
            status = exp._parse_status(params)
            if isinstance(status, flask.Response):
                return status
            recruiter_name = status.get("recruiter_name", None)
            if recruiter_name is None:
                recruiter_name = status.get("recruiter", None)
            if recruiter_name is None:
                return error_response("No recruiter name specified.")
            status = {k.replace("recruitment_", ""): v for k, v in status.items()}

            recruiter_class = get_descendent_class_by_name(Recruiter, recruiter_name)

            if issubclass(recruiter_class, MockRecruiter):
                mock_recruiter_class = recruiter_class
            else:
                # Look for subclasses which also inherit from MockRecruiter
                mock_recruiter_subclasses = [
                    cls
                    for cls in MockRecruiter.__subclasses__()
                    if recruiter_class.nickname in cls.nickname.lower()
                ]

                if len(mock_recruiter_subclasses) != 1:
                    return error_response("Recruiter could not be instantiated.")
                mock_recruiter_class = mock_recruiter_subclasses[0]

            mock_recruiter = mock_recruiter_class(**status)

            mock_recruiter.register_study(**status)

            recruiter_status = mock_recruiter.get_status()
            recruiter_status = exp.format_recruiter_status(recruiter_status)

            exp.artifact_storage.write_recruitment_status(
                recruiter_status, deployment_id
            )

            return success_response()
        except Exception as e:
            return error_response(
                f"Failed to fetch information from recruiter: {str(e)}"
            )

    @dashboard.route("/comment/set/<deployment_id>", methods=["POST"])
    @login_required
    @with_transaction
    def set_comment(deployment_id):  # noqa F811
        params = request.form
        if "txt" not in params:
            return error_response("No comment specified.")

        txt = params["txt"]
        try:
            get_experiment().artifact_storage.write_comment(
                text=txt, deployment_id=deployment_id
            )
        except ValueError as exc:
            return error_response(error_text=str(exc), status=400, simple=True)

        return success_response()

    @dashboard.route("/comment/get/<deployment_id>", methods=["GET"])
    @login_required
    def get_comment(deployment_id):  # noqa F811
        try:
            return get_experiment().artifact_storage.read_comment(deployment_id)
        except ValueError as exc:
            return error_response(error_text=str(exc), status=400, simple=True)

    @dashboard_tab("Deployments")
    @classmethod
    def dashboard_deployments(cls):
        title = "Deployment monitor"
        if cls.artifact_storage is None:
            return render_template(
                "dashboard_custom.html",
                title=title,
                html="You have not specified a artifact storage in your experiment class, so you cannot view the deployment monitor.",
            )
        return render_template(
            "dashboard_deployments.html",
            title=title,
            deployments=cls.artifact_storage.list_subfolders("deployments"),
            archived=cls.artifact_storage.list_subfolders("archive"),
            current_deployment_id=cls.deployment_id,
            secret=str(deployment_info.read("secret")).replace("-", ""),
            exp_config=get_config().as_dict(include_sensitive=False),
        )

    @dashboard_tab("Errors")
    @classmethod
    def dashboard_errors(cls):
        error_summary = {}
        for err in cls.get_all_error_records():
            _error = {
                "token": err.token,
                "creation_time": err.creation_time.strftime("%Y-%m-%d %H:%M:%S"),
                "traceback": err.traceback,
                "log_line_number": err.log_line_number,
                "ids": err.ids,
            }

            kind, msg = err.kind, err.message
            if kind not in error_summary:
                error_summary[kind] = {}
            if msg not in error_summary[kind]:
                error_summary[kind][msg] = []
            error_summary[kind][msg].append(_error)
        return render_template(
            "dashboard_errors.html",
            title="Errors",
            error_summary=error_summary,
        )

    @dashboard_tab("Timeline")
    @classmethod
    def dashboard_timeline(cls):
        exp = get_experiment()
        panes = exp.monitoring_panels()

        module_info = {
            "modules": [{"id": module.id} for module in exp.timeline.module_list]
        }

        return render_template(
            "dashboard_timeline.html",
            title="Timeline modules",
            panes=panes,
            timeline_modules=htmlsafe_json_dumps(module_info, default=serialise),
            currency=get_config().currency,
        )

    @dashboard_tab("Recordings")
    @classmethod
    def dashboard_recordings(cls):
        """Show deposited, pending, and unavailable answer/background recordings."""
        from .dashboard.recordings import report_recordings

        return report_recordings()

    @dashboard_tab("Resources")
    @classmethod
    def dashboard_resources(cls):
        from .dashboard.resources import report_resource_use

        return report_resource_use()

    @dashboard_tab("Lucid")
    @classmethod
    def dashboard_lucid(cls):
        from .dashboard.lucid import report_lucid

        return report_lucid()

    @dashboard_tab("Sync groups")
    @classmethod
    def dashboard_sync_groups(cls):
        from .dashboard.sync_groups import report_sync_groups

        return report_sync_groups()

    @dashboard.route(
        "/sync-groups/<int:sync_group_id>/participant/<int:participant_id>/fail",
        methods=["POST"],
    )
    @login_required
    @with_transaction
    def manual_fail_sync_group_participant(sync_group_id, participant_id):  # noqa F811
        from .dashboard.sync_groups import manual_fail_sync_group_participant

        return manual_fail_sync_group_participant(
            participant_id,
            sync_group_id,
            fail_reason=request.form.get("fail_reason"),
        )

    def table_columns(self, table="participant", polymorphic_identity=None):
        """Return the Database tab's columns, adding each participant's pseudonym."""
        columns = super().table_columns(
            table=table, polymorphic_identity=polymorphic_identity
        )
        if table == "participant":
            # Not an SQL column, so the dashboard cannot sort or search by it.
            columns.append(
                {
                    "name": "pseudonym",
                    "data": "pseudonym",
                    "orderable": False,
                    "searchable": False,
                }
            )
        return columns

    def table_data(self, start, length, table="participant", **kwargs):
        """Return a page of the Database tab's rows, adding each participant's pseudonym."""
        data = super().table_data(start, length, table=table, **kwargs)
        if table == "participant" and data["data"]:
            from .participant import Participant

            ids = [row["id"] for row in data["data"]]
            participants = Participant.query.filter(Participant.id.in_(ids))
            names = {p.id: _dashboard_pseudonym_name(p) for p in participants}
            for row in data["data"]:
                row["pseudonym"] = names.get(row["id"])
        return data

    @dashboard_tab("Participants")
    @classmethod
    def dashboard_participants(cls):
        message = ""
        participant = None

        assignment_id = request.args.get("assignment_id", default=None)
        participant_id = request.args.get("participant_id", default=None)
        worker_id = request.args.get("worker_id", default=None)

        try:
            if assignment_id is not None:
                participant = cls.get_participant_from_assignment_id(
                    assignment_id, for_update=False
                )
            elif participant_id is not None:
                participant = cls.get_participant_from_participant_id(
                    int(participant_id), for_update=False
                )
            elif worker_id is not None:
                participant = cls.get_participant_from_worker_id(
                    worker_id, for_update=False
                )
            else:
                message = "Please select a participant."
        except ValueError:
            message = "Invalid ID."
        except sqlalchemy.orm.exc.NoResultFound:
            message = "Failed to find any matching participants."
        except sqlalchemy.orm.exc.MultipleResultsFound:
            message = "Found multiple participants matching those specifications."

        if participant is not None:
            cls._attach_platform_payment_view(participant)

        return render_template(
            "dashboard_participant.html",
            title="Participants",
            participant=participant,
            message=message,
            participants_needing_review=Participant.needing_payment_review(),
            currency=get_config().currency,
            app_base_url=get_experiment_url(),
        )

    @staticmethod
    def _attach_platform_payment_view(participant):
        recruiter = getattr(participant, "recruiter", None)
        if recruiter is None:
            participant.platform_payment_supported = False
            participant.platform_bonus = None
            participant.platform_submission_status = None
            return
        try:
            view = recruiter.platform_payment_view(participant)
        except Exception:
            logger.exception(
                "Could not poll platform payment status for participant %s.",
                getattr(participant, "id", None),
            )
            participant.platform_payment_supported = bool(
                recruiter.can_report_apparent_bonus()
            )
            participant.platform_bonus = None
            participant.platform_submission_status = None
            return
        participant.platform_payment_supported = view.supported
        participant.platform_bonus = view.bonus
        participant.platform_submission_status = view.submission_status

    @dashboard.route("/participants/pay-bonus", methods=["POST"])
    @login_required
    @with_transaction
    def dashboard_pay_bonus():  # noqa F811
        return Experiment._handle_dashboard_review_bonus(action="pay")

    @dashboard.route("/participants/dismiss-bonus", methods=["POST"])
    @login_required
    @with_transaction
    def dashboard_dismiss_bonus():  # noqa F811
        return Experiment._handle_dashboard_review_bonus(action="dismiss")

    @classmethod
    def _handle_dashboard_review_bonus(cls, *, action: str):
        participant_id = request.form.get("participant_id")
        try:
            participant = cls.get_participant_from_participant_id(
                int(participant_id), for_update=True
            )
        except (TypeError, ValueError):
            flash("Invalid participant ID.", "danger")
            return redirect(url_for("dashboard.dashboard_participants"))
        except sqlalchemy.orm.exc.NoResultFound:
            flash("Failed to find that participant.", "danger")
            return redirect(url_for("dashboard.dashboard_participants"))
        exp = get_experiment()
        if action == "dismiss":
            category, message = exp.dismiss_review_bonus(participant)
        else:
            category, message = exp.pay_review_bonus(participant)
        flash(message, category)
        return redirect(
            url_for(
                "dashboard.dashboard_participants",
                participant_id=participant.id,
            )
        )

    @classmethod
    def _participant_request_query(cls):
        """Return a participant query suited to one-participant HTTP requests.

        Several participant relationships use ``lazy="selectin"`` because that
        is efficient for dashboards and other queries that load many
        participants. A timeline request loads exactly one participant, and
        unconditional select-in loading would issue separate queries for the
        current module, all module states, and active barriers.

        Overriding those relationships to ordinary lazy loading preserves their
        public behavior: the first access still loads the relationship. Pages
        inside a module still load the current module state, but the remaining
        relationships are fetched only by the requests that read them, such as
        module transitions and synchronized barriers.
        ``_current_trial`` deliberately keeps its joined-loading configuration
        because response handling commonly needs it.
        """
        return Participant.query.options(
            lazyload(Participant.module_state),
            lazyload(Participant._module_states),
            lazyload(Participant.active_barriers),
        )

    @classmethod
    def _get_request_participant_from_unique_id(
        cls, unique_id: str, for_update: bool = False
    ):
        """Load one request participant without unrelated eager relationships.

        This deliberately does not call
        :meth:`~psynet.experiment.Experiment.get_participant_from_unique_id`,
        whose eager loading suits callers that may use the participant after
        its session closes. Lookup semantics are otherwise identical.
        Pass ``for_update=True`` to lock the participant row for the rest of
        the transaction.
        """
        query = cls._participant_request_query()
        criterion = Participant.unique_id == unique_id
        if for_update:
            return _load_participant_for_update(query, criterion).one()
        return query.filter(criterion).one()

    @classmethod
    def get_participant_from_assignment_id(
        cls, assignment_id: str, for_update: bool = False
    ):
        """
        Get a participant with a specified ``assignment_id``.
        Throws a ``sqlalchemy.orm.exc.NoResultFound`` error if there is no such participant,
        or a ``sqlalchemy.orm.exc.MultipleResultsFound`` error if there are multiple such participants.

        Parameters
        ----------
        assignment_id :
            ID of the participant to retrieve.

        for_update :
            Set to ``True`` if you plan to update this Participant object.
            The Participant object will be locked for update in the database
            and only released at the end of the transaction.

        Returns
        -------

        The corresponding participant object.
        """
        criterion = Participant.assignment_id == assignment_id
        if for_update:
            return _load_participant_for_update(Participant.query, criterion).one()
        return Participant.query.filter(criterion).one()

    @classmethod
    def get_participant_from_participant_id(
        cls, participant_id: int, for_update: bool = False
    ):
        """
        Get a participant with a specified ``participant_id``.
        Throws a ``ValueError`` if the ``participant_id`` is not a valid integer,
        a ``sqlalchemy.orm.exc.NoResultFound`` error if there is no such participant,
        or a ``sqlalchemy.orm.exc.MultipleResultsFound`` error if there are multiple such participants.

        Parameters
        ----------
        participant_id :
            ID of the participant to retrieve.

        for_update :
            Set to ``True`` if you plan to update this Participant object.
            The Participant object will be locked for update in the database
            and only released at the end of the transaction.

        Returns
        -------

        The corresponding participant object.
        """
        participant_id = int(participant_id)
        criterion = Participant.id == participant_id
        if for_update:
            return _load_participant_for_update(Participant.query, criterion).one()
        return Participant.query.filter(criterion).one()

    @classmethod
    def get_participant_from_worker_id(cls, worker_id: str, for_update: bool = False):
        """
        Get the most recent participant with a specified ``worker_id``.

        Repeat worker IDs can produce several participants. This returns the
        newest row. Throws ``sqlalchemy.orm.exc.NoResultFound`` if none match.

        Parameters
        ----------
        worker_id :
            ID of the participant to retrieve.

        for_update :
            Set to ``True`` if you plan to update this Participant object.
            The Participant object will be locked for update in the database
            and only released at the end of the transaction.

        Returns
        -------

        The corresponding participant object.
        """
        from psynet.recruiters import _latest_participant_for_worker_id

        participant = _latest_participant_for_worker_id(
            worker_id, for_update=for_update
        )
        if participant is None:
            raise sqlalchemy.orm.exc.NoResultFound()
        return participant

    @classmethod
    def get_participant_from_unique_id(cls, unique_id: str, for_update: bool = False):
        """
        Get a participant with a specified ``unique_id``.
        Throws a ``sqlalchemy.orm.exc.NoResultFound`` error if there is no such participant,
        or a ``sqlalchemy.orm.exc.MultipleResultsFound`` error if there are multiple such participants.

        Parameters
        ----------
        unique_id :
            Unique ID of the participant to retrieve.

        for_update :
            Set to ``True`` if you plan to update this Participant object.
            The Participant object will be locked for update in the database
            and only released at the end of the transaction.

        Returns
        -------

        The corresponding participant object.
        """
        criterion = Participant.unique_id == unique_id
        if for_update:
            return _load_participant_for_update(Participant.query, criterion).one()
        return Participant.query.filter(criterion).one()

    @experiment_route("/google3580fca13e19b596.html")
    @staticmethod
    def google_search_console():
        """
        This route is disabled by default, but can be enabled by setting
        `enable_google_search_console = true` in config.txt.
        Enabling this route allows the site to be claimed in the Google Search Console
        dashboard of the computational.audition@gmail.com Google account.
        This allows the account to investigate and debug Chrome warnings
        (e.g. 'Deceptive website ahead'). See https://search.google.com/u/4/search-console.
        """
        if get_config().get("enable_google_search_console", default=False):
            return render_template("google3580fca13e19b596.html")
        else:
            return flask.Response(
                (
                    "Google search console verification is disabled, "
                    "you can activate it by setting enable_google_search_console = true in config.txt.",
                ),
                status=404,
            )

    @experiment_route("/ad", methods=["GET"])
    @nocache
    @staticmethod
    @with_transaction
    def advertisement():
        from dallinger.experiment_server.experiment_server import prepare_advertisement

        def get_unique_id_from_url_parameters(entry_information):
            exp = get_experiment()
            entry_data = exp.normalize_entry_information(entry_information)
            worker_id = entry_data.get("worker_id")
            assignment_id = entry_data.get("assignment_id")
            return f"{worker_id}:{assignment_id}"

        try:
            is_redirect, kw = prepare_advertisement()
            if is_redirect:
                return kw["redirect"]
            else:
                return render_template_with_translations("ad.html", **kw)
        except Exception as e:
            if "already_did_exp_hit" in str(e):
                unique_id = get_unique_id_from_url_parameters(request.args.to_dict())

                logger.info(
                    f"Redirecting existing participant {unique_id} to timeline."
                )
                return redirect(f"/timeline?unique_id={unique_id}")
            return Experiment.pre_timeline_error_page(e, request)

    @experiment_route("/consent")
    @staticmethod
    @with_transaction
    def consent():
        entry_information = request.args.to_dict()
        exp = get_experiment()
        entry_data = exp.normalize_entry_information(entry_information)

        hit_id = entry_data.get("hit_id")
        assignment_id = entry_data.get("assignment_id")
        worker_id = entry_data.get("worker_id")
        unique_id = worker_id + ":" + assignment_id
        try:
            return render_template_with_translations(
                "consent.html",
                hit_id=hit_id,
                assignment_id=assignment_id,
                worker_id=worker_id,
                unique_id=unique_id,
                mode=get_config().get("mode"),
                query_string=request.query_string.decode(),
            )
        except Exception as e:
            return Experiment.pre_timeline_error_page(e, request)

    @experiment_route("/start", methods=["GET"])
    @staticmethod
    @with_transaction
    def route_start():
        try:
            return render_template_with_translations("start.html")
        except Exception as e:
            return Experiment.pre_timeline_error_page(e, request)

    @staticmethod
    def pre_timeline_error_page(e, request):
        error_text = f"Error when calling {request.path} route: {e}"
        logger.error(error_text)
        exp = get_experiment()
        recruiter = exp.recruiter
        external_submit_url = None
        if isinstance(recruiter, (DevLucidRecruiter, LucidRecruiter)):
            rid = request.args.to_dict()["RID"]
            recruiter.record_error_termination(rid, error_text)
            external_submit_url = recruiter.external_submit_url(assignment_id=rid)
        return Experiment.error_page(
            recruiter=recruiter, external_submit_url=external_submit_url
        )

    @classmethod
    def build_export_archive(
        cls, export_dir, *, assets="collected", asset_bytes="include"
    ):
        """Build the canonical export in ``export_dir`` and zip it beside that tree.

        ``asset_bytes="manifest"`` describes the selected assets without copying
        their bytes, for clients that fetch the bytes themselves.
        """
        from .export.service import build_export_archive, build_export_tree

        build_export_tree(
            export_dir,
            assets=assets or "collected",
            local=True,
            manifest_only_assets=asset_bytes == "manifest",
        )
        return build_export_archive(export_dir)

    @classmethod
    def _export(cls, export_dir, **kwargs):
        """Build a complete export archive and store it as the latest artifact."""
        from .export.service import store_latest_archive

        zip_path = cls.build_export_archive(
            export_dir, assets=kwargs.get("assets") or "collected"
        )
        store_latest_archive(zip_path)
        return zip_path

    @staticmethod
    def _download_export(assets="collected", asset_bytes="include"):
        """Build an export, store it if complete, and send it to the caller."""
        from .export.service import store_latest_archive

        exp = get_experiment()
        tempdir = tempfile.mkdtemp(prefix="psynet-export-")
        try:
            export_dir = os.path.join(tempdir, "export")
            os.makedirs(export_dir)
            zip_filepath = exp.build_export_archive(
                export_dir, assets=assets, asset_bytes=asset_bytes
            )
            # A manifest-only snapshot is not a usable export on its own, so it
            # must not replace the deployment's stored artifact.
            if asset_bytes != "manifest":
                store_latest_archive(zip_filepath)
            download_name = (
                f"{exp.deployment_id}__export.zip" if exp.deployment_id else None
            )
            return _send_file_then_delete_dir(
                zip_filepath,
                tempdir,
                mimetype="application/zip",
                download_name=download_name,
            )
        except Exception as exc:
            shutil.rmtree(tempdir, ignore_errors=True)
            # Without this the experimenter only sees a bare 500 and has to go
            # reading server logs to find out why the archive could not be built.
            logger.error("Failed to build the export archive.", exc_info=True)
            return error_response(
                error_text=(
                    f"The experiment could not build the export: "
                    f"{type(exc).__name__}: {exc}"
                ),
                status=500,
                simple=True,
            )

    @dashboard.route("/artifact/<deployment_id>/<filename>", methods=["GET"])
    @staticmethod
    @login_required
    @with_transaction
    def download_artifact(deployment_id, filename):
        exp = get_experiment()
        storage = exp.artifact_storage
        try:
            path = storage.prepare_path(deployment_id, filename)
        except ValueError as exc:
            return error_response(error_text=str(exc), status=400, simple=True)
        tempdir = tempfile.mkdtemp(prefix="psynet-artifact-")
        try:
            destination = os.path.join(tempdir, os.path.basename(path))
            storage.download(path, destination)
            if not os.path.exists(destination):
                shutil.rmtree(tempdir, ignore_errors=True)
                return error_response(
                    error_text=f"Artifact {deployment_id}/{filename} not found."
                )
            return _send_file_then_delete_dir(
                destination, tempdir, mimetype="application/octet-stream"
            )
        except Exception:
            shutil.rmtree(tempdir, ignore_errors=True)
            raise

    @dashboard.route("/export/preflight", methods=["GET"])
    @staticmethod
    @login_required
    @with_transaction
    def export_preflight():
        """Describe this deployment so a client can validate it before downloading."""
        from .export.identity import server_project_identity

        return jsonify(server_project_identity())

    @dashboard.route("/export/download", methods=["GET"])
    @staticmethod
    @login_required
    @with_transaction
    def download_export():
        from .export.service import validate_asset_mode

        try:
            assets = validate_asset_mode(request.args.get("assets", "collected"))
        except ValueError as exc:
            return error_response(error_text=str(exc), status=400, simple=True)

        exp = get_experiment()
        return exp._download_export(
            assets=assets,
            asset_bytes=request.args.get("asset_bytes", "include"),
        )

    @dashboard.route("/export/trigger", methods=["GET", "POST"])
    @staticmethod
    @login_required
    @with_transaction
    def trigger_export():
        """Build a complete export and store it, without sending it anywhere.

        A GET (such as the Slack "Trigger export" link) only shows a button
        that POSTs here, so that links on other sites cannot start an export.
        """
        from .export.service import store_latest_archive, validate_asset_mode

        try:
            assets = validate_asset_mode(request.values.get("assets", "none"))
        except ValueError as exc:
            return error_response(error_text=str(exc), status=400, simple=True)

        if request.method == "GET":
            return render_template(
                "dashboard_custom.html",
                title="Trigger export",
                html=(
                    f'<form method="post"><input type="hidden" name="assets" '
                    f'value="{escape(assets)}"><input type="hidden" name="html" '
                    f'value="1"><button type="submit" class="btn btn-primary">'
                    f"Build export (assets: {escape(assets)})</button></form>"
                ),
            )

        exp = get_experiment()
        with tempfile.TemporaryDirectory() as tempdir:
            export_dir = os.path.join(tempdir, "export")
            os.makedirs(export_dir)
            store_latest_archive(exp.build_export_archive(export_dir, assets=assets))

        if request.form.get("html"):
            return render_template(
                "dashboard_custom.html",
                title="Trigger export",
                html=f"<p>Export built and stored (assets: {escape(assets)}).</p>",
            )
        return success_response(assets=assets)

    @experiment_route("/get_participant_info_for_debug_mode", methods=["GET"])
    @staticmethod
    @with_transaction
    def get_participant_info_for_debug_mode():
        if not get_config().get("mode") == "debug" or not _is_direct_local_request():
            return error_response()

        participant = Participant.query.first()
        json_data = {
            "id": participant.id,
            "unique_id": participant.unique_id,
            "assignment_id": participant.assignment_id,
            "page_uuid": participant.page_uuid,
        }
        logger.debug(
            f"Returning from /get_participant_info_for_debug_mode: {json_data}"
        )
        return json.dumps(json_data, default=serialise)

    @experiment_route("/media-upload/<int:recording_id>", methods=["POST"])
    @staticmethod
    def receive_media_upload(recording_id):
        """Receive reserved media independently of the participant transaction."""
        from .media_upload import _receive_recording

        authorization = flask.request.headers.get("Authorization", "")
        if not authorization.startswith("Bearer "):
            flask.abort(403)
        connection = flask.request.environ.get(
            "gunicorn.socket"
        ) or flask.request.environ.get("werkzeug.socket")
        if connection is None:
            flask.abort(503, "This server does not support bounded recording uploads.")
        _receive_recording(
            recording_id,
            authorization.removeprefix("Bearer "),
            flask.request.stream,
            content_length=flask.request.content_length,
            connection=connection,
        )
        return "", 204

    @experiment_route("/media-upload/heartbeat", methods=["POST"])
    @staticmethod
    def renew_media_uploads():
        """Renew the leases of recordings the browser is still holding."""
        from .media_upload import _renew_uploads

        if flask.request.content_length is None:
            flask.abort(411)
        if flask.request.content_length > 16384:
            flask.abort(413)
        body = flask.request.get_json(silent=True)
        uploads = body.get("uploads") if isinstance(body, dict) else None
        if not isinstance(uploads, list):
            flask.abort(400)
        return flask.jsonify({"unavailable": _renew_uploads(uploads)})

    @experiment_route("/asset/<access_token>", methods=["GET"])
    @experiment_route("/asset/<access_token>/<path:subpath>", methods=["GET"])
    @staticmethod
    def get_asset_by_access_token(access_token, subpath=None):
        """Serve a managed or on-demand asset via its permanent access token."""
        asset = Asset.query.filter_by(access_token=access_token).one_or_none()
        if asset is None:
            flask.abort(404)
        return asset.serve(subpath)

    @experiment_route("/error-page", methods=["POST", "GET"])
    @classmethod
    @with_transaction
    def render_error(cls):
        """Render an untracked error page, or redirect legacy tracked visits.

        Tracked recovery is owned by ``/timeline?unique_id=...``. This route
        never treats enumerable ``participant_id`` as session authority: a
        legacy ``unique_id`` query is redirected to ``/timeline``, and every
        other visit gets a read-only untracked page.
        """
        unique_id = request.values.get("unique_id")
        if unique_id:
            return redirect(f"/timeline?{urlencode({'unique_id': unique_id})}")
        return cls.error_page()

    @classmethod
    def _render_participant_error_page(cls, participant):
        """Render an error page using the participant's recruiter policy."""
        return cls.error_page(
            participant=participant,
            recruiter=get_experiment().recruiter,
        )

    @dashboard.route("/module", methods=["POST"])
    @staticmethod
    @login_required
    @with_transaction
    def get_module_details_as_rendered_html():
        exp = get_experiment()
        module = exp.timeline.get_module(request.values["moduleId"])
        return module.visualize()

    @dashboard.route("/module/tooltip", methods=["POST"])
    @staticmethod
    @login_required
    @with_transaction
    def get_module_tooltip_as_rendered_html():
        exp = get_experiment()
        module = exp.timeline.get_module(request.values["moduleId"])
        return module.visualize_tooltip()

    @dashboard.route("/module/progress_info", methods=["GET"])
    @staticmethod
    @login_required
    @with_transaction
    def get_progress_info():
        exp = get_experiment()
        module_ids = request.args.getlist("module_ids[]")
        return exp._get_progress_info(module_ids)

    def _get_progress_info(self, module_ids: list):
        progress_info = {
            "spending": {
                "amount_spent": self.amount_spent(),
                "currency": get_config().currency,
                "soft_max_experiment_payment": self.var.soft_max_experiment_payment,
                "hard_max_experiment_payment": self.var.hard_max_experiment_payment,
            }
        }

        participant_counts_by_module = self.get_participant_counts_by_module()

        for module_id in module_ids:
            module = self.timeline.modules[module_id]
            participant_counts = participant_counts_by_module[module_id]
            progress_info.update(
                module.get_progress_info(
                    participant_counts,
                )
            )

        return progress_info

    def get_participant_counts_by_module(self):
        counts = {module_id: {} for module_id in self.timeline.modules.keys()}

        for attr in ["started", "finished", "early_exited"]:
            col = getattr(ModuleState, attr)
            rows = (
                db.session.query(
                    ModuleState.module_id, func.count(ModuleState.id).label("count")
                )
                .filter(col)
                .group_by(ModuleState.module_id)
            ).all()
            rows = dict(rows)

            for module_id in counts.keys():
                counts[module_id][attr] = rows.get(module_id, 0)

        return counts

    @dashboard.route("/module/update_spending_limits", methods=["POST"])
    @staticmethod
    @login_required
    @with_transaction
    def update_spending_limits():
        hard_max_experiment_payment = request.values["hard_max_experiment_payment"]
        soft_max_experiment_payment = request.values["soft_max_experiment_payment"]
        exp = get_experiment()
        exp.var.set("hard_max_experiment_payment", float(hard_max_experiment_payment))
        exp.var.set("soft_max_experiment_payment", float(soft_max_experiment_payment))
        logger.info(
            f"Experiment variable 'hard_max_experiment_payment set' set to {hard_max_experiment_payment}."
        )
        logger.info(
            f"Experiment variable 'soft_max_experiment_payment set' set to {soft_max_experiment_payment}."
        )
        return success_response()

    @experiment_route("/node/<int:node_id>/fail", methods=["POST"])
    @staticmethod
    @login_required
    @with_transaction
    def fail_node(node_id):
        from dallinger.models import Node

        node = Node.query.with_for_update(of=Node).populate_existing().get(node_id)
        node.fail(reason="http_fail_route_called")
        return success_response()

    @experiment_route("/info/<int:info_id>/fail", methods=["POST"])
    @staticmethod
    @login_required
    @with_transaction
    def fail_info(info_id):
        from dallinger.models import Info

        info = Info.query.with_for_update(of=Info).populate_existing().get(info_id)
        info.fail(reason="http_fail_route_called")
        return success_response()

    @experiment_route("/trial/<int:trial_id>/fail", methods=["POST"])
    @staticmethod
    @login_required
    @with_transaction
    def fail_trial(trial_id):
        from .trial.main import Trial

        trial = Trial.query.with_for_update(of=Trial).populate_existing().get(trial_id)
        if trial is None:
            flask.abort(404)
        trial.fail(reason="http_fail_route_called")
        return success_response()

    @experiment_route("/chain/<int:chain_id>/grow", methods=["POST"])
    @experiment_route(  # until PsyNet 16
        "/network/<int:chain_id>/grow",
        methods=["POST"],
    )
    @classmethod
    @login_required
    @with_transaction
    @renamed_arguments(network_id="chain_id")
    def grow_chain(cls, chain_id):
        exp = get_experiment()

        chain = (
            BaseChain.query.with_for_update(of=[BaseChain])
            .populate_existing()
            .get(chain_id)
        )
        trial_maker = exp.timeline.get_trial_maker(chain.trial_maker_id)
        trial_maker.call_grow_chain(chain)
        return success_response()

    @experiment_route(
        "/chain/<int:chain_id>/call_async_post_grow",
        methods=["POST"],
    )
    @experiment_route(  # until PsyNet 16
        "/network/<int:chain_id>/call_async_post_grow_network",
        methods=["POST"],
    )
    @staticmethod
    @login_required
    @with_transaction
    @renamed_arguments(network_id="chain_id")
    def call_async_post_grow(chain_id):
        from .trial.main import BaseChainTrialMaker

        chain = (
            BaseChain.query.with_for_update(of=BaseChain)
            .populate_existing()
            .get(chain_id)
        )
        trial_maker = get_trial_maker(chain.trial_maker_id)
        assert isinstance(trial_maker, BaseChainTrialMaker)
        trial_maker.queue_async_post_grow(chain)
        return success_response()

    # Lucid recruitment specific route
    @experiment_route("/terminate_participant", methods=["GET"])
    @classmethod
    @with_transaction
    def terminate_participant(cls):
        """Terminate a Lucid respondent and send them back to their panel.

        An existing participant is only terminated by a request that carries
        their ``unique_id``. A bare ``RID`` or ``assignmentId`` is accepted only
        when no participant has that RID yet (for example the mobile-phone
        check on the ad page), so it can end only a session that has not
        started. A request whose ``assignmentId``, ``RID`` and ``unique_id``
        name different RIDs is refused, as is any request when several
        participants share the RID. Experiments that don't recruit through
        Lucid return 404.
        """
        recruiter = get_experiment().recruiter
        if not isinstance(recruiter, BaseLucidRecruiter):
            flask.abort(404)
        try:
            assignment_id = recruiter.requested_assignment_id(request)
        except ValueError as err:
            logger.warning("Refused /terminate_participant: %s", err)
            return error_response(error_text=str(err), status=400, simple=True)
        except LucidIdentifierMismatch as err:
            logger.warning("Refused /terminate_participant: %s", err)
            return error_response(
                error_text="This session could not be verified.",
                status=403,
                simple=True,
            )
        try:
            participant = recruiter.get_participant(assignment_id)
        except sqlalchemy.orm.exc.MultipleResultsFound:
            logger.error(
                "Refused /terminate_participant: several participants have "
                "Lucid RID '%s'.",
                assignment_id,
            )
            return error_response(
                error_text="This session could not be verified.",
                status=500,
                simple=True,
            )

        if participant is not None and not _request_carries_unique_id(participant):
            return error_response(
                error_text="This session could not be verified.",
                status=403,
                simple=True,
            )
        if participant is not None:
            recruiter.link_lucid_rid_to_participant(participant)

        # Don't terminate participants who have already completed the experiment.
        # This can happen due to race conditions when the page redirects to Lucid
        # after completion, triggering the beforeunload event.
        if participant is not None and participant.progress == 1:
            logger.info(
                f"Skipping termination for participant {participant.id} who has already completed (progress=1)."
            )
            external_submit_url = recruiter.external_submit_url(participant=participant)
            return render_template_with_translations(
                "exit_recruiter_lucid.html",
                external_submit_url=external_submit_url,
            )

        if participant is None:
            external_submit_url = recruiter.terminate_participant(
                assignment_id=assignment_id, reason=request.values.get("reason")
            )
        else:
            external_submit_url = recruiter.terminate_participant(
                participant=participant, reason=request.values.get("reason")
            )

        return render_template_with_translations(
            "exit_recruiter_lucid.html",
            external_submit_url=external_submit_url,
        )

    @dashboard.route("/change_lucid_status", methods=["POST"])
    @login_required
    def change_lucid_status():  # noqa F811
        """Set the Lucid survey status chosen on the dashboard's Lucid tab."""
        get_experiment().recruiter.change_lucid_status(request.values.get("status", ""))
        return success_response()

    @staticmethod
    def get_client_ip_address():
        if request.environ.get("HTTP_X_FORWARDED_FOR") is None:
            return request.environ["REMOTE_ADDR"]
        else:
            return request.environ["HTTP_X_FORWARDED_FOR"]

    @staticmethod
    def _stale_early_exit_response():
        """Refuse a Leave request whose offer no longer applies.

        The browser cannot fix a stale offer by retrying, so it reloads the
        page on this error code to pick up whatever the page now offers.
        """
        return error_response(
            error_text="This Leave offer is no longer current.",
            status=409,
            simple=True,
            error_code="stale_early_exit_offer",
        )

    @staticmethod
    def _skips_error_recovery_ui(recruiter, plan) -> bool:
        """Return whether this recruiter has nothing to ask after a fatal error."""
        return (
            plan is not None
            and plan.context is exit_domain.ExitContext.ERROR_RECOVERY
            and not recruiter.shows_error_recovery_page(plan)
        )

    @staticmethod
    def _error_recovery_handoff_is_live(plan) -> bool:
        """Return whether the error page may run a recruiter handoff.

        Submit, Continue, and auto-redirect are only valid while a tracked
        recovery plan is still prepared. Reused committed plans keep their
        explanation copy but must not arm those actions.
        """
        return (
            plan is not None
            and plan.context is exit_domain.ExitContext.ERROR_RECOVERY
            and plan.status is exit_domain.ExitPlanStatus.PREPARED
        )

    @staticmethod
    def _commit_stored_early_exit_plan(experiment, participant, recruiter=None):
        """Execute the stored plan if it is still prepared.

        The stored plan is the source of truth. Already committed plans are
        returned unchanged. This helper does not move the timeline cursor;
        Leave and recovery Continue own that navigation themselves. Skip-page
        recovery does rotate ``page_uuid`` so a stale ``/response`` cannot
        keep advancing. Pass the same recruiter used for the skip-page policy
        when one is already in hand; otherwise use the live session recruiter.
        """
        plan = exit_domain._stored_exit_plan(participant)
        if plan is None:
            return None
        if plan.status is exit_domain.ExitPlanStatus.COMMITTED:
            return plan
        recruiter = recruiter or experiment.recruiter
        recruiter.execute_early_exit_plan(experiment, participant, plan)
        committed = plan.mark_committed()
        participant.exit_plan = committed.to_dict()
        if Experiment._skips_error_recovery_ui(recruiter, committed):
            participant.page_count += 1
            participant.page_uuid = make_page_uuid(
                participant, participant.page_count, "skipped"
            )
        return committed

    @staticmethod
    def _enter_early_exit_release(experiment, participant) -> None:
        """Re-enter the release branch against the current stored plan.

        Always reset the branch so ``ImmediateExitLogic`` is evaluated after
        commit (no prepared recovery page) instead of advancing a stale index
        into a shorter page-maker list.
        """
        participant.pending_redirect = "early_exit_release"
        experiment.timeline.advance_page(experiment, participant)

    @staticmethod
    def _skipped_error_recovery_should_render_error_page(
        experiment, participant
    ) -> bool:
        """Return whether generic tracked recovery should show the error page.

        The plan is usually committed during the failing request. Worker-complete
        finalization runs on the next ``/timeline`` visit so it does not nest
        a participant lock inside that request's transaction. A leftover
        prepared skip-page plan is committed here before the error page.
        The participant is still told that an error occurred; recruiter exit
        is reserved for finished and voluntary-leave sessions.
        """
        plan = exit_domain._stored_exit_plan(participant)
        if plan is None:
            # Ordinary /response has no stored plan; skip recruiter lookup
            # so tests and pages without a loaded Dallinger config still work.
            return False
        return Experiment._skips_error_recovery_ui(experiment.recruiter, plan)

    @classmethod
    def _render_skipped_error_recovery(
        cls,
        experiment,
        participant,
        recruiter,
        plan,
        *,
        error_text=None,
        external_submit_url=None,
        locale=None,
    ):
        """Finalize the session, then explain that an error occurred.

        Worker-complete may expire or close the participant row, so the error
        page is rendered from values loaded before that step.
        """
        from types import SimpleNamespace

        from psynet.utils import get_locale

        snapshot = SimpleNamespace(
            id=getattr(participant, "id", None),
            assignment_id=getattr(participant, "assignment_id", None),
        )
        cls._ensure_worker_complete(experiment, participant)
        return cls._render_error_page(
            participant=snapshot,
            plan=plan,
            recruiter=recruiter,
            error_text=error_text,
            external_submit_url=external_submit_url,
            locale=get_locale() if locale is None else locale,
        )

    @experiment_route("/prepare_early_exit_plan/<assignment_id>", methods=["POST"])
    @classmethod
    @with_transaction
    def route_prepare_early_exit_plan(cls, assignment_id):
        """Prepare the Leave offer for the page on screen and return its confirmation.

        The browser asks once the participant clicks Leave, rather than each
        page carrying an offer from when it was rendered, as pages can be
        rendered before the server serves them. The page UUID can't be
        guessed without the participant's ``unique_id``, so only the
        participant's browser receives the offer.
        """
        try:
            participant = cls.get_participant_from_assignment_id(
                assignment_id, for_update=True
            )
        except (
            ValueError,
            sqlalchemy.orm.exc.NoResultFound,
            sqlalchemy.orm.exc.MultipleResultsFound,
        ):
            return error_response(
                error_text="No participant matches this assignment.",
                status=404,
                simple=True,
            )
        payload = request.get_json(silent=True) or {}
        page_uuid = payload.get("page_uuid") if isinstance(payload, dict) else None
        stored = exit_domain._stored_exit_plan(participant)
        if (
            not isinstance(page_uuid, str)
            or not participant.page_uuid
            or not hmac.compare_digest(
                page_uuid.encode(), participant.page_uuid.encode()
            )
            or participant.failed
            # An error-recovery offer or a committed exit must not be replaced.
            or (
                stored is not None
                and (
                    stored.context is exit_domain.ExitContext.ERROR_RECOVERY
                    or stored.status is exit_domain.ExitPlanStatus.COMMITTED
                )
            )
        ):
            return cls._stale_early_exit_response()
        experiment = get_experiment()
        page = experiment.timeline.get_current_elt(experiment, participant)
        if not isinstance(page, Page) or not page.early_exit_available(
            experiment, participant
        ):
            return cls._stale_early_exit_response()
        plan = experiment.prepare_voluntary_exit_plan(participant)
        return success_response(
            offer_id=plan.plan_id, confirmation=asdict(plan.confirmation)
        )

    @experiment_route("/execute_early_exit_plan/<assignment_id>", methods=["POST"])
    @classmethod
    @with_transaction
    def route_execute_early_exit_plan(cls, assignment_id):
        try:
            participant = cls.get_participant_from_assignment_id(
                assignment_id, for_update=True
            )
        except (
            ValueError,
            sqlalchemy.orm.exc.NoResultFound,
            sqlalchemy.orm.exc.MultipleResultsFound,
        ):
            return error_response(
                error_text="No participant matches this assignment.",
                status=404,
                simple=True,
            )
        try:
            plan = exit_domain.ExitPlan.from_dict(participant.exit_plan)
        except (AttributeError, KeyError, TypeError, ValueError):
            return cls._stale_early_exit_response()

        # The release URL carries the participant's unique_id, so only a
        # request that knows the plan's random id may receive it.
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict) or payload.get("plan_id") != plan.plan_id:
            return cls._stale_early_exit_response()
        release_url = f"/timeline?unique_id={participant.unique_id}"
        if (
            participant.early_exited
            or plan.status is exit_domain.ExitPlanStatus.COMMITTED
        ):
            return success_response(release_url=release_url)

        experiment = get_experiment()
        if participant.complete or (
            plan.context is not exit_domain.ExitContext.ERROR_RECOVERY
            and experiment.timeline.participant_is_in_end_logic(participant)
        ):
            # Voluntary Leave is stale once the participant reaches end logic.
            # Error recovery remains executable if an older queued failure
            # redirect raced with the recovery page.
            return cls._stale_early_exit_response()

        plan = cls._commit_stored_early_exit_plan(experiment, participant)
        if plan is None:
            return cls._stale_early_exit_response()
        if not cls._skips_error_recovery_ui(experiment.recruiter, plan):
            cls._enter_early_exit_release(experiment, participant)
        logger.info(
            "Executed early-exit plan %s (%s) for participant %s.",
            plan.plan_id,
            plan.path.value,
            participant.id,
        )
        return success_response(release_url=release_url)

    class _ServerTimingClock:
        """Record consecutive Server-Timing phase durations."""

        def __init__(self):
            self.started = time.perf_counter()
            self._mark = self.started
            self.phases = {}
            self._closed = set()

        def close(self, name):
            """Close ``name`` if it is still open."""
            if name in self._closed:
                return
            now = time.perf_counter()
            self.phases[name] = (now - self._mark) * 1000.0
            self._mark = now
            self._closed.add(name)

        def close_open(self, *names):
            """Close the first still-open name in ``names``."""
            for name in names:
                if name not in self._closed:
                    self.close(name)
                    return

        def elapsed_ms(self):
            """Return milliseconds since the clock started."""
            return (time.perf_counter() - self.started) * 1000.0

    @experiment_route("/timeline", methods=["GET"])
    @classmethod
    @with_transaction
    def route_timeline(cls):
        clock = cls._ServerTimingClock()
        unique_id = request.args.get("unique_id")
        mode = request.args.get("mode")
        participant_id = None

        try:
            _set_transaction_lock_timeout(
                get_config().get("timeline_lock_timeout_seconds")
            )
            try:
                participant = cls._get_request_participant_from_unique_id(
                    unique_id, for_update=True
                )
            except sqlalchemy.orm.exc.NoResultFound:
                return cls._unknown_participant_response()
            participant_id = participant.id
            clock.close("lock")
            experiment = get_experiment()
            response = cls._route_timeline(
                experiment, participant, mode, close_phase=clock.close
            )
        except Exception as error:
            clock.close_open("lock", "page", "barriers", "render")
            if not cls._is_transient_transaction_error(error):
                raise
            db.session.rollback()
            cls._log_transient_contention(
                "Timeline request",
                participant_id if participant_id is not None else unique_id,
                error,
            )
            response = cls.busy_response()
        return cls._apply_timeline_timing(
            response,
            participant_id=participant_id,
            phases=clock.phases,
            total_ms=clock.elapsed_ms(),
            mode=mode,
        )

    @experiment_route("/participant_status/<participant_id>", methods=["GET"])
    @classmethod
    @login_required
    @with_transaction
    def route_participant_status(cls, participant_id):
        """
        Describe the participant's current status for automated tests.

        Bots use this to check what the current page shows and what response
        to submit. The response is the status as JSON, unless the bot's
        response to the page includes files. In that case it is a zip file
        containing:

        - status.json: the status
        - bot_response_files/: the files that the participant would upload as
          a response to the page

        With ``?release_poll=1``, a bot that is awaiting its barrier's
        release gets only ``status``, ``page_uuid`` and
        ``page.awaiting_release``, so polling skips building the bot response.
        """
        from .sync import _waiting_visit_would_release

        participant = Bot.query.get(participant_id)
        at_page_maker_start = participant.elt_id[1:] == [-1]
        if at_page_maker_start or cls._pending_redirect_replaces_open_page(participant):
            # get_current_page will move the cursor, so take the row lock. Routine
            # polls stay unlocked so they don't block barrier checks' NOWAIT locks.
            participant = _lock_and_load_participant(Bot.query, participant_id)
        experiment = get_experiment()

        status = {"status": participant.status}

        if participant.status == "working":
            current_page = participant.get_current_page()
            awaiting_release = _waiting_visit_would_release(current_page, participant)
            if awaiting_release and request.args.get("release_poll") == "1":
                status["page"] = {"awaiting_release": True}
                status["page_uuid"] = participant.page_uuid
                return jsonify(status)
            bot_response = current_page.call__get_bot_response(experiment, participant)

            if not isinstance(bot_response, BotResponse):
                bot_response = BotResponse(answer=bot_response)

            text = current_page.plain_text
            if _is_timeline_hold(current_page):
                waiting_screen = current_page.waiting_screen_page(participant)
                text = (
                    waiting_screen.plain_text
                    if waiting_screen is not None
                    else as_plain_text(current_page.overlay_html(participant))
                )
            status["page"] = {
                "id": current_page.id,
                "label": current_page.label,
                "text": text,
                "time_estimate": current_page.time_estimate,
                "min_duration": current_page.min_duration,
                "is_timeline_hold": _is_timeline_hold(current_page),
                "is_wait_page": isinstance(current_page, WaitPage),
                "awaiting_release": awaiting_release,
                "barrier_id": getattr(current_page, "barrier_id", None),
                "bot_response": bot_response.__json__(),
            }
            if _is_timeline_hold(current_page):
                status["page"]["check_interval"] = current_page.check_interval
                status["page"]["can_resume"] = current_page.is_ready_to_resume(
                    experiment, participant
                )
        else:
            bot_response = None
        status["page_uuid"] = participant.page_uuid

        if not (bot_response and bot_response.blobs):
            return jsonify(status)

        with tempfile.TemporaryDirectory() as tempdir:
            zip_path = os.path.join(tempdir, "status.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("status.json", current_app.json.dumps(status))
                for key, blob in bot_response.blobs.items():
                    zf.write(blob.file, f"bot_response_files/{key}")
            return send_file(zip_path, mimetype="application/zip")

    @classmethod
    def _error_trial_context(cls, participant):
        """Return the trial, node and chain for an error report.

        The participant can be detached from the session after a rollback,
        in which case its current trial cannot be loaded. The error is then
        reported without trial context rather than failing again.
        """
        context = {"trial": None, "node": None, "chain": None}
        if participant is None:
            return context
        try:
            trial = participant.current_trial
            if trial is not None:
                context = {"trial": trial, "node": trial.node, "chain": trial.network}
        except DetachedInstanceError:
            identity = getattr(
                sqlalchemy_inspect(participant, raiseerr=False), "identity", None
            )
            logger.warning(
                "Could not load the current trial for participant %s while "
                "reporting an error, because it is detached from the database "
                "session. Reporting the error without trial context.",
                identity[0] if identity else None,
            )
        return context

    @classmethod
    def fail_participant_on_error(cls, participant, error):
        """Record the exception type without choosing the session outcome.

        Fatal-error recovery owns ``participant.fail("error_recovery")`` when
        it stores an error-recovery plan.
        """
        error_type = str(type(error))
        # convert error type like <class 'Exception'> to 'Exception'
        error_type = error_type.split("'")[1]
        participant.failure_tags.append(error_type)

    @classmethod
    def _participant_after_handled_error(cls, handled_error):
        """Re-load the participant after ``handle_error`` rolls back the session."""
        participant_id = getattr(handled_error, "participant_id", None)
        if participant_id is None:
            return None
        try:
            return cls.get_participant_from_participant_id(participant_id)
        except sqlalchemy.orm.exc.NoResultFound:
            logger.warning(
                "Could not recover participant %s after a handled error.",
                participant_id,
            )
            return None

    @classmethod
    def _prepare_tracked_fatal_recovery(cls, handled_error, error):
        """Store fatal recovery after rollback so later /timeline can render it."""
        participant = cls._participant_after_handled_error(handled_error)
        if participant is None:
            return None
        cls.fail_participant_on_error(participant, error)
        experiment = get_experiment()
        return cls._prepare_error_recovery_plan(
            experiment,
            experiment.recruiter,
            participant,
        )

    @classmethod
    def _ensure_worker_complete(cls, experiment, participant):
        """Idempotent server-side stand-in when /worker_complete never arrived.

        ``SuccessfulEndLogic`` marks ``complete`` before the Finish button posts
        ``/worker_complete``. A lost response or a Back/refresh onto
        ``/timeline`` must still stamp ``end_time`` and run recruiter completion
        hooks before redirecting to the exit page.
        """
        participant_id = participant.id
        locked = _lock_and_load_participant(Participant.query, participant_id)
        if locked is None or locked.end_time is not None:
            return
        locked.end_time = datetime.now()
        experiment.participant_task_completed(locked)
        status_and_action = locked.recruiter.on_task_completion()
        locked.status = status_and_action["new_status"]
        assignment_id = locked.assignment_id
        # Match Dallinger's /worker_complete ordering: release the participant
        # lock before a synchronous recruiter event opens further transactions.
        db.session.commit()
        action = status_and_action.get("action")
        if action is not None:
            from dallinger.experiment_server.worker_events import worker_function

            worker_function(
                event_type=action,
                assignment_id=assignment_id,
                participant_id=participant_id,
            )

    @staticmethod
    def _is_transient_transaction_error(error):
        return is_transient_transaction_error(error)

    @classmethod
    def _busy_response_after_transient(cls, error, participant_id, context):
        """Rollback and return HTTP 503 when ``error`` is retryable contention.

        Returns ``None`` when the error is not a lock timeout, deadlock, or
        serialization failure, so the caller can re-raise or handle it.
        """
        if not cls._is_transient_transaction_error(error):
            return None
        db.session.rollback()
        cls._log_transient_contention(context, participant_id, error)
        return cls.busy_response()

    @staticmethod
    def _log_transient_contention(context, participant, error):
        """Log retryable contention that is answered with HTTP 503 as one line.

        The client retries these requests, so a traceback adds noise without
        helping to diagnose anything.
        """
        route = (
            f"{request.method} {request.path}" if has_request_context() else "no route"
        )
        logger.warning(
            "%s (%s) hit transient database contention for participant %s "
            "and was answered with HTTP 503 for the client to retry: %s.",
            context,
            route,
            participant,
            type(getattr(error, "orig", None) or error).__name__,
        )

    @classmethod
    def _route_timeline(cls, experiment, participant, mode, *, close_phase=None):
        close = close_phase or (lambda _name: None)
        try:
            # Finished participants who hit Back from the exit page would
            # otherwise land on a stale first timeline page with no Next.
            # Progress reaches one before SuccessfulEndLogic marks completion,
            # so it is not sufficient evidence that the end pages have run.
            # Skip-page recovery still explains that an error occurred. Check
            # it before ``complete`` so a crashed session is not sent to
            # recruiter-exit, and so an unfinished crash does not resume the
            # timeline.
            if cls._skipped_error_recovery_should_render_error_page(
                experiment, participant
            ):
                plan = exit_domain._stored_exit_plan(participant)
                if not participant.complete:
                    plan = cls._commit_stored_early_exit_plan(experiment, participant)
                return cls._render_skipped_error_recovery(
                    experiment,
                    participant,
                    experiment.recruiter,
                    plan,
                )
            if participant.complete:
                exit_query = urlencode(
                    {
                        "participant_id": participant.id,
                        "unique_id": participant.unique_id,
                    }
                )
                cls._ensure_worker_complete(experiment, participant)
                return redirect(f"/recruiter-exit?{exit_query}")
            if mode not in (None, "json"):
                raise ValueError(
                    f"Unsupported /timeline mode '{mode}'. "
                    "Only mode=json remains supported on this route."
                )
            if not isinstance(participant, Bot):
                participant.client_ip_address = cls.get_client_ip_address()
            page = cls.get_current_page(experiment, participant)
            participant_id = participant.id
            unique_id = participant.unique_id
            db.session.commit()
            close("page")
            participant, page = cls._finalize_pending_timeline_barriers(
                experiment, participant, page
            )
            page_uuid = participant.page_uuid
            db.session.commit()
            close("barriers")
            rendered = cls._render_timeline_page_read_only(
                experiment=experiment,
                participant_id=participant_id,
                unique_id=unique_id,
                page_uuid=page_uuid,
                page=page,
                mode=mode,
            )
            close("render")
            return rendered
        except cls.HandledError as err:
            # HandledError.error_page re-fetches and prepares recovery. Those
            # writes must happen after rollback, not in a read-only transaction.
            db.session.rollback()
            error_page = err.error_page()
            db.session.commit()
            return error_page
        except Exception as err:
            if cls._is_transient_transaction_error(err):
                raise
            if os.getenv("PASSTHROUGH_ERRORS"):
                raise
            handled_error = cls.handle_error(
                err,
                participant=participant,
                **cls._error_trial_context(participant),
            )
            cls._prepare_tracked_fatal_recovery(handled_error, err)
            error_page = handled_error.error_page()
            db.session.commit()
            return error_page

    @classmethod
    def _render_page_read_only(
        cls, *, page, experiment, participant_id, page_uuid, kind
    ):
        with read_only_transaction():
            participant = (
                cls._participant_request_query()
                .filter_by(id=participant_id)
                .populate_existing()
                .one()
            )
            if participant.page_uuid != page_uuid:
                return None
            if kind == "json":
                rendered = jsonify(page.__json__(participant))
            elif kind == "fragment":
                rendered = cls._render_prepared_partial_timeline_payload(
                    page,
                    experiment,
                    participant,
                )
            elif kind == "full":
                rendered = page.render(experiment, participant)
            else:
                raise ValueError(f"Unknown read-only render kind: {kind!r}.")
            current_page_uuid = (
                db.session.query(Participant.page_uuid)
                .filter_by(id=participant_id)
                .scalar()
            )
            if current_page_uuid != page_uuid:
                return None
            return rendered

    @classmethod
    def _render_timeline_page_read_only(
        cls,
        *,
        experiment,
        participant_id,
        unique_id,
        page_uuid,
        page,
        mode,
    ):
        rendered = cls._render_page_read_only(
            page=page,
            experiment=experiment,
            participant_id=participant_id,
            page_uuid=page_uuid,
            kind="json" if mode == "json" else "full",
        )
        if rendered is None:
            if mode == "json":
                return jsonify(
                    {
                        "status": "stale",
                        "message": "Timeline advanced before rendering completed.",
                    }
                ), 409
            return redirect(f"/timeline?unique_id={unique_id}")
        return rendered

    @classmethod
    def _run_batch_item(cls, function, *, fail, **error_parents):
        """Run one item of a poller batch in a savepoint.

        Used by pollers that process many candidates in one transaction
        (chain growth, finalize backstop). If ``function`` raises, only its
        own changes are rolled back; the error is recorded in the batch's
        transaction, ``fail()`` marks the item failed, and the researcher is
        notified once the batch commits. If ``fail()`` itself raises, the
        ``error_parents`` objects are marked failed directly, without their
        failure cascades, so the item is not picked up again. A lock conflict
        or deadlock is only logged, so the next poll retries the item. The
        poller's transaction owner commits the batch as usual.

        ``function`` must not commit, roll back, call :meth:`handle_error`
        or commit external-call state; commits raise, and a savepoint could
        not make external-call state durable.

        Returns ``function()``'s result, or ``None`` if it raised.
        """
        try:
            with db.session.begin_nested():
                with forbid_commits("A background poller item"):
                    return function()
        except Exception as error:
            if is_transient_transaction_error(error):
                logger.warning(
                    "Poller item %s hit a lock conflict or deadlock; retrying "
                    "on the next poll.",
                    error_parents,
                    exc_info=True,
                )
                return None
            parents = cls._compile_error_parents(
                cls._identify_error_parents(**error_parents)
            )
            token, log_line_number = cls._record_error(error, **parents)
            _call_after_commit(
                partial(
                    cls.log_to_notifier,
                    token,
                    log_line_number,
                    formatted_traceback=traceback.format_exc(),
                    **parents,
                )
            )
            try:
                with db.session.begin_nested():
                    fail()
            except Exception as fail_error:
                if is_transient_transaction_error(fail_error):
                    logger.warning(
                        "Could not mark poller item %s as failed because of a "
                        "lock conflict; retrying on the next poll.",
                        error_parents,
                        exc_info=True,
                    )
                    return None
                logger.exception(
                    "fail() raised for poller item %s; marking the item "
                    "failed without its failure cascade.",
                    error_parents,
                )
                # Otherwise the item stays ready and fails again on every poll.
                try:
                    with db.session.begin_nested():
                        for obj in error_parents.values():
                            if not obj.failed:
                                obj.failed = True
                                obj.failed_reason = "poller_fail_callback_error"
                                obj.time_of_death = datetime.now()
                except Exception:
                    logger.exception(
                        "Could not mark poller item %s as failed; retrying on "
                        "the next poll.",
                        error_parents,
                    )
            return None

    @classmethod
    def handle_error(cls, error, **kwargs):
        """Roll back the failed work, save the error's record, then notify.

        ``kwargs`` are the ORM objects the error concerns (``participant``,
        ``trial``, ``async_job``, ...). They and their parents are recorded by
        ID; objects that were never saved, and values that are not ORM
        objects, are ignored. Because this rolls back and commits the
        session, call it from code that owns the transaction, not from
        inside a timeline step.
        """
        identities = cls._identify_error_parents(**kwargs)
        db.session.rollback()
        parents = cls._compile_error_parents(identities)
        token, log_line_number = cls._record_error(error, **parents)
        db.session.commit()
        cls.log_to_notifier(token, log_line_number, **parents)
        return cls.HandledError(**parents)

    @staticmethod
    def _identify_error_parents(**kwargs):
        """Return the identity of each persisted object, without loading it.

        After a failed flush the objects' attributes can no longer be loaded,
        and after the rollback, objects created in the failed transaction
        no longer exist; so we record identities before rolling back and
        reload the objects afterwards.
        """
        identities = {}
        for key, value in kwargs.items():
            state = sqlalchemy_inspect(value, raiseerr=False)
            if getattr(state, "identity", None) is not None:
                identities[key] = (state.mapper.class_, state.identity)
        return identities

    @staticmethod
    def _compile_error_parents(identities):
        """Reload the error's objects and return their and their parents' IDs."""
        parents = {}
        for key, (model, identity) in identities.items():
            value = db.session.get(model, identity)
            if value is not None:
                parents[key] = value
        types = [
            "async_job",
            "asset",
            "response",
            "trial",
            "node",
            "chain",
            "participant",
        ]
        for i, parent_type in enumerate(types):
            if parent_type in parents:
                parent = parents[parent_type]
                for grandparent_type in types[(i + 1) :]:
                    attribute = grandparent_type
                    if attribute == "chain" and parent_type in ("trial", "node"):
                        # Those of cued trials belong to a container, not a chain.
                        attribute = "network"
                    grandparent = getattr(parent, attribute, None)
                    if grandparent_type not in parents and grandparent is not None:
                        parents[grandparent_type] = grandparent
        return {f"{key}_id": value.id for key, value in parents.items()}

    class HandledError(Exception):
        def __init__(
            self, message=None, participant=None, participant_id=None, **kwargs
        ):
            super().__init__(message)
            self.participant = participant
            self.participant_id = participant_id

        def error_page(self):
            participant = self.participant
            if participant is None and self.participant_id is not None:
                try:
                    participant = Experiment.get_participant_from_participant_id(
                        self.participant_id
                    )
                except sqlalchemy.orm.exc.NoResultFound:
                    logger.warning(
                        "Could not recover participant %s while rendering a "
                        "handled-error page.",
                        self.participant_id,
                    )
            if participant is None:
                return Experiment.error_page()
            return Experiment._render_participant_error_page(participant)

    @classmethod
    def report_error(
        cls,
        error,
        **kwargs,
    ):
        """Log the error, add its record to the current transaction, and notify.

        The caller's transaction decides whether the record is saved;
        :meth:`handle_error` commits it after rolling back the failed work.
        """
        token, log_line_number = cls._record_error(error, **kwargs)
        cls.log_to_notifier(token, log_line_number, **kwargs)

    @classmethod
    def _record_error(cls, error, **kwargs):
        """Log the error and add its record; return its token and log line."""
        token = cls.generate_error_token()
        cls.log_to_stdout(error, token, **kwargs)
        try:
            log_line_number = find_log_line_number(f"err-{token}")
        except FileNotFoundError:
            log_line_number = None
        cls.log_to_db(error, token, log_line_number, **kwargs)
        return token, log_line_number

    @classmethod
    def generate_error_token(cls):
        return str(uuid.uuid4())[:8]

    @classmethod
    def log_to_stdout(cls, error, token, **kwargs):
        _ = error
        context = {**kwargs}
        print("\n")
        logger.error(
            "EXPERIMENT ERROR - err-%s:%s",
            token,
            context,
            exc_info=True,
        )
        print("\n")

    @classmethod
    def log_to_db(cls, error, token, log_line_number, **kwargs):
        """Add an :class:`~psynet.error.ErrorRecord` to the current transaction.

        Rendering runs in a read-only transaction, so errors reported while
        rendering are only logged and notified.
        """
        if _in_read_only_render():
            return
        # We considered running this function within its own database session,
        # but this proved incompatible with passing pre-existing SQLAlchemy objects
        # to the ErrorRecord constructor.
        trace = traceback.format_exc()
        record = ErrorRecord(
            error=error,
            traceback=trace,
            token=token,
            log_line_number=log_line_number,
            **kwargs,
        )
        db.session.add(record)

    @classmethod
    def log_to_notifier(cls, token, line_number, formatted_traceback=None, **kwargs):
        """Notify the researcher of an error, with the traceback being handled.

        Pass ``formatted_traceback`` when calling this outside the ``except``
        block, where :func:`traceback.format_exc` no longer sees the error.
        """
        if formatted_traceback is None:
            formatted_traceback = traceback.format_exc()
        url = cls.dashboard_url + "/logger"

        if line_number is not None:
            start = max(0, line_number - 10)
            end = line_number + 10

            url += f"?highlight={line_number}&start={start}&end={end}"

        error_txt = f"error (`{token}`)"
        text = f"An {cls.notifier.url(error_txt, url)} occurred:"
        text += "\n```" + formatted_traceback + "```"
        cls.notifier.notify(text)

    @classmethod
    @log_time_taken
    def get_current_page(cls, experiment, participant):
        replace_open_page = cls._pending_redirect_replaces_open_page(participant)
        if participant.elt_id[1:] == [-1] or replace_open_page:
            experiment.timeline.advance_page(experiment, participant)

        page = experiment.timeline.get_current_elt(experiment, participant)
        cls._pre_render(page, participant)

        return page

    @staticmethod
    def _pre_render(page, participant):
        """Run ``pre_render`` for the page and, on a timeline hold, its waiting screen."""
        if getattr(page, "_pre_rendered", False):
            # Already pre-rendered for this request, to compare it with the
            # trials prepared in advance.
            page._pre_rendered = False
        else:
            with forbid_commits(f"{type(page).__name__}.pre_render"):
                page.pre_render()
        if _is_timeline_hold(page):
            page.waiting_screen_page(participant)

    @classmethod
    def _prepare_resolved_timeline_page(cls, experiment, participant, page):
        """Run write-phase preparation for the page that will be rendered."""
        if page is None:
            return page
        cls._pre_render(page, participant)
        return page

    @staticmethod
    def _reapply_timeline_lock_timeout():
        """Restore ``SET LOCAL lock_timeout`` after a commit ends the previous one."""
        _set_transaction_lock_timeout(get_config().get("timeline_lock_timeout_seconds"))

    @classmethod
    def _reapply_lock_timeout_and_prepare(
        cls, experiment, participant, page, *, commit=False
    ):
        """Reapply ``SET LOCAL lock_timeout`` and prepare the page to render.

        GET /timeline commits before this helper's callers run, so the
        previous ``lock_timeout`` is gone. Ready-hold skips also commit
        before preparing the next page.
        """
        cls._reapply_timeline_lock_timeout()
        page = cls._prepare_resolved_timeline_page(experiment, participant, page)
        if commit and page is not None:
            db.session.commit()
        return participant, page

    @classmethod
    def _prepare_approved_inplace_page(cls, experiment, participant, page, payload):
        """Prepare an inplace page in the write phase and refresh its JSON.

        ``process_response`` serializes ``payload["page"]`` before this
        preparation. Same-session clients consume that object, so it must
        include contents and attributes assigned by ``pre_render()``.
        """
        cls._prepare_resolved_timeline_page(experiment, participant, page)
        payload["page"] = page.__json__(participant)
        return participant.page_uuid

    @classmethod
    def _finalize_pending_timeline_barriers(cls, experiment, participant, page):
        """Finish GET ``/timeline`` hold skip and any remaining arrival checks.

        ``POST /response`` does not call this. Hold-resume already holds the
        participant with ``NOWAIT`` and skips with ``_advance_past_ready_holds``
        in that write. See the page lifecycle docs (Timeline hold resume
        protocol).
        """
        from types import SimpleNamespace

        participant, page, checks, wait_for_claim = cls._resolve_get_timeline_hold(
            experiment, participant, page
        )
        if not checks:
            return participant, page
        result = SimpleNamespace(page=page, payload={})
        participant = cls._finalize_barrier_arrivals(
            experiment,
            participant.id,
            checks,
            result,
            serialize_page=False,
            wait_for_claim=wait_for_claim,
        )
        return cls._reapply_lock_timeout_and_prepare(
            experiment, participant, result.page, commit=True
        )

    @classmethod
    def _resolve_get_timeline_hold(cls, experiment, participant, page):
        """Re-read the live cursor, skip a ready hold, or recover a dropped check.

        ``GET /timeline`` commits before this runs, so expire-on-commit can
        leave ``page`` stale. A partner who already advanced this waiter must
        not be sent back onto that hold. A ready hold may skip only after
        blocking ``FOR UPDATE``. An unreleased barrier hold may recover a
        dropped last-arrival check without that lock, so the last arriver can
        still take waiters with ``NOWAIT``. Recovered waiter GETs try that
        visit claim but do not wait for it. Pending checks from this request
        and checks queued after a ready-hold skip wait only when
        ``Barrier.would_release`` is true, so a waiter arrival does not occupy
        a worker behind last-arrival. Last-arrival self-skips released holds
        in this GET; partners catch up on overlay wake.

        Returns
        -------
        participant, page, checks, wait_for_claim
            Remaining barrier instance ids to evaluate, and whether this GET
            may block on the visit claim. An empty ``checks`` list means this
            GET can render ``page``.
        """
        from .sync import (
            _hold_instance_id_for_page,
            _pending_checks_should_wait_for_claim,
            _take_pending_barrier_checks,
        )

        checks = _take_pending_barrier_checks()
        wait_for_claim = bool(checks) and _pending_checks_should_wait_for_claim(checks)
        if _is_timeline_hold(page):
            page = experiment.timeline.get_current_elt(experiment, participant)
            if not _is_timeline_hold(page):
                if not checks:
                    participant, page = cls._reapply_lock_timeout_and_prepare(
                        experiment, participant, page
                    )
                    return participant, page, [], False
        if not checks and _is_timeline_hold(page):
            if cls._timeline_hold_is_ready_to_resume(page, experiment, participant):
                participant, page, checks = cls._skip_ready_hold_on_get(
                    experiment, participant
                )
                if not checks:
                    participant, page = cls._reapply_lock_timeout_and_prepare(
                        experiment, participant, page
                    )
                    return participant, page, [], False
                wait_for_claim = _pending_checks_should_wait_for_claim(checks)
            else:
                instance_id = _hold_instance_id_for_page(participant, page)
                if instance_id:
                    checks = [instance_id]
                    wait_for_claim = False
        return participant, page, checks, wait_for_claim

    @staticmethod
    def _timeline_hold_is_ready_to_resume(page, experiment, participant):
        """Return whether GET may relock this hold, without timeout side effects.

        Missing ``is_ready_to_resume`` is treated as not ready. Do not fall
        back to ``prepare_resume_if_ready``; that can fail or time out the
        waiter before ``FOR UPDATE``.
        """
        is_ready = getattr(page, "is_ready_to_resume", None)
        if not callable(is_ready):
            return False
        return bool(is_ready(experiment, participant))

    @classmethod
    def _skip_ready_hold_on_get(cls, experiment, participant):
        """Relock this waiter, skip ready holds, commit, and re-read the cursor.

        Timeout and fail run only after ``FOR UPDATE``. The skip commits
        before ``pre_render()`` or stacked last-arrival checks so this waiter
        does not keep that lock. ``POST /response`` does not use this helper.
        """
        from .sync import _take_pending_barrier_checks

        cls._reapply_timeline_lock_timeout()
        locked = _lock_and_load_participant(
            experiment._participant_request_query(), participant.id
        )
        if locked is None:
            raise RuntimeError(
                f"Participant {participant.id} disappeared before timeline hold fallback."
            )
        participant = locked
        participant_id = participant.id
        page = experiment._advance_past_ready_holds(
            participant,
            experiment.timeline.get_current_elt(experiment, participant),
        )
        checks = _take_pending_barrier_checks()
        db.session.commit()
        participant = experiment._participant_request_query().get(participant_id)
        if participant is None:
            raise RuntimeError(
                f"Participant {participant_id} disappeared after timeline hold skip."
            )
        page = experiment.timeline.get_current_elt(experiment, participant)
        return participant, page, checks

    @classmethod
    def _relock_arriver_after_barrier_check(
        cls,
        experiment,
        participant_id,
        result,
        *,
        serialize_page,
        disappeared_after,
    ):
        """Expire, relock this arriver, skip ready holds, and commit.

        Barrier checks drop partner row locks before this runs. Last-arrival
        self-skips a hold it just released instead of first-painting it. A
        waiter ``NOWAIT`` miss uses the same path so a hold this request or
        the poller already released is not first-painted (T7 if still waiting).
        """
        db.session.expire_all()
        cls._reapply_timeline_lock_timeout()
        participant = _lock_and_load_participant(
            experiment._participant_request_query(), participant_id
        )
        if participant is None:
            raise RuntimeError(
                f"Participant {participant_id} disappeared after {disappeared_after}."
            )
        page = experiment._advance_past_ready_holds(
            participant,
            experiment.timeline.get_current_elt(experiment, participant),
        )
        if page is not None:
            result.page = page
            if serialize_page:
                result.payload["page"] = page.__json__(participant)
        db.session.commit()
        return participant, page

    @staticmethod
    def _next_stacked_barrier_checks(participant, page, walk):
        """Return the next instance ids to evaluate after a self-skip.

        Newly queued checks from the skip run first. An unprocessed live hold
        is evaluated even if the skip did not queue it. Last-arrival may
        recheck an already processed unfilled hold once (an empty locking
        SELECT can miss waiters that still belong to the visit). Waiter
        recovery must not wait for that claim on a second pass.
        """
        from .sync import _hold_instance_id_for_page, _take_pending_barrier_checks

        checks = _take_pending_barrier_checks()
        if checks:
            return checks
        instance_id = _hold_instance_id_for_page(participant, page)
        if instance_id and instance_id not in walk.processed:
            return [instance_id]
        if (
            instance_id
            and instance_id not in walk.rechecked
            and _is_timeline_hold(page)
        ):
            if not walk.allow_unfilled_recheck:
                return []
            walk.rechecked.add(instance_id)
            return [instance_id]
        return []

    @classmethod
    def _attempt_queued_barrier_checks(cls, checks, *, wait):
        """Run one queued-check pass and drop partner locks before returning."""
        from .sync import _run_pending_barrier_checks

        all_claimed = _run_pending_barrier_checks(checks, wait=wait)
        # Barrier checks can lock every waiter at the instance. Drop those
        # partner locks before reacquiring the submitting participant.
        db.session.commit()
        return all_claimed

    @classmethod
    def _run_queued_barrier_checks(cls, checks, *, wait=True):
        """Run queued checks, retrying a waiter or top-up group ``NOWAIT`` miss immediately once.

        Each attempt tries the extra-connection instance claim, then waits
        only if ``wait`` is true and another worker already holds it. Waiter
        and top-up group rows stay ``NOWAIT``. A blocking claim wait that
        times out raises (HTTP 503). The second attempt does not wait for a
        partner transaction to commit; it only retries the waiter or top-up
        group ``NOWAIT``. Reinstall
        ``lock_timeout`` before that retry because ``SET LOCAL`` ends at the
        check commit. If those misses continue, the caller first-paints the
        live cursor. Partners catch up on overlay wake; the 0.5s poller skips
        waiters only when it won the release. Unfilled waiter recovery
        (``wait=False``) also stops after the two immediate attempts so it
        does not occupy a worker behind last-arrival.
        """
        if cls._attempt_queued_barrier_checks(checks, wait=wait):
            return True
        cls._reapply_timeline_lock_timeout()
        return cls._attempt_queued_barrier_checks(checks, wait=wait)

    @classmethod
    def _finalize_barrier_arrivals(
        cls,
        experiment,
        participant_id,
        checks,
        result,
        *,
        serialize_page=True,
        wait_for_claim=True,
    ):
        """Run queued arrival checks in short transactions before rendering.

        Hold-release websocket wakes from these inner commits publish as soon
        as each check commits. Last-arrival does not skip partner cursors, so
        partners may overlay-resume while this request still renders.

        ``serialize_page`` is for ``POST /response`` inplace JSON. ``GET
        /timeline`` renders HTML from ``result.page`` and skips that extra
        ``__json__``. ``wait_for_claim`` is the first-pass gate from
        ``Barrier.would_release``. Nested checks after a skip peek again.
        Unfilled waiter GET recovery passes ``False`` so those requests do
        not sit in ``lock_timeout`` behind the visit claim.
        """
        from .sync import (
            _MAX_BARRIER_WALK_PASSES,
            _barrier_walk_budget,
            _pending_checks_should_wait_for_claim,
        )

        if not checks:
            raise RuntimeError(
                "Barrier arrival finalize requires at least one queued check."
            )
        walk = _BarrierFinalizeWalk(
            processed=set(),
            rechecked=set(),
            wait_this=wait_for_claim,
            allow_unfilled_recheck=wait_for_claim,
        )
        for can_work in _barrier_walk_budget():
            if not can_work:
                raise RuntimeError(
                    "Barrier arrival finalize did not settle after "
                    f"{_MAX_BARRIER_WALK_PASSES} passes."
                )
            walk.processed.update(checks)
            cls._reapply_timeline_lock_timeout()
            all_claimed = cls._run_queued_barrier_checks(checks, wait=walk.wait_this)
            participant, page = cls._relock_arriver_after_barrier_check(
                experiment,
                participant_id,
                result,
                serialize_page=serialize_page,
                disappeared_after=(
                    "a missed barrier arrival check"
                    if not all_claimed
                    else "barrier arrival"
                ),
            )
            if not all_claimed:
                return participant
            checks = cls._next_stacked_barrier_checks(participant, page, walk)
            walk.wait_this = bool(checks) and _pending_checks_should_wait_for_claim(
                checks
            )
            if not checks:
                return participant

    @staticmethod
    def _render_prepared_partial_timeline_payload(page, experiment, participant):
        """
        Render a prepared page as the internal inplace fragment payload.

        ``pre_render()`` must already have run in the committed write phase.
        """
        html = page.render(experiment, participant, partial_mode=True)
        payload = {"html": html, "page_uuid": participant.page_uuid}
        upcoming = page._upcoming_pages_payload(experiment, participant)
        if (
            upcoming is not None
            or page._cannot_be_rendered_early_because() is None
            or page._module_shows_the_next_trials()
        ):
            # Tells the browser whether its page modules can show this page, or
            # whether a page it swapped in, rendered earlier, still shows what
            # the server shows now.
            payload["layout_key"] = page.layout_key(html, experiment, participant)
        if upcoming is not None:
            payload["upcoming_pages"] = upcoming
        previous = page._previous_page_payload(experiment, participant)
        if previous is not None:
            payload["previous_page"] = previous
        return payload

    @experiment_route("/timeline/arrival_notice", methods=["GET"])
    @classmethod
    @with_transaction
    def get_arrival_notice(cls):
        """Return the current partner-ready notice for the arrival websocket.

        Redis pub/sub can miss a partner who arrived before this socket
        subscribed. The browser fetches this snapshot on open.
        """
        from .sync import arrival_notice_payload

        return arrival_notice_payload(request.args.get("uniqueId"))

    @experiment_route("/timeline/group_prompt", methods=["GET"])
    @classmethod
    @with_transaction
    def get_group_prompt(cls):
        """Draw a live group display again after members joined or left."""
        from .group_prompt import redrawn_group_html

        return redrawn_group_html(
            request.args.get("uniqueId"), request.args.get("token")
        )

    @experiment_route("/timeline/waiting_status", methods=["GET"])
    @classmethod
    @with_transaction
    def get_waiting_status(cls):
        """Tell a waiting page whether its barrier has released the participant."""
        from .sync import waiting_status_payload

        return waiting_status_payload(
            request.args.get("uniqueId"),
            request.args.get("barrierId"),
        )

    @experiment_route("/live_game/players", methods=["GET"])
    @classmethod
    @with_transaction
    def get_live_game_players(cls):
        """Tell a game page how to show the players of its game, once its
        views show players it doesn't know yet, such as one who joined the
        game while it runs."""
        from .live_game.control import _players_payload

        return _players_payload(
            request.args.get("uniqueId"), request.args.get("playId")
        )

    @experiment_route("/timeline/progress_and_reward", methods=["GET"])
    @classmethod
    @with_transaction
    def get_progress_and_reward(cls):
        participant = Participant.query.filter_by(
            unique_id=request.args.get("uniqueId")
        ).one_or_none()
        if participant is None:
            return cls._unknown_participant_response()
        progress_percentage = round(participant.progress * 100)
        data = {
            "progressPercentage": progress_percentage,
            "progressPercentageStr": f"{progress_percentage}%",
        }
        if get_experiment().show_reward:
            time_reward = participant.time_reward
            performance_reward = participant.performance_reward
            total_reward = participant.calculate_reward()
            data["reward"] = {
                "time": time_reward,
                "performance": performance_reward,
                "total": total_reward,
            }
        return data

    @staticmethod
    def _server_timing_header(phases):
        """Return a ``Server-Timing`` value from millisecond phase timings."""
        return ", ".join(
            f"{name};dur={float(ms):.1f}"
            for name, ms in phases.items()
            if ms is not None
        )

    @classmethod
    def _attach_server_timing(cls, response, phases):
        """Return ``response`` with a ``Server-Timing`` header."""
        flask_response = (
            response if hasattr(response, "headers") else make_response(response)
        )
        flask_response.headers["Server-Timing"] = cls._server_timing_header(phases)
        return flask_response

    @staticmethod
    def _server_timing_metrics(phase_names, phases, total_ms):
        """Return closed phases plus ``app``.

        Unclosed names are omitted so a lock timeout cannot look like
        ``lock;dur=0``. ``app`` is handler time; browser wall minus ``app`` is
        queueing plus network.
        """
        metrics = {name: phases[name] for name in phase_names if name in phases}
        metrics["app"] = total_ms
        return metrics

    @staticmethod
    def _format_timing_ms(metrics, name):
        """Return a log token for a phase, or ``-`` if it never closed."""
        value = metrics.get(name)
        return "-" if value is None else f"{value:.0f}"

    @classmethod
    def _apply_timeline_timing(
        cls, response, *, participant_id, phases, total_ms, mode
    ):
        """Attach ``Server-Timing`` phases and log GET /timeline duration.

        The log line is at INFO only for slow requests (see ``_SLOW_REQUEST_MS``).

        ``lock`` is the participant ``FOR UPDATE`` on the bare row plus the
        participant load that follows it (two statements). ``page`` is
        ``get_current_page`` through the first commit. ``barriers`` is hold
        skip plus last-arrival checks. ``render`` is the HTML or JSON body.
        Unclosed phases are omitted rather than reported as zero.
        """
        metrics = cls._server_timing_metrics(
            ("lock", "page", "barriers", "render"), phases, total_ms
        )
        flask_response = cls._attach_server_timing(response, metrics)
        logger.log(
            _request_timing_log_level(total_ms),
            "GET /timeline timing participant=%s pid=%s "
            "lock_ms=%s page_ms=%s barriers_ms=%s render_ms=%s "
            "total_ms=%.0f mode=%s",
            participant_id if participant_id is not None else "-",
            os.getpid(),
            cls._format_timing_ms(metrics, "lock"),
            cls._format_timing_ms(metrics, "page"),
            cls._format_timing_ms(metrics, "barriers"),
            cls._format_timing_ms(metrics, "render"),
            total_ms,
            mode or "-",
        )
        return flask_response

    @classmethod
    def _apply_response_timing(
        cls,
        response,
        *,
        participant_id,
        hold_resume,
        page_type,
        submission,
        barrier_checks,
        phases,
        total_ms,
    ):
        """Attach ``Server-Timing`` and log POST /response phase durations.

        The log line is at INFO only for slow requests (see ``_SLOW_REQUEST_MS``).

        ``process`` is ``process_response``. ``barriers`` is queued last-arrival
        work. ``render`` includes inplace prepare plus fragment rendering.
        Unclosed phases are omitted rather than reported as zero.
        """
        metrics = cls._server_timing_metrics(
            ("process", "barriers", "render"), phases, total_ms
        )
        flask_response = cls._attach_server_timing(response, metrics)
        logger.log(
            _request_timing_log_level(total_ms),
            "POST /response timing participant=%s hold_resume=%s inplace=%s pid=%s "
            "process_ms=%s barriers_ms=%s render_ms=%s total_ms=%.0f "
            "barrier_checks=%s page=%s submission=%s",
            participant_id,
            int(bool(hold_resume)),
            int(bool(get_config().get("inplace_timeline_transitions"))),
            os.getpid(),
            cls._format_timing_ms(metrics, "process"),
            cls._format_timing_ms(metrics, "barriers"),
            cls._format_timing_ms(metrics, "render"),
            total_ms,
            barrier_checks,
            page_type or "-",
            submission or "-",
        )
        return flask_response

    @experiment_route("/response", methods=["POST"])
    @classmethod
    @with_transaction
    def route_response(cls):
        from .sync import _take_pending_barrier_checks

        clock = cls._ServerTimingClock()
        participant_id = None
        timeline_hold_resume = False
        barrier_checks = 0
        page = None
        submission = None

        def finish(response):
            return cls._apply_response_timing(
                response,
                participant_id=participant_id,
                hold_resume=timeline_hold_resume,
                page_type=None if page is None else type(page).__name__,
                submission=submission,
                barrier_checks=barrier_checks,
                phases=clock.phases,
                total_ms=clock.elapsed_ms(),
            )

        # Read the whole body before any SQL, so a slow upload does not hold
        # a transaction (and a pooled server connection) open.
        json_data = json.loads(request.values["json"])
        blobs = request.files.to_dict()
        if not isinstance(json_data.get("page_uuid"), str):
            return error_response(
                error_text="page_uuid must be a string.", status=400, simple=True
            )

        exp = get_experiment()
        _set_transaction_lock_timeout(get_config().get("timeline_lock_timeout_seconds"))

        participant_id = get_arg_from_dict(json_data, "participant_id")
        page_uuid = get_arg_from_dict(json_data, "page_uuid")
        raw_answer = get_arg_from_dict(
            json_data, "raw_answer", use_default=True, default=NoArgumentProvided
        )
        answer = get_arg_from_dict(
            json_data, "answer", use_default=True, default=NoArgumentProvided
        )
        metadata = get_arg_from_dict(json_data, "metadata")
        include_timeline_fragment = get_arg_from_dict(
            json_data, "include_timeline_fragment", use_default=True, default=True
        )
        timeline_hold_resume = bool(
            get_arg_from_dict(
                json_data, "timeline_hold_resume", use_default=True, default=False
            )
        )
        client_ip_address = cls.get_client_ip_address()
        # These are only passed when true, so process_response overrides
        # written before the keywords existed keep working.
        flags = {
            flag: True
            for flag in ("interrupted", "back")
            if get_arg_from_dict(json_data, flag, use_default=True, default=False)
        }

        try:
            result = exp.process_response(
                participant_id,
                raw_answer,
                blobs,
                metadata,
                page_uuid,
                client_ip_address,
                answer,
                timeline_hold_resume=timeline_hold_resume,
                **flags,
            )
        except Exception as error:
            clock.close_open("process", "barriers", "render")
            busy = cls._busy_response_after_transient(
                error,
                participant_id,
                "Response",
            )
            if busy is not None:
                submission = "busy"
                return finish(busy)
            raise
        clock.close("process")

        page = result.page
        submission = (result.payload or {}).get("submission")
        if result.flask_response is not None:
            return finish(result.flask_response)
        if result.skip_write:
            # Drop any identity-map dirties from the read-only overlay check
            # so this POST cannot keep FOR UPDATE or commit wait accounting.
            db.session.rollback()
            clock.close("barriers")
            clock.close("render")
            return finish(success_response(**result.payload))

        pending_barrier_checks = _take_pending_barrier_checks()
        barrier_checks = len(pending_barrier_checks)

        write_committed = False
        try:
            payload = result.payload
            participant = None
            page = result.page
            page_uuid_after_response = None
            render_fragment = False
            approved = payload.get("submission") == "approved"
            submission = payload.get("submission")
            if approved and pending_barrier_checks:
                from .sync import _pending_checks_should_wait_for_claim

                db.session.commit()
                write_committed = True
                participant = cls._finalize_barrier_arrivals(
                    exp,
                    participant_id,
                    pending_barrier_checks,
                    result,
                    wait_for_claim=_pending_checks_should_wait_for_claim(
                        pending_barrier_checks
                    ),
                )
                payload = result.payload
                page = result.page
                submission = payload.get("submission")
            clock.close("barriers")
            if (
                approved
                and include_timeline_fragment
                and get_config().get("inplace_timeline_transitions")
            ):
                if page is None:
                    raise RuntimeError(
                        "Approved response did not retain its resolved page."
                    )
                if participant is None:
                    participant = cls._participant_request_query().get(participant_id)
                if _is_timeline_hold(page):
                    render_fragment = page.waiting_screen_page(participant) is not None
                else:
                    render_fragment = not page.requires_full_page_reload
                if render_fragment:
                    page_uuid_after_response = cls._prepare_approved_inplace_page(
                        exp, participant, page, payload
                    )
            if result.recording_response_id is not None:
                from .media_upload import _refresh_recording_receipt

                if participant is None:
                    participant = cls._participant_request_query().get(participant_id)
                _refresh_recording_receipt(
                    result.recording_response_id, participant, payload
                )
            db.session.commit()
            write_committed = True
        except Exception as err:
            clock.close_open("barriers", "render")
            if write_committed:
                return finish(
                    cls._handle_response_render_error(
                        exp, participant_id, err, _recording_receipts(result.payload)
                    )
                )
            return finish(cls._handle_response_prepare_error(exp, participant_id, err))

        if render_fragment:
            try:
                fragment = cls._render_page_read_only(
                    page=page,
                    experiment=exp,
                    participant_id=participant_id,
                    page_uuid=page_uuid_after_response,
                    kind="fragment",
                )
            except Exception as err:
                clock.close("render")
                if os.getenv("PASSTHROUGH_ERRORS"):
                    raise
                return finish(
                    cls._handle_response_render_error(
                        exp, participant_id, err, _recording_receipts(payload)
                    )
                )
            clock.close("render")
            if fragment is None:
                payload = exp._stale_page_payload()
                submission = "rejected"
            else:
                payload["timeline_fragment"] = fragment
                return finish(success_response(**payload))

        clock.close("render")
        if payload.get("submission") == "rejected":
            if "retry_after" in payload or payload.get("stale_page"):
                # Not the participant's to correct, so response_rejected
                # isn't told: the page resends the response or reloads.
                logger.info("The response was refused: %r.", payload["message"])
                return finish(success_response(**payload))
            return finish(exp.response_rejected(payload["message"]))
        return finish(success_response(**payload))

    @classmethod
    def _handle_response_prepare_error(cls, experiment, participant_id, error):
        """Handle errors before the response write is committed.

        Transient database contention is retryable because the participant
        state has not advanced yet.
        """
        if os.getenv("PASSTHROUGH_ERRORS"):
            raise error
        busy = cls._busy_response_after_transient(
            error,
            participant_id,
            "Response preparation",
        )
        if busy is not None:
            return busy
        db.session.rollback()
        return cls._handle_response_fatal_error(experiment, participant_id, error)

    @classmethod
    def _approved_timeline_reload_response(
        cls, experiment, participant_id, recording_receipts=None
    ):
        """Return an approved payload that forces GET /timeline.

        Used after the response write committed but a later relock or render
        failed. The client must not retry the same POST (page_uuid advanced),
        so the reply keeps any committed recording receipts for upload.
        """
        try:
            participant = cls._participant_request_query().get(participant_id)
            if participant is None:
                return None
            page = experiment.timeline.get_current_elt(experiment, participant)
            if page is None:
                return None
            payload = experiment._approved_payload(participant, page)
            attributes = payload["page"].setdefault("attributes", {})
            attributes["requires_full_page_reload"] = True
            return success_response(**payload, **(recording_receipts or {}))
        except Exception:
            logger.warning(
                "Could not build a reload payload after post-commit contention "
                "for participant %s.",
                participant_id,
                exc_info=True,
            )
            return None

    @classmethod
    def _handle_response_render_error(
        cls, experiment, participant_id, error, recording_receipts=None
    ):
        """Handle errors after the response write is committed.

        Never returns busy/503 here: the page_uuid has already advanced, so a
        client retry would look like a multi-tab conflict. Transient lock
        timeouts after that commit are recovered with an approved reload so
        the next GET /timeline can follow the live cursor.
        """
        if os.getenv("PASSTHROUGH_ERRORS"):
            raise error
        transient = cls._is_transient_transaction_error(error)
        if transient:
            logger.warning(
                "Response rendering hit transient contention after commit for "
                "participant %s.",
                participant_id,
                exc_info=True,
            )
        else:
            logger.exception(
                "Response rendering failed after commit for participant %s.",
                participant_id,
            )
        db.session.rollback()
        if transient:
            reload_response = cls._approved_timeline_reload_response(
                experiment, participant_id, recording_receipts
            )
            if reload_response is not None:
                return reload_response
        return cls._handle_response_fatal_error(experiment, participant_id, error)

    @classmethod
    def _record_fatal_response_error(cls, experiment, error, participant):
        """Prepare tracked recovery and return the /response error payload.

        ``handle_error`` rolls back, so recovery must be prepared afterwards
        in this same request. The client still receives JSON and navigates
        to ``/timeline?unique_id=...`` to render the stored plan.
        """
        if isinstance(error, experiment.HandledError):
            handled = error
        else:
            handled = experiment.handle_error(
                error,
                participant=participant,
                **cls._error_trial_context(participant),
            )
        cls._prepare_tracked_fatal_recovery(handled, error)
        return error_response(
            error_text="There was an error processing this response.",
            status=500,
            simple=True,
        )

    @classmethod
    def _handle_response_fatal_error(cls, experiment, participant_id, error):
        participant = Participant.query.get(participant_id)
        return cls._record_fatal_response_error(experiment, error, participant)

    @experiment_route("/log/<level>/<unique_id>", methods=["POST"])
    @classmethod
    @with_transaction
    def http_log(cls, level, unique_id):
        try:
            participant = cls.get_participant_from_unique_id(unique_id)
        except sqlalchemy.orm.exc.NoResultFound:
            return cls._unknown_participant_response()

        message = request.values["message"]

        assert level in ["warning", "info", "error"]

        string = f"[CLIENT {participant.id}]: {message}"

        if level == "info":
            # Browsers send several of these per page.
            logger.debug(string)
        elif level == "warning":
            logger.warning(string)
        elif level == "error":
            logger.error(string)
        else:
            raise RuntimeError("This shouldn't happen.")

        return success_response()

    @staticmethod
    def extra_routes():
        raise RuntimeError(
            "\n\n"
            + "Due to a recent update, the following line is no longer required in PsyNet experiments:\n\n"
            + "extra_routes = Exp().extra_routes()\n\n"
            + "Please delete it from your experiment.py file and try again.\n"
        )

    @experiment_route(
        "/participant_opened_devtools/<unique_id>",
        methods=["POST"],
    )
    @classmethod
    @with_transaction
    def participant_opened_devtools(cls, unique_id):
        try:
            participant = cls.get_participant_from_unique_id(unique_id)
        except sqlalchemy.orm.exc.NoResultFound:
            return cls._unknown_participant_response()

        participant.var.opened_devtools = True

        return success_response()

    def monitoring_statistics(self, **kwarg):
        stats = super().monitoring_statistics(**kwarg)

        del stats["Infos"]

        stats["Trials"] = OrderedDict(
            (
                ("count", Trial.query.count()),
                ("failed", Trial.query.filter_by(failed=True).count()),
            )
        )

        return stats

    def network_structure(
        self,
        network_roles=None,
        network_ids=None,
        collapsed=False,
        transformations=False,
    ):
        """Return network monitor payload with PsyNet trials in the infos slot.

        Dallinger's network monitor still expects an ``infos`` list linked to
        nodes via ``origin_id``. PsyNet trials live in the ``trial`` table and
        use ``node_id``, so we substitute trial rows and alias ``origin_id``.
        """
        structure = super().network_structure(
            network_roles=network_roles,
            network_ids=network_ids,
            collapsed=collapsed,
            transformations=transformations,
        )
        if collapsed:
            return structure

        trials = self.summarize_table("trial", network_roles, network_ids)
        structure["infos"] = _trials_as_network_monitor_infos(trials)
        return structure

    def check_consents(self):
        if (
            deployment_info.read("is_local_deployment")
            and deployment_info.read("mode") == "debug"
        ):
            return
        try:
            self.timeline.check_consents(self)
        except RuntimeError as e:
            if deployment_info.read("mode") != "sandbox":
                raise
            raise RuntimeError(
                f"{e} For a debug deploy, you can also skip the consent checks with "
                "--no-consent."
            ) from None


bridge_renamed_members(Experiment, _RENAMED_EXPERIMENT_MEMBERS)
Experiment.SuccessfulEndLogic = SuccessfulEndLogic
Experiment.UnsuccessfulEndLogic = UnsuccessfulEndLogic
Experiment.RejectedConsentLogic = RejectedConsentLogic


def handle_shutdown_signal(signum, frame):
    """Shut down on SIGINT or SIGTERM.

    Dallinger's server processes (``dallinger_heroku_web``, ``_worker`` and
    ``_clock``) exit with status 0, and the clock first records that the
    experiment went offline. Other processes, such as ``psynet`` commands,
    bots and tests, raise :class:`KeyboardInterrupt` on SIGINT and
    ``SystemExit(128 + signum)`` on SIGTERM, so that their cleanup runs and
    they exit with a failure status.

    This is installed when the module is imported, so it replaces handlers
    installed before then, such as those of gunicorn's workers, and is
    replaced by those installed later, such as those of RQ's ``work()``.
    A clock stopped before its configuration has loaded, for example by
    Ctrl+C while it reimports the experiment after a code change, exits
    without recording anything: loading the configuration would import the
    half-imported experiment again and fail.
    """
    process_name = os.path.basename(sys.argv[0])
    config = dallinger.config.config
    if process_name.endswith("clock") and config is not None and config.ready:
        Experiment.record_experiment_status(online=False)
        Experiment.notifier.notify("Experiment was taken down ⛔️")
    if process_name.startswith("dallinger_heroku_") or process_name.endswith("clock"):
        sys.exit(0)
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    raise SystemExit(128 + signum)


signal.signal(signal.SIGTERM, handle_shutdown_signal)
signal.signal(signal.SIGINT, handle_shutdown_signal)


@register_table
class ExperimentConfig(SQLBase, SQLMixin):
    """
    This SQL-backed class provides a way to store experiment configuration variables
    that can change over the course of the experiment.
    See :class:`psynet.experiment.Experiment` documentation for example usage.
    """

    __tablename__ = "experiment"

    # Removing these fields because they don't make much sense for the experiment configuration object
    creation_time = None
    failed = None
    failed_reason = None
    time_of_death = None


def _patch_dallinger_models():
    # There are some Dallinger functions that rely on the ability to look up
    # models by name in dallinger.models. One example is the code for
    # generating dashboard tabs for SQL object types. We therefore need
    # to patch in certain PsyNet classes so that Dallinger can access them.
    dallinger.models.Trial = Trial
    dallinger.models.Response = Response


_patch_dallinger_models()


def import_local_experiment():
    """Load the local experiment package, module, and class.

    Returns a dict with ``package`` (the ``dallinger_experiment`` package),
    ``module`` (the ``experiment`` module), and ``class`` (the Experiment
    subclass). Dallinger already imports the experiment directory as a
    package, so siblings of ``experiment.py`` use ``from . import my_module``.
    This function does not put the experiment directory on ``sys.path``.

    Notes
    -----
    TODO: Is it a problem if we try to import_local_experiment before
    config.load() has been called?
    """
    ensure_experiment_directory_name_does_not_conflict()
    dallinger_get_config()

    import dallinger.experiment

    with loading_experiment_classes():
        dallinger.experiment.load()

        dallinger_experiment = sys.modules.get("dallinger_experiment")

        try:
            module = dallinger_experiment.experiment
        except AttributeError as e:
            raise Exception(
                f"Possible ModuleNotFoundError in your experiment's experiment.py file. "
                f'Please check your imports!\nOriginal error was "AttributeError: {e}"'
            )

        return {
            "package": dallinger_experiment,
            "module": module,
            "class": dallinger.experiment.load(),  # TODO - use the class as loaded above instead?
        }


@cache
def get_experiment() -> Experiment:
    """
    Returns an initialized instance of the experiment class.
    """
    return import_local_experiment()["class"]()


def _run_parallel_test(n_bots, time_factor, stagger_interval_s, check_bots):
    """Run ``n_bots`` bots at once, each in its own thread, then check them.

    This backs ``psynet test`` with ``test_mode = "parallel"``. The first bot
    error is re-raised once every bot has finished.
    """
    logger.info(f"Testing experiment with {n_bots} parallel bots...")
    experiment = get_experiment()
    errors = []

    def run_bot():
        try:
            experiment.run_bot(BotDriver(), time_factor=time_factor)
        # pytest.fail() and pytest.skip() raise BaseException subclasses.
        except BaseException as err:
            logger.exception("Bot failed.")
            errors.append(err)
        finally:
            db.session.remove()

    threads = []
    for i in range(n_bots):
        if i > 0:
            time.sleep(stagger_interval_s)
        thread = threading.Thread(
            target=run_bot, name=f"psynet-bot-{i + 1}", daemon=True
        )
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]

    with transaction():
        check_bots(Bot.query.all())


@cache
def _dashboard_login_cookies(base_url):
    """Log in to the dashboard at ``base_url`` and return the login's cookies.

    Cached with :func:`functools.cache` so that
    :func:`~psynet.utils.clear_all_caches` forgets logins to servers that tests
    have since replaced at the same URL.
    """
    return get_authenticated_session(base_url).cookies


_dashboard_sessions = threading.local()


def _thread_dashboard_session(base_url):
    """Return this thread's dashboard session for ``base_url``, sharing one login."""
    cookies = _dashboard_login_cookies(base_url)
    sessions = vars(_dashboard_sessions).setdefault("by_url", {})
    login, session = sessions.get(base_url, (None, None))
    if login is not cookies:
        session = keep_alive_session()
        session.cookies.update(cookies)
        sessions[base_url] = (cookies, session)
    return session


@cache
def get_trial_maker(trial_maker_id) -> TrialMaker:
    """Return the trial maker with the given ID from the experiment's timeline."""
    exp = get_experiment()
    return exp.timeline.get_trial_maker(trial_maker_id)


def in_deployment_package():
    return os.path.exists("DEPLOYMENT_PACKAGE")


def _identify_config_override_source(key):
    """Identify which configuration source overrides an experiment.py value."""
    if key in os.environ:
        return "an environment variable"

    return "another configuration source"


# Dallinger defines various HTTP routes that provide access to database content.
# We disable the following HTTP routes in PsyNet experiments because they could
# in theory leak personal data or be used to manipulate the state of the
# experiment. Most data should instead be transferred via authenticated PsyNet routes.
_protected_routes = [
    "/network/<network_id>",
    "/question/<participant_id>",
    "/node/<int:node_id>/neighbors",
    "/node/<participant_id>",
    "/participant/<participant_id>",
    "/node/<int:node_id>/vectors",
    "/node/<int:node_id>/connect/<int:other_node_id>",
    "/info/<int:node_id>/<int:info_id>",
    "/node/<int:node_id>/infos",
    "/node/<int:node_id>/received_infos",
    "/tracking_event/<int:node_id>",
    "/info/<int:node_id>",
    "/node/<int:node_id>/transmissions",
    "/node/<int:node_id>/transmit",
    "/node/<int:node_id>/transformations",
    "/transformation/<int:node_id>/<int:info_in_id>/<int:info_out_id>",
]


def pre_deploy_constant(key, func: callable):
    """
    Registers a pre-deploy constant.
    A pre-deploy constant is a value that is computed before the experiment is deployed,
    and then stored in a file in the .deploy directory.
    When the value is accessed during the deployed experiment,
    the value is retrieved from the file rather than being computed again.
    A common application is experiments whose design is determined by the contents of a directory,
    such as experiments that use audio stimuli,
    which are not uploaded directly to the experiment server and hence cannot be accessed
    by file listing commands.

    Parameters
    ----------
    key : str
        The key of the pre-deploy constant. If it's not a string, it will be converted to one
        using ``psynet.serialize.serialize``.
    func : callable
        A callable that computes and returns the value of the pre-deploy constant.

    Returns
    -------
    The value of the pre-deploy constant.

    Examples
    --------

    # You could place this in your experiment.py file to list the files in the ``data`` directory.
    >>> data_files = pre_deploy_constant("data_files", sorted(os.listdir("data")))
    """
    assert callable(func), (
        "The func argument must be a callable (e.g. lambda: os.listdir('data'))."
    )
    key = serialize(key)

    try:
        return _pre_deploy_constant_registry[key]
    except KeyError:
        if not in_deployment_package():
            value = func()
            _pre_deploy_constant_registry[key] = value
            return value
        else:
            raise ValueError(
                f"Failed to find a value for pre-deploy constant {key}. "
                "If you defined this constant yourself, "
                f"please ensure that pre_deploy_constant('{key}', func) is placed "
                "somewhere in ``experiment.py`` such that it will be run when the file is loaded "
                "(e.g., don't put it within a CodeBlock.)"
            )


def _read_pre_deploy_constant_registry():
    with open(".deploy/pre_deploy_constant_registry.json", "r") as f:
        return unserialize(f.read())


def _write_pre_deploy_constant_registry():
    global _pre_deploy_constant_registry
    os.makedirs(".deploy", exist_ok=True)
    with open(".deploy/pre_deploy_constant_registry.json", "w") as f:
        f.write(serialize(_pre_deploy_constant_registry))


if in_deployment_package():
    _pre_deploy_constant_registry = _read_pre_deploy_constant_registry()
else:
    _pre_deploy_constant_registry = {}


def _dashboard_pseudonym_name(participant):
    """Return the participant's pseudonym name, or ``None`` if the scheme no longer has its stored keys."""
    try:
        return participant.pseudonym.name
    except ValueError:
        logger.warning(
            "Participant %s has an unknown pseudonym.", participant.id, exc_info=True
        )
        return None


__getattr__ = renamed_classes(__name__, {"TrialNetwork": "BaseChain"})
