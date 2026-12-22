"""Safe file writes for data the workflows commit even when a run is cut short."""
from __future__ import annotations

import json
import os
from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Write beside the file, then swap it in: a run killed mid-write leaves the old file, never a cut-off one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def lost_bills(out: Path, by_bill: dict, bills: Path) -> list[str]:
    """Bills still tracked that have positions in the saved file and none in the new read. Published hearings stay up,
    so this means part of a site was not read, and the saved file should stay."""
    saved = json.loads(out.read_text())["by_bill"] if out.exists() else {}
    return sorted(b for b in saved if saved[b] and not by_bill.get(b) and (bills / f"{b}.json").exists())
