"""Keep old names working after a rename.

PsyNet 15 renamed the classes, arguments and hooks that said "network" where
they meant a chain. Experiments and packages written for earlier versions use
the old names in four ways, each with a helper here:

- import a class: :func:`renamed_classes`;
- pass an argument: :func:`renamed_arguments`;
- read or set an attribute of an instance: :class:`RenamedAttribute`;
- override a method, property or class attribute, or call the inherited one
  with ``super()``: :func:`bridge_renamed_members`.

PsyNet itself uses only the new names. To drop the old ones, delete the calls
to these helpers.

:class:`AttributeAlias` is different: it gives a mapped attribute a second
name that is here to stay, and doesn't warn.
"""

import functools
import inspect
import sys

from .utils import warn_from_caller


def _warn(old, new):
    warn_from_caller(
        f"{old} has been renamed to {new}. The old name works until PsyNet 16.",
        FutureWarning,
    )


def renamed_classes(module, renames):
    """Return a module ``__getattr__`` that finds classes by their old names."""

    def __getattr__(name):
        if name not in renames:
            raise AttributeError(f"module {module!r} has no attribute {name!r}")
        _warn(name, renames[name])
        return getattr(sys.modules[module], renames[name])

    return __getattr__


def renamed_arguments(**renames):
    """Decorate a function to accept keyword arguments by their old names."""

    def decorator(function):
        @functools.wraps(function)
        def wrapper(*args, **kwargs):
            for old, new in renames.items():
                if old in kwargs:
                    if new in kwargs:
                        raise TypeError(f"Pass only {new}, not both {old} and {new}.")
                    _warn(old, new)
                    kwargs[new] = kwargs.pop(old)
            return function(*args, **kwargs)

        # inspect.getfullargspec, which the create-and-rate trial makers use to
        # share out their arguments, doesn't look through functools.wraps.
        wrapper.__signature__ = inspect.signature(function)
        return wrapper

    return decorator


class RenamedAttribute:
    """An instance attribute's old name, which warns when used."""

    def __init__(self, new):
        self.new = new

    def __set_name__(self, owner, name):
        self.old = name

    def __get__(self, instance, owner):
        if instance is None:
            return self
        _warn(self.old, self.new)
        return getattr(instance, self.new)

    def __set__(self, instance, value):
        _warn(self.old, self.new)
        setattr(instance, self.new, value)


class AttributeAlias:
    """Another name for a mapped attribute, on instances and in queries.

    SQLAlchemy's ``synonym`` would refuse an experiment's class that defines a
    column with the alias's name; this gives way to it. A property would work
    on instances only, and make ``filter_by`` silently match nothing.
    """

    def __init__(self, target):
        self.target = target

    def __get__(self, instance, owner):
        return getattr(owner if instance is None else instance, self.target)

    def __set__(self, instance, value):
        setattr(instance, self.target, value)


def bridge_renamed_members(cls, renames):
    """Make ``cls`` have the same members under their old and new names.

    Call this on the class that introduces the members and, from its
    ``__init_subclass__``, on every subclass. Each class that defines a member
    under one name then has it under the other too, so an override is found
    by either name, and ``super()`` reaches the next override whichever name
    that one used. A class that defines both, to work with several PsyNet
    versions, is left alone.
    """
    for old, new in renames.items():
        old_owner = next((c for c in cls.__mro__ if old in c.__dict__), None)
        new_owner = next((c for c in cls.__mro__ if new in c.__dict__), None)
        if old_owner is new_owner:
            continue
        mro = cls.__mro__
        if new_owner is None or (
            old_owner is not None and mro.index(old_owner) < mro.index(new_owner)
        ):
            _warn(f"{old_owner.__name__}.{old}", new)
            setattr(cls, new, old_owner.__dict__[old])
            if old_owner is not cls:
                setattr(cls, old, old_owner.__dict__[old])
        else:
            member = new_owner.__dict__[new]
            setattr(
                cls, old, _warning_member(member, f"{new_owner.__name__}.{old}", new)
            )
            if new_owner is not cls:
                setattr(cls, new, member)


def _warning_member(member, old, new):
    """Return ``member`` for use under its old name, warning when it is called or read."""
    if isinstance(member, property):
        return property(_warning_member(member.fget, old, new), member.fset)
    if not callable(member):
        return member

    @functools.wraps(member)
    def wrapper(*args, **kwargs):
        _warn(old, new)
        return member(*args, **kwargs)

    return wrapper
