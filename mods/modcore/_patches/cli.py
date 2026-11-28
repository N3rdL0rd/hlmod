"""Developer tooling for patches: `tools/hlpatch.py`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import cache, import_crashlink, read_config
from .discovery import discover
from .engine import apply, resolve
from .format import PatchFormatError, load
from .symbols import Symbols


def _load_code(crashlink, bytecode: str):
    return crashlink.Bytecode.from_path(bytecode)


def _specs(args) -> list:
    specs, problems = discover(args.mods)
    for extra in args.patch or ():
        try:
            specs.append(load(Path(extra)))
        except PatchFormatError as error:
            problems.append(str(error))
    for problem in problems:
        print(f"malformed patch: {problem}", file=sys.stderr)
    return specs


def cmd_check(args) -> int:
    """Dry run: resolve and apply every patch to an in-memory copy; write nothing."""
    crashlink = import_crashlink(args.mods)
    active, results = resolve(_specs(args), read_config())
    code = _load_code(crashlink, args.bytecode)
    results += apply(code, active, diffs=True)
    width = max((len(r.id) for r in results), default=2)
    for result in sorted(results, key=lambda r: r.id):
        print(f"{result.status:<10} {result.id:<{width}}  {result.target}  {result.reason}")
        if result.diff:
            print("\n".join("    " + line for line in result.diff.splitlines()))
        if result.suggest:
            print(f"    add to the header to pin what it matched: {result.suggest}")
    return 0 if all(r.ok for r in results) else 1


def cmd_apply(args) -> int:
    crashlink = import_crashlink(args.mods)
    active, results = resolve(_specs(args), read_config())
    code = _load_code(crashlink, args.bytecode)
    results += apply(code, active)
    for result in sorted(results, key=lambda r: r.id):
        print(f"{result.status:<10} {result.id}  {result.reason}")
    if any(r.status == "applied" for r in results):
        Path(args.output).write_bytes(code.serialise())
        print(f"wrote {args.output}")
    return 0 if all(r.ok for r in results) else 1


def cmd_fingerprint(args) -> int:
    """Print the `expect:` value for a function and its hlasm, to start a patch from."""
    crashlink = import_crashlink(args.mods)
    from crashlink.asm import function_to_hlasm
    code = _load_code(crashlink, args.bytecode)
    symbols = Symbols(code)
    index = symbols.function(args.target)
    text = function_to_hlasm(code, code.fn(index))
    print(f"target: {args.target}   (f@{index} in this build)")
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
    index = symbols.function(args.target)
    function = code.fn(index)
    model = FunctionModel.parse(function_to_hlasm(code, function))
    context = EngineContext(code, symbols, function)
    print(f"target: {args.target}   (f@{index} in this build)")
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
    p.set_defaults(func=cmd_fingerprint)
    p = sub.add_parser("dump", help="print a function's ops with indices, for writing edit patches")
    p.add_argument("bytecode")
    p.add_argument("target")
    p.set_defaults(func=cmd_dump)
    p = sub.add_parser("reset", help="clear the launch guard / quarantine")
    p.set_defaults(func=cmd_reset)
    args = parser.parse_args(argv)
    return args.func(args)
