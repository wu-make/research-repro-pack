# Changelog

## v0.4.56

- Reject unpaged Dashboard run-list requests above the safe run-count bound
  before serializing a potentially huge response.
- Add regression coverage for run-list, evidence-page, and API response limits.

## v0.4.55

- Bound paged Dashboard evidence pages and serialized API responses in addition
  to the per-file unpaged limit, preventing oversized valid evidence from
  creating a large HTTP response.
- Add regression coverage for paged, unpaged, and HTTP response byte limits.

## v0.4.54

- Bound the legacy unpaged Dashboard evidence endpoint by serialized bytes per
  evidence file, preventing several individually valid arrays from creating an
  oversized response in memory.
- Add regression coverage for the aggregate evidence boundary while retaining
  incremental paging for large stores.

## v0.4.53

- Make Dashboard summaries and details resilient to malformed JSON field
  shapes, including non-list commands/warnings and non-object environment
  sections.
- Add regression coverage so damaged metadata remains inspectable without
  breaking the local API or browser view.

## v0.4.52

- Distinguish missing files from Windows reparse points during cross-platform
  scans, preventing false link rejections on normal output paths.
- Handle Dashboard report deletion races as a clean 404 instead of a server
  error, with regression coverage for the boundary behavior.

## v0.4.51

- Close the dangling-symbolic-link boundary for report writes and export
  destinations on platforms where `exists()` cannot see the link target.
- Add the final regression coverage for safe report and export paths.

## v0.4.50

- Ignore fully yanked releases in PyPI mirror diagnostics and preserve PEP 440
  ordering for development, local, and archive filename versions.
- Bound single Dashboard evidence values and make malformed report metadata
  render safely instead of crashing the report endpoint.
- Reject symlinked run files and export destinations before copying or writing
  files, and add regression coverage for these safety boundaries.

## v0.4.49

- Preserve arbitrary-length numeric release segments and local wheel version
  markers in PyPI mirror diagnostics.
- Correct the ordering of post-development releases relative to stable and post
  releases.
- Add regression coverage for long, local, and post-development versions.

## v0.4.48

- Bound Dashboard metadata reads to 2 MiB and reject reports larger than 8 MiB
  with an explicit HTTP 413 response before loading them into memory.
- Add regression coverage for oversized metadata and report files.

## v0.4.47

- Preserve and order common PEP 440 pre-release, development, and post-release
  suffixes in PyPI mirror diagnostics instead of truncating them to the base
  numeric release.
- Add regression coverage for version propagation checks involving those suffixes.

## v0.4.46

- Reject an external `store/runs` symlink or junction before enumerating
  Dashboard runs.
- Parse run metadata, environment metadata, and language-hook metadata with
  strict JSON handling so malformed values cannot produce non-standard API JSON.
- Add regression coverage for the root-directory boundary and invalid metadata.

## v0.4.45

- Reject Dashboard evidence and report files that are symlinked or junctioned
  outside their run directory, in addition to protecting the run directory
  itself.
- Add regression coverage for external evidence and report file links.

## v0.4.44

- Keep Dashboard run directories inside the resolved `store/runs` root. Symlinked
  or junctioned run directories that point outside the store are ignored, and
  their reports cannot be served through the local HTTP endpoint.
- Add a regression test for an external run-directory symlink.

## v0.4.43

- Enforce strict JSON evidence parsing by rejecting `NaN`, `Infinity`, and
  other non-standard constants.
- Reject trailing commas so malformed arrays cannot appear as valid Dashboard
  evidence.
- Add regression coverage for both malformed JSON forms.

## v0.4.42

- Force public PyPI when mirror preflight diagnostics raise an unexpected
  error. The previous behavior recorded the error but could still install from
  an un-audited mirror.
- Add regression coverage for the fail-safe fallback path.

## v0.4.41

- Add a cache-busting query to PyPI JSON and simple-index requests. Some CDN
  edges continued serving an older public release despite no-cache headers,
  which could make a stale mirror look current during propagation.
- Add regression coverage proving existing query parameters are preserved while
  diagnostics request a fresh response.

## v0.4.40

- Bound the unpaged Dashboard evidence endpoint so oversized but valid arrays are
  rejected as a whole instead of being loaded without limit.
