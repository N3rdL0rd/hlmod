"""Pre-launch bytecode patches.

Before the game's bytecode is JIT-compiled, hlmod finds the `.hlpatch` files
that enabled mods ship in `<mod>/patches/`, applies them with crashlink to a
copy of `hlboot.dat`, and runs the game from that copy. Patches replace whole
functions by NAME (see `format.py`) or, in `mode: edit`, edit a few ops of one
(see `edits.py`), so they survive game updates that do not touch what they
depend on and fail loudly when they do.

The patched bytecode is cached by (original hash, patch set, crashlink
version), so only the first launch with a given set pays the cost. The original
file is never modified, and hlmod keeps reporting the original hash for game
detection.

Public surface for mods: `report()` (what happened) and `applied(patch_id)`.
The C launcher calls `prepare()` once, before any mod is imported.
"""

from __future__ import annotations

import hashlib
import os
import sys
import time
import traceback
import tomllib
from pathlib import Path
from typing import Any

from . import cache
from .discovery import discover
from .engine import (PatchAbort, PatchConfig, PatchResult, PatchValidationError, _result, apply, apply_groups,
                     describe_failures, resolve)
from .format import PatchFormatError, PatchSpec, parse, parse_sections
from .symbols import SymbolError, Symbols

__all__ = ["PatchAbort", "PatchConfig", "PatchFormatError", "PatchResult", "PatchSpec", "PatchValidationError",
           "SymbolError", "Symbols", "applied", "confirm", "parse", "parse_sections", "prepare", "report"]

_state: dict[str, Any] = {"report": None, "pending": False}


def report() -> dict[str, Any] | None:
    """What pre-launch patching did this run (None if it did not run)."""
    return _state["report"]


def applied(patch_id: str) -> bool:
    """Whether a patch was applied. A single-target file is addressed by its id; a
    multi-section file by `<id>` (every section applied) or one section as
    `<id>#<n>`, `<id>#<name>` or `<id>:<target>`."""
    current = _state["report"]
    if not current:
        return False
    results = current["results"]
    sections = [r for r in results if r["id"] == patch_id or patch_id in r.get("aka", ())
                or f"{r.get('file') or r['id']}:{r['target']}" == patch_id
                or (r.get("alias") and f"{r['file']}#{r['alias']}" == patch_id)]
    if sections:
        return all(r["status"] == "applied" for r in sections)
    whole = [r for r in results if (r.get("file") or r["id"]) == patch_id]
    return bool(whole) and all(r["status"] == "applied" for r in whole)


def confirm() -> None:
    """Called once every mod has loaded: this launch survived startup."""
    if _state["pending"]:
        _state["pending"] = False
        cache.confirm_launch()


def read_config(path: str = "hlmod.toml") -> PatchConfig:
    try:
        table = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("patches", {})
    except FileNotFoundError:
        return PatchConfig()
    except (OSError, tomllib.TOMLDecodeError) as error:
        _warn(f"could not read [patches] from {path}: {error}; using defaults")
        return PatchConfig()
    return PatchConfig(frozenset(map(str, table.get("disable", ()))), {str(k): str(v) for k, v in table.get("prefer", {}).items()})


def _warn(message: str) -> None:
    print(f"[hlmod] WARNING: {message}", file=sys.stderr, flush=True)


def _banner(lines: list[str]) -> None:
    bar = "=" * 72
    print(bar, *lines, bar, sep="\n", file=sys.stderr, flush=True)


def import_crashlink(mods_dir: str):
    """Import crashlink, looking next to the mods (installs) and in the
    repository's vendored submodule (development)."""
    candidates = [os.environ.get("HLMOD_CRASHLINK", ""), str(Path(mods_dir) / "_vendor"),
                  str(Path(mods_dir).resolve().parent / "vendor" / "crashlink")]
    for candidate in candidates:
        if candidate and Path(candidate, "crashlink", "__init__.py").exists() and candidate not in sys.path:
            sys.path.insert(0, candidate)
    import crashlink
    return crashlink


def _crashlink_version(crashlink) -> str:
    for base in (Path(crashlink.__file__).resolve().parent.parent,):
        head = base / ".git" / "HEAD"
        if head.exists():  # a dev checkout: key on the commit, not the (stale) version string
            try:
                ref = head.read_text().strip()
                if ref.startswith("ref:"):
                    ref = (base / ".git" / ref[5:]).read_text().strip()
                return ref
            except OSError:
                pass
    declared = getattr(crashlink, "__version__", None)
    if declared:
        return str(declared)
    # A packaged copy (no .git, no declared version): key on the code that
    # parses, edits and serialises bytecode, so upgrading it invalidates the
    # patched-bytecode cache instead of silently reusing stale output.
    package = Path(crashlink.__file__).resolve().parent
    digest = hashlib.sha1()
    for name in ("core.py", "asm.py", "opcodes.py", "errors.py", "globals.py"):
        try:
            digest.update((package / name).read_bytes())
        except OSError:
            digest.update(name.encode())
    return "src-" + digest.hexdigest()[:16]


