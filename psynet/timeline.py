from typing import TYPE_CHECKING, Type

if TYPE_CHECKING:
    from psynet.asset import Asset
    from psynet.trial.main import TrialNode

import copy
import enum
import hashlib
import hmac
import inspect
import json
import logging
import os
import random
import re
import time
import warnings
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from functools import cached_property, wraps
from importlib import resources
from statistics import median
from types import FunctionType
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Sequence, Union

from bs4 import BeautifulSoup
from dallinger import db
from dallinger.models import timenow
from dallinger.realtime.utils import is_number
from dominate import tags
from jsonpickle.util import importable_name
from markupsafe import Markup
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.ext.associationproxy import association_proxy
from sqlalchemy.orm import backref, relationship
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm.collections import attribute_mapped_collection

from . import templates
from .async_job import _deprecated_async_processes
from .data import SQLBase, SQLMixin, register_table
from .db import forbid_commits
from .field import PythonObject
from .serialize import is_lambda_function, prepare_function_for_serialization
from .static_resources import package_static_url, version_static_urls
from .utils import (
    NoArgumentProvided,
    call_function,
    call_function_with_context,
    format_datetime,
    get_args,
    get_locale,
    get_logger,
    get_translator,
    log_time_taken,
    merge_dicts,
    pretty_format_seconds,
    render_string_with_translations,
    serialise,
    unserialise_datetime,
    warn_from_caller,
)

if TYPE_CHECKING:
    from .participant import Participant

logger = get_logger()

# Seconds after a page's ``time_limit`` that an answer still counts as given in time.
TIME_LIMIT_GRACE_SECONDS = 5
# Seconds before a page's ``time_limit`` that the browser may already report it reached.
TIME_LIMIT_EARLY_SECONDS = 2


class _TimeLimitAnswer(enum.Enum):
    CURRENT_ANSWER = "current answer"


CURRENT_ANSWER = _TimeLimitAnswer.CURRENT_ANSWER
"""Pass as a page's ``time_limit_answer`` to record what the participant has entered when time runs out."""


def _normalize_javascript_urls(urls, argument_name):
    """Validate and normalize a list of JavaScript resource URLs."""
    if urls is None:
        return []
    if not isinstance(urls, (list, tuple)):
        raise TypeError(f"{argument_name} must be a list or tuple.")

    normalized = []
    seen = set()
    for url in urls:
        if not isinstance(url, str):
            raise TypeError(f"{argument_name} entries must be strings.")
        if not url.strip():
            raise ValueError(f"{argument_name} entries must be non-empty.")
        url = url.strip()
        if url not in seen:
            normalized.append(url)
            seen.add(url)
    return normalized


def _normalize_js_page_code(code, argument_name="js_page_code"):
    """Validate and normalize inline page activation code."""
    if code is None:
        return []
    if isinstance(code, str):
        code = [code]
    elif not isinstance(code, (list, tuple)):
        raise TypeError(f"{argument_name} must be a string, list, or tuple.")

    normalized = []
    for item in code:
        if not isinstance(item, str):
            raise TypeError(f"{argument_name} entries must be strings.")
        if not item.strip():
            raise ValueError(f"{argument_name} entries must be non-empty.")
        normalized.append(item)
    return normalized


def _page_config_argument(page_config, js_vars):
    """Return ``page_config``, accepting the deprecated ``js_vars`` instead."""
    if js_vars is not None:
        warn_from_caller("js_vars has been renamed to page_config.", FutureWarning)
        if page_config is not None:
            raise ValueError("Pass page_config or js_vars, not both.")
        page_config = js_vars
    return {} if page_config is None else page_config


# Common Window names that legacy ``window.<page_config key>`` access would
# silently read instead of the page value. Not exhaustive; authors should
# still prefer ``psynet.pageConfig``.
_JS_VAR_WINDOW_COLLISION_KEYS = frozenset(
    {
        "alert",
        "closed",
        "confirm",
        "console",
        "crypto",
        "document",
        "event",
        "fetch",
        "frames",
        "history",
        "length",
        "localStorage",
        "location",
        "name",
        "navigator",
        "opener",
        "origin",
        "parent",
        "performance",
        "prompt",
        "screen",
        "self",
        "sessionStorage",
        "status",
        "top",
        "window",
    }
)


def _warn_js_var_window_collisions(page_config):
    """Warn when page_config keys would not get a legacy window accessor."""
    if not page_config:
        return
    collisions = sorted(
        key for key in page_config if key in _JS_VAR_WINDOW_COLLISION_KEYS
    )
    if not collisions:
        return
    names = ", ".join(repr(key) for key in collisions)
    warnings.warn(
        "page_config keys collide with existing window properties "
        f"({names}). Legacy window.<key> reads will not see the page "
        "value; use psynet.pageConfig instead. Common collisions include "
        "name, status, event, and history.",
        UserWarning,
        stacklevel=3,
    )


# Named CSS colours that experiments pass to ProgressStage and Event.
# Mapped to theme tokens so they follow the participant palette and dark
# mode instead of the browser's primary red, green, and blue.
# Keep in sync with psynet.theme.namedColors in psynet/resources/scripts/psynet.js.
# "white" is intentionally omitted: it must remain CSS white so captions
# stay visible against the content surface in dark mode.
_PARTICIPANT_NAMED_COLORS = {
    "red": "var(--psynet-danger)",
    "green": "var(--psynet-success)",
    "blue": "var(--psynet-accent)",
    "orange": "var(--psynet-warning)",
    "grey": "var(--psynet-text-muted)",
    "gray": "var(--psynet-text-muted)",
    "black": "var(--psynet-text)",
}


def _resolve_participant_color(color):
    """Map a named CSS colour onto a participant-theme token when one exists."""
    if not isinstance(color, str):
        return color
    return _PARTICIPANT_NAMED_COLORS.get(color.strip().lower(), color)


class Event(dict):
    """
    Defines an event that occurs on the front-end for a given page.
    This event is triggered once custom conditions are satisfied;
    it can then trigger future events to occur.
    One can define custom JS code to be run when these events execute
    in one of two ways.
    One approach is to register this custom JS code by writing something
    like this:

    ::

        psynet.trial.onEvent("myEventId", function() {
            // custom code goes here
        });

    A second approach is to add JS code directly to the ``js`` argument
    of the present function.

    The resulting object should be passed to the ``events`` parameter in
    :class:`~psynet.timeline.Page`.

    Parameters
    ----------

    is_triggered_by:
        Defines the triggers for the present event.
        A trigger can be specified either as a string corresponding to an event ID,
        for example ``"trialStart"``, or as an object of class :class:`~psynet.timeline.Trigger`.
        The latter case is more flexible because it allows a particular trigger to be delayed
        by a specified number of seconds.
        Multiple triggers can be defined by instead passing a list of these strings
        or :class:`~psynet.timeline.Trigger` objects.
        Alternatively, one can pass ``None``, in which case the event won't be triggered automatically,
        but instead will only be triggered if/when ``psynet.trial.registerEvent`` is called
        in the Javascript front-end.

    trigger_condition:
        If this is set to ``"all"`` (default), then all triggers must be satisfied before the
        event will be cued. If this is set to ``"any"``, then the event will be cued when
        any one of these triggers occurred.

    delay:
        Determines the time interval (in seconds) between the trigger condition being satisfied
        and the event being triggered (default = 0.0).

    once:
        If ``True``, then the event will only be cued once, at the point when the
        trigger condition is first satisfied. If ``False`` (default), then the event will be recued
        each time one of the triggers is hit again.

    message:
        Optional message to display when this event occurs (default = ``""``).

    message_color:
        CSS colour for the message. Named colours such as ``red``,
        ``green``, ``blue``, ``orange``, ``grey``, and ``black`` are
        mapped to participant-theme tokens so they follow the palette
        and dark mode. ``white`` is left as CSS white. Other values
        (hex, ``var(...)``) are used as-is. Default ``"black"``, which
        resolves to ``--psynet-text``.

    js:
        Optional Javascript code to execute when the event occurs (default = ``None``).

    """

    def __init__(
        self,
        is_triggered_by,
        trigger_condition: str = "all",
        delay: float = 0.0,
        once: bool = False,
        message: Optional[str] = None,
        message_color: str = "black",
        js: Optional[str] = None,
    ):
        if is_triggered_by is None:
            is_triggered_by = []
        elif not isinstance(is_triggered_by, list):
            is_triggered_by = [is_triggered_by]

        is_triggered_by = [
            x if isinstance(x, Trigger) else Trigger(x) for x in is_triggered_by
        ]

        super().__init__(
            is_triggered_by=is_triggered_by,
            trigger_condition=trigger_condition,
            delay=delay,
            once=once,
            message=message,
            message_color=_resolve_participant_color(message_color),
            js=js,
        )

    def add_trigger(self, trigger, **kwargs):
        if isinstance(trigger, str):
            t = Trigger(triggering_event=trigger, **kwargs)
        elif isinstance(trigger, Trigger):
            t = trigger
        else:
            raise ValueError("trigger must be an object of class str or Trigger.")
        self["is_triggered_by"].append(t)

    def add_triggers(self, *args):
        for arg in args:
            self.add_trigger(arg)


class Trigger(dict):
    def __init__(self, triggering_event, delay=0.0):
        assert isinstance(triggering_event, str)
        super().__init__(triggering_event=triggering_event, delay=float(delay))


def _earliest_event_time(events, event_id, visiting=frozenset()):
    """Return the earliest time, in seconds after the page loads, at which ``event_id`` can fire.

    Unknown events, events without triggers (fired by JavaScript) and cycles
    count as immediate.
    """
    event = events.get(event_id)
    if event is None or event_id in visiting:
        return 0.0
    visiting = visiting | {event_id}
    times = [
        _earliest_event_time(events, trigger["triggering_event"], visiting)
        + (trigger.get("delay") or 0.0)
        for trigger in event.get("is_triggered_by") or []
    ]
    combine = min if event.get("trigger_condition") == "any" else max
    return combine(times, default=0.0) + (event.get("delay") or 0.0)


def get_template(name):
    assert isinstance(name, str)
    path_all_templates = resources.files(templates)
    path_template = path_all_templates.joinpath(name)
    with open(path_template, "r") as file:
        return file.read()


def _timeline_step_name(elt):
    """Name a timeline element for error messages, e.g. ``CodeBlock 'save'``."""
    function = getattr(elt, "function", None)
    detail = getattr(elt, "label", None) or getattr(function, "__qualname__", None)
    return f"{type(elt).__name__} {detail!r}" if detail else type(elt).__name__


class Elt:
    returns_time_credit = False
    time_estimate = None
    expected_repetitions = None
    id = None
    created_within_page_maker = False
    # Set on the page makers that run after a trial is finalized (feedback
    # and show_after_trial) and everything they produce.
    _after_trial = False
    # Set on the show_after_trial page maker and everything it produces.
    _between_trials = False

    def __init__(self):
        self.links = {}

    def consume(self, experiment, participant):
        raise NotImplementedError

    def render(self, experiment, participant):
        raise NotImplementedError

    def multiply_expected_repetitions(self, factor):
        if self.expected_repetitions is not None:
            self.expected_repetitions *= factor


class EltCollection:
    def resolve(self) -> Union[Elt, List[Elt]]:
        raise NotImplementedError


WEBSOCKET_CHANNEL = "psynet_experiment"
"""Global Redis channel set on the experiment when any ``WebSocketElt`` is
present.

The experiment will activate a subscription to this channel and Dallinger's
automatic ``dallinger_control`` subscription, giving the experiment visibility
into websocket connect/disconnect/subscribe events. Experiments that want to
send or receive messages on this channel directly may do so, but it is not used
for ``WebSocketElt`` dispatch by default.
"""


class WebSocketElt(Elt):
    """
    A timeline element that registers a WebSocket message handler on the
    experiment.

    Adding a ``WebSocketElt`` to the timeline will:

    1. Subscribe the experiment to ``WebSocketElt.channel`` at launch, enabling
       it to receive WebSocket messages on that channel.
    2. Register ``handle_message`` as a handler called by the experiment's
       ``receive_message`` whenever a message arrives on that channel.

    Each ``WebSocketElt`` subclass should define a unique ``channel`` name so
    that multiple Websocket consumers in the same timeline can remain isolated
    from one another.

    Example::

        from psynet.timeline import WebSocketElt

        class RoundOneChatElt(WebSocketElt):
            channel = "chat_round_one"

            def handle_message(self, message, channel_name, participant, node,
                               receive_time, experiment):
                import json
                data = json.loads(message)
                # ... process data ...

    Attributes
    ----------
    channel : str
        The Redis channel name this Elt subscribes to. If ``None``, no
        subscribers will be registered.
    requires_checked_connection : bool
        If ``True``, ``handle_message`` is called only for messages sent
        through ``dallinger.openExperimentSocket({scope: psynetTemplateData.websocketScope})``,
        whose connection PsyNet has checked belongs to ``participant``, and runs
        on the web process holding that socket. Messages on the channel from
        ``/chat`` sockets are ignored, because they can name any participant.
        Defaults to ``False``.
    """

    channel = None
    requires_checked_connection = False

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def consume(self, experiment, participant):
        super().consume(experiment, participant)

    def render(self, experiment, participant):
        return super().render(experiment, participant)

    def handle_message(
        self, message, channel_name, participant, node, receive_time, experiment
    ):
        """Called when a WebSocket message arrives on this element's channel.

        Subclasses must override this method.

        Parameters
        ----------
        message : str
            The raw message string (typically JSON).
        channel_name : str
            The name of the channel the message was received on.
        participant : Participant or None
            The participant associated with the message, if any.
        node : Node or None
            The node associated with the message, if any.
        receive_time : datetime.datetime or None
            The server time the message was received.
        experiment : Experiment
            The running experiment instance.
        """
        raise NotImplementedError


class NullElt(Elt):
    def consume(self, experiment, participant):
        pass

    def render(self, experiment, participant):
        pass


class CodeBlock(Elt):
    """
    A timeline component that executes some back-end logic without showing
    anything to the participant.

    Parameters
    ----------

    function:
        A function with up to two arguments named ``participant`` and ``experiment``,
        that is executed once the participant reaches the corresponding part of the timeline.
    """

    def __init__(self, function: Callable):
        super().__init__()
        self.function = function

    def consume(self, experiment, participant):
        """
        Executes the code block's function synchronously.

        Parameters
        ----------
        experiment : ``Experiment``
            The current experiment instance.
        participant : ``Participant``
            The current participant instance.
        """
        call_function_with_context(
            self.function,
            self=self,
            code_block=self,
            experiment=experiment,
            participant=participant,
        )


class AsyncCodeBlock(EltCollection):
    """
    A version of CodeBlock that executes its function asynchronously.

    Parameters
    ----------

    function:
        A function with up to two arguments named ``participant`` and ``experiment``.

    wait:
        If ``True``, then the participant will be held on a wait page until the function has finished.
        If ``False``, the participant will proceed immediately, and the function will execute in the background.

    expected_wait:
        Only relevant if ``wait=True``; corresponds to the time we expect the participant to wait on the wait page.

    check_interval:
        Only relevant if ``wait=True``; corresponds to the fallback interval
        between checks when no completion wake arrives. Default: 2.0 seconds.

    max_wait_time:
        Only relevant if ``wait=True``; the participant is failed if the
        function has not finished after this many seconds. Default: 20.0 seconds.

    on_timeout:
        Only relevant if ``wait=True``; a function called with
        ``participant=...`` when the participant's page next checks in after
        ``max_wait_time``, unless the function has finished or failed by
        then. The function keeps running in the background. ``on_timeout``
        must not commit the database session.

    waiting_message:
        Only relevant if ``wait=True``; overlay message while waiting.
        Markup is allowed. Omit to keep the stock wait copy.

    priority:
        Priority of the function's :class:`~psynet.async_job.WorkerAsyncJob`,
        ``"high"`` or ``"low"``. Defaults to ``"high"`` if ``wait=True``,
        because the participant is waiting for it, and ``"low"`` otherwise.

    cpu_heavy:
        Required. ``True`` if the function computes for long, such as an
        analysis or model fit, so that it runs in a CPU worker; ``False`` if
        it mostly waits, for example on a web API or the database. See the
        ``cpu_heavy`` parameter of :class:`~psynet.async_job.WorkerAsyncJob`.
    """

    def __init__(
        self,
        function: Callable,
        wait: bool = True,
        expected_wait: Optional[float] = None,
        check_interval: float = 2.0,
        waiting_message: Optional[str] = None,
        max_wait_time: float = 20.0,
        on_timeout: Optional[Callable] = None,
        priority: Optional[str] = None,
        cpu_heavy: Optional[bool] = None,
    ):
        from psynet.async_job import check_cpu_heavy, check_priority

        if priority is None:
            priority = "high" if wait else "low"
        check_priority(priority)
        check_cpu_heavy(cpu_heavy, "AsyncCodeBlock")

        if is_lambda_function(function):
            raise ValueError(
                "Asynchronous code blocks require named functions rather than lambda functions."
            )

        if wait and expected_wait is None:
            raise ValueError(
                "Asynchronous code blocks must be specified with an expected wait time unless wait=False."
            )

        if inspect.ismethod(function):
            raise ValueError(
                "Sorry, but AsyncCodeBlocks currently do not support instance methods or class methods. "
                "Please make your method a static method instead."
            )

        self.function = function
        self.wait = wait
        self.expected_wait = expected_wait
        self.check_interval = check_interval
        self.waiting_message = waiting_message
        self.max_wait_time = max_wait_time
        self.on_timeout = on_timeout
        self.priority = priority
        self.cpu_heavy = cpu_heavy

    def resolve(self):
        return join(
            CodeBlock(self.initiate),
            self.wait_logic() if self.wait else [],
            CodeBlock(self.wrap_up),
        )

    def initiate(self, participant, code_block):
        from psynet.async_job import WorkerAsyncJob

        code_block_id = code_block.id
        stale = participant.awaited_async_code_block_job
        if stale is not None:
            if stale.pending and not stale.failed:
                if self.wait and self.matches_pending_job(stale, code_block_id):
                    logger.warning(
                        "Participant %s already has an async code block job "
                        "(id=%s) pending; waiting for the existing job instead "
                        "of starting a duplicate.",
                        participant.id,
                        stale.id,
                    )
                    return
                raise RuntimeError(
                    "Participant already has an async code block job pending, this shouldn't happen."
                )
            # The previous job finished (successfully or with failure) but its
            # ``wrap_up`` was never executed -- e.g. the participant was rerouted
            # off the wait page (back button, dashboard force_advance, recruiter
            # rejection flow re-entering an AsyncCodeBlock, ...). Rather than
            # leaving the participant permanently stuck, clear the stale
            # reference and start a fresh job.
            logger.warning(
                "Participant %s already had a %s async code block job "
                "(id=%s) attached when initiating a new one; clearing the "
                "stale reference and continuing.",
                participant.id,
                "failed" if stale.failed else "finished",
                stale.id,
            )
            participant.awaited_async_code_block_job = None

        participant.awaited_async_code_block_job = WorkerAsyncJob(
            call_function_with_context,
            label="AsyncCodeBlock",
            participant=participant,
            priority=self.priority,
            cpu_heavy=self.cpu_heavy,
            arguments=dict(
                function=self.function,
                participant=participant,
                code_block_id=code_block_id,
            ),
        ).enqueue()

    def matches_pending_job(self, job, code_block_id):
        try:
            pending_function = job.arguments["function"]
            pending_code_block_id = job.arguments["code_block_id"]
        except (KeyError, TypeError):
            return False

        return pending_code_block_id == code_block_id and self.function_key(
            pending_function
        ) == self.function_key(self.function)

    @staticmethod
    def function_key(function):
        function, _ = prepare_function_for_serialization(function, {})
        return importable_name(function)

    def wait_logic(self):
        from .page import wait_while

        return join(
            wait_while(
                condition=lambda participant: not self.job_is_finished(participant),
                expected_wait=self.expected_wait,
                check_interval=self.check_interval,
                max_wait_time=self.max_wait_time,
                log_message="Waiting for async code block to finish.",
                waiting_message=self.waiting_message,
                on_timeout=None
                if self.on_timeout is None
                else self._call_on_timeout_unless_finished,
            ),
            CodeBlock(lambda: logger.debug("Finished waiting for async code block.")),
        )

    def _call_on_timeout_unless_finished(self, participant):
        """Call ``on_timeout`` unless the function finished or failed before the timeout was noticed.

        A failed function has already been reported through ``handle_error``.
        """
        job = participant.awaited_async_code_block_job
        if job is not None and (job.finished or job.failed):
            return
        call_function_with_context(self.on_timeout, participant=participant)

    def job_is_finished(self, participant):
        job = participant.awaited_async_code_block_job
        if job.failed:
            raise RuntimeError("The awaited async code block job failed.")
        assert job.finished or job.pending
        return job.finished

    def wrap_up(self, participant):
        participant.awaited_async_code_block_job = None


class StartFixElt(Elt):
    """
    This class is not to be used directly; use instead
    ``with_fixed_time_credit`` and ``with_fixed_progress``.
    """

    def __init__(self, time_credit: float, end_fix: "EndFixElt"):
        super().__init__()
        self.time_credit = time_credit
        self.expected_repetitions = 1
        self.end_fix = end_fix


class EndFixElt(Elt):
    def __init__(self, time_credit: float):
        super().__init__()
        self.time_credit = time_credit
        self.expected_repetitions = 1


