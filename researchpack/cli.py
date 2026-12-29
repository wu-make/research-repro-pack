from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import config_value, load_project_config
from .environment import DEPENDENCY_SCAN_MAX_BYTES, DEPENDENCY_SCAN_MAX_FILES, collect_environment, collect_dependency_files
from .dashboard import serve_dashboard
from .exporter import export_run
from .inventory import SOURCE_INVENTORY_MAX_FILES, snapshot_files, source_inventory
from .models import RunConfig
from .recorder import RunRecorder
from .report import write_report
from .schema import validate_run_manifest
from .diagnostics import diagnose_pypi, format_diagnostic, pip_install_with_fallback
from .security import audit_dependencies
from .utils import natural_path, read_json, write_json


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", default=".", help="科研项目根目录，默认为当前目录")
    parser.add_argument("--store", default=None, help="运行记录目录，默认是项目下的 .researchpack")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="researchpack", description="Capture actual experiment inputs, environments, parameters, and artifacts.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="在审计包装器中运行一条实验命令")
    _common(run)
    run.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="给子进程增加环境变量，可重复使用")
    run.add_argument("--no-source", action="store_true", help="不生成项目源代码清单")
    run.add_argument("--include-data", action="store_true", help="导出时可用的数据复制选项，运行期间仍只记录哈希")
    run.add_argument("--native-trace", action="store_true", default=None, help="Linux 上使用 strace 补充非 Python 文件访问记录")
    run.add_argument("--max-hash-mb", type=int, default=None, help="完整哈希的单文件上限，默认 1024 MB")
    run.add_argument("--dependency-scan-max-mb", type=int, default=None, help="依赖文件聚合采样上限，默认 64 MB")
    run.add_argument("--dependency-scan-max-files", type=int, default=None, help="依赖文件扫描数量上限，默认 10000")
    run.add_argument("--source-inventory-max-files", type=int, default=None, help="源文件清单数量上限，默认 200000")
    run.add_argument("--timeout", type=float, default=None, help="实验最长运行秒数，超时后终止整个进程树")
    run.add_argument("--redact-name", action="append", default=[], metavar="NAME", help="额外按名称脱敏的参数或环境变量，可重复使用")
    run.add_argument("command_args", nargs=argparse.REMAINDER, help="实验命令，放在 -- 之后")

    snapshot = commands.add_parser("snapshot", help="只扫描项目源代码和依赖文件，不运行实验")
    _common(snapshot)
    snapshot.add_argument("--out", default=None, help="JSON 输出路径，默认写入标准输出")
    snapshot.add_argument("--max-hash-mb", type=int, default=None)
    snapshot.add_argument("--dependency-scan-max-mb", type=int, default=None, help="依赖文件聚合采样上限，默认 64 MB")
    snapshot.add_argument("--dependency-scan-max-files", type=int, default=None, help="依赖文件扫描数量上限，默认 10000")
    snapshot.add_argument("--source-inventory-max-files", type=int, default=None, help="源文件清单数量上限，默认 200000")

    listing = commands.add_parser("list", help="列出已记录的运行")
    _common(listing)

    export = commands.add_parser("export", help="把某次运行整理成可分享复现包")
    _common(export)
    export.add_argument("--run", required=True, help="运行 ID，或直接传入 run 目录路径")
    export.add_argument("--out", required=True, help="输出目录路径")
    export.add_argument("--no-source", action="store_true")
    export.add_argument("--include-data", action="store_true", help="复制可识别的数据文件，默认不复制隐私或大文件")
    export.add_argument("--sanitize", action="store_true", help="导出时脱敏本机路径、凭据字段和文本配置")
    export.add_argument("--redact-name", action="append", default=[], metavar="NAME", help="脱敏模式下额外按名称匹配的字段，可重复使用")
    export.add_argument("--zip", action="store_true", help="额外生成 zip 文件")

    report = commands.add_parser("report", help="重新生成某次运行的 HTML 审计报告")
    _common(report)
    report.add_argument("--run", required=True)

    validate = commands.add_parser("validate", help="校验某次运行的 JSON schema")
    _common(validate)
    validate.add_argument("--run", required=True)

    dashboard = commands.add_parser("dashboard", help="启动本地可视化审计 Dashboard")
    _common(dashboard)
    dashboard.add_argument("--host", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8765)
    dashboard.add_argument("--open", action="store_true", help="启动后自动打开默认浏览器")

    init = commands.add_parser("init", help="在项目中写入一个最小配置文件")
    _common(init)
    init.add_argument("--force", action="store_true")

    mirror = commands.add_parser("diagnose-pypi", help="诊断当前 PyPI 镜像是否落后于公共 PyPI")
    mirror.add_argument("--project", default="research-repro-pack")
    mirror.add_argument("--index-url", default=None)
    mirror.add_argument("--public-index-url", default="https://pypi.org/simple/")
    mirror.add_argument("--json", action="store_true")
    mirror.add_argument("--strict", action="store_true", help="镜像落后或网络错误时返回失败")

    pip_install = commands.add_parser("pip-install", help="使用当前镜像安装，失败时自动回退到公共 PyPI")
    pip_install.add_argument("--index-url", default=None)
    pip_install.add_argument("--public-index-url", default="https://pypi.org/simple/")
    pip_install.add_argument("--no-fallback", action="store_true")
    pip_install.add_argument("packages", nargs=argparse.REMAINDER, help="包名或 requirements，建议放在 -- 之后")

    security = commands.add_parser("audit-dependencies", help="通过 OSV 扫描项目直接依赖")
    security.add_argument("--project", default=".")
    security.add_argument("--dependency-file", action="append", default=[], metavar="PATH", help="额外扫描的 requirements 文件，可重复使用")
    security.add_argument("--include-installed", action="store_true", help="额外扫描当前环境中已安装的传递依赖")
    security.add_argument("--workers", type=int, default=4, help="并行查询 OSV 的最大线程数，默认为 4")
    security.add_argument("--json", action="store_true")
    security.add_argument("--strict", action="store_true", help="发现漏洞或扫描错误时返回失败")
    return parser


