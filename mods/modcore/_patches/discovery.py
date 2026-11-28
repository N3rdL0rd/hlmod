"""Finding `.hlpatch` files in mods, without importing any mod."""

from __future__ import annotations

import ast
import os
from pathlib import Path

from .format import PatchFormatError, PatchSpec, load_sections


def _mod_info(path: Path) -> dict:
    """The literal `MOD_INFO` of a package's `__init__.py`, or {} (the same
    parse-don't-import rule the mod loader itself uses)."""
    try:
        tree = ast.parse((path / "__init__.py").read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return {}
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == "MOD_INFO" for t in targets) and node.value is not None:
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                return {}
            return value if isinstance(value, dict) else {}
    return {}


def mod_directories(mods_dir: str) -> list[Path]:
    roots = [Path(mods_dir)]
    extra = os.environ.get("HLMOD_EXTRA_MODS", "")
    roots += [Path(part) for part in extra.split(os.pathsep) if part]
    return roots


def discover(mods_dir: str) -> tuple[list[PatchSpec], list[str]]:
    """All patches of enabled mods, plus a list of problems (unparseable files).
    A malformed patch is reported loudly but never stops the others."""
    specs: list[PatchSpec] = []
    problems: list[str] = []
    for root in mod_directories(mods_dir):
        if not root.is_dir():
            continue
        for entry in sorted(root.iterdir()):
            if entry.name.startswith("_") or not entry.is_dir() or not (entry / "patches").is_dir():
                continue
            info = _mod_info(entry)
            if info.get("enabled", True) is False:
                continue
            mod_id = str(info.get("id", entry.name))
            for path in sorted((entry / "patches").glob("*.hlpatch")):
                try:
                    specs.extend(load_sections(path, mod_id))
                except PatchFormatError as error:
                    problems.append(str(error))
    return specs, problems
