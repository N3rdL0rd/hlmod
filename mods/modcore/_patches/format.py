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

A file may patch several functions: a file-level header (`id`, `note`,
`requires`, `supersedes`, `priority`, `atomic`) followed by sections, each
opened by a `=== target: pkg.Class.method` line, its own header keys, `---`
and a body:

    id:      dcmod.delayer
    atomic:  true
    === target: libs.Delayer.addF
    name:    addF
    expect:  sha1:...
    ---
    .ops
        ...
    === target: libs.Delayer.addS
    ---
    .ops
        ...

Every section becomes one `PatchSpec` (`parse_sections`); `file_id`/`index`
tie it to its file. A file without `===` lines is the original single-target
form and keeps its id unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

KEYS = {"id", "target", "expect", "requires", "supersedes", "note", "mode", "expect-ops", "priority"}
FILE_KEYS = {"id", "note", "requires", "supersedes", "priority", "atomic"}
SECTION_KEYS = {"target", "mode", "expect", "expect-ops", "requires", "priority", "note", "name", "aka"}
REQUIRES = ("optional", "required")
MODES = ("replace", "edit")
_ID = re.compile(r"^[A-Za-z0-9_.-]+$")
_ALIAS = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_SHA = re.compile(r"sha1:[0-9a-f]{40}")
MARK = "==="


class PatchFormatError(ValueError):
    """A `.hlpatch` file is malformed. The message names file and line."""


@dataclass(frozen=True)
class PatchSpec:
    """One patched function: a single-target file, or one section of a multi-section file."""

    id: str  # the file id for single-target files; `<file id>#<n>` for a section
    target: str
    body: str
    source: str
    expect: str | None = None
    requires: str = "optional"
    supersedes: tuple[str, ...] = ()
    note: str = ""
    mod: str | None = None
    body_line: int = 1  # 1-based line of the body's first line in `source`
    raw: str = field(default="", repr=False)  # the WHOLE file's text (what the cache keys on)
    mode: str = "replace"  # replace: the body is a whole function; edit: the body is a list of edit steps
    expect_ops: tuple[str, ...] = ()  # edit mode: hashes of the matched op windows, one per match step
    priority: int = 0  # edit mode: lower applies first (ties by id)
    steps: tuple = ()  # edit mode: the parsed `edits.Step`s
    file_id: str = ""  # the patch id of the file (== id for single-target files)
    index: int = 0  # 1-based section number; 0 for a single-target file
    alias: str = ""  # section `name:`, addressable as `<file id>#<alias>`
    aka: tuple[str, ...] = ()  # section `aka:`: former patch ids that still name this section
    atomic: bool = False  # multi-section files: all sections apply, or none
    comments: tuple[str, ...] = ()  # header comment lines, kept for split/merge
    line: int = 0  # 1-based line of the section marker

    def __post_init__(self) -> None:
        if not self.file_id:
            object.__setattr__(self, "file_id", self.id)

    @property
    def multi(self) -> bool:
        return self.index > 0

    @property
    def names(self) -> tuple[str, ...]:
        """Every name that addresses this patch in `supersedes:`, `[patches]` and reports."""
        if not self.multi:
            return (self.id, *self.aka)
        names = [self.file_id, self.id, f"{self.file_id}:{self.target}", *self.aka]
        if self.alias:
            names.insert(2, f"{self.file_id}#{self.alias}")
        return tuple(names)

    @property
    def label(self) -> str:
        """`id`, plus the alias for sections: how reports name this patch."""
        return f"{self.file_id}#{self.alias}" if self.alias else self.id


