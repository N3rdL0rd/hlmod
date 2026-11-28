"""Build the ASAN/UBSAN `hl` (optional) and run the native fixture suites under it.

Every suite output is written to a log; ASAN/UBSAN reports are collected, de-duplicated
and printed as a summary. Exit status is non-zero when a suite fails or a report is found
that is not covered by hlmod-hl/sanitizer.supp (see tests/sanitize/README.md).
"""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SUITES = ["value", "harmony", "bridge", "interfaces", "events", "heaps", "repl",
          "uncaught", "profiler", "patches", "devloop", "performance"]
ASAN_OPTIONS = ("detect_leaks=0:detect_stack_use_after_return=0:handle_segv=0:handle_sigfpe=0:"
                "abort_on_error=0:allocator_may_return_null=1:symbolize=1")
REPORT = re.compile(r"ERROR: (?:Address|Leak|Thread)Sanitizer: (.*)|(\S+:\d+:\d+): runtime error: (.*)|WARNING: ThreadSanitizer: (.*)")


def build(build_dir: Path) -> Path:
    hl_dir = ROOT / "hlmod-hl"
    build_dir.mkdir(exist_ok=True)
    flags = "-fsanitize=address,undefined -fno-omit-frame-pointer -g -O1"
    env = {**os.environ, "CFLAGS": flags, "LDFLAGS": "-fsanitize=address,undefined"}
    if not (build_dir / "build.ninja").exists():
        subprocess.run(["cmake", "-G", "Ninja", str(hl_dir), "-DCMAKE_BUILD_TYPE=Debug"], cwd=build_dir, env=env, check=True)
    # fmt.hdll fails to link on some hosts and no suite needs it: build the rest, ignore its failure.
    subprocess.run(["ninja", "-k", "0"], cwd=build_dir, env=env)
    hl = build_dir / "bin/hl"
    if not hl.exists():
        raise SystemExit("sanitized hl was not built")
    return hl


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, default=ROOT / "hlmod-hl/build-asan")
    parser.add_argument("--no-build", action="store_true", help="reuse an existing sanitized build")
    parser.add_argument("--suites", nargs="*", default=SUITES)
    parser.add_argument("--log-dir", type=Path, default=ROOT / "hlmod-hl/build-asan/logs")
    parser.add_argument("--python-checks", action="store_true",
                        help="also set PYTHONMALLOC=malloc and PYTHONDEVMODE=1 (makes Python allocations visible to ASAN)")
    parser.add_argument("--asan-options", default="", help="extra ASAN_OPTIONS appended last, e.g. detect_leaks=1")
    parser.add_argument("--no-suppressions", action="store_true", help="do not load hlmod-hl/sanitizer.supp")
    args = parser.parse_args()

    hl = args.build_dir / "bin/hl" if args.no_build else build(args.build_dir)
    args.log_dir.mkdir(parents=True, exist_ok=True)
    supp = ROOT / "hlmod-hl/sanitizer.supp"
    for old in args.log_dir.glob("*.report"):
        old.unlink()
    reports = args.log_dir / "reports"
    shutil.rmtree(reports, ignore_errors=True)
    reports.mkdir(parents=True)
    # UBSAN ignores log_path and some suites do not forward the child's stderr, so hl is launched through
    # a wrapper that tees its stderr into <reports>/stderr.<pid>; those files are scanned with the suite output.
    wrapper = args.log_dir / "hl-san"
    wrapper.write_text(f'#!/bin/bash\nexec {hl.resolve()} "$@" 2> >(tee -a {reports}/stderr.$$ >&2)\n')
    wrapper.chmod(0o755)
    hl = wrapper
    ubsan = "print_stacktrace=1:halt_on_error=0"
    if not args.no_suppressions:
        ubsan += f":suppressions={supp}"
    env = {**os.environ, "ASAN_OPTIONS": ASAN_OPTIONS + (":" + args.asan_options if args.asan_options else ""), "UBSAN_OPTIONS": ubsan}
    env["LSAN_OPTIONS"] = f"suppressions={ROOT / 'hlmod-hl/lsan.supp'}:print_suppressions=0"
    if args.python_checks:
        env.update(PYTHONMALLOC="malloc", PYTHONDEVMODE="1")
    failed, findings = [], {}
    for suite in args.suites:
        log = args.log_dir / f"{suite}.log"
        print(f"=== sanitize: {suite} ===", flush=True)
        with open(log, "w") as out:
            result = subprocess.run([sys.executable, str(ROOT / "tests" / suite / "run.py"), "--hl", str(hl)],
                                    env=env, stdout=out, stderr=subprocess.STDOUT, cwd=ROOT)
        if result.returncode:
            failed.append(suite)
        files = sorted(reports.glob("*"))
        lines = [(suite, l) for l in log.read_text(errors="replace").splitlines()]
        for f in files:
            text = f.read_text(errors="replace")
            lines += [(suite, l) for l in text.splitlines()]
            if text.strip():
                f.rename(args.log_dir / f"{suite}.{f.name}.report")
            else:
                f.unlink()
        for suite, line in lines:
            match = REPORT.search(line)
            if match:
                key = (match.group(1) or match.group(4) or f"{match.group(2)}: {match.group(3)}")
                key = re.sub(r"0x[0-9a-f]+|\b\d+\b", "N", key.replace(str(ROOT) + "/", ""))
                key = re.sub(r":N:N: ", ": ", key)
                findings.setdefault(key, set()).add(suite)
        print(f"  exit={result.returncode} log={log}", flush=True)
    print("\n=== sanitizer findings ===")
    for key, suites in sorted(findings.items()):
        print(f"[{','.join(sorted(suites))}] {key}")
    print(f"{len(findings)} distinct finding(s); failed suites: {failed or 'none'}")
    raise SystemExit(1 if failed or findings else 0)


if __name__ == "__main__":
    main()
