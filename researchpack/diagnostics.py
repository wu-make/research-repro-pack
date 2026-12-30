"""Network diagnostics for installation and package-index troubleshooting."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping


PUBLIC_PYPI_INDEX = "https://pypi.org/simple/"
PUBLIC_PYPI_JSON = "https://pypi.org/pypi/{project}/json"
_VERSION_TOKEN_PATTERN = r"(?:\d+!)?\d+(?:\.\d+)*(?:(?:[-_.]?)(?:a|alpha|b|beta|rc|c|pre|preview)\d*)?(?:(?:[-_.]?)post\d*)?(?:(?:[-_.]?)dev\d*)?(?:\+[0-9A-Za-z_]+(?:\.[0-9A-Za-z_]+)*)?"
_VERSION_RE = re.compile(rf"(?<!\d)(?P<token>{_VERSION_TOKEN_PATTERN})", re.I)
_VERSION_TOKEN_RE = re.compile(
    r"^(?P<epoch>\d+!)?(?P<release>\d+(?:\.\d+)*)"
    r"(?:(?:[-_.]?)(?P<pre>a|alpha|b|beta|rc|c|pre|preview)(?P<pre_num>\d*))?"
    r"(?:(?:[-_.]?)(?P<post>post)(?P<post_num>\d*))?"
    r"(?:(?:[-_.]?)(?P<dev>dev)(?P<dev_num>\d*))?"
    r"(?:\+(?P<local>[0-9A-Za-z_]+(?:\.[0-9A-Za-z_]+)*))?$",
    re.I,
)
_REQUIREMENT_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)\s*(?:\[|[<>=!~;,@\s]|$)")
_REQUIREMENT_FILE_FLAGS = {"-r", "--requirement", "-c", "--constraint"}
_MAX_PREFLIGHT_REQUIREMENT_FILE_BYTES = 2 * 1024 * 1024
_MAX_PREFLIGHT_REQUIREMENT_FILES = 128
_MAX_PREFLIGHT_WARNINGS = 128


def _requirement_project_name(value: str) -> str | None:
    text = str(value).strip()
    at_position = text.find("@")
    direct_url = at_position >= 0 and "://" in text[at_position:]
    if not text or text.startswith(("-", ".", "/", "\\")) or "://" in text or direct_url:
        return None
    match = _REQUIREMENT_NAME_RE.match(text)
    return match.group(1) if match else None


def _requirement_projects(requirements: list[str], base_dir: Path | None = None) -> list[str]:
    """Collect project names from package arguments and bounded requirement files."""
    projects, _ = _requirement_projects_with_warnings(requirements, base_dir)
    return projects


def _requirement_projects_with_warnings(
    requirements: list[str], base_dir: Path | None = None
) -> tuple[list[str], list[str]]:
    """Collect project names and report files that could not be inspected."""
    projects: list[str] = []
    seen_projects: set[str] = set()
    seen_files: set[Path] = set()
    warnings: list[str] = []
    warning_limit_reported = False
    file_count = 0

    def add_warning(message: str) -> None:
        nonlocal warning_limit_reported
        if len(warnings) < _MAX_PREFLIGHT_WARNINGS:
            warnings.append(message)
        elif not warning_limit_reported:
            warnings.append("additional requirement preflight warnings omitted")
            warning_limit_reported = True

    def add_project(value: str) -> None:
        project = _requirement_project_name(value)
        if project and project.lower() not in seen_projects:
            seen_projects.add(project.lower())
            projects.append(project)
        elif "://" in value or value.startswith((".", "/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", value):
            add_warning("uninspectable local or URL requirement entry skipped")

    def read_file(value: str, parent: Path) -> None:
        nonlocal file_count
        value = value.split(" #", 1)[0].strip()
        if not value:
            return
        if file_count >= _MAX_PREFLIGHT_REQUIREMENT_FILES:
            add_warning("requirement include limit reached")
            return
        if "://" in value:
            add_warning("remote requirement include skipped")
            return
        try:
            path = Path(value).expanduser()
            if not path.is_absolute():
                path = parent / path
            path = path.resolve()
            if path in seen_files:
                return
            if not path.is_file():
                add_warning(f"requirement file not found: {path}")
                return
            if path.stat().st_size > _MAX_PREFLIGHT_REQUIREMENT_FILE_BYTES:
                add_warning(f"requirement file exceeds preflight limit: {path}")
                return
            text = path.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            add_warning("requirement file could not be read")
            return
        seen_files.add(path)
        file_count += 1
        parse(text.splitlines(), path.parent)

    def parse(values: list[str], current_dir: Path) -> None:
        index = 0
        while index < len(values):
            token = str(values[index]).strip()
            index += 1
            if not token or token.startswith("#"):
                continue
            if token in _REQUIREMENT_FILE_FLAGS:
                if index < len(values):
                    read_file(str(values[index]).strip(), current_dir)
                    index += 1
                continue
            matched_flag = False
            for flag in ("--requirement", "--constraint"):
                if token.startswith(flag + " "):
                    read_file(token[len(flag):].strip(), current_dir)
                    matched_flag = True
                    break
            if matched_flag:
                continue
            for flag in ("--requirement=", "--constraint="):
                if token.startswith(flag):
                    read_file(token[len(flag):].strip(), current_dir)
                    matched_flag = True
                    break
            if matched_flag:
                continue
            if token.startswith("-r") and len(token) > 2:
                read_file(token[2:].strip(), current_dir)
                continue
            if token.startswith("-c") and len(token) > 2:
                read_file(token[2:].strip(), current_dir)
                continue
            add_project(token.split(" #", 1)[0].strip())

    parse(requirements, base_dir or Path.cwd())
    return projects, warnings


def pip_install_with_fallback(
    requirements: list[str],
    index_url: str | None = None,
    public_index_url: str = PUBLIC_PYPI_INDEX,
    env: Mapping[str, str] | None = None,
    allow_fallback: bool = True,
    runner: Callable[..., Any] = subprocess.run,
    diagnose: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Install requirements and avoid stale mirrors before retrying public PyPI."""
    if not requirements:
        raise ValueError("at least one package requirement is required")
    selected = effective_index_url(index_url, env)
    public = normalize_index_url(public_index_url)
    preflight: list[dict[str, Any]] = []
    force_public = False
    preflight_warnings: list[str] = []
    if allow_fallback and selected != public:
        diagnose_function = diagnose or diagnose_pypi
        projects, preflight_warnings = _requirement_projects_with_warnings(requirements)
        for project_name in projects:
            try:
                report = diagnose_function(project_name, selected, public, env=env)
            except Exception as exc:
                preflight.append({"project": project_name, "status": "preflight-error", "error": type(exc).__name__})
                # An unknown mirror state must never silently fall through to an
                # install from an index that could not be audited.
                force_public = True
                continue
            preflight.append({"project": project_name, "status": report.get("status"), "selected_latest": report.get("selected_latest"), "public_latest": report.get("public_latest")})
            if report.get("status") in {"stale", "mirror-unreachable"}:
                force_public = True
        if preflight_warnings:
            force_public = True
    command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir", "--index-url", selected, *requirements]
    result: dict[str, Any] = {
        "selected_index": selected,
        "public_index": public,
        "fallback_attempted": False,
        "preflight": preflight,
        "preflight_warnings": preflight_warnings,
        "preflight_forced_public": force_public,
        "selected_returncode": None,
        "returncode": 1,
        "command": command,
    }
    if force_public:
        result["fallback_attempted"] = True
        result["fallback_reason"] = "stale-or-unreachable-index"
    else:
        first = runner(command, env=dict(env) if env is not None else None, check=False)
        first_raw_code = getattr(first, "returncode", 1)
        first_code = 0 if first_raw_code == 0 else int(first_raw_code or 1)
        result["selected_returncode"] = first_code
        result["returncode"] = first_code
        if first_code == 0 or not allow_fallback or selected == public:
            return result
        result["fallback_attempted"] = True
        result["fallback_reason"] = "install-failed"
    fallback_command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir", "--index-url", public, *requirements]
    fallback = runner(fallback_command, env=dict(env) if env is not None else None, check=False)
    fallback_raw_code = getattr(fallback, "returncode", 1)
    fallback_code = 0 if fallback_raw_code == 0 else int(fallback_raw_code or 1)
    result.update({"fallback_attempted": True, "fallback_returncode": fallback_code, "returncode": fallback_code, "command": fallback_command})
    return result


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
    values = os.environ if env is None else env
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