def _list(value: str) -> tuple[str, ...]:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _read_header(entries: list[tuple[int, str]], source: str, allowed: set[str]) -> tuple[dict[str, str], dict[str, int], list[str]]:
    header: dict[str, str] = {}
    numbers: dict[str, int] = {}
    comments: list[str] = []
    for number, line in entries:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            comments.append(stripped)
            continue
        key, separator, value = stripped.partition(":")
        if not separator:
            raise PatchFormatError(f"{source}:{number}: expected `key: value`, got {stripped!r}")
        key = key.strip().lower()
        if key not in allowed:
            raise PatchFormatError(f"{source}:{number}: unknown header key {key!r}; known keys: {', '.join(sorted(allowed))}")
        if key in header:
            raise PatchFormatError(f"{source}:{number}: duplicate header key {key!r}")
        # A trailing ` # comment` is not part of the value.
        header[key] = re.sub(r"\s+#.*$", "", value).strip()
        numbers[key] = number
    return header, numbers, comments


def _build(header: dict[str, str], where: str, source: str, mod: str | None, text: str, body: str, body_start: int,
           patch_id: str, defaults: dict, **extra) -> PatchSpec:
    """Validate one target's header and body. `where` prefixes error messages
    (`file` or `file:line`); `defaults` are file-level values a section inherits."""
    if not header.get("target"):
        raise PatchFormatError(f"{where}: missing required header key 'target'")
    requires = header.get("requires", defaults.get("requires", "optional")).lower()
    if requires not in REQUIRES:
        raise PatchFormatError(f"{where}: requires must be one of {REQUIRES}, got {requires!r}")
    expect = header.get("expect") or None
    if expect is not None and not _SHA.fullmatch(expect):
        raise PatchFormatError(f"{where}: expect must look like `sha1:<40 hex digits>`, got {expect!r}")
    mode = header.get("mode", "replace").lower()
    if mode not in MODES:
        raise PatchFormatError(f"{where}: mode must be one of {MODES}, got {mode!r}")
    expect_ops = _list(header.get("expect-ops", ""))
    for entry in expect_ops:
        if not _SHA.fullmatch(entry):
            raise PatchFormatError(f"{where}: expect-ops entries must look like `sha1:<40 hex digits>`, got {entry!r}")
    if mode != "edit":
        for key in ("expect-ops", "priority"):
            if key in header:
                raise PatchFormatError(f"{where}: `{key}:` only applies to `mode: edit` patches")
    priority_text = header.get("priority", str(defaults.get("priority", 0)) if mode == "edit" else "0")
    try:
        priority = int(priority_text)
    except ValueError:
        raise PatchFormatError(f"{where}: priority must be an integer, got {priority_text!r}") from None
    if not body.strip():
        raise PatchFormatError(f"{where}: the {'edit' if mode == 'edit' else 'hlasm'} body is empty")
    steps: tuple = ()
    if mode == "edit":
        from .edits import parse_steps
        steps = tuple(parse_steps(body, source, body_start + 1))
    return PatchSpec(
        id=patch_id, target=header["target"], body=body, source=source, expect=expect, requires=requires,
        note=header.get("note", defaults.get("note", "")), mod=mod, body_line=body_start + 1, raw=text, mode=mode,
        expect_ops=expect_ops, priority=priority, steps=steps, **extra,
    )


def _check_id(value: str | None, where: str) -> str:
    if not value:
        raise PatchFormatError(f"{where}: missing required header key 'id'")
    if not _ID.match(value):
        raise PatchFormatError(f"{where}: id {value!r} may only contain letters, digits, `_`, `.` and `-`")
    return value


def parse_sections(text: str, source: str, mod: str | None = None) -> tuple[PatchSpec, ...]:
    """Every patched function of a file: one spec for a single-target file,
    one per `===` section otherwise."""
    lines = text.splitlines()
    mark = next((n for n, line in enumerate(lines, 1) if line.strip().startswith(MARK)), None)
    dash = next((n for n, line in enumerate(lines, 1) if line.strip() == "---"), None)
    if mark is not None and (dash is None or mark < dash):
        return _parse_multi(lines, mark, text, source, mod)
    if dash is None:
        # keep the historical message, but point at the multi-section form when nothing opened a body
        raise PatchFormatError(f"{source}: missing `---` line between the header and the hlasm body")
    header, _, comments = _read_header(list(enumerate(lines[:dash - 1], 1)), source, KEYS)
    patch_id = _check_id(header.get("id"), source)
    if not header.get("target"):
        raise PatchFormatError(f"{source}: missing required header key 'target'")
    body = "\n".join(lines[dash:])
    spec = _build(header, source, source, mod, text, body, dash, patch_id, {}, supersedes=_list(header.get("supersedes", "")),
                  comments=tuple(comments))
    return (spec,)


