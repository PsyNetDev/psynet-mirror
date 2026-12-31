"""Keep old names working after a rename.

PsyNet 15 renamed the classes, arguments and hooks that said "network" where
they meant a chain. Experiments and packages written for earlier versions use
the old names in these ways, each with a helper here:

- import a class: :func:`renamed_classes`;
- pass an argument: :func:`renamed_arguments`, or define a constructor that
  takes one: :func:`bridge_renamed_constructor_arguments`;
- read a dictionary that a method returns, or return one: :class:`RenamedKeys`;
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
    """Return a module ``__getattr__`` that finds classes and functions by their old names."""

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


#: New to old names of the arguments of the methods that experiments override.
_OLD_ARGUMENT_NAMES = {
    "chain": "network",
    "chain_id": "network_id",
    "chain_ids": "network_ids",
    "chain_cls": "network_cls",
}


def bridge_renamed_constructor_arguments(cls):
    """Let constructors that name an argument the old way receive the new name.

    PsyNet creates objects of an experiment's classes, and passes arguments by
    their new names. Call this from ``__init_subclass__``: each class in the
    hierarchy whose ``__init__`` has a parameter with an old name, mixins
    included, then accepts the new one too.
    """
    for klass in cls.__mro__:
        init = klass.__dict__.get("__init__")
        if inspect.isfunction(init) and not klass.__module__.startswith("dallinger."):
            bridged = _accept_new_arguments(init)
            if bridged is not init:
                _warn(f"The network argument of {klass.__name__}", "chain")
                klass.__init__ = bridged


def _accept_new_arguments(member):
    """Let a function that has parameters with old names receive the new ones."""
    if isinstance(member, (classmethod, staticmethod)):
        return type(member)(_accept_new_arguments(member.__func__))
    if not inspect.isfunction(member) or hasattr(member, "_accepts_new_arguments"):
        return member
    parameters = inspect.signature(member).parameters
    old_names = {
        new: old
        for new, old in _OLD_ARGUMENT_NAMES.items()
        if old in parameters and new not in parameters
    }
    if not old_names:
        return member

    @functools.wraps(member)
    def wrapper(*args, **kwargs):
        return member(*args, **{old_names.get(k, k): v for k, v in kwargs.items()})

    wrapper._accepts_new_arguments = True
    return wrapper


class RenamedAttribute:
    """An attribute's old name, which warns when used on an instance or in a query."""

    def __init__(self, new):
        self.new = new

    def __set_name__(self, owner, name):
        self.old = name

    def __get__(self, instance, owner):
        if instance is None and not hasattr(owner, self.new):
            return self
        _warn(self.old, self.new)
        return getattr(owner if instance is None else instance, self.new)

    def __set__(self, instance, value):
        _warn(self.old, self.new)
        setattr(instance, self.new, value)


class RenamedKeys(dict):
    """A dictionary with ``chain``, or ``network`` as before, that finds it by either name."""

    def __missing__(self, key):
        other = {"network": "chain", "chain": "network"}.get(key)
        if other not in self:
            raise KeyError(key)
        _warn("The key network", "chain")
        return self[other]

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


class AttributeAlias:
    """Another name for a mapped attribute, on instances and in queries.

    SQLAlchemy's ``synonym`` would refuse an experiment's class that defines a
    column with the alias's name; this gives way to it. A property would work
    on instances only, and make ``filter_by`` silently match nothing. A selected
    column keeps the target's name in the results, unless it is labelled.
    """

    def __init__(self, target):
        self.target = target

    def __get__(self, instance, owner):
        return getattr(owner if instance is None else instance, self.target)

    def __set__(self, instance, value):
        setattr(instance, self.target, value)


class _RenamedMember:
    """A class member's old name, which warns when used.

    It looks up the member that its own class has under the new name, so
    ``super()`` works as it would for the member itself.
    """

    def __init__(self, owner, old, new):
        self.owner = owner
        self.old = old
        self.new = new

    def _warn(self):
        _warn(f"{self.owner.__name__}.{self.old}", self.new)

    def __get__(self, instance, owner):
        self._warn()
        member = self.owner.__dict__[self.new]
        if instance is not None and not isinstance(member, property):
            if self.new in vars(instance):
                return vars(instance)[self.new]
        if hasattr(type(member), "__get__"):
            return member.__get__(instance, owner)
        return member

    def __set__(self, instance, value):
        self._warn()
        setattr(instance, self.new, value)


def bridge_renamed_members(cls, renames):
    """Make ``cls`` have the same members under their old and new names.

    Call this on the class that introduces the members and, from its
    ``__init_subclass__``, on every subclass. Each class in the hierarchy that
    defines a member under one name, mixins included, then has it under the
    other too, so an override is found by either name, and ``super()`` reaches
    the next override whichever name that one used. A class that defines both,
    to work with several PsyNet versions, is left alone.
    """
    for klass in reversed(cls.__mro__):
        for old, new in renames.items():
            has_old, has_new = old in klass.__dict__, new in klass.__dict__
            if has_old == has_new or isinstance(
                klass.__dict__.get(old), RenamedAttribute
            ):
                continue
            if has_old:
                _warn(f"{klass.__name__}.{old}", new)
                setattr(klass, new, _accept_new_arguments(klass.__dict__[old]))
            setattr(klass, old, _RenamedMember(klass, old, new))