def _fetch_json(url: str, timeout: float = 15.0, attempts: int = 3, sleep_seconds: float = 1.0) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query.append(("researchpack_cache", str(time.time_ns())))
    url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query), parsed.fragment))
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "User-Agent": "research-repro-pack",
        },
    )
    value: Any = None
    last_error: Exception | None = None
    for attempt in range(max(1, attempts)):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                value = json.load(response)
            break
        except Exception as exc:
            last_error = exc
            if attempt + 1 < max(1, attempts):
                time.sleep(sleep_seconds * (attempt + 1))
    if value is None:
        raise last_error or RuntimeError(f"failed to fetch {url}")
    if not isinstance(value, dict):
        raise ValueError(f"unexpected JSON response from {url}")
    return value


def _fetch_text(url: str, timeout: float = 15.0, attempts: int = 3, sleep_seconds: float = 1.0) -> str:
    parsed = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query.append(("researchpack_cache", str(time.time_ns())))
    url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query), parsed.fragment))
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "text/html",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "User-Agent": "research-repro-pack",
        },
    )
    last_error: Exception | None = None
    for attempt in range(max(1, attempts)):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8", "replace")
        except Exception as exc:
            last_error = exc
            if attempt + 1 < max(1, attempts):
                time.sleep(sleep_seconds * (attempt + 1))
    raise last_error or RuntimeError(f"failed to fetch {url}")


