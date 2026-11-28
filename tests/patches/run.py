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
    print("PATCHES_OK")


if __name__ == "__main__":
    main()
