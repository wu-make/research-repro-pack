from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


SECRET_KEY_RE = re.compile(r"(?:pass(?:word)?|token|secret|api[_-]?key|private|credential|auth|cookie)", re.I)
REDACTED = "<redacted>"
_URL_CREDENTIAL_RE = re.compile(r"(?P<prefix>https?://)(?P<userinfo>[^/\s@]+)@", re.I)
_XML_SECRET_TAG_RE = re.compile(
    r"(?is)(<(?P<tag>[A-Za-z_][\w:.-]*(?:pass(?:word)?|token|secret|api[_-]?key|private|credential|auth|cookie)[\w:.-]*)(?:\s[^>]*)?>).*?(</(?P=tag)\s*>)"
)


def _sensitive_pattern(patterns: Iterable[str] = ()) -> re.Pattern[str]:
    pieces = [SECRET_KEY_RE.pattern]
    pieces.extend(re.escape(str(item)) for item in patterns if str(item).strip())
    return re.compile("(?:" + "|".join(f"(?:{piece})" for piece in pieces) + ")", re.I)


def is_sensitive_name(name: Any, patterns: Iterable[str] = ()) -> bool:
    return bool(_sensitive_pattern(patterns).search(str(name)))


def redact_value(name: Any, value: Any, patterns: Iterable[str] = ()) -> Any:
    return REDACTED if is_sensitive_name(name, patterns) else value


def _looks_like_option(value: str) -> bool:
    return value == "--" or value.startswith("--") or (len(value) > 1 and value[0] == "-" and value[1].isalpha())


def redact_command(command: list[str] | tuple[str, ...], patterns: Iterable[str] = ()) -> list[str]:
    """Redact values following sensitive CLI flags while preserving the command shape."""
    result: list[str] = []
    redact_next = False
    for token in command:
        text = str(token)
        if redact_next:
            if not _looks_like_option(text):
                result.append(REDACTED)
                redact_next = False
                continue
            redact_next = False
        if text.startswith("-"):
            flag = text.lstrip("-")
            if "=" in flag:
                name, value = flag.split("=", 1)
                result.append(text[: len(text) - len(flag)] + name + "=" + (REDACTED if is_sensitive_name(name, patterns) else value))
            else:
                result.append(text)
                if is_sensitive_name(flag, patterns):
                    redact_next = True
            continue
        result.append(text)
    return result


def redact_event(event: Any, patterns: Iterable[str] = ()) -> Any:
    """Recursively redact event payloads before they are persisted or exported."""
    if isinstance(event, dict):
        event_name = event.get("name")
        return {
            str(key): (
                REDACTED
                if str(key) == "value" and event_name is not None and is_sensitive_name(event_name, patterns)
                else redact_command(value, patterns)
                if str(key) in {"command", "argv", "args"} and isinstance(value, (list, tuple))
                else redact_event(value, patterns)
                if not is_sensitive_name(key, patterns)
                else REDACTED
            )
            for key, value in event.items()
        }
    if isinstance(event, list):
        return [redact_event(value, patterns) for value in event]
    if isinstance(event, tuple):
        return [redact_event(value, patterns) for value in event]
    return event


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return default


def append_jsonl(path: Path, item: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line)


