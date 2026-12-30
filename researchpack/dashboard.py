from __future__ import annotations

import json
import re
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .schema import validate_run_manifest


RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_MAX_EVIDENCE_BUFFER_CHARS = 2 * 1024 * 1024
_MAX_UNPAGED_EVIDENCE_ITEMS = 10_000
_MAX_EVIDENCE_VALUE_DEPTH = 256
_MAX_DASHBOARD_METADATA_BYTES = 2 * 1024 * 1024
_MAX_DASHBOARD_REPORT_BYTES = 8 * 1024 * 1024
# The paged endpoint already retains only one page in memory.  The legacy
# unpaged endpoint is still useful to API clients, so cap each evidence file
# independently to keep four arrays from multiplying an otherwise bounded
# value limit into an unbounded response.
_MAX_PAGED_EVIDENCE_BYTES = 8 * 1024 * 1024
_MAX_UNPAGED_EVIDENCE_BYTES = 8 * 1024 * 1024
_MAX_UNPAGED_EVIDENCE_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_DASHBOARD_API_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_UNPAGED_RUNS = 10_000


class EvidenceArrayError(ValueError):
    """Raised when a stored evidence array cannot be read completely."""


class EvidenceArrayLimitError(EvidenceArrayError):
    """Raised when a valid evidence array exceeds a dashboard byte budget."""


class DashboardLimitError(ValueError):
    """Raised when a legacy unpaged Dashboard request exceeds a safe bound."""


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {value}")


def _validate_evidence_value(value: Any) -> None:
    """Reject deeply nested values without recursively walking user data."""
    pending: list[tuple[Any, int]] = [(value, 1)]
    while pending:
        current, depth = pending.pop()
        if depth > _MAX_EVIDENCE_VALUE_DEPTH:
            raise EvidenceArrayError("evidence value exceeds nesting limit")
        if isinstance(current, str) and len(current) > _MAX_EVIDENCE_BUFFER_CHARS:
            raise EvidenceArrayError("evidence string exceeds parser limit")
        if isinstance(current, dict):
            pending.extend((child, depth + 1) for child in current.values())
        elif isinstance(current, list):
            pending.extend((child, depth + 1) for child in current)


def _safe_run_directory(runs_root: Path, candidate: Path) -> Path | None:
    """Return a run directory only when it stays inside the runs root.

    The dashboard serves local evidence files. Rejecting symlinked or junctioned
    run directories prevents a crafted store from exposing an unrelated path.
    ``resolve`` also catches Windows junctions on supported Python versions.
    """
    try:
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    manifest = resolved / "run.json"
    if manifest.is_symlink():
        return None
    try:
        manifest_resolved = manifest.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if (
        resolved.parent != runs_root
        or not resolved.is_dir()
        or manifest_resolved.parent != resolved
        or not manifest_resolved.is_file()
    ):
        return None
    return resolved


def _resolved_runs_root(store: Path) -> Path | None:
    try:
        store_root = store.resolve()
        runs = store / "runs"
        if runs.is_symlink():
            return None
        root = runs.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return root if root.parent == store_root and root.is_dir() else None


def _safe_run_file(run_path: Path, name: str) -> Path | None:
    """Resolve a fixed run file only when it remains inside that run directory."""
    candidate = run_path / name
    try:
        if candidate.is_symlink():
            return None
        if not candidate.exists():
            return candidate
        resolved = candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if resolved.parent != run_path:
        return None
    return resolved


def _read_dashboard_json(path: Path | None, default: Any) -> Any:
    """Read dashboard metadata with strict JSON and bounded failure behavior."""
    if path is None:
        return default
    try:
        if path.stat().st_size > _MAX_DASHBOARD_METADATA_BYTES:
            return default
        return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant)
    except (OSError, UnicodeError, ValueError, RecursionError, MemoryError):
        return default


