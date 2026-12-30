# Research Repro Pack

[![CI](https://github.com/wu-make/research-repro-pack/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/wu-make/research-repro-pack/actions/workflows/ci.yml?query=branch%3Amain)
[![PyPI](https://img.shields.io/pypi/v/research-repro-pack.svg)](https://pypi.org/project/research-repro-pack/)
[![Python](https://img.shields.io/pypi/pyversions/research-repro-pack.svg)](https://pypi.org/project/research-repro-pack/)

**Capture what actually ran. Keep the evidence.**

Research Repro Pack is a small, local-first command-line tool for turning one experiment run into an auditable reproduction package. It records the command, Python and package environment, Git state, files actually opened by the process, command-line parameters, generated artifacts, and hashes that let a collaborator check whether the inputs match.

It is designed for ordinary research repositories, including projects that were never written with an experiment tracker in mind.

## Why this exists

After a project has grown, a README and a final figure rarely answer the questions that matter most:

- Which dataset and configuration did this result use?
- Was the working tree already modified?
- Which checkpoint or weights file was opened at runtime?
- What command and arguments produced the artifact?
- Can another person check that the inputs are the same?

This tool collects evidence around an existing command. It does not require a hosted service, a database account, or a rewrite of the training code.

## Quick start

Install the latest published release from PyPI with:

```bash
python -m pip install --index-url https://pypi.org/simple research-repro-pack
```

Verify the command is available:

```bash
researchpack --version
```

For a source checkout, install the local project with:

```bash
python -m pip install .
```

The v0.4.56 source archive is also installable directly from GitHub when PyPI is
unavailable:

```bash
python -m pip install https://github.com/wu-make/research-repro-pack/archive/refs/tags/v0.4.56.zip
```

If `pip` is configured to use a private or regional mirror, a newly published
version may be absent or an older version may be selected while that mirror
synchronizes. Check the selected index and retry against the public index when
needed:

```bash
python -m pip index versions research-repro-pack
python -m pip install --no-cache-dir --index-url https://pypi.org/simple research-repro-pack
```

The package cannot control a mirror's cache or synchronization schedule. The
public PyPI index is the release source of record.

For a machine-level diagnosis, compare the configured index with public PyPI:

```bash
researchpack diagnose-pypi --json
```

The report lists the effective index, latest versions seen by each index and a
safe public-index installation command. Add `--strict` in automation when a
stale mirror should fail the check.

For an installation that checks a configured mirror before invoking pip, use the
built-in wrapper. If the mirror is behind public PyPI or unreachable, the
wrapper sends the install directly to public PyPI. It also retries public PyPI
after an ordinary mirror install error. It passes `--no-cache-dir` so a cached
wheel cannot make a stale mirror appear current. Package names are preflighted
when they
are written directly on the command line or inside `-r` requirements and `-c`
constraints files, including bounded nested includes:

```bash
python -m researchpack pip-install -- research-repro-pack
```

Use `--no-fallback` when a private index is mandatory.

Run the dependency security scan against the project's direct dependencies:

```bash
researchpack audit-dependencies --project . --strict --json
```

The scanner uses the OSV public API, records the queried dependency versions and
fails on advisories or unavailable security queries. Optional dependencies in
`pyproject.toml` are included automatically. Extra requirement files can be
selected explicitly, and `--include-installed` adds the current environment's
transitive distributions:

```bash
researchpack audit-dependencies --project . --dependency-file requirements-dev.txt --include-installed --workers 8 --strict --json
```

Independent OSV requests use a bounded worker pool with four workers by default.
Set `--workers 1` for strictly serial diagnostics or increase it modestly for a
large installed environment. It has no extra runtime dependency, so the same
command can be used locally and in CI.

Then run an experiment through the wrapper:

```bash
python -m researchpack run --project . -- python train.py --config configs/base.yaml
```

On Windows PowerShell the command is the same:

```powershell
python -m researchpack run --project . -- python train.py --config configs/base.yaml
```

The result is stored under `.researchpack/runs/<run-id>/` and includes:

```text
run.json              status, command, timing and warnings
environment.json      Python, packages, Git, hardware and dependency files
data_usage.json       files observed during execution and role hints
parameters.json       argparse and explicit parameter events
artifacts.json        files created or changed around the run
report.html           readable audit report
stdout.log            captured standard output
stderr.log            captured standard error
runtime_events.jsonl  low-level runtime evidence
language_hooks.json   R or MATLAB hook details and inspectable hook source
```

## Common commands

```bash
# Run and record an experiment
python -m researchpack run --project ./my-project -- python train.py --epochs 20

# Add an environment variable without exposing its value in the manifest
python -m researchpack run --project . --env CUDA_VISIBLE_DEVICES=0 -- python train.py

# On Linux, add strace evidence for a non-Python command when strace is installed
python -m researchpack run --project . --native-trace -- Rscript analysis.R

# See recorded runs
python -m researchpack list --project ./my-project

# Open the local dashboard at http://127.0.0.1:8765
python -m researchpack dashboard --project ./my-project

# Export a shareable package. Data and model files are omitted by default.
python -m researchpack export --project ./my-project --run RUN_ID --out ./repro_package

# Export source and data files explicitly when policy allows it
python -m researchpack export --project ./my-project --run RUN_ID --out ./repro_package --include-data --zip

# Create a sharing-oriented export with local paths and secret-like text redacted
python -m researchpack export --project ./my-project --run RUN_ID --out ./sanitized_package --sanitize

# Scan source and dependency files without running anything
python -m researchpack snapshot --project ./my-project --out snapshot.json

# Validate a recorded run manifest before sharing it
python -m researchpack validate --project ./my-project --run RUN_ID
```

## What v0.4.0 and v0.4.1 add

The package is still local-first, with a few safeguards that make a captured
run easier to review and share. Every new manifest carries a checked schema
version. A timed-out command records how its process tree was terminated and
whether the operating system confirmed that it exited. The same status is
visible in the report, export README and Dashboard. CI exercises the package
on Ubuntu and Windows across Python 3.10–3.14, while portable POSIX/BSD shell
behavior is covered by the script regression. The optional native macOS
workflow runs on `macos-15-intel` with Python 3.11. The R and MATLAB hooks
escape values before writing JSONL evidence, record read/write direction and
close temporary files reliably.

The repository also includes a manually triggered `macos-native` workflow on
`macos-15-intel`. It runs the full smoke suite on Python 3.11 using one real
Intel macOS runner. The required Ubuntu/Windows matrix covers Python 3.10–3.14,
while the single native job avoids the ARM and multi-runner allocation
cancellations seen in the v0.4.29 audit. The workflow remains independent from
the required release gate.

## Project configuration

Create a local configuration file once and let the wrapper reuse safe defaults:

```bash
python -m researchpack init --project ./my-project
```

The generated `researchpack.toml` can set the recording store, hash limit,
dependency-manifest sample memory, native tracing, timeout and project-specific
secret names:

```toml
[run]
store = ".researchpack"
include_source = true
include_data = false
native_trace = false
max_hash_mb = 1024
dependency_scan_max_mb = 64
dependency_scan_max_files = 10000
source_inventory_max_files = 200000
timeout_seconds = 3600
redact_names = ["wandb", "internal_key"]
```

Command-line options override the corresponding project defaults. A one-off
timeout can be supplied with `--timeout 3600`.

Dependency manifests are sampled at most 200 KB per file, 64 MB in aggregate,
and 10,000 files by default. Binary or undecodable manifests use a bounded
64 MB hash read. If a project exceeds a configured scan limit, the evidence
contains an explicit skipped-scan record. Adjust
`dependency_scan_max_mb` or `dependency_scan_max_files` when a larger audit is
required.

Source inventory records are capped at 200,000 files by default. The cap is
recorded in the run evidence and can be adjusted with
`source_inventory_max_files` or `--source-inventory-max-files`.
The standalone `snapshot` command applies the same default cap and writes a
`<snapshot>` audit record when it stops at the limit.

The Dashboard paginates run lists and large evidence arrays. Its API accepts
`limit` and `offset` query parameters and caps a page at 200 records. Evidence
arrays are read incrementally, so opening a page does not load a whole multi-GB
JSON evidence file into memory.

The recorder redacts values following common secret-like flags such as
`--token`, `--password`, and `--api-key`. Environment variables with secret-like
names are redacted as well, including known values in captured standard output
and error. Credentials in dependency files, package-manager output and common
URL forms are redacted as well. Secrets loaded from files or constructed at
runtime may still be printed by a program, so review output logs before sharing.

## What is detected automatically

For Python processes, the runtime hook observes file openings, subprocess commands, `argparse` results, and files written during the run. It also records the resolved experiment executable, package information from that Python interpreter, optional Conda export, Git commit and dirty state, GPU information when `nvidia-smi` is available, and dependency files such as `pyproject.toml`, `researchpack.toml` or `requirements.txt`.

R commands receive a temporary `R_PROFILE_USER` profile that records common `read.csv`, `read.delim`, `readRDS`, `load`, `source`, `write.csv`, and `saveRDS` calls. MATLAB commands receive a temporary startup path and an `fopen` wrapper. Both hooks write JSONL evidence inside the run directory and never change the project source. The manifest records when a runtime bypasses its hook, such as `R --vanilla` or a MATLAB invocation that skips startup files.
The required Ubuntu CI installs real R and GNU Octave to exercise the R hook and the MATLAB-compatible hook path. Proprietary MATLAB itself remains an optional environment-specific validation because GitHub-hosted runners do not include it.

For shell and other native commands, the command, process start, standard output, generated files, and environment remain available. On Linux, `--native-trace` adds `strace` file-open evidence when `strace` is installed. If it is unavailable, the run stays valid and includes a warning explaining the limitation.

Exports preserve common multi-language project manifests, including `CMakeLists.txt`, Cargo and Go lock files, Maven and Gradle files, R `DESCRIPTION`/`renv.lock`, Julia manifests, Node lock files and .NET project files. They include `reproduce.sh`, `reproduce.ps1` and `reproduce.cmd` so the same package has a native entry point on Unix shells, PowerShell and Windows Command Prompt. The generated scripts preserve quoted, empty and non-ASCII arguments. Binary source containers such as MATLAB `.mlx` files and binary lockfiles are copied without text rewriting.

## Local dashboard

The dashboard is a dependency-free local web view over `.researchpack/runs/`. It shows run status, language, timing, data candidates, observed inputs, artifacts, warnings, and links to each HTML report. It binds to `127.0.0.1` by default and reads the existing JSON evidence without uploading it anywhere.

```bash
python -m researchpack dashboard --project ./my-project --port 8765
python -m researchpack dashboard --project ./my-project --open
```

The server is intentionally simple. Stop it with `Ctrl+C`. Use `--host 0.0.0.0` only on a trusted network because the dashboard exposes local project metadata.

### Dashboard walkthrough

Run one or more experiments first, then start the dashboard from the project root:

```bash
python -m researchpack run --project ./my-project -- python train.py --config configs/base.yaml
python -m researchpack dashboard --project ./my-project --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/`. Select a run to inspect its command, language, observed inputs, artifacts, warnings, and HTML report. The server reads `.researchpack/runs/` directly and does not upload project files.

## R example

Run an R script through the wrapper. The temporary profile records common base R file APIs and is saved with the run evidence:

```bash
python -m researchpack run --project ./r-project -- Rscript analysis.R
```

For example, `analysis.R` can use ordinary relative paths:

```r
data <- read.csv("data/train.csv")
fit <- lm(target ~ feature, data = data)
write.csv(data.frame(prediction = predict(fit)), "outputs/predictions.csv", row.names = FALSE)
```

Avoid `Rscript --vanilla` when you want the profile hook. If a project requires that mode, the command, environment, outputs, and limitation warning are still recorded.

## MATLAB example

Run a batch MATLAB entry point from the project directory:

```bash
python -m researchpack run --project ./matlab-project -- matlab -batch "run('analysis.m')"
```

On Windows, use the full executable path when MATLAB is not on `PATH`:

```powershell
python -m researchpack run --project . -- "C:\Program Files\MATLAB\R2022a\bin\matlab.exe" -batch "run('analysis.m')"
```

The generated startup and `fopen` hook files are kept in the run directory and copied into an export package for review. For `matlab -batch`, the recorder safely bootstraps the project directory and hook after MATLAB initialization, avoiding startup-time shadowing of MATLAB internals. Other invocation modes retain the command and standard output as fallback evidence.

Paths containing `train`, `val`, `test`, `dataset`, `config`, `checkpoint`, `weights`, or `model` receive a role hint. These are review hints based on names. They are deliberately labelled as candidates instead of being presented as ground truth.

Native programs and custom loaders may not pass through Python's file APIs. For those cases, the manifest records the command and known outputs, while the report warns that file observation is incomplete.

## Optional explicit records

Code that can be edited may add precise records without coupling itself to a tracking server:

```python
from researchpack import record_dataset, record_metric, record_param

record_dataset("data/train", role="training", split="train")
record_param("seed", 42)
record_metric("val_f1", 0.91, step=20, split="validation")
```

These calls are no-ops when the script is run normally outside Research Repro Pack.

## Safety and privacy

- Processing is local by default.
- Secret-like environment variables are redacted in the manifest.
- Source is copied into an export package only when requested by the export command.
- Data and model files are not copied by default.
- File hashes and absolute paths can still reveal sensitive information. Review `report.html` and the JSON files before sharing.
- `export --sanitize` replaces recorded local and external paths with placeholders, redacts secret-like fields in copied text, and keeps a `skipped_files` audit list in `source_manifest.json`.
- Sanitized exports also include `sanitization_manifest.json`. Text and structured files that were rewritten are listed separately from binary or other non-text files that were left byte-for-byte unchanged, with size and SHA-256 evidence for review.
- A package is evidence for reproduction. It does not prove that an experiment is scientifically valid or that every native loader was observed.

## Test with the included suite

```bash
python -m unittest discover -s tests -v
```

The test suite uses temporary projects and does not write into a user's research repository.

## Project status

The latest PyPI release is `v0.4.56`. It hardens PyPI version diagnostics and Dashboard file-size boundaries,
rejects symlinked or junctioned run directories and evidence files that resolve
outside the local store, and retains the cross-platform path handling,
adds native Windows reproduction scripts, captures safe non-Python toolchain
versions, preserves common multi-language manifests, enables direct POSIX
reproduction scripts, and sanitizes XML project secrets. It also preserves
Bun binary lockfiles during sanitized exports, alongside the
`Buffer()`-free release verification and auditable binary-file boundary from
v0.4.11, together with the bounded parallel OSV queries,
Windows reparse-point protection, and deeper structured-data redaction on top of
the v0.4.9 dependency and sanitized-export features. Project scans and exports
skip symbolic links and junctions outside the project. It retains
the v0.4.2 explicit public-index install guidance, v0.4.1 release preflight and
public-artifact verification, and v0.4.0 cross-platform validation. The mirror
diagnostic distinguishes a stale regional mirror from short-lived public-index
propagation. Release installation verification retries while the public PyPI
simple index propagates.
Native runtime coverage remains observational.
Review warnings before treating a run as fully reproducible.

GitHub Actions keeps completed runs for superseded commits. Those historical
runs are useful audit records and do not represent the current `main` branch or
release tag. For release status, use the latest successful run attached to the
current tag or the release publication check.

## Topics

`reproducible-research` · `experiment-tracking` · `data-provenance` · `scientific-computing` · `research-software` · `machine-learning` · `audit-trail` · `experiment-management`
