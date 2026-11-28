"""The `.hlpatch` file format: a metadata header, `---`, then an hlasm body.

    id:        dcmod.delayer-addf
    target:    libs.Delayer.addF
    expect:    sha1:9c1e...            # fingerprint of the ORIGINAL function
    requires:  optional                # optional (default) | required
    supersedes: [other.patch.id]
    note:      what and why
    mode:      replace                 # replace (default) | edit: see edits.py
    ---
    .regs @type(libs.Delayer) @prim(i32) ...
    .ops
        GetThis reg5, 0
        Call2 reg4, @fn(hl.types.ArrayObj.push), reg5, reg6

The body is the part of an hlasm function block from `.regs` onward. The
`.f@N` / `.type` header lines are generated from the original function (a body
may still supply its own `.type`). Names, not indices, are used throughout:
`@fn(name)`, `@native(lib, name)`, `@type(name)` and `@prim(kind)` are resolved
against the bytecode being patched, which is what lets one patch apply to
every build that has those functions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

KEYS = {"id", "target", "expect", "requires", "supersedes", "note", "mode", "expect-ops", "priority"}
REQUIRES = ("optional", "required")
MODES = ("replace", "edit")
_ID = re.compile(r"^[A-Za-z0-9_.-]+$")


class PatchFormatError(ValueError):
    """A `.hlpatch` file is malformed. The message names file and line."""


@dataclass(frozen=True)
class PatchSpec:
    id: str
    target: str
    body: str
    source: str
    expect: str | None = None
    requires: str = "optional"
    supersedes: tuple[str, ...] = ()
    note: str = ""
    mod: str | None = None
    body_line: int = 1  # 1-based line of the body's first line in `source`
    raw: str = field(default="", repr=False)
    mode: str = "replace"  # replace: the body is a whole function; edit: the body is a list of edit steps
    expect_ops: tuple[str, ...] = ()  # edit mode: hashes of the matched op windows, one per match step
    priority: int = 0  # edit mode: lower applies first (ties by id)
    steps: tuple = ()  # edit mode: the parsed `edits.Step`s


def _list(value: str) -> tuple[str, ...]:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return tuple(part.strip() for part in value.split(",") if part.strip())


def parse(text: str, source: str, mod: str | None = None) -> PatchSpec:
    lines = text.splitlines()
    header: dict[str, str] = {}
    body_start = None
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped == "---":
            body_start = number
            break
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition(":")
        if not separator:
            raise PatchFormatError(f"{source}:{number}: expected `key: value`, got {stripped!r}")
        key = key.strip().lower()
        if key not in KEYS:
            raise PatchFormatError(f"{source}:{number}: unknown header key {key!r}; known keys: {', '.join(sorted(KEYS))}")
        if key in header:
            raise PatchFormatError(f"{source}:{number}: duplicate header key {key!r}")
        # A trailing ` # comment` is not part of the value.
        header[key] = re.sub(r"\s+#.*$", "", value).strip()
    if body_start is None:
        raise PatchFormatError(f"{source}: missing `---` line between the header and the hlasm body")
    for key in ("id", "target"):
        if not header.get(key):
            raise PatchFormatError(f"{source}: missing required header key {key!r}")
    if not _ID.match(header["id"]):
        raise PatchFormatError(f"{source}: id {header['id']!r} may only contain letters, digits, `_`, `.` and `-`")
    requires = header.get("requires", "optional").lower()
    if requires not in REQUIRES:
        raise PatchFormatError(f"{source}: requires must be one of {REQUIRES}, got {requires!r}")
    expect = header.get("expect") or None
    if expect is not None and not re.fullmatch(r"sha1:[0-9a-f]{40}", expect):
        raise PatchFormatError(f"{source}: expect must look like `sha1:<40 hex digits>`, got {expect!r}")
    mode = header.get("mode", "replace").lower()
    if mode not in MODES:
        raise PatchFormatError(f"{source}: mode must be one of {MODES}, got {mode!r}")
    expect_ops = _list(header.get("expect-ops", ""))
    for entry in expect_ops:
        if not re.fullmatch(r"sha1:[0-9a-f]{40}", entry):
            raise PatchFormatError(f"{source}: expect-ops entries must look like `sha1:<40 hex digits>`, got {entry!r}")
    try:
        priority = int(header.get("priority", "0"))
    except ValueError:
        raise PatchFormatError(f"{source}: priority must be an integer, got {header['priority']!r}") from None
    if mode != "edit":
        for key in ("expect-ops", "priority"):
            if key in header:
                raise PatchFormatError(f"{source}: `{key}:` only applies to `mode: edit` patches")
    body = "\n".join(lines[body_start:])
    if not body.strip():
        raise PatchFormatError(f"{source}: the {'edit' if mode == 'edit' else 'hlasm'} body is empty")
    steps: tuple = ()
    if mode == "edit":
        from .edits import parse_steps
        steps = tuple(parse_steps(body, source, body_start + 1))
    return PatchSpec(
        id=header["id"], target=header["target"], body=body, source=source, expect=expect, requires=requires,
        supersedes=_list(header.get("supersedes", "")), note=header.get("note", ""), mod=mod,
        body_line=body_start + 1, raw=text, mode=mode, expect_ops=expect_ops, priority=priority, steps=steps,
    )


def load(path: Path, mod: str | None = None) -> PatchSpec:
    return parse(path.read_text(encoding="utf-8"), str(path), mod)
