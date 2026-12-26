"""Runtime instrumentation injected by Research Repro Pack.

This file intentionally has no dependency on the package itself. It is placed
on PYTHONPATH for the child process and records observable file, argument and
subprocess events to a JSONL file. It is best-effort and never interrupts the
user's experiment when an event cannot be serialized.
"""

from __future__ import annotations

import argparse
import builtins
import io
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import re
from datetime import datetime, timezone
from typing import Any


_run_dir = os.environ.get("RESEARCHPACK_RUN_DIR")
_enabled = os.environ.get("RESEARCHPACK_ENABLE_HOOK") == "1" and bool(_run_dir)
_event_path = os.path.join(_run_dir, "runtime_events.jsonl") if _enabled else None
_lock = threading.Lock()
_redact_patterns = tuple(item for item in os.environ.get("RESEARCHPACK_REDACT_PATTERNS", "").split(",") if item)
_secret_parts = [r"pass(word)?", r"token", r"secret", r"api[_-]?key", r"private", r"credential", r"auth", r"cookie"]
_secret_parts.extend(re.escape(item) for item in _redact_patterns)
_secret_re = re.compile("(?:" + "|".join(_secret_parts) + ")", re.I)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (pathlib.Path, os.PathLike)):
        return os.fspath(value)
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe(v) for v in value]
    return repr(value)


def _sensitive(name: Any) -> bool:
    return bool(_secret_re.search(str(name)))


def _looks_like_option(value: str) -> bool:
    return value == "--" or value.startswith("--") or (len(value) > 1 and value[0] == "-" and value[1].isalpha())


def _redact_command(command: Any) -> Any:
    if not isinstance(command, (list, tuple)):
        return command
    result = []
    redact_next = False
    for item in command:
        text = str(item)
        if redact_next:
            if not _looks_like_option(text):
                result.append("<redacted>")
                redact_next = False
                continue
            redact_next = False
        if text.startswith("-"):
            flag = text.lstrip("-")
            if "=" in flag:
                name, value = flag.split("=", 1)
                result.append(text[: len(text) - len(flag)] + name + "=" + ("<redacted>" if _sensitive(name) else value))
            else:
                result.append(text)
                redact_next = _sensitive(flag)
        else:
            result.append(text)
    return result


def _redact_payload(value: Any, parent: str = "") -> Any:
    if parent in {"command", "argv", "args"}:
        return _redact_command(value)
    if isinstance(value, dict):
        event_name = value.get("name")
        result = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text == "value" and event_name is not None and _sensitive(event_name):
                result[key_text] = "<redacted>"
            elif _sensitive(key_text):
                result[key_text] = "<redacted>"
            else:
                result[key_text] = _redact_payload(item, key_text)
        return result
    if isinstance(value, (list, tuple)):
        return [_redact_payload(item, parent) for item in value]
    return value


def _emit(event: str, **payload: Any) -> None:
    if not _enabled or not _event_path:
        return
    item = {"time": _now(), "pid": os.getpid(), "event": event, **{k: _safe(v) for k, v in payload.items()}}
    try:
        line = json.dumps(_redact_payload(item), ensure_ascii=False, separators=(",", ":")) + "\n"
        with _lock:
            os.makedirs(os.path.dirname(_event_path), exist_ok=True)
            with _ORIGINAL_OPEN(_event_path, "a", encoding="utf-8") as stream:
                stream.write(line)
    except Exception:
        return


_ORIGINAL_OPEN = builtins.open
_ORIGINAL_IO_OPEN = io.open
_ORIGINAL_OS_OPEN = os.open
_ORIGINAL_PATH_OPEN = pathlib.Path.open
_ORIGINAL_POPEN = subprocess.Popen


def _path_value(value: Any) -> str | None:
    try:
        if isinstance(value, int):
            return None
        return os.fspath(value)
    except TypeError:
        return None


def _access_mode(mode: Any) -> str:
    return str(mode or "r")


def _record_file(path: Any, mode: Any, api: str) -> None:
    value = _path_value(path)
    if value is None or value == _event_path:
        return
    mode_text = _access_mode(mode)
    if isinstance(mode, int):
        reads = not bool(mode & (os.O_WRONLY | os.O_RDWR))
        writes = bool(mode & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
    else:
        reads = "r" in mode_text or "+" in mode_text
        writes = any(flag in mode_text for flag in ("w", "a", "x", "+"))
    # Walking frames avoids traceback.format_stack(), which reads source files
    # and would recursively trigger this same open hook.
    frame = sys._getframe(2)
    stack_parts = []
    for _ in range(6):
        if frame is None:
            break
        stack_parts.append(f"{frame.f_code.co_filename}:{frame.f_lineno}")
        frame = frame.f_back
    _emit(
        "file_access",
        path=os.path.abspath(value),
        mode=mode_text,
        api=api,
        reads=reads,
        writes=writes,
        stack=" <- ".join(stack_parts),
    )


def _open(*args: Any, **kwargs: Any):
    path = args[0] if args else kwargs.get("file")
    mode = args[1] if len(args) > 1 else kwargs.get("mode", "r")
    _record_file(path, mode, "builtins.open")
    return _ORIGINAL_OPEN(*args, **kwargs)


def _io_open(*args: Any, **kwargs: Any):
    path = args[0] if args else kwargs.get("file")
    mode = args[1] if len(args) > 1 else kwargs.get("mode", "r")
    _record_file(path, mode, "io.open")
    return _ORIGINAL_IO_OPEN(*args, **kwargs)


def _os_open(path: Any, flags: int, *args: Any, **kwargs: Any):
    _record_file(path, flags, "os.open")
    return _ORIGINAL_OS_OPEN(path, flags, *args, **kwargs)


def _path_open(self: pathlib.Path, mode: str = "r", *args: Any, **kwargs: Any):
    _record_file(self, mode, "pathlib.Path.open")
    return _ORIGINAL_PATH_OPEN(self, mode, *args, **kwargs)


def _popen(*args: Any, **kwargs: Any):
    command = args[0] if args else kwargs.get("args")
    _emit("subprocess", command=command, cwd=kwargs.get("cwd"), shell=kwargs.get("shell", False))
    return _ORIGINAL_POPEN(*args, **kwargs)


def _parse_args(original):
    def wrapper(self, *args: Any, **kwargs: Any):
        result = original(self, *args, **kwargs)
        try:
            values = vars(result) if hasattr(result, "__dict__") else result
            _emit("argparse", program=getattr(self, "prog", None), arguments=values)
        except Exception:
            pass
        return result
    return wrapper


def _install() -> None:
    if not _enabled:
        return
    builtins.open = _open
    io.open = _io_open
    os.open = _os_open
    pathlib.Path.open = _path_open
    subprocess.Popen = _popen
    argparse.ArgumentParser.parse_args = _parse_args(argparse.ArgumentParser.parse_args)
    argparse.ArgumentParser.parse_known_args = _parse_args(argparse.ArgumentParser.parse_known_args)
    _emit("process_start", argv=sys.argv, cwd=os.getcwd(), python=sys.executable)


_install()