class StartFixTimeCredit(StartFixElt):
    """
    This class is not to be used directly; use instead
    ``with_fixed_time_credit`` and ``with_fixed_progress``.
    """

    def consume(self, experiment, participant):
        bound = participant.time_credit + self.time_credit
        participant.time_credit_fixes.append(bound)


class EndFixTimeCredit(EndFixElt):
    """
    This class is not to be used directly; use instead
    ``with_fixed_time_credit`` and ``with_fixed_progress``.
    """

    def consume(self, experiment, participant):
        participant.time_credit = participant.time_credit_fixes.pop()


class StartFixProgress(StartFixElt):
    """
    This class is not to be used directly; use instead
    ``with_fixed_time_credit`` and ``with_fixed_progress``.
    """

    def consume(self, experiment, participant: "Participant"):
        if participant.estimated_max_time_credit == 0.0:
            new_bound = 1.0
        else:
            try:
                old_bound = participant.progress_fixes[-1]
            except IndexError:
                old_bound = 1.0

            new_bound = (
                participant.progress
                + self.time_credit / participant.estimated_max_time_credit
            )
            new_bound = min(new_bound, old_bound)

        participant.progress_fixes.append(new_bound)


class EndFixProgress(EndFixElt):
    """
    This class is not to be used directly; use instead
    ``with_fixed_time_credit`` and ``with_fixed_progress``.
    """

    def consume(self, experiment, participant):
        participant.progress = participant.progress_fixes.pop()


class GoTo(Elt):
    def __init__(self, target: Union[Elt, str, callable]):
        super().__init__()
        self.target = target

    def get_target(self, experiment, participant):
        return self.target

    def consume(self, experiment, participant):
        target_elt = self.get_target(experiment, participant)
        participant.elt_id = target_elt.id
        # We subtract 1 because elt_id will be incremented again when
        # we return to the start of the advance page loop.
        # Remember that ``elt_id`` corresponds to a nested representation,
        # where each element corresponds to successively deeper and deeper
        # levels of page makers.
        # We therefore perform our subtraction to the last element
        # of the list.
        participant.elt_id[-1] -= 1


# Todo - remove ReactiveGoTo and move its code into Switch
class ReactiveGoTo(GoTo):
    def __init__(
        self,
        function,  # function taking experiment, participant and returning a key
        targets,  # dict of possible target elements
    ):
        super().__init__(target=None)
        self.function = function
        self.targets = targets
        self.check_args()

    def check_args(self):
        self.check_targets()

    def check_targets(self):
        try:
            assert isinstance(self.targets, dict)
            for target in self.targets.values():
                assert isinstance(target, Elt)
        except AssertionError:
            raise TypeError("<targets> must be a dictionary of Elt objects.")

    def get_target(self, experiment, participant):
        val = call_function_with_context(
            self.function,
            self=self,
            experiment=experiment,
            participant=participant,
        )
        # Keys 0 and 1 compare equal to False and True, so check the type too.
        if all(type(key) is bool for key in self.targets):
            val = bool(val)
        try:
            return self.targets[val]
        except KeyError:
            raise ValueError(
                f"ReactiveGoTo returned {val}, which is not present among the target keys: "
                + f"{list(self.targets)}."
            )


class MediaSpec:
    """
    This object enumerates the media assets available for a given
    :class:`~psynet.timeline.Page` object.

    Parameters
    ----------

    audio: dict
        A dictionary of audio assets.
        Each item can either be a string,
        corresponding to the URL for a single file (e.g. "/static/audio/test.wav"),
        or a dictionary, corresponding to metadata for a batch of media assets.
        A batch dictionary must contain the field "url", providing the URL to the batch file,
        and the field "ids", providing the list of IDs for the batch's constituent assets.
        A valid audio argument might look like the following:

        ::

            {
                'bier': '/static/bier.wav',
                'my_batch': {
                    'url': '/static/file_concatenated.mp3',
                    'ids': ['funk_game_loop', 'honey_bee', 'there_it_is'],
                    'type': 'batch'
                }
            }

    html: dict
        An analogously structured dictionary of HTML stimuli (e.g., SVG stimuli).

    image: dict
        An analogously structured dictionary of image stimuli.

    video: dict
        An analogously structured dictionary of video stimuli.
    """

    modalities = ["audio", "image", "html", "video"]

    def __init__(
        self,
        audio: Optional[dict] = None,
        image: Optional[dict] = None,
        html: Optional[dict] = None,
        video: Optional[dict] = None,
    ):
        from .asset import Asset

        if audio is None:
            audio = {}

        if image is None:
            image = {}

        if html is None:
            html = {}

        if video is None:
            video = {}

        self.data = {"audio": audio, "image": image, "html": html, "video": video}

        for modality in self.data.values():
            for key, value in modality.items():
                if isinstance(value, Asset):
                    modality[key] = value.url
                elif isinstance(value, dict):
                    for _key, _value in value.items():
                        if isinstance(_value, Asset):
                            value[_key] = _value.url

        assert list(self.data) == self.modalities

    @property
    def audio(self):
        return self.data["audio"]

    @property
    def image(self):
        return self.data["image"]

    @property
    def html(self):
        return self.data["html"]

    @property
    def video(self):
        return self.data["video"]

    @property
    def ids(self):
        res = {}
        for media_type, media in self.data.items():
            res[media_type] = set()
            for key, value in media.items():
                if isinstance(value, str):
                    res[media_type].add(key)
                else:
                    assert isinstance(value, dict)
                    res[media_type].update(value["ids"])
        return res

    @property
    def num_files(self):
        counter = 0
        for modality in self.data.values():
            counter += len(modality)
        return counter

    @property
    def urls(self):
        """The URLs of the files and batches to download, by media type."""
        res = {}
        for media_type, media in self.data.items():
            for value in media.values():
                url = value if isinstance(value, str) else value["url"]
                if url not in res.setdefault(media_type, []):
                    res[media_type].append(url)
        return res

    def add(self, modality: str, entries: dict):
        if modality not in self.data:
            self.data[modality] = {}
        for key, value in entries.items():
            self.data[modality][key] = value

    @classmethod
    def merge(self, *args, overwrite: bool = False):
        if len(args) == 0:
            return MediaSpec()

        new_args = {}
        for modality in self.modalities:
            new_args[modality] = merge_dicts(
                *[x.data[modality] for x in args], overwrite=overwrite
            )

        return MediaSpec(**new_args)

    def check(self):
        assert isinstance(self.data, dict)
        for key, value in self.data.items():
            assert key in self.modalities
            ids = set()
            for file_id, file in value.items():
                if file_id in ids:
                    raise ValueError(
                        f"{file_id} occurred more than once in page's {key} specification."
                    )
                ids.add(file_id)
                if not isinstance(file, str):
                    if not isinstance(file, dict):
                        raise TypeError(
                            f"Media entry must either be a string URL or a dict (got {file})."
                        )
                    if not ("url" in file and "ids" in file):
                        raise ValueError(
                            "Batch specifications must contain both 'url' and 'ids' keys."
                        )
                    batch_ids = file["ids"]
                    if not isinstance(batch_ids, list):
                        raise TypeError(
                            f"The ids component of the batch specification must be a list (got {ids})."
                        )
                    for _id in batch_ids:
                        if not isinstance(_id, str):
                            raise TypeError(
                                f"Each id in the batch specification must be a string (got {_id})."
                            )
                        ids.add(_id)

    def to_json(self):
        return json.dumps(self.data)


class ProgressStage(dict):
    """A timed segment of a :class:`~psynet.timeline.ProgressDisplay`.

    ``color`` is a CSS colour for the bar segment and caption. Named
    colours such as ``red``, ``green``, ``blue``, ``orange``, and
    ``grey`` are mapped to participant-theme tokens so they follow the
    palette and dark mode. ``white`` is left as CSS white. Other values
    (hex, ``var(...)``) are used as-is. The default is
    ``var(--psynet-accent)``.
    """

    def __init__(
        self,
        time: Union[float, int, List],
        caption: str = "",
        # Resolved by the browser, so the default tracks the participant theme
        # (including dark mode) instead of hard-coding a colour of its own.
        color: str = "var(--psynet-accent)",
        persistent: bool = False,
    ):
        if isinstance(time, list):
            duration = time[1] - time[0]
        else:
            duration = time

        self["time"] = time
        self["duration"] = duration
        self["caption"] = caption
        self["color"] = _resolve_participant_color(color)
        self["persistent"] = persistent


class ProgressDisplay(dict):
    def __init__(
        self,
        stages: List,
        start="trialStart",
        show_bar: bool = True,
        show_caption: bool = True,
        **kwargs,
    ):
        self.consolidate_stages(stages)

        if len(stages) == 0:
            _duration = 0.0
        else:
            last_stage = stages[-1]
            _duration = last_stage["time"][1]

        self["duration"] = _duration
        self["start"] = start
        self["show_bar"] = show_bar
        self["show_caption"] = show_caption
        self["stages"] = stages

        self.validate()

        if "duration" in kwargs:
            logger.warning(
                "ProgressDisplay no longer takes a 'duration' argument, please remove it."
            )
            del kwargs["duration"]

        if (len(kwargs)) > 0:
            logger.warning(
                "The following unrecognized arguments were passed to ProgressDisplay: "
                + ", ".join(list(kwargs))
            )

    def consolidate_stages(self, stages):
        """
        Goes through the list of stages, and whenever the ``time`` argument
        is a single number, replaces this argument with a pair of numbers
        corresponding to the computed start time and end time for that stage.
        """
        _start_time = 0.0
        for s in stages:
            if not isinstance(s["time"], list):
                _duration = s["time"]
                _end_time = _start_time + _duration
                s["time"] = [_start_time, _end_time]
            _end_time = s["time"][1]
            _start_time = _end_time

    def validate(self):
        stages = self["stages"]
        for i, stage in enumerate(stages):
            start_time = stage["time"][0]
            if i == 0:
                if start_time != 0.0:
                    raise ValueError(
                        "The first stage in the progress bar must have a start time of 0.0."
                    )
            else:
                prev_stage = stages[i - 1]
                prev_stage_end_time = prev_stage["time"][1]
                if start_time != prev_stage_end_time:
                    raise ValueError(
                        f"The start time of stages[{i}] did not match the end time of the previous stage."
                    )
            if i == len(stages) - 1:
                end_time = stage["time"][1]
                if end_time != self["duration"]:
                    raise ValueError(
                        "The final stage must have an end time equal to the progress bar's duration."
                    )


_SPA_UPGRADE_DOCS_URL = (
    "https://psynetdev.gitlab.io/PsyNet/whats_new/upgrading_to_psynet_14.html"
)

# Stable footer for author-facing SPA errors; HTTP extractors match on this.
_SPA_INCOMPATIBILITY_MARKER = "[psynet-spa-incompatibility]"


def _format_spa_incompatibility_message(page_label, codes):
    """Build the author-facing SPA incompatibility message.

    Keep this short: plain-language reload consequence, stable error codes,
    and migrate-first vs per-page / experiment-wide opt-out.
    """
    unique_codes = list(dict.fromkeys(codes))
    codes_text = ", ".join(unique_codes)
    tips = []
    if "window_listener_no_cleanup" in unique_codes:
        tips.append(
            "For window_listener_no_cleanup, register cleanup PsyNet can see: "
            "return () => { ... } or return function cleanup() { ... } from "
            "js_page_code / activate(), or use psynet.addPageCleanupCallback(...) "
            "/ psynet.addPageEventListener(...). Returning another function "
            "reference (for example return teardown) is not detected."
        )
    tip_text = ("\n\n" + "\n".join(tips)) if tips else ""
    return (
        f"Page '{page_label}' uses HTML/JS that needs a full browser reload "
        f"between pages (error codes: {codes_text}).\n\n"
        "Ideally, PsyNet pages are designed to support in-place loading, "
        "which creates a smoother user experience. However, this is not "
        "compulsory.\n\n"
        "What would you like to do?\n"
        "1. Update this page to support in-place loading:\n"
        f"   {_SPA_UPGRADE_DOCS_URL}\n"
        "   (or in Cursor, run /upgrade-to-psynet-14)\n"
        "2. Leave the HTML/JS as is, and allow full reloads for this page by "
        "passing requires_full_page_reload=True to the Page or ModularPage "
        "constructor (or set inplace_timeline_transitions = false in "
        "config.txt for a temporary experiment-wide opt-out)"
        f"{tip_text}\n"
        f"{_SPA_INCOMPATIBILITY_MARKER}"
    )


# Accept only zero-arg arrow cleanups or an explicitly named cleanup function.
# Broader patterns like ``return (x) =>`` are ordinary returns, not SPA cleanup.
_SPA_CLEANUP_RETURN_RE = re.compile(
    r"\breturn\s+(?:async\s+)?(?:function\s+cleanup\b|\(\s*\)\s*=>)"
)


def _loaded_active_sync_groups(participant):
    """Return active sync groups only when the collection is already loaded.

    ``None`` means membership is unknown. An empty mapping means this
    participant is ungrouped. ``Participant.active_sync_groups`` lazy-loads
    ``sync_group_links``; ungrouped pages must not pay that query.
    """
    from sqlalchemy.exc import NoInspectionAvailable
    from sqlalchemy.inspection import inspect as sa_inspect

    try:
        unloaded = sa_inspect(participant).unloaded
    except NoInspectionAvailable:
        groups = getattr(participant, "active_sync_groups", None)
        return {} if not groups else groups
    if "sync_group_links" in unloaded:
        return None
    groups = getattr(participant, "active_sync_groups", None)
    return {} if not groups else groups


def _update_unfinished_trial_answer(participant):
    """Copy ``participant.answer`` to the participant's current trial while it runs.

    So a barrier inside :meth:`~psynet.trial.main.Trial.show_trial` can read the
    answers given so far from ``trial.answer``. The copy stops once the trial is
    complete or failed, so pages the participant reaches after leaving a failed
    trial do not overwrite its answer. Finalisation still writes the formatted
    answer, also on a trial that failed while it ran.
    """
    if participant.current_trial_id is None:
        return
    trial = participant.current_trial
    if trial is None or trial.complete or trial.failed:
        return
    answer = participant.answer
    trial.answer = dict(answer) if isinstance(answer, dict) else answer


def _is_timeline_hold(page):
    """Return whether ``page`` is a timeline hold overlay."""
    return bool(getattr(page, "is_timeline_hold", False))


_logged_waiting_reasons = set()


def _log_waiting_for_the_server(where, page, reason, level=logging.DEBUG):
    """Say why the browser waits for the server ``where`` (``"after"`` or ``"before showing"``) ``page``.

    Each reason is logged once per page class and label, so that authors can
    find out why a page isn't shown without waiting. Trial makers that
    prepare trials in advance log at INFO, as their author asked for this;
    timeline pages log at DEBUG, as most of their waits are expected.
    """
    key = (where, type(page).__name__, page.label, reason)
    if key not in _logged_waiting_reasons:
        _logged_waiting_reasons.add(key)
        logger.log(
            level,
            "The browser waits for the server %s %s %r, because %s.",
            where,
            type(page).__name__,
            page.label,
            reason,
        )


def make_page_uuid(participant, visit, page_key):
    """Identify the participant's ``visit``-th page, which is ``page_key``.

    The page UUID follows from the page and when it is shown, so the server
    can tell the browser the page UUIDs of pages it shows in advance without
    storing them. Visits are counted, so page UUIDs never repeat, which
    timeline hold records rely on. ``/response`` accepts an answer only for
    the current page UUID, so the UUID ends with a hash keyed by the
    participant's ``unique_id``, which other clients don't know.
    """
    page = f"{participant.id}-{visit}-{page_key}"
    key = participant.unique_id.encode()
    return f"{page}-{hmac.new(key, page.encode(), hashlib.sha256).hexdigest()[:16]}"


def _arrival_updates_for(page, participant):
    """Return partner-ready websocket config, or None when it cannot be used.

    Hold pages already subscribe to the same channel. Participants with no
    sync group only get a notice if they were removed from a group on this
    page. When
    membership is not already loaded, a cheap existence check decides
    whether to open the websocket.
    """
    if _is_timeline_hold(page):
        return None
    groups = _loaded_active_sync_groups(participant)
    if groups is not None:
        in_group = bool(groups)
    else:
        from psynet.sync import _has_active_sync_group

        in_group = _has_active_sync_group(participant)
    from psynet.sync import _arrival_notice_fields, _removed_from_group_notice

    if not in_group and _removed_from_group_notice(participant) is None:
        return None
    from psynet.timeline_hold import _timeline_hold_channel

    return {
        "channel": _timeline_hold_channel(participant.id),
        **_arrival_notice_fields(participant),
    }


