# {mod_id}

A data-only Dead Cells mod targeting `{install_path}`: it changes `data.cdb`
rows and adds translated text, with no hooks and no game classes. It needs
`dcmod` and `heaps` installed in that game.

`{mod_id}.py` registers, in `initialize()`:

* `lang.add` text for a new key, in English and French, and `data.modify`
  pointing the Rapier's `name` column at it (`dcmod.data`);
* a one-value edit by path with `heaps.cdb`: the Rapier's first strike power,
  `strikeChain[0].power[0]`, from 37 to 50. Paths are `field`, `a.b`, `list[2]`
  or `list[id=Heavy]`;
* the `/{mod_id}` console command, which prints the text through
  `lang.key`, resolved in the game's current language.

Edits apply as the game reads `data.cdb`, so two mods editing different paths
of the same row compose. After the game loads, dcmod logs every `data.cdb`
problem your edits introduced.

{common}
