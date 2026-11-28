"""On-disk state for pre-launch patching: the patched-bytecode cache, the
launch guard that disables a patch set that keeps failing, and reports."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .._fsutil import replace_file

FORMAT = 1  # bump when patch semantics or the cache layout change
CRASH_LIMIT = 2  # unconfirmed launches in a row before a patch set is quarantined


def cache_dir() -> Path:
    return Path(os.environ.get("HLMOD_CACHE_DIR", "hlmod_cache")) / "bytecode"


def sha256_file(path: str) -> tuple[str, bytes]:
    data = Path(path).read_bytes()
    return hashlib.sha256(data).hexdigest(), data


def cache_key(original_sha: str, patch_hashes: list[tuple[str, str]], config: Any, crashlink_version: str) -> str:
    material = json.dumps({
        "format": FORMAT, "bytecode": original_sha, "patches": sorted(patch_hashes),
        "disable": sorted(config.disable), "prefer": sorted(config.prefer.items()), "crashlink": crashlink_version,
    }, sort_keys=True)
    return hashlib.sha256(material.encode()).hexdigest()[:32]


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    replace_file(temporary, path)


def write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    replace_file(temporary, path)


def load_report(key: str) -> dict:
    return _read(cache_dir() / f"{key}.json")


def save_report(key: str, report: dict) -> None:
    _write(cache_dir() / f"{key}.json", report)


def patched_path(key: str) -> Path:
    return cache_dir() / f"{key}.dat"


# -- launch guard -------------------------------------------------------------

def is_quarantined(key: str) -> dict | None:
    return _read(cache_dir() / "quarantine.json").get(key)


def quarantine(key: str, ids: list[str], reason: str) -> None:
    path = cache_dir() / "quarantine.json"
    data = _read(path)
    data[key] = {"patches": ids, "reason": reason}
    _write(path, data)


def begin_launch(key: str, ids: list[str]) -> int:
    """Record that a patched launch is starting. Returns how many consecutive
    launches of this patch set have gone unconfirmed *before* this one."""
    path = cache_dir() / "pending.json"
    pending = _read(path)
    previous = pending.get("count", 0) if pending.get("key") == key else 0
    if previous < CRASH_LIMIT:
        _write(path, {"key": key, "patches": ids, "count": previous + 1})
    return previous


def confirm_launch() -> None:
    try:
        (cache_dir() / "pending.json").unlink()
    except FileNotFoundError:
        pass


def reset() -> None:
    for name in ("pending.json", "quarantine.json"):
        try:
            (cache_dir() / name).unlink()
        except FileNotFoundError:
            pass
