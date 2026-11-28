"""Run native fixture suites with the stock (JIT, -O2) `hl` under valgrind.

Default tool is memcheck (--smc-check=all-non-file so the HL JIT's generated code is re-translated; hlmod's
sanitizer-friendly jit.c emits no REX.W on xmm-to-xmm instructions, which Valgrind cannot decode). `--tool helgrind`
or `--tool drd` check the watchdog and profiler-sampler threads. Prints the distinct error contexts that remain after
tests/sanitize/valgrind.supp; exit status is non-zero if any suite fails or any error context remains.
"""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
ERROR_HEAD = re.compile(r"^==\d+== (Conditional jump|Use of uninitialised|Invalid|Syscall param|Mismatched|Source and destination|"
                        r"Possible data race|Lock order|Thread #\d+|.*data race|.* conflicts with)", re.M)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hl", type=Path, default=ROOT / "hlmod-hl/build/bin/hl")
    parser.add_argument("--suites", nargs="*", default=["value", "bridge"])
    parser.add_argument("--tool", default="memcheck", choices=["memcheck", "helgrind", "drd"])
    parser.add_argument("--log-dir", type=Path, default=ROOT / "hlmod-hl/build/valgrind-logs")
    parser.add_argument("--valgrind", default=shutil.which("valgrind") or "/usr/bin/valgrind")
    args = parser.parse_args()

    shutil.rmtree(args.log_dir, ignore_errors=True)
    args.log_dir.mkdir(parents=True)
    options = [f"--tool={args.tool}", "--error-exitcode=99", "--num-callers=30", "--smc-check=all-non-file", "--fair-sched=yes",
               f"--suppressions={ROOT / 'tests/sanitize/valgrind.supp'}", f"--log-file={args.log_dir}/%p.log"]
    if args.tool == "memcheck":
        options.append("--track-origins=yes")
    wrapper = args.log_dir / "hl-valgrind"
    wrapper.write_text("#!/bin/bash\nexec " + " ".join([args.valgrind] + options + [str(args.hl.resolve())]) + ' "$@"\n')
    wrapper.chmod(0o755)

    failed = []
    for suite in args.suites:
        print(f"=== valgrind/{args.tool}: {suite} ===", flush=True)
        result = subprocess.run([sys.executable, str(ROOT / "tests" / suite / "run.py"), "--hl", str(wrapper)],
                                cwd=ROOT)
        if result.returncode:
            failed.append(suite)
    contexts: dict[str, int] = {}
    for log in sorted(args.log_dir.glob("*.log")):
        text = log.read_text(errors="replace")
        for block in re.split(r"\n==\d+== \n", text):
            if ERROR_HEAD.search(block) and "HEAP SUMMARY" not in block.split("\n")[0]:
                lines = [re.sub(r"^==\d+== ", "", l).strip() for l in block.splitlines() if re.search(r"^==\d+==\s+(at|by) ", l)]
                key = "  <- ".join(re.sub(r"^(at|by) 0x[0-9A-F]+: ", "", l) for l in lines[:5])
                head = next((re.sub(r"^==\d+== ", "", l) for l in block.splitlines() if ERROR_HEAD.search(l)), "?")
                contexts[f"{head}\n    {key}"] = contexts.get(f"{head}\n    {key}", 0) + 1
    print("\n=== valgrind error contexts after suppressions ===")
    for key, count in contexts.items():
        print(f"[x{count}] {key}")
    print(f"{len(contexts)} context(s); failed suites: {failed or 'none'}; logs in {args.log_dir}")
    raise SystemExit(1 if failed or contexts else 0)


if __name__ == "__main__":
    main()