def _parse_multi(lines: list[str], mark: int, text: str, source: str, mod: str | None) -> tuple[PatchSpec, ...]:
    header, numbers, comments = _read_header(list(enumerate(lines[:mark - 1], 1)), source, FILE_KEYS)
    patch_id = _check_id(header.get("id"), source)
    requires = header.get("requires", "optional").lower()
    if requires not in REQUIRES:
        raise PatchFormatError(f"{source}:{numbers['requires']}: requires must be one of {REQUIRES}, got {requires!r}")
    atomic_text = header.get("atomic", "true").lower()
    if atomic_text not in ("true", "false"):
        raise PatchFormatError(f"{source}:{numbers['atomic']}: atomic must be `true` or `false`, got {atomic_text!r}")
    priority_text = header.get("priority", "0")
    try:
        int(priority_text)
    except ValueError:
        raise PatchFormatError(f"{source}:{numbers['priority']}: priority must be an integer, got {priority_text!r}") from None
    defaults = {"requires": requires, "priority": int(priority_text), "note": header.get("note", "")}
    supersedes = _list(header.get("supersedes", ""))
    atomic = atomic_text == "true"

    marks = [n for n, line in enumerate(lines, 1) if n >= mark and line.strip().startswith(MARK)]
    specs: list[PatchSpec] = []
    seen_alias: dict[str, int] = {}
    for position, start in enumerate(marks):
        end = marks[position + 1] if position + 1 < len(marks) else len(lines) + 1
        where = f"{source}:{start}"
        dash = next((n for n in range(start + 1, end) if lines[n - 1].strip() == "---"), None)
        if dash is None:
            raise PatchFormatError(f"{where}: section is missing its `---` line between the header and the body")
        entries = [(start, lines[start - 1].strip()[len(MARK):])] + [(n, lines[n - 1]) for n in range(start + 1, dash)]
        section, _, section_comments = _read_header(entries, source, SECTION_KEYS)
        alias = section.get("name", "")
        if alias and not _ALIAS.match(alias):
            raise PatchFormatError(f"{where}: name {alias!r} must start with a letter or `_` and contain only letters, "
                                   "digits, `_` and `-`")
        if alias in seen_alias:
            raise PatchFormatError(f"{where}: section name {alias!r} is already used by the section at line {seen_alias[alias]}")
        if alias:
            seen_alias[alias] = start
        aka = _list(section.get("aka", ""))
        for old in aka:
            _check_id(old, f"{where}: aka")
        index = position + 1
        body = "\n".join(lines[dash:end - 1])
        specs.append(_build(section, where, source, mod, text, body, dash, f"{patch_id}#{index}", defaults,
                            supersedes=supersedes, file_id=patch_id, index=index, alias=alias, aka=aka, atomic=atomic,
                            comments=tuple(comments if index == 1 else ()) + tuple(section_comments), line=start))
    return tuple(specs)


def parse(text: str, source: str, mod: str | None = None) -> PatchSpec:
    """The spec of a single-target file (the original form)."""
    sections = parse_sections(text, source, mod)
    if sections[0].multi:
        raise PatchFormatError(f"{source}: this file has {len(sections)} `===` section(s); use parse_sections()")
    return sections[0]


def load(path: Path, mod: str | None = None) -> PatchSpec:
    return parse(path.read_text(encoding="utf-8"), str(path), mod)


def load_sections(path: Path, mod: str | None = None) -> tuple[PatchSpec, ...]:
    return parse_sections(path.read_text(encoding="utf-8"), str(path), mod)
