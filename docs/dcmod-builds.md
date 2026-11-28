---
sidebar_position: 19.55
---

# dcmod: accepted game builds

Some dcmod features only make sense for the game build they were verified on:
the weapon id -> class table (`weapon_classes.json`), the fixed
`predictable_stamp` value, and the hook names, which were resolved against the
Steam bytecode. `dcmod.builds` is the one table of known builds
(`BUILDS` in `mods/dcmod/builds.py`) and of which features are verified on
each. Builds are keyed by the SHA-256 of the **original** `hlboot.dat`; a
patched launch (or `HLMOD_NO_PATCHES`) reports that same original hash.

An unknown build is never fatal. dcmod logs one warning at startup:

```
Dead Cells build 59350cad475a is not in dcmod's table of verified builds; build-specific features that may not work: hooks, weapon_table, predictable_stamp
```

```python
from dcmod import builds

builds.current()                # Build record, or None for an unlisted build
builds.is_known()               # listed and at least one feature verified
builds.require("weapon_table")  # the record, or BuildError saying what is missing and how to fix it
```

Features: `hooks`, `weapon_table`, `predictable_stamp`. `weapons.classes()` /
`weapons.define(base="<id>")` raise `WeaponTableError` on a build without a
generated table; `predictable_stamp = true` is ignored (with a log line) on a
build where it is not verified, instead of making the game reject its own
`res.pak`.

Seeded builds: the Steam build (`steam-35`, git `50ed44f`, everything
verified) and two other hashes from dcmod's old commented-out checks, listed
as unverified.

## Adding a build

1. `PYTHONPATH=vendor/crashlink python3 tools/gen_weapon_classes.py <path to the game's hlboot.dat>`
   (about a minute) adds the build's weapon table to `weapon_classes.json` and
   prints a `Build(...)` record.
2. Paste the record into `BUILDS`, fill in version/date/git, and list in
   `verified=` only the features you checked on that build (run the game; make
   sure the hooks resolve with no "skipped" messages). `predictable_stamp`
   additionally needs that build's `getPakStampHash` value in `hooks.py`.
