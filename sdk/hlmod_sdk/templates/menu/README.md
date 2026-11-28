# {mod_id}

A Dead Cells mod with a page in `Options > Mods`, targeting `{install_path}`.
It needs `dcmod` installed in that game.

`{mod_id}.py` keeps its settings in a small `Settings` object backed by
`modcore.config`: one `[{mod_id}]` table in `hlmod.toml` (next to the game),
filled with defaults on first run, never overwriting a value the player changed,
and written when the game exits. The page has a toggle, a slider and a
selector bound to it; the page function runs every time the page opens, so the
rows always show the current values. The game has no text-entry widget, so
free-form values need a console command instead.

{common}
