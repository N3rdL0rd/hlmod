"""Pre-launch bytecode patch regression: runs a compiled fixture under the real
`hl` launcher with mods that ship `.hlpatch` files and checks each scenario's
output - patching, caching, name-based portability across builds, and every
loud-failure path."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

PATCH_MUL = textwrap.dedent("""\
    id: {id}
    target: {target}
    {extra}---
    .ops
        {body}
    """)
COMPUTE_MUL = "Mul reg2, reg0, reg1\n    Ret reg2"
COMPUTE_EXPECT = "expect: sha1:696447a1c918e7e1a44c221b694d8005b9a15888\n"


def edit_patch(id: str, target: str, body: str, extra: str = "") -> str:
    return f"id: {id}\ntarget: {target}\nmode: edit\n{extra}---\n{textwrap.dedent(body)}"


EDIT_LINE = re.compile(r"^EDIT (.*)$", re.MULTILINE)
UNPATCHED = "23 7 -101 0 35 42 82"  # what `Edit.*` prints without patches


def edit_output(out: subprocess.CompletedProcess) -> str:
    found = EDIT_LINE.search(out.stdout)
    return found.group(1) if found else "<no EDIT line>"


def hlpatch(bytecode: Path, *args: str) -> str:
    """tools/hlpatch.py output (no mods scanned: only the --patch files)."""
    empty = Path(tempfile.mkdtemp(prefix="hlmod-patches-none-"))
    try:
        done = subprocess.run([sys.executable, str(ROOT / "tools/hlpatch.py"), "--mods", str(empty), args[0], str(bytecode), *args[1:]],
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
    finally:
        shutil.rmtree(empty, ignore_errors=True)
    return done.stdout


def pin_for(bytecode: Path, target: str, body: str) -> str:
    """The `expect-ops:` line `hlpatch check` suggests for an edit body."""
    with tempfile.NamedTemporaryFile("w", suffix=".hlpatch", delete=False) as handle:
        handle.write(edit_patch("pin.probe", target, body))
    try:
        found = re.search(r"expect-ops: \[[^\]]*\]", hlpatch(bytecode, "check", "--patch", handle.name))
    finally:
        os.unlink(handle.name)
    assert found, f"hlpatch check suggested no expect-ops for {target}"
    return found.group(0) + "\n"


def write_mod(work: Path, name: str, patches: dict[str, str], enabled: bool = True, extra_init: str = "") -> None:
    mod = work / "mods" / name
    (mod / "patches").mkdir(parents=True)
    (mod / "__init__.py").write_text(
        f'MOD_INFO = {{"id": "{name}", "dependencies": [], "enabled": {enabled}}}\n{extra_init}')
    for filename, text in patches.items():
        (mod / "patches" / filename).write_text(text)


def patch(id: str, target: str = "$Calc.compute", extra: str = "", body: str = COMPUTE_MUL) -> str:
    return PATCH_MUL.format(id=id, target=target, extra=extra, body=body)


class Env:
    def __init__(self, root: Path, hl: Path, bytecode: Path) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="hlmod-patches-", dir=root))
        self.hl, self.bytecode = hl.resolve(), bytecode
        mods = self.work / "mods"
        mods.mkdir()
        for name in ("hlobj.py", "hlvalues.py"):
            shutil.copy2(ROOT / "mods" / name, mods / name)
        shutil.copytree(ROOT / "mods/modcore", mods / "modcore", ignore=shutil.ignore_patterns("__pycache__"))

    def run(self, *, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "HLMOD_CRASHLINK": str(ROOT / "vendor/crashlink"),
               "HLMOD_CACHE_DIR": str(self.work / "cache"), **(env_extra or {})}
        env.pop("HLMOD_EXTRA_MODS", None)
        return subprocess.run([str(self.hl), str(self.bytecode)], cwd=self.work, env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)


def expect(condition: bool, label: str, output: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {label}\n--- output ---\n{output}")
    print(f"ok: {label}", flush=True)


def scenarios(root: Path, hl: Path, bytecode: Path, mode: str) -> None:
    def fresh(**kw) -> Env:
        return Env(root, hl, bytecode)

    # 1. a patch applies; the second launch is served from the cache
    env = fresh()
    write_mod(env.work, "fx", {"compute.hlpatch": patch("fx.compute", extra=COMPUTE_EXPECT)})
    first = env.run()
    expect("RESULT 42 10" in first.stdout and "applied fx.compute" in first.stdout, f"[{mode}] patch applies", first.stdout)
    second = env.run()
    expect("RESULT 42 10" in second.stdout and "(cached)" in second.stdout, f"[{mode}] second launch is cached", second.stdout)

    # 2. no patches / opt-out: the game is untouched
    plain = env.run(env_extra={"HLMOD_NO_PATCHES": "1"})
    expect("RESULT 13 10" in plain.stdout, f"[{mode}] HLMOD_NO_PATCHES leaves the game unpatched", plain.stdout)

    # 3. a stale `expect` fingerprint is a loud, non-fatal failure for optional patches
    env = fresh()
    wrong = "expect: sha1:" + "0" * 40 + "\n"
    write_mod(env.work, "fx", {"compute.hlpatch": patch("fx.compute", extra=wrong)})
    out = env.run()
    expect("RESULT 13 10" in out.stdout and "NOT APPLIED" in out.stdout and "not the function this patch was written against" in out.stdout,
           f"[{mode}] fingerprint mismatch is loud and skips the patch", out.stdout)

    # 4. required patch that cannot apply stops the launch
    env = fresh()
    write_mod(env.work, "fx", {"missing.hlpatch": patch("fx.missing", target="$Calc.doesNotExist", extra="requires: required\n")})
    out = env.run()
    expect(out.returncode != 0 and "REFUSING TO LAUNCH" in out.stdout and "RESULT" not in out.stdout,
           f"[{mode}] a failed required patch refuses to launch", out.stdout)

    # 5. a typo in a name suggests the right one
    env = fresh()
    write_mod(env.work, "fx", {"typo.hlpatch": patch("fx.typo", body="Call2 reg2, @fn($Calc.comput), reg0, reg1\n    Ret reg2")})
    out = env.run()
    expect("did you mean" in out.stdout and "$Calc.compute" in out.stdout, f"[{mode}] unresolved name suggests alternatives", out.stdout)

    # 6. conflicts: never guess; hlmod.toml resolves; disable works; supersedes works
    env = fresh()
    write_mod(env.work, "a", {"a.hlpatch": patch("a.compute")})
    write_mod(env.work, "b", {"b.hlpatch": patch("b.compute", body="Sub reg2, reg0, reg1\n    Ret reg2")})
    out = env.run()
    expect("RESULT 13 10" in out.stdout and "rewrite $Calc.compute" in out.stdout and "prefer" in out.stdout,
           f"[{mode}] conflicting patches are both skipped, with instructions", out.stdout)
    (env.work / "hlmod.toml").write_text('[patches]\nprefer = { "$Calc.compute" = "b.compute" }\n')
    out = env.run()
    expect("RESULT -1 10" in out.stdout, f"[{mode}] hlmod.toml prefer picks the winner", out.stdout)
    (env.work / "hlmod.toml").write_text('[patches]\ndisable = ["b.compute"]\n')
    out = env.run()
    expect("RESULT 42 10" in out.stdout, f"[{mode}] hlmod.toml disable removes a patch", out.stdout)
    (env.work / "hlmod.toml").unlink()
    write_mod(env.work, "c", {"c.hlpatch": patch("c.compute", extra="supersedes: [a.compute, b.compute]\n", body="Add reg2, reg0, reg0\n    Ret reg2")})
    out = env.run()
    expect("RESULT 12 10" in out.stdout, f"[{mode}] supersedes resolves a conflict", out.stdout)

    # 7. independent targets both apply; a malformed patch file never blocks the rest
    env = fresh()
    write_mod(env.work, "fx", {
        "compute.hlpatch": patch("fx.compute"),
        "other.hlpatch": patch("fx.other", target="$Calc.other", body="Add reg1, reg0, reg0\n    Add reg1, reg1, reg0\n    Ret reg1"),
        "broken.hlpatch": "id: nope\nbogus: 1\n---\n.ops\n    Ret reg0\n",
    })
    out = env.run()
    expect("RESULT 42 15" in out.stdout and "unknown header key" in out.stdout,
           f"[{mode}] two targets apply; a malformed file is reported but harmless", out.stdout)

    # 8. disabled mods contribute nothing
    env = fresh()
    write_mod(env.work, "fx", {"compute.hlpatch": patch("fx.compute")}, enabled=False)
    out = env.run()
    expect("RESULT 13 10" in out.stdout and "Bytecode patches" not in out.stdout, f"[{mode}] disabled mods' patches are ignored", out.stdout)

    # 9. crash-loop guard: a patched launch that never finishes loading mods is quarantined
    env = fresh()
    write_mod(env.work, "fx", {"compute.hlpatch": patch("fx.compute")}, extra_init="raise RuntimeError('boom')\n")
    outputs = [env.run().stdout for _ in range(3)]
    expect("applied fx.compute" in outputs[0] and "applied fx.compute" in outputs[1] and "quarantined" in outputs[2],
           f"[{mode}] a patch set that keeps failing startup is quarantined", "\n\n".join(outputs))


def edit_scenarios(root: Path, hl: Path, bytecode: Path, updated: Path, mode: str) -> None:
    """Op-level (`mode: edit`) patches."""
    def fresh() -> Env:
        return Env(root, hl, bytecode)

    scale = "match: Int $r, 10\nreplace operand 1 with 100\n"
    ret_note = ("reg $unused @prim(void)\ninsert before every Ret:\n    Call1 $unused, @fn($Edit.note), reg0\n")

    # 1. change a constant
    env = fresh()
    write_mod(env.work, "fx", {"scale.hlpatch": edit_patch("fx.scale", "$Edit.scale", scale)})
    out = env.run()
    expect(edit_output(out) == "203 7 -101 0 35 42 82" and "applied fx.scale" in out.stdout,
           f"[{mode}] edit: a constant changes", out.stdout)
    again = env.run()
    expect(edit_output(again) == "203 7 -101 0 35 42 82" and "(cached)" in again.stdout,
           f"[{mode}] edit: the patched bytecode is cached like any other", again.stdout)

    # 2. retarget a call
    env = fresh()
    write_mod(env.work, "fx", {"twice.hlpatch": edit_patch(
        "fx.twice", "$Edit.twice", "retarget call @fn($Edit.helperA) -> @fn($Edit.helperB)\n")})
    out = env.run()
    expect(edit_output(out) == "23 106 -101 0 35 42 82", f"[{mode}] edit: a call is retargeted", out.stdout)

    # 3. insert a call before every return (three of them)
    env = fresh()
    write_mod(env.work, "fx", {"sign.hlpatch": edit_patch("fx.sign", "$Edit.sign", ret_note)})
    out = env.run()
    expect(edit_output(out) == "23 7 -101 4 35 42 82", f"[{mode}] edit: a call is inserted before every Ret", out.stdout)

    # 4. skip a call (its result stays at the default)
    env = fresh()
    write_mod(env.work, "fx", {"skip.hlpatch": edit_patch("fx.skip", "$Edit.twice", "skip call @fn($Edit.helperA) result 40\n")})
    out = env.run()
    expect(edit_output(out) == "23 41 -101 0 35 42 82", f"[{mode}] edit: a call is skipped with a constant result", out.stdout)

    # 5. two non-overlapping edit patches from two mods on one function both apply
    env = fresh()
    write_mod(env.work, "a", {"a.hlpatch": edit_patch("a.x", "$Edit.pair", "match: Int $r, 11\nreplace operand 1 with 12\n")})
    write_mod(env.work, "b", {"b.hlpatch": edit_patch("b.y", "$Edit.pair", "match: Int $r, 7\nreplace operand 1 with 8\n")})
    out = env.run()
    expect(edit_output(out) == "23 7 -101 0 39 42 82" and "NOT APPLIED" not in out.stdout,
           f"[{mode}] edit: two mods edit the same function without conflict", out.stdout)

    # 6. overlapping edit patches are both rejected, naming the op
    env = fresh()
    write_mod(env.work, "a", {"a.hlpatch": edit_patch("a.x", "$Edit.pair", "match: Int $r, 11\nreplace operand 1 with 12\n")})
    write_mod(env.work, "b", {"b.hlpatch": edit_patch("b.y", "$Edit.pair", "match: Int $r, 11\nreplace operand 1 with 13\n")})
    out = env.run()
    expect(edit_output(out) == UNPATCHED and "regions overlap" in out.stdout and "Neither is applied" in out.stdout,
           f"[{mode}] edit: overlapping regions are rejected loudly", out.stdout)

    # 7. an edit patch next to a whole-function patch on the same function is still a conflict
    env = fresh()
    write_mod(env.work, "a", {"a.hlpatch": edit_patch("a.x", "$Edit.pair", "match: Int $r, 11\nreplace operand 1 with 12\n")})
    write_mod(env.work, "b", {"b.hlpatch": patch("b.y", target="$Edit.pair", body="Int reg1, 1\n    Ret reg1")})
    out = env.run()
    expect(edit_output(out) == UNPATCHED and "rewrite $Edit.pair" in out.stdout,
           f"[{mode}] edit: a whole-function patch still conflicts with an edit patch", out.stdout)

    # 8. a wrong expect-ops pin: skipped loudly, game unpatched
    env = fresh()
    pin = f"expect-ops: [sha1:{'0' * 40}]\n"
    write_mod(env.work, "fx", {"scale.hlpatch": edit_patch("fx.scale", "$Edit.scale", scale, pin)})
    out = env.run()
    expect(edit_output(out) == UNPATCHED and "NOT APPLIED" in out.stdout and "matched region changed" in out.stdout
           and "step 1" in out.stdout, f"[{mode}] edit: an expect-ops mismatch is skipped loudly", out.stdout)

    # 9. a pattern that matches nothing / too much: clear messages naming the step
    env = fresh()
    write_mod(env.work, "fx", {
        "none.hlpatch": edit_patch("fx.none", "$Edit.scale", "match: Int $r, 99\ndelete\n"),
        "many.hlpatch": edit_patch("fx.many", "$Edit.sign", "match: Int $r, 0\nreplace operand 1 with 5\n"),
    })
    out = env.run()
    expect(edit_output(out) == UNPATCHED and "pattern `Int $r, 99` not found" in out.stdout and "Closest ops" in out.stdout
           and "matched 3 times" in out.stdout, f"[{mode}] edit: not-found and ambiguous matches are explained", out.stdout)

    # 10. a required edit patch that cannot apply stops the launch
    env = fresh()
    write_mod(env.work, "fx", {"req.hlpatch": edit_patch("fx.req", "$Edit.scale", "match: Int $r, 99\ndelete\n", "requires: required\n")})
    out = env.run()
    expect(out.returncode != 0 and "REFUSING TO LAUNCH" in out.stdout, f"[{mode}] edit: a failed required edit patch refuses to launch", out.stdout)

    # 11. a game update that changes an unrelated op: the edit patch still applies, the whole-function pin does not
    drift_body = "match: Int $r, 10\nreplace operand 1 with 100\n"
    pin = pin_for(bytecode, "$Edit.drift", drift_body)
    whole = hlpatch(bytecode, "fingerprint", "$Edit.drift2")
    fingerprint = re.search(r"expect: (sha1:[0-9a-f]{40})", whole).group(1)
    for build, label, drift, drift2 in ((bytecode, "original", 402, 777), (updated, "updated", 400, 80)):
        env = Env(root, hl, build)
        write_mod(env.work, "fx", {
            "drift.hlpatch": edit_patch("fx.drift", "$Edit.drift", drift_body, pin),
            "drift2.hlpatch": patch("fx.drift2", target="$Edit.drift2", extra=f"expect: {fingerprint}\n",
                                    body="Int reg1, 777\n    Ret reg1"),
        })
        out = env.run()
        expect(edit_output(out).split()[-2:] == [str(drift), str(drift2)] and "applied fx.drift" in out.stdout,
               f"[{mode}] edit: {label} build: drift -> {drift}, drift2 -> {drift2}", out.stdout)
        if label == "updated":
            banner = out.stdout.split("NOT APPLIED")[-1]
            expect("fx.drift2" in banner and "not the function this patch was written against" in banner
                   and "fx.drift (" not in banner, f"[{mode}] edit: only the whole-function pin goes stale on the updated build", out.stdout)


def multi_patch(id: str, *sections: tuple[str, str, str], header: str = "") -> str:
    """A multi-section file: (target, header keys, body) per section."""
    text = f"id: {id}\n{header}"
    for target, extra, body in sections:
        text += f"\n=== target: {target}\n{extra}---\n{textwrap.dedent(body)}"
    return text


OTHER_TRIPLE = "Add reg1, reg0, reg0\n    Add reg1, reg1, reg0\n    Ret reg1\n"
COMPUTE_BODY = ".ops\n    " + COMPUTE_MUL + "\n"
OTHER_BODY = ".ops\n    " + OTHER_TRIPLE
MISSING_BODY = ".ops\n    Ret reg0\n"


def multi_scenarios(root: Path, hl: Path, bytecode: Path, updated: Path, mode: str) -> None:
    def fresh(build: Path = bytecode) -> Env:
        return Env(root, hl, build)

    compute = ("$Calc.compute", COMPUTE_EXPECT, COMPUTE_BODY)
    other = ("$Calc.other", "", OTHER_BODY)

    # 1. a two-section file applies both targets, is cached, and is skipped by HLMOD_NO_PATCHES
    env = fresh()
    write_mod(env.work, "fx", {"multi.hlpatch": multi_patch("fx.multi", compute, other)})
    out = env.run()
    expect("RESULT 42 15" in out.stdout and "applied fx.multi#1, fx.multi#2" in out.stdout and "NOT APPLIED" not in out.stdout,
           f"[{mode}] multi: both sections of one file apply", out.stdout)
    out = env.run()
    expect("RESULT 42 15" in out.stdout and "(cached)" in out.stdout, f"[{mode}] multi: second launch is cached", out.stdout)
    out = env.run(env_extra={"HLMOD_NO_PATCHES": "1"})
    expect("RESULT 13 10" in out.stdout and "Bytecode patches" not in out.stdout,
           f"[{mode}] multi: HLMOD_NO_PATCHES skips every section", out.stdout)
    # editing one section changes the cache key: the new body takes effect
    (env.work / "mods/fx/patches/multi.hlpatch").write_text(multi_patch(
        "fx.multi", compute, ("$Calc.other", "", ".ops\n    Add reg1, reg0, reg0\n    Ret reg1\n")))
    out = env.run()
    expect("RESULT 42 10" in out.stdout and "(cached)" not in out.stdout, f"[{mode}] multi: editing a section invalidates the cache", out.stdout)

    # 2. atomic (the default): two failing sections -> NOTHING applies, ONE report names both
    env = fresh()
    wrong = "expect: sha1:" + "0" * 40 + "\n"
    write_mod(env.work, "fx", {"multi.hlpatch": multi_patch(
        "fx.multi", compute, ("$Calc.other", wrong, OTHER_BODY), ("$Calc.doesNotExist", "", MISSING_BODY))})
    out = env.run()
    banner = out.stdout.split("NOT APPLIED")[-1]
    expect("RESULT 13 10" in out.stdout and "NOT APPLIED" in out.stdout and banner.count("fx.multi (atomic") == 1
           and "not the function this patch was written against" in banner and "target not found" in banner
           and "fx.multi#1" in banner and "applied fx.multi" not in out.stdout,
           f"[{mode}] multi: an atomic file with failing sections applies none and reports all of them once", out.stdout)

    # 3. atomic: false applies the healthy sections
    env = fresh()
    write_mod(env.work, "fx", {"multi.hlpatch": multi_patch(
        "fx.multi", compute, ("$Calc.other", wrong, OTHER_BODY), header="atomic: false\n")})
    out = env.run()
    expect("RESULT 42 10" in out.stdout and "applied fx.multi#1" in out.stdout and "NOT APPLIED" in out.stdout
           and "fx.multi#2" in out.stdout, f"[{mode}] multi: atomic: false applies the other sections", out.stdout)

    # 4. a required multi-section file with one broken section refuses to launch
    env = fresh()
    write_mod(env.work, "fx", {"multi.hlpatch": multi_patch(
        "fx.multi", compute, ("$Calc.doesNotExist", "", MISSING_BODY), header="requires: required\n")})
    out = env.run()
    expect(out.returncode != 0 and "REFUSING TO LAUNCH" in out.stdout and "RESULT" not in out.stdout and "target not found" in out.stdout,
           f"[{mode}] multi: a failed section of a required file refuses to launch", out.stdout)

    # 5. a game update breaks ONE section (the pinned whole-function one): atomic applies none, non-atomic the rest
    drift_body = "match: Int $r, 10\nreplace operand 1 with 100\n"
    pin = pin_for(bytecode, "$Edit.drift", drift_body)
    fingerprint = re.search(r"expect: (sha1:[0-9a-f]{40})", hlpatch(bytecode, "fingerprint", "$Edit.drift2")).group(1)
    sections = (("$Edit.drift", "mode: edit\n" + pin, drift_body),
                ("$Edit.drift2", f"expect: {fingerprint}\n", ".ops\n    Int reg1, 777\n    Ret reg1\n"))
    for build, label, atomic, tail in ((bytecode, "original", True, "402 777"), (updated, "updated", True, "40 80"),
                                       (updated, "updated", False, "400 80")):
        env = fresh(build)
        write_mod(env.work, "fx", {"multi.hlpatch": multi_patch("fx.multi", *sections, header=f"atomic: {str(atomic).lower()}\n")})
        out = env.run()
        expect(edit_output(out).endswith(tail), f"[{mode}] multi: {label} build, atomic={atomic}: drift/drift2 end with {tail}", out.stdout)
        if label == "updated":
            expect("NOT APPLIED" in out.stdout and "fx.multi#2" in out.stdout and "not the function this patch was written against" in out.stdout,
                   f"[{mode}] multi: the stale section is named on the updated build", out.stdout)

    # 6. atomic rollback also covers edit sections that conflict with each other (checked at apply time)
    env = fresh()
    write_mod(env.work, "fx", {"multi.hlpatch": multi_patch(
        "fx.multi", compute,
        ("$Edit.pair", "mode: edit\n", "match: Int $r, 11\nreplace operand 1 with 12\n"),
        ("$Edit.pair", "mode: edit\n", "match: Int $r, 11\nreplace operand 1 with 13\n"))})
    out = env.run()
    expect("RESULT 13 10" in out.stdout and edit_output(out) == UNPATCHED and "regions overlap" in out.stdout
           and "applied fx.multi" not in out.stdout, f"[{mode}] multi: overlapping edit sections reject the whole atomic file", out.stdout)

    # 7. a conflict on one section rejects the atomic file; the other patch is rejected too
    env = fresh()
    write_mod(env.work, "fx", {"multi.hlpatch": multi_patch("fx.multi", compute, other)})
    write_mod(env.work, "b", {"b.hlpatch": patch("b.compute", body="Sub reg2, reg0, reg1\n    Ret reg2")})
    out = env.run()
    expect("RESULT 13 10" in out.stdout and "rewrite $Calc.compute" in out.stdout and "fx.multi#1" in out.stdout and "atomic" in out.stdout,
           f"[{mode}] multi: a conflicting section rejects the whole file", out.stdout)

    # 8. hlmod.toml addresses sections by `<id>#<n>`, `<id>#<name>`, `<id>:<target>` and `aka` ids
    named = multi_patch("fx.multi", ("$Calc.compute", "name: mul\naka: [fx.old-compute]\n", COMPUTE_BODY),
                        ("$Calc.other", "name: triple\n", OTHER_BODY))
    for setting, result in (('"fx.multi#2"', "42 10"), ('"fx.multi#triple"', "42 10"), ('"fx.multi:$Calc.other"', "42 10"),
                            ('"fx.old-compute"', "13 15"), ('"fx.multi"', "13 10")):
        env = fresh()
        write_mod(env.work, "fx", {"multi.hlpatch": named})
        (env.work / "hlmod.toml").write_text(f"[patches]\ndisable = [{setting}]\n")
        out = env.run()
        expect(f"RESULT {result}" in out.stdout, f"[{mode}] multi: disable = [{setting}] -> RESULT {result}", out.stdout)
    env = fresh()
    write_mod(env.work, "fx", {"multi.hlpatch": named})
    write_mod(env.work, "c", {"c.hlpatch": patch("c.compute", extra="supersedes: [fx.multi#mul]\n", body="Add reg2, reg0, reg0\n    Ret reg2")})
    out = env.run()
    expect("RESULT 12 15" in out.stdout, f"[{mode}] multi: supersedes: <id>#<name> takes over one section", out.stdout)

    # 9. crash-loop quarantine: the whole file is the unit
    env = fresh()
    write_mod(env.work, "fx", {"multi.hlpatch": multi_patch("fx.multi", compute, other)}, extra_init="raise RuntimeError('boom')\n")
    outputs = [env.run().stdout for _ in range(3)]
    expect("applied fx.multi#1" in outputs[0] and "fx.multi#2" in outputs[1] and "quarantined" in outputs[2]
           and "applied fx.multi" not in outputs[2], f"[{mode}] multi: repeated startup failures quarantine the whole file", "\n\n".join(outputs))
    quarantine = next((env.work / "cache").rglob("quarantine.json")).read_text()
    expect('"fx.multi"' in quarantine and "fx.multi#" not in quarantine, f"[{mode}] multi: the quarantine unit is the file", quarantine)

    # 10. tooling: check prints per-section status; merge and convert-split round trip through real files
    work = Path(tempfile.mkdtemp(prefix="hlmod-patches-tool-", dir=root))
    (work / "a.hlpatch").write_text(patch("t.compute", extra=COMPUTE_EXPECT))
    (work / "b.hlpatch").write_text(patch("t.other", target="$Calc.other", body=OTHER_TRIPLE.strip().replace("\n", "\n    ")))
    done = subprocess.run([sys.executable, str(ROOT / "tools/hlpatch.py"), "merge", str(work / "a.hlpatch"), str(work / "b.hlpatch"),
                           "--id", "t.both", "-o", str(work / "both.hlpatch")], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    expect(done.returncode == 0 and (work / "both.hlpatch").exists(), f"[{mode}] tools: merge writes a multi-section file", done.stdout)
    checked = hlpatch(bytecode, "check", "--patch", str(work / "both.hlpatch"))
    expect("applied    t.both#1 (compute)" in checked and "applied    t.both#2 (other)" in checked
           and "file t.both: atomic, 2 section(s): all ok" in checked, f"[{mode}] tools: check prints per-section status", checked)
    split_dir = work / "split"
    done = subprocess.run([sys.executable, str(ROOT / "tools/hlpatch.py"), "convert-split", str(work / "both.hlpatch"), "-o", str(split_dir)],
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    names = sorted(path.name for path in split_dir.glob("*.hlpatch"))
    expect(done.returncode == 0 and names == ["compute.hlpatch", "other.hlpatch"], f"[{mode}] tools: convert-split writes single-target files", done.stdout)
    checked = hlpatch(bytecode, "check", "--patch", str(split_dir / "compute.hlpatch"), "--patch", str(split_dir / "other.hlpatch"))
    expect("applied    t.compute" in checked and "applied    t.other" in checked, f"[{mode}] tools: split files apply", checked)
    emitted = hlpatch(bytecode, "fingerprint", "$Calc.compute", "--emit")
    expect(emitted.startswith("=== target: $Calc.compute\nname: compute\nexpect: sha1:") and "\n---\n" in emitted,
           f"[{mode}] tools: fingerprint --emit prints a section skeleton", emitted)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hl", type=Path, default=ROOT / "hlmod-hl/build/bin/hl")
    parser.add_argument("--haxe", default="haxe")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="hlmod-patches-build-") as build:
        for mode in ("debug", "release"):
            print(f"=== Patch fixture: {mode} ===", flush=True)
            bytecode = Path(build) / f"PatchFixture-{mode}.hl"
            subprocess.run([args.haxe, "-cp", str(HERE), "-main", "PatchFixture", "-hl", str(bytecode)]
                           + (["-debug"] if mode == "debug" else []), check=True, timeout=60)
            scenarios(Path(build), args.hl, bytecode, mode)
            updated = Path(build) / f"PatchFixture-{mode}-updated.hl"
            subprocess.run([args.haxe, "-cp", str(HERE), "-main", "PatchFixture", "-D", "UPDATED", "-hl", str(updated)]
                           + (["-debug"] if mode == "debug" else []), check=True, timeout=60)
            edit_scenarios(Path(build), args.hl, bytecode, updated, mode)
            multi_scenarios(Path(build), args.hl, bytecode, updated, mode)
    print("PATCHES_OK")


if __name__ == "__main__":
    main()