class Page(Elt):
    """
    The base class for pages, customised by passing values to the ``__init__``
    function and by overriding the following methods:

    * :meth:`~psynet.timeline.Page.format_answer`
    * :meth:`~psynet.timeline.Page.validate`
    * :meth:`~psynet.timeline.Page.metadata`

    Parameters
    ----------

    time_estimate:
        Time estimated for the page.

    background_recording:
        Optional background video alongside the ordinary answer: ``"camera"``,
        ``"screen"``, ``"both"``, or a
        :class:`~psynet.background_recording.VideoRecordConfig`. Clips are optional
        by default; ``required=True`` holds finalization and fails the parent trial
        if its recording is missing. See :doc:`/code/pages/recording`.

    template_path:
        Path to the jinja2 template to use for the page.

    template_str:
        Alternative way of specifying the jinja2 template as a string.

    template_fragment_path:
        Path to a jinja2 template containing only the contents of the timeline
        page's ``main_body`` block. This is the recommended custom-template
        style for pages used with ``inplace_timeline_transitions``.

    template_fragment_str:
        Alternative way of specifying a main-body template fragment as a string.

    framework_owned_template:
        Internal marker for PsyNet-owned templates. Framework pages may still
        use complete templates in SPA mode because PsyNet controls their page
        shell and lifecycle; experiment-authored complete templates should use
        ``template_fragment_path`` or ``template_fragment_str`` for SPA.

    delegated_render:
        If ``True``, this page is a thin timeline wrapper whose ``render``
        method supplies the response. It cannot be combined with a template.

    requires_full_page_reload:
        If ``True``, this page always uses a full browser reload rather than an
        in-place transition. Use this as a per-page opt-out while migrating
        older custom frontends. Deprecated ``js_links`` / ``scripts`` also set
        this automatically. Default: ``False``.

    expect_scrolling:
        Declares whether the page is expected to be taller than the browser
        window. When ``False`` (default), PsyNet's front-end tests require the
        page not to scroll at all, which catches stimuli that grow large enough
        to push content off screen or underneath the footer. Set it to ``True``
        for pages that legitimately need scrolling, such as long consent forms.
        Subclasses may also declare it as a class attribute; passing ``True`` or
        ``False`` to the constructor overrides that default. It has no effect on
        how the page behaves for participants.

    template_arg:
        Dictionary of arguments to pass to the jinja2 template.
        ``{{ ... }}`` escapes plain strings; pass HTML as ``markupsafe.Markup``
        or a ``dominate`` tag, and write values inside ``<script>`` with
        ``| tojson``.

    label:
        Internal label to give the page, used for example in results saving.

    page_config:
        Dictionary that configures the page's JavaScript, read as
        ``psynet.pageConfig``, such as a task's timings. It is the same for
        every trial the page shows; what changes between trials goes in
        ``contents``. See :doc:`/code/pages/custom_front_ends`. Legacy access
        through matching ``window`` properties is deprecated and controlled by
        ``legacy_js_var_globals``.

    js_vars:
        Deprecated name of ``page_config``.

    js_links:
        Deprecated list of classic JavaScript files executed as linked classic
        scripts. Using this argument forces a full page reload. Prefer
        ``js_dependencies`` or ``js_page_modules``.

    js_dependencies:
        Optional list of JavaScript file URLs to load once per browser document.

    js_page_modules:
        Optional JavaScript files activated for each page. Each file must export
        an ``activate(context)`` function, which may return a cleanup function,
        or ``{update, cleanup}`` to show a trial's ``contents`` (see
        :doc:`/code/trials/keeping_a_task_on_one_page`).

    js_page_code:
        Optional inline JavaScript activation code, supplied as a string, list,
        or tuple. Code receives the same ``root``, ``trial``, ``vars``, ``page``,
        and ``psynet`` values as a page module and may return cleanup.

    media: :class:`psynet.timeline.MediaSpec`
        Optional specification of media assets to preload
        (see the documentation for :class:`psynet.timeline.MediaSpec`).

    scripts:
        Deprecated classic inline JavaScript executed with global script
        semantics. Using this argument forces a full page reload. Prefer
        ``js_page_code``.

    css:
        Optional list of CSS specification to include in the page.
        Each specification should be represented as a string, which will be passed
        verbatim to the page's HTML.
        A valid CSS specification might look like this:

        ::

            .modal-content {
                background-color: #4989C8;
                margin: auto;
                padding: 20px;
                border: 1px solid #888;
                width: 80%;
            }

            .close {
                color: #aaaaaa;
                float: right;
                font-size: 28px;
                font-weight: bold;
            }

    css_links:
        Optional list of links to CSS stylesheets to include in the page.

    contents:
        Optional dictionary of what this page shows, such as a trial's
        stimulus and parameters, for example ``{"melody": [1, 5, 2]}``. The
        page's JavaScript reads it as ``psynet.page.contents``, and a page
        module's ``update`` receives it for each trial. It can change from one
        trial to the next, which ``page_config`` can't.

    save_answer:
        If ``True`` (default), then the answer generated by the page is saved to ``participant.answer``,
        and a link to the corresponding ``Response`` object is saved in ``participant.last_response_id``.
        If ``False``, these slots are left unchanged.
        If a string, then the answer is not only saved to ``participant.answer`` and ``participant.last_response_id``,
        but it is additionally saved as a participant variable named by that string.

    events:
        An optional dictionary of event specifications for the page.
        This determines the timing of various Javascript events that happen on the page.
        Each key of this dictionary corresponds to a particular event.
        Each value should then correspond to an object of class :class:`~psynet.timeline.Event`.
        The :class:`~psynet.timeline.Event` object specifies how the event is triggered by other events.
        For example, if I want to define an event that occurs 3 seconds after the trial starts,
        I would write ``events={"myEvent": Event(is_triggered_by="trialStart", delay=3.0)}``.
        Useful standard events to know are
        ``pageReady`` (the page is initialized and navigation is valid),
        ``trialStart`` (start of the trial),
        ``promptStart`` (start of the prompt),
        ``promptEnd`` (end of the prompt),
        ``recordStart`` (beginning of a recording),
        ``recordEnd`` (end of a recording),
        ``responseEnable`` (enables the response options),
        and ``submitEnable`` (enables the user to submit their response).
        These events and their triggers are set to sensible defaults,
        but the user is welcome to modify them for greater customization.
        See also the ``update_events`` methods of
        :class:`~psynet.modular_page.Prompt`
        and
        :class:`~psynet.modular_page.Control`,
        which provide alternative ways to customize event sequences for modular pages.

    progress_display
        Optional :class:`~psynet.timeline.ProgressDisplay` object.

    show_early_exit_button:
        If ``True`` or ``False``, force the footer Leave control on or off for
        this page. If omitted, Leave follows ``show_early_exit_button`` in the
        experiment config or the recruiter default (on for Lucid).

    show_abort_button:
        Deprecated alias for ``show_early_exit_button``.

    show_termination_button:
        Deprecated alias for ``show_early_exit_button``.

    start_trial_automatically
        If ``True`` (default), the trial starts automatically, e.g. by the playing
        of a queued audio file. Otherwise the trial will wait for the
        trialPrepare event to be triggered (e.g. by clicking a 'Play' button,
        or by calling `psynet.trial.registerEvent("trialPrepare")` in JS).

    bot_response
        Optional fixed answer, function, or :class:`~psynet.bot.BotResponse` defining how bots
        respond to this page, in the same forms as for :class:`~psynet.modular_page.Control`.
        If set, it overrides the page's :meth:`~psynet.timeline.Page.get_bot_response` method
        (and, on a :class:`~psynet.modular_page.ModularPage`, the control's bot response).
        ``bot_response=None`` makes bots submit an answer of ``None``;
        leave it unset to use the default bot response.

    validate
        Optional validation function to use for the participant's response.
        Alternatively, the validation function can be set by overriding this class's ``validate`` method.
        If no validation function is found, no validation is performed.
        See :meth:`~psynet.timeline.Page.validate` for information about how to write this function.

        Validation functions provided via the present route may contain various optional arguments.
        Most typically the function will be of the form ``lambda answer: ...` or ``lambda answer, participant: ...``,
        but it is also possible to include the arguments ``raw_answer``, ``response``, ``page``, and ``experiment``.
        Note that ``raw_answer`` is the answer before applying ``format_answer``, and ``answer`` is the answer
        after applying ``format_answer``.

        Validation functions should return ``None`` if the validation passes,
        or if it fails a string corresponding to a message to pass to the participant.

        For example, a validation function testing that the answer contains exactly 3 characters might look like this:
        ``lambda answer: "Answer must contain exactly 3 characters!" if len(answer) != 3 else None``.

    time_limit
        Optional seconds the participant has on this page. When they run
        out, the page submits itself and ``time_limit_answer`` is recorded.

        - The server counts from when the participant reached the page, so
          reloading the page does not restart the clock.
        - An answer that reaches the server more than 5 seconds after the
          limit counts as late and is treated the same way.
        - Answers given because of the time limit skip validation, and their
          :attr:`Response.time_limit_reached` is ``True``.
        - The page shows "N s left" at the top. An element with the attribute
          ``data-psynet-seconds-left`` in the page's content shows the
          countdown instead.
        - Just before the page submits itself, the browser dispatches a
          ``psynet:timeLimitReached`` event on ``document``, so custom
          JavaScript can stage its state in ``psynet.response.staged`` (kept
          only with ``time_limit_answer=CURRENT_ANSWER``, on pages without a
          built-in control).
        - Cannot be combined with ``session_id``.

    time_limit_answer
        The answer recorded when ``time_limit`` runs out (default ``None``),
        so passing it without ``time_limit`` raises an error.
        Pass :data:`CURRENT_ANSWER` to record what the participant has
        entered so far instead: the page's controls submit their current
        answer, which is formatted as usual but not validated, so
        ``format_answer`` should accept an incomplete answer. If the page has
        no answer to submit, ``None`` is recorded. An answer that arrives
        more than 5 seconds after the limit is kept the same way.

    render_in_advance
        Whether PsyNet may render the page while the participant is still on
        the page before it, so that it appears without waiting for the server
        (default ``True``). This applies to pages directly in the timeline and
        to trial pages that a trial maker prepares in advance. Pass ``False``
        if the page shows something that the previous answer changes, for
        example in a custom template or ``pre_render``.

    show_back_button
        Whether the page has a Back button where the participant can go back
        to the page before it (default ``True``). PsyNet shows it only on
        :class:`~psynet.modular_page.ModularPage` pages with a Next button,
        directly after a page that collects no answer and has a Next button,
        such as :class:`~psynet.page.InfoPage`, and that the browser could show
        without waiting for the server. So it never returns to a question, a trial page, or past a
        code block, a conditional or a page whose ``on_complete`` is
        overridden.


    Attributes
    ----------

    contents : dict
        What this page shows, such as a trial's stimulus and parameters.

    session_id : str
        If session_id is not None, then it must be a string. If two consecutive pages occur with the same session_id, then when it's time to move to the second page, the browser will not navigate to a new page, but will instead update the Javascript variable psynet.page with metadata for the new page, and will trigger an event called pageUpdated. This event can be listened for with Javascript code like window.addEventListener(”pageUpdated”, ...).

    dynamically_update_progress_bar_and_reward : bool
        If ``True``, then the page will regularly poll for updates to the progress bar and the reward.
        If ``False`` (default), the progress bar and reward are updated only on page refresh or on transition to
        the next page.
    """

    returns_time_credit = True
    is_timeline_hold = False
    dynamically_update_progress_bar_and_reward = False
    is_unity_page = False
    requires_full_page_reload = False
    expect_scrolling = False
    skip_beforeunload = False
    # Set by trial makers that prepare their trials in advance: the next
    # pages that the browser can show before the server confirms them, and
    # the URLs of the next pages' files by media type.
    upcoming_pages = None
    upcoming_media = None
    # What the page UUID says the page is, set by trials for their pages;
    # otherwise the page's position in the timeline.
    _page_key = None
    # Set on a page rendered for the browser to swap in later: the page
    # UUID it will have, which it carries rather than the participant's.
    _page_uuid = None
    # Likewise the progress it will show.
    _progress = None
    _rendered_in_advance = False

    def __init__(
        self,
        *,
        time_estimate: Optional[float] = None,
        template_path: Optional[str] = None,
        template_str: Optional[str] = None,
        template_fragment_path: Optional[str] = None,
        template_fragment_str: Optional[str] = None,
        template_arg: Optional[Dict] = None,
        label: str = "untitled",
        page_config: Optional[Dict] = None,
        js_vars: Optional[Dict] = None,
        js_links: Optional[Sequence[str]] = None,
        js_dependencies: Optional[Sequence[str]] = None,
        js_page_modules: Optional[Sequence[str]] = None,
        js_page_code: Optional[Union[str, Sequence[str]]] = None,
        media: Optional[MediaSpec] = None,
        scripts: Optional[Sequence[str]] = None,
        css: Optional[List] = None,
        css_links: Optional[List] = None,
        contents: Optional[Dict] = None,
        session_id: Optional[str] = None,
        save_answer: bool = True,
        events: Optional[Dict] = None,
        progress_display: Optional[ProgressDisplay] = None,
        start_trial_automatically: bool = True,
        show_early_exit_button: bool = None,
        show_abort_button: bool = None,
        show_termination_button: bool = None,
        aggressive_termination_on_no_focus: bool = False,
        bot_response=NoArgumentProvided,
        validate: Optional[callable] = None,
        framework_owned_template: bool = False,
        requires_full_page_reload: bool = False,
        expect_scrolling: Optional[bool] = None,
        delegated_render: bool = False,
        background_recording=None,
        time_limit: Optional[float] = None,
        time_limit_answer=None,
        render_in_advance: bool = True,
        show_back_button: bool = True,
    ):
        super().__init__()

        from .background_recording import _normalize_config

        self.background_recording = _normalize_config(
            background_recording,
            self,
            delegated=delegated_render,
        )
        legacy_js_links = _normalize_javascript_urls(js_links, "js_links")
        legacy_scripts = _normalize_js_page_code(scripts, "scripts")
        if legacy_js_links:
            warnings.warn(
                "js_links is deprecated; migrate to js_dependencies or "
                "js_page_modules.",
                FutureWarning,
                stacklevel=3,
            )
        if legacy_scripts:
            warnings.warn(
                "scripts is deprecated; migrate to js_page_code.",
                FutureWarning,
                stacklevel=3,
            )

        if template_arg is None:
            template_arg = {}
        page_config = _page_config_argument(page_config, js_vars)
        if contents is None:
            contents = {}
        if css_links is None:
            css_links = []

        complete_template_provided = (
            template_path is not None or template_str is not None
        )
        fragment_template_provided = (
            template_fragment_path is not None or template_fragment_str is not None
        )

        if delegated_render:
            if complete_template_provided or fragment_template_provided:
                raise ValueError("delegated_render cannot be combined with a template.")
            template_str = ""
            template_kind = "delegated"
            template_contract_source = ""
            framework_owned_template = True
        elif not complete_template_provided and not fragment_template_provided:
            raise ValueError(
                "Must provide either template_path/template_str or "
                "template_fragment_path/template_fragment_str."
            )
        if not delegated_render:
            if template_path is not None and template_str is not None:
                raise ValueError("Cannot provide both template_path and template_str.")
            if template_fragment_path is not None and template_fragment_str is not None:
                raise ValueError(
                    "Cannot provide both template_fragment_path and "
                    "template_fragment_str."
                )
            if complete_template_provided and fragment_template_provided:
                raise ValueError(
                    "Cannot provide both a complete template and a template fragment."
                )

            if template_path is not None:
                with open(template_path, "r") as file:
                    template_str = file.read()

            template_kind = "complete"
            template_contract_source = template_str
            if fragment_template_provided:
                template_kind = "fragment"
                if template_fragment_path is not None:
                    with open(template_fragment_path, "r") as file:
                        template_fragment_str = file.read()
                template_contract_source = template_fragment_str
                template_str = self._wrap_template_fragment(template_fragment_str)

        assert len(label) <= 250
        assert isinstance(template_arg, dict)
        assert isinstance(label, str)

        self.time_estimate = time_estimate
        self.template_str = template_str
        self.template_kind = template_kind
        self.template_contract_source = template_contract_source
        self.framework_owned_template = framework_owned_template
        self._spa_template_contract_warning_shown = False
        self.template_arg = template_arg
        self.label = label
        self.page_config = page_config
        _warn_js_var_window_collisions(page_config)
        self.legacy_js_links = legacy_js_links
        self.legacy_scripts = legacy_scripts
        self.js_dependencies = _normalize_javascript_urls(
            js_dependencies, "js_dependencies"
        )
        self.js_page_modules = _normalize_javascript_urls(
            js_page_modules, "js_page_modules"
        )
        self.js_page_code = _normalize_js_page_code(js_page_code)
        # Framework classes (e.g. JsPsychPage) and explicit constructor opt-out
        # skip the SPA migration error. Deprecated js_links/scripts still force
        # a reload but continue to surface legacy_* error codes until migrated
        # or opted out explicitly.
        class_requires_reload = type(self).requires_full_page_reload
        self._spa_contract_opt_out = bool(
            requires_full_page_reload or class_requires_reload
        )
        if (
            requires_full_page_reload
            or legacy_js_links
            or legacy_scripts
            or class_requires_reload
        ):
            # Classic script semantics (global ``var``, non-module scope) are not
            # emulated across in-place transitions; force a clean document instead.
            # Authors may also opt in explicitly via requires_full_page_reload=True.
            self.requires_full_page_reload = True
        # Subclasses may declare this as a class attribute; the constructor
        # argument overrides that default when it is passed explicitly.
        if expect_scrolling is not None:
            self.expect_scrolling = expect_scrolling

        overlapping_javascript = set(self.js_dependencies) & set(self.js_page_modules)
        if overlapping_javascript:
            raise ValueError(
                "The same URL cannot be used in both js_dependencies and "
                f"js_page_modules: {sorted(overlapping_javascript)}"
            )

        self.expected_repetitions = 1

        self.media = MediaSpec() if media is None else media
        self.media.check()

        self.css = [] if css is None else [Markup(x) for x in css]
        assert isinstance(self.css, list)

        self.css_links = css_links

        self._contents = contents
        self.session_id = session_id
        self.save_answer = save_answer
        self.start_trial_automatically = start_trial_automatically
        if time_limit is not None and time_limit < 0:
            raise ValueError(f"time_limit must not be negative, got {time_limit}.")
        if time_limit is not None and session_id is not None:
            # Same-session updates keep the page's scripts, so the countdown
            # would not restart and could submit the next page.
            raise ValueError("A page cannot have both time_limit and session_id.")
        if time_limit is None and time_limit_answer is not None:
            raise ValueError(
                "time_limit_answer is the answer recorded when the page's "
                "time_limit runs out, so it needs a time_limit."
            )
        self.time_limit = time_limit
        self.time_limit_answer = time_limit_answer
        self.render_in_advance = render_in_advance
        self.show_back_button = show_back_button
        if show_abort_button is not None:
            warnings.warn(
                "Page(show_abort_button=...) is deprecated; "
                "use show_early_exit_button=... instead.",
                FutureWarning,
                stacklevel=3,
            )
            if show_early_exit_button is None:
                show_early_exit_button = show_abort_button
            elif show_early_exit_button != show_abort_button:
                raise ValueError(
                    "show_early_exit_button and show_abort_button disagree; "
                    "pass only show_early_exit_button."
                )
        if show_termination_button is not None:
            warnings.warn(
                "Page(show_termination_button=...) is deprecated; "
                "use show_early_exit_button=... instead.",
                FutureWarning,
                stacklevel=3,
            )
            if show_early_exit_button is None:
                show_early_exit_button = show_termination_button
            elif show_early_exit_button != show_termination_button:
                raise ValueError(
                    "show_early_exit_button and show_termination_button disagree; "
                    "pass only show_early_exit_button."
                )
        if show_early_exit_button is None and getattr(self, "is_consent", False):
            show_early_exit_button = False
        self.show_early_exit_button = show_early_exit_button
        self.show_abort_button = show_early_exit_button
        self.show_termination_button = show_early_exit_button
        self.aggressive_termination_on_no_focus = aggressive_termination_on_no_focus

        self.events = {
            **self.prepare_default_events(),
            **({} if events is None else events),
        }

        if progress_display is None:
            progress_display = ProgressDisplay(
                stages=[], show_bar=False, show_caption=False
            )
        self.progress_display = progress_display

        self._bot_response = bot_response
        self._validate_function = validate

    @staticmethod
    def _wrap_template_fragment(template_fragment_str):
        return (
            '{% extends "timeline-page.html" %}\n\n'
            "{% block main_body %}\n"
            f"{template_fragment_str}\n"
            "{% endblock %}"
        )

    @staticmethod
    def _template_string_for_render(template_str, partial_mode):
        """Use the layout-free fragment parent for inplace ``/response`` renders.

        Child templates still extend ``timeline-page.html`` at authoring time.
        Partial mode rewrites that parent so Jinja does not compile Dallinger's
        document shell and discard it. Complete templates that do not extend
        the timeline page still render the full layout, then extract.
        """
        if not partial_mode or not template_str:
            return template_str
        rewritten, count = Page._TIMELINE_PAGE_EXTENDS.subn(
            '{% extends "timeline-fragment.html" %}',
            template_str,
            count=1,
        )
        return rewritten if count else template_str

    def call__get_bot_response(self, experiment, bot, response=NoArgumentProvided):
        """
        Constructs the appropriate bot_response for the page.

        The bot_response can be specified in two main ways:
        - By passing an argument to the __init__ method
        - By overriding the :meth:`~psynet.timeline.Page.get_bot_response` method

        The former takes priority.
        """
        from .bot import BotResponse

        if response != NoArgumentProvided:
            res = response
        elif self._bot_response == NoArgumentProvided:
            res = self.get_bot_response(experiment, bot)
        elif callable(self._bot_response):
            res = call_function_with_context(
                self._bot_response,
                experiment=experiment,
                bot=bot,
                participant=bot,
                page=self,
            )
        else:
            res = self._bot_response

        if not isinstance(res, BotResponse):
            res = BotResponse(answer=res)
        if res.time_limit_reached and self.time_limit is None:
            raise ValueError(
                f"The bot returned BotResponse(time_limit_reached=True), but page "
                f"'{self.label}' has no time_limit to run out."
            )

        return res

    def get_bot_response(self, experiment, bot):
        """
        This function is used when a bot simulates a participant responding to a given page.
        In the simplest form, the function just returns the value of the
        answer that the bot returns, which is saved without passing through ``format_answer``.
        For more sophisticated treatment, the function can return a
        ``BotResponse`` object which contains other parameters
        such as ``blobs`` and ``metadata``.
        PsyNet's built-in answer controls return ``BotResponse(raw_answer=...)`` with
        what the browser would submit, so that bot answers pass through the same
        ``format_answer`` methods as browser answers.
        """
        raise NotImplementedError

    def prepare_default_events(self):
        return {
            "trialConstruct": Event(is_triggered_by=None, once=True),
            "pageReady": Event(is_triggered_by=None, once=True),
            "trialManualRequest": Event(
                is_triggered_by=["trialConstruct", "buttonStart"],
                once=True,
                js="$('#buttonStart').attr('disabled', true)",
            ),
            "trialPrepare": Event(
                is_triggered_by=(
                    "pageReady"
                    if self.start_trial_automatically
                    else ["trialManualRequest", "pageReady"]
                ),
                once=True,
            ),
            "trialStart": Event(is_triggered_by="trialPrepare", once=True),
            "responseEnable": Event(is_triggered_by="trialStart", delay=0.0, once=True),
            "submitEnable": Event(is_triggered_by="trialStart", delay=0.0, once=True),
            "trialFinish": Event(
                is_triggered_by=None
            ),  # only called when trial comes to a natural end
            "trialFinished": Event(is_triggered_by="trialFinish"),
            "trialStop": Event(is_triggered_by=None),  # only called at premature end
            "trialStopped": Event(is_triggered_by="trialStop"),
        }

    @property
    def min_duration(self):
        """Return the shortest time, in seconds, before a participant can submit this page.

        This is the earliest time at which the page's ``submitEnable`` event can
        fire, following the delays of its triggers (see :class:`Event`), for
        example a recording's duration or an audio meter's ``min_time``.
        Events that only the page's JavaScript fires, such as the end of a
        media prompt, count as immediate, so this is a lower bound. Bots that
        simulate page times (``time_factor`` above 0) never submit sooner.
        """
        return _earliest_event_time(self.events, "submitEnable")

    def __json__(self, participant, layout_key=None):
        attributes = self.attributes(participant)
        if layout_key is not None:
            attributes["layout_key"] = layout_key
        return {"attributes": attributes, "contents": self.contents}

    def attributes(self, participant):
        """
        Returns a dictionary of page metadata for the browser, including
        ``session_id``, ``type``, and ``page_uuid``. Partner-ready
        ``arrival_updates`` are included only when this participant is in an
        active sync group and the page is not already a timeline hold.
        """
        from psynet.page import UnityPage

        from .background_recording import _browser_config
        from .experiment import get_experiment

        attributes = {
            "session_id": self.session_id,
            "type": type(self).__name__,
            "unique_id": participant.unique_id,
            "page_uuid": self._browser_page_uuid(participant),
            "is_unity_page": isinstance(self, UnityPage),
            "requires_full_page_reload": self.requires_full_page_reload,
            "expect_scrolling": self.expect_scrolling,
            "shows_trials_itself": self._shows_trials_itself(),
            "background_recording": (
                _browser_config(self, get_experiment(), participant)
                if self.background_recording is not None
                else None
            ),
        }
        if self.upcoming_media:
            attributes["upcoming_media"] = self.upcoming_media
        arrival_updates = _arrival_updates_for(self, participant)
        if arrival_updates is not None:
            attributes["arrival_updates"] = arrival_updates
        from psynet.sync import waiting_page_config

        waiting = waiting_page_config(self, participant)
        if waiting is not None:
            attributes["waiting"] = waiting
        return attributes

    @property
    def contents(self):
        return self._contents

    @contents.setter
    def contents(self, contents):
        self._contents = contents

    @property
    def initial_download_progress(self):
        if self.media.num_files > 0:
            return 0
        else:
            return 100

    def visualize(self, trial):
        return ""

    def consume(self, experiment, participant):
        participant.page_count += 1
        participant.page_uuid = make_page_uuid(
            participant, participant.page_count, self._key(participant)
        )
        notice = participant.group_removal_notice
        if notice is not None and notice.get("next_page"):
            # A notice for the next page, such as after timing out at a barrier.
            participant.group_removal_notice = {
                "page_uuid": participant.page_uuid,
                "text": notice["text"],
            }
        # A barrier's late_after counts from this deadline: the time_limit's
        # if there is one, otherwise ends_by's. Pages shown in waiting logic
        # don't set it, since a member waiting at a barrier isn't late.
        if self.time_limit is not None:
            participant.page_deadline = timenow() + timedelta(seconds=self.time_limit)
            deadline = participant.page_deadline
        else:
            deadline = self.ends_by(experiment, participant)
        if deadline is not None and participant.waiting_barrier_id is None:
            for link in participant.sync_group_links:
                if link.active:
                    link.page_deadline = deadline

    def ends_by(self, experiment, participant):
        """
        Return the time by which this page will have ended at the latest, or
        ``None`` if it can last as long as the participant likes. A
        :class:`~psynet.sync.GroupBarrier`'s ``late_after`` counts from then,
        plus 10 seconds, as it does from a timed page's deadline. A page with a
        ``time_limit`` ends by its deadline anyway, so this is for pages that
        end by other means, such as a live game's page.
        """
        return None

    def _time_limit_seconds_left(self, participant) -> Optional[float]:
        """Return the seconds left before this page's ``time_limit``, or ``None`` without one."""
        if self.time_limit is None or participant.page_deadline is None:
            return None
        return max(0.0, (participant.page_deadline - timenow()).total_seconds())

    def _time_limit_seconds_to_wait(self, metadata, participant) -> Optional[float]:
        """Return the seconds left if the browser reports the time limit too early.

        The browser's flag is trusted only around the deadline, so an edited
        or early page cannot end the time limit early. A bot's flag, from
        ``BotResponse(time_limit_reached=True)``, counts at once, so bot tests
        need not wait for the deadline.
        """
        from .bot import Bot

        if metadata.get("time_limit_reached") is not True:
            return None
        if isinstance(participant, Bot):
            return None
        seconds_left = self._time_limit_seconds_left(participant)
        if seconds_left is None or seconds_left <= TIME_LIMIT_EARLY_SECONDS:
            return None
        return seconds_left

    def _time_limit_reached(self, metadata, participant) -> bool:
        """Return whether this answer is given because the time limit ran out."""
        if self.time_limit is None or participant.page_deadline is None:
            return False
        if metadata.get("time_limit_reached") is True:
            return self._time_limit_seconds_to_wait(metadata, participant) is None
        grace = timedelta(seconds=TIME_LIMIT_GRACE_SECONDS)
        return timenow() > participant.page_deadline + grace

    def on_complete(self, experiment, participant):
        pass

    @log_time_taken
    def process_response(
        self,
        raw_answer,
        blobs,
        metadata,
        experiment,
        participant,
        client_ip_address=None,
        answer=NoArgumentProvided,
    ):
        if raw_answer == NoArgumentProvided and answer == NoArgumentProvided:
            raise ValueError("At least one of raw_answer and answer must be provided.")
        if blobs is None:
            blobs = {}
        if metadata is None:
            metadata = {}

        if self.background_recording is not None:
            from .background_recording import _browser_config

            _browser_config(self, experiment, participant)

        from .sync import _removed_late_on_current_page

        too_late_for_group = bool(
            participant.sync_group_links
        ) and _removed_late_on_current_page(participant)

        resp = Response(
            participant=participant,
            label=self.label,
            page_type=type(self).__name__,
            trial=_trial_owning_page(participant),
        )
        db.session.add(resp)

        resp._recording_parent = _page_trial(self, participant) or participant

        timed_out = self._time_limit_reached(metadata, participant)
        if timed_out:
            metadata = {**metadata, "time_limit_reached": True}
            if self.time_limit_answer is not CURRENT_ANSWER:
                answer = self.time_limit_answer
                # Only an answer the server supplies may skip the choices check.
                resp._server_time_limit_answer = True
            elif raw_answer is None:
                answer = None
        else:
            # The flag skips validation, so only the server may set it.
            metadata = {k: v for k, v in metadata.items() if k != "time_limit_reached"}
        metadata = {k: v for k, v in metadata.items() if k != "too_late_for_group"}
        if too_late_for_group:
            metadata = {**metadata, "too_late_for_group": True}
        if self._time_limit_counts(participant):
            participant.timed_out_since_barrier = timed_out
        if answer == NoArgumentProvided:
            answer = self.format_answer(
                raw_answer,
                blobs=blobs,
                metadata=metadata,
                experiment=experiment,
                participant=participant,
                trial=_page_trial(self, participant),
                response=resp,
            )

        extra_metadata = self.metadata(
            metadata=metadata,
            raw_answer=raw_answer,
            answer=answer,
            experiment=experiment,
            participant=participant,
        )

        combined_metadata = {**metadata, **extra_metadata}

        resp.answer = answer
        resp.metadata = combined_metadata

        participant.browser_platform = metadata.get(
            "platform", "Browser platform info could not be retrieved."
        )

        return resp

    def _recording_capture_sources(self):
        """List the camera/screen sources this page captures, whatever the upload path.

        The browser releases shared capture streams that the next page does not
        list, so the camera light and screen-sharing banner turn off after the
        last recording page while consecutive recording pages reuse them.
        """
        from .modular_page import VideoRecordControl

        control = getattr(self, "control", None)
        if isinstance(control, VideoRecordControl):
            return list(control.recording_sources)
        if self.background_recording is not None:
            return list(self.background_recording.sources)
        return []

    def _time_limit_counts(self, participant):
        """Whether this page's time limit updates the participant's and trial's timeout flags.

        Untimed pages, pages shown while waiting at a barrier, and the pages
        after a trial, such as feedback or a break whose time limit only moves
        it on, keep the flags from the last timed page.
        """
        return (
            self.time_limit is not None
            and participant.waiting_barrier_id is None
            and not self._after_trial
        )

    @property
    def _only_moves_on_by_itself(self):
        """Whether the page gives the participant nothing to press, so that it always runs out of time."""
        return False

    def _reject_impossible_answer(self, answer):
        """Return a :class:`FailedValidation` for an answer the page cannot produce.

        The experiment runs this check on every submitted response before
        :meth:`validate`, so overriding :meth:`validate` does not skip it.
        """
        return None

    def _accept_response(self, resp, experiment, participant):
        """Save an answer that passed validation and run ``on_complete``."""
        if (
            self._time_limit_counts(participant)
            and not self._only_moves_on_by_itself
            and participant.active_sync_groups
        ):
            participant.time_outs_in_a_row = (
                (participant.time_outs_in_a_row or 0) + 1
                if resp.time_limit_reached
                else 0
            )
        trial = resp.trial
        if trial is not None:
            trial.response = resp
            if self._time_limit_counts(participant):
                trial.time_limit_reached = resp.time_limit_reached
            page_time = resp.metadata.get("time_taken")
            if page_time is not None:
                trial.time_taken = (trial.time_taken or 0) + page_time

        if self.save_answer:
            if participant.answer_accumulation_depth:
                answers = participant.answer
                answers[self._find_answer_label(self.label, answers)] = resp.answer
                flag_modified(participant, "answer")
            else:
                participant.answer = resp.answer
            _update_unfinished_trial_answer(participant)
            participant.answer_is_fresh = True
            if isinstance(self.save_answer, str):
                participant.var.set(self.save_answer, resp.answer)
        else:
            participant.answer_is_fresh = False

        self.on_complete(experiment=experiment, participant=participant)

    def _find_answer_label(self, page_label, accumulator):
        if page_label not in accumulator:
            return page_label
        else:
            i = 0
            while i < 1e7:
                i += 1
                label = f"{page_label}_{i}"
                if label not in accumulator:
                    return label
        raise ValueError("Failed to construct an appropriate answer label")

    def metadata(self, **kwargs):
        """
        Compiles metadata about the page or its response from the participant.
        This metadata will be merged with the default metadata object returned
        from the browser, with any duplicate terms overwritten.

        Parameters
        ----------

        **kwargs
            Keyword arguments, including:

            1. ``raw_answer``:
               The raw answer returned from the participant's browser.

            2. ``answer``:
               The formatted answer.

            3. ``metadata``:
               The original metadata returned from the participant's browser.

            3. ``experiment``:
               An instantiation of :class:`psynet.experiment.Experiment`,
               corresponding to the current experiment.

            4. ``participant``:
               An instantiation of :class:`psynet.participant.Participant`,
               corresponding to the current participant.

        Returns
        -------

        dict
            A dictionary of metadata.
        """
        return {}

    def format_answer(self, raw_answer, **kwargs):
        """
        Formats the raw answer object returned from the participant's browser.

        Parameters
        ----------

        raw_answer
            The raw answer object returned from the participant's browser.

        **kwargs
            Keyword arguments, including:

            1. ``blobs``:
               A dictionary of any blobs that were returned from the
               participant's browser.

            2. ``metadata``:
               The metadata returned from the participant's browser.

            3. ``experiment``:
               An instantiation of :class:`psynet.experiment.Experiment`,
               corresponding to the current experiment.

            4. ``participant``:
               An instantiation of :class:`psynet.participant.Participant`,
               corresponding to the current participant.

        Returns
        -------

        Object
            The formatted answer, suitable for serialisation to JSON
            and storage in the database.
        """
        return raw_answer

    def check_ready_for_response(self, experiment, participant):
        """
        Check whether the page can accept the participant's response yet.
        PsyNet calls it before reading the response. Return ``None`` to accept
        it, as the default does, or a
        :class:`psynet.timeline.ResponseNotReady` to refuse it for now, for
        example on a page that waits for something else to finish. The page
        then shows the refusal's message and resends the same response after
        its ``retry_after`` seconds. A refused response leaves nothing in the
        database.
        """
        return None

    def validate(self, response, **kwargs):
        """
        Takes the :class:`psynet.timeline.Response` object
        created by the page and runs a validation check
        to determine whether the participant may continue to the next page.

        Parameters
        ----------

        response:
            An instance of :class:`psynet.timeline.Response`.
            Typically the ``answer`` attribute of this object
            is most useful for validation.

        **kwargs:
            Keyword arguments, including:

            1. ``experiment``:
               An instantiation of :class:`psynet.experiment.Experiment`,
               corresponding to the current experiment.

            2. ``participant``:
               An instantiation of :class:`psynet.participant.Participant`,
               corresponding to the current participant.

            3. ``answer``:
               The formatted answer returned by the participant.

            4. ``raw_answer``:
               The unformatted answer returned by the participant.

            5. ``page``:
               The page to which the participant is responding.

        Returns
        -------

        ``None`` or an object of class :class:`psynet.timeline.FailedValidation`
            On the case of failed validation, an instantiation of
            :class:`psynet.timeline.FailedValidation`
            containing a message to pass to the participant.
        """
        if self._validate_function is not None:
            return call_function(self._validate_function, response=response, **kwargs)

    def pre_render(self):
        """
        This method is called immediately prior to rendering the page for
        the participant. It will be called again each time the participant
        refreshes the page.
        """
        pass

    _pre_rendered = False

    def _pre_render_once(self):
        """Run ``pre_render``, unless it already ran for this request.

        Trial makers that prepare trials in advance pre-render pages early to
        compare them; the request then skips running ``pre_render`` again.
        """
        if not self._pre_rendered:
            with forbid_commits(f"{type(self).__name__}.pre_render"):
                self.pre_render()
            self._pre_rendered = True

    def early_exit_available(self, experiment, participant) -> bool:
        """Return whether this page may offer the participant an early exit.

        Leaving early costs the participant the difference between the
        completion payment and the recruiter's early-exit payment, so it is
        never offered once the participant has nothing left to lose by
        finishing: end-of-experiment pages, release pages, and participants
        who have already left.
        """
        from .utils import get_config

        if (
            participant.complete
            or participant.early_exited
            or experiment.timeline.participant_is_in_end_logic(participant)
        ):
            return False
        if self.show_early_exit_button is not None:
            return bool(self.show_early_exit_button)
        return bool(
            experiment.recruiter_class.show_early_exit_button
            or get_config().get("show_early_exit_button", False)
        )

    @property
    def js_vars(self):
        """Deprecated name of ``page_config``."""
        warn_from_caller("Page.js_vars has been renamed to page_config.", FutureWarning)
        return self.page_config

    @js_vars.setter
    def js_vars(self, value):
        warn_from_caller("Page.js_vars has been renamed to page_config.", FutureWarning)
        self.page_config = value

    def _page_config_for(self, experiment, participant):
        """The page's ``page_config`` when it renders for ``participant``."""
        return self.page_config

    def render(self, experiment, participant, partial_mode=False):
        from .utils import get_config

        if self.template_kind == "delegated":
            raise NotImplementedError(
                f"{type(self).__name__} delegates rendering and must override render()."
            )
        full_page_layout_key = None
        if not partial_mode and (
            self.upcoming_pages is not None or self._module_shows_the_next_trials()
        ):
            # Fragments carry their key beside the HTML; a full page needs a
            # partial render to compute the same key. It is passed to the
            # template rather than stored, as timeline pages are shared by all
            # participants.
            full_page_layout_key = self.layout_key(
                self.render(experiment, participant, partial_mode=True),
                experiment,
                participant,
            )

        # Architecture: docs/developer/page_lifecycle.rst
        # `partial_mode` is an internal render shape used for inplace
        # transitions. The public timeline route now serves full pages (plus
        # mode=json), while /response embeds this fragment payload directly.
        from .background_recording import _browser_config
        from .modular_page import RecordControl

        page_state = {
            "backgroundRecording": _browser_config(self, experiment, participant),
            "uniqueId": participant.unique_id,
            "pageUuid": self._browser_page_uuid(participant),
            "dynamicallyUpdateProgressBarAndReward": self.dynamically_update_progress_bar_and_reward,
            "recordingCaptureSources": self._recording_capture_sources(),
        }
        seconds_left = self._time_limit_seconds_left(participant)
        if seconds_left is not None:
            _p = get_translator(context=True)
            page_state["timeLimit"] = {
                "secondsLeft": seconds_left,
                "text": _p("time_limit", "{SECONDS} s left"),
                "currentAnswer": self.time_limit_answer is CURRENT_ANSWER,
            }
        control = getattr(self, "control", None)
        if isinstance(control, RecordControl):
            page_state["asynchronousUploadSources"] = (
                control.recording_sources
                if control._uses_async_upload(experiment)
                else None
            )
        locale = get_locale()
        config = get_config()
        # The SPA template contract applies to author-provided template source,
        # not to PsyNet's generated timeline shell or supported page assets.
        self._check_spa_template_contract(
            inplace_timeline_transitions=config.get("inplace_timeline_transitions"),
        )
        page_config = self._page_config_for(experiment, participant)
        inplace_timeline_transitions = config.get("inplace_timeline_transitions")
        show_early_exit_button = self.early_exit_available(experiment, participant)

        css_links = version_static_urls(self.css_links + experiment.css_links)
        legacy_js_links = version_static_urls(self.legacy_js_links)
        js_dependencies = version_static_urls(self.js_dependencies)
        js_page_modules = self.js_page_modules
        if seconds_left is not None:
            js_page_modules = [
                *js_page_modules,
                package_static_url("psynet", "scripts/time-limit.js"),
            ]
        js_page_modules = version_static_urls(js_page_modules)

        all_template_args = {
            **self.template_arg,
            "page_config": page_config,
            "page_state": page_state,
            "page": self,
            "full_page_layout_key": full_page_layout_key,
            "initial_download_progress": self.initial_download_progress,
            "time_reward": "%.2f" % participant.time_reward,
            "performance_reward": "%.2f" % participant.performance_reward,
            "total_reward": "%.2f"
            % (participant.performance_reward + participant.time_reward),
            "progress_percentage": round(
                (participant.progress if self._progress is None else self._progress)
                * 100
            ),
            "contact_email_on_error": config.get("contact_email_on_error"),
            "experiment_title": config.get("title"),
            "app_id": experiment.app_id,
            "participant": participant,
            "unique_id": participant.unique_id,
            "worker_id": participant.worker_id,
            "legacy_js_links": legacy_js_links,
            "legacy_scripts": self.legacy_scripts,
            "js_dependencies": js_dependencies,
            "js_page_code": self.js_page_code,
            "js_page_modules": js_page_modules,
            "css": [Markup(x) for x in self.css + experiment.css],
            "css_links": css_links,
            "events": self.events,
            "trial_progress_display_config": self.progress_display,
            "attributes": self.attributes,
            "contents": self.contents,
            "back_button": experiment.timeline._back_button(participant, self),
            # A reply carries these beside its fragment.
            "upcoming_pages": (
                None
                if partial_mode
                else self._upcoming_pages_payload(experiment, participant)
            ),
            "previous_page": (
                None
                if partial_mode
                else self._previous_page_payload(experiment, participant)
            ),
            "locale": locale,
            "partial_mode": partial_mode,
            "inplace_timeline_transitions": inplace_timeline_transitions,
            "start_experiment_in_popup_window": experiment.start_experiment_in_popup_window,
            "show_early_exit_button": show_early_exit_button,
            "show_abort_button": show_early_exit_button,
            "show_termination_button": show_early_exit_button,
            "aggressive_termination_on_no_focus": self.aggressive_termination_on_no_focus,
        }
        rendered = render_string_with_translations(
            template_string=self._template_string_for_render(
                self.template_str, partial_mode
            ),
            **all_template_args,
        )
        if partial_mode:
            rendered = self._extract_partial_render(rendered)
        else:
            self._check_embedded_script_contract(rendered)
        return rendered

    def _check_spa_template_contract(self, inplace_timeline_transitions):
        # Explicit / framework reload opt-out skips the migration error.
        # Legacy js_links/scripts still force reload but keep raising so authors
        # see legacy_* codes unless they also pass requires_full_page_reload=True.
        if getattr(self, "_spa_contract_opt_out", False):
            return

        codes = self._collect_spa_incompatibility_codes()
        if not codes:
            return

        message = _format_spa_incompatibility_message(self.label, codes)
        if inplace_timeline_transitions:
            raise ValueError(message)

        if not self._spa_template_contract_warning_shown:
            warnings.warn(message, UserWarning, stacklevel=2)
            self._spa_template_contract_warning_shown = True

    def _collect_spa_incompatibility_codes(self):
        """Return stable SPA error codes for this page."""
        codes = []

        if not self.framework_owned_template:
            if self.template_kind == "complete":
                codes.append("complete_template")
            codes.extend(
                self._collect_spa_markup_contract_codes(self.template_contract_source)
            )

        if getattr(self, "legacy_js_links", None):
            codes.append("legacy_js_links")
        if getattr(self, "legacy_scripts", None):
            codes.append("legacy_scripts")
            codes.extend(
                self._collect_spa_javascript_contract_codes(
                    "\n".join(self.legacy_scripts)
                )
            )

        js_page_code = getattr(self, "js_page_code", None) or []
        if js_page_code:
            codes.extend(
                self._collect_spa_javascript_contract_codes("\n".join(js_page_code))
            )

        return list(dict.fromkeys(codes))

    @staticmethod
    def _collect_spa_javascript_contract_codes(javascript_source):
        """SPA checks for plain JavaScript (js_page_code / legacy scripts).

        Do not parse JS with BeautifulSoup: HTML-tag heuristics false-positive on
        ordinary script text (for example strings containing ``<script``).
        """
        codes = []
        javascript_source = javascript_source or ""

        if re.search(
            r"\b(?:document|window)\s*\.\s*addEventListener\s*\(\s*"
            r"['\"]DOMContentLoaded['\"]",
            javascript_source,
        ):
            codes.append("dom_content_loaded")

        has_window_event_listener = re.search(
            r"\bwindow\s*\.\s*addEventListener\s*\(",
            javascript_source,
        )
        has_page_cleanup = (
            "psynet.addPageEventListener" in javascript_source
            or "psynet.addPageCleanupCallback" in javascript_source
            or _SPA_CLEANUP_RETURN_RE.search(javascript_source) is not None
        )
        if has_window_event_listener and not has_page_cleanup:
            codes.append("window_listener_no_cleanup")

        return codes

    @staticmethod
    def _collect_spa_markup_contract_codes(markup_source, allow_scripts=False):
        # These checks intentionally cover common authoring mistakes rather
        # than trying to prove that arbitrary HTML/JS is SPA-safe.
        #
        # `allow_scripts` is set for page content/prompt markup, where embedded
        # <script> tags are a supported pattern: PsyNet defers and replays them
        # across in-place transitions (see Page._make_embedded_scripts_inert). The
        # prohibition still applies to author-provided page/prompt/control
        # templates, which should route page JavaScript through
        # js_dependencies, js_page_code, and js_page_modules.
        #
        # Skip BeautifulSoup when the markup has no script, style, or link
        # tags. Prompt HTML is usually a short fragment; parsing it on every
        # render was measurable noise, not the hold-resume bottleneck.
        codes = []
        markup_source = markup_source or ""
        if Page._SPA_MARKUP_TAG.search(markup_source):
            soup = BeautifulSoup(markup_source, "html.parser")

            if not allow_scripts and soup.find_all("script"):
                codes.append("embedded_script")

            if soup.find_all("style"):
                codes.append("style_tag")

            if soup.find_all("link", rel=lambda value: value and "stylesheet" in value):
                codes.append("stylesheet_link")

        codes.extend(Page._collect_spa_javascript_contract_codes(markup_source))

        return codes

    _SPA_MARKUP_TAG = re.compile(r"<(script|style|link)\b", re.IGNORECASE)
    _TIMELINE_PAGE_EXTENDS = re.compile(
        r"""\{%-?\s*extends\s+(['"])timeline-page\.html\1\s*-?%\}""",
    )
    _RAW_TEXT_ELEMENT_OPEN = re.compile(
        r"<(script|style|template)\b",
        re.IGNORECASE,
    )
    _DIV_OPEN = re.compile(r"<div\b", re.IGNORECASE)
    _DIV_CLOSE = re.compile(r"</div\s*>", re.IGNORECASE)
    _SCRIPT_OPEN = re.compile(r"<script(\s[^>]*)?>", re.IGNORECASE)
    _SCRIPT_TYPE_ATTR = re.compile(
        r"""type\s*=\s*(?:(['"])(.*?)\1|([^\s>]+))""",
        re.IGNORECASE,
    )
    _EXECUTABLE_SCRIPT_TYPES = {
        "",
        "application/ecmascript",
        "application/javascript",
        "text/ecmascript",
        "text/javascript",
    }

    @staticmethod
    def _skip_raw_text_element(html, pos):
        """Return the index after a script, style, template, or HTML comment at ``pos``.

        Comments are skipped like raw-text elements so a commented-out
        ``</div>`` cannot close the fragment. This scanner still does not
        handle CDATA or processing instructions; those fall through to
        BeautifulSoup when fragment matching fails.
        """
        if html.startswith("<!--", pos):
            end = html.find("-->", pos + 4)
            if end < 0:
                return len(html)
            return end + 3
        match = Page._RAW_TEXT_ELEMENT_OPEN.match(html, pos)
        if match is None:
            return None
        tag = match.group(1)
        close = re.search(rf"</{re.escape(tag)}\s*>", html[pos:], re.IGNORECASE)
        if close is None:
            return len(html)
        return pos + close.end()

    @staticmethod
    def _timeline_fragment_inner_html(html, element_id="psynet-timeline-fragment"):
        """Return the inner HTML of the ``div`` with ``element_id`` without parsing.

        Partial-mode templates emit ``#psynet-timeline-fragment`` as the
        document root. Nested ``div`` matching skips ``script``, ``style``,
        and ``template`` bodies and HTML comments so JSON or markup inside
        those regions cannot close the element early.
        """
        marker = f'id="{element_id}"'
        marker_idx = html.find(marker)
        if marker_idx < 0:
            marker = f"id='{element_id}'"
            marker_idx = html.find(marker)
        if marker_idx < 0:
            return None
        tag_start = html.rfind("<", 0, marker_idx)
        tag_end = html.find(">", marker_idx)
        if tag_start < 0 or tag_end < 0:
            return None
        inner_start = tag_end + 1
        depth = 1
        pos = inner_start
        length = len(html)
        while pos < length and depth:
            next_lt = html.find("<", pos)
            if next_lt < 0:
                return None
            skip_to = Page._skip_raw_text_element(html, next_lt)
            if skip_to is not None:
                pos = skip_to
                continue
            open_match = Page._DIV_OPEN.match(html, next_lt)
            close_match = Page._DIV_CLOSE.match(html, next_lt)
            if close_match is not None:
                depth -= 1
                if depth == 0:
                    return html[inner_start : close_match.start()]
                pos = close_match.end()
                continue
            if open_match is not None:
                depth += 1
                pos = open_match.end()
                continue
            pos = next_lt + 1
        return None

    @staticmethod
    def _inert_script_opening(match):
        """Return an executable ``<script>`` opening tag marked inert."""
        attrs = match.group(1) or ""
        type_match = Page._SCRIPT_TYPE_ATTR.search(attrs)
        if type_match is None:
            script_type = ""
        else:
            script_type = (type_match.group(2) or type_match.group(3) or "").strip()
            script_type = script_type.lower()
        if script_type not in Page._EXECUTABLE_SCRIPT_TYPES:
            return match.group(0)
        if type_match is not None:
            attrs = Page._SCRIPT_TYPE_ATTR.sub(
                'type="text/psynet-script"', attrs, count=1
            )
            return f"<script{attrs}>"
        return f'<script{attrs} type="text/psynet-script">'

    @staticmethod
    def _inert_executable_script_tags(html):
        """Mark executable ``<script>`` tags inert without parsing the document.

        Script, style, and template bodies are copied unchanged so JSON or
        markup inside those tags is not rewritten as if it were a real tag.
        """
        html = html or ""
        parts = []
        pos = 0
        length = len(html)
        while pos < length:
            next_lt = html.find("<", pos)
            if next_lt < 0:
                parts.append(html[pos:])
                break
            parts.append(html[pos:next_lt])
            skip_to = Page._skip_raw_text_element(html, next_lt)
            if skip_to is None:
                parts.append("<")
                pos = next_lt + 1
                continue
            open_end = html.find(">", next_lt)
            if open_end < 0 or open_end >= skip_to:
                parts.append(html[next_lt:skip_to])
                pos = skip_to
                continue
            opening = html[next_lt : open_end + 1]
            match = Page._SCRIPT_OPEN.match(opening)
            if match is not None:
                opening = Page._inert_script_opening(match)
            parts.append(opening)
            parts.append(html[open_end + 1 : skip_to])
            pos = skip_to
        return "".join(parts)

    @property
    def prefetch_urls(self):
        """The URLs of the files the page shows, by media type.

        Trial makers that prepare trials in advance send these for the next
        trials' pages, so the browser can download them early.
        """
        return self.media.urls

    def _show_in_advance(self):
        """Whether the page can show trials before the server confirms them.

        Only a :class:`~psynet.page.JSPage` can, as its module's ``update``
        shows each trial, and only if it needs nothing PsyNet sets up for each
        page, such as a time limit, recording, media or a full page reload,
        and doesn't override ``consume``, which would run only once the
        server serves the trial, or ``on_complete``, which may change what
        comes next.
        """
        return (
            self._module_shows_the_next_trials()
            and not self.media.urls
            and type(self).consume is Page.consume
            and type(self).on_complete is Page.on_complete
        )

    def _module_shows_the_next_trials(self):
        """Whether the page's module can show the next trials the server serves, keeping the page.

        The reply's layout key tells the browser whether the server's page
        still matches the one on screen. Unlike swapping in a page rendered
        in advance, this needs no ``can_swap_in_advance``, so a subclass of
        :class:`~psynet.page.JSPage` keeps its page too.
        """
        return self._shows_trials_itself() and not any(
            self._needs_the_server_because().values()
        )

    def _shows_trials_itself(self):
        """Whether the page's JavaScript shows each trial through ``update``, as a :class:`~psynet.page.JSPage`'s does."""
        return False

    def _browser_page_uuid(self, participant):
        """The page UUID that the browser submits the page's answer with."""
        if self._rendered_in_advance:
            return self._page_uuid
        return participant.page_uuid

    def _key(self, participant):
        """What the page UUID says the page is: its trial's, or its position in the timeline."""
        return self._page_key or ".".join(str(i) for i in participant.elt_id)

    def _upcoming_pages_payload(self, experiment, participant):
        """Describe ``upcoming_pages`` for the browser, each by the page UUID it will have.

        A :class:`~psynet.page.JSPage` shows the next page from its
        ``contents``; other pages are sent rendered, for the browser to swap in.
        """
        upcoming = self.upcoming_pages
        if upcoming is None:
            upcoming = experiment.timeline._pages_rendered_in_advance(participant, self)
        if upcoming is None:
            return None
        payload = []
        progress, answered = participant.progress, self
        own_layout_key = None
        for offset, page in enumerate(upcoming, start=1):
            page_uuid = make_page_uuid(
                participant, participant.page_count + offset, page._page_key
            )
            progress = participant._progress_after(answered.time_estimate, progress)
            if page._rendered_in_advance:
                page._page_uuid = page_uuid
                page._progress = progress
                html = page.render(experiment, participant, partial_mode=True)
                layout_key = page.layout_key(html, experiment, participant)
                if answered._show_in_advance() and page._show_in_advance():
                    if own_layout_key is None:
                        own_layout_key = self.layout_key(
                            self.render(experiment, participant, partial_mode=True),
                            experiment,
                            participant,
                        )
                    if layout_key and layout_key == own_layout_key:
                        # The JSPage on screen shows it through update().
                        payload.append(
                            {"page_uuid": page_uuid, "contents": page.contents}
                        )
                        answered = page
                        continue
                payload.append(
                    {
                        "page_uuid": page_uuid,
                        "html": html,
                        "contents": page.contents,
                        "layout_key": layout_key,
                    }
                )
            else:
                payload.append({"page_uuid": page_uuid, "contents": page.contents})
            answered = page
        return payload

    def _previous_page_payload(self, experiment, participant):
        """The page before this one, rendered for the Back button with the page UUID it will have."""
        previous = experiment.timeline._page_to_go_back_to(participant, self)
        if previous is None or not previous.render_in_advance:
            # Without a page rendered in advance, Back asks the server.
            return None
        # Timeline pages are shared by all participants.
        previous = copy.copy(previous)
        previous._page_uuid = make_page_uuid(
            participant,
            participant.page_count + 1,
            ".".join(str(i) for i in previous.id),
        )
        _, previous._progress = experiment.timeline._back_restore_point(
            participant, previous
        )
        previous._rendered_in_advance = True
        previous._pre_render_once()
        html = previous.render(experiment, participant, partial_mode=True)
        return {
            "page_uuid": previous._page_uuid,
            "html": html,
            "contents": previous.contents,
            "layout_key": previous.layout_key(html, experiment, participant),
        }

    def _may_reject_answers(self):
        """Whether the server may turn down the page's answers, for example to ask for a missing one."""
        return (
            self._validate_function is not None
            or type(self).validate is not Page.validate
            or type(self).check_ready_for_response is not Page.check_ready_for_response
        )

    def _swap_components(self):
        """The page and what it is built from, each of which must allow being swapped in."""
        return [self]

    def _needs_the_server_because(self):
        """What the server sets up as it serves the page and sees through as it is answered."""
        return {
            "it has a time limit": self.time_limit is not None,
            "it records in the background": self.background_recording is not None,
            "it needs a full page reload": self.requires_full_page_reload,
            "it has a session_id": self.session_id is not None,
        }

    def _cannot_be_left_early_because(self):
        """Say why the browser can't show the next page before the server has this page's answer, or return ``None``.

        The answer reaches the server after the next page is on screen, so
        the server must accept any answer.
        """
        reasons = {
            "it holds the timeline": self.is_timeline_hold,
            # It may change what the next page shows, or move the participant elsewhere.
            "it overrides on_complete": type(self).on_complete is not Page.on_complete,
            **self._needs_the_server_because(),
            "the server may turn its answers down (validate or "
            "check_ready_for_response)": self._may_reject_answers(),
        }
        return next((reason for reason, found in reasons.items() if found), None)

    def _cannot_be_rendered_early_because(self):
        """Say why the page can't be rendered before the server serves it, or return ``None``.

        A page rendered early, while an earlier page is on screen, is shown
        to the participant (swapped in, or for Back) as if the server had
        served it. So the page's class and those of its prompt and control
        must each set ``can_swap_in_advance = True`` in their own class body,
        saying that they render the same then as when served and run as usual
        when swapped in; a subclass doesn't inherit this, as it may add
        behaviour that isn't safe. The page also mustn't set something up as
        the participant reaches it, render itself, or need what the server
        sets up as it serves each page.
        """
        if self.is_timeline_hold:
            return "it holds the timeline"
        undeclared = [
            type(component).__name__
            for component in self._swap_components()
            if not vars(type(component)).get("can_swap_in_advance", False)
        ]
        if undeclared:
            return f"{', '.join(undeclared)} doesn't set can_swap_in_advance"
        reasons = {
            **self._needs_the_server_because(),
            "it overrides consume": type(self).consume is not Page.consume,
            "it renders itself (delegated_render)": self.template_kind == "delegated",
        }
        return next((reason for reason, found in reasons.items() if found), None)

    def layout_key(self, fragment_html, experiment, participant):
        """Identify the page's ``#main-body``, JavaScript, ``page_config``, media and events in a partial render.

        A predicted trial page is only reused for the next trial if the two
        keys match, so that the page modules' ``update`` can show it.
        """
        main_body = self._timeline_fragment_inner_html(fragment_html, "main-body")
        if main_body is None:
            return None
        layout = json.dumps(
            [
                main_body,
                self.js_page_modules,
                self.js_dependencies,
                self.js_page_code,
                self.legacy_js_links,
                self.legacy_scripts,
                self._page_config_for(experiment, participant),
                self.media.data,
                self.events,
            ],
            default=str,
            sort_keys=True,
        )
        return hashlib.sha256(layout.encode()).hexdigest()[:16]

    @staticmethod
    def _extract_partial_render(rendered_html):
        Page._check_embedded_script_contract(rendered_html)
        inner = Page._timeline_fragment_inner_html(rendered_html or "")
        if inner is not None:
            return Page._inert_executable_script_tags(inner)
        soup = BeautifulSoup(rendered_html, "html.parser")
        Page._check_embedded_script_contract(soup)
        Page._make_embedded_scripts_inert(soup)
        return Page._extract_partial_body(soup)

    _MODULE_SCRIPT_TYPE = re.compile(
        r"""type\s*=\s*(?:(['"])module\1|module)(?=[\s>/])""",
        re.IGNORECASE,
    )

    @staticmethod
    def _check_embedded_script_contract(html):
        """Reject embedded modules in favor of managed page modules."""
        if not isinstance(html, BeautifulSoup):
            if not Page._MODULE_SCRIPT_TYPE.search(html or ""):
                return
            soup = BeautifulSoup(html, "html.parser")
        else:
            soup = html
        for script in soup.find_all("script"):
            script_type = (script.get("type") or "").strip().lower()
            if script_type == "module":
                raise ValueError(
                    'Embedded <script type="module"> tags are not supported '
                    "(error codes: embedded_module).\n\n"
                    "Migrate following "
                    f"{_SPA_UPGRADE_DOCS_URL}"
                    " — or, in Cursor, run /upgrade-to-psynet-14"
                )

    @staticmethod
    def _make_embedded_scripts_inert(soup):
        """Make rendered HTML scripts inert until the fragment is activated."""
        if isinstance(soup, str):
            return Page._inert_executable_script_tags(soup)

        executable_script_types = Page._EXECUTABLE_SCRIPT_TYPES
        for script in soup.find_all("script"):
            script_type = (script.get("type") or "").strip().lower()
            if script_type not in executable_script_types:
                continue
            script["type"] = "text/psynet-script"
        return soup

    @staticmethod
    def _extract_partial_body(soup):
        if isinstance(soup, str):
            soup = BeautifulSoup(soup, "html.parser")

        fragment = soup.find(id="psynet-timeline-fragment")
        if fragment is None:
            raise ValueError(
                "Failed to extract partial timeline body: could not find fragment root."
            )
        Page._copy_head_stylesheet_assets_to_fragment(soup, fragment)
        return fragment.decode_contents()

    @staticmethod
    def _copy_head_stylesheet_assets_to_fragment(soup, fragment):
        head = soup.find("head")
        if head is None:
            return

        css_container = fragment.find(id="psynet-page-css")
        if css_container is not None:
            existing_styles = {
                style.get_text() for style in css_container.find_all("style")
            }
            for style in head.find_all(
                "style", attrs={"data-psynet-fragment-style": True}, recursive=False
            ):
                style_text = style.get_text()
                if style_text not in existing_styles:
                    css_container.append(copy.copy(style))
                    existing_styles.add(style_text)

        css_link_container = fragment.find(id="psynet-page-css-links")
        if css_link_container is not None:
            existing_hrefs = {
                link.get("href")
                for link in css_link_container.find_all(
                    "link", rel=lambda value: value and "stylesheet" in value
                )
            }
            for link in head.find_all(
                "link",
                attrs={"data-psynet-fragment-stylesheet": True},
                rel=lambda value: value and "stylesheet" in value,
                recursive=False,
            ):
                href = link.get("href")
                if href not in existing_hrefs:
                    css_link_container.append(copy.copy(link))
                    existing_hrefs.add(href)

    @property
    def plain_text(self):
        """
        A plain text version of the page's content.
        This is used for testing purposes.
        Users are invited to override this method in subclasses.
        """
        return "Not implemented"