def _run_directories(store: Path) -> list[Path]:
    root = _resolved_runs_root(store)
    if root is None:
        return []
    paths = []
    try:
        entries = root.iterdir()
        for path in entries:
            safe = _safe_run_directory(root, path)
            if safe is not None:
                paths.append(safe)
    except OSError:
        return []
    return sorted(paths, reverse=True)


def _run_summary(path: Path) -> dict[str, Any]:
    run_file = _safe_run_file(path, "run.json")
    raw_run = _read_dashboard_json(run_file, {})
    run = raw_run if isinstance(raw_run, dict) else {}
    command = run.get("command", [])
    if not isinstance(command, list):
        command = []
    warnings = run.get("warnings", [])
    if not isinstance(warnings, list):
        warnings = []
    schema_errors = validate_run_manifest(raw_run)
    return {
        "run_id": run.get("run_id", path.name),
        "status": run.get("status", "unknown"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "duration_seconds": run.get("duration_seconds", 0),
        "language": run.get("language", "unknown"),
        "command": [str(item) for item in command],
        "file_access_count": run.get("file_access_count", 0),
        "data_candidate_count": run.get("data_candidate_count", 0),
        "artifact_count": run.get("artifact_count", 0),
        "warnings_count": len(warnings),
        "schema_valid": not schema_errors,
        "schema_errors": schema_errors,
    }


def _bounded_page(value: str | None, default: int = 50, maximum: int = 200) -> int:
    try:
        parsed = int(value) if value is not None else default
    except ValueError:
        parsed = default
    return max(1, min(parsed, maximum))


def _offset(value: str | None) -> int:
    try:
        return max(0, int(value or 0))
    except ValueError:
        return 0


def _page(items: list[Any], limit: int, offset: int) -> tuple[list[Any], dict[str, Any]]:
    return items[offset:offset + limit], {"total": len(items), "limit": limit, "offset": offset, "has_more": offset + limit < len(items)}


def _iter_json_array(path: Path):
    """Yield array members incrementally and reject truncated or malformed JSON."""
    decoder = json.JSONDecoder(parse_constant=_reject_json_constant)
    try:
        with path.open("r", encoding="utf-8") as stream:
            buffer = ""
            started = False
            expect_value = True
            after_comma = False

            def consume_trailing() -> None:
                if buffer.strip():
                    raise EvidenceArrayError("trailing data after JSON array")
                while True:
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        return
                    if chunk.strip():
                        raise EvidenceArrayError("trailing data after JSON array")

            while True:
                if not buffer:
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        if not started:
                            raise EvidenceArrayError("evidence file is empty")
                        raise EvidenceArrayError("truncated JSON array")
                    buffer = chunk
                buffer = buffer.lstrip()
                if not started:
                    if not buffer.startswith("["):
                        raise EvidenceArrayError("evidence file is not a JSON array")
                    buffer = buffer[1:]
                    started = True
                buffer = buffer.lstrip()
                if expect_value:
                    if buffer.startswith("]"):
                        if after_comma:
                            raise EvidenceArrayError("trailing comma in JSON array")
                        buffer = buffer[1:]
                        consume_trailing()
                        return
                    if buffer.startswith(","):
                        raise EvidenceArrayError("unexpected comma in JSON array")
                    try:
                        value, end = decoder.raw_decode(buffer)
                    except json.JSONDecodeError:
                        chunk = stream.read(64 * 1024)
                        if not chunk:
                            raise EvidenceArrayError("truncated or malformed JSON array")
                        if len(buffer) + len(chunk) > _MAX_EVIDENCE_BUFFER_CHARS:
                            raise EvidenceArrayError("evidence value exceeds parser limit")
                        buffer += chunk
                        continue
                    except (ValueError, RecursionError, MemoryError) as exc:
                        raise EvidenceArrayError("malformed or unsupported JSON value") from exc
                    _validate_evidence_value(value)
                    yield value
                    buffer = buffer[end:]
                    expect_value = False
                    after_comma = False
                    continue
                if buffer.startswith("]"):
                    buffer = buffer[1:]
                    consume_trailing()
                    return
                if buffer.startswith(","):
                    buffer = buffer[1:]
                    expect_value = True
                    after_comma = True
                    continue
                raise EvidenceArrayError("missing comma or closing bracket in JSON array")
    except EvidenceArrayError:
        raise
    except (OSError, UnicodeError, RecursionError) as exc:
        raise EvidenceArrayError("unable to read evidence JSON") from exc


def _encoded_json_value_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, UnicodeError, ValueError, RecursionError, MemoryError) as exc:
        raise EvidenceArrayError("evidence value cannot be serialized") from exc


