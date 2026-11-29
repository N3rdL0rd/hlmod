"""Compact on-disk (SQLite) index of a HashLink bytecode, for `hlmod-sdk find`/`show`.

Parsing a 17 MB `hlboot.dat` with crashlink takes seconds and ~1.6 GB of RAM, so
everything a search needs is extracted once into a small SQLite file keyed by
the bytecode's SHA-256 and reused by every later query (which then never import
crashlink at all). The index describes the ORIGINAL bytecode: names and findexes
here are exactly what `hlmod.findex_for_name` / `@hook("...")` resolve against.

Hook strings replicate `hlmod_py_findex_for_name` (hlmod-hl/src/hlmod_api.c) on
top of the owner assignment done by the module loader (hlmod-hl/src/module.c):
every function that is a proto (instance method) or a binding of a function/dyn
typed field of an obj type is named `<obj name>.<field name>`; types are visited
in order, protos before bindings, and a later claim overwrites an earlier one.
Statics live on the `$Class` companion type, constructors on `$Class` as
`__constructor__`. Functions nobody claims (closures, ...) have no hook name.
"""
from __future__ import annotations

import builtins
import gc
import hashlib
import importlib.util
import inspect
import json
import keyword
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Callable, Iterable

SCHEMA_VERSION = 1
ENV_CRASHLINK = "HLMOD_CRASHLINK"
ENV_CACHE = "HLMOD_SDK_CACHE"

Progress = Callable[[str], None]


class CrashlinkUnavailable(RuntimeError):
    """crashlink could not be imported from any of the supported places."""


class BytecodeNotFound(RuntimeError):
    pass


# ── locating crashlink and the bytecode ─────────────────────────────────────


def _crashlink_roots(env: dict, mods_dirs: Iterable[str]) -> list[Path]:
    """Directories that contain a `crashlink/` package, in priority order."""
    roots: list[Path] = []
    explicit = env.get(ENV_CRASHLINK, "")
    if explicit:
        path = Path(explicit)
        # Accept both the directory holding the package and the package itself.
        roots.append(path.parent if path.name == "crashlink" and (path / "__init__.py").exists() else path)
    for mods_dir in mods_dirs:
        roots.append(Path(mods_dir) / "_vendor")
    roots.append(Path(__file__).resolve().parents[2] / "vendor" / "crashlink")  # a checkout of the hlmod repo
    return roots


def _missing_api(module) -> str | None:
    """What a crashlink copy lacks of the API the SDK needs (None when it is usable)."""
    try:
        from crashlink.core import Bytecode, RefKind, SourceKind, TargetKind, XrefIndex  # noqa: F401
        import crashlink.decomp.inline_calls, crashlink.pseudo  # noqa: F401
    except ImportError as error:
        return str(error)
    if not hasattr(XrefIndex, "add_function_refs"):
        return "XrefIndex.add_function_refs"
    if not hasattr(crashlink.decomp.inline_calls, "collapsing_disabled"):
        return "decomp.inline_calls.collapsing_disabled"
    if "function_visitor" not in inspect.signature(Bytecode.from_path).parameters:
        return "Bytecode.from_path(function_visitor=...)"
    return None


def _unusable(module) -> "CrashlinkUnavailable":
    return CrashlinkUnavailable(
        f"The crashlink found at {Path(module.__file__).resolve().parent} is too old for hlmod-sdk "
        f"(missing {_missing_api(module)}).\n"
        "  The release on PyPI is older than the copy hlmod ships, so `pip install crashlink` does not help. Use one of:\n"
        f"    - export {ENV_CRASHLINK}=<directory that contains hlmod's crashlink package> "
        "(`vendor/crashlink` of an hlmod checkout)\n"
        "    - reinstall hlmod into the game with `hlmod-sdk install` (without the no-base-mods tweak); "
        "it installs mods/_vendor/crashlink, which is searched first\n"
        "    - uninstall the old package: pip uninstall crashlink")


