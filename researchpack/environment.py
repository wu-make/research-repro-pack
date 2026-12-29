from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .inventory import BINARY_MANIFEST_NAMES, IGNORE_DIRS, PROJECT_MANIFEST_NAMES, PROJECT_MANIFEST_SUFFIXES
from .utils import git_info, is_link_or_reparse_point, redact_environment, redact_text, run_capture, sha256_file, utc_now


_INSTRUMENTATION_KEYS = {
    "RESEARCHPACK_ENABLE_HOOK", "RESEARCHPACK_RUN_DIR", "RESEARCHPACK_PROJECT_ROOT",
    "RESEARCHPACK_REDACT_PATTERNS", "RESEARCHPACK_LANGUAGE", "RESEARCHPACK_ORIGINAL_R_PROFILE_USER",
}
_VERSION_SAFE_EXECUTABLES = {
    "python", "python3", "python3.10", "python3.11", "python3.12", "python3.13", "python3.14", "pypy", "pypy3",
    "r", "rscript", "node", "npm", "yarn", "pnpm", "bun", "java", "javac", "go", "rustc", "cargo",
    "ruby", "julia", "gcc", "g++", "clang", "clang++", "cmake", "make", "ninja", "dotnet",
    "bash", "sh", "zsh", "fish", "powershell", "pwsh", "cmd",
}
DEPENDENCY_SAMPLE_BYTES = 200_000
DEPENDENCY_SCAN_MAX_BYTES = 64 * 1024 * 1024
DEPENDENCY_SCAN_MAX_FILES = 10_000
# Binary manifests are hashed as bounded evidence. This keeps a huge or
# malformed lockfile from turning dependency collection into a long full read.
DEPENDENCY_HASH_MAX_BYTES = 64 * 1024 * 1024


def resolve_command_executable(command: list[str], env: dict[str, str]) -> str | None:
    if not command:
        return None
    candidate = str(command[0])
    if Path(candidate).is_absolute() or os.sep in candidate or (os.altsep and os.altsep in candidate):
        return str(Path(candidate).expanduser())
    return shutil.which(candidate, path=env.get("PATH")) or candidate


def _metadata_environment(env: dict[str, str]) -> dict[str, str]:
    return {key: value for key, value in env.items() if key not in _INSTRUMENTATION_KEYS}


