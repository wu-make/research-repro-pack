from __future__ import annotations

import math
from typing import Any


CURRENT_RUN_SCHEMA_VERSION = "0.2"
SUPPORTED_RUN_SCHEMA_VERSIONS = frozenset({"0.1", CURRENT_RUN_SCHEMA_VERSION})


def validate_run_manifest(value: Any) -> list[str]:
    """Return human-readable validation errors for a run manifest.

    Version 0.1 manifests remain readable. Version 0.2 adds a structured
    termination record so timeout behavior can be audited explicitly.
    """
    errors: list[str] = []
    if not isinstance(value, dict):
        return ["manifest must be a JSON object"]
    version = value.get("schema_version")
    if version not in SUPPORTED_RUN_SCHEMA_VERSIONS:
        errors.append(f"unsupported schema_version: {version!r}")
    for key in ("run_id", "status", "command", "timed_out"):
        if key not in value:
            errors.append(f"missing required field: {key}")
    if "run_id" in value and not isinstance(value.get("run_id"), str):
        errors.append("run_id must be a string")
    if value.get("status") not in {"succeeded", "failed", "unknown"}:
        errors.append("status must be succeeded, failed or unknown")
    if "command" in value and (not isinstance(value.get("command"), list) or not all(isinstance(item, str) for item in value["command"])):
        errors.append("command must be a list of strings")
    if "timed_out" in value and not isinstance(value.get("timed_out"), bool):
        errors.append("timed_out must be a boolean")
    if "duration_seconds" in value and (
        isinstance(value.get("duration_seconds"), bool)
        or not isinstance(value.get("duration_seconds"), (int, float))
        or (isinstance(value.get("duration_seconds"), float) and not math.isfinite(value["duration_seconds"]))
        or value["duration_seconds"] < 0
    ):
        errors.append("duration_seconds must be a non-negative number")
    if "returncode" in value and value.get("returncode") is not None and (isinstance(value.get("returncode"), bool) or not isinstance(value.get("returncode"), int)):
        errors.append("returncode must be an integer or null")
    if "warnings" in value and (not isinstance(value.get("warnings"), list) or not all(isinstance(item, str) for item in value["warnings"])):
        errors.append("warnings must be a list of strings")
    if version == CURRENT_RUN_SCHEMA_VERSION:
        termination = value.get("termination")
        if not isinstance(termination, dict):
            errors.append("termination must be an object in schema 0.2")
        else:
            for key in ("requested", "attempted", "succeeded"):
                if key not in termination or not isinstance(termination.get(key), bool):
                    errors.append(f"termination.{key} must be a boolean")
            if termination.get("method") is not None and not isinstance(termination.get("method"), str):
                errors.append("termination.method must be a string or null")
            if termination.get("root_pid") is not None and (isinstance(termination.get("root_pid"), bool) or not isinstance(termination.get("root_pid"), int)):
                errors.append("termination.root_pid must be an integer or null")
            if "signals" in termination and (not isinstance(termination.get("signals"), list) or not all(isinstance(item, str) for item in termination["signals"])):
                errors.append("termination.signals must be a list of strings")
            if termination.get("error") is not None and not isinstance(termination.get("error"), str):
                errors.append("termination.error must be a string or null")
    return errors


def is_valid_run_manifest(value: Any) -> bool:
    return not validate_run_manifest(value)
