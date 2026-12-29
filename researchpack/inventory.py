from __future__ import annotations

import csv
import json
import os
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from .utils import is_link_or_reparse_point, is_secret_name, relative_or_absolute, sha256_file


IGNORE_DIRS = {
    ".git", ".researchpack", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache", "build", "dist",
    ".codex", ".codex_tmp", ".opencode", ".swarm", ".tmp", "tmp", "outputs", "actual-output", "results", "runs", "logs",
    "checkpoints", "weights", "models", "datasets", "data",
}
SOURCE_SUFFIXES = {
    ".py", ".pyi", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".h", ".cpp", ".hpp", ".m", ".r", ".rmd", ".qmd", ".jl", ".go", ".rs",
    ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".md", ".txt", ".sh", ".bat", ".cmd", ".ps1", ".ipynb", ".tex", ".mlx", ".rproj",
}
DATA_SUFFIXES = {
    ".csv", ".tsv", ".xlsx", ".xls", ".parquet", ".feather", ".arrow", ".jsonl", ".json", ".npy", ".npz", ".h5", ".hdf5",
    ".pt", ".pth", ".ckpt", ".onnx", ".pkl", ".pickle", ".db", ".sqlite", ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff",
    ".wav", ".mp3", ".mp4", ".avi", ".mov", ".bag", ".mcap", ".mat", ".rds", ".rdata", ".zip", ".gz", ".7z",
}

# Small, reviewable project manifests that do not have a useful source suffix.
# They are copied as text/configuration evidence and never include .env files.
PROJECT_MANIFEST_NAMES = {
    "cmakelists.txt", "meson.build", "configure.ac", "configure", "makefile", "justfile",
    "package.swift", "package.resolved", "cargo.lock", "go.mod", "go.sum", "pom.xml",
    "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "build.sbt",
    "gemfile", "gemfile.lock", "composer.json", "composer.lock", "renv.lock", "description", "namespace", ".rprofile",
    "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "vcpkg.json", "conanfile.txt", "conanfile.py",
    "androidmanifest.xml", "directory.build.props", "directory.build.targets",
}
PROJECT_MANIFEST_SUFFIXES = {
    ".lock", ".sum", ".cmake", ".gradle", ".kts", ".sbt", ".csproj", ".fsproj", ".vbproj", ".sln",
    ".vcxproj", ".pbxproj", ".props", ".targets", ".prj", ".xcodeproj",
}
BINARY_MANIFEST_NAMES = {"bun.lockb"}
SOURCE_INVENTORY_MAX_FILES = 200_000


def _walk_files(root: Path) -> Iterable[Path]:
    for directory, dirs, files in os.walk(root, followlinks=False):
        current = Path(directory)
        dirs[:] = sorted(
            (
                name
                for name in dirs
                if name not in IGNORE_DIRS and not is_link_or_reparse_point(current / name)
            ),
            key=str.casefold,
        )
        for name in sorted(files, key=str.casefold):
            path = current / name
            if is_link_or_reparse_point(path):
                continue
            yield path


def _file_record(path: Path, root: Path, max_hash_bytes: int) -> dict[str, Any]:
    try:
        stat = path.stat()
    except OSError as exc:
        return {"path": relative_or_absolute(path, root), "error": str(exc)}
    digest, hash_mode, size = sha256_file(path, max_hash_bytes)
    return {
        "path": relative_or_absolute(path, root),
        "size": size,
        "mtime_ns": stat.st_mtime_ns,
        "sha256": digest,
        "hash_mode": hash_mode,
        "suffix": path.suffix.lower(),
        "is_secret_named": is_secret_name(path),
    }


def snapshot_files(
    root: Path,
    max_hash_bytes: int = 1_073_741_824,
    max_files: int | None = SOURCE_INVENTORY_MAX_FILES,
) -> dict[str, dict[str, Any]]:
    """Hash project files with a deterministic file-count cap.

    The snapshot API is public and can be called independently of the CLI, so
    it needs the same large-repository guard as the source inventory API.
    ``<snapshot>`` is reserved for the explicit cap record.
    """
    if max_files is not None and max_files < 0:
        raise ValueError("max_files must be non-negative or None")
    result: dict[str, dict[str, Any]] = {}
    scanned_files = 0
    for path in _walk_files(root):
        if max_files is not None and scanned_files >= max_files:
            result["<snapshot>"] = {
                "path": "<snapshot>",
                "skipped": True,
                "reason": "snapshot_file_cap",
                "scanned_files": scanned_files,
                "max_files": max_files,
            }
            break
        relative = relative_or_absolute(path, root)
        try:
            result[relative] = _file_record(path, root, max_hash_bytes)
        except OSError:
            continue
        scanned_files += 1
    return result


def source_inventory(
    root: Path,
    max_hash_bytes: int = 1_073_741_824,
    max_files: int | None = SOURCE_INVENTORY_MAX_FILES,
) -> list[dict[str, Any]]:
    if max_files is not None and max_files < 0:
        raise ValueError("max_files must be non-negative or None")
    result = []
    limit_reached = False
    for path in _walk_files(root):
        name = path.name.lower()
        if (
            path.suffix.lower() not in SOURCE_SUFFIXES
            and name not in PROJECT_MANIFEST_NAMES
            and path.suffix.lower() not in PROJECT_MANIFEST_SUFFIXES
            and name not in {"dockerfile", "makefile", "justfile"}
        ):
            continue
        if max_files is not None and len(result) >= max_files:
            limit_reached = True
            break
        result.append(_file_record(path, root, max_hash_bytes))
    if limit_reached:
        result.append({
            "path": "<source-inventory>",
            "skipped": True,
            "reason": "source_inventory_file_cap",
            "scanned_files": len(result),
            "max_files": max_files,
        })
    # Avoid retaining two complete lists while ordering very large inventories.
    result.sort(key=lambda item: item["path"].lower())
    return result


