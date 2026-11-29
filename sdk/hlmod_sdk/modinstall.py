"""`hlmod-sdk install-mod / list-mods / remove-mod`: manage packed mods in an install's `mods/`.

An install touches exactly one path, `mods/<id>` or `mods/<id>.py`, plus the
ledger `mods/.hlmod-installed.json`. It is staged in a temporary directory
inside `mods/` (so the final step is a same-filesystem rename), checked
(manifest hashes, requirements as the runtime's own resolver would see them),
swapped in with a rollback, and recorded.

Ledger (`schema_version` 1):

    {"schema_version": 1,
     "mods": {"<id>": {"version", "path", "kind", "installed_at", "source",
                       "dependencies", "files": {path: sha256}, "manifest_sha256"}}}
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from ._tools import ToolError, isolated_sorter
from .pack import MANIFEST_NAME, PackError, build_manifest, inspect_project, validate_manifest

LEDGER_NAME = ".hlmod-installed.json"
LEDGER_SCHEMA = 1
STAGE_PREFIX = "_hlmod_stage_"
MAX_MANIFEST_BYTES = 1 << 20
MAX_TOTAL_BYTES = 4 << 30


class ModInstallError(Exception):
    """An install, removal or ledger operation was refused; the message says why."""


@dataclass
class InstallResult:
    mod_id: str
    version: str
    path: Path
    replaced: str | None  # the previous version, if any
    notes: list[str] = field(default_factory=list)


# --- ledger ---------------------------------------------------------------------------

def _ledger_path(mods_dir: Path) -> Path:
    return mods_dir / LEDGER_NAME


def read_ledger(mods_dir: Path) -> dict[str, dict[str, Any]]:
    path = _ledger_path(mods_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ModInstallError(f"{path} is corrupt ({error}); fix or delete it first") from error
    mods = data.get("mods") if isinstance(data, dict) else None
    if not isinstance(mods, dict):
        raise ModInstallError(f"{path} is not a hlmod ledger (no 'mods' object); fix or delete it first")
    return mods


def _write_ledger(mods_dir: Path, mods: dict[str, dict[str, Any]]) -> None:
    path = _ledger_path(mods_dir)
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(json.dumps({"schema_version": LEDGER_SCHEMA, "mods": mods}, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


# --- discovery and dependency checks --------------------------------------------------

def _installed(mods_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    invalid: list[dict[str, str]] = []
    with isolated_sorter() as sorter:
        found = sorter.find_mods(str(mods_dir), invalid)
    return found, invalid


def _simulate(mods: list[dict[str, Any]], hlmod_version: str | None) -> dict[str, Any]:
    """Runs the runtime's own resolver over `mods` (`{"name", "info"}`), written as
    manifest-only stub modules into a scratch directory. `hlmod` requirements are
    left out when the install's hlmod version is unknown."""
    with tempfile.TemporaryDirectory(prefix="hlmod-sim-") as scratch, isolated_sorter() as sorter:
        used = set()
        for item in mods:
            info = dict(item["info"])
            if hlmod_version is None:
                info["dependencies"] = [d for d in info["dependencies"] if _dependency_id(sorter, d) != "hlmod"]
            name = item["name"] if item["name"] not in used else f"{item['name']}_{len(used)}"
            used.add(name)
            (Path(scratch) / f"{name}.py").write_text(f"MOD_INFO = {info!r}\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):  # the resolver prints about disabled mods
            return sorter.resolve(scratch, hlmod_version)


def _dependency_id(sorter: Any, raw: str) -> str | None:
    try:
        return sorter.Requirement(raw).id
    except sorter.VersionError:
        return None


def check_requirements(mods_dir: Path, manifest: dict[str, Any], hlmod_version: str | None) -> tuple[list[str], list[str]]:
    """`(errors, notes)` for installing `manifest` next to what is in `mods_dir`: its own unmet
    requirements, and mods that would stop loading because the new version no longer fits them."""
    found, _ = _installed(mods_dir)
    mod_id = manifest["id"]
    others = [item for item in found if item["info"]["id"] != mod_id]
    new = {"name": mod_id, "info": {"id": mod_id, "version": manifest["version"],
                                    "dependencies": list(manifest.get("dependencies", []))}}
    notes = []
    constraint = manifest.get("hlmod", "")
    if constraint and hlmod_version is None:
        notes.append(f"hlmod{constraint} is not checked: the hlmod version of this install is unknown "
                     f"(pass --hlmod-version, or reinstall hlmod to record it)")
    before = _simulate([item for item in found], hlmod_version)
    after = _simulate(others + [new], hlmod_version)
    previously_skipped = {(entry["id"], entry["name"]) for entry in before["skipped"]}
    fresh = [entry for entry in after["skipped"] if (entry["id"], entry["name"]) not in previously_skipped]
    errors = []
    if fresh:
        with isolated_sorter() as sorter:
            errors.append(sorter.format_report(fresh, []))
    previous_notes = set(before["notes"])
    notes.extend(note for note in after["notes"] if note not in previous_notes)
    return errors, notes


# --- staging --------------------------------------------------------------------------

def _safe_member(name: str) -> PurePosixPath:
    """The archive member `name` as a relative path, or ModInstallError for anything that could
    land outside the staging directory."""
    if not name or "\\" in name or name.startswith("/") or "\x00" in name:
        raise ModInstallError(f"unsafe path in archive: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts) \
            or (path.parts and len(path.parts[0]) >= 2 and path.parts[0][1] == ":"):
        raise ModInstallError(f"unsafe path in archive: {name!r}")
    return path


def _read_manifest(archive: zipfile.ZipFile) -> dict[str, Any]:
    try:
        info = archive.getinfo(MANIFEST_NAME)
    except KeyError:
        raise ModInstallError(f"not a hlmod mod archive: {MANIFEST_NAME} is missing") from None
    if info.file_size > MAX_MANIFEST_BYTES:
        raise ModInstallError(f"{MANIFEST_NAME} is implausibly large")
    try:
        manifest = json.loads(archive.read(info).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ModInstallError(f"{MANIFEST_NAME} is not valid JSON: {error}") from error
    problems = validate_manifest(manifest)
    if problems:
        raise ModInstallError("invalid manifest:\n  - " + "\n  - ".join(problems))
    return manifest


def _extract(archive: zipfile.ZipFile, manifest: dict[str, Any], destination: Path) -> None:
    """Extracts the members the manifest lists into `destination`, refusing anything else."""
    declared = manifest["files"]
    if sum(entry["size"] for entry in declared.values()) > MAX_TOTAL_BYTES:
        raise ModInstallError("the archive declares more than 4 GiB of files")
    seen: set[str] = set()
    for member in archive.infolist():
        if member.filename == MANIFEST_NAME:
            continue
        name = member.filename
        is_dir = name.endswith("/")
        relative = _safe_member(name.rstrip("/") if is_dir else name)
        mode = member.external_attr >> 16
        if stat.S_ISLNK(mode) or (mode and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))):
            raise ModInstallError(f"archive member {name!r} is a symbolic link or special file")
        if member.flag_bits & 0x1:
            raise ModInstallError(f"archive member {name!r} is encrypted")
        key = relative.as_posix()
        if is_dir:
            if not any(path == key or path.startswith(key + "/") for path in declared):
                raise ModInstallError(f"archive directory {name!r} is not part of the manifest")
            continue
        if key not in declared:
            raise ModInstallError(f"archive member {name!r} is not listed in the manifest")
        if key in seen:
            raise ModInstallError(f"archive member {name!r} appears twice")
        seen.add(key)
        if member.file_size != declared[key]["size"]:
            raise ModInstallError(f"{name!r} is {member.file_size} bytes but the manifest says {declared[key]['size']}")
        target = destination.joinpath(*relative.parts)
        if not target.resolve().is_relative_to(destination.resolve()):
            raise ModInstallError(f"unsafe path in archive: {name!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        with archive.open(member) as reader, target.open("wb") as writer:
            for chunk in iter(lambda: reader.read(1 << 20), b""):
                written += len(chunk)
                if written > declared[key]["size"]:
                    raise ModInstallError(f"{name!r} is larger than the manifest says")
                writer.write(chunk)
    missing = sorted(set(declared) - seen)
    if missing:
        raise ModInstallError("the archive is missing files listed in its manifest: " + ", ".join(missing))


def _verify(manifest: dict[str, Any], root: Path) -> None:
    """Every file the manifest lists exists with the right hash, and nothing else is there."""
    problems = []
    expected = manifest["files"]
    present = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    for path, entry in expected.items():
        file = root / path
        if not file.is_file():
            problems.append(f"{path}: missing")
            continue
        digest = hashlib.sha256()
        with file.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() != entry["sha256"]:
            problems.append(f"{path}: sha256 {digest.hexdigest()[:12]}... does not match the manifest ({entry['sha256'][:12]}...)")
    problems.extend(f"{path}: not listed in the manifest" for path in sorted(present - set(expected)))
    if problems:
        raise ModInstallError("the mod's files do not match its manifest:\n  - " + "\n  - ".join(problems))


def _stage(source: Path, stage: Path, mods_dir: Path) -> tuple[dict[str, Any], str]:
    """Materialises `source` (an archive, an unpacked archive directory or a mod project) under
    `stage`; returns its manifest and the manifest's sha256."""
    if source.is_file():
        try:
            with zipfile.ZipFile(source) as archive:
                manifest = _read_manifest(archive)
                digest = hashlib.sha256(archive.read(MANIFEST_NAME)).hexdigest()
                _extract(archive, manifest, stage)
        except zipfile.BadZipFile as error:
            raise ModInstallError(f"{source} is not a zip archive: {error}") from error
    elif source.is_dir() and (source / MANIFEST_NAME).is_file():
        text = (source / MANIFEST_NAME).read_bytes()
        try:
            manifest = json.loads(text.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ModInstallError(f"{source / MANIFEST_NAME} is not valid JSON: {error}") from error
        problems = validate_manifest(manifest)
        if problems:
            raise ModInstallError("invalid manifest:\n  - " + "\n  - ".join(problems))
        digest = hashlib.sha256(text).hexdigest()
        extra = sorted(entry.relative_to(source).as_posix() for entry in source.rglob("*") if entry.is_file()
                       and entry.relative_to(source).as_posix() not in manifest["files"]
                       and entry.name != MANIFEST_NAME)
        if extra:
            raise ModInstallError(f"{source} contains files not listed in the manifest: {', '.join(extra)}")
        for path in manifest["files"]:
            relative = _safe_member(path)
            origin = source.joinpath(*relative.parts)
            if origin.is_symlink() or not origin.is_file():
                raise ModInstallError(f"{path}: missing from {source} (or a symbolic link)")
            target = stage.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origin, target)
    elif source.is_dir():
        try:
            project = inspect_project(source, mods_dir=mods_dir)
        except PackError as error:
            raise ModInstallError(f"{source} is not installable:\n  - " + "\n  - ".join(error.problems)) from error
        hashes = {}
        for name, origin in project.files:
            target = stage.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origin, target)
            data = target.read_bytes()
            hashes[name] = (hashlib.sha256(data).hexdigest(), len(data))
        manifest = build_manifest(project, hashes)
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    else:
        raise ModInstallError(f"{source} does not exist")
    _verify(manifest, stage)
    return manifest, digest


# --- install / remove -----------------------------------------------------------------

def _targets(mods_dir: Path, mod_id: str) -> list[Path]:
    return [mods_dir / mod_id, mods_dir / f"{mod_id}.py"]


def _check_existing(mods_dir: Path, manifest: dict[str, Any], ledger: dict[str, Any], force: bool) -> str | None:
    """Refuses unsafe overwrites; returns the version being replaced, if any."""
    mod_id, version = manifest["id"], manifest["version"]
    found, _ = _installed(mods_dir)
    existing = [item for item in found if item["info"]["id"] == mod_id]
    foreign = [item["name"] for item in existing if item["name"] != mod_id]
    if foreign:
        raise ModInstallError(f"mod id {mod_id!r} is already provided by {', '.join(foreign)} in {mods_dir}, which "
                              f"hlmod-sdk will not touch; remove or rename it by hand first")
    managed_names = {mod_id, f"{mod_id}.py"}
    for target in _targets(mods_dir, mod_id):
        if target.exists() and target.name in managed_names and not any(item["name"] == mod_id for item in existing):
            raise ModInstallError(f"{target} exists but is not a mod with id {mod_id!r}; refusing to overwrite it")
    if not existing:
        return None
    old = existing[0]["info"].get("version")
    tracked = mod_id in ledger
    if tracked and old == version:
        return old
    if not force:
        origin = "installed by hlmod-sdk" if tracked else "not installed by hlmod-sdk"
        raise ModInstallError(f"mod {mod_id!r} {old or '(no version)'} is already installed ({origin}); "
                              f"pass --force to replace it with {version}")
    return old or "(no version)"


def install_mod(source: str | os.PathLike[str], mods_dir: str | os.PathLike[str], *, force: bool = False,
                hlmod_version: str | None = None) -> InstallResult:
    """Installs a packed mod (archive, unpacked archive directory or mod project) into `mods_dir`."""
    mods = Path(mods_dir)
    src = Path(source)
    if not mods.is_dir():
        raise ModInstallError(f"{mods} does not exist; is this a hlmod install?")
    ledger = read_ledger(mods)
    try:
        stage_root = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=mods))
    except OSError as error:
        raise ModInstallError(f"cannot write to {mods}: {error}") from error
    try:
        payload = stage_root / "new"
        payload.mkdir()
        try:
            manifest, manifest_digest = _stage(src, payload, mods)
        except ToolError as error:
            raise ModInstallError(str(error)) from error
        mod_id, version = manifest["id"], manifest["version"]
        replaced = _check_existing(mods, manifest, ledger, force)
        errors, notes = check_requirements(mods, manifest, hlmod_version)
        if errors:
            raise ModInstallError(f"cannot install {mod_id!r} {version}; with it installed:\n" + "\n".join(errors))
        name = mod_id if manifest["kind"] == "package" else f"{mod_id}.py"
        final = mods / name
        backups: list[tuple[Path, Path]] = []
        placed = False
        try:
            for target in _targets(mods, mod_id):
                if target.exists():
                    backup = stage_root / f"old_{target.name}"
                    os.replace(target, backup)
                    backups.append((target, backup))
            os.replace(payload / name, final)
            placed = True
            updated = dict(ledger)
            updated[mod_id] = {
                "version": version,
                "path": name,
                "kind": manifest["kind"],
                "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source": src.name,
                "dependencies": list(manifest.get("dependencies", [])),
                "files": {path: entry["sha256"] for path, entry in manifest["files"].items()},
                "manifest_sha256": manifest_digest,
            }
            _write_ledger(mods, updated)
        except BaseException:
            if placed:
                _remove_path(final)
            for target, backup in reversed(backups):
                os.replace(backup, target)
            raise
        return InstallResult(mod_id, version, final, replaced, notes)
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def remove_mod(mods_dir: str | os.PathLike[str], mod_id: str, *, force: bool = False) -> str:
    """Removes a mod recorded in the ledger (only `mods/<id>` or `mods/<id>.py`); returns the removed path."""
    mods = Path(mods_dir)
    ledger = read_ledger(mods)
    record = ledger.get(mod_id)
    if record is None:
        raise ModInstallError(f"mod {mod_id!r} was not installed by hlmod-sdk (see `hlmod-sdk list-mods`); "
                              f"delete it by hand if you really want it gone")
    if record.get("path") not in (mod_id, f"{mod_id}.py"):
        raise ModInstallError(f"the ledger entry for {mod_id!r} points at {record.get('path')!r}; refusing to remove it")
    path = mods / record["path"]
    if not force:
        dependents = _dependents(mods, mod_id)
        if dependents:
            raise ModInstallError(f"cannot remove {mod_id!r}: required by {', '.join(dependents)} (use --force)")
    stage_root = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=mods))
    try:
        moved = None
        if path.exists() or path.is_symlink():
            moved = stage_root / path.name
            os.replace(path, moved)
        updated = {key: value for key, value in ledger.items() if key != mod_id}
        try:
            _write_ledger(mods, updated)
        except BaseException:
            if moved is not None:
                os.replace(moved, path)
            raise
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)
    return str(path)


