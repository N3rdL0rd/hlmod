"""`hlmod-sdk find` / `hlmod-sdk show`: search a game's bytecode and print what a
mod author needs (hook string, findex, signature, source line, stub import).

Searching only touches the SQLite index (see `bytecode_index`); crashlink is
needed once to build it and again by `show` to decompile.
"""
from __future__ import annotations

import argparse
import contextlib
import difflib
import json
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .bytecode_index import (
    BytecodeNotFound,
    CrashlinkUnavailable,
    Index,
    ensure_index,
    import_crashlink,
    locate_bytecode,
    stub_identifier,
)
from .registry import find_install, list_installs

KINDS = ("function", "type", "string", "field")
_KIND_ORDER = {"function": 0, "type": 1, "field": 2, "string": 3}


class QueryError(ValueError):
    pass


# ── matching and ranking ────────────────────────────────────────────────────


def _tier(name: str, start: int, end: int, segmented: bool) -> int:
    """How well the span `name[start:end]` matches: 0 whole name, 1 qualified suffix (a whole trailing
    `.`-segment run), 2 whole inner segment, 3 prefix of a segment, 4 word boundary, 5 plain substring."""
    n = len(name)
    if start == 0 and end == n:
        return 0
    if segmented:
        seg_start = start == 0 or name[start - 1] in ".$"
        seg_end = end == n or name[end] == "."
        if seg_start and seg_end:
            return 1 if end == n else 2
        if seg_start:
            return 3
    elif start == 0:
        return 3
    prev, cur = name[start - 1], name[start]
    if not prev.isalnum() or (prev.islower() and cur.isupper()):
        return 4
    return 5


class Matcher:
    """Scores names against the query: `score(name, segmented)` -> `(tier, case_miss)` or None."""

    def __init__(self, text: str, mode: str = "substring"):
        if not text:
            raise QueryError("empty query")
        self.text, self.mode, self.lower = text, mode, text.lower()
        self.regex = None
        if mode == "regex":
            try:
                self.regex = re.compile(text, re.IGNORECASE)
            except re.error as error:
                raise QueryError(f"invalid regular expression {text!r}: {error}") from None
        elif mode == "substring" and ("*" in text or "?" in text):
            self.mode = "glob"
            pattern = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in text)
            self.regex = re.compile(pattern, re.IGNORECASE)

    def score(self, name: str, segmented: bool = True) -> tuple[int, int] | None:
        lname = name.lower()
        lq = self.lower
        if self.mode == "exact":
            if lname == lq:
                return (0, 0 if name == self.text else 1)
            if segmented and (lname.endswith("." + lq) or lname.endswith(".$" + lq)):
                return (1, 0 if name.endswith(self.text) else 1)
            return None
        if self.regex is not None:
            best = None
            for count, m in enumerate(self.regex.finditer(name)):
                if m.end() == m.start():
                    continue
                candidate = (_tier(name, m.start(), m.end(), segmented), 0 if self.mode == "regex" else
                             (0 if name[m.start():m.end()] == self.text else 1))
                if best is None or candidate < best:
                    best = candidate
                if count > 20 or best[0] == 0:
                    break
            return best
        if lq not in lname:
            return None
        best = None
        pos = lname.find(lq)
        while pos != -1:
            candidate = (_tier(name, pos, pos + len(lq), segmented), 0 if name[pos:pos + len(lq)] == self.text else 1)
            if best is None or candidate < best:
                best = candidate
            if best[0] == 0:
                break
            pos = lname.find(lq, pos + 1)
        return best


# ── hits ────────────────────────────────────────────────────────────────────


def format_signature(params: list[list[str]], ret: str) -> str:
    return "(" + ", ".join(f"{n}: {t}" for n, t in params) + f") -> {ret}"


class _Lookup:
    def __init__(self, index: Index):
        self.index = index
        self._types: dict[int, Any] = {}
        self._names: dict[int, str | None] = {}

    def type(self, tindex: int | None):
        if tindex is None:
            return None
        if tindex not in self._types:
            self._types[tindex] = self.index.conn.execute("SELECT * FROM types WHERE tindex=?", (tindex,)).fetchone()
        return self._types[tindex]

    def function_name(self, findex: int) -> str | None:
        if findex not in self._names:
            row = self.index.conn.execute("SELECT name, kind, file, short FROM functions WHERE findex=?", (findex,)).fetchone()
            self._names[findex] = None if row is None else (row["name"] or (f"{row['file']}.{row['short']}" if row["kind"] == "native" else None))
        return self._names[findex]

    def stub(self, owner) -> tuple[str, str] | None:
        """(`from stubs.x import Cls`, Cls) for a type row, going through a static companion's instance type."""
        if owner is None:
            return None
        if owner["kind"] == "static" and owner["instance"] is not None:
            owner = self.type(owner["instance"]) or owner
        if not owner["stub_module"]:
            return None
        package = owner["stub_module"].rsplit(".", 1)[0]
        return f"from {package} import {owner['stub_class']}", owner["stub_class"]