def import_crashlink(mods_dirs: Iterable[str] = (), env: dict | None = None):
    """Imports crashlink from, in order: `$HLMOD_CRASHLINK`, an install's
    `mods/_vendor`, the repository's vendored copy, an installed package.
    A copy that lacks the API the SDK uses (an old PyPI release) is rejected."""
    env = os.environ if env is None else env
    module = sys.modules.get("crashlink")
    if module is None:
        for root in _crashlink_roots(env, mods_dirs):
            if (root / "crashlink" / "__init__.py").exists():
                if str(root) not in sys.path:
                    sys.path.insert(0, str(root))
                import crashlink as module
                break
        else:
            if importlib.util.find_spec("crashlink") is None:
                raise CrashlinkUnavailable(
                    "crashlink is needed to index a bytecode for the first time and to run `show`, but it was not found.\n"
                    f"  Looked in: ${ENV_CRASHLINK}, <install>/mods/_vendor, the repo's vendor/crashlink, and installed packages.\n"
                    "  Fix one of:\n"
                    "    - reinstall hlmod into the game with `hlmod-sdk install` (installs mods/_vendor/crashlink; "
                    "the no-base-mods tweak leaves it out)\n"
                    f"    - export {ENV_CRASHLINK}=<directory that contains the crashlink package>  "
                    "(`vendor/crashlink` of an hlmod checkout after `git submodule update --init vendor/crashlink`)\n"
                    "  The `crashlink` release on PyPI is too old for hlmod, so `pip install crashlink` is not an option.\n"
                    "  Bytecode that is already indexed (~/.cache/hlmod-sdk) can still be searched without it.")
            import crashlink as module
    if _missing_api(module) is not None:
        raise _unusable(module)
    return module


