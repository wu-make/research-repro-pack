from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RunConfig:
    project_root: Path
    store_root: Path
    command: tuple[str, ...]
    env_overrides: dict[str, str] = field(default_factory=dict)
    include_source: bool = True
    include_data: bool = False
    max_hash_bytes: int = 1_073_741_824
    native_trace: bool = False
    timeout_seconds: float | None = None
    redact_patterns: tuple[str, ...] = ()
    dependency_scan_max_bytes: int = 64 * 1024 * 1024
    dependency_scan_max_files: int = 10_000
    source_inventory_max_files: int = 200_000


def json_safe(value: Any) -> Any:
    """Convert common scientific values into JSON-safe structures."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if hasattr(value, "item"):
        try:
            return json_safe(value.item())
        except Exception:
            pass
    return repr(value)