def _function_hit(look: _Lookup, row) -> dict:
    params = json.loads(row["params"])
    owner = look.type(row["owner"])
    native = row["kind"] == "native"
    unique = native or row["resolves_to"] == row["findex"]
    name = f"{row['file']}.{row['short']}" if native else row["name"]
    hit: dict[str, Any] = {
        "kind": "function", "name": name, "findex": row["findex"], "type_index": row["type_index"],
        "member_kind": row["kind"], "static": row["kind"] == "static",
        "params": [{"name": n, "type": t} for n, t in params], "return": row["ret"],
        "signature": format_signature(params, row["ret"]), "has_ref_params": bool(row["has_ref"]),
        "file": None if native else row["file"], "line": None if native else row["line"],
        "ncallers": row["ncallers"], "ncallees": row["ncallees"], "stub_import": None,
    }
    hit["source"] = f"{hit['file']}:{hit['line']}" if hit["file"] and hit["line"] is not None else None
    args = [n for n, _ in params if n != "this"] if row["kind"] != "static" and not native else [n for n, _ in params]
    if native:
        target = f'hlmod.native_findex("{row["file"]}", "{row["short"]}")'
        hit["hook_string"] = None
        hit["hookable"] = not row["has_ref"]
        hit["hook_target"] = target
        hit["call_snippet"] = f"hlmod.call({target}, ({', '.join(args)}{',' if len(args) == 1 else ''}))"
    else:
        target = f'"{name}"' if unique else str(row["findex"])
        hit["hook_string"] = name
        hit["hook_unique"] = unique
        hit["resolves_to"] = row["resolves_to"]
        hit["hookable"] = unique and not row["has_ref"]
        hit["hook_target"] = target
        stub = look.stub(owner)
        member = stub_identifier(row["short"])
        if stub:
            hit["stub_import"], cls = stub
            hit["stub_member"] = f"{cls}.{member}" if row["kind"] != "constructor" else cls
            var = (cls[:1].lower() + cls[1:]) if cls.isidentifier() else "obj"
            call = {"method": f"{var}.{member}", "static": f"{cls}.{member}", "constructor": cls}[row["kind"]]
        else:
            call = f"hlmod.call({row['findex']}, ({', '.join(n for n, _ in params)}{',' if len(params) == 1 else ''}))"
        hit["call_snippet"] = f"{call}({', '.join(args)})" if stub else call
    callback_args = ", ".join(["context"] + [n for n, _ in params])
    hit["hook_snippet"] = (f"@hook({hit['hook_target']})\n"
                           f"def on_{re.sub(r'[^0-9A-Za-z_]', '_', row['short']).strip('_') or 'hook'}({callback_args}):\n"
                           f"    return context.call_next({', '.join(n for n, _ in params)})")
    return hit


def _type_hit(look: _Lookup, row) -> dict:
    chain, cur, guard = [], row["super"], 0
    while cur is not None and guard < 64:
        parent = look.type(cur)
        if parent is None:
            break
        chain.append(parent["name"])
        cur, guard = parent["super"], guard + 1
    companion = look.type(row["companion"])
    stub = look.stub(row)
    hit: dict[str, Any] = {
        "kind": "type", "name": row["name"], "type_index": row["tindex"], "type_kind": row["kind"],
        "super_chain": chain, "nfields": row["nfields"], "nmethods": row["nmethods"], "nstatics": None,
        "allocations": row["nalloc"], "stub_import": stub[0] if stub else None,
        "stub_class": stub[1] if stub else None, "stub_module": row["stub_module"],
        "companion": None if companion is None else {"name": companion["name"], "type_index": companion["tindex"]},
    }
    if companion is not None:
        hit["nstatics"] = companion["nmethods"] + companion["nstatics"]
    elif row["kind"] == "static":
        hit["nstatics"] = row["nstatics"]
    if row["kind"] == "static" and row["instance"] is not None:
        instance = look.type(row["instance"])
        hit["instance"] = {"name": instance["name"], "type_index": instance["tindex"]}
    if row["kind"] == "enum" and row["detail"]:
        hit["constructs"] = [{"name": n, "params": p} for n, p in json.loads(row["detail"])]
    if row["kind"] == "virtual" and row["detail"]:
        hit["fields"] = [{"name": n, "type": t} for n, t in json.loads(row["detail"])]
    return hit