class PageMaker(Elt):
    """
    A page maker is defined by a function that is executed when
    the participant requests the relevant page.

    Parameters
    ----------

    function:
        A function that may take up to two arguments, named ``experiment``
        and ``participant``. These arguments correspond to instantiations
        of the class objects :class:`psynet.experiment.Experiment`
        and :class:`psynet.participant.Participant` respectively.
        The function should return either a single test element
        (e.g. :class:`psynet.timeline.Page`, :class:`psynet.timeline.PageMaker`,
        :class:`psynet.timeline.CodeBlock`) or a list of such elements.
        Note that :class:`psynet.timeline.PageMaker` objects can be nested
        arbitrarily deeply. Note also that, if the page maker returns multiple pages,
        then the function will be recomputed each time the participant progresses
        to the next page. This functionality can be used to make the latter
        pages depend on the earlier pages in the page maker.

    time_estimate:
        Time estimated to complete the segment. This time estimate is used
        for predicting the overall length of the experiment and hence
        generating the progress bar. The actual time credit given to the
        participant is determined by ``time_estimate`` parameters
        provided to the pages generated by ``function``.
        However, there is an exception provided for back-compatibility:
        if ``function`` generates a list containing solely :class:`psynet.timeline.Page`
        or :class:`psynet.timeline.PageMaker` objects, and if those objects are all missing
        ``time_estimate`` values, then these ``time_estimate`` values will be imputed by dividing
        the parent :class:`psynet.timeline.PageMaker`'s ``time_estimate``
        by the number of produced elements.

    accumulate_answers:
        If ``True``, ``participant.answer`` becomes a dict when the page maker
        starts, and each page saves its answer under its label as soon as it
        is submitted, so later pages can read earlier answers. A repeated
        label is saved as ``label_1``, ``label_2`` and so on. Answers from
        nested accumulating page makers or trials go into the same dict.
    """

    returns_time_credit = True

    def __init__(
        self,
        function: Callable[..., "TimelineLogic"],
        time_estimate: Optional[float] = None,
        accumulate_answers: bool = False,
        label: str = "page_maker",
    ):
        super().__init__()

        assert callable(function)

        self.function = function
        self.time_estimate = time_estimate
        self.accumulate_answers = accumulate_answers
        self.expected_repetitions = 1
        self.label = label

    def resolve(self, experiment, participant, position):
        """
        This function 'resolves' the page maker by calling its underlying
        function and hence returning its underlying timeline logic.

        Parameters
        ----------
        experiment :
            The experiment instance.

        participant :
            The participant instance.

        position :
            The position of the page maker within the timeline.
            This is used for setting the IDs of the timeline
            elements that are produced.

        Returns
        -------

        A list of ``Elt`` objects.
        """
        res = call_function_with_context(
            self.function,
            self=self,
            experiment=experiment,
            participant=participant,
        )
        # The timeline needs an element to advance past.
        res = join(res) or [NullElt()]

        for elt in res:
            if isinstance(elt, StartModule):
                raise ValueError(
                    "Sorry, you cannot use modules or trial makers inside the lambda functions of "
                    "page makers or for loops. These need to be defined upon construction of the timeline."
                )

        self.impute_time_estimates(res)
        self.check_time_estimates(res)

        res = join(
            StartAccumulateAnswers() if self.accumulate_answers else None,
            res,
            EndAccumulateAnswers() if self.accumulate_answers else None,
        )

        res = with_fixed_progress(res, self.time_estimate)

        for i, elt in enumerate(res):
            elt.id = position + [i]
            elt.created_within_page_maker = True
            elt.links = {**self.links, **elt.links}
            if self._after_trial:
                elt._after_trial = True
            if self._between_trials:
                elt._between_trials = True
        return res

    def impute_time_estimates(self, elts):
        # This is performed for back-compatibility;
        # basically, if all the elements are pages or page makers
        # and none of them have time estimates, then we compute
        # their time estimates by equally subdividing the time estimate
        # for the parent page maker.
        if all(
            [
                isinstance(elt, (Page, PageMaker)) and elt.time_estimate is None
                for elt in elts
            ]
        ):
            n = len(elts)
            for elt in elts:
                elt.time_estimate = self.time_estimate / n

    def check_time_estimates(self, elts):
        for elt in elts:
            if elt.returns_time_credit and elt.time_estimate is None:
                raise RuntimeError(
                    f"One of the elements in the page maker was missing a time estimate ({elt})"
                )


