# Changelog

## v0.3.0 (unreleased)

- Added project-level `researchpack.toml` defaults.
- Added command, environment and runtime-event secret redaction.
- Added configurable execution timeouts with process-tree termination.
- Added regression tests for configuration, redaction and timeout behavior.

## v0.2.0

Released 2026-12-26.

- Added a dependency-free local Dashboard for captured runs.
- Added best-effort R profile and MATLAB startup hooks.
- Added shell and native command language classification with optional Linux `strace` evidence.
- Added command parameter extraction for non-Python commands.
- Added inspectable runtime hook source files to export packages.
- Corrected module CLI exit-code propagation for failed experiments.
- Hardened `os.open` access classification and explicit artifact semantics.
- Added acceptance tests for real project snapshots, failure handling, export safety, and Dashboard APIs.

The release remains observational. R startup policy, MATLAB invocation mode, native loaders, and Linux tracing availability can affect file-level coverage. Review warnings in each run before sharing or treating it as fully reproducible.
