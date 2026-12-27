"""Network diagnostics for installation and package-index troubleshooting."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping


PUBLIC_PYPI_INDEX = "https://pypi.org/simple/"
PUBLIC_PYPI_JSON = "https://pypi.org/pypi/{project}/json"
_VERSION_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+){1,3})(?:[-_.]([0-9A-Za-z.-]+))?")


def normalize_index_url(value: str) -> str:
    """Return an index URL with credentials removed and one trailing slash."""
    parsed = urllib.parse.urlsplit(str(value).strip())
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"invalid package index URL: {value!r}")
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    safe = urllib.parse.urlunsplit((parsed.scheme, host, parsed.path.rstrip("/"), "", ""))
    return safe.rstrip("/") + "/"


def _pip_config_index(env: Mapping[str, str] | None = None) -> str | None:
    values = env or os.environ
    for key in ("PIP_INDEX_URL", "PIP_INDEX"):
        if values.get(key):
            return str(values[key])
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "pip", "config", "get", "global.index-url"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except OSError:
        return None
    if completed.returncode == 0 and completed.stdout.strip():
        return completed.stdout.strip().splitlines()[-1].strip()
    return None


def effective_index_url(index_url: str | None = None, env: Mapping[str, str] | None = None) -> str:
    """Resolve the index used by pip, falling back to public PyPI."""
    return normalize_index_url(index_url or _pip_config_index(env) or PUBLIC_PYPI_INDEX)


def _fetch_json(url: str, timeout: float = 15.0) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "research-repro-pack"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        value = json.load(response)
    if not isinstance(value, dict):
        raise ValueError(f"unexpected JSON response from {url}")
    return value


def _fetch_text(url: str, timeout: float = 15.0) -> str:
    request = urllib.request.Request(url, headers={"Accept": "text/html", "User-Agent": "research-repro-pack"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def _version_key(value: str) -> tuple[int, ...]:
    match = _VERSION_RE.search(value)
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(1).split("."))


def _simple_versions(html: str, project: str) -> list[str]:
    normalized = re.sub(r"[-_.]+", "[-_.]", project)
    pattern = re.compile(rf"{normalized}[-_](\d+(?:\.\d+){{1,3}})(?:[-_.][^/\"']*)?", re.I)
    values = set(pattern.findall(html))
    return sorted(values, key=_version_key, reverse=True)


def diagnose_pypi(
    project: str = "research-repro-pack",
    index_url: str | None = None,
    public_index_url: str = PUBLIC_PYPI_INDEX,
    env: Mapping[str, str] | None = None,
    fetch_json: Callable[[str], dict[str, Any]] = _fetch_json,
    fetch_text: Callable[[str], str] = _fetch_text,
) -> dict[str, Any]:
    """Compare the effective pip index with public PyPI for one project."""
    if not project.strip():
        raise ValueError("project name cannot be empty")
    selected = effective_index_url(index_url, env)
    public = normalize_index_url(public_index_url)
    project_name = project.strip()
    public_metadata = fetch_json(PUBLIC_PYPI_JSON.format(project=urllib.parse.quote(project_name)))
    releases = public_metadata.get("releases", {})
    public_versions = sorted(
        {str(version) for version in releases} if isinstance(releases, dict) else set(),
        key=_version_key,
        reverse=True,
    )
    selected_versions = _simple_versions(
        fetch_text(urllib.parse.urljoin(selected, urllib.parse.quote(project_name.lower().replace("_", "-")) + "/")),
        project_name.lower().replace("_", "-"),
    )
    latest_public = public_versions[0] if public_versions else None
    latest_selected = selected_versions[0] if selected_versions else None
    stale = bool(latest_public and latest_public not in selected_versions)
    report = {
        "schema_version": "1",
        "project": project_name,
        "effective_index": selected,
        "public_index": public,
        "using_public_index": selected == public,
        "public_latest": latest_public,
        "selected_latest": latest_selected,
        "public_versions": public_versions,
        "selected_versions": selected_versions,
        "mirror_stale": stale,
        "status": "stale" if stale else "ok",
        "recommended_install": f"python -m pip install --index-url {public} {project_name}",
    }
    if stale:
        report["message"] = "The selected index does not contain the latest public release yet."
    return report


def format_diagnostic(report: Mapping[str, Any]) -> str:
    if report.get("status") == "stale":
        return (
            f"PyPI mirror is stale for {report['project']}: "
            f"selected={report.get('selected_latest') or 'none'}, public={report.get('public_latest') or 'unknown'}\n"
            f"Use: {report['recommended_install']}"
        )
    return f"PyPI index is current for {report['project']}: {report.get('public_latest') or 'unknown'}"