def _field_hit(index: Index, name: str) -> dict:
    rows = index.conn.execute(
        "SELECT f.*, t.name AS owner FROM fields f JOIN types t ON t.tindex=f.tindex WHERE f.name=? "
        "ORDER BY f.reads+f.writes DESC, t.name", (name,)).fetchall()
    return {
        "kind": "field", "name": name, "nowners": len(rows),
        "reads": sum(r["reads"] for r in rows), "writes": sum(r["writes"] for r in rows),
        "owners": [{"type": r["owner"], "type_index": r["tindex"], "slot": r["slot"], "field_type": r["type"],
                    "reads": r["reads"], "writes": r["writes"]} for r in rows],
    }


def _string_hit(look: _Lookup, row, max_refs: int = 50) -> dict:
    refs = look.index.conn.execute(
        "SELECT findex, via, gindex, n FROM string_refs WHERE sid=? ORDER BY n DESC, findex", (row["sid"],)).fetchall()
    grouped: dict[int, dict] = {}
    for r in refs:
        entry = grouped.setdefault(r["findex"], {"findex": r["findex"], "function": look.function_name(r["findex"]),
                                                  "uses": []})
        entry["uses"].append({"via": r["via"], "global": r["gindex"], "count": r["n"]})
    consts = sorted({r["gindex"] for r in refs if r["gindex"] is not None})
    return {"kind": "string", "text": row["text"], "string_index": row["sid"], "constant_globals": consts,
            "nconst": row["nconst"], "nfunctions": len(grouped), "references": list(grouped.values())[:max_refs]}


class _Ranked:
    __slots__ = ("rank", "payload")

    def __init__(self, rank, payload):
        self.rank, self.payload = rank, payload


def _search_functions(index: Index, matcher: Matcher) -> list[_Ranked]:
    out = []
    for r in index.conn.execute("SELECT findex, name, short, file, kind, depth, ncallers FROM functions"):
        native = r["kind"] == "native"
        name = f"{r['file']}.{r['short']}" if native else r["name"]
        score = matcher.score(name, True)
        if score is not None:
            out.append(_Ranked((*score, r["depth"], -r["ncallers"], len(name), name), r["findex"]))
    return out


def _search_types(index: Index, matcher: Matcher) -> list[_Ranked]:
    out = []
    for r in index.conn.execute("SELECT tindex, name, kind, depth, nalloc FROM types"):
        score = matcher.score(r["name"], True)
        if score is not None:
            out.append(_Ranked((*score, r["kind"] in ("static", "virtual"), r["depth"], -r["nalloc"], len(r["name"]),
                                r["name"]), r["tindex"]))
    return out


def _search_fields(index: Index, matcher: Matcher) -> list[_Ranked]:
    out = []
    for r in index.conn.execute("SELECT name, SUM(reads+writes) AS uses FROM fields GROUP BY name"):
        score = matcher.score(r["name"], False)
        if score is not None:
            out.append(_Ranked((*score, -(r["uses"] or 0), len(r["name"]), r["name"]), r["name"]))
    return out


def _search_strings(index: Index, matcher: Matcher) -> list[_Ranked]:
    out = []
    for r in index.conn.execute("SELECT sid, text, nrefs FROM strings"):
        score = matcher.score(r["text"], False)
        if score is not None:
            out.append(_Ranked((*score, -r["nrefs"], len(r["text"]), r["text"]), r["sid"]))
    return out