def _version_key(value: str) -> tuple[Any, ...]:
    match = _VERSION_RE.search(value)
    if not match:
        return (0, (0,), (0,), (0,))
    parsed = _VERSION_TOKEN_RE.fullmatch(match.group("token"))
    if not parsed:
        return (0, (0,), (0,), (0,))
    epoch = int((parsed.group("epoch") or "0").rstrip("!"))
    release = tuple(int(part) for part in parsed.group("release").split("."))
    while len(release) > 1 and release[-1] == 0:
        release = release[:-1]
    pre = (parsed.group("pre") or "").lower()
    pre_rank = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "c": 2, "rc": 2, "pre": 2, "preview": 2}.get(pre, 0)
    pre_serial = int(parsed.group("pre_num") or "0")
    post_serial = int(parsed.group("post_num") or "0")
    dev_serial = int(parsed.group("dev_num") or "0")
    # The first component orders the public release stages according to PEP
    # 440.  Keeping the pre-release rank in the dev key matters for versions
    # such as ``1.0a1.dev1`` versus ``1.0.dev1``.
    if parsed.group("post") and parsed.group("dev"):
        stage = (1, post_serial, 0, dev_serial)
    elif parsed.group("post"):
        stage = (1, post_serial, 1, 0)
    elif pre and parsed.group("dev"):
        stage = (-1, pre_rank, pre_serial, 0, dev_serial)
    elif pre:
        stage = (-1, pre_rank, pre_serial, 1, 0)
    elif parsed.group("dev"):
        stage = (-2, 0, 0, 0, dev_serial)
    else:
        stage = (0, 0, 0, 0, 0)
    local = parsed.group("local")
    if not local:
        local_key: tuple[Any, ...] = (0,)
    else:
        segments: list[tuple[int, Any]] = []
        for segment in local.lower().split("."):
            if segment.isdigit():
                segments.append((1, int(segment)))
            else:
                segments.append((0, segment))
        local_key = (1, *segments)
    return (epoch, release, stage, local_key)


def _simple_versions(html: str, project: str) -> list[str]:
    normalized = re.sub(r"[-_.]+", "[-_.]", project)
    pattern = re.compile(rf"{normalized}[-_](?P<version>{_VERSION_TOKEN_PATTERN})(?=[-_.\/\"'#]|$)", re.I)
    # PyPI's simple API marks yanked files with ``data-yanked``.  Ignore the
    # entire anchor so a yanked newest file cannot make a mirror appear
    # installable when pip would skip it.
    anchor_pattern = re.compile(r"<a\b(?P<attrs>[^>]*)>.*?</a\s*>", re.I | re.S)
    anchors = list(anchor_pattern.finditer(html))
    candidates = (
        [match.group(0) for match in anchors if not re.search(r"\bdata-yanked(?:\s*=|\s|$)", match.group("attrs"), re.I)]
        if anchors
        else [html]
    )
    values: set[str] = set()
    for candidate in candidates:
        for match in pattern.finditer(candidate):
            # The version expression intentionally stops before the
            # wheel/sdist separator, but a local marker can greedily consume
            # the first archive suffix. Strip it so
            # ``1.0+linux.x86_64.tar.gz`` stays ``1.0+linux.x86_64``.
            values.add(re.sub(r"\.(?:tar\.gz|tar|gz|whl|zip)$", "", match.group("version"), flags=re.I))
    return sorted(values, key=_version_key, reverse=True)


