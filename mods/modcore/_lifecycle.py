"""Owned registrations and dependency-ordered Python mod lifecycle."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
from importlib import import_module, invalidate_caches
import sys
from types import ModuleType
from typing import Callable, Iterator

from ._uncaught import refresh_context


class ModError(RuntimeError):
    def __init__(self, mod_id: str, operation: str, message: str):
        self.mod_id = mod_id
        self.operation = operation
        super().__init__(f"Mod {mod_id!r} {operation}: {message}")


class Mod:
    def __init__(
        self,
        mod_id: str,
        module_name: str,
        dependencies: tuple[str, ...] = (),
        version: str | None = None,
        requirements: tuple[str, ...] = (),
        resolved: dict[str, str | None] | None = None,
    ):
        self.id = mod_id
        self.module_name = module_name
        self.dependencies = dependencies  # ids this mod loads after (optional ones only when present)
        self.version = version  # MOD_INFO["version"], if any
        self.requirements = requirements  # the raw MOD_INFO["dependencies"] entries
        self.resolved = dict(resolved or {})  # dependency id -> the version it resolved to (None: unversioned)
        self.module: ModuleType | None = None
        self.state = "loading"
        self._registrations: list[Registration] = []


@dataclass(frozen=True, slots=True)
class SkippedMod:
    """A mod that was found but not loaded because its requirements are unmet."""

    id: str | None  # None: the manifest could not be read
    module_name: str
    version: str | None
    reasons: tuple[str, ...]
    requires_skipped: tuple[str, ...] = ()  # skipped mods this one needed


_current: ContextVar[Mod | None] = ContextVar("modcore_owner", default=None)
_mods: dict[str, Mod] = {}
_skipped_mods: list[SkippedMod] = []
_finished = False
_shutting_down = False
_shutdown_complete = False


def current_mod() -> Mod | None:
    return _current.get()


@contextmanager
def _activate(owner: Mod | None) -> Iterator[None]:
    token = _current.set(owner)
    try:
        yield
    finally:
        _current.reset(token)


class Registration:
    """An idempotently removable resource, retained by its owning mod."""

    safe = False  # set by `register_hook(safe=True)`; see `_hooks._invoke`

    def __init__(self, close: Callable[[], None], *, owner: Mod | None = None):
        self.owner = current_mod() if owner is None else owner
        self._close: Callable[[], None] | None = close
        if self.owner is not None:
            if self.owner.state not in ("loading", "loaded"):
                raise ModError(self.owner.id, "register", "owner is not active")
            self.owner._registrations.append(self)

    @property
    def closed(self) -> bool:
        return self._close is None

    def close(self) -> None:
        close = self._close
        if close is None:
            return
        self._close = None
        if self.owner is not None:
            self.owner._registrations.remove(self)
        with _activate(self.owner):
            close()

    def __enter__(self) -> "Registration":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


def _cleanup(mod: Mod) -> list[BaseException]:
    errors: list[BaseException] = []
    while mod._registrations:
        registration = mod._registrations[-1]
        try:
            registration.close()
        except BaseException as error:
            error.add_note(f"While removing a registration owned by mod {mod.id!r}")
            errors.append(error)
    return errors


def _remove_namespace(module_name: str) -> None:
    # Never clear other libraries or modules merely imported by this mod.
    # The framework owns these singletons for the entire interpreter lifetime.
    if module_name == __package__:
        return
    for name in tuple(sys.modules):
        if name == module_name or name.startswith(module_name + "."):
            module = sys.modules.pop(name)
            parent_name, _, child_name = name.rpartition(".")
            parent = sys.modules.get(parent_name)
            if parent is not None and getattr(parent, child_name, None) is module:
                delattr(parent, child_name)


def mods() -> tuple[Mod, ...]:
    """Mods currently loaded or loading, in load order."""
    return tuple(_mods.values())


def skipped_mods() -> tuple[SkippedMod, ...]:
    """Mods found at startup but not loaded, with the reasons."""
    return tuple(_skipped_mods)


def record_skipped_mods(entries) -> None:
    """Called by the native loader with the resolver's `skipped` list."""
    _skipped_mods[:] = (
        SkippedMod(
            entry["id"],
            entry["name"],
            entry.get("version"),
            tuple(entry["reasons"]),
            tuple(entry.get("requires_skipped", ())),
        )
        for entry in entries
    )


