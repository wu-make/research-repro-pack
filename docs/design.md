# Design notes

## Evidence flow

```mermaid
flowchart LR
    accTitle: Evidence Flow
    accDescr: Research Repro Pack combines runtime events, environment information and source inventory into an audit report and shareable reproduction package.
    researchpack_run[researchpack run] --> child_process[child process]
    child_process --> runtime_hook[sitecustomize runtime hook]
    child_process --> language_hooks[R and MATLAB runtime hooks]
    runtime_hook --> runtime_events[runtime_events.jsonl]
    language_hooks --> runtime_events
    researchpack_run --> environment_snapshot[environment snapshot]
    researchpack_run --> source_inventory[source inventory]
    runtime_events --> data_usage[data usage and parameters]
    environment_snapshot --> run_manifest[run manifest]
    source_inventory --> run_manifest
    data_usage --> run_manifest
    run_manifest --> html_report[HTML report]
    run_manifest --> local_dashboard[local dashboard]
    run_manifest --> shareable_package[shareable package]
```

## Evidence boundaries

Python file access is observed through the standard file APIs. Python subprocesses inherit the hook through `PYTHONPATH`. The tool does not pretend that a Python hook can see every native loader. When observation is incomplete, the report says so and keeps the command, environment and output evidence.

R uses a temporary `R_PROFILE_USER` profile for common data APIs. MATLAB uses a temporary startup path and an `fopen` wrapper. These are best-effort runtime adapters, so `R --vanilla`, MATLAB startup settings, and native code can bypass them. Linux `strace` is an optional fallback for native commands.

The dashboard reads the same run JSON files as the report and does not upload project content. It binds to localhost by default.

Role labels such as `training_candidate` are path-based review hints. An experimenter can make the intended meaning explicit with `record_dataset` and `record_param`.

## Privacy boundary

The default export excludes data, model weights, cache directories and generated output directories. It includes source and small configuration files within a 200 MB safety cap. `--include-data` is an explicit opt-in and should be used only after checking the repository's sharing policy.

`export --sanitize` creates a sharing-oriented variant. Recorded project, run and external paths are replaced with placeholders, secret-like fields and command arguments in copied structured data are redacted, and files skipped by export limits are listed in `source_manifest.json`. Project walkers treat symbolic links and Windows reparse points as boundaries. `sanitization_manifest.json` records rewritten text files and binary or non-text files that remain byte-for-byte unchanged with size and bounded SHA-256 evidence.

Exports retain common language and build manifests such as R `DESCRIPTION`, `renv.lock`, Julia `Project.toml`, Rust `Cargo.lock`, Go `go.sum`, Maven and Gradle files, Node lock files, CMake files and .NET project files. Reproduction commands are emitted as `reproduce.sh`, `reproduce.ps1` and `reproduce.cmd`. MATLAB `.mlx` files are treated as binary containers and are recorded without rewriting.

The POSIX script receives an executable bit where the filesystem supports it. Absolute POSIX and Windows interpreter paths are normalized to portable runtime names when possible. Text project manifests, including XML-based .NET files, are passed through the same secret and path redaction rules as other copied text.

Generated reproduction scripts use shell-specific quoting and preserve empty, Unicode and embedded-quote arguments. The POSIX script avoids GNU-only `dirname` options so it also works with BSD/macOS tools. Sanitization keeps URL paths and shell shebangs intact while removing Windows drive, UNC and extended `\\?\` path variants. Binary lockfiles are recorded with bounded hash evidence and are never decoded or rewritten. Dependency scans skip generated and data trees, sample large manifests within configurable aggregate byte and file-count bounds, record when a scan limit is reached, and stream requirements files without loading them all at once. Source inventory records use a configurable file-count cap and emit an audit record when it is reached.