def _dependents(mods_dir: Path, mod_id: str) -> list[str]:
    found, _ = _installed(mods_dir)
    result = []
    with isolated_sorter() as sorter:
        for item in found:
            if item["info"]["id"] == mod_id:
                continue
            for raw in item["info"]["dependencies"]:
                try:
                    requirement = sorter.Requirement(raw)
                except sorter.VersionError:
                    continue
                if requirement.id == mod_id and not requirement.optional:
                    result.append(item["info"]["id"])
                    break
    return sorted(result)


@dataclass
class ModRow:
    mod_id: str
    version: str
    managed: bool
    path: str
    installed_at: str = ""
    source: str = ""


def list_mods(mods_dir: str | os.PathLike[str]) -> list[ModRow]:
    """Every mod in `mods_dir`: those hlmod-sdk installed (from the ledger) and the rest."""
    mods = Path(mods_dir)
    ledger = read_ledger(mods)
    found, _ = _installed(mods)
    rows = []
    for item in found:
        info = item["info"]
        record = ledger.get(info["id"])
        rows.append(ModRow(
            info["id"], info.get("version") or "-", record is not None, item["name"],
            (record or {}).get("installed_at", ""), (record or {}).get("source", ""),
        ))
    listed = {row.mod_id for row in rows}
    for mod_id, record in ledger.items():  # recorded but gone from disk
        if mod_id not in listed:
            rows.append(ModRow(mod_id, record.get("version", "-"), True, f"{record.get('path', mod_id)} (missing)",
                               record.get("installed_at", ""), record.get("source", "")))
    rows.sort(key=lambda row: row.mod_id)
    return rows