def _inherited_functions(index: Index, query: str, mode: str, direct: set[int]) -> tuple[list[_Ranked], dict[int, list[str]]]:
    """`Class.member` queries also find members the class inherits without overriding (`Hero.update` ->
    the ancestor's `update`, which is what has to be hooked)."""
    if mode not in ("substring", "exact") or "." not in query or "*" in query or "?" in query:
        return [], {}
    class_part, _, member_part = query.rpartition(".")
    if not class_part or not member_part:
        return [], {}
    class_matcher, member_matcher = Matcher(class_part, mode), Matcher(member_part, mode)
    conn = index.conn
    types = {r["tindex"]: r for r in conn.execute("SELECT tindex, name, kind, super FROM types WHERE kind='class'")}
    own: dict[int, dict[str, int]] = {}

    def members(tindex: int) -> dict[str, int]:
        if tindex not in own:
            own[tindex] = {r["short"]: r["findex"] for r in conn.execute(
                "SELECT short, findex FROM functions WHERE owner=? AND kind='method'", (tindex,))}
        return own[tindex]

    inherited_by: dict[int, list[str]] = {}
    best: dict[int, tuple[int, int, int]] = {}  # findex -> (worst tier, case miss, hops) of its best inheriting class
    for tindex, row in types.items():
        class_score = class_matcher.score(row["name"], True)
        if class_score is None or class_score[0] > 2:  # the class part must name the class (or a whole segment of it)
            continue
        seen = set(members(tindex))
        cur, hops = row["super"], 0
        while cur is not None and cur in types and hops < 64:
            hops += 1
            for short, findex in members(cur).items():
                if short in seen:
                    continue
                seen.add(short)
                member_score = member_matcher.score(short, False) if findex not in direct else None
                if member_score is None:
                    continue
                inherited_by.setdefault(findex, []).append(row["name"])
                key = (max(1, class_score[0], member_score[0]), max(class_score[1], member_score[1]), hops)
                best[findex] = min(best.get(findex, key), key)
            cur = types[cur]["super"]
    ranked = []
    for findex, key in best.items():
        info = conn.execute("SELECT name, depth, ncallers FROM functions WHERE findex=?", (findex,)).fetchone()
        ranked.append(_Ranked((*key, -info["ncallers"], len(info["name"]), info["name"]), findex))
    return ranked, inherited_by


_SEARCHERS = {"function": _search_functions, "type": _search_types, "field": _search_fields, "string": _search_strings}


def suggestions(index: Index, query: str, kinds: list[str], limit: int = 5) -> list[str]:
    """'Did you mean': the closest names to a query that matched nothing."""
    q = query.lower()
    dotted = "." in q
    pool: dict[str, str] = {}
    conn = index.conn

    def add(text: str | None) -> None:
        if text:
            pool.setdefault(text.lower(), text)

    if "function" in kinds:
        for r in conn.execute("SELECT name, short FROM functions WHERE name IS NOT NULL"):
            add(r["name"] if dotted else r["short"])
    if "type" in kinds:
        for r in conn.execute("SELECT name FROM types"):
            add(r["name"] if dotted else r["name"].rsplit(".", 1)[-1])
    if "field" in kinds:
        for r in conn.execute("SELECT DISTINCT name FROM fields"):
            add(r["name"])
    if "string" in kinds:
        for r in conn.execute("SELECT text FROM strings WHERE length(text) < 80"):
            add(r["text"])
    close = difflib.get_close_matches(q, list(pool), n=limit, cutoff=0.6)
    return [pool[c] for c in close]


def search(index: Index, query: str, *, kinds: list[str] | None = None, mode: str = "substring", limit: int = 10) -> dict:
    """Runs a query; returns `{"query", "mode", "results": {kind: {"total", "hits"}}, "did_you_mean"}`.
    Each hit also carries a private `_rank` used to pick the overall best hit (dropped by `public`)."""
    kinds = list(kinds or KINDS)
    matcher = Matcher(query, mode)
    look = _Lookup(index)
    results: dict[str, dict] = {}
    for kind in kinds:
        ranked = _SEARCHERS[kind](index, matcher)
        inherited: dict[int, list[str]] = {}
        if kind == "function":
            extra, inherited = _inherited_functions(index, query, matcher.mode, {item.payload for item in ranked})
            ranked = ranked + extra
        ranked.sort(key=lambda item: item.rank)
        hits = []
        for item in ranked[:limit]:
            if kind == "function":
                row = index.conn.execute("SELECT * FROM functions WHERE findex=?", (item.payload,)).fetchone()
                hit = _function_hit(look, row)
                if item.payload in inherited:
                    hit["inherited_by"] = sorted(inherited[item.payload])
            elif kind == "type":
                hit = _type_hit(look, look.type(item.payload))
            elif kind == "field":
                hit = _field_hit(index, item.payload)
            else:
                hit = _string_hit(look, index.conn.execute("SELECT * FROM strings WHERE sid=?", (item.payload,)).fetchone())
            hit["_rank"] = item.rank
            hits.append(hit)
        results[kind] = {"total": len(ranked), "hits": hits}
    out = {"query": query, "mode": matcher.mode, "results": results, "did_you_mean": []}
    if not any(r["total"] for r in results.values()) and matcher.mode in ("substring", "exact"):
        out["did_you_mean"] = suggestions(index, query, kinds)
    return out