def parse_command_parameters(command: list[str], patterns: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Extract portable CLI flags without trying to interpret a language's grammar."""
    result: list[dict[str, Any]] = []
    index = 1 if command else 0
    while index < len(command):
        token = str(command[index])
        if token.startswith("--") and len(token) > 2:
            body = token[2:]
            if "=" in body:
                name, value = body.split("=", 1)
                result.append({"event": "command_parameter", "name": name, "value": redact_value(name, value, patterns), "source": "command"})
            elif index + 1 < len(command) and not str(command[index + 1]).startswith("-"):
                result.append({"event": "command_parameter", "name": body, "value": redact_value(body, command[index + 1], patterns), "source": "command"})
                index += 1
            else:
                result.append({"event": "command_parameter", "name": body, "value": True, "source": "command"})
        elif token.startswith("-") and token != "-":
            body = token.lstrip("-")
            if index + 1 < len(command) and not str(command[index + 1]).startswith("-"):
                result.append({"event": "command_parameter", "name": body, "value": redact_value(body, command[index + 1], patterns), "source": "command"})
                index += 1
            else:
                result.append({"event": "command_parameter", "name": body, "value": True, "source": "command"})
        index += 1
    return result


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    events.append(value)
    except OSError:
        pass
    return events


def redact_environment(environment: dict[str, str], patterns: Iterable[str] = ()) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in environment.items():
        if is_sensitive_name(key, patterns):
            result[key] = REDACTED
        else:
            result[key] = value
    return result


def sensitive_values(command: Iterable[str], environment: dict[str, str], patterns: Iterable[str] = ()) -> tuple[str, ...]:
    """Collect known secret values so captured text can be scrubbed as well."""
    values: set[str] = set()
    redact_next = False
    for token in command:
        text = str(token)
        if redact_next:
            if not _looks_like_option(text) and len(text) >= 4:
                values.add(text)
                redact_next = False
                continue
            redact_next = False
        if text.startswith("-"):
            flag = text.lstrip("-")
            if "=" in flag:
                name, value = flag.split("=", 1)
                if is_sensitive_name(name, patterns) and len(value) >= 4:
                    values.add(value)
            elif is_sensitive_name(flag, patterns):
                redact_next = True
    for key, value in environment.items():
        text = str(value)
        if is_sensitive_name(key, patterns) and len(text) >= 4:
            values.add(text)
    return tuple(sorted(values, key=len, reverse=True))


def redact_text(text: str, values: Iterable[str] = (), patterns: Iterable[str] = ()) -> str:
    """Replace known secret values and common credential forms in captured text."""
    result = str(text)
    for value in values:
        if value:
            result = result.replace(str(value), REDACTED)
    result = _URL_CREDENTIAL_RE.sub(lambda match: match.group("prefix") + REDACTED + "@", result)
    names = [SECRET_KEY_RE.pattern]
    names.extend(re.escape(str(item)) for item in patterns if str(item).strip())
    value_pattern = r'(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[^\s,;]+)'
    key_pattern = re.compile(
        r"(?i)((?:[\"'][A-Za-z0-9_.-]*(?:" + "|".join(names) + r")[A-Za-z0-9_.-]*[\"']|[A-Za-z0-9_.-]*(?:" + "|".join(names) + r")[A-Za-z0-9_.-]*)\s*[=:]\s*)(" + value_pattern + r")"
    )
    result = key_pattern.sub(lambda match: match.group(1) + REDACTED, result)
    result = _XML_SECRET_TAG_RE.sub(lambda match: match.group(1) + REDACTED + match.group(3), result)
    return result


def run_capture(command: list[str], cwd: Path, env: dict[str, str] | None = None, timeout: float | None = None) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return {"returncode": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr, "timed_out": False}
    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": None,
            "stdout": (exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
            "stderr": (exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""),
            "timed_out": True,
        }
    except OSError as exc:
        return {"returncode": None, "stdout": "", "stderr": str(exc), "timed_out": False}


def sha256_file(path: Path, max_bytes: int = 1_073_741_824) -> tuple[str | None, str, int]:
    """Return hash, hash mode, and byte count without loading a file in memory."""
    try:
        size = path.stat().st_size
    except OSError:
        return None, "unavailable", 0
    try:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            if size <= max_bytes:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
                return digest.hexdigest(), "full", size
            first = stream.read(4 * 1024 * 1024)
            stream.seek(max(0, size - 4 * 1024 * 1024))
            last = stream.read(4 * 1024 * 1024)
            digest.update(first)
            digest.update(last)
            digest.update(str(size).encode())
            return digest.hexdigest(), "partial_first_last_size", size
    except OSError:
        return None, "unavailable", size


def relative_or_absolute(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def is_secret_name(path: Path) -> bool:
    return bool(SECRET_KEY_RE.search(path.name))


def git_info(root: Path) -> dict[str, Any]:
    result: dict[str, Any] = {"is_repository": False, "root": None, "commit": None, "branch": None, "dirty": None}
    top = run_capture(["git", "rev-parse", "--show-toplevel"], root)
    if top.get("returncode") != 0:
        return result
    result["is_repository"] = True
    result["root"] = top["stdout"].strip()
    for key, command in (
        ("commit", ["git", "rev-parse", "HEAD"]),
        ("branch", ["git", "branch", "--show-current"]),
    ):
        value = run_capture(command, root)
        result[key] = value["stdout"].strip() or None
    status = run_capture(["git", "status", "--porcelain"], root)
    result["dirty"] = bool(status["stdout"].strip()) if status.get("returncode") == 0 else None
    return result


def natural_path(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser().resolve()


def is_link_or_reparse_point(path: Path) -> bool:
    """Return True for symbolic links and Windows reparse points.

    Windows directory junctions are reparse points but are not always reported
    as symbolic links by ``Path.is_symlink``. Treating both kinds as links keeps
    project scans from crossing into an external tree on every supported OS.
    Inaccessible entries are conservatively skipped by callers.
    """
    try:
        if path.is_symlink():
            return True
        if os.name == "nt":
            attributes = getattr(os.lstat(path), "st_file_attributes", 0)
            return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400))
    except FileNotFoundError:
        # A missing path is not a link. Callers that need to distinguish an
        # inaccessible entry still receive ``True`` for other OSError types.
        return False
    except OSError:
        return True
    return False


def iter_text_files(root: Path, ignore_dirs: Iterable[str] | None = None) -> Iterable[Path]:
    ignored = set(ignore_dirs or ())
    for directory, dirs, files in os.walk(root, followlinks=False):
        current = Path(directory)
        dirs[:] = [item for item in dirs if item not in ignored and not is_link_or_reparse_point(current / item)]
        for name in files:
            path = Path(directory) / name
            if not is_link_or_reparse_point(path) and path.suffix.lower() in {".py", ".pyi", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".h", ".cpp", ".hpp", ".m", ".r", ".jl", ".go", ".rs", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".md", ".txt", ".sh", ".bat", ".ps1", ".ipynb", ".env.example"}:
                yield path