- Treat deeply nested, oversized-integer, and other unsupported JSON values as
  invalid evidence with an explicit audit error while preserving paged memory
  bounds.
- Record uninspectable local, VCS, and URL requirement entries during recursive
  preflight and force public PyPI when the configured mirror cannot be audited
  completely.

## v0.4.39

- Bound recursive requirement preflight warnings so a file with thousands of
  missing or remote includes cannot grow diagnostic memory without limit.

## v0.4.38

- Bound Dashboard evidence parsing so a huge malformed JSON value cannot grow
  the parser buffer without limit. The affected evidence page is withheld and
  reported as invalid.
- Record recursive requirement preflight files that are too large, missing,
  remote, unreadable, or beyond the include limit, then use public PyPI when a
  mirror cannot be audited completely.

## v0.4.37

- Send explicit no-cache headers for PyPI JSON and simple-index diagnostics.
- Detect propagation mismatches in either direction between PyPI JSON and the
  simple index, and compare mirrors with the currently installable public
  release.

## v0.4.36

- Report corrupted, truncated, missing, or trailing evidence JSON explicitly
  in Dashboard responses and withhold partial pages instead of presenting
  incomplete evidence as valid.
- Compare mirror freshness with the installable public simple index while
  exposing JSON-versus-simple propagation state to avoid false stale reports.
- Extend recursive dependency preflight to long `--requirement path` and
  `--constraint path` directives written on one requirements-file line.

## v0.4.35

- Make mirror-aware installs deterministic by adding `--no-cache-dir`, so a
  stale local pip cache cannot hide a lagging or unreachable package index.
- Skip direct URL and VCS requirements during recursive package-index
  preflight, while continuing to inspect named packages and bounded nested
  requirement or constraint files.
- Add a 100,000-entry Dashboard regression covering paged evidence reads and
  bounded memory use.

## v0.4.34

- Preflight package names inside requirements and constraints files, including
  bounded nested includes, before selecting a configured PyPI mirror.
- Clamp direct Dashboard pagination calls to safe non-negative offsets and
  positive page sizes.

## v0.4.33

- Preflight configured package indexes against public PyPI and bypass stale or
  unreachable mirrors before pip can install an older release successfully.
- Stream Dashboard evidence arrays during paged requests to keep memory bounded
  for very large runs.
- Add an optional manual MATLAB-native workflow and a real MATLAB hook smoke
  test that runs only when a MATLAB executable is available.

## v0.4.32

- Correct macOS workflow documentation and CI comments after successful
  `macos-15-intel` validation.
- Add bounded Dashboard pagination for run lists and large evidence arrays.
- Add `pip-install` with automatic public PyPI retry after a configured index
  returns an installation error.
- Record `reads` and `writes` in R and MATLAB/Octave hook events and add real R
  plus MATLAB-compatible Octave runtime smoke coverage in CI.

## v0.4.31

- Add a default file-count cap and explicit audit record to the public
  `snapshot_files()` API so direct callers cannot grow an unbounded inventory
  for a very large repository.
- Add regression coverage for the snapshot cap and update package metadata.

## v0.4.30

- Move the optional native macOS workflow to the Intel `macos-15-intel`
  runner and reduce it to one Python 3.11 smoke job to avoid ARM and
  multi-runner allocation cancellations.
- Sort large source inventories in place to reduce peak memory during the
  final deterministic ordering step.
- Add regression assertions for the native runner selection and concurrency.

## v0.4.29

- Retry transient PyPI metadata failures such as 429, 5xx and URL errors during
  release verification while keeping permanent client errors visible.
- Add workflow regression assertions for the retry policy.

## v0.4.28

- Report unreachable package mirrors as structured diagnostics with a safe
  public PyPI installation recommendation instead of raising an opaque error.
- Make `diagnose-pypi --strict` fail consistently for stale or unreachable
  mirrors and add regression coverage for the fallback path.

## v0.4.27

- Bound dependency-scan hashes for binary and undecodable manifests to 64 MB,
  preventing oversized lockfiles from triggering an unbounded full read.
- Record the hash bound in binary dependency evidence and add a regression test.

## v0.4.26

- Make the optional native macOS workflow install the built project through
  normal pip packaging and run a version smoke test before the test suite.
- Add a packaging regression assertion so the native workflow cannot silently
  return to editable installation.

## v0.4.25

