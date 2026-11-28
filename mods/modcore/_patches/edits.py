"""Op-level patches (`mode: edit`): edit a few ops of a function instead of
restating all of it.

    id:        mymod.keep-flag
    target:    pkg.Class.method
    mode:      edit
    expect-ops: [sha1:...]             # hashes of what the steps matched
    ---
    match: Int $r, 5                   # one op; `one` is the default selector
    replace operand 1 with 7
    insert before every Ret $v:
        Call1 _, @fn(pkg.Class.log), $v

This module is pure Python over the hlasm *text* of a function: the parser
(`parse_steps`, no bytecode needed), a label-based model of the op list
(`FunctionModel`: jumps are names, so inserting and deleting never breaks
them; debug positions and `.assigns` are carried along) and the step runner
(`run_patch`). Everything that needs the loaded bytecode (name resolution,
pool lookups, register types) comes through an `EditContext`.

Step syntax (one step per unindented line; indented lines belong to it):

    reg $tmp @prim(i32)                     a new register, appended to .regs
    match [SEL]: <op>                       find ops ...
    match [SEL]:                            ... or a window of consecutive ops
        <op>
        <op>
      replace:  <ops>                       then exactly one action:
      delete
      insert before: <ops>
      insert after:  <ops>
      replace operand [K.]N with VALUE      op K of the window (default 0), operand N
    insert at entry: <ops>                  before the first op (loops do not re-run it)
    insert before|after every <op>: <ops>   for every op matching the pattern
    retarget call [SEL] @fn(a) -> @fn(b)    point calls (any op naming a function) at b
    skip call [SEL] @fn(a) [result V]       replace a call with a constant result

SEL is `one` (default: exactly one match, else an error), `first`, `last`,
`nth K` (1-based) or `all`. An op pattern is `Opcode operand, ...`: `_` matches
any one operand, a trailing `*` any remaining operands, `$name` captures an
operand (the same name again must match the same operand), `Call*` globs
opcodes, a pattern without operands matches any operands. `@fn()`, `@type()`,
`@prim()`, `@native()`, `@global()` and `@reg(name)` (a register by its source
name) are resolved by name. In bodies `$name` is replaced by what it captured
(or the register `reg $name` allocated), and `.label x` labels are renamed so
each insertion gets its own.
"""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from .format import PatchFormatError
from .symbols import SymbolError

SELECTOR_WORDS = r"(?:one|first|last|all|nth\s+\d+)"
_HASHABLE = ("match", "every", "retarget", "skip")
_POSITION = re.compile(r"\s+@(-?\d+:-?\d+)\s*$")
_VARIABLE = re.compile(r"\$([A-Za-z_]\w*)")
_REG = re.compile(r"reg(\d+)$")
_NUMBER = re.compile(r"[+-]?(?:0[xX][0-9a-fA-F]+|\d+)$")
_FLOAT = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$|[+-]?inf$|nan$")
_RANK = {"W": 3, "R": 2, "I": 1}


class EditError(Exception):
    """A step could not be carried out. `step` is the failing `Step`."""

    def __init__(self, message: str, step: "Step | None" = None) -> None:
        super().__init__(message)
        self.step = step


class ConflictError(EditError):
    """A step matched ops that another patch already edited."""


# -- steps and their parser ---------------------------------------------------

@dataclass(frozen=True)
class Selector:
    mode: str = "one"
    n: int = 0

    def describe(self) -> str:
        return f"nth {self.n}" if self.mode == "nth" else self.mode

    def pick(self, found: list, what: str) -> list:
        if not found:
            raise EditError(f"{what} not found")
        if self.mode == "one":
            if len(found) != 1:
                raise EditError(f"{what} matched {len(found)} times but the selector is `one` (the default); "
                                "add `first`, `last`, `nth K` or `all`, or make the pattern more specific")
            return found
        if self.mode == "first":
            return found[:1]
        if self.mode == "last":
            return found[-1:]
        if self.mode == "nth":
            if not 1 <= self.n <= len(found):
                raise EditError(f"{what} matched {len(found)} time(s), fewer than the requested nth {self.n}")
            return [found[self.n - 1]]
        return found


@dataclass(frozen=True)
class Step:
    index: int  # 1-based
    line: int  # 1-based line in the patch file
    text: str  # the step's own words, for messages
    kind: str  # reg | match | entry | every | retarget | skip
    selector: Selector = Selector()
    pattern: tuple[str, ...] = ()
    action: str = ""  # delete | replace | insert-before | insert-after | operand | (every: insert-before/after)
    body: tuple[str, ...] = ()
    args: tuple[str, ...] = ()