def _json_array_page(path: Path, limit: int, offset: int) -> tuple[list[Any], dict[str, Any]]:
    """Read only one page while retaining a bounded number of array members."""
    limit = max(1, int(limit))
    offset = max(0, int(offset))
    items: list[Any] = []
    total = 0
    page_bytes = 2
    try:
        for value in _iter_json_array(path):
            if offset <= total < offset + limit:
                value_bytes = _encoded_json_value_size(value) + (1 if items else 0)
                if page_bytes + value_bytes > _MAX_PAGED_EVIDENCE_BYTES:
                    raise EvidenceArrayLimitError("evidence page exceeds byte limit")
                items.append(value)
                page_bytes += value_bytes
            total += 1
    except EvidenceArrayLimitError:
        return [], {
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": False,
            "complete": False,
            "error": "evidence-page-too-large",
        }
    except EvidenceArrayError:
        return [], {
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": False,
            "complete": False,
            "error": "invalid-evidence-json",
        }
    return items, {"total": total, "limit": limit, "offset": offset, "has_more": offset + limit < total, "complete": True}


def _read_evidence_array_bounded(path: Path, byte_limit: int) -> tuple[list[Any], int]:
    """Read one complete evidence array while enforcing a serialized byte budget."""
    values: list[Any] = []
    encoded_bytes = 2  # account for the surrounding JSON array brackets
    for value in _iter_json_array(path):
        if len(values) >= _MAX_UNPAGED_EVIDENCE_ITEMS:
            raise EvidenceArrayError("evidence array exceeds unpaged item limit")
        encoded_bytes += _encoded_json_value_size(value) + (1 if values else 0)
        if encoded_bytes > min(_MAX_UNPAGED_EVIDENCE_BYTES, max(0, int(byte_limit))):
            raise EvidenceArrayLimitError("evidence array exceeds unpaged byte limit")
        values.append(value)
    return values, encoded_bytes


def _read_evidence_array(path: Path) -> list[Any]:
    """Read a complete evidence array for the unpaged endpoint."""
    values, _ = _read_evidence_array_bounded(path, _MAX_UNPAGED_EVIDENCE_BYTES)
    return values