- Expose the dependency-manifest file-count cap through `researchpack.toml`,
  `run` and `snapshot`, and record the selected limit in every run manifest.
- Install the package from its built project metadata in every Python 3.10–3.14
  CI matrix job so cross-version packaging failures cannot be hidden by an
  editable source checkout.
- Add regression coverage for deterministic dependency file-count truncation.

## v0.4.24

- Sort source-walker directories and filenames so source inventory caps retain
  the same files across repeated scans.
- Add a regression assertion for deterministic retention at the file-count cap.

## v0.4.23

- Bound source inventory records to 200,000 files by default so very large
  repositories cannot grow the in-memory inventory without limit.
- Add `source_inventory_max_files` to project configuration, CLI options and
  run evidence with an explicit cap record.

## v0.4.22

- Bound aggregate dependency-manifest sample memory to 64 MB by default and
  record an explicit audit entry when the size or file-count limit is reached.
- Add `dependency_scan_max_mb` to `researchpack.toml` and run configuration
  evidence so large repositories can raise or lower the limit deliberately.
- Keep dependency scanning deterministic by sorting directories and filenames.
- Add a manually triggered native macOS workflow using the `macos-14` runner.

## v0.4.21

- Redact Windows UNC, extended UNC, and drive-root paths even when they end in
  a trailing separator.
- Add a macOS-compatible shell CI job that runs reproduction scripts under bash
  and zsh on Ubuntu while hosted macOS capacity is unavailable.
- Extend shell regression coverage to both POSIX-compatible shells.

## v0.4.20

- Close the PyPI publication tag/version and metadata-check heredocs so every
  following release step runs as an independent shell step.
- Keep the release workflow warning-free and verify the corrected gate in CI.

## v0.4.19

- Redact and normalize Windows extended paths such as `\\?\C:` and `\\?\UNC:` in sanitized exports.
- Add regression coverage for extended UNC and device-style path variants.
- Keep the strict Python 3.10–3.14 Ubuntu/Windows gates usable while the hosted macOS runner is unavailable. POSIX/BSD script coverage remains in the regression suite.

## v0.4.18

- Redact Windows drive and UNC paths with repeated separators without leaving path tails behind.
- Preserve URL paths while covering both slash directions in sanitized text.

## v0.4.17

- Redact escaped quotes inside JSON/TOML/YAML secret values without leaving the value tail behind.
- Stream requirements files during dependency declaration parsing to keep memory usage bounded.

## v0.4.16

- Make POSIX reproduction scripts compatible with BSD/macOS `dirname` and add real shell execution coverage.
- Normalize `/usr/bin/env` interpreter commands and Windows paths using either slash direction.
- Include multi-language manifests in source inventories and skip generated/data trees during dependency-file scans.
- Keep binary lockfiles on the hash-audit path and bound dependency reads for predictable memory use.

## v0.4.15

- Bound dependency-manifest reads to 200,000 bytes so large multi-language lockfiles do not consume unbounded memory during snapshots.

## v0.4.14

- Mark `reproduce.sh` executable and normalize absolute POSIX and Windows interpreter paths for cross-host exports.
- Treat `.csproj`, `.sln`, Gradle, SBT, MSBuild, R project and related manifest files as text during sanitized exports.
- Add XML tag redaction for secret-like values in project files.
- Add quoting, executable-bit, cross-host path and XML sanitization regression tests.
- Make PowerShell, CMD and POSIX reproduction scripts executable with spaces, empty arguments and non-ASCII values.
- Preserve URLs and shell shebangs during path sanitization, redact quoted JSON/TOML keys, and audit binary lockfiles by hash.
- Bound dependency-file reads so large lockfiles are sampled without loading the whole file into memory.

## v0.4.13

- Keep Bun's binary `bun.lockb` lockfile byte-for-byte intact during sanitized exports and record it in the binary audit manifest.
- Add regression coverage for Bun lockfiles alongside MATLAB `.mlx` and model checkpoint preservation.

## v0.4.12

- Make Windows absolute paths portable during export and sanitization even when a package is reviewed on another host.
- Add `reproduce.cmd` alongside the POSIX shell and PowerShell scripts.
- Preserve common R, MATLAB, Julia, Rust, Go, Java, Node, .NET and native-build manifests and lock files.
- Capture safe `--version` output for recognized non-Python runtimes without executing arbitrary experiment binaries.
- Keep MATLAB `.mlx` containers byte-for-byte intact during sanitized exports.
- Use the available `macos-15-intel` GitHub runner label so macOS validation is not lost to the ARM runner capacity queue.

