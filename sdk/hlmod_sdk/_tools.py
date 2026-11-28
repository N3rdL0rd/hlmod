"""Loads hlmod's own pure-Python pieces by path, so the SDK validates mods with
exactly the code the runtime uses instead of a second implementation.

* `mod_sorter` (`hlmod-hl/python/mod_sorter.py`): the literal `MOD_INFO` parser,
  the version/dependency grammar and the dependency resolver. It is embedded in
  the native runtime, so an install has no copy: it comes from a checkout
  (`HLMOD_REPO`, or the checkout this package lives in) or, in a built wheel,
  from `hlmod_sdk/_vendor/mod_sorter.py` (a checked-in copy; a test keeps it identical to hlmod-hl's).
* the `.hlpatch` parser (`mods/modcore/_patches`) and the `.pak` writer
  (`mods/heaps/pak.py`): taken from the target install's `mods/` directory when
  one is given, else from a checkout.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.util
import os
import sys
import types
from pathlib import Path
from typing import Any, Iterator


class ToolError(RuntimeError):
    """A hlmod component the SDK needs could not be found."""


_PACKAGE_DIR = Path(__file__).resolve().parent
_cache: dict[str, Any] = {}


def repo_roots() -> list[Path]:
    """Candidate hlmod checkouts: `$HLMOD_REPO`, then the one containing this package."""
    roots = []
    env = os.environ.get("HLMOD_REPO")
    if env:
        roots.append(Path(env))
    roots.append(_PACKAGE_DIR.parents[1])
    return roots


def _first(paths: list[Path]) -> Path | None:
    return next((path for path in paths if path.exists()), None)


def mod_sorter_path() -> Path:
    found = _first([root / "hlmod-hl" / "python" / "mod_sorter.py" for root in repo_roots()]
                   + [_PACKAGE_DIR / "_vendor" / "mod_sorter.py"])
    if found is None:
        raise ToolError("cannot find hlmod's mod_sorter.py (set HLMOD_REPO to a hlmod checkout)")
    return found


def _load_file(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def mod_sorter() -> Any:
    """The embedded mod sorter module (`get_mod_info`, `Requirement`, `resolve`, ...)."""
    if "sorter" not in _cache:
        _cache["sorter"] = _load_file("_hlmod_sdk_mod_sorter", mod_sorter_path())
    return _cache["sorter"]


@contextlib.contextmanager
def isolated_sorter() -> Iterator[Any]:
    """The sorter, with `HLMOD_EXTRA_MODS` hidden and `sys.path` restored: its
    discovery appends the extra directories to `sys.path`, which a packaging
    tool must not leak into its own process."""
    saved_path = list(sys.path)
    saved_env = os.environ.pop("HLMOD_EXTRA_MODS", None)
    try:
        yield mod_sorter()
    finally:
        sys.path[:] = saved_path
        if saved_env is not None:
            os.environ["HLMOD_EXTRA_MODS"] = saved_env


def _locate(relative: str, mods_dir: str | os.PathLike[str] | None, repo_relative: str) -> Path | None:
    candidates = []
    if mods_dir is not None:
        candidates.append(Path(mods_dir) / relative)
    candidates.extend(root / repo_relative for root in repo_roots())
    return _first(candidates)


def patch_format(mods_dir: str | os.PathLike[str] | None = None) -> Any | None:
    """The `modcore._patches.format` module, or None when no install or checkout has it.

    `modcore/_patches` is loaded as a private package under a synthetic name (its
    `__init__` imports crashlink-dependent code, which validation does not need),
    so the format module's relative imports (`edits`, `symbols`) still work."""
    directory = _locate("modcore/_patches/format.py", mods_dir, "mods/modcore/_patches/format.py")
    if directory is None:
        return None
    package_dir = directory.parent
    name = "_hlmod_sdk_patches_" + hashlib.sha1(str(package_dir).encode()).hexdigest()[:10]
    if name not in _cache:
        package = types.ModuleType(name)
        package.__path__ = [str(package_dir)]
        sys.modules[name] = package
        try:
            _cache[name] = importlib.import_module(f"{name}.format")
        except BaseException:
            for key in [key for key in sys.modules if key == name or key.startswith(name + ".")]:
                del sys.modules[key]
            raise
    return _cache[name]


def pak_module(mods_dir: str | os.PathLike[str] | None = None) -> Any | None:
    """The `heaps.pak` module (a standalone file), or None when it cannot be found."""
    path = _locate("heaps/pak.py", mods_dir, "mods/heaps/pak.py")
    if path is None:
        return None
    key = f"pak:{path}"
    if key not in _cache:
        _cache[key] = _load_file("_hlmod_sdk_pak_" + hashlib.sha1(str(path).encode()).hexdigest()[:10], path)
    return _cache[key]
