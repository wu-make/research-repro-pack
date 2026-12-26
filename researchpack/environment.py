from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .utils import git_info, redact_environment, run_capture, utc_now


def _package_managers() -> dict[str, Any]:
    result: dict[str, Any] = {}
    pip = run_capture([sys.executable, "-m", "pip", "freeze"], Path.cwd(), timeout=60)
    result["pip_freeze"] = pip["stdout"].splitlines() if pip.get("returncode") == 0 else []
    conda = shutil.which("conda")
    if conda:
        exported = run_capture([conda, "env", "export", "--no-builds"], Path.cwd(), timeout=60)
        result["conda_env_export"] = exported["stdout"] if exported.get("returncode") == 0 else None
    return result


def _gpu_info() -> dict[str, Any] | None:
    nvidia = shutil.which("nvidia-smi")
    if not nvidia:
        return None
    result = run_capture(
        [nvidia, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
        Path.cwd(),
        timeout=20,
    )
    if result.get("returncode") != 0:
        return {"available": False, "error": result.get("stderr", "")[-500:]}
    return {"available": True, "rows": [line.strip() for line in result["stdout"].splitlines() if line.strip()]}


def collect_environment(project_root: Path, command: list[str], env: dict[str, str], redact_patterns: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "captured_at": utc_now(),
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "python": sys.version,
            "python_executable": sys.executable,
        },
        "project_root": str(project_root),
        "command": command,
        "git": git_info(project_root),
        "packages": _package_managers(),
        "gpu": _gpu_info(),
        "environment": redact_environment(dict(env), redact_patterns),
        "environment_keys": sorted(env),
    }


def collect_dependency_files(root: Path) -> list[dict[str, Any]]:
    names = {
        "requirements.txt", "requirements-dev.txt", "environment.yml", "environment.yaml",
        "pyproject.toml", "poetry.lock", "Pipfile", "Pipfile.lock", "package.json",
        "package-lock.json", "yarn.lock", "Cargo.toml", "go.mod", "renv.lock",
    }
    found: list[dict[str, Any]] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.name not in names:
            continue
        if any(part in {".git", ".venv", "venv", "node_modules", ".researchpack", "__pycache__"} for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            found.append({"path": path.relative_to(root).as_posix(), "size": path.stat().st_size, "content": text[:200_000]})
        except OSError:
            continue
    return found
