"""Safe file writes for data the workflows commit even when a run is cut short."""
from __future__ import annotations

import os
from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Write beside the file, then swap it in: a run killed mid-write leaves the old file, never a cut-off one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
