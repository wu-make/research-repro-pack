# Design notes

## Evidence flow

```mermaid
flowchart LR
    accTitle: Evidence Flow
    accDescr: Research Repro Pack combines runtime events, environment information and source inventory into an audit report and shareable reproduction package.
    researchpack_run[researchpack run] --> child_process[child process]
    child_process --> runtime_hook[sitecustomize runtime hook]
    runtime_hook --> runtime_events[runtime_events.jsonl]
    researchpack_run --> environment_snapshot[environment snapshot]
    researchpack_run --> source_inventory[source inventory]
    runtime_events --> data_usage[data usage and parameters]
    environment_snapshot --> run_manifest[run manifest]
    source_inventory --> run_manifest
    data_usage --> run_manifest
    run_manifest --> html_report[HTML report]
    run_manifest --> shareable_package[shareable package]
```

## Evidence boundaries

Python file access is observed through the standard file APIs. Python subprocesses inherit the hook through `PYTHONPATH`. The tool does not pretend that a Python hook can see every native loader. When observation is incomplete, the report says so and keeps the command, environment and output evidence.

Role labels such as `training_candidate` are path-based review hints. An experimenter can make the intended meaning explicit with `record_dataset` and `record_param`.

## Privacy boundary

The default export excludes data, model weights, cache directories and generated output directories. It includes source and small configuration files within a 200 MB safety cap. `--include-data` is an explicit opt-in and should be used only after checking the repository's sharing policy.
