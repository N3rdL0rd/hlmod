"""One native dispatcher per function, composed from removable Python hooks."""

import logging
import os
from dataclasses import dataclass
from collections.abc import Sequence
from importlib import import_module
from inspect import Parameter, Signature, signature
from typing import Any, Callable, Generic, ParamSpec, TypeVar

from ._lifecycle import Mod, Registration, _activate, current_mod

P = ParamSpec("P")
R = TypeVar("R")
_log = logging.getLogger("modcore.hooks")


class HookContext(Generic[P, R]):
    def __init__(self, findex: int, native: Any, snapshot: tuple, index: int,
                 target_signature: Signature | None):
        self.findex = findex
        self._native = native
        self._snapshot = snapshot
        self._index = index
        self._target_signature = target_signature
        # What `safe` hooks need to know to recover from a failing callback.
        self._continued = False
        self._continued_failed = False
        self._continued_result: Any = None

    def call_next(self, /, *args: P.args, **kwargs: P.kwargs) -> R:
        if kwargs:
            args = self._positional_args(args, kwargs)
        return self._continue(lambda: _invoke(self.findex, self._native, self._snapshot, self._index, args))

    def call_original(self, /, *args: P.args, **kwargs: P.kwargs) -> R:
        if kwargs:
            args = self._positional_args(args, kwargs)
        return self._continue(lambda: self._native.call_original(*args))

    def _continue(self, run: Callable[[], Any]) -> Any:
        self._continued = True
        try:
            result = run()
        except BaseException:
            self._continued_failed = True
            raise
        self._continued_result = result
        return result

    def _positional_args(self, args: tuple, kwargs: dict) -> tuple:
        if self._target_signature is None:
            raise TypeError("Keyword hook arguments require a generated callable target; "
                            "name/index targets accept positional arguments only")
        bound = self._target_signature.bind(*args, **kwargs)
        bound.apply_defaults()
        return bound.args


def _invoke(findex: int, native: Any, snapshot: tuple, index: int, args: tuple):
    if index == len(snapshot):
        return native.call_original(*args)
    _, callback, registration, target_signature = snapshot[index]
    context = HookContext(findex, native, snapshot, index + 1, target_signature)
    with _activate(registration.owner):
        try:
            return callback(context, *args)
        except Exception as error:
            owner = registration.owner.id if registration.owner is not None else "<unowned>"
            # An exception that came out of the rest of the chain (the game,
            # or another mod) is not this callback's to swallow.
            if registration.safe and not context._continued_failed:
                _log.error("Hook on findex %d from mod %r failed and was skipped", findex, owner,
                           exc_info=error)
                if context._continued:
                    return context._continued_result
                return context.call_next(*args)
            error.add_note(f"Hook findex {findex}, mod {owner!r}")
            raise
        except BaseException as error:
            owner = registration.owner.id if registration.owner is not None else "<unowned>"
            error.add_note(f"Hook findex {findex}, mod {owner!r}")
            # The native bridge propagates this failure; never retry the original
            # here, since this callback may already have invoked it via next.
            raise


class _HookChain:
    def __init__(self, findex: int, native: Any):
        self.findex = findex
        self.native = native
        self.entries: tuple = ()
        # Keep a stable bound-method identity for conditional native unregister.
        self.dispatcher = self.dispatch

    def dispatch(self, native_context: Any, *args):
        return _invoke(self.findex, native_context, self.entries, 0, args)


_chains: dict[int, _HookChain] = {}


def _targets(target, native) -> tuple[int, ...]:
    if isinstance(target, str):
        indices = (native.findex_for_name(target),)
    elif isinstance(target, int):
        indices = (target,)
    elif callable(target):
        if getattr(target, "__self__", None) is not None:
            raise TypeError("Bound method hook targets are not supported; use Class.method "
                            "so the native receiver remains an explicit argument")
        index = getattr(target, "__hl_findex__", None)
        if not isinstance(index, int):
            raise TypeError("Callable hook targets require integer __hl_findex__ metadata")
        indices = (index,)
    elif isinstance(target, Sequence):
        indices = tuple(target)
    else:
        raise TypeError("Hook target must be a name, findex, sequence of findexes, or generated method")
    if not indices or any(not isinstance(index, int) or index < 0 for index in indices):
        raise ValueError("Hook target must contain nonnegative integer function indices")
    return tuple(dict.fromkeys(indices))


class UnhookableTarget(TypeError):
    """The function cannot be hooked from Python as written."""


@dataclass(frozen=True, slots=True)
class SkippedHook:
    """An `optional=True` hook that was not installed."""

    mod_id: str | None  # None: registered outside any mod
    target: str
    reason: str  # "function not found", "unhookable ref parameter" or "error: <message>"
    detail: str
    optional: bool = True


_skipped: list[SkippedHook] = []


def skipped_hooks() -> tuple[SkippedHook, ...]:
    """Optional hooks currently skipped (records vanish when their owning mod unloads)."""
    return tuple(_skipped)


def _skip_reason(error: BaseException) -> str:
    if isinstance(error, UnhookableTarget):
        return "unhookable ref parameter"
    if isinstance(error, (NameError, LookupError)):
        return "function not found"
    return f"error: {error}"


def format_skipped_report(records: Sequence[SkippedHook]) -> str:
    """One banner listing skipped hooks grouped by mod; empty string for no records."""
    if not records:
        return ""
    groups: dict[str, list[SkippedHook]] = {}
    for record in records:
        groups.setdefault(record.mod_id or "<unowned>", []).append(record)
    lines = [f"{len(records)} optional hook(s) skipped (the game does not match what these mods expect):"]
    for mod_id, items in groups.items():
        lines.append(f"  {mod_id}:")
        lines.extend(f"    {item.target} - {item.reason}" for item in items)
    return "\n".join(lines)


