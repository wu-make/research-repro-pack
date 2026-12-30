from __future__ import annotations

import os
import json
import ntpath
import posixpath
import re
import shutil
import subprocess
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .inventory import BINARY_MANIFEST_NAMES, DATA_SUFFIXES, IGNORE_DIRS, PROJECT_MANIFEST_NAMES, PROJECT_MANIFEST_SUFFIXES, SOURCE_SUFFIXES
from .report import build_report
from .schema import validate_run_manifest
from .utils import is_link_or_reparse_point, is_sensitive_name, read_json, redact_command, redact_text, sha256_file, utc_now, write_json


EXPORT_IGNORE_DIRS = IGNORE_DIRS | {
    ".codex", ".codex_tmp", ".opencode", ".swarm", ".tmp", "tmp", "outputs", "actual-output",
    "results", "runs", "logs", "checkpoints", "weights", "models", "datasets", "data",
}
EXPORT_DATA_DIRS = {"data", "datasets", "models", "weights", "checkpoints"}
SOURCE_CODE_SUFFIXES = SOURCE_SUFFIXES - {".json", ".txt", ".ipynb"}
_SANITIZE_PATH_KEYS = {"path", "project_root", "store_root", "cwd", "root", "python_executable", "command_executable", "profile", "startup"}
# MATLAB Live Scripts use an `.mlx` container even though they are source-like
# project files. Keep them byte-for-byte intact during sanitized exports.
_TEXT_SUFFIXES = (SOURCE_SUFFIXES - {".mlx"}) | (PROJECT_MANIFEST_SUFFIXES - {".xcodeproj"}) | {".log", ".html", ".jsonl", ".sh", ".ps1"}
_TEXT_NAMES = (PROJECT_MANIFEST_NAMES - BINARY_MANIFEST_NAMES) | {"dockerfile", "makefile", "justfile", "license"}
_WINDOWS_PATH_RE = re.compile(
    r'''(?<![A-Za-z0-9/:])(?:[\\/]{2}\?[\\/](?:UNC[\\/][^\\/:*?"<>|\r\n]+(?:[\\/]+[^\\/:*?"<>|\r\n]+)+[\\/]*|[A-Za-z]:[\\/]+(?:[^\\/:*?"<>|\r\n]+(?:[\\/]+[^\\/:*?"<>|\r\n]+)*)?[\\/]*)|[A-Za-z]:[\\/]+(?:[^\\/:*?"<>|\r\n]+(?:[\\/]+[^\\/:*?"<>|\r\n]+)*)?[\\/]*|[\\/]{2}[^\\/:*?"<>|\r\n]+(?:[\\/]+[^\\/:*?"<>|\r\n]+)+[\\/]*)(?=$|[\s,;)\]}>'"])'''
)
_POSIX_PATH_RE = re.compile(r"(?<![<:!\w/])/(?:[^/\s\"'<>]+/)*[^/\s\"'<>]+")


def _should_copy_source(path: Path) -> bool:
    name = path.name.lower()
    suffix = path.suffix.lower()
    if path.name in {"Dockerfile", "Makefile", "Justfile", "LICENSE"} or name in PROJECT_MANIFEST_NAMES:
        return True
    if suffix in PROJECT_MANIFEST_SUFFIXES:
        return True
    if suffix in SOURCE_CODE_SUFFIXES:
        return True
    if suffix == ".ipynb":
        return path.stat().st_size <= 1 * 1024 * 1024
    if suffix == ".txt":
        return name.startswith("requirements") or name in {"readme.txt", "license.txt"}
    if suffix == ".json":
        return any(token in name for token in ("config", "setting", "param", "manifest", "package", "pyproject", "tsconfig"))
    return False


def _should_copy_data(path: Path) -> bool:
    return path.suffix.lower() in DATA_SUFFIXES


