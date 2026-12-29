from __future__ import annotations

from pathlib import Path
from typing import Any

from .utils import utc_now, write_json


def detect_language(command: list[str]) -> str:
    text = " ".join(command).lower()
    executable = Path(command[0]).name.lower() if command else ""
    if executable in {"r", "rscript", "r.exe", "rscript.exe"} or " rscript " in f" {text} ":
        return "r"
    if executable.startswith("matlab") or executable in {"octave", "octave-cli", "octave.exe", "octave-cli.exe"} or " matlab " in f" {text} ":
        return "matlab"
    if executable in {"python", "python3", "python.exe", "python3.exe"} or executable.startswith("python"):
        return "python"
    if executable in {"bash", "sh", "zsh", "fish", "cmd", "cmd.exe", "powershell", "pwsh", "pwsh.exe"}:
        return "shell"
    return "other"


def write_r_profile(run_dir: Path) -> Path:
    path = run_dir / "researchpack_profile.R"
    path.write_text(r'''# Research Repro Pack R runtime profile
.researchpack_run_dir <- Sys.getenv("RESEARCHPACK_RUN_DIR", unset = "")
.researchpack_original_profile <- Sys.getenv("RESEARCHPACK_ORIGINAL_R_PROFILE_USER", unset = "")
if (nzchar(.researchpack_original_profile) && file.exists(.researchpack_original_profile)) {
  base::source(.researchpack_original_profile)
}
.researchpack_escape <- function(x) {
  x <- as.character(x)
  x <- gsub("\\\\", "\\\\\\\\", x)
  x <- gsub('"', '\\\\"', x, fixed = TRUE)
  x <- gsub("\\r", "\\\\r", x, fixed = TRUE)
  x <- gsub("\\n", "\\\\n", x, fixed = TRUE)
  gsub("\\t", "\\\\t", x, fixed = TRUE)
}
.researchpack_emit <- function(event, path = "", mode = "", api = "R", reads = FALSE, writes = FALSE) {
  if (!nzchar(.researchpack_run_dir)) return(invisible(NULL))
  target <- file.path(.researchpack_run_dir, "runtime_events.jsonl")
  reads_value <- if (isTRUE(reads)) "true" else "false"
  writes_value <- if (isTRUE(writes)) "true" else "false"
  line <- sprintf('{"time":"%s","pid":%s,"event":"%s","path":"%s","mode":"%s","api":"%s","reads":%s,"writes":%s}',
                  .researchpack_escape(format(Sys.time(), tz = "UTC", usetz = TRUE)),
                  Sys.getpid(), .researchpack_escape(event), .researchpack_escape(path),
                  .researchpack_escape(mode), .researchpack_escape(api), reads_value, writes_value)
  con <- NULL
  tryCatch({
    con <- base::file(target, open = "a")
    base::writeLines(line, con)
  }, finally = {
    if (!is.null(con)) base::close(con)
  })
  invisible(NULL)
}
.researchpack_log <- function(path, mode = "r", api = "R") {
  if (length(path) && nzchar(as.character(path)[1])) {
    resolved <- normalizePath(path[1], winslash = "/", mustWork = FALSE)
    mode_text <- tolower(as.character(mode)[1])
    reads <- grepl("r|\\+", mode_text)
    writes <- grepl("w|a|\\+", mode_text)
    .researchpack_emit("file_access", path = resolved, mode = mode, api = api, reads = reads, writes = writes)
  }
}
.researchpack_emit("process_start", path = getwd(), mode = "", api = "R")

# These wrappers preserve the regular R functions while recording common data APIs.
file <- function(description = "", open = "", ...) {
  .researchpack_log(description, open, "R:file")
  base::file(description, open = open, ...)
}
read.csv <- function(file, ...) {
  .researchpack_log(file, "r", "R:read.csv")
  utils::read.csv(file, ...)
}
read.delim <- function(file, ...) {
  .researchpack_log(file, "r", "R:read.delim")
  utils::read.delim(file, ...)
}
readRDS <- function(file, ...) {
  .researchpack_log(file, "r", "R:readRDS")
  base::readRDS(file, ...)
}
load <- function(file, ...) {
  .researchpack_log(file, "r", "R:load")
  base::load(file, ...)
}
source <- function(file, ...) {
  .researchpack_log(file, "r", "R:source")
  base::source(file, ...)
}
write.csv <- function(x, file = "", ...) {
  .researchpack_log(file, "w", "R:write.csv")
  utils::write.csv(x, file = file, ...)
}
saveRDS <- function(object, file = "", ...) {
  .researchpack_log(file, "w", "R:saveRDS")
  base::saveRDS(object, file = file, ...)
}
''', encoding="utf-8")
    return path


