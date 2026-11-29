"""`pack`, `install-mod`, `list-mods` and `remove-mod` subcommands."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from . import registry
from .installer import read_runtime_version
from .modinstall import ModInstallError, install_mod, list_mods, remove_mod
from .pack import PackError, pack
from .registry import Install


class SelectionError(Exception):
    """No single target install could be chosen; the message says why."""


def _pick_install(selector: str | None, *, required: bool) -> Install | None:
    """The target install: `selector` (index, path or substring), else the only registered one.
    With `required=False` a missing or ambiguous default yields None instead of an error."""
    installs = registry.list_installs()
    if selector:
        try:
            return registry.find_install(selector, installs)
        except LookupError as error:
            raise SelectionError(str(error)) from None
    if len(installs) == 1:
        return installs[0]
    if not required:
        return None
    if not installs:
        raise SelectionError("no hlmod installs are registered. Run `hlmod-sdk install` first.")
    raise SelectionError("multiple hlmod installs are registered; pick one with --install:\n" + "\n".join(
        f"  {index}. {candidate.path}" for index, candidate in enumerate(installs, start=1)))


def _with_install(function: Callable[[argparse.Namespace, Install], int]) -> Callable[[argparse.Namespace], int]:
    def command(args: argparse.Namespace) -> int:
        try:
            target = _pick_install(args.install, required=True)
        except SelectionError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        assert target is not None
        return function(args, target)
    return command


def cmd_pack(args: argparse.Namespace) -> int:
    try:
        target = _pick_install(args.install, required=False)
    except SelectionError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    try:
        result = pack(args.directory, args.output, mod=args.mod, pak=args.pak, strip=args.strip,
                      builds=args.build or [], mods_dir=target.mods_dir if target else None)
    except PackError as error:
        print(f"error: cannot pack {args.directory}: {len(error.problems)} problem(s):", file=sys.stderr)
        for problem in error.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    manifest = result.manifest
    print(f"Packed {manifest['id']} {manifest['version']} ({len(manifest['files'])} files) into {result.path}")
    if args.install_after:
        install_args = argparse.Namespace(source=result.path, install=args.install, force=args.force,
                                          hlmod_version=args.hlmod_version)
        return cmd_install_mod(install_args)
    return 0


def install_hlmod_version(explicit: str | None, target: Install) -> str | None:
    """The hlmod version to check requirements against: `--hlmod-version`, else what the install's own
    runtime reports, else the version recorded at install time, else None (`hlmod>=` is then unchecked)."""
    return explicit or read_runtime_version(target.path) or target.hlmod_version


@_with_install
def cmd_install_mod(args: argparse.Namespace, target: Install) -> int:
    try:
        result = install_mod(args.source, target.mods_dir, force=args.force,
                             hlmod_version=install_hlmod_version(args.hlmod_version, target))
    except ModInstallError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for note in result.notes:
        print(f"note: {note}", file=sys.stderr)
    action = f"Updated {result.mod_id} {result.replaced} -> {result.version}" if result.replaced \
        else f"Installed {result.mod_id} {result.version}"
    print(f"{action} in {target.mods_dir} ({result.path.name})")
    return 0


@_with_install
def cmd_list_mods(args: argparse.Namespace, target: Install) -> int:
    try:
        rows = list_mods(target.mods_dir)
    except ModInstallError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except FileNotFoundError:
        print(f"error: {target.mods_dir} does not exist", file=sys.stderr)
        return 1
    if not rows:
        print(f"No mods in {target.mods_dir}.")
        return 0
    print(f"Mods in {target.mods_dir}:")
    for row in rows:
        origin = f"hlmod-sdk {row.installed_at} from {row.source}" if row.managed else "not installed by hlmod-sdk"
        print(f"  {row.mod_id} {row.version}  [{row.path}]  {origin}")
    return 0


@_with_install
def cmd_remove_mod(args: argparse.Namespace, target: Install) -> int:
    try:
        removed = remove_mod(target.mods_dir, args.mod_id, force=args.force)
    except ModInstallError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Removed {args.mod_id} ({Path(removed).name}) from {target.mods_dir}")
    return 0


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    selector_help = "Target install: index from `list`, exact path, or a path substring"

    pack_parser = subparsers.add_parser("pack", help="Validate a mod project and package it as <id>-<version>.hlmod.zip")
    pack_parser.add_argument("directory", type=Path, nargs="?", default=Path("."), help="Mod project directory (default: .)")
    pack_parser.add_argument("-o", "--output", type=Path, help="Output archive (default: ./<id>-<version>.hlmod.zip)")
    pack_parser.add_argument("--mod", help="Which mod to pack when the directory holds several")
    pack_parser.add_argument("--pak", action="store_true",
                             help="Also build <id>/res.pak from <id>/assets (size-limited to what the game can load)")
    pack_parser.add_argument("--strip", action="store_true", help="Leave out __pycache__, .pyc and editor files instead of failing")
    pack_parser.add_argument("--build", action="append", metavar="SHA256",
                             help="A game bytecode sha256 the mod supports (repeatable)")
    pack_parser.add_argument("--install", help=selector_help + " (where hlmod's patch/pak code is read from when no checkout is found)")
    pack_parser.add_argument("--install-after", action="store_true",
                             help="Install the packed archive into --install (or the only registered install) afterwards")
    pack_parser.add_argument("--force", action="store_true", help="With --install-after: replace a different installed version")
    pack_parser.add_argument("--hlmod-version", help="With --install-after: the install's hlmod version, to check `hlmod>=...` (default: read from the install)")
    pack_parser.set_defaults(func=cmd_pack)

    install_parser = subparsers.add_parser("install-mod", help="Install a packed mod (archive, unpacked archive or project dir)")
    install_parser.add_argument("source", type=Path, help="A .hlmod.zip archive, or a directory")
    install_parser.add_argument("--install", help=selector_help)
    install_parser.add_argument("--force", action="store_true", help="Replace an installed mod of a different version")
    install_parser.add_argument("--hlmod-version", help="The install's hlmod version for `hlmod>=...` requirements (default: read from the install)")
    install_parser.set_defaults(func=cmd_install_mod)

    list_parser = subparsers.add_parser("list-mods", help="List the mods in an install's mods/ directory")
    list_parser.add_argument("--install", help=selector_help)
    list_parser.set_defaults(func=cmd_list_mods)

    remove_parser = subparsers.add_parser("remove-mod", help="Remove a mod installed with install-mod")
    remove_parser.add_argument("mod_id")
    remove_parser.add_argument("--install", help=selector_help)
    remove_parser.add_argument("--force", action="store_true", help="Remove even if other installed mods require it")
    remove_parser.set_defaults(func=cmd_remove_mod)
