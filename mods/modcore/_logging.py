"""`modcore.get_logger()`: a mod-attributed standard `logging.Logger`."""

import logging
import sys

from ._lifecycle import current_mod

_ROOT = "hlmod"
_configured = False


def _configure() -> None:
    global _configured
    if _configured:
        return
    _configured = True
    root = logging.getLogger(_ROOT)
    if root.handlers:
        return  # the embedding application already set logging up
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("[%(name)s] %(levelname)s: %(message)s"))
    handler.addFilter(lambda record: record.name.startswith(_ROOT + "."))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    root.propagate = False


def get_logger(name: str | None = None) -> logging.Logger:
    """A logger named `hlmod.<mod id>` (plus `.name`, if given). `name`
    defaults to the mod whose code is running - call it at import time:

        log = modcore.get_logger()
        log.info("loaded")

    The first call installs a stdout handler on the `hlmod` logger unless
    the host already configured one; standard `logging` configuration
    (levels, extra handlers) works on `hlmod.<mod id>` as usual."""
    _configure()
    if name is None or not (name == _ROOT or name.startswith(_ROOT + ".")):
        mod = current_mod()
        if mod is None and name is None:
            raise RuntimeError("get_logger() needs a name outside a running mod")
        base = f"{_ROOT}.{mod.id}" if mod is not None else _ROOT
        name = base if name is None else f"{base}.{name}"
    return logging.getLogger(name)