def _check_hookable(native: Any, findex: int, allow_refs: bool) -> None:
    """Refuse targets with by-reference parameters unless the hook opts in.

    A by-reference parameter (`hl.Ref<T>`, which the compiler also uses for
    some optional primitives) is a pointer into the *caller's stack frame* in
    almost every real call, and such a pointer cannot be handed to Python: the
    dispatcher raises `Stack-backed HL references cannot escape into Python`
    from inside the game, where no hook can catch it. Only calls that pass a
    heap-allocated reference work. Failing here, at registration, with the
    culprit named, is the difference between a clear error at startup and a
    crash mid-game; `allow_refs=True` is the author asserting every caller
    passes heap references."""
    if allow_refs:
        return
    try:
        signature = native.inspect_native(native.function_type_index(findex))
        arguments = signature["arguments"]
    except Exception:
        return  # not a bytecode function (a native detour) or no type info: nothing to check
    for position, argument in enumerate(arguments):
        if argument.get("kind") == "ref":
            raise UnhookableTarget(
                f"Cannot hook findex {findex}: parameter {position} is a by-reference value "
                f"({argument.get('name')}), which callers normally pass as a stack pointer Python "
                f"cannot receive. Hook a caller or a nearby function with plain parameters, or pass "
                f"allow_refs=True if every caller supplies a heap reference.")


def _strict_hooks() -> bool:
    return os.environ.get("HLMOD_STRICT_HOOKS", "") not in ("", "0")


def register_hook(target, callback: Callable, *, priority: int = 0,
                  owner: Mod | None = None, optional: bool = False, safe: bool | None = None,
                  allow_refs: bool = False) -> Registration:
    """Install `callback` on a function's hook chain.

    `optional=True`: a target the loaded game does not have (or that Python
    cannot hook, see `UnhookableTarget`) is logged and skipped (the returned `Registration` is inert) instead of raising -
    for hooks on version-sensitive game functions, where a missing target
    should disable one feature, not abort startup.

    `safe` (default True unless the environment variable `HLMOD_STRICT_HOOKS`
    is set to a non-empty, non-"0" value, which flips the default to False for
    development): if the callback raises, the error is logged with the mod's
    id and the call carries on as if the hook had not interfered - the rest
    of the chain and the original run if the callback had not called
    `call_next` yet, or the result it already got if it had. Exceptions
    thrown by the rest of the chain always propagate.

    `allow_refs=True`: permit a target with `hl.Ref` parameters (refused by
    default, see `UnhookableTarget`). Use it for hooks that
    observe or decorate, so a bug in a mod cannot take the game down with it;
    leave it off when a failed hook must stop the call.
    """
    if safe is None:
        safe = not _strict_hooks()
    if not callable(callback):
        raise TypeError("Hook callback must be callable")
    if not isinstance(priority, int):
        raise TypeError("Hook priority must be an integer")
    # Events/lifecycle work outside the embedded native runtime.
    native = import_module("hlmod")
    try:
        indices = _targets(target, native)
        for findex in indices:
            _check_hookable(native, findex, allow_refs)
    except (NameError, LookupError, UnhookableTarget) as error:
        if not optional or not (isinstance(target, str) or isinstance(error, UnhookableTarget)):
            raise
        mod = owner if owner is not None else current_mod()
        record = SkippedHook(mod.id if mod is not None else None, str(target), _skip_reason(error),
                             str(error))
        _log.warning("Optional hook target %r unusable in this game (mod %s); skipped: %s", target,
                     record.mod_id or "<unowned>", error)
        _skipped.append(record)

        def forget() -> None:
            _skipped.remove(record)  # identity-equal records are interchangeable; any one will do

        return Registration(forget, owner=owner)
    target_signature = signature(target) if callable(target) else None
    if target_signature is not None and any(
        parameter.kind in (Parameter.KEYWORD_ONLY, Parameter.VAR_KEYWORD)
        for parameter in target_signature.parameters.values()
    ):
        raise TypeError("Native hook targets cannot have keyword-only parameters or **kwargs")
    installed: list[_HookChain] = []

    def remove() -> None:
        errors: list[BaseException] = []
        for chain in reversed(installed):
            chain.entries = tuple(item for item in chain.entries if item[2] is not registration)
            if not chain.entries:
                try:
                    chain.native.unregister_hook(chain.findex, chain.dispatcher)
                except BaseException as error:
                    errors.append(error)
                finally:
                    _chains.pop(chain.findex, None)
        installed.clear()
        if errors:
            raise BaseExceptionGroup("Errors removing native hook dispatchers", errors)

    registration = Registration(remove, owner=owner)
    registration.safe = safe
    try:
        for findex in indices:
            chain = _chains.get(findex)
            if chain is None:
                chain = _HookChain(findex, native)
                native.register_hook(findex, chain.dispatcher)
                _chains[findex] = chain
            installed.append(chain)
            entries = chain.entries
            index = next((i for i, item in enumerate(entries) if item[0] < priority), len(entries))
            entry = (priority, callback, registration, target_signature)
            chain.entries = entries[:index] + (entry,) + entries[index:]
    except BaseException as error:
        try:
            registration.close()
        except BaseException as cleanup_error:
            error.add_note(f"Hook registration rollback failed: {cleanup_error}")
        raise
    return registration


def hook(target, *, priority: int = 0, owner: Mod | None = None, optional: bool = False,
         safe: bool | None = None, allow_refs: bool = False):
    def decorator(callback: Callable) -> Callable:
        register_hook(target, callback, priority=priority, owner=owner, optional=optional, safe=safe,
                      allow_refs=allow_refs)
        return callback
    return decorator
