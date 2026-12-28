"""Dependency security scanning through the OSV public API."""

from __future__ import annotations

import importlib.metadata
import json
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 uses tomli
    import tomli as tomllib


OSV_QUERY_URL = "https://api.osv.dev/v1/query"
_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")
_EGG_NAME = re.compile(r"[#&]egg=([A-Za-z0-9][A-Za-z0-9_.-]*)", re.I)
_PYTHON_MARKER = re.compile(r"python_version\s*(==|!=|<=|>=|<|>)\s*['\"](\d+(?:\.\d+){1,2})['\"]", re.I)


def _pyproject_declarations(project_root: Path) -> list[dict[str, str]]:
    data = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))
    project = data.get("project", {})
    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise ValueError("project.dependencies must be an array")
    result = [{"requirement": str(item), "source": "pyproject.toml:[project].dependencies"} for item in dependencies]
    optional = project.get("optional-dependencies", {})
    if optional and not isinstance(optional, dict):
        raise ValueError("project.optional-dependencies must be a table")
    for group, values in optional.items():
        if not isinstance(values, list):
            raise ValueError(f"project.optional-dependencies.{group} must be an array")
        result.extend({"requirement": str(item), "source": f"pyproject.toml:[project.optional-dependencies].{group}"} for item in values)
    return result


def _requirement_lines(path: Path, project_root: Path, seen: set[Path] | None = None) -> list[tuple[str, str]]:
    seen = set() if seen is None else seen
    path = path.resolve()
    if path in seen:
        return []
    seen.add(path)
    result: list[tuple[str, str]] = []
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for raw in stream:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if " #" in line:
                line = line.split(" #", 1)[0].strip()
            if line.startswith(("-r ", "--requirement ", "-c ", "--constraint ")):
                _, target = line.split(None, 1)
                child = (path.parent / target.strip()).resolve()
                if not child.is_relative_to(project_root) or not child.is_file():
                    raise ValueError(f"included dependency file must exist inside the project root: {target}")
                result.extend(_requirement_lines(child, project_root, seen))
                continue
            if line.startswith(("--index-url ", "--extra-index-url ", "--find-links ", "--trusted-host ")):
                continue
            if line in {"-r", "--requirement", "-c", "--constraint"}:
                continue
            if line.startswith("-e "):
                line = line[3:].strip()
            if line.startswith(("git+", "hg+", "svn+", "bzr+", "http://", "https://")):
                match = _EGG_NAME.search(line)
                if not match:
                    continue
                line = match.group(1)
            result.append((line, path.relative_to(project_root).as_posix()))
    return result


def dependency_declarations(project_root: Path, dependency_files: Iterable[str | Path] = ()) -> list[dict[str, str]]:
    """Collect dependency declarations from pyproject and explicitly selected requirement files."""
    result = _pyproject_declarations(project_root)
    root = project_root.resolve()
    for raw_path in dependency_files:
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"dependency file must be inside the project root: {raw_path}")
        if not path.is_file():
            raise FileNotFoundError(f"dependency file does not exist: {path}")
        source = path.relative_to(root).as_posix()
        result.extend({"requirement": item, "source": item_source} for item, item_source in _requirement_lines(path, root))
    return result


def declared_dependencies(project_root: Path, dependency_files: Iterable[str | Path] = ()) -> list[str]:
    return [item["requirement"] for item in dependency_declarations(project_root, dependency_files)]


def _distribution_name(requirement: str) -> str:
    egg = _EGG_NAME.search(requirement)
    if egg:
        return egg.group(1)
    match = _REQUIREMENT_NAME.match(requirement)
    if not match:
        raise ValueError(f"cannot parse dependency name from {requirement!r}")
    return match.group(1)


def _installed_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _installed_distributions() -> dict[str, str]:
    return {
        distribution.metadata.get("Name", distribution.name).lower().replace("-", "_"): distribution.version
        for distribution in importlib.metadata.distributions()
        if distribution.name and distribution.version
    }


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