## v0.4.11

- Replace the artifact-download action in the PyPI verification job with the GitHub CLI, removing the remaining `Buffer()` deprecation warning from release logs.
- Add `sanitization_manifest.json` to sanitized exports. It records rewritten text files and binary or non-text files that were intentionally left byte-for-byte unchanged, with size and bounded SHA-256 evidence.
- Add regression coverage proving binary model files are preserved and auditable during sanitized exports.

## v0.4.10

- Move all GitHub Actions workflow pins to Node.js 24-compatible major releases.
- Treat Windows reparse points and directory junctions as symlink boundaries during project scans and exports.
- Run independent OSV dependency queries through a bounded worker pool and expose `--workers` for CI tuning.
- Redact sensitive JSON fields and command argument values during sanitized exports.
- Add regression tests for concurrent audit ordering, worker validation, reparse-safe walking and structured-data redaction.

## v0.4.9

- Expand OSV scanning to optional project dependencies and explicitly selected requirements files.
- Add an opt-in scan of installed transitive distributions.
- Add `export --sanitize` for local path and secret-like text redaction.
- Record skipped export files and reasons in `source_manifest.json`.

## v0.4.8

- Prevent exports written inside a project from recursively copying themselves.
- Reject an export target that would replace the project or an ancestor directory.
- Fix empty diagnostic environments so they do not unexpectedly inherit process settings.

## v0.4.7

- Retry transient PyPI JSON and simple-index failures with bounded backoff.
- Add a regression test for retry behavior so intermittent TLS or connection
  failures do not immediately abort mirror diagnostics.

## v0.4.6

Released 2026-12-27.

- Distinguished short-lived public PyPI JSON and simple-index propagation from a stale regional mirror.
- Added regression coverage for the public-index propagation state.

## v0.4.5

Released 2026-12-27.

- Added a repeatable OSV direct-dependency audit command with strict CI mode.
- Added `diagnose-pypi` to compare the effective pip index with public PyPI and identify stale mirrors.
- Added cross-platform regression tests and CI artifact reports for both diagnostics.

## v0.4.4

Released 2026-12-27.

- Retried the clean public-PyPI installation check during release workflows to tolerate short simple-index propagation delays after a successful upload.

## v0.4.3

Released 2026-12-27.

- Prevented source, dependency and artifact scans from following symbolic links into files outside the project root.
- Added a regression test for safe symlink handling on platforms that allow creating links.

## v0.4.2

Released 2026-12-27.

- Made the quick-start install command explicit about using the public PyPI index.
- Clarified that a stale mirror can silently select an older package version.

## v0.4.1

Released 2026-12-27.

- Added release preflight checks that require the Git tag and package version to match and the tag to be based on `main`.
- Added a post-publish PyPI verification step that checks public artifact names, sizes and SHA-256 digests.
- Added automatic attachment of those exact distributions to the matching GitHub Release.
- Documented recovery steps for stale private PyPI mirrors and clarified how to read historical CI runs.

## v0.4.0

Released 2026-12-27.

- Added a cross-platform CI matrix for Python 3.10–3.13 on Linux, Windows and macOS, plus package and wheel validation.
- Added explicit process-tree termination results to each timed-out run, including the method, signals and success confirmation.
- Added JSON manifest schema validation for current and legacy run records, exposed through the `validate` command and Dashboard.
- Hardened R and MATLAB hooks against unescaped paths and values, and ensured temporary file handles are closed.
- Added schema and termination status to reports, exports and Dashboard details.
- Added regression coverage for schema compatibility, validation, hook safety and timeout results.

## v0.3.1

Released 2026-12-26.

- Fixed `--include-data` export handling for common data and model directories.
- Preserved adjacent CLI flags when a sensitive option has no value.
- Captured the resolved experiment executable and used it for Python package inspection.
- Redacted credentials in dependency files, package-manager output and GPU command output.
- Added regression tests for export inclusion, command parsing, runtime resolution and dependency redaction.

## v0.3.0

Released 2026-12-26.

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