def parse_selector(text: str | None) -> Selector:
    if not text:
        return Selector()
    parts = text.split()
    return Selector("nth", int(parts[1])) if parts[0] == "nth" else Selector(parts[0])


def strip_comment(line: str) -> str:
    """`line` without a trailing `# comment` (a `#` inside a string stays)."""
    quote = False
    escaped = False
    for index, char in enumerate(line):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = False
        elif char == '"':
            quote = True
        elif char == "#":
            return line[:index].rstrip()
    return line.rstrip()


def split_operands(text: str) -> list[str]:
    """Split on commas outside strings and brackets."""
    out: list[str] = []
    depth, quote, escaped, start = 0, False, False, 0
    for index, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = False
        elif char == '"':
            quote = True
        elif char in "[(":
            depth += 1
        elif char in "])":
            depth -= 1
        elif char == "," and depth == 0:
            out.append(text[start:index].strip())
            start = index + 1
    tail = text[start:].strip()
    if tail or out:
        out.append(tail)
    return out


_HEADS = (
    ("reg", re.compile(r"reg\s+\$(\w+)\s+(\S.*)$")),
    ("match", re.compile(rf"match(?:\s+(?P<sel>{SELECTOR_WORDS}))?\s*:\s*(?P<pat>.*)$")),
    ("entry", re.compile(r"insert\s+at\s+entry\s*:?$")),
    ("every", re.compile(r"insert\s+(?P<where>before|after)\s+every\s+(?P<pat>.+?)\s*:?$")),
    ("insert", re.compile(r"insert\s+(?P<where>before|after)\s*:?$")),
    ("operand", re.compile(r"replace\s+operand\s+(?:(?P<k>\d+)\.)?(?P<n>\d+)\s+with\s+(?P<value>\S.*)$")),
    ("replace", re.compile(r"replace\s*:?$")),
    ("delete", re.compile(r"delete$")),
    ("retarget", re.compile(rf"retarget\s+call(?:\s+(?P<sel>{SELECTOR_WORDS}))?\s+(?P<a>\S.*?)\s*->\s*(?P<b>\S.*)$")),
    ("skip", re.compile(rf"skip\s+call(?:\s+(?P<sel>{SELECTOR_WORDS}))?\s+(?P<fn>@\w+\([^()]*\)|\S+)"
                        r"(?:\s+result\s+(?P<result>\S.*))?$")),
)
_ACTIONS = ("insert", "operand", "replace", "delete")


def parse_steps(body: str, source: str, first_line: int = 1) -> list[Step]:
    """Parse an edit body. Raises PatchFormatError naming file and line."""
    items: list[tuple[int, int, str]] = []  # (line, indent, text)
    for offset, raw in enumerate(body.splitlines()):
        text = strip_comment(raw.expandtabs(4))
        if text.strip():
            items.append((first_line + offset, len(text) - len(text.lstrip()), text.strip()))
    if not items:
        raise PatchFormatError(f"{source}: the edit body has no steps")
    base = min(indent for _, indent, _ in items)
    groups: list[tuple[int, str, list[str]]] = []
    for line, indent, text in items:
        if indent == base:
            groups.append((line, text, []))
        else:
            groups[-1][2].append(text)

    def fail(line: int, message: str):
        raise PatchFormatError(f"{source}:{line}: {message}")

    steps: list[Step] = []
    position = 0
    while position < len(groups):
        line, text, subs = groups[position]
        position += 1
        kind, match = next(((name, m) for name, regex in _HEADS if (m := regex.match(text))), (None, None))
        if kind is None:
            fail(line, f"not an edit step: {text!r} (expected match / reg / insert / retarget call / skip call; "
                       "see docs/bytecode-patches.md)")
        number = len(steps) + 1
        if kind in _ACTIONS:
            fail(line, f"`{text}` needs a `match` step before it")
        if kind == "reg":
            if subs:
                fail(line, "a `reg` step takes no body")
            steps.append(Step(number, line, text, "reg", args=(match.group(1), match.group(2).strip())))
        elif kind == "entry":
            steps.append(Step(number, line, text, "entry", action="insert-before", body=tuple(subs)))
        elif kind == "every":
            pattern = match.group("pat")
            steps.append(Step(number, line, text, "every", Selector("all"), (pattern,),
                              f"insert-{match.group('where')}", tuple(subs)))
        elif kind == "retarget":
            if subs:
                fail(line, "a `retarget call` step takes no body")
            steps.append(Step(number, line, text, "retarget", parse_selector(match.group("sel")),
                              args=(match.group("a").strip(), match.group("b").strip())))
        elif kind == "skip":
            if subs:
                fail(line, "a `skip call` step takes no body")
            steps.append(Step(number, line, text, "skip", parse_selector(match.group("sel")),
                              args=(match.group("fn"), (match.group("result") or "").strip())))
        else:  # match
            pattern = ([match.group("pat")] if match.group("pat") else []) + subs
            if match.group("pat") and subs:
                fail(line, "a `match` is either one op on its line or a window of indented ops, not both")
            if not pattern:
                fail(line, "`match` needs an op pattern")
            if position >= len(groups):
                fail(line, "`match` needs an action after it (replace / delete / insert before / insert after / "
                           "replace operand)")
            aline, atext, abody = groups[position]
            position += 1
            akind, amatch = next(((name, m) for name, regex in _HEADS if (m := regex.match(atext))), (None, None))
            if akind not in _ACTIONS:
                fail(aline, f"expected an action for the `match` on line {line} (replace / delete / insert before / "
                            f"insert after / replace operand), got {atext!r}")
            selector = parse_selector(match.group("sel"))
            full = f"{text}  ->  {atext}"
            if akind == "operand":
                if abody:
                    fail(aline, "`replace operand` takes no body")
                steps.append(Step(number, line, full, "match", selector, tuple(pattern), "operand", (),
                                  (amatch.group("k") or "0", amatch.group("n"), amatch.group("value").strip())))
            elif akind == "delete":
                if abody:
                    fail(aline, "`delete` takes no body")
                steps.append(Step(number, line, full, "match", selector, tuple(pattern), "delete"))
            elif akind == "replace":
                steps.append(Step(number, line, full, "match", selector, tuple(pattern), "replace", tuple(abody)))
            else:
                steps.append(Step(number, line, full, "match", selector, tuple(pattern),
                                  f"insert-{amatch.group('where')}", tuple(abody)))
    return steps


