## Editor support

This directory ships a `pyrightconfig.json` pointing at the target install's
`mods/` directory, so `from stubs...`, `from modcore import ...`, and
`import hlmod` all resolve with full type checking.

## Running

Load this mod without copying it into the game's own `mods/` folder, by
pointing `HLMOD_EXTRA_MODS` at this directory and launching the game with the
install's own launcher (it must run from the game directory):

```sh
{run_command}
```

## Packaging

```sh
hlmod-sdk pack {output_dir}
hlmod-sdk install-mod {mod_id}-0.1.0.hlmod.zip
```

`pack` validates `MOD_INFO` (id, version, dependency specifiers), the module
layout and any patches, then writes `{mod_id}-<version>.hlmod.zip`.
`install-mod` checks the archive and its dependencies against the target
install before it touches `mods/`. Bump `MOD_INFO["version"]` for each release.