def looks_like_bytecode(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(3) == b"HLB"
    except OSError:
        return False


def locate_bytecode(game_dir: str | Path) -> Path:
    """The original bytecode inside a game directory (never hlmod's patched copy)."""
    game = Path(game_dir)
    if not game.is_dir():
        raise BytecodeNotFound(f"{game} is not a directory.")
    preferred = game / "hlboot.dat"
    if preferred.is_file() and looks_like_bytecode(preferred):
        return preferred
    found = sorted(p for p in game.iterdir()
                   if p.is_file() and p.suffix.lower() in (".hl", ".dat") and looks_like_bytecode(p))
    if len(found) == 1:
        return found[0]
    if not found:
        raise BytecodeNotFound(f"No HashLink bytecode (hlboot.dat, *.hl, *.dat) in {game}; pass --bytecode <file>.")
    raise BytecodeNotFound(f"Several bytecode files in {game} ({', '.join(p.name for p in found)}); pass --bytecode <file>.")


def refuse_patched_copy(path: Path) -> None:
    if "hlmod_cache" in path.resolve().parts:
        raise BytecodeNotFound(
            f"{path} is under hlmod_cache: that is hlmod's patched copy. Index the original hlboot.dat instead.")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def cache_dir(env: dict | None = None, platform: str | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get(ENV_CACHE):
        return Path(env[ENV_CACHE])
    plat = platform if platform is not None else sys.platform
    if plat == "win32":
        base = env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "hlmod-sdk" / "cache"
    if plat == "darwin":
        return Path.home() / "Library" / "Caches" / "hlmod-sdk"
    return Path(env.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "hlmod-sdk"


# ── stub naming (mirrors hlmod-hl/python/stub_renderer.py) ──────────────────

_GLOBAL_NAMES = frozenset(dir(builtins)) | {
    "hlmod", "HlPtr", "HlObject", "HlVirtual", "HlArray", "HlBytes", "HlEnum", "HlDynObject", "HlRef", "hltype",
    "hlfunction", "Any", "Callable", "ClassVar", "Never", "TYPE_CHECKING",
}


def _escaped(name: str) -> str:
    return "_hx_" + name.encode("utf-8").hex()


def stub_identifier(name: str) -> str:
    if (name.startswith("_hx_") or "S_" in name
            or (name.endswith("_") and keyword.iskeyword(name[:-1]))
            or (name.startswith("__") and not name.endswith("__"))):
        return _escaped(name)
    safe = name.replace("$", "S_")
    if not safe.isidentifier():
        return _escaped(name)
    return safe + "_" if keyword.iskeyword(safe) else safe


def stub_global_identifier(name: str) -> str:
    safe = stub_identifier(name)
    if safe in _GLOBAL_NAMES or safe.startswith(("_hl_", "_hlmod_", "_T", "_Base", "__")):
        return _escaped(name)
    return safe


def stub_locations(named_objs: list[tuple[int, str]]) -> dict[int, tuple[str, str]]:
    """`type index -> (stub module, class name)` for the named obj types (in type order),
    exactly as the stub generator lays them out (static companions share the instance's module)."""
    named = {name: index for index, name in named_objs if name != "String"}
    instance_of: dict[int, int] = {}
    for name, index in named.items():
        package, _, short = name.rpartition(".")
        pair = named.get((package + "." if package else "") + "$" + short)
        if pair is not None and not short.startswith("$"):
            instance_of[pair] = index
    locations: dict[int, tuple[str, str]] = {}
    occupied: set[tuple[str, ...]] = set()
    for index, name in named_objs:
        if name == "String" or index in instance_of:
            continue
        parts = tuple(stub_identifier(part) for part in name.split("."))
        parts = (*parts[:-1], stub_global_identifier(name.rsplit(".", 1)[-1]))
        while parts in occupied:
            parts = (*parts[:-1], f"{parts[-1]}_{index}")
        occupied.add(parts)
        locations[index] = ("stubs." + ".".join(parts), parts[-1])
    for static, instance in instance_of.items():
        if instance in locations:
            module, name = locations[instance]
            locations[static] = (module, f"_{name}Static")
    return locations


# ── schema ──────────────────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE types(
  tindex INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, lname TEXT NOT NULL,
  super INTEGER, depth INTEGER NOT NULL, nfields INTEGER NOT NULL, nmethods INTEGER NOT NULL,
  nstatics INTEGER NOT NULL, nalloc INTEGER NOT NULL, companion INTEGER, instance INTEGER,
  stub_module TEXT, stub_class TEXT, detail TEXT);
CREATE TABLE functions(
  findex INTEGER PRIMARY KEY, name TEXT, lname TEXT, short TEXT, owner INTEGER, kind TEXT NOT NULL,
  type_index INTEGER, params TEXT NOT NULL, ret TEXT NOT NULL, has_ref INTEGER NOT NULL,
  file TEXT, line INTEGER, nops INTEGER NOT NULL, ncallers INTEGER NOT NULL, ncallees INTEGER NOT NULL,
  resolves_to INTEGER, depth INTEGER NOT NULL);
CREATE INDEX functions_lname ON functions(lname);
CREATE TABLE edges(caller INTEGER NOT NULL, callee INTEGER NOT NULL, n INTEGER NOT NULL);
CREATE INDEX edges_caller ON edges(caller);
CREATE INDEX edges_callee ON edges(callee);
CREATE TABLE fields(name TEXT NOT NULL, lname TEXT NOT NULL, tindex INTEGER NOT NULL, slot INTEGER NOT NULL,
  type TEXT NOT NULL, reads INTEGER NOT NULL, writes INTEGER NOT NULL);
CREATE INDEX fields_lname ON fields(lname);
CREATE TABLE strings(sid INTEGER PRIMARY KEY, text TEXT NOT NULL, ltext TEXT NOT NULL, nconst INTEGER NOT NULL,
  nrefs INTEGER NOT NULL);
CREATE TABLE string_refs(sid INTEGER NOT NULL, findex INTEGER NOT NULL, via TEXT NOT NULL, gindex INTEGER, n INTEGER NOT NULL);
CREATE INDEX string_refs_sid ON string_refs(sid);
"""

_KIND_NAMES = {0: "Void", 1: "hl.UI8", 2: "hl.UI16", 3: "Int", 4: "hl.I64", 5: "Single", 6: "Float", 7: "Bool",
               8: "hl.Bytes", 9: "Dynamic", 12: "hl.NativeArray", 13: "hl.Type", 16: "hl.DynObj"}
_FUN, _OBJ, _REF, _VIRTUAL, _ABSTRACT, _ENUM, _NULL, _METHOD, _STRUCT, _DYN = 10, 11, 14, 15, 17, 18, 19, 20, 21, 9


class _TypeNamer:
    """Haxe-ish rendering of HashLink types, memoised per type index."""

    def __init__(self, code):
        self.code = code
        self.memo: dict[int, str] = {}

    def __call__(self, index: int) -> str:
        cached = self.memo.get(index)
        if cached is not None:
            return cached
        self.memo[index] = "?"  # recursion guard (self-referencing virtuals)
        text = self._render(index)
        self.memo[index] = text
        return text

    def _render(self, index: int) -> str:
        t = self.code.types[index]
        kind, d = t.kind.value, t.definition
        if kind in (_OBJ, _STRUCT, _ABSTRACT, _ENUM):
            return d.name.resolve(self.code)
        if kind in (_FUN, _METHOD):
            return "(" + ", ".join(self(a.value) for a in d.args) + ") -> " + self(d.ret.value)
        if kind == _REF:
            return f"hl.Ref<{self(d.type.value)}>"
        if kind == _NULL:
            return f"Null<{self(d.type.value)}>"
        if kind == _VIRTUAL:
            fields = [f"{f.name.resolve(self.code)}: {self(f.type.value)}" for f in d.fields[:3]]
            more = ", ..." if len(d.fields) > 3 else ""
            return "{ " + ", ".join(fields) + more + " }"
        return _KIND_NAMES.get(kind, f"<type {kind}>")


def _param_names(code, func, nparams: int, offset: int) -> list[str]:
    """Source parameter names from the debug `assigns` (position <= 0 marks parameters)."""
    names: list[str] = []
    if func.has_debug and func.assigns:
        names = [name.resolve(code) for name, pos in func.assigns if pos.value <= 0]
    wanted = nparams - offset
    if len(names) == wanted:
        return names
    return [f"a{i}" for i in range(wanted)]


def _claims(code) -> dict[int, tuple[int, str, str]]:
    """findex -> (owner type, field name, "proto"|"binding"), exactly as the native loader assigns names."""
    claim: dict[int, tuple[int, str, str]] = {}
    for ti, t in enumerate(code.types):
        if t.kind.value not in (_OBJ, _STRUCT):
            continue
        d = t.definition
        for proto in d.protos:
            claim[proto.findex.value] = (ti, proto.name.resolve(code), "proto")
        if d.bindings:
            flat = d.resolve_fields(code)
            for binding in d.bindings:
                try:
                    field = flat[binding.field.value]
                except IndexError:
                    continue
                if field.type.resolve(code).kind.value in (_FUN, _DYN):
                    claim[binding.findex.value] = (ti, field.name.resolve(code), "binding")
    return claim


class _FunctionScan:
    """Receives every function while crashlink streams the bytecode and keeps only what the index
    needs (call edges, string uses, field/alloc/global counters, names and positions), so function
    bodies are never held in memory together."""

    def __init__(self) -> None:
        self.ready = False
        self.calls: dict[int, dict[int, int]] = {}         # caller -> {callee: n}
        self.string_uses: dict[int, dict[tuple, int]] = {}  # string id -> {(findex, via, None): n}
        self.string_global_reads: dict[int, dict[int, int]] = {}  # string-typed global -> {findex: n}
        self.allocs: dict[int, int] = {}                    # type -> allocation sites
        self.field_reads: dict[tuple[int, int], int] = {}
        self.field_writes: dict[tuple[int, int], int] = {}
        self.info: dict[int, tuple[list[str], str | None, int | None]] = {}  # claimed findex -> params, file, line

    def prepare(self, code) -> None:
        self.ready = True
        self.claim = _claims(code)
        self.defn_to_ti = {id(t.definition): ti for ti, t in enumerate(code.types)}
        self.owner_cache: dict = {}
        self.debug_files = code.debugfiles.value if code.debugfiles else []
        self.string_globals = set()
        for g, ref in enumerate(code.global_types):
            definition = code.types[ref.value].definition
            if getattr(definition, "name", None) is not None and definition.name.resolve(code) == "String":
                self.string_globals.add(g)

    def __call__(self, code, func) -> None:
        from crashlink.core import RefKind, SourceKind, TargetKind, XrefIndex
        if not self.ready:
            self.prepare(code)
        fi = func.findex.value
        refs = XrefIndex()
        XrefIndex.add_function_refs(refs, code, func, self.defn_to_ti, self.owner_cache)
        calls: dict[int, int] = {}
        via_names = {RefKind.STRING_USE: "load", RefKind.DYN_FIELD_READ: "dynget", RefKind.DYN_FIELD_WRITE: "dynset"}
        for ref in refs.refs_from(SourceKind.FUNCTION, fi):
            kind, target = ref.ref_kind, ref.target_index
            if ref.target_kind == TargetKind.FUNCTION:
                if kind in (RefKind.CALL, RefKind.CALL_VIRTUAL, RefKind.CLOSURE) and target != fi:
                    calls[target] = calls.get(target, 0) + 1
            elif ref.target_kind == TargetKind.STRING:
                bucket = self.string_uses.setdefault(target, {})
                key = (fi, via_names.get(kind, "load"), None)
                bucket[key] = bucket.get(key, 0) + 1
            elif ref.target_kind == TargetKind.TYPE:
                if kind == RefKind.ALLOC:
                    self.allocs[target] = self.allocs.get(target, 0) + 1
            elif ref.target_kind == TargetKind.FIELD:
                key = (target, ref.target_aux)
                if kind == RefKind.FIELD_READ:
                    self.field_reads[key] = self.field_reads.get(key, 0) + 1
                elif kind == RefKind.FIELD_WRITE:
                    self.field_writes[key] = self.field_writes.get(key, 0) + 1
            elif ref.target_kind == TargetKind.GLOBAL:
                if kind == RefKind.GLOBAL_READ and target in self.string_globals:
                    reads = self.string_global_reads.setdefault(target, {})
                    reads[fi] = reads.get(fi, 0) + 1
        if calls:
            self.calls[fi] = calls
        if fi in self.claim:
            arg_types = func.type.resolve(code).definition.args
            _, _, how = self.claim[fi]
            has_this = how == "proto" or (how == "binding" and self.claim[fi][1] == "__constructor__")
            file = line = None
            if func.has_debug and func.debuginfo and func.debuginfo.value:
                first = func.debuginfo.value[0]
                try:
                    file, line = self.debug_files[first.value], first.line
                except IndexError:
                    pass
            self.info[fi] = (_param_names(code, func, len(arg_types), 1 if has_this else 0), file, line)


def build_index(bytecode: Path, db_path: Path, sha256: str, progress: Progress = lambda text: None,
                mods_dirs: Iterable[str] = ()) -> None:
    """Parses `bytecode` with crashlink and writes the index to `db_path` atomically."""
    crashlink = import_crashlink(mods_dirs)
    from crashlink.core import Bytecode

    started = time.monotonic()
    progress(f"Parsing {bytecode.name} with crashlink ({bytecode.stat().st_size // (1 << 20)} MB)...")
    scan = _FunctionScan()
    code = Bytecode.from_path(str(bytecode), init_globals=False, function_visitor=scan)
    if not scan.ready:
        scan.prepare(code)
    gc.collect()
    progress(f"  parsed in {time.monotonic() - started:.1f}s: {len(code.functions)} functions, {len(code.types)} types")
    progress("Building index...")
    type_name = _TypeNamer(code)
    ntypes = len(code.types)

    # ── type table ──
    objs = [(i, t.definition.name.resolve(code)) for i, t in enumerate(code.types) if t.kind.value == _OBJ]
    locations = stub_locations(objs)
    by_name = {name: i for i, name in objs}
    depth_memo: dict[int, int] = {}

    def depth_of(index: int) -> int:
        chain, cur = [], index
        while cur >= 0 and cur not in depth_memo:
            chain.append(cur)
            d = code.types[cur].definition
            cur = d.super.value if d.super.value >= 0 and code.types[d.super.value].kind.value in (_OBJ, _STRUCT) else -1
            if len(chain) > 512:
                break
        base = depth_memo.get(cur, -1) + 1 if cur >= 0 else 0
        for step, node in enumerate(reversed(chain)):
            depth_memo[node] = base + step
        return depth_memo[index]

    type_rows, field_rows = [], []
    for ti, t in enumerate(code.types):
        kind, d = t.kind.value, t.definition
        if kind in (_OBJ, _STRUCT):
            name = d.name.resolve(code)
            short = name.rsplit(".", 1)[-1]
            label = "struct" if kind == _STRUCT else ("static" if short.startswith("$") else "class")
            pair = None
            if label == "static":
                pair = by_name.get(name.rsplit(".", 1)[0] + "." + short[1:] if "." in name else short[1:])
            else:
                pair = by_name.get((name.rpartition(".")[0] + "." if "." in name else "") + "$" + short)
            module, stub_class = locations.get(ti, (None, None))
            type_rows.append((ti, label, name, name.lower(), d.super.value if d.super.value >= 0 else None, depth_of(ti),
                              len(d.fields), len(d.protos), len(d.bindings), scan.allocs.get(ti, 0),
                              pair if label != "static" else None, pair if label == "static" else None,
                              module, stub_class, None))
            for slot, field in enumerate(d.fields):
                fname = field.name.resolve(code)
                field_rows.append((fname, fname.lower(), ti, slot, type_name(field.type.value),
                                   scan.field_reads.get((ti, slot), 0), scan.field_writes.get((ti, slot), 0)))
        elif kind == _ENUM:
            name = d.name.resolve(code)
            constructs = [[c.name.resolve(code), [type_name(p.value) for p in c.params]] for c in d.constructs]
            type_rows.append((ti, "enum", name, name.lower(), None, 0, 0, 0, 0, 0, None, None, None, None,
                              json.dumps(constructs)))
        elif kind == _ABSTRACT:
            name = d.name.resolve(code)
            type_rows.append((ti, "abstract", name, name.lower(), None, 0, 0, 0, 0, 0, None, None, None, None, None))
        elif kind == _VIRTUAL:
            names = [f.name.resolve(code) for f in d.fields]
            name = "{" + ", ".join(names) + "}"
            if len(name) > 120:
                name = name[:117] + "..}"
            detail = json.dumps([[n, type_name(f.type.value)] for n, f in zip(names, d.fields)])
            type_rows.append((ti, "virtual", name, name.lower(), None, 0, len(names), 0, 0, 0, None, None, None, None,
                              detail))
    progress(f"  {len(type_rows)} types, {len(field_rows)} fields")

    # ── function names, exactly as the native loader assigns them ──
    claim = scan.claim
    func_rows, edge_rows = [], []
    first_for_name: dict[str, int] = {}
    named: list[tuple[int, str]] = []  # (row index, hook name) of named functions
    callers_count: dict[int, int] = {}
    callees_count: dict[int, int] = {}
    for fi, calls in scan.calls.items():
        callees_count[fi] = len(calls)
        for callee, n in calls.items():
            edge_rows.append((fi, callee, n))
            callers_count[callee] = callers_count.get(callee, 0) + 1
    for func in code.functions:
        fi = func.findex.value
        owner = claim.get(fi)
        if owner is None:
            continue  # closures and other unclaimed functions: not addressable by name
        owner_ti, member, how = owner
        owner_name = code.types[owner_ti].definition.name.resolve(code)
        hook_name = f"{owner_name}.{member}"
        first_for_name.setdefault(hook_name, fi)
        fun_def = func.type.resolve(code).definition
        arg_types = [a.value for a in fun_def.args]
        is_ctor = how == "binding" and member == "__constructor__"
        has_this = how == "proto" or is_ctor
        kind = "constructor" if is_ctor else ("method" if how == "proto" else "static")
        names, file, line = scan.info[fi]
        params = []
        for position, arg in enumerate(arg_types):
            if has_this and position == 0:
                params.append(["this", type_name(arg)])
            else:
                params.append([names[position - (1 if has_this else 0)], type_name(arg)])
        has_ref = any(code.types[a].kind.value == _REF for a in arg_types)
        func_rows.append([fi, hook_name, hook_name.lower(), member, owner_ti, kind, func.type.value,
                          json.dumps(params), type_name(fun_def.ret.value), int(has_ref), file, line, func.nops.value,
                          callers_count.get(fi, 0), callees_count.get(fi, 0), None,
                          depth_of(owner_ti) if code.types[owner_ti].kind.value in (_OBJ, _STRUCT) else 0])
    for row in func_rows:
        row[15] = first_for_name[row[1]]
    for native in code.natives:
        lib, name = native.lib.resolve(code), native.name.resolve(code)
        fi = native.findex.value
        fun_def = native.type.resolve(code).definition
        params = [[f"a{i}", type_name(a.value)] for i, a in enumerate(a for a in fun_def.args)]
        has_ref = any(code.types[a.value].kind.value == _REF for a in fun_def.args)
        func_rows.append([fi, None, f"{lib}.{name}".lower(), name, None, "native", native.type.value,
                          json.dumps(params), type_name(fun_def.ret.value), int(has_ref), lib, None, 0,
                          callers_count.get(fi, 0), 0, None, 0])
    progress(f"  {len(func_rows)} named functions and natives, {len(edge_rows)} call edges")

    # ── strings: direct loads/dyn field names plus the constant-table indirection ──
    string_type_ok = {}
    const_of: dict[int, list[int]] = {}  # string table index -> constant globals holding it
    for const in code.constants:
        g = const._global.value
        gdef = code.global_types[g].resolve(code).definition
        if g not in string_type_ok:
            string_type_ok[g] = getattr(gdef, "name", None) is not None and gdef.name.resolve(code) == "String"
        if string_type_ok[g] and const.fields:
            const_of.setdefault(const.fields[0].value, []).append(g)
    refs_by_sid = scan.string_uses
    string_rows, ref_rows = [], []
    strings = code.strings.value
    for sid in sorted(set(refs_by_sid) | set(const_of)):
        if sid >= len(strings):
            continue
        bucket = refs_by_sid.get(sid, {})
        for g in const_of.get(sid, ()):
            for reader, n in scan.string_global_reads.get(g, {}).items():
                key = (reader, "const", g)
                bucket[key] = bucket.get(key, 0) + n
        text = strings[sid]
        string_rows.append((sid, text, text.lower(), len(const_of.get(sid, ())), sum(bucket.values())))
        ref_rows.extend((sid, fi, via, g, n) for (fi, via, g), n in bucket.items())
    progress(f"  {len(string_rows)} referenced strings ({len(const_of)} via constant globals)")

    meta = {"schema": SCHEMA_VERSION, "sha256": sha256, "size": bytecode.stat().st_size, "source_path": str(bytecode),
            "bytecode_version": code.version, "has_debug": int(bool(code.has_debug_info)), "ntypes": ntypes,
            "nfunctions": len(code.functions), "nnatives": len(code.natives), "built_at": int(time.time()),
            "crashlink": getattr(crashlink, "__version__", "unknown")}
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(".db.tmp")
    if tmp.exists():
        tmp.unlink()
    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(_SCHEMA)
        conn.executemany("INSERT INTO types VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", type_rows)
        conn.executemany("INSERT INTO functions VALUES(" + ",".join("?" * 17) + ")", func_rows)
        conn.executemany("INSERT INTO edges VALUES(?,?,?)", edge_rows)
        conn.executemany("INSERT INTO fields VALUES(?,?,?,?,?,?,?)", field_rows)
        conn.executemany("INSERT INTO strings VALUES(?,?,?,?,?)", string_rows)
        conn.executemany("INSERT INTO string_refs VALUES(?,?,?,?,?)", ref_rows)
        conn.executemany("INSERT INTO meta VALUES(?,?)", [(k, str(v)) for k, v in meta.items()])
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp, db_path)
    progress(f"Index written to {db_path} ({db_path.stat().st_size // 1024} KB) in {time.monotonic() - started:.1f}s")


# ── opening / reuse ─────────────────────────────────────────────────────────


def _read_meta(db_path: Path) -> dict | None:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        return dict(conn.execute("SELECT key, value FROM meta"))
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _drop_stale(directory: Path, keep: Path, source_path: str) -> None:
    """The bytecode at `source_path` changed: forget indexes of its previous contents."""
    for other in directory.glob("*.db"):
        if other == keep:
            continue
        meta = _read_meta(other)
        if meta is not None and meta.get("source_path") == source_path:
            try:
                other.unlink()
            except OSError:
                pass


def ensure_index(bytecode: Path, *, progress: Progress = lambda text: None, mods_dirs: Iterable[str] = (),
                 env: dict | None = None, rebuild: bool = False) -> "Index":
    """Opens the index for `bytecode`, building it first when the cache has none for its SHA-256."""
    bytecode = Path(bytecode)
    if not bytecode.is_file():
        raise BytecodeNotFound(f"Bytecode file not found: {bytecode}")
    refuse_patched_copy(bytecode)
    sha = sha256_file(bytecode)
    directory = cache_dir(env)
    db_path = directory / f"{sha}.db"
    meta = None if rebuild else _read_meta(db_path)
    if meta is None or meta.get("schema") != str(SCHEMA_VERSION):
        progress(f"No index for {bytecode.name} (sha256 {sha[:12]}): building it once, this takes a while...")
        build_index(bytecode, db_path, sha, progress, mods_dirs)
        _drop_stale(directory, db_path, str(bytecode))
    return Index(db_path, bytecode)


class Index:
    """Read-only query handle over one index database."""

    def __init__(self, db_path: Path, bytecode: Path | None = None):
        self.path = Path(db_path)
        self.bytecode = bytecode
        self.conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        self.meta = dict(self.conn.execute("SELECT key, value FROM meta").fetchall())

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Index":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