# -- context: everything that needs the loaded bytecode --------------------------

class EditContext:
    """What the runner needs from the bytecode. This base class is the
    bytecode-free identity version (unit tests); the engine subclasses it."""

    def resolve(self, text: str) -> str:
        """Replace `@fn(...)`-style references by indices."""
        return text

    def normalize(self, token: str) -> str:
        """A canonical spelling of an operand, for comparing (pool entries by value)."""
        return normalize_literal(token)

    def canonical(self, token: str) -> str:
        """An operand with indices replaced by names, for hashing across builds."""
        return self.normalize(token)

    def describe(self, text: str) -> str:
        """An op's text for messages (indices annotated with names)."""
        return text

    def type_kind(self, type_token: str) -> str:
        """`i32`, `bool`, `void`, `obj`, ... for a `t@N` token."""
        return "?"


def normalize_literal(token: str) -> str:
    if _NUMBER.match(token):
        return str(int(token, 0))
    if _FLOAT.match(token) and not token.startswith("t@"):
        return repr(float(token))
    return token


def opcode_table() -> dict[str, dict[str, str]]:
    from crashlink.opcodes import opcodes
    return opcodes


def operand_kinds(name: str) -> list[str]:
    table = opcode_table()
    return list(table[name].values()) if name in table else []


# -- the model -----------------------------------------------------------------

class Op:
    __slots__ = ("name", "operands", "pos", "labels", "uid", "owner", "raw")

    def __init__(self, name: str, operands: list[str], pos: str | None = None, uid: int = -1,
                 owner: str | None = None, raw: str | None = None) -> None:
        self.name, self.operands, self.pos, self.uid, self.owner, self.raw = name, operands, pos, uid, owner, raw
        self.labels: list[str] = []

    def text(self) -> str:
        if self.raw is not None:
            return self.raw
        return f"{self.name} {', '.join(self.operands)}" if self.operands else self.name

    def copy(self) -> "Op":
        op = Op(self.name, list(self.operands), self.pos, self.uid, self.owner, self.raw)
        op.labels = list(self.labels)
        return op


