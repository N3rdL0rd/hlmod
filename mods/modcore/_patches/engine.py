"""Resolving conflicts between patches and applying them with crashlink."""

from __future__ import annotations

import difflib
import re
import textwrap
from dataclasses import dataclass, field
from typing import Any, Callable

from . import edits
from .format import PatchSpec
from .symbols import SymbolError, Symbols, annotate_positions, first_position


class PatchAbort(RuntimeError):
    """A `requires: required` patch could not be applied; launching would be wrong."""


class PatchValidationError(RuntimeError):
    """The patched bytecode failed crashlink's structural validation."""


@dataclass
class PatchConfig:
    """User overrides from the `[patches]` table of `hlmod.toml`."""

    disable: frozenset[str] = frozenset()
    prefer: dict[str, str] = field(default_factory=dict)  # target function -> winning patch id


@dataclass
class PatchResult:
    id: str
    target: str
    mod: str | None
    status: str  # applied | skipped | failed | conflict | disabled | superseded
    reason: str = ""
    required: bool = False
    fingerprint: str | None = None
    diff: str = ""  # edit patches, when asked for: unified diff of the function's ops
    suggest: str = ""  # edit patches without expect-ops: the header line to add
    file: str = ""  # patch id of the file this section belongs to (== id for single-target files)
    alias: str = ""  # the section's `name:`
    atomic: bool = False  # the section belongs to an all-or-nothing file
    aka: list[str] = field(default_factory=list)  # former ids that still name this section

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @property
    def ok(self) -> bool:
        return self.status in ("applied", "disabled", "superseded")

    @property
    def label(self) -> str:
        return f"{self.file}#{self.alias}" if self.alias and self.file else self.id


def _result(spec: PatchSpec, status: str, reason: str = "", fingerprint: str | None = None) -> PatchResult:
    return PatchResult(spec.id, spec.target, spec.mod, status, reason, spec.requires == "required", fingerprint,
                       file=spec.file_id, alias=spec.alias, atomic=spec.multi and spec.atomic, aka=list(spec.aka))


def _matches(spec: PatchSpec, name: str) -> bool:
    return name in spec.names


def resolve(specs: list[PatchSpec], config: PatchConfig) -> tuple[list[PatchSpec], list[PatchResult]]:
    """Decide which patches take part. Never guesses between patches that
    rewrite the same function: that is a conflict unless a patch says
    `supersedes:` or the user states a preference in `hlmod.toml`:

        [patches]
        disable = ["some.patch.id"]
        prefer  = { "libs.Delayer.addF" = "my_mod.delayer" }

    Sections of a multi-section file are addressed as `<id>#<n>`, `<id>#<name>`
    or `<id>:<target>` (the bare file id names all of them). A conflict, failure
    or preference that removes one section of an `atomic` file rejects the
    whole file, except that `disable`, `supersedes` and `prefer` are the
    user's/author's explicit choice and just take that section out of the group."""
    results: dict[str, PatchResult] = {}
    active: list[PatchSpec] = []
    seen: dict[str, tuple[str, set[int]]] = {}  # file id -> (source, section numbers seen)

    for spec in sorted(specs, key=lambda item: (item.file_id, item.index)):
        first_source, numbers = seen.setdefault(spec.file_id, (spec.source, set()))
        if first_source != spec.source or spec.index in numbers:
            results[f"{spec.id}@{spec.source}"] = _result(
                spec, "failed", f"duplicate patch id {spec.file_id!r}; also defined in {first_source}")
            continue
        numbers.add(spec.index)
        if any(name in config.disable for name in spec.names):
            results[spec.id] = _result(spec, "disabled", "disabled in hlmod.toml [patches].disable")
        else:
            active.append(spec)

    for spec in list(active):
        for other in spec.supersedes:
            for loser in active:
                if loser.file_id != spec.file_id and _matches(loser, other):
                    results[loser.id] = _result(loser, "superseded", f"superseded by {spec.label if not spec.multi else spec.file_id}")
    active = [spec for spec in active if spec.id not in results]

    by_target: dict[str, list[PatchSpec]] = {}
    for spec in active:
        by_target.setdefault(spec.target, []).append(spec)
    survivors: list[PatchSpec] = []
    for target, group in by_target.items():
        if len(group) == 1:
            survivors.extend(group)
            continue
        preferred = config.prefer.get(target)
        winner = next((spec for spec in group if preferred is not None and _matches(spec, preferred)), None)
        if winner is not None:
            survivors.append(winner)
            for spec in group:
                if spec is not winner:
                    results[spec.id] = _result(spec, "superseded", f"hlmod.toml prefers {preferred} for {target}")
            continue
        if all(spec.mode == "edit" for spec in group):
            survivors.extend(group)  # overlapping regions are decided when they are applied
            continue
        names = ", ".join(f"{spec.label} ({spec.mod or spec.source})" for spec in group)
        message = (f"{len(group)} patches rewrite {target}: {names}. Neither is applied. Resolve it by adding "
                   f"`supersedes: [id]` to one patch, or in hlmod.toml: [patches] prefer = {{ \"{target}\" = \"<id>\" }} "
                   f"(or disable one with [patches] disable = [\"<id>\"]).")
        for spec in group:
            results[spec.id] = _result(spec, "conflict", message)

    survivors = _reject_atomic(survivors, results, specs)
    return survivors, list(results.values())


