# {mod_id}

A Dead Cells custom weapon mod targeting `{install_path}`. It needs `dcmod` (and
`heaps`, for the `assets/` overlay) installed in that game.

* `{mod_id}/__init__.py` defines `{item_id}`, a Dash Sword subclass registered
  with `dcmod.weapons.define`, and the console command `/give{mod_id}` that
  drops one at your feet.
* `{mod_id}/assets/` is a resource overlay directory: any file placed here
  replaces the game's file at the same path (see the `heaps` docs). Point
  `icon=` in `weapons.define` at an atlas you put here once you have art.

Try it: start a run, open the debug console (`Ctrl+Shift+F1`), type
`/give{mod_id}`, pick the weapon up and equip it.

{common}
