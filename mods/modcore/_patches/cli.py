"""Developer tooling for patches: `tools/hlpatch.py`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import cache, import_crashlink, read_config
from .discovery import discover
from . import convert
from .engine import apply_groups, describe_failures, resolve
from .format import PatchFormatError, load_sections
from .symbols import Symbols


def _load_code(crashlink, bytecode: str):
    return crashlink.Bytecode.from_path(bytecode)


def _specs(args) -> list:
    specs, problems = discover(args.mods)
    for extra in args.patch or ():
        try:
            specs.extend(load_sections(Path(extra)))
        except PatchFormatError as error:
            problems.append(str(error))
    for problem in problems:
        print(f"malformed patch: {problem}", file=sys.stderr)
    return specs


def cmd_check(args) -> int:
    """Dry run: resolve and apply every patch to an in-memory copy; write nothing."""
    crashlink = import_crashlink(args.mods)
    active, results = resolve(_specs(args), read_config())
    _, applied = apply_groups(lambda: _load_code(crashlink, args.bytecode), active, diffs=True)
    results += applied
    width = max((len(r.id) for r in results), default=2)
    for result in sorted(results, key=lambda r: (r.file or r.id, r.id)):
        alias = f" ({result.alias})" if result.alias else ""
        print(f"{result.status:<10} {result.id + alias:<{width}}  {result.target}  {result.reason}")
        if result.diff:
            print("\n".join("    " + line for line in result.diff.splitlines()))
        if result.suggest:
            print(f"    add to the header to pin what it matched: {result.suggest}")
    files: dict[str, list] = {}
    for result in results:
        if result.file and result.file != result.id:
            files.setdefault(result.file, []).append(result)
    for file_id, group in files.items():
        mode = "atomic" if group[0].atomic else "independent sections"
        if all(r.ok for r in group):
            print(f"file {file_id}: {mode}, {len(group)} section(s): all ok")
        else:
            print(f"file {file_id}: {mode}, NOT all applied:")
            print("\n".join("    " + line for entry in describe_failures(group) for line in entry.splitlines()))
    return 0 if all(r.ok for r in results) else 1


def cmd_apply(args) -> int:
    crashlink = import_crashlink(args.mods)
    active, results = resolve(_specs(args), read_config())
    code, applied = apply_groups(lambda: _load_code(crashlink, args.bytecode), active)
    results += applied
    for result in sorted(results, key=lambda r: (r.file or r.id, r.id)):
        print(f"{result.status:<10} {result.id}  {result.reason}")
    if any(r.status == "applied" for r in results):
        Path(args.output).write_bytes(code.serialise())
        print(f"wrote {args.output}")
    return 0 if all(r.ok for r in results) else 1


def _targets(target: str) -> list[str]:
    """`target` is a function name, or a `.hlpatch` file whose sections' targets are used."""
    path = Path(target)
    if target.endswith(".hlpatch") and path.is_file():
        return list(dict.fromkeys(spec.target for spec in load_sections(path)))
    return [target]


def cmd_fingerprint(args) -> int:
    """Print the `expect:` value for a function and its hlasm, to start a patch from.
    `--emit` prints a ready-to-paste `===` section skeleton instead."""
    crashlink = import_crashlink(args.mods)
    from crashlink.asm import function_to_hlasm
    code = _load_code(crashlink, args.bytecode)
    symbols = Symbols(code)
    for target in _targets(args.target):
        index = symbols.function(target)
        text = function_to_hlasm(code, code.fn(index))
        if args.emit:
            body = text.splitlines()
            start = next((i for i, line in enumerate(body) if line.strip().startswith(".regs")), 0)
            print(f"=== target: {target}")
            print(f"name: {target.rsplit('.', 1)[-1]}")
            print(f"expect: {symbols.fingerprint(text)}")
            print("---")
            print(f"# the original function (f@{index} in this build): replace it with the new body")
            print("\n".join(body[start:]))
            continue
        print(f"target: {target}   (f@{index} in this build)")
        print(f"expect: {symbols.fingerprint(text)}")
        if args.show:
            print("---")
            print(text)
    return 0


def cmd_dump(args) -> int:
    """Print a function's ops with indices and names, to write edit patches against."""
    crashlink = import_crashlink(args.mods)
    from crashlink.asm import function_to_hlasm

    from .edits import FunctionModel
    from .engine import EngineContext
    code = _load_code(crashlink, args.bytecode)
    symbols = Symbols(code)
    for target in _targets(args.target):
        index = symbols.function(target)
        function = code.fn(index)
        model = FunctionModel.parse(function_to_hlasm(code, function))
        context = EngineContext(code, symbols, function)
        print(f"target: {target}   (f@{index} in this build)")
        print(f"expect: {symbols.fingerprint(function_to_hlasm(code, function))}")
        for line in model.pre:
            print(line.rstrip())
        registers = " ".join(f"reg{n}={name}" for name, n in sorted(context.names.items(), key=lambda item: item[1]))
        if registers:
            print(f"    # named registers: {registers}")
        print("    .ops")
        for line in model.listing(True, describe=context.describe):
            print(line)
    return 0


def cmd_split(args) -> int:
    try:
        written = convert.split(Path(args.file), Path(args.output) if args.output else None)
    except PatchFormatError as error:
        print(error, file=sys.stderr)
        return 1
    for path in written:
        print(f"wrote {path}")
    return 0


def cmd_merge(args) -> int:
    try:
        out = convert.merge([Path(f) for f in args.files], args.id, Path(args.output), atomic=not args.no_atomic)
    except PatchFormatError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"wrote {out}")
    return 0


def cmd_reset(args) -> int:
    cache.reset()
    print(f"cleared the launch guard in {cache.cache_dir()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hlpatch", description="hlmod bytecode patch tooling")
    parser.add_argument("--mods", default="mods", help="mods directory to scan for patches/*.hlpatch")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func, summary in (("check", cmd_check, "dry-run all patches against a bytecode file"),
                                ("apply", cmd_apply, "write a patched copy of a bytecode file")):
        p = sub.add_parser(name, help=summary)
        p.add_argument("bytecode")
        p.add_argument("--patch", action="append", help="an extra .hlpatch file")
        if name == "apply":
            p.add_argument("-o", "--output", required=True)
        p.set_defaults(func=func)
    p = sub.add_parser("fingerprint", help="print the expect: value for a function")
    p.add_argument("bytecode")
    p.add_argument("target")
    p.add_argument("--show", action="store_true", help="also print the function as hlasm")
    p.add_argument("--emit", action="store_true", help="print a ready-to-paste `=== target:` section skeleton")
    p.set_defaults(func=cmd_fingerprint)
    p = sub.add_parser("dump", help="print a function's ops with indices, for writing edit patches")
    p.add_argument("bytecode")
    p.add_argument("target")
    p.set_defaults(func=cmd_dump)
    p = sub.add_parser("convert-split", help="split a multi-section .hlpatch into single-target files")
    p.add_argument("file")
    p.add_argument("-o", "--output", help="directory for the new files (default: next to the original)")
    p.set_defaults(func=cmd_split)
    p = sub.add_parser("merge", help="combine single-target .hlpatch files into one multi-section file")
    p.add_argument("files", nargs="+")
    p.add_argument("--id", required=True, help="patch id of the merged file")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--no-atomic", action="store_true", help="write `atomic: false` (sections apply independently)")
    p.set_defaults(func=cmd_merge)
    p = sub.add_parser("reset", help="clear the launch guard / quarantine")
    p.set_defaults(func=cmd_reset)
    args = parser.parse_args(argv)
    return args.func(args)
