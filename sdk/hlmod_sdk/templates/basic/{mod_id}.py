MOD_INFO = {
    "id": "{mod_id}",
    "version": "0.1.0",
    "dependencies": [
        # "modcore>=0.2",   # a mod, at least this version
        # "dcmod>=0.2,<1",  # ranges are comma-separated
        # "?cosmetics",     # "?" = optional: loaded first if present
    ],
}


def initialize() -> None:
    print("[{mod_id}] loaded")