def load_mod(
    mod_id: str,
    module_name: str,
    dependencies=(),
    version: str | None = None,
    requirements=(),
    resolved: dict[str, str | None] | None = None,
) -> Mod:
    """Import and initialize once under an owner; roll back resources on failure."""
    global _finished, _shutdown_complete
    dependencies = tuple(dict.fromkeys(dependencies))
    if _shutting_down:
        raise ModError(mod_id, "load", "framework is shutting down")
    if mod_id in _mods:
        raise ModError(mod_id, "load", "already loaded or loading")
    for other in _mods.values():
        if other.module_name == module_name:
            raise ModError(mod_id, "load", f"module already managed by {other.id!r}")
    for dependency in dependencies:
        if dependency == mod_id:
            raise ModError(mod_id, "load", "dependency cycle")
        required = _mods.get(dependency)
        if required is None:
            raise ModError(mod_id, "load", f"dependency {dependency!r} is not loaded")
        if required.state != "loaded":
            raise ModError(mod_id, "load", f"dependency {dependency!r} is {required.state}; possible cycle")
    problems = _requirement_problems(requirements, dependencies, mod_id)
    if problems:
        raise ModError(mod_id, "load", "; ".join(problems))
    mod = Mod(mod_id, module_name, dependencies, version, tuple(requirements or ()), resolved)
    _mods[mod_id] = mod
    try:
        with _activate(mod):
            mod.module = import_module(module_name)
            initialize = getattr(mod.module, "initialize", None)
            if initialize is not None:
                initialize()
        mod.state = "loaded"
    except BaseException as error:
        mod.state = "unloading"
        cleanup_errors = _cleanup(mod)
        _mods.pop(mod_id, None)
        _remove_namespace(module_name)
        mod.state = "unloaded"
        if cleanup_errors:
            error.add_note("Registration rollback also failed: " + "; ".join(map(str, cleanup_errors)))
        if isinstance(error, Exception):
            raise ModError(mod_id, "load", "import or initialize failed") from error
        error.add_note(f"While loading mod {mod_id!r}")
        raise
    _finished = False
    _shutdown_complete = False
    refresh_context(_mods.values())
    return mod


def _unload_order(mod_id: str, cascade: bool) -> list[Mod]:
    mod = _mods.get(mod_id)
    if mod is None:
        raise ModError(mod_id, "unload", "not loaded")
    order: list[Mod] = []
    visited: set[str] = set()

    def visit(current: Mod) -> None:
        if current.id in visited:
            return
        visited.add(current.id)
        if current.state != "loaded":
            raise ModError(current.id, "unload", f"mod is {current.state}")
        dependents = [item for item in _mods.values() if current.id in item.dependencies]
        if dependents and not cascade:
            names = ", ".join(item.id for item in dependents)
            raise ModError(current.id, "unload", f"required by {names}")
        for dependent in reversed(dependents):
            visit(dependent)
        order.append(current)

    visit(mod)
    return order


def _unload(mod: Mod) -> list[BaseException]:
    mod.state = "unloading"
    errors: list[BaseException] = []
    try:
        with _activate(mod):
            callback = getattr(mod.module, "shutdown", None)
            if callback is not None and callback is not shutdown:
                callback()
    except BaseException as error:
        error.add_note(f"While shutting down mod {mod.id!r}")
        errors.append(error)
    finally:
        errors.extend(_cleanup(mod))
        _mods.pop(mod.id, None)
        _remove_namespace(mod.module_name)
        mod.state = "unloaded"
        refresh_context(_mods.values())
    return errors


def unload_mod(mod_id: str, *, cascade: bool = False) -> None:
    """Detach Python resources, not live native instances or their old Python code."""
    errors: list[BaseException] = []
    order = _unload_order(mod_id, cascade)
    # Reserve the entire dependency closure before user shutdown callbacks can
    # try to load new dependents or recursively unload a pending member.
    for mod in order:
        mod.state = "unloading"
    for mod in order:
        errors.extend(_unload(mod))
    if errors:
        raise BaseExceptionGroup(f"Errors unloading mod {mod_id!r}", errors)


def _sorter() -> ModuleType | None:
    """The mod sorter that owns the constraint grammar: the embedded copy at runtime, else the source tree's."""
    module = sys.modules.get("_hlmod_mod_sorter")
    if module is None:
        try:
            module = import_module("mod_sorter")
        except ImportError:
            return None
    return module


def _hlmod_version() -> str | None:
    runtime = sys.modules.get("hlmod")
    version = getattr(runtime, "version", None)
    return version if isinstance(version, str) and version else None


def _loaded_version(dependency: str) -> tuple[bool, str | None]:
    """(is it present, its version) for a loaded mod or the `hlmod` pseudo-dependency."""
    mod = _mods.get(dependency)
    if mod is not None:
        return True, mod.version
    if dependency == "hlmod":
        return True, _hlmod_version()
    return False, None


