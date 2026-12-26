from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .models import json_safe
from .utils import append_jsonl, redact_event, utc_now


def _event(event: str, **payload: Any) -> bool:
    run_dir = os.environ.get("RESEARCHPACK_RUN_DIR")
    if not run_dir:
        return False
    patterns = tuple(item for item in os.environ.get("RESEARCHPACK_REDACT_PATTERNS", "").split(",") if item)
    append_jsonl(Path(run_dir) / "runtime_events.jsonl", redact_event({"time": utc_now(), "pid": os.getpid(), "event": event, **json_safe(payload)}, patterns))
    return True


def record_param(name: str, value: Any, source: str = "explicit") -> bool:
    """Record a parameter that cannot be inferred from command-line arguments."""
    return _event("explicit_param", name=name, value=value, source=source)


def record_metric(name: str, value: Any, step: int | None = None, split: str | None = None) -> bool:
    return _event("metric", name=name, value=value, step=step, split=split)


def record_dataset(path: str | os.PathLike[str], role: str = "dataset", split: str | None = None, **metadata: Any) -> bool:
    return _event("explicit_dataset", path=os.fspath(path), role=role, split=split, metadata=metadata)


def record_artifact(path: str | os.PathLike[str], kind: str = "artifact", **metadata: Any) -> bool:
    return _event("explicit_artifact", path=os.fspath(path), kind=kind, metadata=metadata)