def _query_with_retries(
    name: str,
    version: str,
    query: Callable[[str, str | None], dict[str, Any]],
    attempts: int,
    sleep_seconds: float,
) -> tuple[dict[str, Any] | None, str | None]:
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
    return response, None if response is not None else str(last_error or "OSV query failed")


def audit_dependencies(
    project_root: Path,
    query: Callable[[str, str | None], dict[str, Any]] = _query_osv,
    attempts: int = 3,
    sleep_seconds: float = 2.0,
    dependency_files: Iterable[str | Path] = (),
    include_installed: bool = False,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Audit direct project dependencies and return a stable JSON report."""
    if max_workers < 1:
        raise ValueError("max_workers must be at least 1")
    dependencies: list[dict[str, Any]] = []
    vulnerabilities: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    pending: list[tuple[dict[str, Any], str, str]] = []
    declarations = dependency_declarations(project_root, dependency_files)
    grouped: dict[str, dict[str, Any]] = {}
    for declaration in declarations:
        requirement = declaration["requirement"]
        name = _distribution_name(requirement)
        normalized = name.lower().replace("-", "_")
        applicable = _marker_applies(requirement)
        group = grouped.setdefault(normalized, {"name": name, "requirements": [], "sources": [], "applicable": False})
        group["requirements"].append(requirement)
        group["sources"].append(declaration["source"])
        group["applicable"] = bool(group["applicable"] or applicable)
    seen: dict[str, dict[str, Any]] = {}
    for normalized, group in grouped.items():
        name = str(group["name"])
        requirements = list(group["requirements"])
        applicable = bool(group["applicable"])
        requirement = next((item for item in requirements if _marker_applies(item)), requirements[0])
        version = _installed_version(name) if applicable else None
        dependency = {"name": name, "requirement": requirement, "requirements": requirements, "installed_version": version, "applicable": applicable, "sources": sorted(set(group["sources"]))}
        seen[normalized] = dependency
        if not applicable:
            dependencies.append(dependency)
            continue
        if version is None:
            error = {"name": name, "error": "dependency is applicable but not installed"}
            errors.append(error)
            dependency["query_error"] = error["error"]
            dependencies.append(dependency)
            continue
        dependencies.append(dependency)
        pending.append((dependency, name, version))
    if include_installed:
        for normalized, version in sorted(_installed_distributions().items()):
            if normalized in seen:
                continue
            name = normalized.replace("_", "-")
            dependency = {"name": name, "requirement": f"{name}=={version}", "installed_version": version, "applicable": True, "sources": ["installed-environment"]}
            seen[normalized] = dependency
            dependencies.append(dependency)
            pending.append((dependency, name, version))

    if pending:
        worker_count = min(max_workers, len(pending))
        if worker_count == 1:
            results = [
                _query_with_retries(name, version, query, attempts, sleep_seconds)
                for _, name, version in pending
            ]
        else:
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="researchpack-osv") as executor:
                results = list(
                    executor.map(
                        lambda item: _query_with_retries(item[1], item[2], query, attempts, sleep_seconds),
                        pending,
                    )
                )
        for (dependency, name, _), (response, query_error) in zip(pending, results):
            if response is None:
                error = {"name": name, "error": query_error or "OSV query failed"}
                errors.append(error)
                dependency["query_error"] = error["error"]
                continue
            records = response.get("vulns", [])
            if not isinstance(records, list):
                records = []
            dependency["advisory_count"] = len(records)
            for record in records:
                if isinstance(record, dict):
                    vulnerabilities.append({"dependency": name, "id": record.get("id"), "summary": record.get("summary")})
    return {
        "schema_version": "1",
        "source": OSV_QUERY_URL,
        "declaration_sources": sorted({item["source"] for item in declarations}),
        "include_installed": include_installed,
        "max_workers": max_workers,
        "query_count": len(pending),
        "dependencies": dependencies,
        "vulnerabilities": vulnerabilities,
        "errors": errors,
        "status": "fail" if vulnerabilities or errors else "pass",
    }
