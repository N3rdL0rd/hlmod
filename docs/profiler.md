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
- Calling in the wrong state never crashes, and it is not silently ignored either: `profile_start` while a session runs, and `profile_end` with none running, raise `RuntimeError`. A call that races another `profile_start`/`profile_end` raises `RuntimeError` too. `sample_count <= 0` raises `ValueError`.
- `profile_end` always stops the session, even when the dump cannot be written (a bad `path`, a read-only directory): it then raises `OSError` and no session is left running.
- A session that is still running when the game exits is written out then, as with `--profile`.
- Either call may come from any thread: the main thread, another HL thread, a Python callback inside the game loop, the REPL thread or a plain Python thread. A session may be started on one thread and ended on another.
- Every HL thread is sampled, including threads created by the game. Samples are taken at the rate you asked for per thread, so the sample count of a session is about `rate x seconds x threads`.
- `profile_end` blocks until the sampler thread has exited, then writes. Do not call it from a context that must not block for a moment; the cost grows with the number of samples (the dump resolves every distinct function once).

The profiler pauses a thread briefly with a signal (`SIGPROF` on Linux and macOS; thread suspension on Windows) for each sample, so it measures with some overhead, and a very high `sample_count` distorts what it measures.
