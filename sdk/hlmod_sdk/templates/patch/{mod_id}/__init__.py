MOD_INFO = {
    "id": "{mod_id}",
    "name": "{mod_title}",
    "version": "0.1.0",
    "description": "Ships a bytecode patch (patches/example.hlpatch).",
    "dependencies": [],
}

from modcore import _patches, get_logger

log = get_logger("{mod_id}")

PATCH_ID = "{mod_id}.example"


def initialize() -> None:
    # Patching happens before any mod loads; this only reports what happened.
    state = "applied" if _patches.applied(PATCH_ID) else "NOT applied (see the launch log)"
    log.info("patch %s: %s", PATCH_ID, state)