class PageMakerFinishedError(Exception):
    pass


class Timeline:
    def __init__(self, *args, **branch_kwargs):
        from collections import OrderedDict

        from psynet.end import (
            ImmediateExitLogic,
            RejectedConsentLogic,
            SuccessfulEndLogic,
            UnsuccessfulEndLogic,
        )
        from psynet.page import SuccessfulEndPage

        default_branches = OrderedDict(
            [
                ("successful_end", SuccessfulEndLogic()),
                ("unsuccessful_end", UnsuccessfulEndLogic()),
                ("early_exit_release", ImmediateExitLogic()),
                ("rejected_consent", RejectedConsentLogic()),
            ]
        )
        default_branches.update(branch_kwargs)
        self.terminal_branch_names = frozenset(default_branches)
        self.experiment_class = None
        """The experiment class that this timeline belongs to, set when that class is defined."""

        self.elts = OrderedDict()
        self.elts["main"] = join(*args, SuccessfulEndPage())
        for name, content in default_branches.items():
            self.elts[name] = join(content)

        self._compile()

    def _compile(self):
        self.modules, self.module_list = self.compile_modules()
        self.check_elts()
        self.add_elt_ids()
        self.estimated_time_credit = CreditEstimate(list(self.all_elts))

    def insert_at_start(self, *elts):
        """Insert elements at the start of the main branch and recompile the timeline."""
        for elt in self.all_elts:
            elt.id = None
        self.elts["main"] = join(*elts, self.elts["main"])
        for attr in (
            "trial_makers",
            "has_growable_trial_makers",
            "has_barriers",
            "has_sync_groups",
        ):
            self.__dict__.pop(attr, None)
        self._compile()

    @property
    def all_elts(self):
        """Iterate over all elements across all branches."""
        for branch_elts in self.elts.values():
            yield from branch_elts

    def get_participant_branch(self, participant):
        """Return the name of the branch the participant is currently in."""
        return participant.elt_id[0]

    def participant_is_in_end_logic(self, participant):
        """Return True if the participant is in any end logic branch."""
        return self.get_participant_branch(participant) in self.terminal_branch_names

    def redirect_to_branch(self, experiment, participant, branch_name):
        """Redirect a participant to the start of a named branch.

        This should only be called from within ``advance_page`` (i.e. from
        an ``Elt.consume`` method).  For redirects originating outside the
        page-advance loop (e.g. background tasks), set
        ``participant.pending_redirect`` instead so that the redirect is
        applied on the next page transition. That queued redirect does not
        keep an in-progress trial valid; ``participant.fail()`` has already
        failed incomplete trials.
        """
        if branch_name not in self.elts:
            raise ValueError(f"Unknown timeline branch: {branch_name!r}")
        participant.elt_id = [branch_name, -1]
        participant.elt_id_max = []

    def compile_modules(self):
        modules = {}
        module_list = []
        for elt in self.all_elts:
            if isinstance(elt, StartModule):
                module = elt.module
                if module.id in modules:
                    raise ValueError(f"Duplicated module name detected: {module.id}")
                modules[module.id] = module
                module_list.append(module)
        return modules, module_list

    def check_elts(self):
        assert isinstance(self.elts, dict)
        assert "main" in self.elts
        assert len(self.elts["main"]) > 0
        self.check_for_time_estimate()
        self.check_modules()
        self.check_barrier_ids()
        self.check_group_policies()

    def check_group_policies(self):
        """Check that groupers say what happens when late members shrink their groups, and how newcomers are admitted."""
        from .sync import check_admission_points, check_group_dropout_policies

        check_group_dropout_policies(self._barriers())
        check_admission_points(self._barriers())

    def _barriers(self):
        """Yield the barrier behind each timeline element that has one."""
        from .sync import Barrier

        for elt in self.all_elts:
            barrier = elt if isinstance(elt, Barrier) else elt.links.get("barrier")
            if isinstance(barrier, Barrier):
                yield barrier

    def check_barrier_ids(self):
        """Reject one barrier ID used with different release behavior.

        Sequential groupers may share an ID after the first pool deactivates,
        but only when their persisted behavior hashes match. Overlapping
        definitions in the same timeline must use distinct IDs.
        """
        from .barrier_spec import behavior_hash

        seen = {}
        hashes = {}
        for barrier in self._barriers():
            digest = hashes.get(id(barrier))
            if digest is None:
                digest = behavior_hash(barrier)
                hashes[id(barrier)] = digest
            previous = seen.get(barrier.id)
            if previous is not None and previous != digest:
                raise ValueError(
                    f"Barrier ID '{barrier.id}' is used with different behavior. "
                    "Give each distinct waiting pool its own id_."
                )
            seen[barrier.id] = digest

    def check_for_time_estimate(self):
        for elt in self.all_elts:
            if (
                isinstance(elt, Page) or isinstance(elt, PageMaker)
            ) and elt.time_estimate is None:
                raise ValueError(
                    f"Element {elt!r} of the timeline was missing a time_estimate value."
                )

    def check_modules(self):
        modules = [x.label for x in self.all_elts if isinstance(x, StartModule)]
        counts = Counter(modules)
        duplicated = [key for key, value in counts.items() if value > 1]
        if len(duplicated) > 0:
            raise ValueError(
                "The following module ID(s) were duplicated in your timeline: "
                + ", ".join(duplicated)
                + ". PsyNet timelines may not contain duplicated module IDs. "
                + "You will need to update your timeline to fix this. "
                + "This will probably mean updating one or more `id_` arguments in your "
                + "trial makers and/or pre-screening tasks."
            )

    @property
    def consents(self):
        from .consent import Consent

        return [elt for elt in self.elts["main"] if isinstance(elt, Consent)]

    def check_consents(self, experiment):
        recruiter = experiment.recruiter
        recruiter.check_consents(self.consents)

    def get_module(self, module_id):
        try:
            return self.modules[module_id]
        except IndexError:
            raise RuntimeError(f"Couldn't find module with id = {module_id}.")

    @cached_property
    def trial_makers(self):
        return {
            e.trial_maker_id: e.trial_maker
            for e in self.all_elts
            if isinstance(e, RegisterTrialMaker)
        }

    @cached_property
    def has_growable_trial_makers(self):
        """Return whether any registered trial maker can grow chains."""
        return any(
            _is_growable_trial_maker(trial_maker)
            for trial_maker in self.trial_makers.values()
        )

    @cached_property
    def has_barriers(self):
        """Return whether the timeline defines any synchronization barriers."""
        return any(self._barriers())

    @cached_property
    def has_sync_groups(self):
        """Return whether the timeline defines any sync-group barriers or groupers."""
        from .sync import GroupBarrier, Grouper

        return any(
            isinstance(barrier, (Grouper, GroupBarrier)) for barrier in self._barriers()
        )

    def get_trial_maker(self, trial_maker_id):
        try:
            return self.trial_makers[trial_maker_id]
        except IndexError:
            raise RuntimeError(f"Couldn't find trial maker with id = {trial_maker_id}.")

    def add_elt_ids(self):
        for branch_name, branch_elts in self.elts.items():
            for i, elt in enumerate(branch_elts):
                expected_id = [branch_name, i]
                if elt.id is not None and elt.id != expected_id:
                    raise ValueError(
                        f"Failed to set unique IDs for each element in the timeline "
                        f"(the same element was reused at positions {elt.id} and {expected_id}). "
                        "This usually means that the same Python object instantiation is reused multiple times "
                        "in the same timeline. This kind of reusing is not permitted, instead you should "
                        "create a fresh instantiation of each element, e.g. by calling a function twice."
                    )
                elt.id = expected_id

    def __len__(self):
        return sum(len(branch) for branch in self.elts.values())

    def __getitem__(self, key: Union[str, list]):
        if isinstance(key, str):
            return self.elts[key]

        if isinstance(key, list):
            selected = self.elts
            for k in key:
                selected = selected[k]
            return selected

        raise TypeError(
            f"Timeline indices must be strings or lists, not {type(key).__name__}"
        )

    def index(self, elt: Elt):
        if elt.id is None:
            raise ValueError(
                "Cannot index an element that has yet to be assigned an ID."
            )

        return elt.id

    @log_time_taken
    def get_current_elt(self, experiment, participant):
        # ``participant.elt_id`` is a list where the first element is the branch
        # name (e.g. ``"main"``), the second element is the index within that
        # branch, and any further elements represent position within nested
        # page makers.
        # For example, ``["main", 10, 3, 2]`` means: go to the ``main`` branch,
        # element 10 (which must be a page maker), element 3 within that page
        # maker (also a page maker), element 2 within that.
        num_levels = len(participant.elt_id)
        selected = self.elts

        for depth, index in enumerate(participant.elt_id):
            try:
                index_max = participant.elt_id_max[depth]
            except IndexError:
                index_max = None

            if isinstance(selected, PageMaker):
                try:
                    if index_max is not None and index > index_max:
                        raise IndexError
                    position = participant.elt_id[0:depth]
                    with forbid_commits(_timeline_step_name(selected)):
                        selected = selected.resolve(experiment, participant, position)
                    if index_max is None:
                        participant.elt_id_max.append(len(selected) - 1)
                except IndexError:
                    assert depth + 1 == num_levels
                    raise PageMakerFinishedError

            selected = selected[index]

        return selected

    def _page_to_render_in_advance(self, participant, page):
        """The timeline page after ``page``, if the browser can show it before ``page`` is answered.

        Only a page directly after a top-level page qualifies, so no code runs
        between the two, and pages outside page makers show the same content
        to every participant. ``page`` must also allow being left before the
        server has its answer, and the following page being rendered early.
        """
        from .utils import get_config

        if (
            len(participant.elt_id) != 2
            or page.id != participant.elt_id
            or page.upcoming_pages is not None
            or participant.group_removal_notice is not None
            or not get_config().get("inplace_timeline_transitions")
        ):
            return None
        branch, index = participant.elt_id
        elts = self.elts[branch]
        following = elts[index + 1] if index + 1 < len(elts) else None
        if not isinstance(following, Page) or not following.render_in_advance:
            return None
        reason = page._cannot_be_left_early_because()
        if reason is not None:
            _log_waiting_for_the_server("after", page, reason)
            return None
        reason = following._cannot_be_rendered_early_because()
        if reason is not None:
            _log_waiting_for_the_server("before showing", following, reason)
            return None
        return following

    def _page_to_go_back_to(self, participant, page):
        """The timeline page before ``page``, if the participant can go back to it."""
        if self._back_button(participant, page) == "enabled":
            branch, index = page.id
            previous = self.elts[branch][index - 1]
            if self._back_restore_point(participant, previous) is not None:
                return previous
        return None

    def _record_back_restore_point(self, participant, page):
        """Remember the time credit and progress before ``page`` is answered, for Back.

        Only a page that the next page can go back to gets a restore point;
        any other page ends the run of pages Back can return through, so the
        list is cleared.
        """
        position = page.id
        if (
            position is not None
            and len(position) == 2
            and self._can_go_back(position[0], position[1] + 1)
        ):
            participant.back_restore_points = [
                *(participant.back_restore_points or []),
                [list(position), participant.time_credit, participant.progress],
            ]
        elif participant.back_restore_points:
            participant.back_restore_points = []

    def _back_restore_point(self, participant, previous):
        """The ``(time_credit, progress)`` from before ``previous`` was answered, or ``None``."""
        points = participant.back_restore_points or []
        if points and points[-1][0] == list(previous.id):
            return points[-1][1], points[-1][2]
        return None

    def _back_button(self, participant, page):
        """How ``page`` shows its Back button: ``"enabled"``, ``"disabled"`` or ``None``.

        Back is enabled when the page can go back to the page before it, as
        described in :meth:`_can_go_back`. A page that the next page can go
        back to shows it disabled, so it doesn't appear from nowhere on the
        next page.
        """
        from .modular_page import NextButton
        from .utils import get_config

        position = page.id
        if (
            position is None
            or len(position) != 2
            or participant.answer_accumulation_depth
            or participant.group_removal_notice is not None
            or not get_config().get("inplace_timeline_transitions")
        ):
            return None
        branch, index = position
        if self._can_go_back(branch, index):
            return "enabled"
        if (
            self._can_go_back(branch, index + 1)
            and page.show_back_button
            and any(isinstance(b, NextButton) for b in getattr(page, "buttons", ()))
        ):
            return "disabled"
        return None

    def _can_go_back(self, branch, index):
        """Whether the page at ``index`` in ``branch`` can go back to the page before it.

        As with pages rendered in advance, both pages must be next to each
        other directly in the timeline, so no code runs between them, and
        must show the same to every participant. Back sits beside Next, so
        the page must have a Next button, and so must the earlier page, so
        that the participant can move on from it again. The earlier page must collect no
        answer, so going back never revises one, and must not override
        ``on_complete``, which would run again. Neither page may be one a
        barrier shows while the participant waits, as a release moves the
        participant on from there.
        """
        from .modular_page import ModularPage, NextButton, NullControl

        elts = self.elts[branch]
        if not 0 < index < len(elts):
            return False
        page, previous = elts[index], elts[index - 1]

        def has_next_button(page):
            return any(isinstance(b, NextButton) for b in getattr(page, "buttons", ()))

        return (
            isinstance(page, Page)
            and page.show_back_button
            and has_next_button(page)
            and not page.is_timeline_hold
            and "barrier" not in page.links
            and page._cannot_be_rendered_early_because() is None
            and not page._recording_capture_sources()
            and isinstance(previous, ModularPage)
            and has_next_button(previous)
            and isinstance(previous.control, NullControl)
            and not previous.is_timeline_hold
            and "barrier" not in previous.links
            and previous._cannot_be_rendered_early_because() is None
            and type(previous).on_complete is Page.on_complete
        )

    def go_back(self, experiment, participant):
        """Show the participant the page before the current one again.

        The time credit and progress return to what they were before that
        page was answered, as they are given again when the participant
        moves on again.
        """
        page = self.get_current_elt(experiment, participant)
        previous = self._page_to_go_back_to(participant, page)
        if previous is None:
            raise ValueError(f"Can't go back from page {page.id}.")
        participant.time_credit, participant.progress = self._back_restore_point(
            participant, previous
        )
        participant.back_restore_points = participant.back_restore_points[:-1]
        participant.elt_id = list(previous.id)
        previous.consume(experiment, participant)
        return previous

    def _pages_rendered_in_advance(self, participant, page):
        """The pages that the browser can show after ``page``."""
        following = self._page_to_render_in_advance(participant, page)
        if following is None:
            return None
        # Timeline pages are shared by all participants, and the payload sets
        # the page UUID it will have.
        following = copy.copy(following)
        following._page_key = ".".join(str(i) for i in following.id)
        following._rendered_in_advance = True
        following._pre_render_once()
        return [following]

    @log_time_taken
    def advance_page(self, experiment, participant):
        participant._in_advance_page = True
        try:
            if participant.pending_redirect:
                # Apply a queued fail() redirect before further timeline
                # logic, so ``_finalize_trial`` does not run for the page
                # that was open when the participant was failed.
                branch = participant.pending_redirect
                participant.pending_redirect = None
                self.redirect_to_branch(experiment, participant, branch)

            finished = False
            while not finished:
                participant.elt_id[-1] += 1

                try:
                    new_elt = self.get_current_elt(experiment, participant)
                except PageMakerFinishedError:
                    participant.elt_id = participant.elt_id[:-1]
                    participant.elt_id_max = participant.elt_id_max[:-1]
                    continue
                if isinstance(new_elt, PageMaker):
                    participant.elt_id.append(-1)
                    continue

                with forbid_commits(_timeline_step_name(new_elt)):
                    new_elt.consume(experiment, participant)

                if isinstance(new_elt, Page):
                    finished = True
        finally:
            participant._in_advance_page = False

    def estimated_max_reward(self, wage_per_hour):
        return self.estimated_time_credit.get_max("reward", wage_per_hour=wage_per_hour)

    def estimated_completion_time(self, wage_per_hour):
        return self.estimated_time_credit.get_max("time", wage_per_hour=wage_per_hour)