def _reject_atomic(survivors: list[PatchSpec], results: dict[str, PatchResult], specs: list[PatchSpec]) -> list[PatchSpec]:
    """An atomic file with a conflicting section applies nothing."""
    broken = {}
    for spec in specs:
        result = results.get(spec.id)
        if spec.multi and spec.atomic and result is not None and result.status in ("conflict", "failed"):
            broken.setdefault(spec.file_id, spec)
    if not broken:
        return survivors
    kept = []
    for spec in survivors:
        if spec.file_id in broken:
            culprit = broken[spec.file_id]
            results[spec.id] = _result(spec, "skipped", f"not applied: {spec.file_id} is atomic and {culprit.label} "
                                       f"({culprit.target}) was rejected: {results[culprit.id].reason}")
        else:
            kept.append(spec)
    return kept


def describe_failures(results: list[PatchResult]) -> list[str]:
    """One entry per failing patch file; a multi-section file gets ONE entry
    that explains every failing section."""
    entries: list[str] = []
    files: dict[str, list[PatchResult]] = {}
    for result in results:
        if result.ok:
            continue
        if result.file and result.file != result.id:
            files.setdefault(result.file, []).append(result)
        else:
            entries.append(f"{result.id} ({result.status}): {result.reason}")
    for file_id, group in files.items():
        root = [r for r in group if r.status in ("failed", "conflict")]
        lines = [f"{file_id} ({'atomic: NO section applied' if group[0].atomic else 'some sections not applied'}):"]
        lines += [f"    {r.label} ({r.target}) {r.status}: {r.reason}" for r in (root or group)]
        skipped = [r for r in group if r not in root]
        if skipped and root:
            lines.append("    not applied because of that: " + ", ".join(f"{r.label} ({r.target})" for r in skipped))
        entries.append("\n".join(lines))
    return entries


_ERROR_LINE = re.compile(r"line (\d+)")


def _assemble(spec: PatchSpec, findex: int, original_text: str, symbols: Symbols) -> tuple[str, int]:
    """The full hlasm block for `spec`, and the number of generated header lines."""
    body = textwrap.dedent(symbols.substitute(spec.body)).strip("\n")
    original = original_text.splitlines()
    original_regs = next((line.strip() for line in original if line.strip().startswith(".regs")), ".regs")
    body_lines = body.splitlines()
    # `.regs+ t@.. t@..` appends to the original function's registers, so a
    # patch names only the new ones (the originals include unnamed fun types).
    body_lines = [(original_regs + " " + line.strip()[len(".regs+"):].strip()) if line.strip().startswith(".regs+")
                  else line for line in body_lines]
    # A body with no `.regs` at all keeps the original registers unchanged.
    if not any(line.strip().startswith(".regs") for line in body_lines):
        body_lines.insert(0, original_regs)
    # Without its own `.assigns`, a body keeps the original argument names.
    if not any(line.strip() == ".assigns" for line in body_lines):
        assigns = []
        for line in original:
            if line.strip() == ".assigns":
                assigns.append(line.strip())
            elif assigns and line.strip() == ".ops":
                break
            elif assigns:
                assigns.append(line.strip())
        ops_at = next((i for i, line in enumerate(body_lines) if line.strip() == ".ops"), len(body_lines))
        body_lines[ops_at:ops_at] = [(line if line == ".assigns" else "    " + line) for line in assigns]
    body = "\n".join(body_lines)
    header = [f".f@{findex}  # {spec.target}"]
    if ".type" not in body and len(original) > 1 and original[1].strip().startswith(".type"):
        header.append(original[1].rstrip())
    body = annotate_positions(body, first_position(original_text))
    indented = "\n".join(("    " + line if line.strip() else line) for line in body.splitlines())
    return "\n".join(header) + "\n" + indented + "\n", len(header)


