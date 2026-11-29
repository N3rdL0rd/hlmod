"""`hlmod-sdk pack`: validate a mod project and package it as `<id>-<version>.hlmod.zip`.

Archive layout (a plain zip; paths mirror the `mods/` directory it installs into):

    hlmod-mod.json          the manifest (see `build_manifest`)
    <id>.py                 a single-file mod, or
    <id>/__init__.py        a package, with
    <id>/patches/*.hlpatch  bytecode patches,
    <id>/assets/...         loose resource overlay files,
    <id>/res.pak            optional (`--pak`), built from <id>/assets

Validation reports every problem at once (`PackError.problems`); nothing is
imported, so a mod that needs the game still packs on a machine without one.
"""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__
from .modid import id_problem
from ._tools import ToolError, isolated_sorter, pak_module, patch_format

MANIFEST_NAME = "hlmod-mod.json"
MANIFEST_SCHEMA = 1
ARCHIVE_SUFFIX = ".hlmod.zip"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)  # fixed so packing the same files twice gives the same bytes

JUNK_DIRS = {"__pycache__", ".git", ".hg", ".svn", ".idea", ".vscode", ".venv", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
JUNK_FILES = ("*.pyc", "*.pyo", "*.swp", "*.swo", "*~", ".DS_Store", "Thumbs.db", "*.orig", "*.rej", "*.bak", ".#*", "#*#")


class PackError(Exception):
    """Validation failed; `problems` lists every reason."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = list(problems)


@dataclass
class Project:
    mod_id: str
    kind: str  # "file" or "package"
    root: Path  # the directory holding the module / package
    source: Path  # `<id>.py` or the package directory
    info: dict[str, Any]
    files: list[tuple[str, Path]] = field(default_factory=list)  # (archive path, source file)
    warnings: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    hlmod_constraint: str = ""
    builds: list[str] = field(default_factory=list)


def is_junk_dir(name: str) -> bool:
    return name in JUNK_DIRS


def is_junk_file(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in JUNK_FILES)


def _sha256(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _find_candidates(directory: Path, sorter: Any, problems: list[str]) -> list[tuple[str, Path, dict[str, Any]]]:
    """Mods in `directory`: `(name, source file, info)`, found the way the loader finds them."""
    found = []
    entries: list[tuple[str, Path]] = []
    skipped: list[Path] = []  # `_name` entries: the loader never looks at them
    if (directory / "__init__.py").is_file():
        entries.append((directory.name, directory / "__init__.py"))  # the package directory itself
    else:
        for entry in sorted(directory.iterdir()):
            if entry.name.startswith(("_", ".")) or entry.name == "stubs":
                if entry.name.startswith("_") and not entry.name.startswith("__"):
                    skipped.append(entry)
                continue
            if entry.is_dir() and (entry / "__init__.py").is_file():
                entries.append((entry.name, entry / "__init__.py"))
            elif entry.is_file() and entry.suffix == ".py":
                entries.append((entry.stem, entry))
    for name, source in entries:
        try:
            info = sorter.get_mod_info(source)
        except (ValueError, SyntaxError, UnicodeDecodeError) as error:
            problems.append(f"{name}: cannot read MOD_INFO: {error}")
            continue
        if info is not None:
            found.append((name, source, info))
    for entry in skipped:
        source = entry / "__init__.py" if entry.is_dir() else entry
        if source.suffix != ".py" or not source.is_file():
            continue
        try:
            has_info = sorter.get_mod_info(source) is not None
        except (ValueError, SyntaxError, UnicodeDecodeError):
            continue
        if has_info:
            problems.append(f"{entry.name}: the loader skips modules whose names start with '_'; "
                            f"rename it (and MOD_INFO.id) to start with a letter")
    return found


def _check_text_list(info: dict[str, Any], key: str, problems: list[str]) -> list[str]:
    value = info.get(key)
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)) and all(isinstance(item, str) and item for item in value):
        return list(value)
    problems.append(f"MOD_INFO.{key} must be a string or a list of strings")
    return []


def inspect_project(directory: str | os.PathLike[str], *, mod: str | None = None, strip: bool = False,
                    builds: list[str] | None = None, mods_dir: str | os.PathLike[str] | None = None) -> Project:
    """Validate the project in `directory` and list the files to ship.

    `strip` leaves `__pycache__`, `.pyc` and editor files out instead of reporting them.
    `mods_dir` (a target install's `mods/`) is where the `.hlpatch` parser is taken from
    when no hlmod checkout is available. Raises `PackError` with every problem."""
    root = Path(directory)
    problems: list[str] = []
    warnings: list[str] = []
    if not root.is_dir():
        raise PackError([f"{root} is not a directory"])
    try:
        with isolated_sorter() as sorter:
            candidates = _find_candidates(root, sorter, problems)
            if mod is not None:
                candidates = [c for c in candidates if c[0] == mod]
            if not candidates:
                if not problems:
                    problems.append(f"no mod found in {root}: expected <id>.py or <id>/__init__.py with a literal MOD_INFO"
                                    + (f" named {mod!r}" if mod else ""))
                raise PackError(problems)
            if len(candidates) > 1:
                names = ", ".join(c[0] for c in candidates)
                problems.append(f"{root} contains several mods ({names}); pick one with --mod")
                raise PackError(problems)
            name, source, info = candidates[0]
            project = _validate(root, name, source, info, sorter, strip, builds or [], mods_dir, problems, warnings)
    except ToolError as error:
        raise PackError([str(error)]) from error
    if problems:
        raise PackError(problems)
    return project


def _validate(root: Path, name: str, source: Path, info: dict[str, Any], sorter: Any, strip: bool,
              builds: list[str], mods_dir: Any, problems: list[str], warnings: list[str]) -> Project:
    mod_id = info["id"]
    package = source.name == "__init__.py"
    problem = id_problem(mod_id)
    if problem:
        problems.append(f"MOD_INFO.id {mod_id!r} {problem}")
    if mod_id != name:
        problems.append(f"MOD_INFO.id {mod_id!r} must match the {'package directory' if package else 'module file'} "
                        f"name {name!r}")
    if info.get("enabled") is False:
        warnings.append("MOD_INFO.enabled is False: the packaged mod will be installed disabled")

    version = info.get("version")
    if not isinstance(version, str) or not version:
        problems.append("MOD_INFO.version is required (a string such as \"0.1.0\")")
    else:
        try:
            sorter.parse_version(version)
        except sorter.VersionError as error:
            problems.append(f"MOD_INFO.version: {error}")
    for key in ("name", "description", "license"):
        if key in info and not isinstance(info[key], str):
            problems.append(f"MOD_INFO.{key} must be a string")
    _check_text_list(info, "authors", problems)

    dependencies = info.get("dependencies", [])
    constraints = []
    seen: dict[str, str] = {}
    for raw in dependencies:
        try:
            requirement = sorter.Requirement(raw)
        except sorter.VersionError as error:
            problems.append(f"MOD_INFO.dependencies: {error}")
            continue
        if requirement.id == mod_id:
            problems.append(f"MOD_INFO.dependencies: {raw!r} depends on the mod itself")
        if requirement.id in seen:
            problems.append(f"MOD_INFO.dependencies: {requirement.id!r} is listed twice ({seen[requirement.id]!r} and {raw!r})")
        seen[requirement.id] = raw
        if requirement.id == "hlmod" and requirement.constraint:
            constraints.append(requirement.constraint)

    all_builds = list(builds)
    declared = info.get("builds", [])
    if not isinstance(declared, (list, tuple)):
        problems.append("MOD_INFO.builds must be a list of bytecode sha256 digests")
        declared = []
    all_builds.extend(str(item) for item in declared)
    for digest in all_builds:
        if not SHA256_RE.match(digest):
            problems.append(f"game build {digest!r} is not a lowercase hex sha256 digest")
    all_builds = list(dict.fromkeys(all_builds))

    project = Project(
        mod_id=mod_id, kind="package" if package else "file", root=root,
        source=source.parent if package else source, info=info, warnings=warnings,
        dependencies=list(dependencies), hlmod_constraint=",".join(constraints), builds=all_builds,
    )
    if package:
        _collect_package(project, strip, mods_dir, problems)
    else:
        project.files.append((f"{mod_id}.py", source))
        _check_python(source, mod_id + ".py", problems)
        siblings = [entry.name for entry in (root / "patches", root / "assets", root / "res.pak") if entry.exists()]
        if siblings:
            warnings.append(f"{', '.join(siblings)} next to a single-file mod is not packaged: move the mod into a "
                            f"package directory <id>/ to ship patches or assets")
    return project


def _check_python(path: Path, label: str, problems: list[str]) -> None:
    try:
        ast.parse(path.read_text(encoding="utf-8"), filename=label)
    except SyntaxError as error:
        problems.append(f"{label}:{error.lineno}: syntax error: {error.msg}")
    except UnicodeDecodeError as error:
        problems.append(f"{label}: not valid UTF-8: {error}")


def _collect_package(project: Project, strip: bool, mods_dir: Any, problems: list[str]) -> None:
    package_dir = project.source
    mod_id = project.mod_id
    patch_files: list[tuple[str, Path]] = []
    for current, dirs, names in os.walk(package_dir):
        current_path = Path(current)
        kept = []
        for directory in sorted(dirs):
            relative = (current_path / directory).relative_to(package_dir).as_posix()
            if (current_path / directory).is_symlink():
                problems.append(f"{mod_id}/{relative}: symbolic links are not packaged")
            elif is_junk_dir(directory):
                if not strip:
                    problems.append(f"{mod_id}/{relative}: build/editor directory (remove it or pass --strip)")
            else:
                kept.append(directory)
        dirs[:] = kept
        for filename in sorted(names):
            path = current_path / filename
            relative = path.relative_to(package_dir).as_posix()
            if path.is_symlink():
                problems.append(f"{mod_id}/{relative}: symbolic links are not packaged")
            elif is_junk_file(filename):
                if not strip:
                    problems.append(f"{mod_id}/{relative}: compiled or editor file (remove it or pass --strip)")
            elif path.is_file():
                project.files.append((f"{mod_id}/{relative}", path))
                if filename.endswith(".py"):
                    _check_python(path, f"{mod_id}/{relative}", problems)
                if filename.endswith(".hlpatch"):
                    patch_files.append((relative, path))
    _check_patches(project, patch_files, mods_dir, problems)


def _check_patches(project: Project, patch_files: list[tuple[str, Path]], mods_dir: Any, problems: list[str]) -> None:
    if not patch_files:
        return
    for relative, _ in patch_files:
        if not (relative.startswith("patches/") and relative.count("/") == 1):
            problems.append(f"{project.mod_id}/{relative}: patches are only loaded from {project.mod_id}/patches/*.hlpatch")
    try:
        fmt = patch_format(mods_dir)
    except Exception as error:  # a broken install must not turn into a crash while packing
        fmt = None
        project.warnings.append(f"patches were not validated: cannot load the patch parser ({error})")
    else:
        if fmt is None:
            project.warnings.append("patches were not validated: no hlmod checkout or install with modcore found "
                                    "(use --install, or set HLMOD_REPO)")
    if fmt is None:
        return
    ids: dict[str, str] = {}
    for relative, path in patch_files:
        label = f"{project.mod_id}/{relative}"
        try:
            parse = getattr(fmt, "parse_sections", None) or (lambda *args: (fmt.parse(*args),))
            sections = parse(path.read_text(encoding="utf-8"), label, project.mod_id)
        except UnicodeDecodeError as error:
            problems.append(f"{label}: not valid UTF-8: {error}")
            continue
        except fmt.PatchFormatError as error:
            problems.append(str(error))
            continue
        except Exception as error:  # edit-step parsing may raise its own error types
            problems.append(f"{label}: {error}")
            continue
        file_id = sections[0].file_id if hasattr(sections[0], "file_id") else sections[0].id
        if file_id in ids:
            problems.append(f"{label}: patch id {file_id!r} is also used by {ids[file_id]}")
        ids[file_id] = label


def build_manifest(project: Project, hashes: dict[str, tuple[str, int]]) -> dict[str, Any]:
    info = project.info
    return {
        "schema_version": MANIFEST_SCHEMA,
        "id": project.mod_id,
        "name": info.get("name") or project.mod_id,
        "version": info["version"],
        "description": info.get("description", ""),
        "authors": _check_text_list(info, "authors", []),
        "license": info.get("license", ""),
        "dependencies": project.dependencies,
        "hlmod": project.hlmod_constraint,
        "builds": project.builds,
        "kind": project.kind,
        "files": {path: {"sha256": digest, "size": size} for path, (digest, size) in sorted(hashes.items())},
        "pack_tool": {"name": "hlmod-sdk", "version": __version__},
    }


def validate_manifest(manifest: Any) -> list[str]:
    """Problems with a parsed `hlmod-mod.json` (structure, id/version/dependency grammar, file entries)."""
    if not isinstance(manifest, dict):
        return ["the manifest is not a JSON object"]
    problems = []
    if manifest.get("schema_version") != MANIFEST_SCHEMA:
        problems.append(f"unsupported manifest schema_version {manifest.get('schema_version')!r} (expected {MANIFEST_SCHEMA})")
    mod_id = manifest.get("id")
    problem = id_problem(mod_id)
    if problem:
        problems.append(f"manifest id {mod_id!r} {problem}")
    kind = manifest.get("kind")
    if kind not in ("file", "package"):
        problems.append(f"manifest kind must be 'file' or 'package', not {kind!r}")
    version = manifest.get("version")
    try:
        with isolated_sorter() as sorter:
            if not isinstance(version, str):
                raise sorter.VersionError(f"invalid version {version!r}")
            sorter.parse_version(version)
            for raw in manifest.get("dependencies", []):
                if not isinstance(raw, str):
                    problems.append(f"manifest dependency {raw!r} is not a string")
                    continue
                try:
                    sorter.Requirement(raw)
                except sorter.VersionError as error:
                    problems.append(f"manifest dependency: {error}")
            constraint = manifest.get("hlmod", "")
            if not isinstance(constraint, str):
                problems.append("manifest hlmod must be a string")
            elif constraint:
                try:
                    sorter.Requirement("hlmod" + constraint)
                except sorter.VersionError as error:
                    problems.append(f"manifest hlmod constraint: {error}")
    except (ValueError, ToolError) as error:
        problems.append(f"manifest version: {error}")
    if not isinstance(manifest.get("dependencies", []), list):
        problems.append("manifest dependencies must be a list")
    builds = manifest.get("builds", [])
    if not isinstance(builds, list) or any(not isinstance(b, str) or not SHA256_RE.match(b) for b in builds):
        problems.append("manifest builds must be a list of lowercase hex sha256 digests")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        problems.append("manifest files must be a non-empty object")
    else:
        for path, entry in files.items():
            if not (isinstance(entry, dict) and isinstance(entry.get("sha256"), str)
                    and SHA256_RE.match(entry["sha256"]) and isinstance(entry.get("size"), int) and entry["size"] >= 0):
                problems.append(f"manifest file entry {path!r} needs a sha256 and a size")
            elif isinstance(mod_id, str) and kind in ("file", "package") and not _belongs(path, mod_id, kind):
                problems.append(f"manifest file {path!r} is outside {mod_id + '.py' if kind == 'file' else mod_id + '/'}")
    return problems


def _belongs(path: str, mod_id: str, kind: str) -> bool:
    if kind == "file":
        return path == f"{mod_id}.py"
    return path.startswith(mod_id + "/") and len(path) > len(mod_id) + 1


def _build_pak(project: Project, mods_dir: Any, problems: list[str]) -> Path | None:
    if project.kind != "package":
        problems.append("--pak needs a package mod with an assets/ directory")
        return None
    assets = project.source / "assets"
    if not assets.is_dir():
        problems.append(f"--pak needs {project.mod_id}/assets/ (a directory of resource files)")
        return None
    pak = pak_module(mods_dir)
    if pak is None:
        problems.append("--pak needs heaps.pak: no hlmod checkout or install with heaps found (use --install, or set HLMOD_REPO)")
        return None
    handle, name = tempfile.mkstemp(suffix=".pak", prefix="hlmod-pak-")
    os.close(handle)
    path = Path(name)
    try:
        archive = pak.PakFile.from_dir(assets)
        if not len(archive):
            raise ValueError("assets/ contains no files")
        archive.write(path)  # strict: refuses anything the game could not load (2 GiB limits)
    except (pak.PakError, ValueError, OSError) as error:
        path.unlink(missing_ok=True)
        problems.append(f"--pak: {error}")
        return None
    return path


def default_output(project: Project, directory: Path | None = None) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._+-]", "_", project.info["version"])
    return (directory or Path.cwd()) / f"{project.mod_id}-{safe}{ARCHIVE_SUFFIX}"


@dataclass
class PackResult:
    path: Path
    manifest: dict[str, Any]
    warnings: list[str]


def pack(directory: str | os.PathLike[str], output: str | os.PathLike[str] | None = None, *, mod: str | None = None,
         pak: bool = False, strip: bool = False, builds: list[str] | None = None,
         mods_dir: str | os.PathLike[str] | None = None) -> PackResult:
    """Validate and package a mod project. Raises `PackError` (all problems at once)."""
    project = inspect_project(directory, mod=mod, strip=strip, builds=builds, mods_dir=mods_dir)
    out = Path(output) if output else default_output(project)
    problems: list[str] = []
    if project.kind == "package" and out.resolve().is_relative_to(project.source.resolve()):
        problems.append(f"the output {out} is inside the mod package; choose another location")
    files = list(project.files)
    pak_path = _build_pak(project, mods_dir, problems) if pak else None
    if pak_path is not None:
        files.append((f"{project.mod_id}/res.pak", pak_path))
    if problems:
        if pak_path is not None:
            pak_path.unlink(missing_ok=True)
        raise PackError(problems)
    try:
        if len({path for path, _ in files}) != len(files):
            raise PackError([f"{project.mod_id}/res.pak already exists in the package; remove it or drop --pak"])
        hashes = {path: _sha256(source) for path, source in files}
        manifest = build_manifest(project, hashes)
        write_archive(out, manifest, files)
    finally:
        if pak_path is not None:
            pak_path.unlink(missing_ok=True)
    return PackResult(out, manifest, project.warnings)


def _entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, _ZIP_DATE)
    info.external_attr = (0o100644 << 16)
    info.compress_type = zipfile.ZIP_STORED if name.endswith((".pak", ".png", ".ogg", ".zip")) else zipfile.ZIP_DEFLATED
    return info


def write_archive(out: Path, manifest: dict[str, Any], files: list[tuple[str, Path]]) -> None:
    """Writes the archive atomically: a temporary file next to `out`, renamed when complete."""
    out.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=out.parent, prefix=out.name + ".", suffix=".tmp")
    os.close(handle)
    temp = Path(temp_name)
    try:
        with zipfile.ZipFile(temp, "w", allowZip64=True) as archive:
            archive.writestr(_entry(MANIFEST_NAME), json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            for name, source in sorted(files):
                with source.open("rb") as reader, archive.open(_entry(name), "w", force_zip64=True) as writer:
                    for chunk in iter(lambda: reader.read(1 << 20), b""):
                        writer.write(chunk)
        os.replace(temp, out)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