class CreditEstimate:
    def __init__(self, elts):
        self._elts = join(elts)
        self._max_time = self._estimate_max_time(self._elts)

    def get_max(self, mode, wage_per_hour=None):
        if mode == "time":
            return self._max_time
        elif mode == "reward":
            assert wage_per_hour is not None
            return self._max_time * wage_per_hour / (60 * 60)
        elif mode == "all":
            return {
                "time_seconds": self._max_time,
                "time_minutes": self._max_time / 60,
                "time_hours": self._max_time / (60 * 60),
                "reward": self.get_max("reward", wage_per_hour=wage_per_hour),
            }

    def _estimate_max_time(self, elts: List[Elt]):
        time_credit = 0.0
        pos = 0

        while True:
            if pos == len(elts):
                return time_credit

            elt = elts[pos]

            if elt.returns_time_credit:
                time_credit += elt.time_estimate * elt.expected_repetitions

            if isinstance(elt, StartFixElt):
                pos = elts.index(elt.end_fix)

            elif isinstance(elt, EndFixElt):
                time_credit += elt.time_credit * elt.expected_repetitions
                pos += 1

            elif isinstance(elt, StartSwitch):
                time_credit += self._estimate_switch_credit(elt, elts)
                pos = elts.index(elt.end_switch)

            elif isinstance(elt, EndSwitchBranch):
                pos = elts.index(elt.target)

            elif isinstance(elt, GoTo):
                pos = self._follow_go_to(go_to=elt, elts=elts)

            else:
                pos += 1

    def _estimate_switch_credit(self, elt, elts):
        return max(
            [
                self._estimate_max_time(
                    elts[elts.index(branch_start) : (1 + elts.index(elt.end_switch))]
                )
                for key, branch_start in elt.branch_start_elts.items()
            ]
        )

    def _follow_go_to(self, go_to, elts) -> Union[List, int]:
        if callable(go_to.target):
            raise ValueError(
                "Cannot proceed with timeline simulation as this GoTo's target is only known at run time"
            )
        elif isinstance(go_to.target, Elt):
            return elts.index(go_to.target)
        elif isinstance(go_to.target, list):
            for i, elt in enumerate(elts):
                if elt.id == go_to.target:
                    return i
        raise ValueError(f"Failed to follow GoTo to target {go_to.target}")


def estimate_duration(logic):
    # This join ensures that any modules are resolved into lists of Elts.
    elts = join(logic)
    return CreditEstimate(elts).get_max("time")


def _is_growable_trial_maker(trial_maker):
    """Return True if *trial_maker* is a chain trial maker whose chains can grow."""
    from .trial.chain import ChainTrialMaker
    from .trial.static import StaticChain

    if not isinstance(trial_maker, ChainTrialMaker):
        return False
    if trial_maker.chain_class is not StaticChain:
        return True
    # The standard selector requires head.can_spawn, which StaticChain
    # clears. An override at any stage can select different candidates.
    return any(
        getattr(type(trial_maker), method) is not getattr(ChainTrialMaker, method)
        for method in (
            "get_chains_ready_to_grow",
            "ready_to_grow_chain_id_select",
            "chain_ready_to_grow_condition",
            "local_head_ready_condition",
        )
    )


def _page_trial(page, participant):
    """Return the trial that ``page``'s recordings belong to, or ``None``.

    Feedback pages keep the trial that just finished, but pages from
    :meth:`~psynet.trial.main.TrialMaker.show_after_trial` don't.
    """
    return None if page._between_trials else participant.current_trial


def _trial_owning_page(participant):
    """Return the trial whose pages the participant is on, or ``None``."""
    from psynet.trial.main import Trial

    trial = participant.current_trial
    # Pages after _finalize_trial (feedback, or pages before the next
    # trial is prepared) leave current_trial set but don't belong to it.
    # A failed participant's trial never completes, and their remaining
    # pages (such as the unsuccessful-end page) don't belong to it either.
    if isinstance(trial, Trial) and not trial.complete and not participant.failed:
        return trial
    return None


class FailedValidation:
    def __init__(self, message="Invalid response, please try again."):
        self.message = message


class ResponseNotReady:
    """Returned by a page's
    :meth:`~psynet.timeline.Page.check_ready_for_response` to refuse a
    response the page can accept only later.

    The page resends the response by itself, so use it for a wait that ends
    without the participant, such as a game still being saved. To have the
    participant change their response, return a
    :class:`~psynet.timeline.FailedValidation` from ``validate`` instead.
    Neither a browser nor a bot stops resending, so if the wait might never
    end, raise an error from ``check_ready_for_response`` once it has gone
    on too long.

    Parameters
    ----------

    message
        The message shown to the participant while the page waits.

    retry_after
        The number of seconds after which the page resends the response.
    """

    def __init__(self, message, retry_after=1):
        if not (is_number(retry_after) and retry_after > 0):
            raise ValueError("retry_after must be a positive number.")
        self.message = message
        self.retry_after = retry_after


@register_table
class _Response(SQLBase, SQLMixin):
    """
    This virtual class is not to be used directly.
    We use it as the parent class for the ``Response`` class
    to sidestep the following SQLAlchemy error:

    sqlalchemy.exc.InvalidRequestError: Attribute name 'metadata'
    is reserved for the MetaData instance when using a declarative base class.
    """

    __tablename__ = "response"