def _usable_json_versions(releases: Any) -> set[str]:
    """Return release names that have at least one non-yanked file.

    Test doubles and a few private indexes expose empty file lists. Those are
    retained for compatibility, while real PyPI entries with every file
    yanked are excluded from installability diagnostics.
    """
    if not isinstance(releases, dict):
        return set()
    usable: set[str] = set()
    for version, files in releases.items():
        if not isinstance(files, list) or not files or any(not isinstance(item, dict) or not item.get("yanked", False) for item in files):
            usable.add(str(version))
    return usable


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
    public_json_versions = sorted(
        _usable_json_versions(releases),
        key=_version_key,
        reverse=True,
    )
    project_path = urllib.parse.quote(project_name.lower().replace("_", "-")) + "/"
    public_html = fetch_text(urllib.parse.urljoin(public, project_path))
    public_simple_versions = _simple_versions(public_html, project_name.lower().replace("_", "-"))
    selected_error: str | None = None
    if selected == public:
        selected_versions = public_simple_versions
    else:
        try:
            selected_html = fetch_text(urllib.parse.urljoin(selected, project_path))
        except Exception as exc:
            selected_versions = []
            selected_error = type(exc).__name__
        else:
            selected_versions = _simple_versions(selected_html, project_name.lower().replace("_", "-"))
    public_versions = sorted(set(public_json_versions) | set(public_simple_versions), key=_version_key, reverse=True)
    latest_public = public_versions[0] if public_versions else None
    latest_selected = selected_versions[0] if selected_versions else None
    public_json_latest = public_json_versions[0] if public_json_versions else None
    public_simple_latest = public_simple_versions[0] if public_simple_versions else None
    public_json_newer_than_simple = bool(public_json_latest and public_json_latest not in public_simple_versions)
    public_simple_newer_than_json = bool(public_simple_latest and public_json_latest and public_simple_latest not in public_json_versions)
    public_index_propagating = public_json_newer_than_simple or public_simple_newer_than_json
    public_installable_latest = public_simple_latest or public_json_latest
    stale = bool(public_installable_latest and selected != public and selected_error is None and public_installable_latest not in selected_versions)
    status = "mirror-unreachable" if selected_error else "stale" if stale else "public-index-propagating" if public_index_propagating else "ok"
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
        "public_json_latest": public_json_latest,
        "public_simple_versions": public_simple_versions,
        "public_simple_latest": public_simple_latest,
        "public_installable_latest": public_installable_latest,
        "public_json_newer_than_simple": public_json_newer_than_simple,
        "public_simple_newer_than_json": public_simple_newer_than_json,
        "public_index_propagating": public_index_propagating,
        "mirror_stale": stale,
        "selected_index_error": selected_error,
        "status": status,
        "recommended_install": f"python -m pip install --index-url {public} {project_name}",
    }
    if stale and public_index_propagating:
        report["message"] = "The selected index is behind the public installable index while PyPI JSON and simple responses are still propagating different releases."
    elif stale:
        report["message"] = "The selected index does not contain the latest public release yet."
    elif selected_error:
        report["message"] = "The selected package index could not be reached. Use public PyPI for installation."
    elif public_index_propagating:
        report["message"] = "Public PyPI JSON and simple-index responses are temporarily out of sync."
    return report


def format_diagnostic(report: Mapping[str, Any]) -> str:
    if report.get("status") == "stale":
        public_latest = report.get("public_installable_latest") or report.get("public_latest") or "unknown"
        propagation = " PyPI JSON and simple responses are still propagating different releases." if report.get("public_index_propagating") else ""
        return (
            f"PyPI mirror is stale for {report['project']}: "
            f"selected={report.get('selected_latest') or 'none'}, public={public_latest}\n"
            f"Use: {report['recommended_install']}{propagation}"
        )
    if report.get("status") == "public-index-propagating":
        return f"Public PyPI is still propagating {report['project']} {report.get('public_json_latest') or 'a new release'}"
    if report.get("status") == "mirror-unreachable":
        return (
            f"PyPI mirror is unreachable for {report['project']}.\n"
            f"Use: {report['recommended_install']}"
        )
    return f"PyPI index is current for {report['project']}: {report.get('public_latest') or 'unknown'}"
