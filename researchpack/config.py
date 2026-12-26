from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    import tomli as tomllib


CONFIG_NAME = "researchpack.toml"


def load_project_config(project_root: Path) -> dict[str, Any]:
    """Load project defaults from ``researchpack.toml``.

    Both the original flat format and the newer ``[run]`` table are accepted so
    projects created by the first alpha release remain valid.
    """
    path = project_root / CONFIG_NAME
    if not path.exists():
        return {}
    try:
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"无法读取配置文件 {path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"配置文件 {path} 的顶层必须是 TOML 表")
    run = parsed.get("run")
    if isinstance(run, dict):
        merged = {key: value for key, value in parsed.items() if key != "run"}
        merged.update(run)
        return merged
    return dict(parsed)


def config_value(config: dict[str, Any], key: str, default: Any) -> Any:
    value = config.get(key, default)
    return default if value is None else value