class EngineContext(edits.EditContext):
    """Edit-step services backed by a loaded bytecode and one of its functions."""

    def __init__(self, code: Any, symbols: Symbols, function: Any) -> None:
        self.code, self.symbols = code, symbols
        self.names, self.ambiguous = _register_names(code, function)

    def resolve(self, text: str) -> str:
        def register(match: re.Match[str]) -> str:
            name = match.group(1).strip()
            if name in self.ambiguous:
                raise SymbolError(f"register name {name!r} is ambiguous in this function (it names several registers)")
            if name not in self.names:
                close = difflib.get_close_matches(name, self.names, n=4, cutoff=0.5)
                hint = f"; did you mean {', '.join(repr(c) for c in close)}?" if close else \
                    f"; named registers: {', '.join(sorted(self.names)) or 'none'}"
                raise SymbolError(f"no register named {name!r} in this function{hint}")
            return f"reg{self.names[name]}"
        return self.symbols.substitute(_REG_REFERENCE.sub(register, text))

    def normalize(self, token: str) -> str:
        from crashlink.asm import _format_float, _quote
        token = token.strip()
        try:
            if token.startswith("s@") and token[2:].isdigit():
                return _quote(self.code.strings.value[int(token[2:])])
            if token.startswith("i@") and token[2:].isdigit():
                word = self.code.ints[int(token[2:])].value & 0xFFFFFFFF
                return str(word - (1 << 32) if word >= 1 << 31 else word)
            if token.startswith("d@") and token[2:].isdigit():
                return repr(float(_format_float(self.code.floats[int(token[2:])].value)))
        except (IndexError, ValueError):
            return token
        return edits.normalize_literal(token)

    def canonical(self, token: str) -> str:
        return self.symbols.canonical_line(self.normalize(token))

    def describe(self, text: str) -> str:
        names = []
        for prefix, number in dict.fromkeys(re.findall(r"\b([ftg])@(\d+)\b", text)):
            names.append(self.symbols.canonical_line(f"{prefix}@{number}").replace(f"{prefix}@", f"{prefix}@{number}=", 1))
        return text + (f"  # {', '.join(names)}" if names else "")

    def type_kind(self, type_token: str) -> str:
        from .symbols import _KIND_NAMES, kind_of
        try:
            return _KIND_NAMES[kind_of(self.code.types[int(type_token[2:])])]
        except (IndexError, ValueError, KeyError):
            return "?"


_REG_REFERENCE = re.compile(r"@reg\(([^()]*)\)")


def _register_names(code: Any, function: Any) -> tuple[dict[str, int], set[str]]:
    """Source names of a function's registers from its debug `assigns`
    (parameters are the assigns at position 0; register 0 is `this` in methods)."""
    names: dict[str, int] = {}
    ambiguous: set[str] = set()
    is_method = any(op.op in ("GetThis", "SetThis") for op in function.ops)
    if is_method:
        names["this"] = 0
    parameter = 1 if is_method else 0
    for name_ref, position in (function.assigns or []) if function.has_debug else []:
        name = name_ref.resolve(code)
        if position.value <= 0:
            register = parameter
            parameter += 1
        else:
            try:
                register = function.ops[position.value - 1].df["dst"].value
            except (IndexError, KeyError):
                continue
        if names.get(name, register) != register:
            ambiguous.add(name)
        names[name] = register
    return names, ambiguous


def _edit_message(spec: PatchSpec, error: "edits.EditError") -> str:
    step = error.step
    where = f"{spec.source}:{step.line}" if step else spec.source
    label = f"step {step.index} ({step.text})" if step else "the edit"
    return f"{where}: {spec.target}: {label}: {error}"


def _op_diff(before: "edits.FunctionModel", after: "edits.FunctionModel", target: str, context: EngineContext) -> str:
    return "\n".join(difflib.unified_diff(before.listing(False, context.describe), after.listing(False, context.describe),
                                           f"{target} (before)", f"{target} (after)", lineterm="", n=2))