class FunctionModel:
    """One function as hlasm text split into header, ops and labels."""

    def __init__(self) -> None:
        self.first = ""  # the `.f@N  # name` line
        self.pre: list[str] = []  # header lines (`.type`, `.regs`) before `.assigns` / `.ops`
        self.regs_line = -1  # index in `pre`
        self.regs: list[str] = []  # type tokens
        self.assigns: list[tuple[str, int]] = []
        self.ops: list[Op] = []
        self.tail: list[str] = []  # labels after the last op
        self.debug = False
        self.norig = 0
        self.next_uid = 0
        self.next_label = 0

    # -- parsing ----------------------------------------------------------

    @classmethod
    def parse(cls, text: str) -> "FunctionModel":
        model = cls()
        lines = text.splitlines()
        model.first = lines[0]
        section = "pre"
        pending: list[str] = []
        current: str | None = None
        for line in lines[1:]:
            stripped = line.strip()
            if not stripped:
                continue
            if section != "ops":
                if stripped == ".ops":
                    section = "ops"
                elif stripped == ".assigns":
                    section = "assigns"
                elif section == "assigns":
                    name, _, number = stripped.rpartition(" ")
                    model.assigns.append((name, int(number)))
                else:
                    if stripped.startswith(".regs"):
                        model.regs_line = len(model.pre)
                        model.regs = stripped.split()[1:]
                    model.pre.append(line)
                continue
            if stripped.startswith(".label "):
                pending.append(stripped.split(None, 1)[1].strip())
                continue
            position = _POSITION.search(stripped)
            if position:
                current = position.group(1)
                model.debug = True
                stripped = stripped[:position.start()]
            name, _, rest = stripped.partition(" ")
            if name in opcode_table():
                op = Op(name, split_operands(rest), current, model.next_uid)
            else:  # raw assembler lines (AsmByte, X86 ...): kept verbatim
                op = Op(name, [], current, model.next_uid, raw=stripped)
            model.next_uid += 1
            op.labels, pending = pending, []
            model.ops.append(op)
        model.tail = pending
        model.norig = len(model.ops)
        return model

    def clone(self) -> "FunctionModel":
        other = FunctionModel()
        other.__dict__.update(self.__dict__)
        other.pre, other.regs, other.assigns, other.tail = list(self.pre), list(self.regs), list(self.assigns), list(self.tail)
        other.ops = [op.copy() for op in self.ops]
        return other

    # -- emission ---------------------------------------------------------

    def to_text(self) -> str:
        out = [self.first]
        for index, line in enumerate(self.pre):
            out.append(("    .regs " + " ".join(self.regs)).rstrip() if index == self.regs_line else line)
        if self.assigns:
            out.append("    .assigns")
            index_of = {op.uid: i for i, op in enumerate(self.ops)}
            for name, pos in self.assigns:
                out.append(f"        {name} {self._assign_position(pos, index_of)}")
        out.append("    .ops")
        current = None
        for op in self.ops:
            out.extend(f"        .label {label}" for label in op.labels)
            text = op.text()
            if self.debug and op.pos is not None and op.pos != current:
                current = op.pos
                text += f"  @{op.pos}"
            out.append("        " + text)
        out.extend(f"        .label {label}" for label in self.tail)
        return "\n".join(out) + "\n"

    def _assign_position(self, pos: int, index_of: dict[int, int]) -> int:
        """Assign positions are 1 + the index of the assigning op; follow that op."""
        if pos <= 0 or pos - 1 >= self.norig:
            return pos
        uid = pos - 1
        while uid < self.norig:
            if uid in index_of:
                return index_of[uid] + (1 if uid == pos - 1 else 0)
            uid += 1
        return len(self.ops)

    def listing(self, indices: bool = True, describe=None) -> list[str]:
        """Ops (with labels) as display lines, without debug positions."""
        out = []
        for index, op in enumerate(self.ops):
            out.extend(f"      .label {label}" for label in op.labels)
            text = op.text()
            if describe is not None:
                text = describe(text)
            out.append(f"{index:5d}  {text}" if indices else f"  {text}")
        out.extend(f"      .label {label}" for label in self.tail)
        return out

    # -- queries ------------------------------------------------------------

    def label_positions(self) -> dict[str, int]:
        positions: dict[str, int] = {}
        for index, op in enumerate(self.ops):
            for label in op.labels:
                positions[label] = index
        for label in self.tail:
            positions[label] = len(self.ops)
        return positions

    def check_labels(self) -> None:
        seen: set[str] = set()
        for label in [label for op in self.ops for label in op.labels] + self.tail:
            if label in seen:
                raise EditError(f"label {label} is defined twice")
            seen.add(label)
        for op in self.ops:
            for slot in jump_slots(op):
                for token in _flat(op.operands[slot]):
                    if not _NUMBER.match(token) and token not in seen:
                        raise EditError(f"`{op.text()}` jumps to {token}, which is not a label of this function "
                                        "(use a `.label` inside the same body, or an existing Lnn label)")

    def add_register(self, type_token: str) -> int:
        self.regs.append(type_token)
        return len(self.regs) - 1

    def fresh_label(self, name: str) -> str:
        self.next_label += 1
        return f"E{self.next_label}.{name}"

    # -- primitive edits ------------------------------------------------------

    def replace_window(self, start: int, end: int, new_ops: list[Op]) -> None:
        """Swap ops[start:end] for `new_ops`. Jumps to the first replaced op land on the
        first new op; a jump into the middle of a window is refused."""
        interior = [label for op in self.ops[start + 1:end] for label in op.labels]
        if interior:
            raise EditError(f"the jump target {interior[0]} lies inside the matched window "
                            f"(ops {start}-{end - 1}); match fewer ops so jumps cannot land in the middle")
        moved = self.ops[start].labels
        if new_ops:
            new_ops[0].labels = moved + new_ops[0].labels
        elif end < len(self.ops):
            self.ops[end].labels = moved + self.ops[end].labels
        else:
            self.tail = moved + self.tail
        self.ops[start:end] = new_ops

    def insert_before(self, index: int, new_ops: list[Op]) -> None:
        """Insert before op `index`; jumps that went to that op now run the new ops first."""
        if not new_ops:
            return
        new_ops[0].labels = self.ops[index].labels + new_ops[0].labels
        self.ops[index].labels = []
        self.ops[index:index] = new_ops

    def insert_at(self, index: int, new_ops: list[Op]) -> None:
        """Insert at `index`, leaving labels where they are (jumps to the next op skip the new ops)."""
        self.ops[index:index] = new_ops


