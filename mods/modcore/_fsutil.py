"""Small filesystem helpers shared by the framework's atomic writers."""

from __future__ import annotations

import os
import time
from pathlib import Path

# On Windows `os.replace` fails with PermissionError while anything (a virus
# scanner, the search indexer, another process of the game) briefly has the
# destination open; the condition clears within moments, so retry a little.
_WINDOWS = os.name == "nt"
_ATTEMPTS = 10
_DELAY = 0.05


def replace_file(source: str | Path, destination: str | Path) -> None:
    """`os.replace`, retrying briefly on Windows sharing violations."""
    for attempt in range(_ATTEMPTS):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if not _WINDOWS or attempt == _ATTEMPTS - 1:
                raise
            time.sleep(_DELAY * (attempt + 1))
