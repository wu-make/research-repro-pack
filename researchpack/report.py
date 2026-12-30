from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from .schema import validate_run_manifest
from .utils import is_link_or_reparse_point, read_json, utc_now


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def _table(rows: list[tuple[str, Any]]) -> str:
    return "<table>" + "".join(f"<tr><th>{_esc(key)}</th><td>{_esc(value)}</td></tr>" for key, value in rows) + "</table>"


def build_report(run_dir: Path) -> str:
    def safe_read(name: str, default: Any) -> Any:
        path = run_dir / name
        if path.is_symlink() or (path.exists() and is_link_or_reparse_point(path)):
            return default
        return read_json(path, default)

    raw_run = safe_read("run.json", {})
    raw_environment = safe_read("environment.json", {})
    raw_usage = safe_read("data_usage.json", [])
    raw_artifacts = safe_read("artifacts.json", [])
    run = raw_run if isinstance(raw_run, dict) else {}
    environment = raw_environment if isinstance(raw_environment, dict) else {}
    usage = raw_usage if isinstance(raw_usage, list) else []
    artifacts = raw_artifacts if isinstance(raw_artifacts, list) else []
    warnings = run.get("warnings", [])
    if not isinstance(warnings, list):
        warnings = [warnings]
    schema_errors = validate_run_manifest(run)
    status = run.get("status", "unknown")
    status_class = "ok" if status == "succeeded" else "bad"
    data_rows = []
    for item in usage:
        if not isinstance(item, dict):
            continue
        if not item.get("reads"):
            continue
        data_rows.append(
            "<tr>"
            f"<td>{_esc(item.get('path'))}</td>"
            f"<td>{_esc(item.get('role_hint'))}</td>"
            f"<td>{_esc(item.get('access_count'))}</td>"
            f"<td>{_esc(item.get('sha256'))}</td>"
            f"<td>{_esc(item.get('metadata', {}))}</td>"
            "</tr>"
        )
    artifact_rows = "".join(
        f"<tr><td>{_esc(item.get('path'))}</td><td>{_esc(item.get('size'))}</td><td>{_esc(item.get('sha256'))}</td></tr>"
        for item in artifacts
        if isinstance(item, dict)
    )
    report_warnings = list(warnings)
    if schema_errors:
        report_warnings.append("Run manifest schema validation failed: " + "; ".join(schema_errors))
    warning_html = "".join(f"<li>{_esc(item)}</li>" for item in report_warnings) or "<li>没有发现额外警告</li>"
    platform_info = environment.get("platform", {})
    if not isinstance(platform_info, dict):
        platform_info = {}
    git_info = environment.get("git", {})
    if not isinstance(git_info, dict):
        git_info = {}
    command = run.get("command", [])
    if not isinstance(command, list):
        command = []
    command_text = " ".join(str(item) for item in command)
    html_text = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>Research Repro Pack report</title>
<style>
body { font-family: Inter, Segoe UI, Arial, sans-serif; background: #f5f7fb; color: #172033; margin: 0; padding: 32px; }
main { max-width: 1100px; margin: auto; }
header, .card { background: white; border: 1px solid #e3e8f2; border-radius: 14px; padding: 24px; margin-bottom: 18px; box-shadow: 0 3px 12px rgba(35,52,77,.05); }
h1 { margin: 0 0 8px; font-size: 30px; } h2 { font-size: 18px; margin-top: 0; }
.muted { color: #64748b; } .badge { display: inline-block; border-radius: 99px; padding: 6px 12px; font-weight: 700; }
.ok { background: #dff8ea; color: #087443; } .bad { background: #ffe5e5; color: #a22020; }
code, pre { font-family: Consolas, monospace; background: #f1f5f9; border-radius: 8px; padding: 3px 6px; white-space: pre-wrap; word-break: break-word; }
table { border-collapse: collapse; width: 100%; font-size: 13px; } th, td { border-bottom: 1px solid #edf0f5; padding: 9px; text-align: left; vertical-align: top; }
th { width: 220px; color: #52647c; } .scroll { overflow: auto; }
</style></head><body><main>
<header><h1>Research Repro Pack</h1><p class="muted">运行审计报告 · __RUN_ID__</p><span class="badge __STATUS_CLASS__">__STATUS__</span></header>
<section class="card"><h2>运行摘要</h2>__SUMMARY__</section>
<section class="card"><h2>环境</h2>__ENVIRONMENT__</section>
<section class="card"><h2>实际读取的数据与配置</h2><p class="muted">以下记录来自运行时文件访问和显式记录接口。角色是基于路径命名的候选判断，建议在发布前人工确认。</p><div class="scroll"><table><tr><th>路径</th><th>角色提示</th><th>访问次数</th><th>SHA-256</th><th>轻量元数据</th></tr>__DATA_ROWS__</table></div></section>
<section class="card"><h2>运行产物</h2><div class="scroll"><table><tr><th>路径</th><th>大小</th><th>SHA-256</th></tr>__ARTIFACT_ROWS__</table></div></section>
<section class="card"><h2>需要复核的事项</h2><ul>__WARNINGS__</ul></section>
<footer class="muted">Generated at __GENERATED_AT__ · Research Repro Pack</footer>
</main></body></html>"""
    summary = _table([
        ("命令", command_text),
        ("语言", run.get("language")),
        ("语言钩子", run.get("language_hooks_enabled")),
        ("原生追踪", f"请求={run.get('native_trace_requested')}, 可用={run.get('native_trace_available')}"),
        ("项目目录", run.get("project_root")),
        ("开始时间", run.get("started_at")),
        ("结束时间", run.get("finished_at")),
        ("耗时（秒）", run.get("duration_seconds")),
        ("返回码", run.get("returncode")),
        ("Schema", f"{run.get('schema_version')} · {'valid' if not schema_errors else 'invalid'}"),
        ("终止结果", run.get("termination")),
        ("事件数", run.get("event_count")),
        ("数据候选数", run.get("data_candidate_count")),
        ("产物数", run.get("artifact_count")),
    ])
    environment_table = _table([
        ("系统", platform_info.get("system")),
        ("Python", platform_info.get("python")),
        ("Python 可执行文件", platform_info.get("python_executable")),
        ("Git commit", git_info.get("commit")),
        ("工作区是否有未提交修改", git_info.get("dirty")),
        ("GPU", environment.get("gpu")),
    ])
    return (
        html_text.replace("__RUN_ID__", _esc(run.get("run_id")))
        .replace("__STATUS_CLASS__", status_class)
        .replace("__STATUS__", _esc(status))
        .replace("__SUMMARY__", summary)
        .replace("__ENVIRONMENT__", environment_table)
        .replace("__DATA_ROWS__", "".join(data_rows) or '<tr><td colspan="5">没有观察到文件读取</td></tr>')
        .replace("__ARTIFACT_ROWS__", artifact_rows or '<tr><td colspan="3">没有发现运行产物</td></tr>')
        .replace("__WARNINGS__", warning_html)
        .replace("__GENERATED_AT__", _esc(utc_now()))
    )


def write_report(run_dir: Path) -> Path:
    if is_link_or_reparse_point(run_dir) or not run_dir.is_dir():
        raise ValueError("run directory must be a real directory")
    path = run_dir / "report.html"
    if path.is_symlink() or (path.exists() and is_link_or_reparse_point(path)):
        raise ValueError("report.html must not be a symbolic link or reparse point")
    path.write_text(build_report(run_dir), encoding="utf-8")
    return path
