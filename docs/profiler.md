---
sidebar_position: 12.5
---

# The sampling profiler

`hlmod.profile_start(sample_count=1000)` starts HashLink's sampling profiler inside the running game and `hlmod.profile_end(path=None)` stops it and writes the result (default `hlprofile.dump`, in the working directory). It is the same profiler as `hl --profile`, driven from Python, so it works from the REPL, a hook or a mod's `setup`.

```python
import hlmod

hlmod.profile_start(2000)      # 2000 samples per second, per HL thread
...                            # let the game run the code you care about
samples = hlmod.profile_end()  # writes ./hlprofile.dump, returns the number of samples
```

Turn the dump into a Chrome/Perfetto trace with `python convert_profile.py hlprofile.dump` (it needs `haxe`; open the JSON in Chrome DevTools' Performance tab or at ui.perfetto.dev). `mods/profiler_trigger.py` is a ready-made example that profiles a fixed number of calls of one function.

## Rules of a session

- A session starts with `profile_start` and ends with `profile_end`. Sessions never overlap, and every session writes a fresh dump that contains only its own samples; the previous dump is overwritten.
- Calling in the wrong state never crashes, and it is not silently ignored either: `profile_start` while a session runs, and `profile_end` with none running, raise `RuntimeError` (a session in a state you did not expect is usually a bug in the calling mod, such as two mods both profiling). A call that races another `profile_start`/`profile_end` raises `RuntimeError` too. `sample_count <= 0` raises `ValueError`.
- `profile_end` always stops the session, even when the dump cannot be written (a bad `path`, a read-only directory): it then raises `OSError` and no session is left running.
- A session that is still running when the game exits is written out then, as with `--profile`.
- Either call may come from any thread: the main thread, another HL thread, a Python callback inside the game loop, the REPL thread or a plain Python thread. A session may be started on one thread and ended on another.
- Every HL thread is sampled, including threads created by the game. Samples are taken at the rate you asked for per thread, so the sample count of a session is about `rate x seconds x threads`.
- `profile_end` blocks until the sampler thread has exited, then writes. Do not call it from a context that must not block for a moment; the cost grows with the number of samples (the dump resolves every distinct function once).

The profiler pauses a thread briefly with a signal (`SIGPROF` on Linux and macOS; thread suspension on Windows) for each sample, so it measures with some overhead, and a very high `sample_count` distorts what it measures. On Linux hlmod restores whatever `SIGPROF` handler was installed when the session ends.

## What used to go wrong

Calling `profile_start`/`profile_end` twice crashed the process; the causes were in hlmod's profiler glue and in a thread-registration bug it exposed:

- `profile_end` was registered as a no-argument function but parsed its arguments, which dereferenced a null pointer. Every call into it was undefined behaviour.
- A session started from Python never recorded anything: the profiler was left in the "paused until a start event" state by the VM's start-up and the Python call did not undo it.
- `profile_end` wrote the dump while the sampler thread was still running and recording into the same buffers and scratch arrays, and the sampler walked the VM's thread list while threads exited (freeing the records it was reading). A second session also kept the first session's thread records, whose pointers could by then be dangling.
- The profiler's stack-walk gave up on every HL thread other than the main thread, because those threads were registered with a heap pointer instead of an address on their stack. The same registration made the garbage collector skip those threads' stacks, a separate crash for any program that allocates on two HL threads.
- A signal interrupted by another signal could leave the sampled thread parked forever; a thread that vanished mid-sample hung the sampler; an unwritable dump path dereferenced a null `FILE*`.

The regression suite is `tests/profiler` (`just test-profiler`).
