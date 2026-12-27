"""Dependency security scanning through the OSV public API."""

from __future__ import annotations

import importlib.metadata
import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 uses tomli
    import tomli as tomllib


OSV_QUERY_URL = "https://api.osv.dev/v1/query"
_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")
_PYTHON_MARKER = re.compile(r"python_version\s*(==|!=|<=|>=|<|>)\s*['\"](\d+(?:\.\d+){1,2})['\"]", re.I)


def declared_dependencies(project_root: Path) -> list[str]:
    data = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = data.get("project", {}).get("dependencies", [])
    if not isinstance(dependencies, list):
        raise ValueError("project.dependencies must be an array")
    return [str(item) for item in dependencies]


def _distribution_name(requirement: str) -> str:
    match = _REQUIREMENT_NAME.match(requirement)
    if not match:
        raise ValueError(f"cannot parse dependency name from {requirement!r}")
    return match.group(1)


def _installed_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _marker_applies(requirement: str) -> bool:
    """Evaluate the common python_version marker without a packaging dependency."""
    match = _PYTHON_MARKER.search(requirement)
    if not match:
        return True
    current = tuple(sys.version_info[:2])
    target_parts = tuple(int(part) for part in match.group(2).split("."))
    target = (target_parts + (0, 0))[:2]
    operator = match.group(1)
    return {
        "==": current == target,
        "!=": current != target,
        "<=": current <= target,
        ">=": current >= target,
        "<": current < target,
        ">": current > target,
    }[operator]


def _query_osv(package: str, version: str | None, timeout: float = 20.0) -> dict[str, Any]:
    query: dict[str, Any] = {"package": {"name": package, "ecosystem": "PyPI"}}
    if version:
        query["version"] = version
    request = urllib.request.Request(
        OSV_QUERY_URL,
        data=json.dumps(query, sort_keys=True).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "research-repro-pack"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        value = json.load(response)
    if not isinstance(value, dict):
        raise ValueError("unexpected OSV response")
    return value


def audit_dependencies(
    project_root: Path,
    query: Callable[[str, str | None], dict[str, Any]] = _query_osv,
    attempts: int = 3,
    sleep_seconds: float = 2.0,
) -> dict[str, Any]:
    """Audit direct project dependencies and return a stable JSON report."""
    dependencies: list[dict[str, Any]] = []
    vulnerabilities: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for requirement in declared_dependencies(project_root):
        name = _distribution_name(requirement)
        applicable = _marker_applies(requirement)
        version = _installed_version(name) if applicable else None
        dependency = {"name": name, "requirement": requirement, "installed_version": version, "applicable": applicable}
        if not applicable:
            dependencies.append(dependency)
            continue
        if version is None:
            error = {"name": name, "error": "dependency is applicable but not installed"}
            errors.append(error)
            dependency["query_error"] = error["error"]
            dependencies.append(dependency)
            continue
        response: dict[str, Any] | None = None
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            try:
                response = query(name, version)
                break
            except Exception as exc:  # network and service errors must be visible
                last_error = exc
                if attempt + 1 < max(1, attempts):
                    time.sleep(sleep_seconds)
        if response is None:
            error = {"name": name, "error": str(last_error or "OSV query failed")}
            errors.append(error)
            dependency["query_error"] = error["error"]
        else:
            records = response.get("vulns", [])
            if not isinstance(records, list):
                records = []
            dependency["advisory_count"] = len(records)
            for record in records:
                if isinstance(record, dict):
                    vulnerabilities.append({"dependency": name, "id": record.get("id"), "summary": record.get("summary")})
        dependencies.append(dependency)
    return {
        "schema_version": "1",
        "source": OSV_QUERY_URL,
        "dependencies": dependencies,
        "vulnerabilities": vulnerabilities,
        "errors": errors,
        "status": "fail" if vulnerabilities or errors else "pass",
    }
