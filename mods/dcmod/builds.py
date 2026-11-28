"""Which Dead Cells builds dcmod knows.

Some dcmod features are tied to one game build: the weapon id -> class table
(`weapon_classes.json`), the fixed `predictable_stamp` value, and the hook
names, which were resolved against one bytecode. This module is the single
table of builds and of which of those features were verified on each. An
unknown build is never fatal: `check()` (called once from dcmod's startup)
logs one warning, and the features that depend on a table ask `require()`
for a clear error.

    from dcmod import builds
    builds.current()                 # Build or None (unknown build)
    builds.is_known()
    builds.require("weapon_table")   # raises BuildError naming the build and the fix

Builds are keyed by the SHA-256 of the ORIGINAL `hlboot.dat`. hlmod patches
the bytecode before launch (and `HLMOD_NO_PATCHES` skips that); either way the
hash reported here is the original's, taken from the patch report.

To add a build: `PYTHONPATH=vendor/crashlink python3 tools/gen_weapon_classes.py
<hlboot.dat>` regenerates the weapon table and prints a record to paste into
`BUILDS` below (see docs/dcmod-builds.md).
"""
from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["BUILDS", "FEATURES", "Build", "BuildError", "check", "current", "is_known", "require", "sha"]

_log = logging.getLogger("dcmod.builds")

# Build-specific features and what goes wrong without a verified table.
FEATURES: dict[str, str] = {
    "hooks": "hooks resolved by name against the Steam build may be skipped or misbehave",
    "weapon_table": "weapons.define(base=<id>) / weapons.classes() need the build's weapon id table",
    "predictable_stamp": "the fixed pak stamp belongs to one build; elsewhere the game rejects its own res.pak",
}


class BuildError(RuntimeError):
    """A feature needs a build-specific table that this game build lacks."""


@dataclass(frozen=True)
class Build:
    sha256: str                      # of the original, unpatched hlboot.dat
    label: str
    version: str = ""                # game version, if known
    date: str = ""                   # build date, if known
    git: str = ""                    # game git hash, if known
    verified: frozenset[str] = field(default_factory=frozenset)   # subset of FEATURES

    @property
    def is_verified(self) -> bool:
        return bool(self.verified)


BUILDS: dict[str, Build] = {b.sha256: b for b in (
    Build("59350cad475a2375b9e39d7cd13fdb6e4ed9a027fd827ae5140f913c1c07ce7e", "steam-35 (git 50ed44f)",
          version="35", git="50ed44f", verified=frozenset(FEATURES)),
    Build("376564ab2173ddcbadf53d73baf2fc335793e4d14a637fc1829569c314f39667",
          "unverified (listed in dcmod's former assert_code_sha lines)"),
    Build("d5d17575f4bec6ab674a9cac56fba5fd696576f23fc1b22e32629bcafba92ad3",
          "unverified (listed in dcmod's former assert_code_sha lines)"),
)}

_sha: str | None = None
_warned = False


def sha() -> str:
    """SHA-256 of the running game's original `hlboot.dat`.

    From the patch report (it keeps the original's hash); without a report,
    the hash of `hlboot.dat` in the working directory, where the game starts."""
    global _sha
    if _sha is None:
        found = None
        try:
            from modcore import _patches
            report = _patches.report()
            found = report.get("original_sha256") if report else None
        except Exception:
            found = None
        if not found:
            try:
                found = hashlib.sha256(Path("hlboot.dat").read_bytes()).hexdigest()
            except OSError as error:
                raise BuildError(f"cannot determine the game build (no patch report and no hlboot.dat "
                                 f"in {os.getcwd()}): {error}") from error
        _sha = str(found)
    return _sha


def current() -> Build | None:
    """The running build's record, or None if it is not in the table (or cannot be hashed)."""
    try:
        return BUILDS.get(sha())
    except BuildError:
        return None


def is_known() -> bool:
    """True if the running build is in the table and at least one feature is verified on it."""
    build = current()
    return build is not None and build.is_verified


def require(feature: str) -> Build:
    """The running build's record if `feature` is verified on it, else BuildError."""
    if feature not in FEATURES:
        raise KeyError(f"unknown build-specific feature {feature!r}; known: {', '.join(FEATURES)}")
    try:
        digest = sha()
    except BuildError as error:
        raise BuildError(f"{feature} needs a known game build, but {error}") from error
    build = BUILDS.get(digest)
    if build is None:
        raise BuildError(f"{feature} is not verified for this game build (bytecode sha256 {digest[:12]}..., "
                         f"not in dcmod's table of builds): {FEATURES[feature]}. {add_hint()}")
    if feature not in build.verified:
        raise BuildError(f"{feature} is not verified for game build {build.label} ({digest[:12]}...): "
                         f"{FEATURES[feature]}. {add_hint()}")
    return build


def add_hint() -> str:
    return ("To add this build run `PYTHONPATH=vendor/crashlink python3 tools/gen_weapon_classes.py "
            "<path to hlboot.dat>` and paste the record it prints into dcmod/builds.py.")


def warning_text() -> str | None:
    """The startup warning for the running build, or None if every feature is verified on it."""
    try:
        digest = sha()
    except BuildError as error:
        return f"Dead Cells build unknown ({error}); build-specific features may not work: {', '.join(FEATURES)}"
    build = BUILDS.get(digest)
    missing = [name for name in FEATURES if build is None or name not in build.verified]
    if not missing:
        return None
    where = ("is not in dcmod's table of verified builds" if build is None
             else f"({build.label}) is not verified for every feature")
    return f"Dead Cells build {digest[:12]} {where}; build-specific features that may not work: {', '.join(missing)}"


def check() -> None:
    """Log the one startup warning if the running build is not fully verified."""
    global _warned
    if _warned:
        return
    _warned = True
    text = warning_text()
    if text:
        _log.warning("%s", text)