def public(result: dict) -> dict:
    """The JSON-serialisable form of `search()` output."""
    clean = json.loads(json.dumps(result, default=list))
    for group in clean["results"].values():
        for hit in group["hits"]:
            hit.pop("_rank", None)
    return clean


def best_hit(result: dict) -> dict | None:
    """The best function or class hit across kinds (what `find --show` decompiles)."""
    candidates = []
    for kind in ("function", "type"):
        group = result["results"].get(kind)
        if group and group["hits"]:
            hit = group["hits"][0]
            if kind == "function" or hit["type_kind"] in ("class", "static"):
                candidates.append(((*hit["_rank"][:2], _KIND_ORDER[kind]), hit))
    return min(candidates, key=lambda c: c[0])[1] if candidates else None


# ── text output ─────────────────────────────────────────────────────────────


def _fn_label(name: str | None, findex: int) -> str:
    return f"{name} (f@{findex})" if name else f"f@{findex}"


def render_function(hit: dict, *, full_hook: bool = False) -> list[str]:
    lines = [f"function  {hit['name']}  f@{hit['findex']}", f"    {hit['signature']}"]
    notes = [{"method": "instance method", "static": "static", "constructor": "constructor", "native": "native"}[hit["member_kind"]]]
    if hit["has_ref_params"]:
        notes.append("by-ref params: hook needs allow_refs=True")
    if hit["member_kind"] != "native" and not hit.get("hook_unique", True):
        notes.append(f"name is shared: findex_for_name -> f@{hit['resolves_to']}, hook by findex")
    elif hit["hookable"]:
        notes.append("hookable")
    if hit.get("inherited_by"):
        shown = ", ".join(hit["inherited_by"][:3]) + (", ..." if len(hit["inherited_by"]) > 3 else "")
        notes.append(f"inherited, not overridden by {shown}: hook this one")
    if hit["source"]:
        notes.insert(0, hit["source"])
    lines.append("    " + " | ".join(notes))
    if full_hook:
        for text in hit["hook_snippet"].splitlines():
            lines.append("    " + text)
    else:
        lines.append(f"    hook   @hook({hit['hook_target']})")
        _, define, ret = hit["hook_snippet"].splitlines()
        lines.append(f"           {define} {ret.strip()}")
    if hit["stub_import"]:
        lines.append(f"    stub   {hit['stub_import']}")
    lines.append(f"    call   {hit['call_snippet']}")
    lines.append(f"    calls  {hit['ncallers']} callers, {hit['ncallees']} callees")
    return lines


def render_type(hit: dict) -> list[str]:
    lines = [f"type  {hit['name']}  t@{hit['type_index']}  [{hit['type_kind']}]"]
    if hit["super_chain"]:
        lines.append("    extends " + " -> ".join(hit["super_chain"]))
    if hit["type_kind"] in ("class", "static", "struct"):
        counts = f"{hit['nfields']} fields, {hit['nmethods']} methods"
        if hit["nstatics"] is not None:
            counts += f", {hit['nstatics']} statics"
        counts += f", {hit['allocations']} allocation sites"
        lines.append("    " + counts)
        if hit["companion"]:
            lines.append(f"    static companion {hit['companion']['name']} t@{hit['companion']['type_index']}")
        if hit.get("instance"):
            lines.append(f"    instance type {hit['instance']['name']} t@{hit['instance']['type_index']}")
    elif hit["type_kind"] == "enum":
        shown = ", ".join(c["name"] + (f"({', '.join(c['params'])})" if c["params"] else "") for c in hit["constructs"][:8])
        more = f", ... (+{len(hit['constructs']) - 8})" if len(hit["constructs"]) > 8 else ""
        lines.append(f"    {len(hit['constructs'])} constructors: {shown}{more}")
    elif hit["type_kind"] == "virtual":
        lines.append("    fields: " + ", ".join(f"{f['name']}: {f['type']}" for f in hit["fields"][:8]))
    if hit["stub_import"]:
        lines.append(f"    stub   {hit['stub_import']}")
    return lines