class Response(_Response):
    """
    A database-backed object that stores the participant's response to a
    :class:`~psynet.timeline.Page`.
    By default, one such object is created each time the participant
    tries to advance to a new page.

    Attributes
    ----------

    answer
        The participant's answer, after formatting.

    page_type: str
        The type of page administered.

    successful_validation: bool
        Whether the response validation was successful,
        allowing the participant to advance to the next page.

    trial_id: int
        ID of :attr:`trial`.

    trial
        The :class:`~psynet.trial.main.Trial` whose pages
        (:meth:`~psynet.trial.main.Trial.show_trial`) the participant
        submitted this response on, including submissions rejected by
        validation. ``None`` for pages outside a trial, including feedback
        pages and pages submitted after the participant failed.
        Recordings follow a different rule: a recording made on a feedback
        page (:meth:`~psynet.trial.main.Trial.show_feedback`) is stored with
        the trial that just finished.
    """

    participant_id = Column(Integer, ForeignKey("participant.id"), index=True)
    participant = relationship(
        "psynet.participant.Participant",
        back_populates="all_responses",
        foreign_keys=[participant_id],
    )
    trial_id = Column(Integer, ForeignKey("trial.id"), index=True)
    trial = relationship("psynet.trial.main.Trial", foreign_keys=[trial_id])

    question = Column(String)
    answer = Column(PythonObject)
    page_type = Column(String)
    successful_validation = Column(Boolean)
    recording_receipt_hash = Column(String, index=True)
    recording_receipt = Column(PythonObject)

    # metadata is a protected attribute in SQLAlchemy, hence the underscore
    # and the functional setter/getter.
    metadata_ = Column(PythonObject)

    @property
    def metadata(self):
        """
        A dictionary of metadata associated with the Response object.
        Stored in the ``details`` field in the database.
        """
        return self.metadata_

    @metadata.setter
    def metadata(self, metadata):
        self.metadata_ = metadata

    @property
    def time_limit_reached(self) -> bool:
        """Whether the page's ``time_limit`` ran out before this answer was given.

        See :class:`~psynet.timeline.Page`.
        """
        return bool((self.metadata or {}).get("time_limit_reached"))

    @property
    def too_late_for_group(self) -> bool:
        """Whether this answer arrived after the participant's group went on without them.

        It is ``True`` when a barrier removed the participant from their group
        for being late (``late_after``, with any ``late_action``) while they were on this
        page, whether the group carried on or was dissolved. The group didn't
        use the answer, so a move in a game, for example, usually shouldn't
        count.
        """
        return bool((self.metadata or {}).get("too_late_for_group"))

    async_jobs = relationship("AsyncJob")
    async_processes = _deprecated_async_processes
    # assets = relationship(
    #     "Asset", collection_class=attribute_mapped_collection("label_or_key")
    # )

    errors = relationship("ErrorRecord")

    def __init__(
        self,
        participant,
        label,
        page_type,
        answer=None,
        metadata=None,
        trial=None,
    ):
        self.participant_id = participant.id
        self.trial = trial
        self.question = label
        self.page_type = page_type
        self.answer = answer
        self.metadata = metadata


def is_list_of(x, what):
    if not isinstance(x, list):
        return False
    for val in x:
        if not isinstance(val, what):
            return False
    return True


def join(*args, stop_if: Optional[Callable] = None):
    """Join timeline elements, lists of elements and collections into one list.

    Parameters
    ----------
    args
        Elements, lists or tuples of them, collections such as barriers or
        trial makers, and functions (which become :class:`CodeBlock` s).
        ``None`` is skipped.
    stop_if
        Optional function taking ``participant`` and/or ``experiment``.
        If given, it is checked before each argument, and once it returns
        ``True`` the participant skips the remaining arguments. Each
        argument runs whole once started, so pass ``join(...)`` as one
        argument for steps that must not be separated. A list or tuple is
        one argument too: unpack it, as in ``join(*steps, stop_if=...)``,
        to check between its elements. For example,
        ``join(rules_page, game_starts_barrier, stop_if=left_group)``
        skips the barrier for a participant who left their group while
        reading the rules. Rounds of a group game are cued trials, which
        run whole anyway.
        Use :func:`for_loop` with ``stop_if`` to stop a loop, and a
        :func:`conditional` after the ``join`` to show something to those
        who stopped.
    """
    from .asset import AssetSpecification

    if stop_if is not None:
        return join(
            *(
                conditional(
                    lambda participant, experiment: (
                        not call_function_with_context(
                            stop_if, participant=participant, experiment=experiment
                        )
                    ),
                    arg,
                )
                for arg in args
                if arg is not None
            )
        )

    list_classes = (list, tuple)

    def normalize(arg, index):
        if arg is None:
            return []
        if isinstance(arg, FunctionType):
            return [CodeBlock(arg)]
        if isinstance(arg, EltCollection):
            return normalize(arg.resolve(), index)
        if isinstance(arg, (AssetSpecification, Elt)):
            return [arg]
        if isinstance(arg, list_classes):
            normalized = []
            for item in arg:
                normalized.extend(normalize(item, index))
            return normalized
        raise TypeError(
            f"Element {index + 1} of the input to join() was neither an Asset/Elt/EltCollection "
            f"nor a list/tuple of such objects: ({arg})."
        )

    normalized = []
    for i, arg in enumerate(args):
        normalized.extend(normalize(arg, i))
    return normalized


class StartWhile(NullElt):
    def __init__(self, label):
        super().__init__()
        self.label = label


class EndWhile(NullElt):
    def __init__(self, label):
        super().__init__()
        self.label = label


def _while_loop_state_key(loop_key, key):
    """Return the participant-var key under which a while loop stores ``key``."""
    return f"__{loop_key}__{key}"


def _get_while_loop_start_time(participant, loop_key):
    """Return the authoritative server start time for a while loop."""
    value = participant.var.get(
        _while_loop_state_key(loop_key, "loop_start_time"), default=None
    )
    return None if value is None else unserialise_datetime(value)


def _while_loop_timed_out(participant, loop_key, max_loop_time, now=None):
    """Return whether a while loop has reached its maximum duration."""
    if max_loop_time is None:
        return False
    if now is None:
        now = datetime.now()
    started_at = _get_while_loop_start_time(participant, loop_key)
    return (
        started_at is not None and (now - started_at).total_seconds() >= max_loop_time
    )


def _elt_key(elt, prefix):
    """Return a participant-state key for ``elt`` based on its timeline position.

    Elements get positional ids when the timeline is built, and elements made by
    a page maker get its id plus their index, so the key stays the same each
    time the page maker rebuilds them. A loop's callbacks find ``elt`` through
    an attribute of the element running them, not through a closure, because
    an enclosing ``while_loop`` runs copies of its elements and
    :func:`_copy_elts` points each copy's attributes at the other copies.
    """
    if elt.id is None:
        raise RuntimeError(
            f"{elt} has no timeline position yet, so its {prefix} state has no key. "
            "Was it left out of the timeline?"
        )
    return prefix + json.dumps(elt.id, separators=(",", ":"))


def _accepts_deprecated_labels(ignore=(), removed_positional=None):
    """Let a timeline construct accept deprecated label arguments, warning the caller.

    A string first argument, the old positional label, is passed on as
    ``label=``. Keyword arguments named in ``ignore`` (possibly including
    ``label``) are dropped. ``removed_positional`` maps an argument name to
    its old position after the label. The argument at that position is
    dropped if the call passed a positional label, or if it is a ``bool``,
    which the old call passed there before its label was deleted. Each call
    gives one warning naming everything it dropped, because Dallinger shows
    only one warning per line.
    """

    def decorator(func):
        name = func.__name__

        def warn(message):
            warnings.warn(
                f"{message} This will stop working in a future PsyNet version.",
                FutureWarning,
                stacklevel=3,
            )

        @wraps(func)
        def wrapper(*args, **kwargs):
            dropped = []
            positional_label = bool(args) and isinstance(args[0], str)
            if positional_label:
                if "label" in kwargs:
                    raise TypeError(f"{name}() got two labels.")
                if "label" in ignore:
                    dropped.append(f"a label (positional argument 1, {args[0]!r})")
                else:
                    kwargs["label"] = args[0]
                    warn(
                        f"{name}() no longer takes a label (positional argument 1, "
                        f"{args[0]!r}); delete it, or pass it as {name}(..., label=...)."
                    )
                args = args[1:]
            for arg, position in (removed_positional or {}).items():
                if len(args) > position and (
                    positional_label or isinstance(args[position], bool)
                ):
                    number = position + 1 + positional_label
                    dropped.append(
                        f"{arg} (positional argument {number}, {args[position]!r})"
                    )
                    args = args[:position] + args[position + 1 :]
            for arg in ignore:
                if arg in kwargs:
                    del kwargs[arg]
                    dropped.append(f"{arg}=")
            if dropped:
                pronoun = {1: "it", 2: "both"}.get(len(dropped), "them")
                warn(
                    f"{name}() no longer takes {' or '.join(dropped)}; "
                    f"delete {pronoun}."
                )
            return func(*args, **kwargs)

        return wrapper

    return decorator


def _default_while_loop_label(condition):
    """Name a while loop after its condition, e.g. ``ready`` or ``lambda@experiment.py:42``."""
    name = getattr(condition, "__name__", None)
    if name and name != "<lambda>":
        return name
    code = getattr(condition, "__code__", None)
    if code is None:
        return "while_loop"
    return f"lambda@{os.path.basename(code.co_filename)}:{code.co_firstlineno}"


_released_pass_barrier_id = ContextVar("psynet_released_pass_barrier_id", default=None)


@contextmanager
def _ending_released_pass(barrier_id):
    """End each ``while_loop`` reached in the released waiting pass of this barrier."""
    token = _released_pass_barrier_id.set(barrier_id)
    try:
        yield
    finally:
        _released_pass_barrier_id.reset(token)


def _in_released_pass(participant):
    """Return whether this request is skipping the participant's released waiting pass.

    Re-entering the same barrier in this request starts a new, unreleased
    visit, whose waiting logic runs as usual.
    """
    from .sync import _has_left_barrier

    barrier_id = _released_pass_barrier_id.get()
    return (
        barrier_id is not None
        and participant.waiting_barrier_id == barrier_id
        and _has_left_barrier(participant, barrier_id)
    )


@_accepts_deprecated_labels()
def while_loop(
    condition: Callable,
    logic,
    expected_repetitions: int,
    max_loop_time: Optional[Union[float, Callable]] = None,
    fix_time_credit=True,
    fail_on_timeout=True,
    on_timeout: Optional[Callable] = None,
    extend_while: Optional[Callable] = None,
    label: Optional[str] = None,
    _ends_in_released_pass=True,
):
    """
    Loops a series of elts while a given criterion is satisfied.
    The criterion function is evaluated once at the beginning of each loop.
    Inside a barrier's ``waiting_logic``, the loop ends at its next check
    once the barrier releases the participant. This also ends PsyNet's own
    waits in that pass, such as waiting for a trial or for asynchronous
    processing.

    Parameters
    ----------

    condition:
        A function with up to two arguments named ``participant`` and ``experiment``,
        that is executed once the participant reaches the corresponding part of the timeline,
        returning a Boolean.

    logic:
        An elt (or list of elts) to display while ``condition`` returns ``True``.
        The loop uses copies of these elts, so a ``GoTo`` outside the loop
        can't target one of them.

    expected_repetitions:
        The number of times the loop is expected to be seen by a given participant.
        This doesn't have to be completely accurate, but it is used for estimating the length
        of the total experiment.

    max_loop_time:
        The maximum time in seconds for staying in an active loop. Once exceeded,
        the participant is presented the ``UnsuccessfulEndPage`` unless
        ``fail_on_timeout`` is False. Default: None (unlimited).
        May also be a callable accepting ``participant`` and/or ``experiment``
        and returning seconds or None. It is evaluated once on entering the loop;
        polling does not restart or recalculate the budget.

    fix_time_credit:
        Whether participants should receive the same time credit irrespective of whether
        ``condition`` returns ``True`` or not; defaults to ``True``, so that all participants
        receive the same credit.

    fail_on_timeout:
        Whether the participants should be failed when the ``max_loop_time`` is reached.
        Setting this to ``False`` will not return the ``UnsuccessfulEndPage`` when maximum time has elapsed
        but allow them to proceed to the next page.

    on_timeout:
        Optional callable invoked when ``max_loop_time`` is exceeded.
        Called with ``participant=...``.

    extend_while:
        Optional callable accepting ``participant`` and/or ``experiment``,
        checked at the start of each pass through the loop. Whenever it
        returns ``True``, the loop does not time out on that pass and the
        ``max_loop_time`` clock restarts from zero.

    label:
        Name of the loop in logs and in the ``while_loop:<label>`` failure tag
        given on timeout. Defaults to the name of ``condition``, or for a
        lambda its file and line, e.g. ``lambda@experiment.py:42``.

    Returns
    -------

    list
        A list of elts that can be embedded in a timeline using :func:`psynet.timeline.join`.
    """
    if label is None:
        label = _default_while_loop_label(condition)

    start_while = StartWhile(label)
    end_while = EndWhile(label)

    logic = multiply_expected_repetitions(_copy_elts(join(logic)), expected_repetitions)

    def condition_wrapped(participant, experiment, self):
        if _ends_in_released_pass and _in_released_pass(participant):
            return False
        result = call_function_with_context(
            condition, participant=participant, experiment=experiment, _elt=self
        )
        logger.debug(f"Evaluating while_loop ({label}) condition: result = {result}")
        return result

    def loop_key(elt):
        return _elt_key(elt._while_loop_start, "while_loop")

    def state_key(elt, key):
        return _while_loop_state_key(loop_key(elt), key)

    def start_loop(participant, experiment, self):
        """Snapshot the loop's start and runtime budget once per entry."""
        participant.var.set(
            state_key(self, "loop_start_time"), serialise(datetime.now())
        )
        if callable(max_loop_time):
            participant.var.set(
                state_key(self, "loop_max_time"),
                call_function_with_context(
                    max_loop_time, participant=participant, experiment=experiment
                ),
            )

    def max_loop_time_condition(participant, experiment, self):
        """Check elapsed time against the budget saved on entry."""
        if extend_while is not None and call_function_with_context(
            extend_while, participant=participant, experiment=experiment
        ):
            participant.var.set(
                state_key(self, "loop_start_time"),
                serialise(datetime.now()),
            )
            return False
        limit = (
            participant.var.get(state_key(self, "loop_max_time"))
            if callable(max_loop_time)
            else max_loop_time
        )
        return _while_loop_timed_out(participant, loop_key(self), limit)

    from .page import UnsuccessfulEndPage

    timeout_callback = (
        CodeBlock(
            lambda participant: call_function_with_context(
                on_timeout, participant=participant
            )
        )
        if on_timeout is not None
        else None
    )

    if fail_on_timeout is True:
        after_timeout_logic = join(
            timeout_callback,
            UnsuccessfulEndPage(
                failure_tags=[f"while_loop:{label}", "fail_on_timeout"]
            ),
        )
    else:
        after_timeout_logic = join(timeout_callback, GoTo(end_while))

    time_estimate = CreditEstimate(logic).get_max("time")

    # A resolved condition exits before checking timeouts. For example, returning
    # to an inactive browser tab must not time out work that has already finished.
    timeout_check = conditional(
        max_loop_time_condition,
        after_timeout_logic,
        # The while loop includes its own progress bounds, so we don't need to bound progress
        # within this inner component.
        bound_progress=False,
        time_estimate=0.0,
    )
    start_loop_elt = CodeBlock(start_loop)
    for elt in [start_loop_elt, *timeout_check]:
        elt._while_loop_start = start_while

    conditional_logic = join(timeout_check, logic, GoTo(start_while))

    elts = join(
        start_loop_elt,
        start_while,
        conditional(
            condition_wrapped,
            conditional_logic,
            # The while loop includes its own progress bounds, so we don't need to bound progress here.
            # Moreover, this conditional contains a GoTo, which will cause the progress bound logic
            # to fail if enabled here.
            bound_progress=False,
            time_estimate=time_estimate,
        ),
        end_while,
    )

    elts = with_fixed_progress(elts, time_estimate)

    if fix_time_credit:
        elts = with_fixed_time_credit(elts, time_estimate)

    return elts


def check_branches(branches):
    for branch_name, branch_elts in branches.items():
        branches[branch_name] = join(branch_elts)
    return branches


@_accepts_deprecated_labels(
    ignore=("label", "log_chosen_branch"), removed_positional={"log_chosen_branch": 4}
)
def switch(
    function: Callable,
    branches: dict,
    fix_time_credit: bool = False,
    bound_progress: bool = True,
    time_estimate: float = None,
):
    """
    Selects a series of elts to display to the participant according to a
    certain condition.

    Parameters
    ----------

    function:
        A function with up to two arguments named ``participant`` and ``experiment``,
        that is executed once the participant reaches the corresponding part of the timeline,
        returning a key value with which to index ``branches``.

    branches:
        A dictionary indexed by the outputs of ``function``; each value should correspond
        to an elt (or list of elts) that can be selected by ``function``.

    fix_time_credit:
        Whether participants should receive the same time credit irrespective of the branch taken.
        Defaults to ``False``; if set to ``True``,
        all participants receive the same credit, corresponding to the branch with the maximum time credit.

    bound_progress:
        Whether the progress estimate should be 'bound' such that, whatever happens, when the participant
        exits the conditional construct, the progress estimate will be the same as if the participant
        had taken the branch with the maximum time credit. Defaults to ``True``.

    time_estimate:
        An optional time estimate to use for the switch construct. If not provided, the time estimate
        will be estimated by computing time estimates for all branches and taking the maximum.

    Returns
    -------

    list
        A list of elts that can be embedded in a timeline using :func:`psynet.timeline.join`.
    """
    branches = check_branches(branches)

    all_branch_starts = dict()
    all_elts = []
    end_switch = EndSwitch()

    for branch_name, branch_elts in branches.items():
        branch_start = StartSwitchBranch(branch_name)
        branch_end = EndSwitchBranch(branch_name, end_switch)
        branch_elts = join(branch_elts)
        all_branch_starts[branch_name] = branch_start
        all_elts = all_elts + [branch_start] + branch_elts + [branch_end]

    start_switch = StartSwitch(
        function,
        branch_start_elts=all_branch_starts,
        end_switch=end_switch,
    )
    combined_elts = [start_switch] + all_elts + [end_switch]

    if time_estimate is None:
        time_estimate = max(
            [
                CreditEstimate(branch_elts).get_max("time")
                for branch_elts in branches.values()
            ]
        )

    if bound_progress:
        combined_elts = with_fixed_progress(combined_elts, time_estimate)

    if fix_time_credit:
        combined_elts = with_fixed_time_credit(combined_elts, time_estimate)

    return combined_elts


class StartSwitch(ReactiveGoTo):
    def __init__(self, function, branch_start_elts, end_switch):
        super().__init__(function, targets=branch_start_elts)
        self.branch_start_elts = branch_start_elts
        self.end_switch = end_switch


class EndSwitch(NullElt):
    pass


class StartSwitchBranch(NullElt):
    def __init__(self, name):
        super().__init__()
        self.name = name


class EndSwitchBranch(GoTo):
    def __init__(self, name, final_elt):
        super().__init__(target=final_elt)
        self.name = name


@_accepts_deprecated_labels(
    ignore=("label", "log_chosen_branch"), removed_positional={"log_chosen_branch": 5}
)
def conditional(
    condition: Callable,
    logic_if_true,
    logic_if_false=None,
    fix_time_credit: bool = False,
    bound_progress: bool = True,
    time_estimate: float = None,
):
    """
    Executes a series of elts if and only if a certain condition is satisfied.

    Parameters
    ----------

    condition:
        A function with up to two arguments named ``participant`` and ``experiment``,
        that is executed once the participant reaches the corresponding part of the timeline.
        Its result is converted with ``bool()``, so a truthy value such as a number or a
        non-empty list chooses ``logic_if_true``.

    logic_if_true:
        An elt (or list of elts) to display if ``condition`` returns ``True``.

    logic_if_false:
        An optional elt (or list of elts) to display if ``condition`` returns ``False``.

    fix_time_credit:
        Whether participants should receive the same time credit irrespective of the branch taken.
        Defaults to ``False``; if set to ``True``,
        all participants receive the same credit, corresponding to the branch with the maximum time credit.

    bound_progress:
        Whether the progress estimate should be 'bound' such that, whatever happens, when the participant
        exits the conditional construct, the progress estimate will be the same as if the participant
        had taken the branch with the maximum time credit. Defaults to ``True``.

    time_estimate:
        An optional time estimate to use for the conditional construct. If not provided, the time estimate
        will be estimated by computing time estimates for the two branches and taking the maximum.

    Returns
    -------

    list
        A list of elts that can be embedded in a timeline using :func:`psynet.timeline.join`.
    """
    return switch(
        function=condition,
        branches={
            True: logic_if_true,
            False: NullElt() if logic_if_false is None else logic_if_false,
        },
        fix_time_credit=fix_time_credit,
        bound_progress=bound_progress,
        time_estimate=time_estimate,
    )


def with_fixed_progress(elts: List[Elt], time_credit: float):
    """
    Ensures that, when the provided list of elts has been consumed,
    the participant's progress corresponds exactly to the specified
    time credit, irrespective of whatever happens within those elts.

    Parameters
    ----------

    elts :
        A list of timeline Elts.

    time_credit :
        The progress increment is calculated as if the participant had acquired
        this amount of time credit (in units of seconds).
    """
    end_fix = EndFixProgress(time_credit)
    start_fix = StartFixProgress(time_credit, end_fix)
    return join(
        start_fix,
        elts,
        end_fix,
    )


def with_fixed_time_credit(elts, time_credit):
    """
    Ensures that, when the provided list of elts has been consumed,
    the participant's resulting time credit corresponds exactly to the specified
    value, irrespective of whatever happens within those elts.

    Parameters
    ----------

    elts :
        A list of timeline Elts.

    time_credit :
        The amount of time credit to allocate (in units of seconds).
    """
    end_fix = EndFixTimeCredit(time_credit)
    start_fix = StartFixTimeCredit(time_credit, end_fix)
    return join(start_fix, elts, end_fix)


def _copy_elts(elts: List[Elt]) -> List[Elt]:
    """Return shallow copies of ``elts`` that refer to each other instead of the originals.

    Lets a loop scale its elements' estimates without changing elements that
    are used elsewhere too, or that are resolved again later. An element that
    appears twice gets a copy for each place; references go to the first.
    """
    copies = [copy.copy(elt) for elt in elts]
    first_copy = {}
    for original, elt_copy in zip(elts, copies):
        first_copy.setdefault(id(original), elt_copy)

    def remap(value):
        if isinstance(value, Elt):
            return first_copy.get(id(value), value)
        if isinstance(value, dict) and any(isinstance(v, Elt) for v in value.values()):
            return {key: remap(item) for key, item in value.items()}
        if isinstance(value, list) and any(isinstance(v, Elt) for v in value):
            return [remap(item) for item in value]
        return value

    for elt in copies:
        elt.__dict__.update({name: remap(value) for name, value in vars(elt).items()})
        elt.links = dict(getattr(elt, "links", {}))
    return copies


