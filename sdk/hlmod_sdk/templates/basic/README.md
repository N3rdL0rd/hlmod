# {mod_id}

An hlmod mod targeting `{install_path}`.

`{mod_id}.py` is the whole mod: `MOD_INFO` (read without importing the file, so
it must stay a literal dictionary) and an `initialize()` hook the loader calls
once the mod's dependencies are loaded.

{common}