def _run_detail(path: Path, limit: int | None = None, offset: int = 0) -> dict[str, Any]:
    run_file = _safe_run_file(path, "run.json")
    raw_run = _read_dashboard_json(run_file, {})
    run = dict(raw_run) if isinstance(raw_run, dict) else {}
    if run:
        command = run.get("command", [])
        run["command"] = [str(item) for item in command] if isinstance(command, list) else []
        warnings = run.get("warnings", [])
        run["warnings"] = warnings if isinstance(warnings, list) else []
    schema_errors = validate_run_manifest(raw_run)
    environment_file = _safe_run_file(path, "environment.json")
    raw_environment = _read_dashboard_json(environment_file, {})
    environment = raw_environment if isinstance(raw_environment, dict) else {}
    array_keys = ("data_usage", "artifacts", "parameters", "metrics")
    pagination: dict[str, dict[str, Any]] = {}
    evidence_errors: dict[str, str] = {}
    if limit is None:
        arrays = {}
        remaining_evidence_bytes = _MAX_UNPAGED_EVIDENCE_RESPONSE_BYTES
        for key in array_keys:
            evidence_file = _safe_run_file(path, f"{key}.json")
            try:
                if evidence_file is None:
                    raise EvidenceArrayError("evidence file resolves outside run directory")
                arrays[key], consumed_bytes = _read_evidence_array_bounded(evidence_file, remaining_evidence_bytes)
                remaining_evidence_bytes = max(0, remaining_evidence_bytes - consumed_bytes)
            except EvidenceArrayLimitError:
                arrays[key] = []
                evidence_errors[key] = "evidence-size-limit"
                remaining_evidence_bytes = 0
            except EvidenceArrayError:
                arrays[key] = []
                evidence_errors[key] = "invalid-evidence-json"
    else:
        arrays = {}
        for key in array_keys:
            evidence_file = _safe_run_file(path, f"{key}.json")
            if evidence_file is None:
                arrays[key] = []
                pagination[key] = {
                    "total": 0,
                    "limit": limit,
                    "offset": offset,
                    "has_more": False,
                    "complete": False,
                    "error": "invalid-evidence-json",
                }
            else:
                arrays[key], pagination[key] = _json_array_page(evidence_file, limit, offset)
    language_hooks_file = _safe_run_file(path, "language_hooks.json")
    raw_language_hooks = _read_dashboard_json(language_hooks_file, {})
    language_hooks = raw_language_hooks if isinstance(raw_language_hooks, dict) else {}
    platform_value = environment.get("platform")
    platform = platform_value if isinstance(platform_value, dict) else None
    git = environment.get("git") if isinstance(environment.get("git"), dict) else None
    packages = environment.get("packages", {}) if isinstance(environment.get("packages", {}), dict) else {}
    result = {
        "run": run,
        "schema_valid": not schema_errors,
        "schema_errors": schema_errors,
        "environment": {
            "python": platform.get("python") if platform is not None else None,
            "platform": platform,
            "git": git,
            "gpu": environment.get("gpu"),
            "dependency_files": environment.get("dependency_files", []),
            "package_count": len(packages.get("pip_freeze", [])),
            "researchpack": environment.get("researchpack", {}),
        },
        "language_hooks": language_hooks,
        **arrays,
        "report_url": f"/report/{path.name}",
    }
    if limit is not None:
        result["pagination"] = pagination
    if evidence_errors:
        result["evidence_errors"] = evidence_errors
    return result


PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Research Repro Pack Dashboard</title>
<style>
:root{color-scheme:dark;--bg:#10151c;--panel:#18212b;--line:#2b3947;--text:#e6edf3;--muted:#91a4b7;--accent:#6ee7b7;--warn:#fbbf24;--bad:#fb7185}
*{box-sizing:border-box}body{margin:0;background:linear-gradient(135deg,#0d1218,#142331);color:var(--text);font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
.wrap{max-width:1240px;margin:0 auto;padding:32px 20px}.hero{display:flex;justify-content:space-between;gap:20px;align-items:flex-end;margin-bottom:24px}.eyebrow{color:var(--accent);letter-spacing:.12em;text-transform:uppercase;font-size:12px;font-weight:700}.hero h1{font-size:32px;line-height:1.15;margin:8px 0}.hero p{color:var(--muted);margin:0;max-width:720px}.cards{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin:20px 0}.card,.panel{background:rgba(24,33,43,.9);border:1px solid var(--line);border-radius:14px;box-shadow:0 14px 35px rgba(0,0,0,.18)}.card{padding:16px}.card strong{display:block;font-size:25px}.card span{color:var(--muted);font-size:12px}.grid{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(320px,.9fr);gap:16px}.panel{padding:16px;overflow:hidden}.panel h2{font-size:16px;margin:0 0 12px}.table-wrap{overflow:auto}.runs{width:100%;border-collapse:collapse}.runs th,.runs td{text-align:left;padding:10px 8px;border-bottom:1px solid var(--line);white-space:nowrap}.runs th{color:var(--muted);font-size:12px;font-weight:600}.runs tr{cursor:pointer}.runs tr:hover{background:#223140}.status{font-size:11px;padding:3px 8px;border-radius:99px;background:#263442}.status.succeeded{color:var(--accent);background:#12362f}.status.failed{color:var(--bad);background:#3b1c28}.muted{color:var(--muted)}.mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;overflow-wrap:anywhere}.detail dl{display:grid;grid-template-columns:125px 1fr;gap:7px;margin:0 0 14px}.detail dt{color:var(--muted)}.detail dd{margin:0}.list{max-height:220px;overflow:auto;padding-left:18px}.bar{height:8px;border-radius:99px;background:#253443;overflow:hidden}.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--accent),#60a5fa)}.pill{display:inline-block;margin:2px 4px 2px 0;padding:3px 7px;border:1px solid var(--line);border-radius:99px;color:var(--muted);font-size:11px}.empty{color:var(--muted);padding:18px 0}.error{color:var(--bad)}@media(max-width:1050px){.cards{grid-template-columns:repeat(3,1fr)}}@media(max-width:850px){.cards{grid-template-columns:repeat(2,1fr)}.grid{grid-template-columns:1fr}.hero{display:block}}
</style></head><body><main class="wrap"><section class="hero"><div><div class="eyebrow">Research Repro Pack</div><h1>Experiment evidence, at a glance</h1><p>Local audit dashboard for captured commands, environments, data inputs, artifacts and warnings. Everything is served from the project store.</p></div><div class="muted" id="updated">Loading…</div></section><section class="cards" id="cards"></section><section class="grid"><section class="panel"><h2>Runs</h2><div class="table-wrap"><table class="runs"><thead><tr><th>Status</th><th>Started</th><th>Language</th><th>Duration</th><th>Data</th><th>Command</th></tr></thead><tbody id="runs"></tbody></table></div><div id="run-pagination" class="muted"></div></section><section class="panel detail" id="detail"><h2>Run details</h2><div class="empty">Select a run to inspect its evidence.</div></section></section></main>
<script>
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt=v=>v===undefined||v===null?'—':esc(v);
let runs=[], runOffset=0, runPageSize=50;
async function loadRuns(offset=0){
  const response=await fetch(`/api/runs?limit=${runPageSize}&offset=${offset}`); if(!response.ok) throw new Error('Cannot load runs'); const page=await response.json(); runs=page.items||[]; runOffset=page.offset||0;
  const total=page.total||0, success=runs.filter(x=>x.status==='succeeded').length, data=runs.reduce((n,x)=>n+(x.data_candidate_count||0),0), warnings=runs.reduce((n,x)=>n+(x.warnings_count||0),0), valid=runs.filter(x=>x.schema_valid).length;
  document.getElementById('cards').innerHTML=[['Runs',total],['Succeeded',success],['Schema valid',valid],['Data candidates',data],['Warnings',warnings]].map(x=>`<div class="card"><strong>${x[1]}</strong><span>${x[0]}</span></div>`).join('');
  document.getElementById('updated').textContent=`${total} captured run${total===1?'':'s'}`;
  const body=document.getElementById('runs'); body.innerHTML=runs.length?runs.map((r,i)=>`<tr onclick="showRun(${i})"><td><span class="status ${esc(r.status)}">${esc(r.status)}</span></td><td>${fmt(r.started_at)}</td><td>${fmt(r.language)}</td><td>${fmt(r.duration_seconds)}s</td><td>${fmt(r.data_candidate_count)}</td><td class="mono">${esc((r.command||[]).join(' '))}</td></tr>`).join(''):`<tr><td colspan="6" class="empty">No runs yet. Use <span class="mono">researchpack run -- …</span> first.</td></tr>`;
  document.getElementById('run-pagination').innerHTML=page.total>runPageSize?`<button ${runOffset===0?'disabled':''} onclick="loadRuns(${Math.max(0,runOffset-runPageSize)})">Previous</button> <span class="muted">${runOffset+1}–${Math.min(runOffset+runs.length,page.total)} of ${page.total}</span> <button ${page.has_more?'':'disabled'} onclick="loadRuns(${runOffset+runPageSize})">Next</button>`:'';
  if(runs.length) showRun(0);
}
async function showRun(index, offset=0){
  const r=runs[index], panel=document.getElementById('detail'); panel.innerHTML='<h2>Run details</h2><div class="empty">Loading…</div>';
  const response=await fetch('/api/runs/'+encodeURIComponent(r.run_id)+`?limit=100&offset=${offset}`); if(!response.ok){panel.innerHTML='<h2>Run details</h2><div class="error">Unable to load this run.</div>';return} const d=await response.json(), run=d.run||{};
  const files=(d.data_usage||[]).slice(0,40).map(x=>`<li><span class="mono">${esc(x.path)}</span> <span class="pill">${esc(x.role_hint||'input')}</span></li>`).join('')||'<li class="muted">No file evidence</li>';
  const arts=(d.artifacts||[]).slice(0,30).map(x=>`<li><span class="mono">${esc(x.path)}</span> <span class="muted">${fmt(x.size)} bytes</span></li>`).join('')||'<li class="muted">No artifacts</li>';
  const warnings=(run.warnings||[]).map(x=>`<li class="error">${esc(x)}</li>`).join('')||'<li class="muted">No warnings</li>';
  const termination=run.termination||{};
  const schemaLabel=d.schema_valid?'valid':'invalid';
  const schemaClass=d.schema_valid?'succeeded':'failed';
  const terminationLabel=termination.requested?(termination.succeeded?'confirmed':'not confirmed'):'not requested';
  const pagination=Object.values(d.pagination||{}), anyMore=pagination.some(x=>x.has_more), invalidEvidence=pagination.some(x=>x.error), totalEvidence=d.pagination?.data_usage?.total||0; const pageInfo=(offset>0||anyMore||invalidEvidence)?`${invalidEvidence?'<div class="error">Some evidence files are incomplete or invalid JSON. The affected page was withheld.</div>':''}${offset>0||anyMore?`<div class="muted"><button ${offset===0?'disabled':''} onclick="showRun(${index},${Math.max(0,offset-100)})">Previous evidence</button> <span>page ${Math.floor(offset/100)+1}, ${totalEvidence} observed inputs</span> <button ${anyMore?'':'disabled'} onclick="showRun(${index},${offset+100})">Next evidence</button></div>`:''}`:'';
  panel.innerHTML=`<h2>${esc(run.run_id||r.run_id)}</h2><dl><dt>Status</dt><dd><span class="status ${esc(run.status)}">${esc(run.status)}</span></dd><dt>Schema</dt><dd><span class="status ${schemaClass}">${schemaLabel}</span>${d.schema_errors?.length?` <span class="muted">${esc(d.schema_errors.join('; '))}</span>`:''}</dd><dt>Command</dt><dd class="mono">${esc((run.command||[]).join(' '))}</dd><dt>Language</dt><dd>${fmt(run.language)} ${d.language_hooks?.enabled?'<span class="pill">hook enabled</span>':''}</dd><dt>Duration</dt><dd>${fmt(run.duration_seconds)} seconds</dd><dt>Evidence</dt><dd>${fmt(run.file_access_count)} accesses, ${fmt(run.data_candidate_count)} data candidates</dd><dt>Termination</dt><dd>${esc(terminationLabel)}${termination.method?` <span class="pill">${esc(termination.method)}</span>`:''}</dd><dt>Report</dt><dd><a href="${esc(d.report_url)}" target="_blank">Open HTML report</a></dd></dl>${pageInfo}<h3>Observed inputs</h3><ul class="list">${files}</ul><h3>Artifacts</h3><ul class="list">${arts}</ul><h3>Warnings</h3><ul class="list">${warnings}</ul>`;
}
loadRuns().catch(error=>{document.getElementById('updated').innerHTML='<span class="error">'+esc(error.message)+'</span>'});
</script></body></html>'''


class DashboardServer:
    def __init__(self, project_root: Path, store: Path):
        self.project_root = project_root.resolve()
        self.store = store.resolve()

    def runs(self, limit: int | None = None, offset: int = 0) -> list[dict[str, Any]] | dict[str, Any]:
        paths = _run_directories(self.store)
        if limit is None:
            if len(paths) > _MAX_UNPAGED_RUNS:
                raise DashboardLimitError("unpaged run list exceeds dashboard limit")
            return [_run_summary(path) for path in paths]
        limit = max(1, int(limit))
        offset = max(0, int(offset))
        selected = paths[offset:offset + limit]
        return {
            "items": [_run_summary(path) for path in selected],
            "total": len(paths),
            "limit": limit,
            "offset": offset,
            "has_more": offset + limit < len(paths),
        }

    def detail(self, run_id: str, limit: int | None = None, offset: int = 0) -> dict[str, Any] | None:
        if not RUN_ID_RE.fullmatch(run_id):
            return None
        root = _resolved_runs_root(self.store)
        path = _safe_run_directory(root, root / run_id) if root is not None else None
        if path is None:
            return None
        if limit is not None:
            limit = max(1, int(limit))
            offset = max(0, int(offset))
        return _run_detail(path, limit, offset)

    def make_server(self, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
        dashboard = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, payload: Any, status: int = 200) -> None:
                try:
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                except (TypeError, UnicodeError, ValueError, RecursionError, MemoryError):
                    self._send(b'{"error":"invalid dashboard response"}', "application/json; charset=utf-8", 500)
                    return
                if len(body) > _MAX_DASHBOARD_API_RESPONSE_BYTES:
                    self._send(b'{"error":"dashboard response too large"}', "application/json; charset=utf-8", 413)
                    return
                self._send(body, "application/json; charset=utf-8", status)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                route = unquote(parsed.path)
                query = parse_qs(parsed.query)
                if route == "/":
                    self._send(PAGE.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if route == "/api/runs":
                    paged = "limit" in query or "offset" in query
                    limit = _bounded_page(query.get("limit", [None])[0]) if paged else None
                    try:
                        payload = dashboard.runs(limit, _offset(query.get("offset", [None])[0]))
                    except DashboardLimitError:
                        self._send(b'{"error":"dashboard run list too large"}', "application/json; charset=utf-8", 413)
                        return
                    self._send_json(payload)
                    return
                if route.startswith("/api/runs/"):
                    paged = "limit" in query or "offset" in query
                    limit = _bounded_page(query.get("limit", [None])[0]) if paged else None
                    detail = dashboard.detail(route.rsplit("/", 1)[-1], limit, _offset(query.get("offset", [None])[0]))
                    if detail is None:
                        self._send_json({"error": "run not found"}, 404)
                    else:
                        self._send_json(detail)
                    return
                if route.startswith("/report/"):
                    run_id = route.rsplit("/", 1)[-1]
                    if not RUN_ID_RE.fullmatch(run_id):
                        self._send(b"Not found", "text/plain; charset=utf-8", 404)
                        return
                    root = _resolved_runs_root(dashboard.store)
                    run_path = _safe_run_directory(root, root / run_id) if root is not None else None
                    report = _safe_run_file(run_path, "report.html") if run_path is not None else None
                    if report is None or not report.is_file():
                        self._send(b"Report not found", "text/plain; charset=utf-8", 404)
                    else:
                        try:
                            if report.stat().st_size > _MAX_DASHBOARD_REPORT_BYTES:
                                self._send(b"Report too large", "text/plain; charset=utf-8", 413)
                            else:
                                self._send(report.read_bytes(), "text/html; charset=utf-8")
                        except OSError:
                            self._send(b"Report not found", "text/plain; charset=utf-8", 404)
                    return
                self._send(b"Not found", "text/plain; charset=utf-8", 404)

            def log_message(self, format: str, *args: Any) -> None:
                return

        return ThreadingHTTPServer((host, port), Handler)


def serve_dashboard(project_root: Path, store: Path, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    dashboard = DashboardServer(project_root, store)
    server = dashboard.make_server(host, port)
    address = f"http://{host}:{server.server_address[1]}/"
    print(f"Research Repro Pack Dashboard: {address}")
    if open_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
