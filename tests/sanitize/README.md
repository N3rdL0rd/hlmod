# Sanitizer and valgrind runs

Not part of the default test run or the Windows CI legs. Linux x86-64 only.

```sh
python3 tests/sanitize/run.py                 # build hlmod-hl/build-asan (ASAN+UBSAN) and run every native suite
python3 tests/sanitize/run.py --no-build --suites value bridge
python3 tests/sanitize/run.py --no-build --python-checks --asan-options detect_leaks=1   # PYTHONMALLOC=malloc + PYTHONDEVMODE=1 + LeakSanitizer
python3 tests/sanitize/valgrind.py --suites value bridge interfaces   # stock JIT build under memcheck
python3 tests/sanitize/threads.py --tool drd --timeout 420   # watchdog + profiler sampler threads; or --tool helgrind (very slow)
```

`run.py` routes `hl` through a wrapper that tees the child's stderr into `hlmod-hl/build-asan/logs/*.report`
(several suites do not forward the child's stderr; UBSAN ignores `log_path`), scans suite output and reports for
`ERROR: AddressSanitizer` / `runtime error:`, and prints one line per distinct finding. Non-zero exit = a suite failed
or an unsuppressed finding exists.

Environment used (see `ASAN_OPTIONS` in `run.py`): `detect_leaks=0` (unless asked), `detect_stack_use_after_return=0`
(HL's GC compares real stack addresses; ASAN's fake stacks make `GC_SAVE_CONTEXT` fail at startup), `handle_segv=0` and
`handle_sigfpe=0` (HL installs its own handlers for null-access/zero-divide exceptions), `allocator_may_return_null=1`.

## What is annotated or suppressed, and why

HashLink's GC allocates its own pages with mmap, so ASAN only sees `malloc`ed memory (hlmod's native layer, Python,
the HL runtime's C structures); GC-heap overruns are not detectable this way.

Source annotations (guarded by `__SANITIZE_ADDRESS__`, no effect on normal builds):
- `gc.c` `gc_save_context`, `gc_mark_stack`: the conservative stack scan reads/copies raw stack words including ASAN redzones.
- `module.c` `hl_module_capture_stack_range`: raw stack walk looking for return addresses, same reason.

`hlmod-hl/sanitizer.supp` (UBSAN), every entry upstream HashLink code:
- `alignment:src/jit.c`: the x86 emitter stores ints at unaligned offsets of the code buffer (valid on x86-64).
- `null:src/jit.c`: `&((T*)0)->field` offsetof idiom.
- `nonnull-attribute` for `memcpy(dst, NULL, 0)` in `jit.c`, `gc.c`, `module.c`, `std/obj.c` (length is zero).
- `signed-integer-overflow`/`shift-base` in `std/obj.c` (hash), `std/random.c`, `sha256.c`, `code.c`, `jit.c`, `gc.c`:
  wrap-around arithmetic and `x << 24` on `int`, used as bit patterns only.
hlmod's own files are never listed.

`hlmod-hl/lsan.supp` (LeakSanitizer): `hl_register_thread` (upstream never frees the main thread's `hl_thread_info`) and
`hlmod_native_hook_ensure_installed` (the hook context is referenced only from the JIT landing stub, invisible to LSAN, and lives for the process).

`tests/sanitize/valgrind.supp` (memcheck): HL's GC (`gc_mark*`, `gc_flush_mark`, `is_zero`, `flush_free_list`, ...) and
`hl_module_capture_stack_range` read uninitialised stack words / recycled memory by design.

## Valgrind notes

- `--smc-check=all-non-file` is required: the JIT writes code into memory it later executes.
- Valgrind cannot decode REX.W on xmm-to-xmm instructions (`comisd`, `xorpd`); the HL JIT used to emit it (the CPU ignores
  it). `jit.c` `op()` now clears REX.W for `RFPU,RFPU` operand forms, which makes JIT-compiled float code runnable.
- Runs are 20-50x slower; the suites' own timeouts are generous enough for `value`, `bridge`, `interfaces`, `harmony`, `events`, `uncaught`, `profiler`.

## Thread checks (`threads.py`)

`threads.py` runs profiler and uncaught-watchdog scenarios one process each under drd/helgrind and prints race contexts left after
`valgrind.supp` + `threads.supp`. Helgrind/drd only understand pthread primitives, so these hand-rolled handshakes are listed in
`threads.supp`, each checked by reading the code:
- profiler SIGPROF handshake (`sigprof_handler`): ordering goes through `tgkill` + signal delivery + semaphores.
- profiler record list: written only by the sampler thread, read/freed by the session owner after `loop_running` drops
  (volatile flag with `PROF_BARRIER()` on both sides; the sampler is never joined).
- `hlmod_uncaught.c` `lock`/`unlock`: an atomic acquire/release spinlock. The watchdog thread touches only `g_armed` under it and never HL/Python state.
Scenarios are slow (50-200x): the fixtures' wall-clock assertions are ignored, only the race reports count.
ThreadSanitizer was not run: `libtsan.so.2` is not installed here (the gcc `libtsan.so` linker script is dangling).
