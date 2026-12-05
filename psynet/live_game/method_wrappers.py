"""The wrappers LiveGame puts around a game's methods: the state's
conversion to JSON, the ready step and the game's duration."""

import contextvars
import functools
import math

from dallinger.realtime import Reject
from pydantic_core import to_jsonable_python

from .messages import LiveMessage
from .psynet_entry import (
    _SESSION_BOOKKEEPING,
    _UNCHANGED,
    FINISHED,
    PLAYERS_LEFT,
    TIMEOUT,
    TOO_FEW_READY,
    TOO_LATE,
    PlayerReady,
    _player,
    _psynet_entry,
    _too_few_players_at,
)
from .record import _game_time

# The game methods that can change the state, which is converted after each.
_STATE_METHODS = ("apply", "tick", "on_join", "on_leave", "on_add", "on_start")
# Outermost game callbacks triggered directly by participant WebSocket activity.
_PARTICIPANT_ACTIVITY_METHODS = frozenset({"apply", "on_join", "on_leave"})

# The parts of PsyNet's entry in the state that views leave out.
_NOT_IN_VIEWS = (
    "participant_ids",
    "last_tick",
    "last_event",
    "join_tick_at",
    "group_id",
    "stop_top_ups_at_end",
)

# The game methods that get neither a participant id nor a session time.
_GAME_CODE_METHODS = ("answer", "performance_reward")


# Set while the game's own code runs. A call it makes to another of the
# game's methods, directly or through super(), already has the player's
# number and the game's time, so it passes them through unconverted, and a
# state method converts the state once, after the outermost call.
# Converting rebuilds every dict and list in the state, which would cut off
# references the outer call still holds.
_in_game_code = contextvars.ContextVar("_in_game_code", default=False)


def _as_game_code(call, *args, **kwargs):
    """Return ``call(*args, **kwargs)``, run with ``_in_game_code`` set."""
    if _in_game_code.get():
        return call(*args, **kwargs)

    # In a copy of the context, so nothing has to unset the flag, even when
    # Dallinger's time limit interrupts the call.
    def run():
        _in_game_code.set(True)
        return call(*args, **kwargs)

    return contextvars.copy_context().run(run)


def _runs_game_code(method):
    """Wrap a method that neither gets a participant id nor a session time,
    so that calls it makes to the game's other methods aren't converted."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        return _as_game_code(method, self, *args, **kwargs)

    wrapper._psynet_wrapper = True
    return wrapper


def _outermost(bookkeeping):
    """Return a wrapper for a game method whose outermost call, from
    Dallinger, runs ``bookkeeping(self, game_code, *args, **kwargs)``, where
    ``game_code`` calls the game's method as game code. A call from the game's
    own code passes straight through."""

    def wrap(method):
        @functools.wraps(method)
        def wrapper(self, *args, **kwargs):
            if _in_game_code.get():
                return method(self, *args, **kwargs)
            game_code = functools.partial(_as_game_code, method, self)
            return bookkeeping(self, game_code, *args, **kwargs)

        wrapper._psynet_wrapper = True
        return wrapper

    return wrap


def _converts_outermost_call(method, name, convert):
    """Wrap the state method ``name`` so that ``convert(self, result, args, kwargs)``
    runs after the outermost call only, and each call to the game's ``name``,
    as opposed to a ``super()`` call, goes through its entry in
    ``_SESSION_BOOKKEEPING``, if it has one."""
    session_part = _SESSION_BOOKKEEPING.get(name)

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        outermost = not _in_game_code.get()
        if outermost and name in _PARTICIPANT_ACTIVITY_METHODS:
            from ..experiment import _record_participant_activity

            _record_participant_activity()
        if session_part is not None and getattr(type(self), name) is wrapper:
            call = functools.partial(session_part, self, method, outermost)
        else:
            call = functools.partial(method, self)
        result = _as_game_code(call, *args, **kwargs)
        if result is _UNCHANGED:
            return None
        if not outermost:
            return result
        if name in _STATE_METHODS:
            self._close_unless_accepting(args[0] if args else kwargs["state"])
        if not self.convert_state_to_json:
            return result
        return convert(self, result, args, kwargs)

    wrapper._psynet_wrapper = True
    return wrapper


def _stores_json(method, name=None):
    name = name or method.__name__

    def convert_in_place(self, result, args, kwargs):
        state = args[0] if args else kwargs["state"]
        converted = _to_json(state, f"{type(self).__name__}.{name}")
        # Changed in place, since Dallinger keeps the state object.
        state.clear()
        state.update(converted)

    return _converts_outermost_call(method, name, convert_in_place)


def _returns_json(method, name):
    def convert_returned(self, state, args, kwargs):
        return _to_json(state, f"{type(self).__name__}.{name}")

    return _converts_outermost_call(method, name, convert_returned)


@_outermost
def _waits_for_start(self, game_code, state):
    entry = _psynet_entry(state)
    last_tick = entry["last_tick"]
    if entry["started_at"] is None:
        join_tick_at = entry["join_tick_at"]
        if join_tick_at is None:
            return self.ready_timeout
        if last_tick is not None:
            join_tick_at = max(join_tick_at, math.nextafter(last_tick, math.inf))
        return min(join_tick_at, self.ready_timeout)
    deadline = game_code(state)
    if deadline is not None:
        # On the game's clock, as the game's other methods see it.
        deadline += entry["started_at"]
    too_few_at = _too_few_players_at(self, state)
    # Dallinger ignores a deadline at or before its last tick, which
    # would hide the later ones.
    if last_tick is not None:
        if deadline is not None and deadline <= last_tick:
            deadline = None
        if too_few_at is not None:
            # Too few players are left already, so the next tick ends
            # the game.
            too_few_at = max(too_few_at, math.nextafter(last_tick, math.inf))
    deadlines = [deadline, too_few_at]
    if not entry["time_up"]:
        deadlines.append(entry["ends_at"])
    return min((d for d in deadlines if d is not None), default=None)


@_outermost
def _player_done(self, game_code, state, player_id):
    entry = _psynet_entry(state)
    player = _player(entry, player_id)
    if player in entry["too_late"]:
        return True
    if entry["started_at"] is None:
        return False
    return game_code(state, player)


@_outermost
def _player_done_reason(self, game_code, state, player_id):
    entry = _psynet_entry(state)
    player = _player(entry, player_id)
    if player in entry["too_late"]:
        return TOO_LATE
    reason = game_code(state, player)
    if reason == TOO_LATE:
        raise ValueError(
            f"{type(self).__name__}.done_reason returned {TOO_LATE!r}, which is "
            "PsyNet's reason for a player who joined too late. Give another "
            "reason."
        )
    return reason


@_outermost
def _skips_too_late_outcome(self, game_code, state, reason):
    """Return the game's outcome, except as Dallinger ends the game of a
    player who came too late, which the game never sees."""
    if reason == TOO_LATE:
        return None
    return game_code(state, reason)


def _psynet_end_reason(self, state):
    """Return why PsyNet ends the game, once too few players were ready, its
    time is up or too few players are left, or None."""
    entry = _psynet_entry(state)
    if entry["too_few_ready"]:
        return TOO_FEW_READY
    if entry["time_up"]:
        return FINISHED if self.duration is not None else TIMEOUT
    if entry["players_left"]:
        return PLAYERS_LEFT
    return None


def _ends_when_time_is_up(method):
    @functools.wraps(method)
    def is_over(self, state):
        if _psynet_end_reason(self, state) is not None:
            return True
        return _as_game_code(method, self, state)

    is_over._psynet_wrapper = True
    return is_over


def _gives_psynet_end_reason(method):
    """Wrap ``end_reason`` so that PsyNet's reason for the end, if it has
    one, comes before the game's."""

    @functools.wraps(method)
    def end_reason(self, state):
        reason = _psynet_end_reason(self, state)
        if reason is not None:
            return reason
        return _as_game_code(method, self, state)

    end_reason._psynet_wrapper = True
    return end_reason