def _configured_store(project: Path, value: str | None, config: dict) -> Path:
    configured = value if value is not None else config_value(config, "store", None)
    if not configured:
        return project / ".researchpack"
    candidate = Path(str(configured)).expanduser()
    return natural_path(candidate if candidate.is_absolute() else project / candidate)


def _configured_timeout(value, config: dict) -> float | None:
    raw = value if value is not None else config_value(config, "timeout_seconds", None)
    if raw in (None, "", 0, 0.0, "0"):
        return None
    timeout = float(raw)
    if timeout <= 0:
        raise ValueError("timeout_seconds 必须为正数，或设置为 0 关闭超时")
    return timeout


def _configured_dependency_scan_bytes(value: int | None, config: dict) -> int:
    raw = value if value is not None else config_value(config, "dependency_scan_max_mb", DEPENDENCY_SCAN_MAX_BYTES // (1024 * 1024))
    value = int(raw)
    if value <= 0:
        raise ValueError("dependency_scan_max_mb 必须为正整数")
    return value * 1024 * 1024


def _configured_source_inventory_max_files(value: int | None, config: dict) -> int:
    raw = value if value is not None else config_value(config, "source_inventory_max_files", SOURCE_INVENTORY_MAX_FILES)
    result = int(raw)
    if result <= 0:
        raise ValueError("source_inventory_max_files 必须为正整数")
    return result


def _configured_dependency_scan_max_files(value: int | None, config: dict) -> int:
    raw = value if value is not None else config_value(config, "dependency_scan_max_files", DEPENDENCY_SCAN_MAX_FILES)
    result = int(raw)
    if result <= 0:
        raise ValueError("dependency_scan_max_files 必须为正整数")
    return result


def _configured_redact_names(config: dict, cli_values: list[str]) -> tuple[str, ...]:
    configured = config_value(config, "redact_names", []) or []
    if isinstance(configured, str):
        configured = [configured]
    return tuple(str(item) for item in configured) + tuple(cli_values)


def _parse_env(values: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        if "=" not in value:
            raise ValueError(f"环境变量格式应为 KEY=VALUE，而不是 {value!r}")
        key, item = value.split("=", 1)
        if not key:
            raise ValueError("环境变量名不能为空")
        result[key] = item
    return result


def _run_dir(store: Path, value: str) -> Path:
    supplied = natural_path(value)
    if supplied.is_dir() and (supplied / "run.json").exists():
        return supplied
    candidate = store / "runs" / value
    if not (candidate / "run.json").exists():
        raise FileNotFoundError(f"找不到运行记录 {value}")
    return candidate


def _print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "diagnose-pypi":
            report = diagnose_pypi(args.project, args.index_url, args.public_index_url)
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_diagnostic(report))
            return 1 if args.strict and report.get("status") in {"stale", "mirror-unreachable"} else 0
        if args.command == "pip-install":
            packages = list(args.packages)
            if packages and packages[0] == "--":
                packages = packages[1:]
            result = pip_install_with_fallback(
                packages,
                index_url=args.index_url,
                public_index_url=args.public_index_url,
                allow_fallback=not args.no_fallback,
            )
            print(json.dumps({key: value for key, value in result.items() if key != "command"}, ensure_ascii=False, indent=2))
            return int(result["returncode"])
        if args.command == "audit-dependencies":
            project = natural_path(args.project)
            if not project.is_dir():
                raise FileNotFoundError(f"项目目录不存在 {project}")
            report = audit_dependencies(project, dependency_files=args.dependency_file, include_installed=args.include_installed, max_workers=args.workers)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1 if args.strict and report.get("status") != "pass" else 0
        project = natural_path(args.project)
        if not project.is_dir():
            raise FileNotFoundError(f"项目目录不存在 {project}")
        project_config = load_project_config(project)
        store = _configured_store(project, args.store, project_config)
        if args.command == "run":
            command = list(args.command_args)
            if command and command[0] == "--":
                command = command[1:]
            if not command:
                raise ValueError("请在命令前加 --，例如 researchpack run -- python train.py")
            result = RunRecorder(RunConfig(
                project_root=project,
                store_root=store,
                command=tuple(command),
                env_overrides=_parse_env(args.env),
                include_source=bool(config_value(project_config, "include_source", True)) and not args.no_source,
                include_data=bool(config_value(project_config, "include_data", False)) or bool(args.include_data),
                max_hash_bytes=max(1, int(args.max_hash_mb if args.max_hash_mb is not None else config_value(project_config, "max_hash_mb", 1024))) * 1024 * 1024,
                native_trace=bool(args.native_trace if args.native_trace is not None else config_value(project_config, "native_trace", False)),
                timeout_seconds=_configured_timeout(args.timeout, project_config),
                redact_patterns=_configured_redact_names(project_config, args.redact_name),
                dependency_scan_max_bytes=_configured_dependency_scan_bytes(args.dependency_scan_max_mb, project_config),
                dependency_scan_max_files=_configured_dependency_scan_max_files(args.dependency_scan_max_files, project_config),
                source_inventory_max_files=_configured_source_inventory_max_files(args.source_inventory_max_files, project_config),
            )).run()
            run_dir = Path(result["run_dir"])
            write_report(run_dir)
            print(f"run_id: {result['run_id']}")
            print(f"status: {result['status']}")
            print(f"run_dir: {run_dir}")
            print(f"report: {run_dir / 'report.html'}")
            return 0 if result["status"] == "succeeded" else int(result.get("returncode") or 1)
        if args.command == "snapshot":
            result = {
                "project": str(project),
                "source_inventory": source_inventory(
                    project,
                    max(1, int(args.max_hash_mb if args.max_hash_mb is not None else config_value(project_config, "max_hash_mb", 1024))) * 1024 * 1024,
                    _configured_source_inventory_max_files(args.source_inventory_max_files, project_config),
                ),
                "dependency_files": collect_dependency_files(
                    project,
                    _configured_redact_names(project_config, []),
                    max_total_bytes=_configured_dependency_scan_bytes(args.dependency_scan_max_mb, project_config),
                    max_files=_configured_dependency_scan_max_files(args.dependency_scan_max_files, project_config),
                ),
            }
            if args.out:
                write_json(natural_path(args.out), result)
                print(natural_path(args.out))
            else:
                _print_json(result)
            return 0
        if args.command == "list":
            runs_root = store / "runs"
            rows = []
            if runs_root.exists():
                for path in sorted(runs_root.iterdir(), reverse=True):
                    if path.is_dir():
                        run = read_json(path / "run.json", {}) or {}
                        if run:
                            rows.append({"run_id": run.get("run_id"), "status": run.get("status"), "started_at": run.get("started_at"), "command": run.get("command")})
            _print_json(rows)
            return 0
        if args.command == "export":
            result = export_run(
                project,
                _run_dir(store, args.run),
                natural_path(args.out),
                include_source=not args.no_source,
                include_data=args.include_data,
                as_zip=args.zip,
                sanitize=args.sanitize,
                redact_patterns=_configured_redact_names(project_config, args.redact_name),
            )
            print(result)
            return 0
        if args.command == "report":
            path = write_report(_run_dir(store, args.run))
            print(path)
            return 0
        if args.command == "validate":
            run_dir = _run_dir(store, args.run)
            manifest = read_json(run_dir / "run.json", None)
            errors = validate_run_manifest(manifest)
            result = {"run_id": run_dir.name, "valid": not errors, "errors": errors}
            _print_json(result)
            return 0 if not errors else 1
        if args.command == "dashboard":
            serve_dashboard(project, store, host=args.host, port=args.port, open_browser=args.open)
            return 0
        if args.command == "init":
            path = project / "researchpack.toml"
            if path.exists() and not args.force:
                raise FileExistsError(f"配置文件已存在 {path}，使用 --force 覆盖")
            path.write_text("""# Research Repro Pack project defaults\n[run]\nstore = \".researchpack\"\ninclude_source = true\ninclude_data = false\nnative_trace = false\nmax_hash_mb = 1024\n# Aggregate dependency-file sample memory limit.\ndependency_scan_max_mb = 64\n# Dependency manifest count limit for very large repositories.\ndependency_scan_max_files = 10000\n# Source inventory record limit for very large repositories.\nsource_inventory_max_files = 200000\n# Set to 0 to disable the timeout.\ntimeout_seconds = 0\n# Add project-specific names such as \"wandb_api_key\".\nredact_names = []\n""", encoding="utf-8")
            print(path)
            return 0
    except Exception as exc:
        print(f"researchpack: {exc}", file=sys.stderr)
        return 2
    return 2
