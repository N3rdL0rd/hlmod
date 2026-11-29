---
sidebar_position: 12
---

# GC controls

`hlmod` exposes five bindings onto HashLink's garbage collector: `gc_major()`, `gc_stats()`, `gc_enable(bool)`, `is_gc_ptr(ptr)` and `gc_memsize(ptr)`. They act on the HL collector, which owns every object, array, dynamic value and byte buffer the HL runtime allocates. They do not touch Python's memory management: Python objects (wrapper instances, a mod's own lists and dicts, the `HlPtr` handles themselves) are managed by CPython as usual. `gc_enable(False)` does not pause Python's collector, and `gc_stats()` does not report the Python heap.

## gc_stats()

`gc_stats()` returns three counters:

- **`total_allocated`** - cumulative bytes ever requested from the GC since the process started. It only goes up; freed pages are not subtracted.
- **`allocation_count`** - cumulative number of GC allocations. Also only goes up.
- **`current_memory`** - bytes currently held in GC pages. It grows when the GC maps a new page and shrinks when a major collection frees an empty page. This is the number that tells you what the collector holds right now.

```
>>> hlmod.gc_stats()
{'total_allocated': 41823744, 'allocation_count': 128841, 'current_memory': 52428800}
```

(See [REPL](./repl.md) for an interactive prompt inside a running game.)

`gc_major()` runs a full stop-the-world collection, whether or not collection is enabled. `is_gc_ptr(ptr)` and `gc_memsize(ptr)` take an `HlPtr`: the first tells whether the address is inside GC-owned memory, the second returns the size in bytes of the allocated block, or `None` for a pointer that is not GC-managed (a stack address, for example).

## Disabling automatic collection

HL collects automatically when allocation has grown enough since the last collection. `gc_enable(False)` turns that off: allocation keeps succeeding, `total_allocated` and `current_memory` keep climbing, and nothing is collected until you call `gc_enable(True)` or `gc_major()`.

This gives a stretch of execution without collection pauses, useful when profiling allocation-heavy code. Memory grows without bound while it is off and there is no emergency collection, so re-enable it as soon as the measurement is done.

```python
import hlmod

hlmod.gc_enable(False)
try:
    run_the_suspicious_hot_path()
finally:
    hlmod.gc_enable(True)
    hlmod.gc_major()  # catch up on whatever accumulated while collection was off
```

## Using gc_stats() to hunt a leak

The lifetime counters only increase, so they say nothing about leaks. Compare `current_memory` before and after a forced collection: collect, snapshot, run the operation, collect again, compare.

```python
import hlmod

hlmod.gc_major()
before = hlmod.gc_stats()["current_memory"]

for _ in range(1000):
    run_suspected_leaky_operation()

hlmod.gc_major()
after = hlmod.gc_stats()["current_memory"]

print(f"current_memory delta after 1000 iterations: {after - before} bytes")
```

A delta that stays flat across repeated runs means the allocations were collected. A delta that grows with the iteration count means something holds a reference the collector cannot drop, such as a closure kept in a hook table or a growing array. `gc_memsize()` on a suspect `HlPtr` shows how large the allocation is, which usually points at the responsible field or container.

:::note
`gc_major()` stops the whole process. Do not call it from a hot path or a per-frame hook; use it for one-off diagnostics from a REPL session or a profiling script.
:::

## See also

- [REPL](./repl.md) - call these interactively against a running game.
- [Design philosophy](./design-philosophy.md) - why these bindings are raw rather than wrapped by `modcore`.