def multiply_expected_repetitions(logic, factor: float):
    assert isinstance(logic, Elt) or is_list_of(logic, Elt)
    if isinstance(logic, Elt):
        logic.multiply_expected_repetitions(factor)
    else:
        for elt in logic:
            elt.multiply_expected_repetitions(factor)
    return logic


@register_table
class ModuleState(SQLBase, SQLMixin):
    __tablename__ = "module_state"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True, unique=True)
    module_id = Column(String)
    # parent_id = Column(Integer, ForeignKey("module_state.id"))
    # parent = relationship("ModuleState", foreign_keys=[parent_id], post_update=True)
    participant_id = Column(
        Integer,
        ForeignKey("participant.id"),
        # back_populates="_module_states",
    )
    participant = relationship(
        "psynet.participant.Participant",
        foreign_keys=[participant_id],
        backref=backref("_module_states", post_update=True, lazy="selectin"),
        post_update=True,
    )
    # current_trial = Column(
    #     PythonObject
    # )  # Note: this can sometimes be a trial object or alternatively a string

    time_started = Column(DateTime)
    time_finished = Column(DateTime)
    time_early_exited = Column(DateTime)
    started = Column(Boolean, default=False)
    finished = Column(Boolean, default=False)
    early_exited = Column(Boolean, default=False)
    #: Counts the participant's visits to the module, from 1, as when a loop
    #: repeats it.
    run_index = Column(Integer)

    asset_links = relationship(
        "AssetModuleState",
        collection_class=attribute_mapped_collection("local_key"),
        cascade="all, delete-orphan",
    )

    @staticmethod
    def _create_asset_module_state(local_key, asset):
        from psynet.asset import AssetModuleState

        return AssetModuleState(local_key=local_key, asset=asset)

    assets = association_proxy(
        "asset_links",
        "asset",
        creator=lambda k, v: _create_asset_module_state(local_key=k, asset=v),  # noqa
    )

    nodes = relationship("psynet.trial.main.TrialNode")

    def __init__(self, module, participant):
        self.module_id = module.id
        self.participant = participant

    def start(self):
        self.time_started = datetime.now()
        self.started = True

    def finish(self):
        self.time_finished = datetime.now()
        self.finished = True

    def mark_early_exited(self):
        """Mark this module as left unfinished by an early exit."""
        now = datetime.now()
        self.time_finished = now
        self.time_early_exited = now
        self.early_exited = True

    # def get(self, module_id: str):
    #     return self.participant.get_module_state(module_id)


class ModuleAssets:
    def __init__(self, module_id):
        self.module_id = module_id

    def __getitem__(self, item):
        from psynet.asset import Asset

        return Asset.query.filter_by(
            module_id=self.module_id, key_within_module=item
        ).one()


class Module(EltCollection):
    default_id = None
    default_elts = None
    state_class = ModuleState  # type: Type[ModuleState]

    def __init__(
        self,
        id_: str = None,
        *args,
        assets: Union[None, Callable, dict[str, "Asset"], list["Asset"]] = None,
        nodes: Union[None, list["TrialNode"]] = None,
        state_class: Optional[Type["ModuleState"]] = None,
    ):
        elts = join(*args)

        if self.default_id is None and id_ is None:
            raise ValueError("Either one of <default_id> or <id_> must not be None.")
        if self.default_elts is None and elts is None:
            raise ValueError("Either one of <default_elts> or <elts> must not be None.")

        self.id = id_ if id_ is not None else self.default_id
        self.elts = elts if elts is not None else self.default_elts
        self.nodes = nodes if nodes else []

        self._assets = assets  # Stores the literal input from the constructor
        self._staged_assets = (
            None  # Will store the unpacked collection of assets in due course
        )

        self.state_class = state_class if state_class else self.__class__.state_class

        for node in self.nodes:
            if node.module_id is not None and node.module_id != self.id:
                raise RuntimeError(
                    "Nodes cannot belong to multiple modules/trial makers. "
                    "Please make a separate node list for each one."
                )
            node.module_id = self.id

    @property
    def assets(self):
        return ModuleAssets(self.id)

    def prepare_for_deployment(self, experiment):
        self.prepare_nodes_for_deployment(experiment)
        self.prepare_assets_for_deployment(experiment)

    def prepare_nodes_for_deployment(self, experiment):
        self.nodes_register_in_db()
        self.nodes_stage_assets(experiment)

    def prepare_assets_for_deployment(self, experiment):
        self._compile_staged_assets()
        for asset in self._staged_assets:
            experiment.assets.stage(asset)
        db.session.commit()

    def _compile_staged_assets(self):
        # self._assets stores the literal input from the constructor
        # _compile_staged_assets processes self._assets, evaluating callables,
        # providing keys to the assets as appropriate, and storing the result in self._staged_assets.
        from psynet.asset import Asset

        # Evaluate the callable (if applicable)
        if callable(self._assets):
            assets = self._assets()
        else:
            assets = self._assets

        # Unpack the assets into a list of Asset objects
        if assets is None:
            self._staged_assets = []
        elif isinstance(assets, dict):
            self._staged_assets = []
            for _key_within_module, _asset in assets.items():
                _asset.key_within_module = _key_within_module
                self._staged_assets.append(_asset)
        else:
            assert isinstance(assets, list)
            self._staged_assets = assets

        # Add any assets that are defined within the module's timeline logic
        for elt in self.elts:
            if isinstance(elt, Asset):
                self._staged_assets.append(elt)

        # Add the module ID to each asset
        for asset in self._staged_assets:
            asset.module_id = self.id

    def deposit_assets_on_the_fly(self):
        assets_to_deposit = [
            asset for asset in self._staged_assets if not asset.deposited
        ]
        if len(assets_to_deposit) > 0:
            logger.info(
                "Depositing %i assets on-the-fly (i.e. while the participant waits for the "
                "experiment to continue. This is a bad idea if the number of assets is large "
                "and if they need to be uploaded to a remote server. "
                "To avoid this, avoid defining your module/trial maker within a page maker.",
                len(assets_to_deposit),
            )
            for asset in assets_to_deposit:
                # TODO - parallelize this deposit, see code in Experiment class
                asset.deposit()

    def nodes_register_in_db(self):
        for node in self.nodes:
            db.session.add(node)
            assert node.module_id == self.id
            if node.network is None:
                node.add_container()
        db.session.commit()
        for node in self.nodes:
            node.check_on_deploy()
        db.session.commit()

    def nodes_stage_assets(self, experiment):
        for node in self.nodes:
            node.stage_assets(experiment)
        db.session.commit()

    def start(self, participant):
        participant.start_module(self)

    def end(self, participant):
        participant.end_module(self)

    @classmethod
    def started_and_finished_times(cls, participants, module_id):
        logs = cls.state_class.query.filter_by(module_id=module_id, finished=True).all()
        return [
            {"time_started": log.time_started, "time_finished": log.time_finished}
            # "time_early_exited": log.time_early_exited,
            for log in logs
        ]

    @classmethod
    def median_finish_time_in_s(cls, participants, module_id):
        started_and_finished_times = cls.started_and_finished_times(
            participants, module_id
        )

        if not started_and_finished_times:
            return None

        durations_in_s = []
        for start_end_times in started_and_finished_times:
            if not (
                start_end_times["time_started"] and start_end_times["time_finished"]
            ):
                continue
            t1 = start_end_times["time_started"]
            t2 = start_end_times["time_finished"]
            durations_in_s.append((t2 - t1).total_seconds())

        if not durations_in_s:
            return None

        return median(sorted(durations_in_s))

    @classmethod
    def median_finish_time_in_min_and_s(cls, participants, module_id):
        return pretty_format_seconds(
            cls.median_finish_time_in_s(participants, module_id)
        )

    @property
    def early_exited_participants(self):
        from .participant import Participant

        early_exited_participants = (
            db.session.query(Participant)
            .filter(
                self.state_class.module_id == self.id, self.state_class.early_exited
            )
            .all()
        )
        return sorted(
            [p for p in early_exited_participants if self.id in p.early_exited_modules],
            key=lambda p: p.module_states[self.id][0].time_early_exited,
        )

    @property
    def started_participants(self):
        from .participant import Participant

        started_participants = (
            db.session.query(Participant)
            .filter(self.state_class.module_id == self.id, self.state_class.started)
            .all()
        )
        return sorted(
            [p for p in started_participants if self.id in p.started_modules],
            key=lambda p: p.module_states[self.id][0].time_started,
        )

    @property
    def finished_participants(self):
        from .participant import Participant

        finished_participants = (
            db.session.query(Participant)
            .filter(self.state_class.module_id == self.id, self.state_class.finished)
            .all()
        )
        return sorted(
            [p for p in finished_participants if self.id in p.finished_modules],
            key=lambda p: p.module_states[self.id][0].time_finished,
        )

    def resolve(self):
        return join(
            StartModule(self.id, module=self),
            self.elts,
            EndModule(self.id, module=self),
        )

    def visualize(self):
        if self.started_participants:
            time_started_last = (
                self.started_participants[-1].module_states[self.id][0].time_started
            )
        if self.finished_participants:
            time_finished_last = (
                self.finished_participants[-1].module_states[self.id][0].time_finished
            )
            median_finish_time_in_min_and_s = Module.median_finish_time_in_min_and_s(
                self.finished_participants, self.id
            )
        if self.early_exited_participants:
            time_early_exited_last = (
                self.early_exited_participants[-1]
                .module_states[self.id][0]
                .time_early_exited
            )

        div = tags.div()
        with div:
            with tags.h4():
                tags.b(f"Module: {self.id}")
            with tags.ul(cls="details"):
                tags.b("Participants:")
                if self.started_participants:
                    tags.li(
                        f"{len(self.started_participants)} started (last at {format_datetime(time_started_last)})"
                    )
                if self.finished_participants:
                    tags.li(
                        f"{len(self.finished_participants)} finished (last at {format_datetime(time_finished_last)})"
                    )
                if self.early_exited_participants:
                    tags.li(
                        f"{len(self.early_exited_participants)} left early (last at {format_datetime(time_early_exited_last)})"
                    )

                if self.finished_participants:
                    tags.br()
                    tags.li(
                        f"Median time spent to finish: {median_finish_time_in_min_and_s}"
                    )

        return div.render()

    def visualize_tooltip(self):
        if self.finished_participants:
            median_finish_time_in_min_and_s = Module.median_finish_time_in_min_and_s(
                self.finished_participants, self.id
            )

        span = tags.span()
        with span:
            tags.b(self.id)
            tags.br()
            tags.span(
                f"{len(self.started_participants)} started, {len(self.finished_participants)} finished,"
            )
            tags.br()
            tags.span(f"{len(self.early_exited_participants)} left early")
            if self.finished_participants:
                tags.br()
                tags.span(f"{median_finish_time_in_min_and_s} (median)")

        return span.render()

    def get_progress_info(self, participant_counts, **kwargs):
        target_n_participants = (
            self.target_n_participants
            if hasattr(self, "target_n_participants")
            else None
        )
        # TODO a more sophisticated calculation of progress
        progress = (
            participant_counts["finished"] / target_n_participants
            if target_n_participants is not None and target_n_participants > 0
            else 1
        )

        return {
            self.id: {
                "started_n_participants": participant_counts["started"],
                "finished_n_participants": participant_counts["finished"],
                "early_exited_n_participants": participant_counts["early_exited"],
                "target_n_participants": target_n_participants,
                "progress": progress,
            }
        }


class StartModule(NullElt):
    def __init__(self, label, module):
        super().__init__()
        self.label = label
        self.module = module

    def consume(self, experiment, participant):
        self.module.start(participant)

        if self.created_within_page_maker:
            self.module.deposit_assets_on_the_fly()


class EndModule(NullElt):
    def __init__(self, label, module):
        super().__init__()
        self.label = label
        self.module = module

    def consume(self, experiment, participant):
        self.module.end(participant)


class StartAccumulateAnswers(NullElt):
    """Start collecting page answers into the dict ``participant.answer``.

    Nested blocks share the outermost block's dict, so their answers are
    flattened into it.
    """

    def consume(self, experiment, participant):
        if not participant.answer_accumulation_depth:
            participant.answer = {}
            participant.answer_is_fresh = False
        participant.answer_accumulation_depth = (
            participant.answer_accumulation_depth or 0
        ) + 1


class EndAccumulateAnswers(NullElt):
    def consume(self, experiment, participant):
        participant.answer_accumulation_depth -= 1


class DatabaseCheck(NullElt):
    def __init__(self, label, function):
        super().__init__()
        self.label = label
        self.function = function

    def run(self):
        start_time = time.monotonic()
        logger.info("Executing the database check '%s'...", self.label)
        try:
            self.function()
            end_time = time.monotonic()
            time_taken = end_time - start_time
            logger.info(
                "The database check '%s' completed in %s seconds.",
                self.label,
                f"{time_taken:.3f}",
            )
        except Exception:
            logger.info(
                "An exception was thrown in the database check '%s'.",
                self.label,
                exc_info=True,
            )


class PreDeployRoutine(NullElt):
    """
    A timeline component that allows for the definition of tasks to be performed
    before deployment. It is possible to make database changes as part of these
    routines and these will be propagated to the deployed experiment.

    Parameters
    ----------

    label
        A label describing the pre-deployment task.

    function
        The name of a function to be executed.

    args
        The arguments for the function to be executed.
    """

    def __init__(self, label, function, args=None):
        super().__init__()
        if args is None:
            args = {}
        self.label = label
        self.function = function
        self.args = args


class ParticipantFailRoutine(NullElt):
    """
    Runs a function whenever a participant is failed.

    Place it in the timeline; it does not show anything to the participant.

    Parameters
    ----------
    label
        Label identifying the routine in the logs.
    function
        Function to run. It can take ``participant`` and ``experiment`` as arguments.
    """

    def __init__(self, label, function):
        super().__init__()
        self.label = label
        self.function = function


class RecruitmentCriterion(NullElt):
    def __init__(self, label, function):
        super().__init__()
        self.label = label
        self.function = function


@_accepts_deprecated_labels(ignore=("label",))
def for_loop(
    *,
    iterate_over: Union[Sequence, Callable[..., Sequence]],
    logic: Union["TimelineLogic", Callable[..., "TimelineLogic"]],
    time_estimate_per_iteration: Optional[float] = None,
    expected_repetitions=None,
    stop_if: Optional[Callable] = None,
):
    """
    Repeats a unit of timeline logic once for each item in a list.

    Nested for loops each keep their own state, so they need no labels.

    Parameters
    ----------

    iterate_over:
        The items to loop over, or a function with up to two arguments named
        ``participant`` and ``experiment`` that returns them. The function is
        called once, when the participant enters the loop.

    logic:
        The timeline logic for each iteration, or a function that takes the
        current item as its first argument (plus optionally ``participant``
        and ``experiment``) and returns that logic. The function cannot create
        modules or trial makers.

    time_estimate_per_iteration:
        Expected duration of one iteration in seconds. Required if ``logic``
        is a function; otherwise estimated from ``logic``.

    expected_repetitions:
        Expected number of iterations, used for progress and time estimates.
        Inferred from ``iterate_over`` if omitted; required if ``iterate_over``
        is a function that takes arguments.

    stop_if:
        Optional function with up to two arguments named ``participant`` and
        ``experiment``, checked before each iteration. Once it returns ``True``
        the loop ends, after the iteration in progress has finished. For
        example, ``stop_if=left_team`` ends a game's rounds once the
        participant has left their team.

    Returns
    -------

    list
        A list of elts that can be embedded in a timeline using :func:`psynet.timeline.join`.
    """
    if time_estimate_per_iteration is None:
        if callable(logic):
            raise ValueError(
                "If logic is a callable, then time_estimate_per_iteration must be provided"
            )
        else:
            time_estimate_per_iteration = CreditEstimate(logic).get_max("time")

    def estimate_num_repetitions(iterate_over):
        if not callable(iterate_over):
            return len(iterate_over)
        else:
            if len(get_args(iterate_over)) > 0:
                raise ValueError(
                    "If iterate_over takes arguments then expected_repetitions cannot be inferred automatically "
                    "and must be provided explicitly."
                )
            return len(iterate_over())

    def state_key(elt):
        return _elt_key(elt._for_loop_setup, "for_loop")

    def setup(experiment, participant, self):
        nonlocal iterate_over
        if callable(iterate_over):
            lst = call_function_with_context(
                iterate_over,
                experiment=experiment,
                participant=participant,
            )
        else:
            lst = iterate_over
        participant.for_loops[state_key(self)] = {"lst": lst, "index": 0}
        flag_modified(participant, "for_loops")

    def wrapup(experiment, participant, self):
        del participant.for_loops[state_key(self)]
        flag_modified(participant, "for_loops")

    def content(experiment, participant, self):
        if not callable(logic):
            return logic
        state = participant.for_loops[state_key(self)]
        lst = state["lst"]
        index = state["index"]
        input = lst[index]
        return call_function_with_context(
            logic,
            input,
            experiment=experiment,
            participant=participant,
        )

    def should_stay_in_loop(participant, experiment, _elt):
        state = participant.for_loops[state_key(_elt)]
        if state["index"] >= len(state["lst"]):
            return False
        return stop_if is None or not call_function_with_context(
            stop_if, participant=participant, experiment=experiment
        )

    def increment_counter(participant, self):
        state = participant.for_loops[state_key(self)]
        state["index"] += 1
        flag_modified(participant, "for_loops")

    setup_elt = CodeBlock(setup)

    elts = join(
        setup_elt,
        while_loop(
            should_stay_in_loop,
            label="for_loop",
            logic=join(
                PageMaker(content, time_estimate_per_iteration),
                CodeBlock(increment_counter),
            ),
            expected_repetitions=(
                expected_repetitions
                if expected_repetitions
                else estimate_num_repetitions(iterate_over)
            ),
            fix_time_credit=False,
            _ends_in_released_pass=False,
        ),
        CodeBlock(wrapup),
    )
    for elt in elts:
        elt._for_loop_setup = setup_elt
    return elts


@_accepts_deprecated_labels(ignore=("label",))
def sequence(
    *,
    function: Callable,
    logic: list,
):
    """
    Administers a sequence of logical units in an order determined by a function.
    This could be used, for example, to determine the order of a series of questionnaires.
    See ``randomize`` for a special case where the order is randomized.

    Parameters
    ----------

    function:
        A function with up to two arguments named ``participant`` and ``experiment``,
        that is executed once the participant reaches the corresponding part of the timeline,
        returning a list of indices that will be used to determine the order of the sequence.

    logic:
        A list of logical units to be administered in the order determined by ``function``.
        Each element should be a unit of timeline logic, for example a trial maker
        or a sequence of Elts created through the join function.
    """
    assert isinstance(logic, list)

    for elt in logic:
        if isinstance(elt, (StartModule, StartSwitch)):
            raise ValueError(
                f"Saw an unexpected element within `sequence`: f{elt} ."
                "Perhaps you are misusing the function? "
                "`logic` should be a list where each element is a unit of timeline to be inserted into a sequence. "
                "This could be a page, or it could be a module, a trial maker, or something like that. "
                "Note that you do NOT want to pass the output of `join` directly to `sequence`."
            )

    sequence_length = len(logic)

    def initialize_sequence(participant, experiment):
        seq = call_function_with_context(
            function, participant=participant, experiment=experiment
        )
        assert isinstance(seq, list)
        assert len(seq) == sequence_length
        participant.sequences.append(seq)
        flag_modified(participant, "sequences")

    def sequence_is_not_finished(participant):
        return len(participant.sequences[-1]) > 0

    def get_current_position(participant):
        return participant.sequences[-1][0]

    def progress_sequence(participant):
        participant.sequences[-1].pop(0)
        flag_modified(participant, "sequences")

    def tear_down_sequence(participant):
        participant.sequences.pop()
        flag_modified(participant, "sequences")

    return join(
        CodeBlock(initialize_sequence),
        while_loop(
            label="sequence",
            condition=sequence_is_not_finished,
            logic=join(
                switch(
                    function=get_current_position,
                    branches={i: logic[i] for i in range(sequence_length)},
                ),
                CodeBlock(progress_sequence),
            ),
            expected_repetitions=sequence_length,
            fix_time_credit=False,
            _ends_in_released_pass=False,
        ),
        CodeBlock(tear_down_sequence),
    )


@_accepts_deprecated_labels(ignore=("label",))
def randomize(*, logic):
    """
    Randomizes the order of a series of logical units.
    This could be used, for example, to randomize the order of a series of questionnaires.
    Each participant will receive a different random order.

    Parameters
    ----------

    logic:
        A list to be randomized.
        Each element should be a unit of timeline logic, for example a trial maker
        or a sequence of Elts created through the join function.
    """
    n = len(logic)
    return sequence(
        function=lambda participant: random.sample(range(n), k=n),
        logic=logic,
    )


class RegisterTrialMaker(NullElt):
    def __init__(self, trial_maker):
        super().__init__()
        self.trial_maker_id = trial_maker.id
        self.trial_maker = trial_maker


TimelineLogic = Union[Elt, List[Elt], EltCollection]
