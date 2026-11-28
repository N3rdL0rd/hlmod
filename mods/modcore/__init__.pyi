from collections.abc import Callable, Sequence
from types import ModuleType, TracebackType
from typing import Any, Concatenate, Generic, ParamSpec, TypeVar, overload

import logging

from . import config as config, scheduler as scheduler, storage as storage

_P = ParamSpec("_P")
_R = TypeVar("_R")
_F = TypeVar("_F", bound=Callable[..., Any])
_C = TypeVar("_C", bound=type)

class Mod:
    id: str
    module_name: str
    dependencies: tuple[str, ...]
    module: ModuleType | None
    state: str
    version: str | None
    """`MOD_INFO["version"]`, if declared."""
    requirements: tuple[str, ...]
    """The raw `MOD_INFO["dependencies"]` entries (`"dcmod>=0.3"`, `"?cosmetics"`)."""
    resolved: dict[str, str | None]
    """Dependency id -> version it resolved to (`None` when that mod declares none).
    Includes the `hlmod` runtime pseudo-dependency when required, and optional
    dependencies only when they were present and compatible."""
    def __init__(
        self,
        mod_id: str,
        module_name: str,
        dependencies: tuple[str, ...] = (),
        version: str | None = None,
        requirements: tuple[str, ...] = (),
        resolved: dict[str, str | None] | None = None,
    ) -> None: ...

class SkippedMod:
    """A mod found at startup but not loaded because its requirements are unmet."""
    id: str | None
    """`None` when the manifest could not be read."""
    module_name: str
    version: str | None
    reasons: tuple[str, ...]
    requires_skipped: tuple[str, ...]
    """Skipped mods this one needed (transitive skips)."""

class UnhookableTarget(TypeError): ...

class SkippedHook:
    mod_id: str | None
    target: str
    reason: str
    detail: str
    optional: bool

class ModError(RuntimeError):
    mod_id: str
    operation: str
    def __init__(self, mod_id: str, operation: str, message: str) -> None: ...

class Registration:
    def __init__(self, close: Callable[[], None], *, owner: Mod | None = None) -> None: ...
    @property
    def closed(self) -> bool: ...
    owner: Mod | None
    def close(self) -> None: ...
    def __enter__(self) -> Registration: ...
    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None: ...

class Event(Generic[_P]):
    name: str
    def __init__(self, name: str) -> None: ...
    def subscribe(self, callback: Callable[_P, None], *, priority: int = 0, owner: Mod | None = None) -> Registration: ...
    def listen(self, *, priority: int = 0, owner: Mod | None = None) -> Callable[[Callable[_P, None]], Callable[_P, None]]: ...
    def emit(self, *args: _P.args, **kwargs: _P.kwargs) -> None: ...

# By-reference (`hl.Ref<T>`) hook parameters arrive as `HlRef`: valid only for the hooked call, then they raise
# RuntimeError. `allow_refs` is deprecated and ignored.
class HookContext(Generic[_P, _R]):
    findex: int
    def call_next(self, *args: _P.args, **kwargs: _P.kwargs) -> _R: ...
    def call_original(self, *args: _P.args, **kwargs: _P.kwargs) -> _R: ...

@overload
def hook(target: Callable[_P, _R], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Callable[[Callable[Concatenate[HookContext[_P, _R], _P], _R]], Callable[Concatenate[HookContext[_P, _R], _P], _R]]: ...
@overload
def hook(target: str | int | Sequence[int], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Callable[[_F], _F]: ...
@overload
def register_hook(target: Callable[_P, _R], callback: Callable[Concatenate[HookContext[_P, _R], _P], _R], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Registration: ...
@overload
def register_hook(target: str | int | Sequence[int], callback: Callable[..., Any], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Registration: ...

@overload
def prefix_hook(target: Callable[_P, _R], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Callable[[Callable[_P, Any]], Callable[_P, Any]]: ...
@overload
def prefix_hook(target: str | int | Sequence[int], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Callable[[_F], _F]: ...
@overload
def postfix_hook(target: Callable[_P, _R], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Callable[[Callable[Concatenate[_R, _P], Any]], Callable[Concatenate[_R, _P], Any]]: ...
@overload
def postfix_hook(target: str | int | Sequence[int], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Callable[[_F], _F]: ...
def patch(target: Callable[..., Any] | str | int | Sequence[int], *, priority: int = 0, owner: Mod | None = None, optional: bool = False, safe: bool | None = None, allow_refs: bool = False) -> Callable[[_C], _C]: ...

def skipped_hooks() -> tuple[SkippedHook, ...]: ...
def current_mod() -> Mod | None: ...
def load_mod(
    mod_id: str,
    module_name: str,
    dependencies: Sequence[str] = (),
    version: str | None = None,
    requirements: Sequence[str] = (),
    resolved: dict[str, str | None] | None = None,
) -> Mod: ...
def mods() -> tuple[Mod, ...]:
    """Mods currently loaded, in load order."""
def skipped_mods() -> tuple[SkippedMod, ...]:
    """Mods found at startup but skipped (unmet or conflicting requirements), with reasons."""
def record_skipped_mods(entries: Sequence[dict[str, Any]]) -> None: ...
def unload_mod(mod_id: str, *, cascade: bool = False) -> None: ...
def reload_mod(mod_id: str, *, cascade: bool = False) -> Mod: ...
def finish_loading() -> None: ...
def configure_uncaught() -> None: ...
def shutdown() -> None: ...

def load_all_stubs(base_dir: str = "./mods/stubs") -> None: ...

mods_loaded: Event[[]]
shutting_down: Event[[]]

def get_logger(name: str | None = None) -> logging.Logger: ...