def _package_managers(project_root: Path, command: list[str], env: dict[str, str], redact_patterns: tuple[str, ...], redact_values: tuple[str, ...]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    metadata_env = _metadata_environment(env)
    executable = resolve_command_executable(command, env)
    result["command_executable"] = executable
    executable_name = Path(executable).name.lower().removesuffix(".exe") if executable else ""
    if executable and executable_name in _VERSION_SAFE_EXECUTABLES:
        version = run_capture([executable, "--version"], project_root, env=metadata_env, timeout=10)
        version_text = (version.get("stdout") or version.get("stderr") or "").strip()
        result["runtime_version"] = redact_text(version_text[:2000], redact_values, redact_patterns) if version.get("returncode") == 0 else None
        result["runtime_version_returncode"] = version.get("returncode")
        result["runtime_version_timed_out"] = bool(version.get("timed_out"))
    python_executable = executable if executable and Path(executable).name.lower().startswith(("python", "pypy")) else None
    result["python_executable"] = python_executable
    if python_executable:
        pip = run_capture([python_executable, "-m", "pip", "freeze"], project_root, env=metadata_env, timeout=60)
        result["pip_freeze"] = redact_text(pip["stdout"], redact_values, redact_patterns).splitlines() if pip.get("returncode") == 0 else []
        result["pip_freeze_returncode"] = pip.get("returncode")
        result["pip_freeze_timed_out"] = bool(pip.get("timed_out"))
    else:
        result["pip_freeze"] = []
        result["pip_freeze_status"] = "not_applicable"
    conda = shutil.which("conda", path=metadata_env.get("PATH"))
    if conda:
        exported = run_capture([conda, "env", "export", "--no-builds"], project_root, env=metadata_env, timeout=60)
        result["conda_env_export"] = redact_text(exported["stdout"], redact_values, redact_patterns) if exported.get("returncode") == 0 else None
        result["conda_env_export_returncode"] = exported.get("returncode")
    return result


def _gpu_info(project_root: Path, env: dict[str, str], redact_patterns: tuple[str, ...], redact_values: tuple[str, ...]) -> dict[str, Any] | None:
    metadata_env = _metadata_environment(env)
    nvidia = shutil.which("nvidia-smi", path=metadata_env.get("PATH"))
    if not nvidia:
        return None
    result = run_capture(
        [nvidia, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
        project_root,
        env=metadata_env,
        timeout=20,
    )
    if result.get("returncode") != 0:
        return {"available": False, "error": redact_text(result.get("stderr", "")[-500:], redact_values, redact_patterns)}
    return {"available": True, "rows": [line.strip() for line in redact_text(result["stdout"], redact_values, redact_patterns).splitlines() if line.strip()]}


def collect_environment(project_root: Path, command: list[str], env: dict[str, str], redact_patterns: tuple[str, ...] = (), redact_values: tuple[str, ...] = ()) -> dict[str, Any]:
    runtime_executable = resolve_command_executable(command, env)
    packages = _package_managers(project_root, command, env, redact_patterns, redact_values)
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
        "runtime": {
            "command_executable": runtime_executable,
            "python_executable": packages.get("python_executable"),
        },
        "project_root": str(project_root),
        "command": command,
        "git": git_info(project_root),
        "packages": packages,
        "gpu": _gpu_info(project_root, env, redact_patterns, redact_values),
        "environment": redact_environment(dict(env), redact_patterns),
        "environment_keys": sorted(env),
    }


def collect_dependency_files(
    root: Path,
    redact_patterns: tuple[str, ...] = (),
    redact_values: tuple[str, ...] = (),
    max_total_bytes: int | None = DEPENDENCY_SCAN_MAX_BYTES,
    max_files: int | None = DEPENDENCY_SCAN_MAX_FILES,
) -> list[dict[str, Any]]:
    """Collect dependency evidence with bounded aggregate sample memory.

    Text manifests are sampled at most ``DEPENDENCY_SAMPLE_BYTES`` each and the
    aggregate sample is capped by ``max_total_bytes``. Once either limit is
    reached, a single audit record explains why the remaining candidates were
    skipped. ``None`` disables the corresponding limit for explicit callers.
    """
    if max_total_bytes is not None and max_total_bytes < 0:
        raise ValueError("max_total_bytes must be non-negative or None")
    if max_files is not None and max_files < 0:
        raise ValueError("max_files must be non-negative or None")
    names = {
        "requirements.txt", "requirements-dev.txt", "environment.yml", "environment.yaml", "researchpack.toml",
        "pyproject.toml", "poetry.lock", "Pipfile", "Pipfile.lock", "package.json",
        "package-lock.json", "yarn.lock", "Cargo.toml", "go.mod", "go.sum", "Cargo.lock", "renv.lock",
        "Project.toml", "Manifest.toml", "DESCRIPTION", "NAMESPACE", "pom.xml", "build.gradle", "build.gradle.kts",
        "settings.gradle", "settings.gradle.kts", "build.sbt", "Gemfile", "Gemfile.lock", "composer.json", "composer.lock",
        "CMakeLists.txt", "meson.build", "configure.ac", "vcpkg.json", "conanfile.txt", "conanfile.py",
    }
    normalized_names = {name.lower() for name in names}
    found: list[dict[str, Any]] = []
    sampled_bytes = 0
    scanned_files = 0
    limit_reason: str | None = None
    ignored = set(IGNORE_DIRS) | {".venv", "venv", "env", "node_modules", ".researchpack", "__pycache__"}
    for directory, dirs, filenames in os.walk(root, followlinks=False):
        current = Path(directory)
        dirs[:] = [
            name
            for name in dirs
            if name not in ignored and not is_link_or_reparse_point(current / name)
        ]
        dirs.sort(key=str.casefold)
        for filename in sorted(filenames, key=str.casefold):
            path = current / filename
            if is_link_or_reparse_point(path) or (path.name.lower() not in normalized_names and path.name.lower() not in PROJECT_MANIFEST_NAMES and path.suffix.lower() not in PROJECT_MANIFEST_SUFFIXES):
                continue
            try:
                size = path.stat().st_size
                if max_files is not None and scanned_files >= max_files:
                    limit_reason = "dependency_scan_file_cap"
                    break
                if max_total_bytes is not None and sampled_bytes >= max_total_bytes:
                    limit_reason = "dependency_scan_size_cap"
                    break
                sample_bytes = DEPENDENCY_SAMPLE_BYTES
                if max_total_bytes is not None:
                    sample_bytes = min(sample_bytes, max_total_bytes - sampled_bytes)
                with path.open("rb") as stream:
                    raw = stream.read(sample_bytes)
                sampled_bytes += len(raw)
                scanned_files += 1
                record = {
                    "path": path.relative_to(root).as_posix(),
                    "size": size,
                    "sampled_bytes": len(raw),
                    "content_truncated": size > len(raw),
                }
                if path.name.lower() in BINARY_MANIFEST_NAMES or b"\x00" in raw[:64 * 1024]:
                    digest, hash_mode, _ = sha256_file(path, max_bytes=DEPENDENCY_HASH_MAX_BYTES)
                    record.update({"binary": True, "sha256": digest, "hash_mode": hash_mode, "hash_max_bytes": DEPENDENCY_HASH_MAX_BYTES})
                else:
                    try:
                        text = raw[:200_000].decode("utf-8")
                    except UnicodeDecodeError:
                        digest, hash_mode, _ = sha256_file(path, max_bytes=DEPENDENCY_HASH_MAX_BYTES)
                        record.update({"binary": True, "sha256": digest, "hash_mode": hash_mode, "hash_max_bytes": DEPENDENCY_HASH_MAX_BYTES})
                    else:
                        record["content"] = redact_text(text, redact_values, redact_patterns)
                found.append(record)
            except OSError:
                continue
        if limit_reason:
            break
    if limit_reason:
        found.append({
            "path": "<dependency-scan>",
            "skipped": True,
            "reason": limit_reason,
            "sampled_bytes": sampled_bytes,
            "scanned_files": scanned_files,
            "max_total_bytes": max_total_bytes,
            "max_files": max_files,
        })
    return found