def jump_slots(op: Op) -> list[int]:
    return [i for i, kind in enumerate(operand_kinds(op.name))
            if kind in ("JumpOffset", "JumpOffsets") and i < len(op.operands)]


def _flat(token: str) -> list[str]:
    token = token.strip()
    if token.startswith("["):
        return [part for part in split_operands(token[1:-1]) if part]
    return [token]


def hash_text(lines: list[str]) -> str:
    return "sha1:" + hashlib.sha1("\n".join(lines).encode("utf-8")).hexdigest()


# -- pattern matching ---------------------------------------------------------------

@dataclass
class Pattern:
    name: str
    operands: list[str] | None  # None: any operands


def parse_pattern(text: str) -> Pattern:
    name, _, rest = text.strip().partition(" ")
    return Pattern(name, split_operands(rest) if rest.strip() else None)


@dataclass
class Outcome:
    claims: dict[int, str] = field(default_factory=dict)  # original op uid -> W (written) | R (matched) | I (insert anchor)
    hashes: list[str] = field(default_factory=list)  # one per hashable step
    windows: list[list[str]] = field(default_factory=list)  # the matched ops, per hashable step


class _Runner:
    def __init__(self, model: FunctionModel, spec: Any, ctx: EditContext) -> None:
        self.model, self.spec, self.ctx = model, spec, ctx
        self.owner = spec.id
        self.regs: dict[str, str] = {}  # `reg $name` -> regN
        self.outcome = Outcome()

    # -- helpers -------------------------------------------------------------------

    def resolve(self, text: str) -> str:
        try:
            return self.ctx.resolve(text)
        except SymbolError as error:
            raise EditError(re.sub(r"^line \d+: ", "", str(error))) from None

    def subst(self, text: str, caps: dict[str, str]) -> str:
        """Replace `$name` outside string literals."""
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name in self.regs:
                return self.regs[name]
            if name in caps:
                return caps[name]
            raise EditError(f"unknown variable ${name}: it is neither captured by the match nor declared with `reg`")
        parts = re.split(r'("(?:[^"\\]|\\.)*")', text)
        return "".join(part if index % 2 else _VARIABLE.sub(replace, part) for index, part in enumerate(parts))

    def new_ops(self, lines: tuple[str, ...], caps: dict[str, str], pos: str | None) -> list[Op]:
        """Parse a body of ops, renaming its labels so they are unique."""
        table = opcode_table()
        rename: dict[str, str] = {}
        pending: list[str] = []
        names = {line.split(None, 1)[1].strip() for line in lines if line.strip().startswith(".label ")}
        for name in names:
            rename[name] = self.model.fresh_label(name)
        ops: list[Op] = []
        for raw in lines:
            line = raw.strip()
            if line.startswith(".label "):
                pending.append(rename[line.split(None, 1)[1].strip()])
                continue
            line = self.subst(self.resolve(line), caps)
            position = _POSITION.search(line)
            op_pos = pos
            if position:
                op_pos, line = position.group(1), line[:position.start()]
            name, _, rest = line.partition(" ")
            if name not in table:
                raise EditError(f"unknown opcode {name!r} in `{raw.strip()}`")
            operands = split_operands(rest)
            if len(operands) != len(table[name]):
                raise EditError(f"{name} takes {len(table[name])} operand(s) ({', '.join(table[name])}), "
                                f"got {len(operands)} in `{raw.strip()}`")
            op = Op(name, operands, op_pos, self.model.next_uid, self.owner)
            self.model.next_uid += 1
            for slot in jump_slots(op):
                token = operands[slot].strip()
                if token.startswith("["):
                    operands[slot] = "[" + ", ".join(rename.get(t, t) for t in _flat(token)) + "]"
                else:
                    operands[slot] = rename.get(token, token)
            op.labels, pending = pending, []
            ops.append(op)
        if pending:  # a label after the last op of a body: belongs to whatever follows
            raise EditError(f"the label {pending[0].split('.', 1)[1]} at the end of a body has no op after it")
        return ops

    def claim(self, ops: list[Op], mode: str) -> None:
        for op in ops:
            if op.owner is not None and op.owner != self.owner:
                raise ConflictError(f"matched `{op.text()}`, which patch {op.owner} created or edited")
            if 0 <= op.uid < self.model.norig and _RANK[mode] > _RANK.get(self.outcome.claims.get(op.uid, ""), 0):
                self.outcome.claims[op.uid] = mode

    def record(self, step: Step, windows: list[list[Op]]) -> None:
        lines = []
        for window in windows:
            positions = self.model.label_positions()
            for op in window:
                lines.append(self.canonical_op(op, positions))
            lines.append("--")
        digest = hash_text(lines)
        index = len(self.outcome.hashes)
        self.outcome.hashes.append(digest)
        self.outcome.windows.append([op.text() for window in windows for op in window])
        expected = self.spec.expect_ops
        if expected and expected[index] != digest:
            shown = "; ".join(self.ctx.describe(op.text()) for window in windows[:3] for op in window)
            raise EditError(f"the matched region changed: this step matched `{shown}`, whose hash is {digest} but "
                            f"expect-ops #{index + 1} pins {expected[index]}. The game changed these ops (or the "
                            "pattern now matches different ones); re-check the patch against this build, then "
                            "update expect-ops (`tools/hlpatch.py check` prints the new value).")

    def canonical_op(self, op: Op, positions: dict[str, int]) -> str:
        if op.raw is not None:
            return op.raw
        here = self.model.ops.index(op) if op in self.model.ops else -1
        slots = set(jump_slots(op))
        parts = []
        for index, token in enumerate(op.operands):
            if index in slots:
                parts.append("[" + ", ".join(self._relative(t, positions, here) for t in _flat(token)) + "]"
                             if token.strip().startswith("[") else self._relative(token.strip(), positions, here))
            else:
                parts.append(self.ctx.canonical(token))
        return f"{op.name} {', '.join(parts)}"

    @staticmethod
    def _relative(token: str, positions: dict[str, int], here: int) -> str:
        return f"J{positions[token] - here}" if token in positions and here >= 0 else token

    # -- matching --------------------------------------------------------------------

    def match_token(self, pattern: str, actual: str, caps: dict[str, str]) -> bool:
        pattern = pattern.strip()
        actual = actual.strip()
        if pattern == "_":
            return True
        variable = re.fullmatch(r"\$([A-Za-z_]\w*)", pattern)
        if variable:
            name = variable.group(1)
            if name in self.regs:
                return actual == self.regs[name]
            if name in caps:
                return self.ctx.normalize(caps[name]) == self.ctx.normalize(actual)
            caps[name] = actual
            return True
        if pattern.startswith("["):
            if not actual.startswith("["):
                return False
            want, have = split_operands(pattern[1:-1]), split_operands(actual[1:-1])
            return self.match_list(want, have, caps)
        return self.ctx.normalize(pattern) == self.ctx.normalize(actual)

    def match_list(self, want: list[str], have: list[str], caps: dict[str, str]) -> bool:
        if want and want[-1] == "*":
            return len(have) >= len(want) - 1 and all(self.match_token(w, h, caps) for w, h in zip(want[:-1], have))
        return len(want) == len(have) and all(self.match_token(w, h, caps) for w, h in zip(want, have))

    def match_op(self, pattern: Pattern, op: Op, caps: dict[str, str]) -> bool:
        if pattern.name != "_" and not fnmatch.fnmatchcase(op.name, pattern.name):
            return False
        return pattern.operands is None or self.match_list(pattern.operands, op.operands, caps)

    def find_windows(self, lines: tuple[str, ...]) -> list[tuple[int, int, dict[str, str]]]:
        patterns = [parse_pattern(self.resolve(line)) for line in lines]
        ops, width = self.model.ops, len(patterns)
        found, index = [], 0
        while index <= len(ops) - width:
            caps: dict[str, str] = {}
            if all(self.match_op(pattern, ops[index + k], caps) for k, pattern in enumerate(patterns)):
                found.append((index, width, caps))
                index += width
            else:
                index += 1
        return found

    def not_found(self, lines: tuple[str, ...]) -> str:
        """The failure text for a pattern with no match: the closest ops of the function."""
        pattern = self.resolve(lines[0]).strip()
        scored = sorted(
            ((difflib.SequenceMatcher(None, pattern, op.text()).ratio() + (0.3 if pattern.split()[0] == op.name else 0), i, op)
             for i, op in enumerate(self.model.ops)), key=lambda item: -item[0])[:3]
        near = "; ".join(f"op {i}: `{self.ctx.describe(op.text())}`" for _, i, op in scored)
        return f"pattern `{pattern}` not found. Closest ops in this function: {near or 'none'}"

    # -- steps -------------------------------------------------------------------------

    def run(self) -> Outcome:
        steps = self.spec.steps
        hashable = sum(1 for step in steps if step.kind in _HASHABLE)
        if self.spec.expect_ops and len(self.spec.expect_ops) != hashable:
            raise EditError(f"expect-ops lists {len(self.spec.expect_ops)} hash(es) but the patch has {hashable} "
                            "step(s) that match ops (one hash per match / insert-every / retarget / skip step)")
        for step in steps:
            try:
                getattr(self, f"step_{step.kind}")(step)
                self.model.check_labels()
            except EditError as error:
                if error.step is None:
                    error.step = step
                raise
        return self.outcome

    def step_reg(self, step: Step) -> None:
        name, type_text = step.args
        if name in self.regs:
            raise EditError(f"register ${name} is declared twice")
        token = self.resolve(type_text).strip()
        if not re.fullmatch(r"t@\d+", token):
            raise EditError(f"`reg ${name}` needs a type: @prim(i32), @type(pkg.Class), or t@N; got {type_text!r}")
        self.regs[name] = f"reg{self.model.add_register(token)}"

    def step_match(self, step: Step) -> None:
        found = self.find_windows(step.pattern)
        if not found:
            raise EditError(self.not_found(step.pattern))
        what = f"pattern `{step.pattern[0].strip()}`" + (f" (+{len(step.pattern) - 1} more op(s))" if len(step.pattern) > 1 else "")
        picked = step.selector.pick(found, what)
        self.apply_occurrences(step, [(start, width, caps) for start, width, caps in picked])

    def step_every(self, step: Step) -> None:
        found = self.find_windows(step.pattern)
        if not found:
            raise EditError(self.not_found(step.pattern))
        self.apply_occurrences(step, found)

    def apply_occurrences(self, step: Step, occurrences: list[tuple[int, int, dict[str, str]]]) -> None:
        ops = self.model.ops
        windows = [ops[start:start + width] for start, width, _ in occurrences]
        self.record(step, windows)
        inserting = step.action.startswith("insert-")
        for window in windows:
            if inserting:
                anchor = window[0] if step.action == "insert-before" else window[-1]
                self.claim([op for op in window if op is not anchor], "R")
                self.claim([anchor], "I")
            else:
                self.claim(window, "W")
        for start, width, caps in sorted(occurrences, key=lambda item: -item[0]):
            window = ops[start:start + width]
            pos = window[0].pos
            action = step.action
            if action == "delete":
                self.model.replace_window(start, start + width, [])
            elif action == "replace":
                self.model.replace_window(start, start + width, self.new_ops(step.body, caps, pos))
            elif action == "insert-before":
                self.model.insert_before(start, self.new_ops(step.body, caps, pos))
            elif action == "insert-after":
                end = start + width
                new = self.new_ops(step.body, caps, window[-1].pos)
                self.model.insert_at(end, new)
            elif action == "operand":
                self.set_operand(step, window, caps)
            else:  # entry handled elsewhere
                raise EditError(f"internal: unknown action {action}")

    def step_entry(self, step: Step) -> None:
        ops = self.model.ops
        if not ops:
            raise EditError("the function has no ops")
        self.claim([ops[0]], "I")
        self.model.insert_at(0, self.new_ops(step.body, {}, ops[0].pos))

    def set_operand(self, step: Step, window: list[Op], caps: dict[str, str]) -> None:
        k, n, value = int(step.args[0]), int(step.args[1]), step.args[2]
        if k >= len(window):
            raise EditError(f"`replace operand {k}.{n}`: the window has only {len(window)} op(s)")
        op = window[k]
        if n >= len(op.operands):
            raise EditError(f"`replace operand {k}.{n}`: `{op.text()}` has {len(op.operands)} operand(s)")
        if n in jump_slots(op):
            raise EditError(f"operand {n} of {op.name} is a jump target; replace the op instead")
        op.operands[n] = self.subst(self.resolve(value), caps).strip()
        op.owner = self.owner

    # -- call steps ------------------------------------------------------------------------

    def _function_token(self, text: str) -> str:
        token = self.resolve(text).strip()
        if not re.fullmatch(r"f@\d+", token):
            raise EditError(f"expected @fn(name) or @native(lib, name), got {text!r}")
        return token

    def _referencing(self, token: str, only_calls: bool) -> list[tuple[int, int, dict[str, str]]]:
        found = []
        for index, op in enumerate(self.model.ops):
            if only_calls and not op.name.startswith("Call"):
                continue
            kinds = operand_kinds(op.name)
            if any(kind == "RefFun" and self.ctx.normalize(operand) == token for kind, operand in zip(kinds, op.operands)):
                found.append((index, 1, {}))
        return found

    def step_retarget(self, step: Step) -> None:
        old, new = self._function_token(step.args[0]), self._function_token(step.args[1])
        found = self._referencing(old, only_calls=False)
        if not found:
            raise EditError(f"no op refers to {step.args[0]}. " + self._function_hint(step.args[0]))
        picked = step.selector.pick(found, f"`{step.args[0]}`")
        self.record(step, [self.model.ops[i:i + 1] for i, _, _ in picked])
        for index, _, _ in picked:
            op = self.model.ops[index]
            self.claim([op], "W")
            for slot, kind in enumerate(operand_kinds(op.name)):
                if kind == "RefFun" and self.ctx.normalize(op.operands[slot]) == old:
                    op.operands[slot] = new
            op.owner = self.owner

    def _function_hint(self, name: str) -> str:
        calls = sorted({self.ctx.describe(op.text()) for op in self.model.ops if op.name.startswith("Call")})[:4]
        return "Calls in this function: " + ("; ".join(f"`{c}`" for c in calls) or "none")

    def step_skip(self, step: Step) -> None:
        target = self._function_token(step.args[0])
        result = step.args[1]
        found = self._referencing(target, only_calls=True)
        if not found:
            raise EditError(f"no call to {step.args[0]}. " + self._function_hint(step.args[0]))
        picked = step.selector.pick(found, f"the call to `{step.args[0]}`")
        self.record(step, [self.model.ops[i:i + 1] for i, _, _ in picked])
        for index, _, _ in picked:
            self.claim([self.model.ops[index]], "W")
        for index, _, _ in sorted(picked, key=lambda item: -item[0]):
            op = self.model.ops[index]
            replacement = self.default_result(op, result)
            self.model.replace_window(index, index + 1, replacement)

    def default_result(self, op: Op, result: str) -> list[Op]:
        dst = op.operands[0].strip()
        match = _REG.match(dst)
        if not match or int(match.group(1)) >= len(self.model.regs):
            raise EditError(f"cannot find the result register of `{op.text()}`")
        kind = self.ctx.type_kind(self.model.regs[int(match.group(1))])
        result = self.resolve(result).strip()
        if kind == "void":
            if result:
                raise EditError(f"`{op.text()}` returns void; `result {result}` makes no sense")
            return []
        if kind in ("u8", "u16", "i32"):
            line = f"Int {dst}, {result or 0}"
        elif kind in ("f32", "f64"):
            line = f"Float {dst}, {result or '0.0'}"
        elif kind == "bool":
            line = f"Bool {dst}, {result or 'false'}"
        elif kind == "i64":
            raise EditError(f"cannot synthesise a constant for the i64 result of `{op.text()}`; use `replace`")
        else:
            if result not in ("", "null"):
                raise EditError(f"the result of `{op.text()}` is a {kind}; only `result null` (the default) is possible")
            line = f"Null {dst}"
        new = self.new_ops((line,), {}, op.pos)
        return new


def run_patch(model: FunctionModel, spec: Any, ctx: EditContext) -> Outcome:
    """Run an edit patch's steps on `model` (mutating it). Raises `EditError`."""
    return _Runner(model, spec, ctx).run()


def overlaps(first: Outcome, second: Outcome) -> list[tuple[int, str, str]]:
    """Original ops both patches claim, where at least one of them writes: (uid, mode, mode)."""
    return [(uid, mode, second.claims[uid]) for uid, mode in sorted(first.claims.items())
            if uid in second.claims and "W" in (mode, second.claims[uid])]