@_outermost
def _shows_psynet_entry(self, game_code, state, player_id):
    entry = _psynet_entry(state)
    player = _player(entry, player_id)
    # The game never sees a player who came too late.
    shown = {} if player in entry["too_late"] else game_code(state, player)
    if not isinstance(shown, dict):
        raise TypeError(
            f"{type(self).__name__}.view must return a dict, not "
            f"{type(shown).__name__}."
        )
    # A view can be the state itself.
    if shown.get("psynet", entry) != entry:
        raise ValueError(
            f"{type(self).__name__}.view returned a 'psynet' entry, "
            "which is PsyNet's. Give it another name."
        )
    # Pages get player numbers only, so no player learns another's
    # participant id, and with it who they've played before. last_tick
    # and last_event would change the view at every tick.
    public = {key: value for key, value in entry.items() if key not in _NOT_IN_VIEWS}
    return {**shown, "psynet": {**public, "you": player}}


@_outermost
def _sends_message(self, game_code, view, player_id, now):
    entry = _psynet_entry(view, "view")
    # The view is the bot's own, so it says which player the bot is.
    player = entry["you"]
    if player not in entry["ready"]:
        return {"type": PlayerReady.type, "message": {}}
    if entry["started_at"] is None:
        return None
    message = game_code(view, player, _game_time(entry["started_at"], now))
    if not isinstance(message, LiveMessage):
        return message
    sent = {
        "type": message.type,
        "message": message.model_dump(mode="json", by_alias=True),
    }
    # No page sees a bot's rejections, so a message the game can't read
    # fails the game here.
    try:
        read = self.parse_message(sent)
    except Reject as rejection:
        problem = rejection.reason
    else:
        if read == message:
            return sent
        problem = f"It reads back as {read!r}."
    raise TypeError(
        f"{type(self).__name__}.bot returned {message!r}, which the game "
        f"can't read as it is. {problem} A bot can also return what a page "
        "sends, as a dict."
    )


def _to_json(state, what):
    key = _non_string_key(state)
    if key is not None:
        raise ValueError(
            f"After {what}, the state has a dict with the key {key!r}, of type "
            f"{type(key).__name__}. The state is saved as JSON, whose keys are "
            f"strings, so after a save the key would read back as {str(key)!r} "
            "and looking it up would fail. Use string keys, or keep what each "
            "player has in a list, in player order."
        )
    try:
        return to_jsonable_python(state)
    except (ValueError, TypeError) as error:
        raise ValueError(
            f"After {what}, the state holds a value PsyNet can't convert to "
            f"JSON. {error}."
        ) from None


def _non_string_key(value, seen=None):
    """Return the first dict key in ``value`` that isn't a string, or None."""
    if isinstance(value, (dict, list, tuple)):
        seen = set() if seen is None else seen
        # A value that contains itself is left for the conversion to report.
        if id(value) in seen:
            return None
        seen.add(id(value))
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                return key
            found = _non_string_key(item, seen)
            if found is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for item in value:
            found = _non_string_key(item, seen)
            if found is not None:
                return found
    return None


@_outermost
def _saves_ready_messages(self, game_code, state, player_id, message, rejection):
    """Save PsyNet's own messages, such as PlayerReady, whatever the game's
    save_message says, since the record needs them to show when each player
    became ready."""
    if isinstance(message, dict) and message.get("type") == PlayerReady.type:
        return True
    return game_code(
        state, _player(_psynet_entry(state), player_id), message, rejection
    )