def _apply_edit_group(code: Any, symbols: Symbols, group: list[PatchSpec], diffs: bool) -> list[PatchResult]:
    """Apply edit-mode patches that target one function.

    1. every patch is run alone against the pristine function: pattern, selector,
       `expect:`/`expect-ops:` problems end that patch; what each patch matched
       and wrote is recorded (`claims`);
    2. two patches whose regions overlap (one writes ops the other matches) are
       both rejected, naming the ops;
    3. the rest are applied one after another in (priority, id) order, each
       validated by crashlink before the next, so the order is deterministic and
       one patch that assembles badly never takes the others down."""
    from crashlink.asm import edit_function, function_to_hlasm

    ordered = sorted(group, key=lambda spec: (spec.priority, spec.file_id, spec.index, spec.id))
    target = ordered[0].target
    try:
        findex = symbols.function(target)
    except SymbolError as error:
        return [_result(spec, "failed", f"target not found: {error}") for spec in ordered]
    function = code.fn(findex)
    original_text = function_to_hlasm(code, function)
    fingerprint = symbols.fingerprint(original_text)
    context = EngineContext(code, symbols, function)
    base = edits.FunctionModel.parse(original_text)

    results: dict[str, PatchResult] = {}
    outcomes: dict[str, edits.Outcome] = {}
    for spec in ordered:
        if spec.expect is not None and spec.expect != fingerprint:
            results[spec.id] = _result(
                spec, "failed",
                f"{spec.target} is not the function this patch was written against (the game changed it?). "
                f"expected {spec.expect}, found {fingerprint}. Re-check the patch against this build, then update "
                f"`expect:` (`tools/hlpatch.py fingerprint <bytecode> {spec.target}` prints it).", fingerprint)
            continue
        work = base.clone()
        try:
            outcomes[spec.id] = edits.run_patch(work, spec, context)
        except edits.EditError as error:
            results[spec.id] = _result(spec, "failed", _edit_message(spec, error), fingerprint)
            continue
        if diffs:
            results[spec.id] = _result(spec, "applied", "", fingerprint)
            results[spec.id].diff = _op_diff(base, work, target, context)
        if not spec.expect_ops:
            hashes = ", ".join(outcomes[spec.id].hashes)
            suggestion = f"expect-ops: [{hashes}]" if hashes else ""
            results.setdefault(spec.id, _result(spec, "applied", "", fingerprint)).suggest = suggestion

    # overlapping regions: reject both sides
    rejected: set[str] = set()
    live = [spec for spec in ordered if spec.id in outcomes]
    for position, first in enumerate(live):
        for second in live[position + 1:]:
            clash = edits.overlaps(outcomes[first.id], outcomes[second.id])
            if not clash:
                continue
            uid, mode_a, mode_b = clash[0]
            op = base.ops[uid]
            text = (f"{first.id} ({first.mod or first.source}) and {second.id} ({second.mod or second.source}) both edit "
                    f"{target} and their matched regions overlap at op {uid} `{context.describe(op.text())}` "
                    f"({_MODE_NAMES[mode_a]} by {first.id}, {_MODE_NAMES[mode_b]} by {second.id}"
                    f"{'; ' + str(len(clash) - 1) + ' more op(s)' if len(clash) > 1 else ''}). Neither is applied. Narrow one "
                    "pattern so the regions are disjoint, or resolve it with `supersedes: [id]` on one patch, or "
                    f"hlmod.toml: [patches] prefer = {{ \"{target}\" = \"<id>\" }} / disable = [\"<id>\"].")
            for spec in (first, second):
                rejected.add(spec.id)
                results[spec.id] = _result(spec, "conflict", text, fingerprint)

    model = base
    for spec in ordered:
        if spec.id not in outcomes or spec.id in rejected:
            continue
        previous = results.get(spec.id)
        work = model.clone()
        try:
            outcome = edits.run_patch(work, spec, context)
            if outcome.claims != outcomes[spec.id].claims:
                raise edits.EditError("another patch applied before it (priority/id order) changes what it matches")
        except edits.ConflictError as error:
            results[spec.id] = _result(spec, "conflict", _edit_message(spec, error), fingerprint)
            continue
        except edits.EditError as error:
            results[spec.id] = _result(spec, "failed", _edit_message(spec, error), fingerprint)
            continue
        text = work.to_text()
        try:
            edit_function(code, text, findex).apply(code)
        except Exception as error:
            message = str(error)
            match = _ERROR_LINE.search(message)
            excerpt = ""
            if match:
                lines = text.splitlines()
                number = int(match.group(1))
                if 0 < number <= len(lines):
                    excerpt = f" (the edited function's line {number}: `{lines[number - 1].strip()}`)"
            results[spec.id] = _result(spec, "failed", f"{spec.source}: {spec.target}: crashlink rejected the edited "
                                       f"function: {message}{excerpt}", fingerprint)
            continue
        model = work
        applied = _result(spec, "applied", "", fingerprint)
        if previous is not None:
            applied.diff, applied.suggest = previous.diff, previous.suggest
        results[spec.id] = applied
    return [results[spec.id] for spec in ordered if spec.id in results]


