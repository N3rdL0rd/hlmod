---
sidebar_position: 1
---

# Sanitizers and valgrind

Contributor documentation. Linux only; not part of `just test` or the Windows builds.

Install the runtimes (Fedora: `sudo dnf install libasan libubsan libtsan valgrind`; Debian/Ubuntu: `sudo apt install libasan8 libubsan1 valgrind`, plus `gcc` with sanitizer support), then:

```sh
just test-sanitize                     # rebuild hlmod-hl/build-asan (ASAN+UBSAN) and run every native suite under it
just test-sanitize --no-build --suites value bridge
just test-sanitize --python-checks --asan-options detect_leaks=1   # PYTHONMALLOC=malloc, PYTHONDEVMODE=1, LeakSanitizer
just test-valgrind                     # stock JIT build under memcheck (value, bridge)
python3 tests/sanitize/threads.py --tool drd   # watchdog + profiler sampler threads under drd/helgrind (slow)
```

The ASAN build uses `CFLAGS="-fsanitize=address,undefined -fno-omit-frame-pointer -g -O1"` in `hlmod-hl/build-asan`. The runs use `ASAN_OPTIONS=detect_leaks=0:detect_stack_use_after_return=0:handle_segv=0:handle_sigfpe=0:abort_on_error=0:allocator_may_return_null=1` (HashLink installs its own SIGSEGV/SIGFPE handlers and its GC compares stack addresses) and `UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=0`. `tests/sanitize/run.py` prints every distinct `ERROR: AddressSanitizer` / `runtime error:` finding and exits non-zero if any is not covered by `hlmod-hl/sanitizer.supp`.

Known noise, all in upstream HashLink and documented per entry in `tests/sanitize/README.md`: the GC's conservative stack scan, the JIT's unaligned code-buffer stores and offsetof idiom, wrap-around hash arithmetic, `memcpy(dst, NULL, 0)`, and under valgrind the GC reading uninitialised words. Valgrind needs `--smc-check=all-non-file` for the JIT.

Not covered: ThreadSanitizer (needs the `libtsan` runtime), GC-heap overruns (HashLink maps its own pages, so ASAN cannot see them), and Windows.