def _requirement_problems(requirements, dependencies, mod_id: str, lookup=_loaded_version) -> list[str]:
    """Every `requirements` entry not satisfied by the versions `lookup` reports.

    Uses the sorter's own parser and matcher, so runtime checks accept exactly what startup accepts.
    An optional requirement is checked only when its dependency is present and was linked as an
    ordering dependency (the sorter does not link, and so never rejects, an incompatible one)."""
    if not requirements:
        return []
    sorter = _sorter()
    if sorter is None:
        return ["cannot check version constraints: the mod sorter is unavailable"]
    problems: list[str] = []
    for raw in requirements:
        try:
            requirement = sorter.Requirement(raw)
        except sorter.VersionError as error:
            problems.append(str(error))
            continue
        name = requirement.id
        if name == mod_id:
            continue
        present, version = lookup(name)
        if not present:
            if not requirement.optional:
                problems.append(f"dependency {name!r} is not loaded")
            continue
        if (requirement.optional and name not in dependencies) or not requirement.specifiers:
            continue
        needs = f"but this mod needs {requirement.describe()}"
        if version is None:
            problems.append(f"dependency {name!r} declares no version, {needs}")
            continue
        try:
            accepted = requirement.accepts(version)
        except sorter.VersionError:
            problems.append(f"dependency {name!r} has an unparseable version {version!r}, {needs}")
            continue
        if not accepted:
            problems.append(f"dependency {name!r} is {version}, {needs}")
    return problems


def _current_manifest(mod: Mod) -> tuple[str | None, tuple[str, ...]]:
    """(version, requirements) from the mod's MOD_INFO as it is on disk now; the loaded values if unreadable."""
    sorter = _sorter()
    module = sys.modules.get(mod.module_name)
    origin = getattr(getattr(module, "__spec__", None), "origin", None)
    if sorter is None or not isinstance(origin, str) or not origin.endswith(".py"):
        return mod.version, mod.requirements
    try:
        info = sorter.get_mod_info(origin)
    except (ValueError, SyntaxError) as error:
        raise ModError(mod.id, "reload", f"MOD_INFO cannot be read: {error}") from error
    if info is None or info.get("id") != mod.id:
        return mod.version, mod.requirements
    version = info.get("version")
    return (version if isinstance(version, str) and version else None), tuple(info["dependencies"])


def reload_mod(mod_id: str, *, cascade: bool = False) -> Mod:
    """Reload managed namespaces; existing native instances retain their old code.

    The MOD_INFO of every reloaded mod is re-read, and all version constraints are checked against
    the post-reload versions before anything is unloaded."""
    order = _unload_order(mod_id, cascade)
    if any(mod.module_name == __package__ for mod in order):
        raise ModError(mod_id, "reload", "the framework cannot reload itself")
    manifests = {mod.id: _current_manifest(mod) for mod in order}

    def lookup(name: str) -> tuple[bool, str | None]:
        if name in manifests:
            return True, manifests[name][0]
        return _loaded_version(name)

    problems: list[str] = []
    for mod in order:
        prefix = "" if mod.id == mod_id else f"{mod.id!r} would break: "
        for problem in _requirement_problems(manifests[mod.id][1], mod.dependencies, mod.id, lookup):
            problems.append(prefix + problem)
    if problems:
        raise ModError(mod_id, "reload", "; ".join(problems) + " (nothing was unloaded)")
    specs = []
    for mod in reversed(order):
        version, requirements = manifests[mod.id]
        resolved = dict(mod.resolved)
        for name in mod.dependencies:
            resolved[name] = lookup(name)[1]
        specs.append((mod.id, mod.module_name, mod.dependencies, version, requirements, resolved))
    unload_mod(mod_id, cascade=cascade)
    invalidate_caches()
    loaded: list[Mod] = []
    try:
        for spec in specs:
            loaded.append(load_mod(*spec))
    except BaseException as error:
        for mod in reversed(loaded):
            for cleanup_error in _unload(mod):
                error.add_note(f"Reload rollback failed: {cleanup_error}")
        raise
    return _mods[mod_id]


def finish_loading() -> None:
    """Emit the framework's mod-loading phase, not Haxe application readiness."""
    global _finished
    if _finished:
        return
    if any(mod.state != "loaded" for mod in _mods.values()):
        raise RuntimeError("Cannot finish loading while a mod is initializing or unloading")
    _finished = True
    from ._patches import confirm
    confirm()  # this launch survived startup: the patch crash guard can stand down
    from ._hooks import format_skipped_report, skipped_hooks
    report = format_skipped_report(skipped_hooks())
    if report:
        logging.getLogger("modcore.hooks").warning("%s", report)
    from ._events import mods_loaded
    mods_loaded.emit()


def shutdown() -> None:
    """Broadcast teardown, then release mods in reverse dependency/load order."""
    global _shutting_down, _finished, _shutdown_complete
    if _shutting_down or _shutdown_complete:
        return
    if any(mod.state != "loaded" for mod in _mods.values()):
        raise RuntimeError("Cannot shut down while a mod is initializing or unloading")
    _shutting_down = True
    errors: list[BaseException] = []
    try:
        from ._events import shutting_down
        try:
            shutting_down.emit()
        except BaseException as error:
            errors.append(error)
        for mod in reversed(tuple(_mods.values())):
            if mod.id in _mods:
                errors.extend(_unload(mod))
    finally:
        _shutting_down = False
        _finished = False
        _shutdown_complete = True
    if errors:
        raise BaseExceptionGroup("Errors shutting down mods", errors)
