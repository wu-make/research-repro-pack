from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .environment import collect_dependency_files, collect_environment
from .inventory import build_data_usage, source_inventory
from .models import RunConfig
from .utils import append_jsonl, load_jsonl, natural_path, relative_or_absolute, sha256_file, utc_now, write_json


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

    def _child_environment(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update({str(key): str(value) for key, value in self.config.env_overrides.items()})
        hook_dir = Path(__file__).resolve().parent / "runtime_hook"
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(hook_dir) + (os.pathsep + existing if existing else "")
        env["RESEARCHPACK_ENABLE_HOOK"] = "1"
        env["RESEARCHPACK_RUN_DIR"] = str(self.run_dir)
        env["RESEARCHPACK_PROJECT_ROOT"] = str(self.project_root)
        return env

    def _write_streaming(self, stream, target: Path, console_stream) -> str:
        chunks: list[str] = []
        with target.open("w", encoding="utf-8", errors="replace") as output:
            for line in iter(stream.readline, ""):
                output.write(line)
                output.flush()
                chunks.append(line)
                try:
                    console_stream.write(line)
                    console_stream.flush()
                except (OSError, UnicodeError):
                    pass
        return "".join(chunks)

    def _recent_files(self) -> list[Path]:
        files: list[Path] = []
        ignored = {".git", ".researchpack", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache"}
        for directory, dirs, names in os.walk(self.project_root):
            dirs[:] = [item for item in dirs if item not in ignored]
            for name in names:
                path = Path(directory) / name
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
        env = self._child_environment()
        write_json(self.run_dir / "run_config.json", {
            "project_root": str(self.project_root),
            "store_root": str(self.store_root),
            "command": command,
            "env_overrides": {key: "<redacted>" if any(token in key.lower() for token in ("pass", "token", "secret", "key")) else value for key, value in self.config.env_overrides.items()},
            "include_source": self.config.include_source,
            "include_data": self.config.include_data,
            "max_hash_bytes": self.config.max_hash_bytes,
            "native_trace": self.config.native_trace,
        })
        environment = collect_environment(self.project_root, command, env)
        environment["dependency_files"] = collect_dependency_files(self.project_root)
        write_json(self.run_dir / "environment.json", environment)
        if self.config.include_source:
            write_json(self.run_dir / "source_inventory.json", source_inventory(self.project_root, self.config.max_hash_bytes))
        append_jsonl(self.run_dir / "runtime_events.jsonl", {"event": "recorder_start", "time": self.started_at, "command": command})
        stdout_path = self.run_dir / "stdout.log"
        stderr_path = self.run_dir / "stderr.log"
        started = time.perf_counter()
        timed_out = False
        try:
            command_to_run = self._native_trace_command(command)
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
            )
            import threading

            stdout_text = ""
            stderr_text = ""

            def collect(stream, path, console, holder, key):
                holder[key] = self._write_streaming(stream, path, console)

            holders: dict[str, str] = {}
            threads = [
                threading.Thread(target=collect, args=(process.stdout, stdout_path, sys.stdout, holders, "stdout"), daemon=True),
                threading.Thread(target=collect, args=(process.stderr, stderr_path, sys.stderr, holders, "stderr"), daemon=True),
            ]
            for thread in threads:
                thread.start()
            process.wait()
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
        events = load_jsonl(self.run_dir / "runtime_events.jsonl")
        events.extend(self._native_trace_events())
        data_usage = build_data_usage(events, self.project_root, self.config.max_hash_bytes)
        artifacts = self._artifact_records(data_usage)
        parameters = [event for event in events if event.get("event") in {"argparse", "explicit_param", "process_start"}]
        metrics = [event for event in events if event.get("event") == "metric"]
        write_json(self.run_dir / "data_usage.json", data_usage)
        write_json(self.run_dir / "artifacts.json", artifacts)
        write_json(self.run_dir / "parameters.json", parameters)
        write_json(self.run_dir / "metrics.json", metrics)
        status = "succeeded" if returncode == 0 else "failed"
        result = {
            "schema_version": "0.1",
            "run_id": self.run_id,
            "status": status,
            "started_at": self.started_at,
            "finished_at": utc_now(),
            "duration_seconds": round(duration, 3),
            "returncode": returncode,
            "timed_out": timed_out,
            "project_root": str(self.project_root),
            "command": command,
            "run_dir": str(self.run_dir),
            "stdout": "stdout.log",
            "stderr": "stderr.log",
            "event_count": len(events),
            "file_access_count": sum(1 for event in events if event.get("event") == "file_access"),
            "data_candidate_count": sum(1 for item in data_usage if item.get("reads") and item.get("role_hint") not in {"source_code", "documentation"}),
            "artifact_count": len(artifacts),
            "parameter_event_count": len(parameters),
            "metric_count": len(metrics),
            "warnings": self._warnings(returncode, events, environment, data_usage),
        }
        write_json(self.run_dir / "run.json", result)
        return result

    def _native_trace_command(self, command: list[str]) -> list[str]:
        if not self.config.native_trace or os.name == "nt" or shutil.which("strace") is None:
            return command
        return ["strace", "-f", "-e", "trace=file", "-o", str(self.run_dir / "native_trace.log"), "--", *command]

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

    @staticmethod
    def _warnings(returncode: int | None, events: list[dict[str, Any]], environment: dict[str, Any], data_usage: list[dict[str, Any]]) -> list[str]:
        warnings: list[str] = []
        if returncode != 0:
            warnings.append("The command returned a non-zero exit code.")
        if not any(event.get("event") == "file_access" for event in events):
            warnings.append("No file access was observed. The process may be non-Python, use a native loader, or finish before the hook loaded.")
        if environment.get("git", {}).get("dirty"):
            warnings.append("The project working tree was dirty when the run started.")
        if any(item.get("is_secret_named") for item in data_usage):
            warnings.append("A file with a secret-like name was observed. Values were not copied automatically.")
        if any(not item.get("inside_project") for item in data_usage if item.get("reads")):
            warnings.append("Some inputs were outside the project root. Their absolute paths are recorded, but they are not copied by default.")
        return warnings