def render_field(hit: dict, shown: int = 6) -> list[str]:
    lines = [f"field  {hit['name']}  in {hit['nowners']} classes, {hit['reads']} reads, {hit['writes']} writes"]
    for owner in hit["owners"][:shown]:
        lines.append(f"    {owner['type']} (t@{owner['type_index']}) slot {owner['slot']}: {owner['field_type']}  "
                     f"reads {owner['reads']}, writes {owner['writes']}")
    if hit["nowners"] > shown:
        lines.append(f"    ... {hit['nowners'] - shown} more classes (use --json)")
    return lines


def render_string(hit: dict, shown: int = 8) -> list[str]:
    via = f", constant global{'s' if len(hit['constant_globals']) != 1 else ''} " + ", ".join(
        f"g@{g}" for g in hit["constant_globals"][:4]) if hit["constant_globals"] else ""
    lines = [f"string  {hit['text']!r}  s@{hit['string_index']}{via}",
             f"    used by {hit['nfunctions']} function{'s' if hit['nfunctions'] != 1 else ''}"]
    for ref in hit["references"][:shown]:
        uses = ", ".join(f"{u['via']}{' g@' + str(u['global']) if u['global'] is not None else ''}"
                         + (f" x{u['count']}" if u["count"] > 1 else "") for u in ref["uses"])
        lines.append(f"    {_fn_label(ref['function'], ref['findex'])}  [{uses}]")
    if hit["nfunctions"] > shown:
        lines.append(f"    ... {hit['nfunctions'] - shown} more (use --json)")
    return lines


_RENDER = {"function": render_function, "type": render_type, "field": render_field, "string": render_string}


def render_text(result: dict, limit: int) -> str:
    lines: list[str] = []
    for kind in KINDS:
        group = result["results"].get(kind)
        if not group or not group["hits"]:
            continue
        for hit in group["hits"]:
            lines.extend(_RENDER[kind](hit))
        if group["total"] > len(group["hits"]):
            lines.append(f"  ({group['total'] - len(group['hits'])} more {kind} matches; raise --limit)")
        lines.append("")
    if result["did_you_mean"]:
        lines.append(f"No matches for {result['query']!r}. Did you mean: " + ", ".join(result["did_you_mean"]) + "?")
    elif not lines:
        lines.append(f"No matches for {result['query']!r}.")
    return "\n".join(lines).rstrip("\n")


# ── decompilation ───────────────────────────────────────────────────────────


class DecompileTimeout(RuntimeError):
    pass