def write_matlab_hooks(run_dir: Path) -> dict[str, Path]:
    startup = run_dir / "startup.m"
    logger = run_dir / "researchpack_log_file.m"
    fopen = run_dir / "fopen.m"
    startup.write_text(r'''% Research Repro Pack MATLAB startup hook
run_dir = getenv('RESEARCHPACK_RUN_DIR');
if ~isempty(run_dir)
    target = fullfile(run_dir, 'runtime_events.jsonl');
    fid = builtin('fopen', target, 'a');
    if fid >= 0
        pid_value = 0;
        try
            pid_value = feature('getpid');
        catch
        end
        safe_pwd = strrep(pwd, '\', '\\');
        safe_pwd = strrep(safe_pwd, '"', '\\"');
        fprintf(fid, '{"time":"%s","pid":%d,"event":"process_start","path":"%s","mode":"","api":"MATLAB","reads":false,"writes":false}\n', datestr(now, 31), pid_value, safe_pwd);
        builtin('fclose', fid);
    end
end
clear run_dir target fid
''', encoding="utf-8")
    logger.write_text(r'''function researchpack_log_file(path_value, mode_value)
% Record a MATLAB file operation without requiring a toolbox.
run_dir = getenv('RESEARCHPACK_RUN_DIR');
if isempty(run_dir) || nargin < 1 || isempty(path_value)
    return
end
if nargin < 2
    mode_value = 'r';
end
target = fullfile(run_dir, 'runtime_events.jsonl');
fid = builtin('fopen', target, 'a');
if fid >= 0
    path_text = char(path_value);
    absolute_windows = ispc && ~isempty(regexp(path_text, '^[A-Za-z]:[\\/]', 'once'));
    if ~absolute_windows && ~startsWith(path_text, filesep)
        path_text = fullfile(pwd, path_text);
    end
    matlab_root = matlabroot;
    if ~isempty(matlab_root) && strncmpi(path_text, matlab_root, length(matlab_root))
        builtin('fclose', fid);
        return
    end
    safe_path = strrep(path_text, '\', '\\');
    safe_path = strrep(safe_path, '"', '\\"');
    safe_mode = strrep(char(mode_value), '\', '\\');
    safe_mode = strrep(safe_mode, '"', '\\"');
    reads_value = ~isempty(regexp(lower(char(mode_value)), 'r|\\+', 'once'));
    writes_value = ~isempty(regexp(lower(char(mode_value)), 'w|a|\\+', 'once'));
    reads_text = 'false';
    writes_text = 'false';
    if reads_value, reads_text = 'true'; end
    if writes_value, writes_text = 'true'; end
    pid_value = 0;
    try
        pid_value = feature('getpid');
    catch
    end
    fprintf(fid, '{"time":"%s","pid":%d,"event":"file_access","path":"%s","mode":"%s","api":"MATLAB:fopen","reads":%s,"writes":%s}\n', datestr(now, 31), pid_value, safe_path, safe_mode, reads_text, writes_text);
    builtin('fclose', fid);
end
end
''', encoding="utf-8")
    fopen.write_text(r'''function varargout = fopen(varargin)
% Shadow the built-in fopen only to record the requested path.
if nargin >= 1
    mode_value = 'r';
    if nargin >= 2
        mode_value = varargin{2};
    end
    try
        researchpack_log_file(varargin{1}, mode_value);
    catch
        % Logging must never break the user's MATLAB program.
    end
end
[varargout{1:nargout}] = builtin('fopen', varargin{:});
end
''', encoding="utf-8")
    return {"startup": startup, "logger": logger, "fopen": fopen}


def prepare_language_hooks(run_dir: Path, command: list[str]) -> dict[str, Any]:
    language = detect_language(command)
    result: dict[str, Any] = {"language": language, "enabled": False, "files": [], "warnings": []}
    if language == "r":
        profile = write_r_profile(run_dir)
        result.update({"enabled": True, "files": [str(profile)], "profile": str(profile), "warnings": ["R --vanilla or startup policy can bypass the profile hook."]})
    elif language == "matlab":
        hooks = write_matlab_hooks(run_dir)
        result.update({"enabled": True, "files": [str(path) for path in hooks.values()], "startup": str(hooks["startup"]), "warnings": ["MATLAB or Octave startup loading depends on the invocation mode. The command and recent output files remain the fallback evidence."]})
    elif language in {"shell", "other"}:
        result["warnings"] = ["No language-specific hook was installed. Use --native-trace on Linux when available."]
    else:
        result["warnings"] = []
    write_json(run_dir / "language_hooks.json", {"captured_at": utc_now(), **result})
    return result
