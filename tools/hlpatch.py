#!/usr/bin/env python3
"""hlmod bytecode patch tooling.

    hlpatch.py check hlboot.dat                    # dry-run every mod's patches
    hlpatch.py apply hlboot.dat -o patched.dat     # write a patched copy
    hlpatch.py fingerprint hlboot.dat libs.Delayer.addF --show
    hlpatch.py dump hlboot.dat libs.Delayer.addF   # ops with indices, to write edit patches
    hlpatch.py fingerprint hlboot.dat libs.Delayer.addF --emit   # a `=== target:` section skeleton
    hlpatch.py convert-split f.hlpatch             # multi-section file -> single-target files
    hlpatch.py merge a.hlpatch b.hlpatch --id my.id -o out.hlpatch
    hlpatch.py reset                             # clear the crash-loop guard

Run from a checkout (uses `mods/` and the vendored crashlink) or point
`--mods` at a game's mods directory.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mods"))
sys.path.insert(0, str(ROOT / "vendor" / "crashlink"))

from modcore._patches.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
