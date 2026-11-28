"""Turning a multi-section `.hlpatch` file into single-target files and back
(`tools/hlpatch.py convert-split` / `merge`)."""

from __future__ import annotations

from pathlib import Path

from .format import _ALIAS, PatchFormatError, PatchSpec, parse_sections


def _body(spec: PatchSpec) -> str:
    return spec.body.rstrip() + "\n"


def _bracket(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(values) + "]"


def _section_lines(spec: PatchSpec, file_requires: str | None, file_note: str | None) -> list[str]:
    """Header keys of one target (`target` excluded). With `file_*` given, keys equal to the file default are omitted."""
    lines = []
    if spec.expect:
        lines.append(f"expect: {spec.expect}")
    if spec.mode != "replace":
        lines.append(f"mode: {spec.mode}")
    if spec.expect_ops:
        lines.append(f"expect-ops: {_bracket(spec.expect_ops)}")
    if spec.mode == "edit" and spec.priority:
        lines.append(f"priority: {spec.priority}")
    if spec.requires != (file_requires if file_requires is not None else "optional"):
        lines.append(f"requires: {spec.requires}")
    if spec.note and spec.note != file_note:
        lines.append(f"note: {spec.note}")
    return lines


def render_single(spec: PatchSpec, patch_id: str) -> str:
    out = list(spec.comments)
    out += [f"id: {patch_id}", f"target: {spec.target}"]
    out += _section_lines(spec, None, None)
    if spec.supersedes:
        out.append(f"supersedes: {_bracket(spec.supersedes)}")
    out += ["---", _body(spec).rstrip("\n")]
    return "\n".join(out) + "\n"


def render_multi(file_id: str, specs: list[PatchSpec], atomic: bool = True, note: str = "", requires: str = "optional",
                 supersedes: tuple[str, ...] = (), comments: tuple[str, ...] = ()) -> str:
    out = list(comments) + [f"id: {file_id}"]
    if note:
        out.append(f"note: {note}")
    if requires != "optional":
        out.append(f"requires: {requires}")
    if supersedes:
        out.append(f"supersedes: {_bracket(supersedes)}")
    out.append(f"atomic: {'true' if atomic else 'false'}")
    for spec in specs:
        out += ["", f"=== target: {spec.target}"]
        if spec.alias:
            out.append(f"name: {spec.alias}")
        if spec.aka:
            out.append(f"aka: {_bracket(spec.aka)}")
        out += _section_lines(spec, requires, note)
        out += list(spec.comments)
        out += ["---", _body(spec).rstrip("\n")]
    return "\n".join(out) + "\n"


def split_id(spec: PatchSpec) -> str:
    """The id a section gets as a single-target file: its first `aka` (the id it
    had before it was merged), else `<file id>-<name or number>`."""
    return spec.aka[0] if spec.aka else f"{spec.file_id}-{spec.alias or spec.index}"


def split(path: Path, output_dir: Path | None = None) -> list[Path]:
    """Write every section of a multi-section file as its own single-target file."""
    sections = parse_sections(path.read_text(encoding="utf-8"), str(path))
    if not sections[0].multi:
        raise PatchFormatError(f"{path}: already a single-target file; nothing to split")
    directory = output_dir or path.parent
    targets = [(directory / (split_id(spec).rsplit(".", 1)[-1] + ".hlpatch"), spec) for spec in sections]
    names = [name for name, _ in targets]
    if len(set(names)) != len(names):
        raise PatchFormatError(f"{path}: two sections would be written to the same file name; give them distinct `name:`s")
    for name, _ in targets:
        if name.exists():
            raise PatchFormatError(f"{name} already exists; not overwriting it")
    directory.mkdir(parents=True, exist_ok=True)
    for name, spec in targets:
        name.write_text(render_single(spec, split_id(spec)), encoding="utf-8")
    return names


def merge(paths: list[Path], file_id: str, output: Path, atomic: bool = True) -> Path:
    """Combine single-target files into one multi-section file. Each old id is
    kept as the section's `aka:` and the section gets a `name:` from its target's
    last component (when that is unique), so `hlmod.toml` settings keep working."""
    if len(paths) < 2:
        raise PatchFormatError("merge needs at least two single-target files")
    if output.exists():
        raise PatchFormatError(f"{output} already exists; not overwriting it")
    specs: list[PatchSpec] = []
    for path in paths:
        sections = parse_sections(path.read_text(encoding="utf-8"), str(path))
        if sections[0].multi:
            raise PatchFormatError(f"{path}: already a multi-section file; merge takes single-target files")
        specs.append(sections[0])
    ids = [spec.id for spec in specs]
    if len(set(ids)) != len(ids):
        raise PatchFormatError("the files to merge share a patch id")
    names = [spec.target.rsplit(".", 1)[-1] for spec in specs]
    sections = []
    for spec, name in zip(specs, names):
        alias = name if names.count(name) == 1 and _ALIAS.match(name) else ""
        sections.append(PatchSpec(
            id=spec.id, target=spec.target, body=spec.body, source=spec.source, expect=spec.expect, requires=spec.requires,
            note=spec.note, mode=spec.mode, expect_ops=spec.expect_ops, priority=spec.priority, alias=alias,
            aka=(spec.id,) if spec.id != file_id else (), comments=spec.comments))
    notes = {spec.note for spec in specs}
    requires = {spec.requires for spec in specs}
    supersedes = tuple(dict.fromkeys(other for spec in specs for other in spec.supersedes))
    text = render_multi(file_id, sections, atomic, notes.pop() if len(notes) == 1 else "",
                        requires.pop() if len(requires) == 1 else "optional", supersedes)
    parse_sections(text, str(output))  # never write a file that does not parse
    output.write_text(text, encoding="utf-8")
    return output
