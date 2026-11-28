# {mod_id}

A mod that ships a bytecode patch, targeting `{install_path}`. It runs on Dead
Cells (the example patches a Dead Cells function) but needs no other mod.

A `.hlpatch` replaces or edits a game function by NAME before the game's
bytecode is compiled; hlmod applies every enabled mod's patches to a copy of
`hlboot.dat` and runs the game from the copy. Patches are only found in a mod
**package** (`{mod_id}/patches/*.hlpatch`), which is why this project is a
directory and not one file.

`{mod_id}/patches/example.hlpatch` makes the hero's darkness timer last twice as
long (`en.Hero.get_darknessCounterMax`: 30.0 becomes 60.0). Its `expect:` is the
fingerprint of the *original* function: if a game update changes it, the patch
is **not applied** and hlmod says so, instead of patching code it was not
written against. `requires: optional` means a failed patch only logs; use
`required` to refuse to start without it. The file ends with a commented
**edit-mode** version that states only the op it changes, which survives
unrelated changes to the function.

Tools (from a hlmod checkout):

```sh
python3 tools/hlpatch.py fingerprint hlboot.dat en.Hero.get_darknessCounterMax --show
python3 tools/hlpatch.py dump hlboot.dat en.Hero.get_darknessCounterMax
python3 tools/hlpatch.py check hlboot.dat --mods {output_dir}
```

`hlmod-sdk pack` parses every patch (`id`, `target`, `expect` format, body) and
refuses to pack a malformed one. The first launch with a new patch set pays a
one-off cost to build the patched bytecode; it is cached after that.

{common}
