"""Resolving conflicts between patches and applying them with crashlink."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from typing import Any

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

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @property
    def ok(self) -> bool:
        return self.status in ("applied", "disabled", "superseded")


def _result(spec: PatchSpec, status: str, reason: str = "", fingerprint: str | None = None) -> PatchResult:
    return PatchResult(spec.id, spec.target, spec.mod, status, reason, spec.requires == "required", fingerprint)


def resolve(specs: list[PatchSpec], config: PatchConfig) -> tuple[list[PatchSpec], list[PatchResult]]:
    """Decide which patches take part. Never guesses between patches that
    rewrite the same function: that is a conflict unless a patch says
    `supersedes:` or the user states a preference in `hlmod.toml`:

        [patches]
        disable = ["some.patch.id"]
        prefer  = { "libs.Delayer.addF" = "my_mod.delayer" }
    """
    results: dict[str, PatchResult] = {}
    active: list[PatchSpec] = []
    seen: dict[str, PatchSpec] = {}

    for spec in sorted(specs, key=lambda item: item.id):
        if spec.id in seen:
            results[f"{spec.id}@{spec.source}"] = _result(
                spec, "failed", f"duplicate patch id {spec.id!r}; also defined in {seen[spec.id].source}")
            continue
        seen[spec.id] = spec
        if spec.id in config.disable:
            results[spec.id] = _result(spec, "disabled", "disabled in hlmod.toml [patches].disable")
        else:
            active.append(spec)

    ids = {spec.id for spec in active}
    for spec in list(active):
        for other in spec.supersedes:
            if other in ids and other != spec.id:
                loser = next(item for item in active if item.id == other)
                results[loser.id] = _result(loser, "superseded", f"superseded by {spec.id}")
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
        winner = next((spec for spec in group if spec.id == preferred), None)
        if winner is not None:
            survivors.append(winner)
            for spec in group:
                if spec is not winner:
                    results[spec.id] = _result(spec, "superseded", f"hlmod.toml prefers {winner.id} for {target}")
            continue
        names = ", ".join(f"{spec.id} ({spec.mod or spec.source})" for spec in group)
        message = (f"{len(group)} patches rewrite {target}: {names}. Neither is applied. Resolve it by adding "
                   f"`supersedes: [id]` to one patch, or in hlmod.toml: [patches] prefer = {{ \"{target}\" = \"<id>\" }} "
                   f"(or disable one with [patches] disable = [\"<id>\"]).")
        for spec in group:
            results[spec.id] = _result(spec, "conflict", message)
    return survivors, list(results.values())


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


def apply(code: Any, specs: list[PatchSpec]) -> list[PatchResult]:
    """Apply already-resolved patches to `code` in place. Each patch is applied
    independently, so one bad patch never blocks the others."""
    from crashlink.asm import edit_function, function_to_hlasm

    symbols = Symbols(code)
    results = []
    for spec in specs:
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
    if any(result.status == "applied" for result in results) and not code.is_ok():
        raise PatchValidationError("the patched bytecode failed validation: "
                                   + ", ".join(r.id for r in results if r.status == "applied"))
    return results