def _in_thread(work: Callable[[], str], timeout: float) -> str:
    """Runs `work` on a big-stack daemon thread (the decompiler recurses deeply) with a deadline."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = work()
        except BaseException as error:  # noqa: BLE001 - reported to the user, not swallowed
            box["error"] = error

    old = threading.stack_size()
    try:
        threading.stack_size(512 * 1024 * 1024)
    except (ValueError, RuntimeError):
        pass
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        threading.stack_size(old)
    except (ValueError, RuntimeError):
        pass
    thread.join(timeout)
    if thread.is_alive():
        raise DecompileTimeout(f"decompilation did not finish within {timeout:g}s")
    if "error" in box:
        raise box["error"]
    return box["value"]


def decompile(bytecode: Path, *, findex: int | None = None, tindex: int | None = None, timeout: float = 120.0,
              mods_dirs: list[str] = (), full: bool = False) -> str:
    """Pseudo-Haxe for one function (`findex`) or class (`tindex`) via crashlink's decompiler.

    Unless `full`, calls to inline functions are not folded back (that pass first decompiles every inline
    candidate of the whole program, about two thirds of the time to show one function)."""
    import_crashlink(mods_dirs)

    def work() -> str:
        from crashlink import decomp
        from crashlink.core import Bytecode, Obj
        from crashlink.pseudo import pseudo
        from crashlink.decomp.inline_calls import collapsing_disabled
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))
        code = Bytecode.from_path(str(bytecode))
        with contextlib.nullcontext() if full else collapsing_disabled():
            if findex is not None:
                for func in code.functions:
                    if func.findex.value == findex:
                        return pseudo(decomp.IRFunction(code, func))
                raise LookupError(f"f@{findex} is a native or does not exist: nothing to decompile")
            definition = code.types[tindex].definition
            if not isinstance(definition, Obj):
                raise LookupError(f"t@{tindex} is not a class")
            return decomp.IRClass(code, definition).pseudo(max_classes=1)

    return _in_thread(work, timeout)


# ── command line ────────────────────────────────────────────────────────────


@dataclass
class Target:
    bytecode: Path
    mods_dirs: list[str]


def resolve_target(game: str | None, bytecode: str | None) -> Target:
    installs = list_installs()
    mods_dirs = [i.mods_dir for i in installs]
    selected_mods = None
    game_dir = None
    if game:
        try:
            install = find_install(game, installs)
            game_dir, selected_mods = install.path, install.mods_dir
        except LookupError as error:
            candidate = Path(game).expanduser()
            if not candidate.is_dir():
                raise BytecodeNotFound(f"{error} (and {game!r} is not a directory)") from None
            game_dir, selected_mods = str(candidate), str(candidate / "mods")
    elif not bytecode:
        if len(installs) == 1:
            game_dir, selected_mods = installs[0].path, installs[0].mods_dir
        elif not installs:
            raise BytecodeNotFound("No hlmod installs are registered; pass --game <directory> or --bytecode <hlboot.dat>.")
        else:
            raise BytecodeNotFound("Several hlmod installs are registered; pick one with --game "
                                   "(index, path or substring):\n" + "\n".join(
                                       f"  {n}. {i.path}" for n, i in enumerate(installs, start=1)))
    if selected_mods:
        mods_dirs.insert(0, selected_mods)
    path = Path(bytecode).expanduser() if bytecode else locate_bytecode(game_dir)
    return Target(path, mods_dirs)


def _open(args: argparse.Namespace) -> tuple[Index, Target]:
    target = resolve_target(args.game, args.bytecode)

    def progress(text: str) -> None:
        print(f"[hlmod-sdk] {text}", file=sys.stderr, flush=True)

    return ensure_index(target.bytecode, progress=progress, mods_dirs=target.mods_dirs,
                        rebuild=getattr(args, "rebuild_index", False)), target


def _fail(message: str, code: int = 1) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code


def cmd_find(args: argparse.Namespace) -> int:
    kinds = list(KINDS) if args.kind == "all" else [args.kind]
    mode = "regex" if args.regex else "exact" if args.exact else "substring"
    try:
        index, target = _open(args)
    except (BytecodeNotFound, CrashlinkUnavailable) as error:
        return _fail(str(error))
    with index:
        try:
            result = search(index, args.query, kinds=kinds, mode=mode, limit=args.limit)
        except QueryError as error:
            return _fail(str(error), 2)
        found = any(group["total"] for group in result["results"].values())
        if args.json:
            payload = public(result)
            payload["bytecode"] = str(target.bytecode)
            payload["index"] = str(index.path)
            print(json.dumps(payload, indent=2))
        else:
            print(render_text(result, args.limit))
        if args.show:
            top = best_hit(result)
            if top is None:
                print("\n--show: no function or class among the hits.", file=sys.stderr)
            else:
                print("")
                code = _print_decompiled(index, target, top, args.timeout, args.full)
                if code:
                    return code
        return 0 if found else 1


def resolve_function(index: Index, ref: str) -> Any:
    """A `show` argument -> function row: a hook string, `f@N` or a bare findex."""
    conn = index.conn
    match = re.fullmatch(r"(?:f@)?(\d+)", ref.strip())
    if match:
        findex = int(match.group(1))
        row = conn.execute("SELECT * FROM functions WHERE findex=?", (findex,)).fetchone()
        return row if row is not None else findex
    rows = conn.execute("SELECT * FROM functions WHERE name=? ORDER BY findex", (ref,)).fetchall()
    if not rows:
        rows = conn.execute("SELECT * FROM functions WHERE lname=? ORDER BY findex", (ref.lower(),)).fetchall()
    if not rows:
        found = search(index, ref, kinds=["function"], mode="exact", limit=6)["results"]["function"]
        if found["total"] == 1:  # a unique `Class.method` / `method` suffix is accepted too
            return conn.execute("SELECT * FROM functions WHERE findex=?", (found["hits"][0]["findex"],)).fetchone()
        if found["total"] > 1:
            raise QueryError(f"{ref!r} is ambiguous ({found['total']} functions); use the full hook string, e.g.: "
                             + ", ".join(h["name"] for h in found["hits"]))
        return None
    for row in rows:
        if row["resolves_to"] == row["findex"]:
            return row
    return rows[0]


def _print_decompiled(index: Index, target: Target, hit: dict, timeout: float, full: bool = False) -> int:
    if hit["kind"] == "function":
        findex, tindex = hit["findex"], None
        if hit["member_kind"] == "native":
            print(f"{hit['name']} is a native (no bytecode body to decompile).")
            return 0
        label = hit["name"]
    else:
        findex, tindex, label = None, hit["type_index"], hit["name"]
    print(f"[hlmod-sdk] Decompiling {label}: crashlink re-parses the bytecode and builds its analysis caches "
          f"(tens of seconds on a large game, limit {timeout:g}s)...", file=sys.stderr, flush=True)
    print(f"--- pseudo-Haxe for {label} (crashlink decompiler; output can be incomplete) ---", flush=True)
    try:
        print(decompile(target.bytecode, findex=findex, tindex=tindex, timeout=timeout, mods_dirs=target.mods_dirs,
                        full=full))
    except DecompileTimeout as error:
        return _fail(f"{error}. Raise --timeout, or look at the opcodes with crashlink's `disassemble_function`.")
    except CrashlinkUnavailable as error:
        return _fail(str(error))
    except Exception as error:  # the decompiler is documented as incomplete
        return _fail(f"crashlink could not decompile {label}: {type(error).__name__}: {error}\n"
                     "       (disassemble it with crashlink instead)")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    try:
        index, target = _open(args)
    except (BytecodeNotFound, CrashlinkUnavailable) as error:
        return _fail(str(error))
    with index:
        try:
            row = resolve_function(index, args.target)
        except QueryError as error:
            return _fail(str(error))
        look = _Lookup(index)
        if row is None:
            near = suggestions(index, args.target, ["function"])
            return _fail(f"no function named {args.target!r}" + (f"; did you mean: {', '.join(near)}?" if near else ""))
        if isinstance(row, int):  # an index with no name (closure and the like)
            hit = {"kind": "function", "name": f"f@{row}", "findex": row, "member_kind": "closure"}
            print(f"function  f@{row}  (unnamed: closure or compiler-generated, cannot be hooked by name)")
        else:
            hit = _function_hit(look, row)
            print("\n".join(render_function(hit, full_hook=True)))
        findex = hit["findex"]
        conn = index.conn
        for label, column, other in (("callers", "callee", "caller"), ("callees", "caller", "callee")):
            edges = conn.execute(f"SELECT {other} AS other, n FROM edges WHERE {column}=? ORDER BY n DESC, {other}",
                                 (findex,)).fetchall()
            names = [f"{_fn_label(look.function_name(e['other']), e['other'])}" + (f" x{e['n']}" if e["n"] > 1 else "")
                     for e in edges[:args.edges]]
            more = f", ... +{len(edges) - args.edges}" if len(edges) > args.edges else ""
            print(f"{label}: {len(edges)}" + (f"  ({', '.join(names)}{more})" if names else ""))
        print("")
        return _print_decompiled(index, target, hit, args.timeout, args.full)


def add_arguments(subparsers: Any) -> None:
    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--game", help="Registered install (index, path or substring) or a game directory "
                                      "(default: the only registered install)")
        p.add_argument("--bytecode", help="Path to the original bytecode (hlboot.dat, *.hl, *.dat); overrides --game's lookup")
        p.add_argument("--rebuild-index", action="store_true", help="Ignore the cached index and rebuild it")
        p.add_argument("--timeout", type=float, default=120.0, help="Decompilation time limit in seconds (default 120)")
        p.add_argument("--full", action="store_true",
                       help="Also fold copies of inline functions back into calls when decompiling "
                            "(adds about 20 s on a large game)")

    find = subparsers.add_parser("find", help="Search a game's bytecode for functions, types, strings and fields",
                                 description="Search the bytecode of a game for what to hook. Case-insensitive substring by "
                                             "default; `*`/`?` make it a glob (Hero.*update).")
    find.add_argument("query")
    common(find)
    find.add_argument("--kind", choices=("function", "type", "string", "field", "all"), default="all")
    find.add_argument("--limit", type=int, default=10, help="Maximum hits per kind (default 10)")
    find.add_argument("--json", action="store_true", help="Machine-readable output")
    mode = find.add_mutually_exclusive_group()
    mode.add_argument("--regex", action="store_true", help="Treat the query as a regular expression")
    mode.add_argument("--exact", action="store_true", help="Whole name (or trailing dotted segments) must equal the query")
    find.add_argument("--show", action="store_true", help="Also decompile the best function/class hit")
    find.set_defaults(func=cmd_find)

    show = subparsers.add_parser("show", help="Print a function's signature, callers/callees and decompiled pseudo-Haxe")
    show.add_argument("target", help="Hook string (en.Hero.update), `f@123` or a findex")
    common(show)
    show.add_argument("--edges", type=int, default=10, help="Callers/callees to list (default 10)")
    show.set_defaults(func=cmd_show)
