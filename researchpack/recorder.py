from __future__ import annotations

import os
import signal
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .environment import collect_dependency_files, collect_environment
from .inventory import build_data_usage, source_inventory
from .language_hooks import prepare_language_hooks
from .models import RunConfig
from .schema import CURRENT_RUN_SCHEMA_VERSION, validate_run_manifest
from .utils import append_jsonl, is_link_or_reparse_point, load_jsonl, natural_path, parse_command_parameters, redact_command, redact_environment, redact_event, redact_text, relative_or_absolute, sensitive_values, sha256_file, utc_now, write_json


class RunRecorder:
    def __init__(self, config: RunConfig):
        self.config = config
        self.project_root = natural_path(config.project_root)
        self.store_root = natural_path(config.store_root)
        self.store_root.mkdir(parents=True, exist_ok=True)
        self.run_id = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:8]}"
        self.run_dir = self.store_root / "runs" / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=False)
        self.started_at = utc_now()
        self.started_ns = time.time_ns()
        self.language_hooks: dict[str, Any] = {"language": "unknown", "enabled": False, "files": [], "warnings": []}

    @property
    def redact_patterns(self) -> tuple[str, ...]:
        return tuple(self.config.redact_patterns)

    def _child_environment(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update({str(key): str(value) for key, value in self.config.env_overrides.items()})
        hook_dir = Path(__file__).resolve().parent / "runtime_hook"
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(hook_dir) + (os.pathsep + existing if existing else "")
        env["RESEARCHPACK_ENABLE_HOOK"] = "1"
        env["RESEARCHPACK_RUN_DIR"] = str(self.run_dir)
        env["RESEARCHPACK_PROJECT_ROOT"] = str(self.project_root)
        env["RESEARCHPACK_REDACT_PATTERNS"] = ",".join(self.redact_patterns)
        language = self.language_hooks.get("language")
        if language:
            env["RESEARCHPACK_LANGUAGE"] = str(language)
        if language == "r" and self.language_hooks.get("profile"):
            original_profile = env.get("R_PROFILE_USER")
            if original_profile and original_profile != str(self.language_hooks["profile"]):
                env["RESEARCHPACK_ORIGINAL_R_PROFILE_USER"] = original_profile
            env["R_PROFILE_USER"] = str(self.language_hooks["profile"])
        elif language == "matlab":
            hook_path = str(self.run_dir)
            executable = Path(self.config.command[0]).name.lower() if self.config.command else ""
            if executable in {"octave", "octave-cli", "octave.exe", "octave-cli.exe"}:
                existing_octave_path = env.get("OCTAVE_PATH", "")
                env["OCTAVE_PATH"] = hook_path + (os.pathsep + existing_octave_path if existing_octave_path else "")
        return env

    def _write_streaming(self, stream, target: Path, console_stream, redact_values: tuple[str, ...] = ()) -> str:
        chunks: list[str] = []
        with target.open("w", encoding="utf-8", errors="replace") as output:
            for line in iter(stream.readline, ""):
                safe_line = redact_text(line, redact_values, self.redact_patterns)
                output.write(safe_line)
                output.flush()
                chunks.append(safe_line)
                try:
                    console_stream.write(safe_line)
                    console_stream.flush()
                except (OSError, UnicodeError):
                    pass
        return "".join(chunks)

    def _recent_files(self) -> list[Path]:
        files: list[Path] = []
        ignored = {".git", ".researchpack", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache"}
        for directory, dirs, names in os.walk(self.project_root, followlinks=False):
            current = Path(directory)
            dirs[:] = [
                item
                for item in dirs
                if item not in ignored and not is_link_or_reparse_point(current / item)
            ]
            for name in names:
                path = current / name
                if is_link_or_reparse_point(path):
                    continue
                try:
                    if path.stat().st_mtime_ns >= self.started_ns - 2_000_000_000:
                        files.append(path)
                except OSError:
                    continue
        return files

    def _artifact_records(self, data_usage: list[dict[str, Any]]) -> list[dict[str, Any]]:
        candidates: dict[str, Path] = {}
        for item in data_usage:
            if item.get("writes") and item.get("exists_after_run"):
                path = Path(str(item.get("path")))
                if not path.is_absolute():
                    path = self.project_root / path
                candidates[str(path.resolve())] = path.resolve()
        for path in self._recent_files():
            candidates[str(path.resolve())] = path.resolve()
        records: list[dict[str, Any]] = []
        for path in candidates.values():
            if path == self.run_dir or self.run_dir in path.parents or not path.is_file():
                continue
            digest, hash_mode, size = sha256_file(path, self.config.max_hash_bytes)
            records.append({
                "path": relative_or_absolute(path, self.project_root),
                "size": size,
                "sha256": digest,
                "hash_mode": hash_mode,
                "suffix": path.suffix.lower(),
            })
        return sorted({item["path"]: item for item in records}.values(), key=lambda item: item["path"].lower())

    def run(self) -> dict[str, Any]:
        if not self.config.command:
            raise ValueError("A command is required after --")
        command = list(self.config.command)
        self.language_hooks = prepare_language_hooks(self.run_dir, command)
        env = self._child_environment()
        safe_command = redact_command(command, self.redact_patterns)
        known_secret_values = sensitive_values(command, env, self.redact_patterns)
        write_json(self.run_dir / "run_config.json", {
            "project_root": str(self.project_root),
            "store_root": str(self.store_root),
            "command": safe_command,
            "env_overrides": redact_environment(dict(self.config.env_overrides), self.redact_patterns),
            "include_source": self.config.include_source,
            "include_data": self.config.include_data,
            "max_hash_bytes": self.config.max_hash_bytes,
            "native_trace": self.config.native_trace,
            "timeout_seconds": self.config.timeout_seconds,
            "redact_patterns": list(self.redact_patterns),
            "dependency_scan_max_bytes": self.config.dependency_scan_max_bytes,
            "dependency_scan_max_files": self.config.dependency_scan_max_files,
            "source_inventory_max_files": self.config.source_inventory_max_files,
            "language_hooks": self.language_hooks,
        })
        environment = collect_environment(self.project_root, safe_command, env, self.redact_patterns, known_secret_values)
        environment["dependency_files"] = collect_dependency_files(
            self.project_root,
            self.redact_patterns,
            known_secret_values,
            max_total_bytes=self.config.dependency_scan_max_bytes,
            max_files=self.config.dependency_scan_max_files,
        )
        environment["researchpack"] = {
            "language": self.language_hooks.get("language"),
            "language_hooks_enabled": bool(self.language_hooks.get("enabled")),
            "native_trace_requested": self.config.native_trace,
            "native_trace_available": bool(os.name != "nt" and shutil.which("strace")),
            "timeout_seconds": self.config.timeout_seconds,
            "dependency_scan_max_bytes": self.config.dependency_scan_max_bytes,
            "dependency_scan_max_files": self.config.dependency_scan_max_files,
            "source_inventory_max_files": self.config.source_inventory_max_files,
        }
        write_json(self.run_dir / "environment.json", environment)
        if self.config.include_source:
            write_json(
                self.run_dir / "source_inventory.json",
                source_inventory(self.project_root, self.config.max_hash_bytes, self.config.source_inventory_max_files),
            )
        append_jsonl(self.run_dir / "runtime_events.jsonl", {"event": "recorder_start", "time": self.started_at, "command": safe_command})
        stdout_path = self.run_dir / "stdout.log"
        stderr_path = self.run_dir / "stderr.log"
        started = time.perf_counter()
        timed_out = False
        termination = {
            "requested": bool(self.config.timeout_seconds and self.config.timeout_seconds > 0),
            "attempted": False,
            "succeeded": False,
            "method": None,
            "root_pid": None,
            "signals": [],
            "error": None,
        }
        try:
            command_to_run = self._native_trace_command(self._matlab_command(command))
            popen_kwargs: dict[str, Any] = {}
            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                popen_kwargs["start_new_session"] = True
            process = subprocess.Popen(
                command_to_run,
                cwd=str(self.project_root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **popen_kwargs,
            )
            termination["root_pid"] = process.pid
            append_jsonl(self.run_dir / "runtime_events.jsonl", {
                "event": "process_start",
                "time": utc_now(),
                "pid": process.pid,
                "command": safe_command,
                "language": self.language_hooks.get("language"),
                "api": "researchpack",
            })
            import threading

            stdout_text = ""
            stderr_text = ""

            def collect(stream, path, console, holder, key):
                holder[key] = self._write_streaming(stream, path, console, known_secret_values)

            holders: dict[str, str] = {}
            threads = [
                threading.Thread(target=collect, args=(process.stdout, stdout_path, sys.stdout, holders, "stdout"), daemon=True),
                threading.Thread(target=collect, args=(process.stderr, stderr_path, sys.stderr, holders, "stderr"), daemon=True),
            ]
            for thread in threads:
                thread.start()
            try:
                process.wait(timeout=self.config.timeout_seconds if self.config.timeout_seconds and self.config.timeout_seconds > 0 else None)
            except subprocess.TimeoutExpired:
                timed_out = True
                termination = self._terminate_process_tree(process)
            for thread in threads:
                thread.join(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            stdout_text, stderr_text = holders.get("stdout", ""), holders.get("stderr", "")
            returncode = process.returncode
        except OSError as exc:
            stdout_text, stderr_text = "", str(exc)
            stdout_path.write_text("", encoding="utf-8")
            stderr_path.write_text(stderr_text, encoding="utf-8")
            returncode = None
        duration = time.perf_counter() - started
        if timed_out:
            append_jsonl(self.run_dir / "runtime_events.jsonl", {"event": "process_timeout", "time": utc_now(), "timeout_seconds": self.config.timeout_seconds, "termination": termination})
        events = [redact_event(event, self.redact_patterns) for event in load_jsonl(self.run_dir / "runtime_events.jsonl") if not self._event_is_internal(event)]
        events.extend(redact_event(event, self.redact_patterns) for event in self._native_trace_events() if not self._event_is_internal(event))
        data_usage = build_data_usage(events, self.project_root, self.config.max_hash_bytes)
        artifacts = self._artifact_records(data_usage)
        parameters = parse_command_parameters(command, self.redact_patterns) + [event for event in events if event.get("event") in {"argparse", "explicit_param", "process_start"}]
        metrics = [event for event in events if event.get("event") == "metric"]
        write_json(self.run_dir / "data_usage.json", data_usage)
        write_json(self.run_dir / "artifacts.json", artifacts)
        write_json(self.run_dir / "parameters.json", parameters)
        write_json(self.run_dir / "metrics.json", metrics)
        status = "succeeded" if returncode == 0 and not timed_out else "failed"
        result = {
            "schema_version": CURRENT_RUN_SCHEMA_VERSION,
            "run_id": self.run_id,
            "status": status,
            "started_at": self.started_at,
            "finished_at": utc_now(),
            "duration_seconds": round(duration, 3),
            "returncode": returncode,
            "timed_out": timed_out,
            "termination": termination,
            "project_root": str(self.project_root),
            "command": safe_command,
            "run_dir": str(self.run_dir),
            "stdout": "stdout.log",
            "stderr": "stderr.log",
            "event_count": len(events),
            "file_access_count": sum(1 for event in events if event.get("event") == "file_access"),
            "data_candidate_count": sum(1 for item in data_usage if item.get("reads") and item.get("role_hint") not in {"source_code", "documentation"}),
            "artifact_count": len(artifacts),
            "parameter_event_count": len(parameters),
            "metric_count": len(metrics),
            "language": self.language_hooks.get("language"),
            "language_hooks_enabled": bool(self.language_hooks.get("enabled")),
            "native_trace_requested": self.config.native_trace,
            "native_trace_available": bool(os.name != "nt" and shutil.which("strace")),
            "warnings": self._warnings(returncode, events, environment, data_usage, timed_out, termination),
        }
        validation_errors = validate_run_manifest(result)
        if validation_errors:
            raise RuntimeError("invalid run manifest: " + "; ".join(validation_errors))
        write_json(self.run_dir / "run.json", result)
        return result

    def _terminate_process_tree(self, process: subprocess.Popen) -> dict[str, Any]:
        """Terminate the process group created for the experiment and report the result."""
        result: dict[str, Any] = {
            "requested": True,
            "attempted": True,
            "succeeded": False,
            "method": "windows_taskkill" if os.name == "nt" else "posix_process_group",
            "root_pid": process.pid,
            "signals": [],
            "error": None,
        }
        if process.poll() is not None:
            result["method"] = "already_exited"
            result["succeeded"] = True
            return result
        if os.name == "nt":
            try:
                completed = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False, timeout=10)
                result["signals"] = ["taskkill"]
                if completed.returncode != 0:
                    result["error"] = (completed.stderr or b"").decode("utf-8", "replace")[-500:] if isinstance(completed.stderr, bytes) else str(completed.stderr or "")[-500:]
            except (OSError, subprocess.TimeoutExpired) as exc:
                result["error"] = str(exc)
        else:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                result["signals"].append("SIGTERM")
                process.wait(timeout=3)
            except (ProcessLookupError, subprocess.TimeoutExpired, OSError):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                    result["signals"].append("SIGKILL")
                except (ProcessLookupError, OSError):
                    result["error"] = "unable to signal process group"
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                result["method"] = "root_process_kill_fallback"
                result["signals"].append("process.kill")
            except OSError as exc:
                result["error"] = str(exc)
        result["succeeded"] = process.poll() is not None
        if not result["succeeded"] and not result["error"]:
            result["error"] = "process remained alive after termination attempts"
        return result

    def _event_is_internal(self, event: dict[str, Any]) -> bool:
        raw_path = event.get("path")
        if not raw_path:
            return False
        try:
            return Path(str(raw_path)).resolve().is_relative_to(self.run_dir.resolve())
        except (OSError, ValueError):
            return False

    def _native_trace_command(self, command: list[str]) -> list[str]:
        if not self.config.native_trace or os.name == "nt" or shutil.which("strace") is None:
            return command
        return ["strace", "-f", "-e", "trace=file", "-o", str(self.run_dir / "native_trace.log"), "--", *command]

    def _matlab_command(self, command: list[str]) -> list[str]:
        """Prepare MATLAB batch invocations without shadowing startup internals."""
        if self.language_hooks.get("language") != "matlab" or not command:
            return command
        executable = Path(command[0]).name.lower()
        if not executable.startswith("matlab"):
            return command
        try:
            batch_index = command.index("-batch")
            expression = command[batch_index + 1]
        except (ValueError, IndexError):
            return command

        def matlab_string(path: Path) -> str:
            return str(path).replace("\\", "/").replace("'", "''")

        project = matlab_string(self.project_root)
        run_dir = matlab_string(self.run_dir)
        startup = matlab_string(self.run_dir / "startup.m")
        prefix = f"cd('{project}'); run('{startup}'); addpath('{run_dir}'); "
        prepared = list(command)
        prepared[batch_index + 1] = prefix + expression
        return prepared

    def _native_trace_events(self) -> list[dict[str, Any]]:
        path = self.run_dir / "native_trace.log"
        if not path.exists():
            return []
        import re

        events: list[dict[str, Any]] = []
        pattern = re.compile(r"(?:open|openat|creat)\([^,]*,\s*\"([^\"]+)\",\s*([^)]*)\)")
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                match = pattern.search(line)
                if not match:
                    continue
                raw_path, flags = match.groups()
                file_path = Path(raw_path)
                if not file_path.is_absolute():
                    file_path = self.project_root / file_path
                events.append({
                    "event": "file_access",
                    "path": str(file_path.resolve()),
                    "mode": flags,
                    "api": "strace",
                    "reads": "O_WRONLY" not in flags and "O_RDWR" not in flags,
                    "writes": any(token in flags for token in ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC")),
                })
        except OSError:
            return []
        return events

    def _warnings(self, returncode: int | None, events: list[dict[str, Any]], environment: dict[str, Any], data_usage: list[dict[str, Any]], timed_out: bool = False, termination: dict[str, Any] | None = None) -> list[str]:
        warnings: list[str] = []
        if returncode != 0:
            warnings.append("The command returned a non-zero exit code.")
        if timed_out:
            warnings.append(f"The command exceeded the timeout of {self.config.timeout_seconds} seconds and its process tree was terminated.")
            if termination and not termination.get("succeeded"):
                warnings.append("The process termination attempt did not confirm that the root process exited.")
        if not any(event.get("event") == "file_access" for event in events):
            warnings.append("No file access was observed. The process may be non-Python, use a native loader, or finish before the hook loaded.")
        if environment.get("git", {}).get("dirty"):
            warnings.append("The project working tree was dirty when the run started.")
        if any(item.get("is_secret_named") for item in data_usage):
            warnings.append("A file with a secret-like name was observed. Values were not copied automatically.")
        if any(not item.get("inside_project") for item in data_usage if item.get("reads")):
            warnings.append("Some inputs were outside the project root. Their absolute paths are recorded, but they are not copied by default.")
        warnings.extend(self.language_hooks.get("warnings", []))
        if self.config.native_trace and not (os.name != "nt" and shutil.which("strace")):
            warnings.append("Native tracing was requested, but strace is unavailable on this platform. Language hooks and command evidence were retained.")
        return warnings