def _finish(key: str | None, sha: str | None, results: list[PatchResult], path: str, patched: bool,
            cached: bool, problems: list[str]) -> dict[str, Any]:
    report_ = {"key": key, "original_sha256": sha, "patched": patched, "cached": cached, "problems": problems,
               "results": [r.as_dict() for r in results]}
    _state["report"] = report_
    applied_ids = [r.label for r in results if r.status == "applied"]
    if applied_ids:
        print(f"[hlmod] Bytecode patches{' (cached)' if cached else ''}: applied {', '.join(applied_ids)}", flush=True)
    bad = describe_failures(results)
    if bad:
        _banner(["[hlmod] SOME BYTECODE PATCHES WERE NOT APPLIED (the game runs unpatched there):"]
                + [f"  - {entry}" for entry in bad])
    return {"path": path, "original_sha256": sha if patched else None, "abort": None}


def prepare(path: str, mods_dir: str) -> dict[str, Any]:
    """Entry point for the launcher: returns {"path", "original_sha256",
    "abort"}. `path` is what to load (the original, or a cached patched copy);
    `abort` is a message when a required patch failed and launching would be
    wrong. Any internal error is reported loudly and the original is used."""
    passthrough = {"path": path, "original_sha256": None, "abort": None}
    if os.environ.get("HLMOD_NO_PATCHES"):
        return passthrough
    try:
        return _prepare(path, mods_dir)
    except PatchAbort as error:
        _banner(["[hlmod] REFUSING TO LAUNCH: a required bytecode patch failed.", str(error)])
        return {**passthrough, "abort": str(error)}
    except Exception:
        _banner(["[hlmod] BYTECODE PATCHING FAILED UNEXPECTEDLY; launching the game unpatched.",
                 traceback.format_exc().rstrip()])
        return passthrough


def _prepare(path: str, mods_dir: str) -> dict[str, Any]:
    specs, problems = discover(mods_dir)
    for problem in problems:
        _warn(f"ignoring malformed patch: {problem}")
    if not specs:
        return {"path": path, "original_sha256": None, "abort": None}
    config = read_config()
    active, results = resolve(specs, config)
    _raise_if_required_failed(results)

    if not active:
        _finish(None, None, results, path, False, False, problems)
        return {"path": path, "original_sha256": None, "abort": None}

    sha, data = cache.sha256_file(path)
    crashlink = import_crashlink(mods_dir)
    # the unit is the FILE: its text covers every section, and a quarantine disables the whole group
    key = cache.cache_key(sha, sorted({(s.file_id, _hash(s.raw)) for s in active}), config, _crashlink_version(crashlink))
    ids = list(dict.fromkeys(s.file_id for s in active))

    quarantined = cache.is_quarantined(key)
    if quarantined is not None:
        results += [_result(s, "skipped", "quarantined after repeated failed launches: " + quarantined.get("reason", ""))
                    for s in active]
        _banner([f"[hlmod] Bytecode patches are quarantined for this game build: {', '.join(ids)}",
                 f"  {quarantined.get('reason', '')}",
                 "  The game is running unpatched. To retry: python3 tools/hlpatch.py reset (or delete "
                 f"{cache.cache_dir() / 'quarantine.json'})."])
        _state["report"] = {"key": key, "original_sha256": sha, "patched": False, "cached": False,
                            "problems": problems, "results": [r.as_dict() for r in results]}
        return {"path": path, "original_sha256": None, "abort": None}

    stored = cache.load_report(key)
    patched_file = cache.patched_path(key)
    cached = bool(stored) and (patched_file.exists() or not stored.get("patched"))
    if not cached:
        print(f"[hlmod] Applying {len(ids)} bytecode patch(es): {', '.join(ids)}\n"
              "[hlmod] This is a one-time step for this patch set and game build; it can take 15-30 seconds.",
              flush=True)
        started = time.monotonic()
        code, applied_results = apply_groups(lambda: crashlink.Bytecode.from_bytes(data), active)
        results += applied_results
        _raise_if_required_failed(results)
        patched = any(r.status == "applied" for r in applied_results)
        if patched:
            cache.write_bytes(patched_file, code.serialise())
        cache.save_report(key, {"patched": patched, "results": [r.as_dict() for r in results], "problems": problems})
        print(f"[hlmod] Patching finished in {time.monotonic() - started:.1f}s", flush=True)
    else:
        results = [PatchResult(**{k: v for k, v in item.items()}) for item in stored["results"]]
        problems = stored.get("problems", problems)
        patched = bool(stored.get("patched"))

    if not patched:
        _finish(key, sha, results, path, False, cached, problems)
        return {"path": path, "original_sha256": None, "abort": None}

    previous = cache.begin_launch(key, ids)
    if previous >= cache.CRASH_LIMIT:
        reason = f"{previous} launches in a row did not finish loading mods"
        cache.quarantine(key, ids, reason)
        cache.confirm_launch()
        return _prepare(path, mods_dir)  # re-enters through the quarantine branch
    _state["pending"] = True
    return _finish(key, sha, results, str(patched_file), True, cached, problems)


def _raise_if_required_failed(results: list[PatchResult]) -> None:
    files = {r.file or r.id for r in results if r.required and not r.ok}
    if files:
        raise PatchAbort("\n".join(describe_failures([r for r in results if (r.file or r.id) in files])))


def _hash(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