_MODE_NAMES = {"W": "rewritten", "R": "matched", "I": "an insertion point"}


def apply(code: Any, specs: list[PatchSpec], diffs: bool = False) -> list[PatchResult]:
    """Apply already-resolved patches to `code` in place. Each patch is applied
    independently, so one bad patch never blocks the others. Edit-mode patches
    that target the same function are applied together (see `_apply_edit_group`);
    `diffs` also records each edit patch's op diff in its result."""
    from crashlink.asm import edit_function, function_to_hlasm

    symbols = Symbols(code)
    results = []
    groups: dict[str, list[PatchSpec]] = {}
    for spec in specs:
        if spec.mode == "edit":
            groups.setdefault(spec.target, []).append(spec)
    for group in groups.values():
        results.extend(_apply_edit_group(code, symbols, group, diffs))
    for spec in specs:
        if spec.mode == "edit":
            continue
        try:
            findex = symbols.function(spec.target)
        except SymbolError as error:
            results.append(_result(spec, "failed", f"target not found: {error}"))
            continue
        original_text = function_to_hlasm(code, code.fn(findex))
        fingerprint = symbols.fingerprint(original_text)
        if spec.expect is not None and spec.expect != fingerprint:
            results.append(_result(
                spec, "failed",
                f"{spec.target} is not the function this patch was written against (the game changed it?). "
                f"expected {spec.expect}, found {fingerprint}. Re-check the patch against this build, then update "
                f"`expect:` (`tools/hlpatch.py fingerprint <bytecode> {spec.target}` prints it).", fingerprint))
            continue
        try:
            text, header_lines = _assemble(spec, findex, original_text, symbols)
        except SymbolError as error:
            results.append(_result(spec, "failed", f"{spec.source}: {error}", fingerprint))
            continue
        try:
            edit_function(code, text).apply(code)
        except Exception as error:
            message = str(error)
            match = _ERROR_LINE.search(message)
            where = spec.source
            if match:
                body_line = int(match.group(1)) - header_lines - 1
                where = f"{spec.source}:{spec.body_line + max(body_line, 0)}"
            results.append(_result(spec, "failed", f"{where}: {message}", fingerprint))
            continue
        results.append(_result(spec, "applied", "", fingerprint))
    if any(result.status == "applied" for result in results):
        code.set_meta()  # new pool entries (ints, strings, types) change the section counts the file stores
    if any(result.status == "applied" for result in results) and not code.is_ok():
        raise PatchValidationError("the patched bytecode failed validation: "
                                   + ", ".join(r.id for r in results if r.status == "applied"))
    return results


def apply_groups(load: Callable[[], Any], specs: list[PatchSpec], diffs: bool = False) -> tuple[Any, list[PatchResult]]:
    """`apply` with all-or-nothing files: returns the patched bytecode (from `load()`,
    a fresh unpatched copy each call) and every patch's result.

    When a section of an `atomic` multi-section file fails (or its edit regions
    conflict with another patch), nothing of that file may stay applied, so the
    bytecode is reloaded and patched again without the file; its sections that
    had applied are reported as `skipped`. Patches that were already rejected
    (conflicts, failures) stay rejected: the second pass only re-applies what
    applied in the first."""
    remaining = list(specs)
    settled: list[PatchResult] = []
    while True:
        code = load()
        results = apply(code, remaining, diffs)
        by_id = {result.id: result for result in results}
        broken: dict[str, PatchResult] = {}
        for spec in remaining:
            result = by_id[spec.id]
            if spec.multi and spec.atomic and result.status in ("failed", "conflict"):
                broken.setdefault(spec.file_id, result)
        if not broken:
            return code, settled + results
        kept: list[PatchSpec] = []
        for spec in remaining:
            result = by_id[spec.id]
            if result.status != "applied":
                settled.append(result)
            elif spec.file_id in broken:
                culprit = broken[spec.file_id]
                settled.append(_result(spec, "skipped", f"not applied: {spec.file_id} is atomic and {culprit.label} "
                                       f"({culprit.target}) {culprit.status}: {culprit.reason}", result.fingerprint))
            else:
                kept.append(spec)
        remaining = kept
        if not remaining:
            return load(), settled