def _copy_project_files(
    project_root: Path,
    destination: Path,
    include_data: bool,
    max_hash_bytes: int,
    max_total_bytes: int = 200 * 1024 * 1024,
    excluded_path: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    copied: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    total_bytes = 0
    destination.mkdir(parents=True, exist_ok=True)
    ignored_dirs = EXPORT_IGNORE_DIRS - EXPORT_DATA_DIRS if include_data else EXPORT_IGNORE_DIRS
    excluded = excluded_path.resolve() if excluded_path is not None else None

    def contains_excluded(path: Path) -> bool:
        if excluded is None:
            return False
        try:
            return excluded == path.resolve() or excluded.is_relative_to(path.resolve())
        except (OSError, ValueError):
            return False

    for directory, dirs, names in os.walk(project_root, followlinks=False):
        current = Path(directory)
        dirs[:] = [
            item
            for item in dirs
            if item not in ignored_dirs
            and not is_link_or_reparse_point(current / item)
            and not contains_excluded(current / item)
        ]
        for name in names:
            source = Path(directory) / name
            candidate = _should_copy_source(source) or (include_data and _should_copy_data(source))
            if is_link_or_reparse_point(source):
                if candidate:
                    skipped.append({"path": source.relative_to(project_root).as_posix(), "reason": "symlink"})
                continue
            if not candidate:
                continue
            try:
                relative = source.relative_to(project_root)
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                file_size = source.stat().st_size
                if file_size > 25 * 1024 * 1024 and not include_data:
                    skipped.append({"path": relative.as_posix(), "size": file_size, "reason": "source_file_too_large_without_include_data"})
                    continue
                if total_bytes + file_size > max_total_bytes:
                    skipped.append({"path": relative.as_posix(), "size": file_size, "reason": "export_size_cap"})
                    continue
                shutil.copy2(source, target)
                digest, mode, size = sha256_file(target, max_hash_bytes)
                total_bytes += file_size
                copied.append({"path": relative.as_posix(), "size": size, "sha256": digest, "hash_mode": mode})
            except OSError as exc:
                skipped.append({"path": source.relative_to(project_root).as_posix(), "reason": "copy_error", "error": str(exc)[:500]})
                continue
    return {
        "files": sorted(copied, key=lambda item: item["path"].lower()),
        "skipped": sorted(skipped, key=lambda item: item["path"].lower()),
    }


def _quote_posix(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _quote_powershell(value: str) -> str:
    # PowerShell also treats typographic single quotes as string delimiters.
    return "'" + re.sub("['\u2018-\u201b]", lambda match: match[0] * 2, value) + "'"


def _reproduce_scripts(output: Path, command: list[str]) -> None:
    if not command or not command[0]:
        raise ValueError("Cannot create a reproduction script without a command")
    shell = output / "reproduce.sh"
    bash_lines = ["#!/usr/bin/env bash", "set -euo pipefail", 'cd "$(dirname "$0")/source"']
    command_text = " ".join(_quote_posix(item) for item in command)
    if command[0] in {"python", "python3"}:
        alternate = "python3" if command[0] == "python" else "python"
        bash_lines.extend([
            f"if ! command -v {command[0]} >/dev/null 2>&1; then",
            "  exec " + " ".join(_quote_posix(item) for item in [alternate, *command[1:]]),
            "fi",
        ])
    bash_lines.append(command_text)
    shell.write_text("\n".join(bash_lines) + "\n", encoding="utf-8", newline="\n")
    try:
        shell.chmod(shell.stat().st_mode | 0o111)
    except OSError:
        pass

    windows = ["python" if command[0] == "python3" else command[0], *command[1:]]
    ps = [
        "$ErrorActionPreference = 'Stop'",
        "Push-Location -LiteralPath (Join-Path $PSScriptRoot 'source')",
        "try {",
    ]
    # Windows PowerShell 5.1 loses empty arguments and embedded double quotes
    # when it constructs a native command line. Use CRT quoting in those cases.
    legacy_args = any(not arg or '"' in arg or arg.endswith("\\") for arg in windows[1:])
    if legacy_args:
        ps.extend([
            "    if ($env:OS -eq 'Windows_NT') {",
            "        $start = New-Object System.Diagnostics.ProcessStartInfo",
            "        $start.UseShellExecute = $false",
            "        $start.WorkingDirectory = (Get-Location).ProviderPath",
            "        $start.FileName = (Get-Command -CommandType Application -Name " + _quote_powershell(windows[0]) + " | Select-Object -First 1).Source",
            "        $start.Arguments = " + _quote_powershell(subprocess.list2cmdline(windows[1:])),
            "        $child = [System.Diagnostics.Process]::Start($start)",
            "        $child.WaitForExit()",
            "        exit $child.ExitCode",
            "    }",
        ])
    ps.extend([
        "    & " + " ".join(_quote_powershell(item) for item in windows),
        "    exit $LASTEXITCODE",
        "} finally {",
        "    Pop-Location",
        "}",
    ])
    (output / "reproduce.ps1").write_text("\n".join(ps) + "\n", encoding="utf-8-sig", newline="\n")
    # list2cmdline quotes for the C runtime, not the CMD parser. Never inject
    # metacharacters, multiline or code-page-dependent arguments into a batch file.
    batch = ["@echo off", "setlocal DisableDelayedExpansion"]
    if any(not item.isascii() or re.search(r'["%&|<>^!\r\n()]', item) for item in windows) or len(subprocess.list2cmdline(windows)) > 8000:
        batch += ['powershell.exe -NoProfile -File "%~dp0reproduce.ps1"', "exit /b %errorlevel%"]
    else:
        batch += [
            'pushd "%~dp0source" || exit /b 1',
            subprocess.list2cmdline(windows),
            'set "code=%errorlevel%"',
            "popd",
            "exit /b %code%",
        ]
    (output / "reproduce.cmd").write_text("\n".join(batch) + "\n", encoding="ascii", newline="\r\n")


def _windows_absolute(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", value) or value.startswith(("\\\\", "//")))


def _normalize_windows_extended(value: str) -> str:
    text = str(value)
    if text.startswith(("\\\\?\\UNC\\", "//?/UNC/")):
        return "\\\\" + text[8:].replace("/", "\\")
    if text.startswith(("\\\\?\\", "//?/")):
        return text[4:]
    return text


def _relative_to_project(value: str, project_root: Path) -> str | None:
    """Return a project-relative path for POSIX or Windows text paths."""
    text = _normalize_windows_extended(value)
    if _windows_absolute(text):
        candidate = PureWindowsPath(ntpath.normpath(text))
        root_text = _normalize_windows_extended(str(project_root))
        if not _windows_absolute(root_text):
            return None
        try:
            return candidate.relative_to(PureWindowsPath(root_text)).as_posix()
        except ValueError:
            return None
    if text.startswith("/"):
        candidate = PurePosixPath(posixpath.normpath(text))
        root_text = str(project_root).replace("\\", "/")
        if not root_text.startswith("/"):
            return None
        try:
            return candidate.relative_to(PurePosixPath(root_text)).as_posix()
        except ValueError:
            return None
    try:
        candidate = Path(text)
        if not candidate.is_absolute():
            return None
        return candidate.resolve().relative_to(project_root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _portable_command(command: list[str], project_root: Path) -> list[str]:
    """Replace absolute paths inside the project with paths relative to source/."""
    result: list[str] = []
    windows_paths = _windows_absolute(str(project_root))
    for index, value in enumerate(command):
        value = str(value)
        if index == 0:
            executable_name = PureWindowsPath(value).name if _windows_absolute(value) else PurePosixPath(value).name
            portable_executable = {
                "python": "python", "python.exe": "python", "python3": "python3", "python3.exe": "python3",
                "r": "R", "r.exe": "R", "rscript": "Rscript", "rscript.exe": "Rscript",
                "matlab": "matlab", "matlab.exe": "matlab", "bash": "bash", "bash.exe": "bash",
                "pwsh": "pwsh", "pwsh.exe": "pwsh", "powershell": "powershell", "powershell.exe": "powershell",
                "node": "node", "node.exe": "node", "julia": "julia", "julia.exe": "julia",
                "java": "java", "java.exe": "java", "ruby": "ruby", "ruby.exe": "ruby",
                "env": "env", "env.exe": "env",
            }.get(executable_name.lower())
            if re.fullmatch(r"python3\.\d+(?:\.exe)?", executable_name.lower()):
                portable_executable = "python3"
            if portable_executable is not None:
                result.append(portable_executable)
                continue
        prefix = ""
        if index and value.startswith("-") and "=" in value:
            key, value = value.split("=", 1)
            prefix = key + "="
        relative = _relative_to_project(value, project_root)
        if relative is not None:
            value = "./" + relative if not index and "/" not in relative else relative
        elif windows_paths and value.startswith((".\\", "..\\")):
            value = value.replace("\\", "/")
        result.append(prefix + value)
    return result


def _sanitize_path_value(value: str, project_root: Path) -> str:
    if _windows_absolute(value):
        relative = _relative_to_project(value, project_root)
        return "<project-root>/" + relative if relative is not None else "<external-path>"
    if value.startswith("/"):
        relative = _relative_to_project(value, project_root)
        return "<project-root>/" + relative if relative is not None else "<external-path>"
    try:
        candidate = Path(value)
        if not candidate.is_absolute():
            return value
        relative = _relative_to_project(value, project_root)
        return "<project-root>/" + relative if relative is not None else "<external-path>"
    except (OSError, ValueError):
        return value


def _sanitize_value(
    value: Any,
    project_root: Path,
    parent_key: str = "",
    redact_patterns: tuple[str, ...] = (),
    run_dir: Path | None = None,
    store_root: Path | None = None,
) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _sanitize_value(
                item,
                project_root,
                str(key).lower(),
                redact_patterns,
                run_dir,
                store_root,
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        if parent_key in {"command", "argv", "args"} and all(isinstance(item, (str, bytes)) for item in value):
            value = redact_command([str(item) for item in value], redact_patterns)
        return [
            _sanitize_value(item, project_root, parent_key, redact_patterns, run_dir, store_root)
            for item in value
        ]
    if isinstance(value, str):
        if is_sensitive_name(parent_key, redact_patterns):
            return "<redacted>"
        if run_dir is not None and store_root is not None:
            text = _sanitize_text(value, project_root, run_dir, store_root, redact_patterns)
        else:
            text = redact_text(value, (), redact_patterns)
        if parent_key in _SANITIZE_PATH_KEYS or parent_key.endswith("_path"):
            return _sanitize_path_value(text, project_root)
        return text
    return value


def _sanitize_text(text: str, project_root: Path, run_dir: Path, store_root: Path, redact_patterns: tuple[str, ...]) -> str:
    result = redact_text(text, (), redact_patterns)
    for original, replacement in (
        (str(project_root), "<project-root>"),
        (str(run_dir), "<run-dir>"),
        (str(store_root), "<store-root>"),
    ):
        result = result.replace(original, replacement)
    result = _WINDOWS_PATH_RE.sub("<external-path>", result)
    result = _POSIX_PATH_RE.sub("<external-path>", result)
    return result


def _read_text_for_sanitization(path: Path) -> str | None:
    """Read UTF-8 text while refusing to rewrite likely binary containers."""
    with path.open("rb") as stream:
        head = stream.read(64 * 1024)
        if b"\x00" in head:
            return None
        payload = head + stream.read()
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _sanitize_export(
    output: Path,
    project_root: Path,
    run_dir: Path,
    redact_patterns: tuple[str, ...],
    max_hash_bytes: int = 1_073_741_824,
) -> dict[str, object]:
    """Sanitize text metadata and audit files that cannot safely be rewritten.

    Binary payloads such as model checkpoints are deliberately left byte-for-byte
    unchanged. Their relative path, size and bounded SHA-256 evidence are recorded
    so a reviewer can make an explicit sharing decision without risking corruption.
    """
    store_root = run_dir.parent.parent
    sanitized_files: list[dict[str, str]] = []
    skipped_files: list[dict[str, object]] = []
    for path in output.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(output).as_posix()
        try:
            if path.suffix.lower() == ".json":
                value = json.loads(path.read_text(encoding="utf-8"))
                write_json(
                    path,
                    _sanitize_value(
                        value,
                        project_root,
                        redact_patterns=redact_patterns,
                        run_dir=run_dir,
                        store_root=store_root,
                    ),
                )
                sanitized_files.append({"path": relative, "kind": "json", "action": "rewritten"})
            elif path.suffix.lower() == ".jsonl":
                lines = []
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    try:
                        value = json.loads(line)
                    except json.JSONDecodeError:
                        lines.append(_sanitize_text(line, project_root, run_dir, store_root, redact_patterns))
                    else:
                        lines.append(
                            json.dumps(
                                _sanitize_value(
                                    value,
                                    project_root,
                                    redact_patterns=redact_patterns,
                                    run_dir=run_dir,
                                    store_root=store_root,
                                ),
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                        )
                path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
                sanitized_files.append({"path": relative, "kind": "jsonl", "action": "rewritten"})
            elif path.suffix.lower() in _TEXT_SUFFIXES or path.name.lower() in _TEXT_NAMES:
                text = _read_text_for_sanitization(path)
                if text is None:
                    digest, hash_mode, size = sha256_file(path, max_hash_bytes)
                    skipped_files.append(
                        {
                            "path": relative,
                            "kind": "binary_or_non_text",
                            "action": "unchanged",
                            "reason": "binary_content_not_rewritten",
                            "size": size,
                            "sha256": digest,
                            "hash_mode": hash_mode,
                        }
                    )
                    continue
                path.write_text(_sanitize_text(text, project_root, run_dir, store_root, redact_patterns), encoding="utf-8")
                sanitized_files.append({"path": relative, "kind": "text", "action": "rewritten"})
            else:
                digest, hash_mode, size = sha256_file(path, max_hash_bytes)
                skipped_files.append(
                    {
                        "path": relative,
                        "kind": "binary_or_non_text",
                        "action": "unchanged",
                        "reason": "binary_content_not_rewritten",
                        "size": size,
                        "sha256": digest,
                        "hash_mode": hash_mode,
                    }
                )
        except (OSError, UnicodeError, json.JSONDecodeError):
            skipped_files.append(
                {
                    "path": relative,
                    "kind": "text_or_structured",
                    "action": "unchanged",
                    "reason": "read_or_parse_error",
                }
            )
    return {
        "schema_version": "1",
        "generated_at": utc_now(),
        "sanitized_files": sorted(sanitized_files, key=lambda item: item["path"].lower()),
        "skipped_files": sorted(skipped_files, key=lambda item: str(item["path"]).lower()),
        "warnings": [
            "Binary and non-text files are intentionally not rewritten. Review skipped_files before sharing the package."
        ],
    }


def export_run(
    project_root: Path,
    run_dir: Path,
    output: Path,
    include_source: bool = True,
    include_data: bool = False,
    as_zip: bool = False,
    sanitize: bool = False,
    redact_patterns: tuple[str, ...] = (),
) -> Path:
    project_root = project_root.resolve()
    if is_link_or_reparse_point(run_dir) or not run_dir.is_dir():
        raise ValueError("run directory must be a real directory")
    run_dir = run_dir.resolve()
    if output.is_symlink() or (output.exists() and is_link_or_reparse_point(output)):
        raise ValueError("export output must not be a symbolic link or reparse point")
    output = output.resolve()
    if output == project_root or project_root.is_relative_to(output):
        raise ValueError("export output must be outside the project directory and cannot replace the project")
    output_inside_project = output.is_relative_to(project_root)
    if output.exists():
        if output.is_file():
            output.unlink()
        else:
            shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)
    def safe_run_file(name: str) -> Path | None:
        candidate = run_dir / name
        if not candidate.is_file() or is_link_or_reparse_point(candidate):
            return None
        return candidate

    run_file = safe_run_file("run.json")
    run = read_json(run_file, {}) if run_file is not None else {}
    run = run if isinstance(run, dict) else {}
    schema_errors = validate_run_manifest(run)
    config_file = safe_run_file("run_config.json")
    config = read_json(config_file, {}) if config_file is not None else {}
    config = config if isinstance(config, dict) else {}
    names = ("run.json", "run_config.json", "environment.json", "language_hooks.json", "researchpack_profile.R", "startup.m", "researchpack_log_file.m", "fopen.m", "source_inventory.json", "data_usage.json", "artifacts.json", "parameters.json", "metrics.json", "runtime_events.jsonl", "stdout.log", "stderr.log")
    for name in names:
        source = safe_run_file(name)
        if source is not None:
            shutil.copy2(source, output / name)
    (output / "report.html").write_text(build_report(run_dir), encoding="utf-8")
    copied_result = _copy_project_files(
        project_root,
        output / "source",
        include_data,
        int(config.get("max_hash_bytes", 1_073_741_824)),
        excluded_path=output if output_inside_project else None,
    ) if include_source else {"files": [], "skipped": []}
    write_json(output / "source_manifest.json", {"copied_at": utc_now(), "include_source": include_source, "include_data": include_data, "max_default_source_bytes": 200 * 1024 * 1024, "files": copied_result["files"], "skipped_files": copied_result["skipped"]})
    portable_command = _portable_command(list(run.get("command", [])), project_root)
    _reproduce_scripts(output, portable_command)
    environment = read_json(output / "environment.json", {}) or {}
    readme = f"""# Reproduction package

This package was generated by Research Repro Pack.

## Run

- Status: `{run.get('status')}`
- Command: `{' '.join(portable_command)}`
- Original project: `{run.get('project_root')}`
- Git commit: `{environment.get('git', {}).get('commit')}`
- Run schema valid: `{not schema_errors}`
- Schema errors: `{'; '.join(schema_errors) if schema_errors else 'none'}`

## Files

- `report.html` contains the human-readable audit report.
- `data_usage.json` lists files observed during execution.
- `environment.json` records the interpreter, packages, Git state and hardware snapshot.
- `language_hooks.json` records R or MATLAB hook files when those runtimes were detected.
- `source/` contains a source/configuration snapshot. Large data and model files are omitted unless explicitly requested.
- `reproduce.ps1`, `reproduce.sh` and `reproduce.cmd` contain the captured command for PowerShell, POSIX shells and Windows Command Prompt.
{ '- `sanitization_manifest.json` records rewritten text files and binary files left byte-for-byte unchanged, including size and hash evidence.' if sanitize else '' }

The data file hashes are evidence of what was used. Restore matching data files before running the reproduction script. Review `report.html` and the warnings before treating the result as reproducible.
"""
    if sanitize:
        readme = readme.replace("This package was generated by Research Repro Pack.", "This package was generated by Research Repro Pack with metadata sanitization enabled.")
    (output / "README.md").write_text(readme, encoding="utf-8")
    if sanitize:
        sanitization = _sanitize_export(
            output,
            project_root,
            run_dir,
            redact_patterns,
            int(config.get("max_hash_bytes", 1_073_741_824)),
        )
        write_json(output / "sanitization_manifest.json", sanitization)
    if as_zip:
        archive = output.with_suffix(".zip")
        if archive.exists():
            archive.unlink()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in output.rglob("*"):
                if path.is_file():
                    zf.write(path, path.relative_to(output).as_posix())
        return archive
    return output
