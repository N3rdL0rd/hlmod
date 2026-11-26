"""Pre-launch bytecode patch regression: runs a compiled fixture under the real
`hl` launcher with mods that ship `.hlpatch` files and checks each scenario's
output - patching, caching, name-based portability across builds, and every
loud-failure path."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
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
    print("PATCHES_OK")


if __name__ == "__main__":
    main()