def _role_hint(path: Path, reads: bool, writes: bool) -> str:
    text = str(path).lower().replace("\\", "/")
    suffix = path.suffix.lower()
    if writes and not reads:
        return "output_candidate"
    # Python and source files are observed because imports and stack traces
    # open them. They are evidence about the program, not training data.
    if suffix in SOURCE_SUFFIXES and suffix not in DATA_SUFFIXES:
        if suffix in {".md", ".txt", ".tex"}:
            return "documentation"
        if suffix in {".yaml", ".yml", ".toml", ".ini", ".cfg"}:
            return "configuration_candidate"
        return "source_code"
    if any(token in text for token in ("train", "training")):
        return "training_candidate"
    if any(token in text for token in ("val", "valid", "validation")):
        return "validation_candidate"
    if any(token in text for token in ("test", "testing")):
        return "test_candidate"
    if any(token in text for token in ("config", "cfg", "params", "arguments", "settings")):
        return "configuration_candidate"
    if any(token in text for token in ("checkpoint", "weights", "model", ".pt", ".pth", ".onnx")):
        return "model_candidate"
    if any(token in text for token in ("dataset", "data", "corpus", "samples")):
        return "dataset_candidate"
    return "input_candidate" if reads else "artifact_candidate"


def _light_metadata(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    suffix = path.suffix.lower()
    try:
        if suffix in {".csv", ".tsv"} and path.stat().st_size <= 50 * 1024 * 1024:
            delimiter = "\t" if suffix == ".tsv" else ","
            with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as stream:
                reader = csv.reader(stream, delimiter=delimiter)
                header = next(reader, [])
                rows = 0
                for _ in reader:
                    rows += 1
            result.update({"columns": header[:200], "row_count": rows})
        elif suffix == ".json" and path.stat().st_size <= 20 * 1024 * 1024:
            value = json.loads(path.read_text(encoding="utf-8"))
            result["json_type"] = type(value).__name__
            if isinstance(value, dict):
                result["keys"] = list(value.keys())[:100]
            elif isinstance(value, list):
                result["item_count"] = len(value)
        elif suffix in {".xlsx", ".xlsm"}:
            with zipfile.ZipFile(path) as archive:
                result["workbook_entries"] = len(archive.namelist())
        elif suffix in {".jsonl"} and path.stat().st_size <= 20 * 1024 * 1024:
            with path.open("r", encoding="utf-8", errors="replace") as stream:
                lines = [line for _, line in zip(range(3), stream) if line.strip()]
            result["sample_records"] = len(lines)
    except (OSError, ValueError, UnicodeError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
        result["inspection_error"] = str(exc)
    return result


def build_data_usage(events: list[dict[str, Any]], root: Path, max_hash_bytes: int = 1_073_741_824) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    explicit: list[dict[str, Any]] = []
    for event in events:
        kind = event.get("event")
        if kind in {"explicit_dataset", "explicit_artifact"}:
            path_value = event.get("path")
            if path_value:
                explicit.append({"event": kind, **event})
            continue
        if kind != "file_access" or not event.get("path"):
            continue
        try:
            path = Path(str(event["path"])).resolve()
        except OSError:
            continue
        key = str(path)
        item = grouped.setdefault(key, {"absolute_path": key, "reads": False, "writes": False, "access_count": 0, "apis": [], "stack_samples": []})
        item["reads"] = bool(item["reads"] or event.get("reads"))
        item["writes"] = bool(item["writes"] or event.get("writes"))
        item["access_count"] += 1
        if event.get("api") and event["api"] not in item["apis"]:
            item["apis"].append(event["api"])
        if event.get("stack") and len(item["stack_samples"]) < 2:
            item["stack_samples"].append(event["stack"][-1000:])

    output: list[dict[str, Any]] = []
    for item in grouped.values():
        path = Path(item.pop("absolute_path"))
        item["path"] = relative_or_absolute(path, root)
        item["inside_project"] = path.is_relative_to(root.resolve()) if hasattr(path, "is_relative_to") else str(path).startswith(str(root.resolve()))
        item["exists_after_run"] = path.exists()
        item["role_hint"] = _role_hint(path, item["reads"], item["writes"])
        if path.exists() and path.is_file():
            item.update(_file_record(path, root, max_hash_bytes))
            item["metadata"] = _light_metadata(path)
        output.append(item)

    for item in explicit:
        path = Path(str(item["path"]))
        if not path.is_absolute():
            path = (root / path).resolve()
        is_artifact = item.get("event") == "explicit_artifact"
        output.append({
            "path": relative_or_absolute(path, root),
            "inside_project": path.is_relative_to(root.resolve()) if hasattr(path, "is_relative_to") else str(path).startswith(str(root.resolve())),
            "reads": not is_artifact,
            "writes": is_artifact,
            "access_count": 1,
            "role_hint": item.get("role") or item.get("kind") or "explicit",
            "explicit": True,
            "split": item.get("split"),
            "metadata": item.get("metadata", {}),
            "exists_after_run": path.exists(),
        })
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for item in output:
        unique[(str(item.get("path")), str(item.get("role_hint")))] = item
    return sorted(unique.values(), key=lambda item: (not bool(item.get("inside_project")), str(item.get("path")).lower()))
