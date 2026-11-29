"""Generates a starter mod project targeting one registered hlmod install.

Each template is a directory under `templates/<name>/` holding the project's
files verbatim; `{mod_id}`-style tokens (see `_tokens`) are substituted in both
file contents and file names. Only those exact tokens are touched, so braces in
Python source are safe. `templates/_common/run.md` is shared README text
(`{common}`); `pyrightconfig.json` is generated per install.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .modid import DIGIT_PREFIX, slugify
from .registry import Install

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
DEFAULT_TEMPLATE = "basic"
TEMPLATE_HELP = {
    "basic": "a minimal mod: MOD_INFO and initialize()",
    "weapon": "a Dead Cells custom weapon (dcmod.weapons.define), a /give command and an assets/ overlay",
    "data": "a data-only Dead Cells mod: data.cdb edits (dcmod.data, heaps.cdb) and translated text",
    "menu": "an Options > Mods page with toggle, slider and choice backed by modcore.config",
    "patch": "a mod shipping a .hlpatch bytecode patch (with expect:) and an edit-mode example",
    "hook": "a hook, a postfix hook and an event subscriber, with `safe` semantics explained",
}
# Templates that use the Dead Cells stubs and so launch the game's own bytecode file.
_DEAD_CELLS = {"weapon", "data", "menu", "patch", "hook"}
_TOKEN_RE = re.compile(r"\{(mod_id|MOD_ID|mod_title|item_id|run_command|install_path|output_dir|launcher|game_file|common)\}")


def template_names() -> list[str]:
    """Names of the available templates (the directories under `templates/`)."""
    return sorted(p.name for p in TEMPLATES_DIR.iterdir() if p.is_dir() and not p.name.startswith("_"))


def _item_id(mod_id: str) -> str:
    """A CamelCase class/item id derived from the mod id (`my_mod` -> `MyModSword`)."""
    name = "".join(part[:1].upper() + part[1:] for part in mod_id.split("_") if part) + "Sword"
    return name if name[0].isalpha() else "Mod" + name


def run_command(template: str, mod_id: str, install: Install, output_dir: Path) -> str:
    """The exact shell command that runs the game with this project loaded."""
    windows = install.build_type.startswith("Windows")
    launcher = "run_hlmod.bat" if windows else "run_hlmod.sh"
    game_file = "hlboot.dat" if template in _DEAD_CELLS else "<game>.hl"
    if windows:
        return f'cd /d "{install.path}" && set "HLMOD_EXTRA_MODS={output_dir}" && {launcher} {game_file}'
    return f'cd "{install.path}" && HLMOD_EXTRA_MODS="{output_dir}" ./{launcher} {game_file}'


def _title(mod_id: str) -> str:
    """A display name from the id (`my_mod` -> `My Mod`); the digit prefix added by `slugify` is not shown."""
    if mod_id.startswith(DIGIT_PREFIX) and mod_id[len(DIGIT_PREFIX):][:1].isdigit():
        mod_id = mod_id[len(DIGIT_PREFIX):]
    return mod_id.replace("_", " ").strip().title() or mod_id


def _tokens(template: str, mod_id: str, install: Install, output_dir: Path) -> dict[str, str]:
    windows = install.build_type.startswith("Windows")
    return {
        "mod_id": mod_id,
        "MOD_ID": mod_id.upper(),
        "mod_title": _title(mod_id),
        "item_id": _item_id(mod_id),
        "run_command": run_command(template, mod_id, install, output_dir),
        "install_path": install.path,
        "output_dir": str(output_dir),
        "launcher": "run_hlmod.bat" if windows else "run_hlmod.sh",
        "game_file": "hlboot.dat" if template in _DEAD_CELLS else "<game>.hl",
    }


def _substitute(text: str, tokens: dict[str, str]) -> str:
    return _TOKEN_RE.sub(lambda match: tokens[match.group(1)], text)


def render_template(template: str, mod_id: str, install: Install, output_dir: Path) -> dict[str, str]:
    """The files of `template` for `mod_id` as `{relative posix path: text}`
    (everything except `pyrightconfig.json`)."""
    source = TEMPLATES_DIR / template
    if template.startswith("_") or not source.is_dir():
        raise ValueError(f"unknown template {template!r}; choose from: {', '.join(template_names())}")
    tokens = _tokens(template, mod_id, install, output_dir)
    tokens["common"] = _substitute((TEMPLATES_DIR / "_common" / "run.md").read_text(encoding="utf-8"), tokens).rstrip("\n")
    files = {}
    for path in sorted(source.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        relative = _substitute(path.relative_to(source).as_posix(), tokens)
        files[relative] = _substitute(path.read_text(encoding="utf-8"), tokens)
    return files


def _mod_path(files: dict[str, str], mod_id: str) -> str:
    """What pyright should include: `<id>.py` for a single file, `<id>` for a package."""
    return f"{mod_id}.py" if f"{mod_id}.py" in files else mod_id


def pyright_config(mod_id: str, install: Install, include: str | None = None) -> str:
    return json.dumps({
        "include": [include or f"{mod_id}.py"],
        "extraPaths": [install.mods_dir],
        "pythonVersion": "3.12",
        "typeCheckingMode": "standard",
    }, indent=2) + "\n"


def scaffold(mod_name: str, install: Install, output_dir: Path, template: str = DEFAULT_TEMPLATE) -> list[Path]:
    """Writes a starter mod project into `output_dir`. Returns the written paths."""
    mod_id = slugify(mod_name)
    if template.startswith("_") or not (TEMPLATES_DIR / template).is_dir():
        raise ValueError(f"unknown template {template!r}; choose from: {', '.join(template_names())}")
    output_dir.mkdir(parents=True, exist_ok=False)
    output_dir = output_dir.resolve()
    files = render_template(template, mod_id, install, output_dir)
    files["pyrightconfig.json"] = pyright_config(mod_id, install, _mod_path(files, mod_id))
    written = []
    for relative, content in files.items():
        target = output_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        written.append(target)
    return written
