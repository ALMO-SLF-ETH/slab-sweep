"""Run a single model run, per the process contract or through an in-process adapter.

:func:`run_one` is the engine's boundary with a model. It uses the run's directory
(``runspec.output_dir``) as the working directory and writes ``runspec.json`` there. Then:

* a model with an ``[invocation]`` is spawned as a process that reads the run spec, reports
  progress on stdout and writes ``result.json`` itself;
* a model with an ``[adapter]`` has its Python adapter called in this process: the adapter
  prepares the run, the engine starts the model's binary and logs its output, and the adapter
  turns the outcome into the result, which the engine writes to ``result.json``.

Either way the manifest timeout and cancellation are enforced, and if no valid result comes back
(a crash, a timeout, a non-conforming model or adapter), a failure :class:`RunResult` is
synthesised, so callers always get a terminal outcome.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from slab_sweep.contracts.adapter import AdapterError, Launch
from slab_sweep.contracts.manifest import ModelManifest
from slab_sweep.contracts.process import (
    CANCEL_ENV,
    CANCEL_FILENAME,
    RESULT_FILENAME,
    RUNSPEC_FILENAME,
    ProgressEvent,
    build_argv,
    parse_progress_line,
)
from slab_sweep.contracts.result import RunResult
from slab_sweep.contracts.runspec import RunSpec
from slab_sweep.provenance import engine_provenance
from slab_sweep.run.adapter_loader import LoadedAdapter, load_adapter

#: Called with each progress event parsed from the model's stdout.
ProgressCallback = Callable[[ProgressEvent], None]

#: Per-run record of the code that produced it (engine + tools + model), written beside result.json.
PROVENANCE_FILENAME = "provenance.json"

#: How many trailing log lines to keep for a failure message.
_LOG_TAIL = 20

#: Grace period after raising the cancel sentinel before the process tree is hard-killed. Long
#: enough for a cooperating model to stop cleanly and write a final log note; a model that does
#: not cooperate is killed after it.
_CANCEL_GRACE_S = 5.0

#: On Windows, suppress the console window a GUI host (e.g. QGIS) would otherwise flash when
#: spawning a console subprocess. The flag does not exist on other platforms (0 = no-op).
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _no_window_kwargs() -> dict[str, Any]:
    """Popen kwargs that keep a console subprocess windowless on Windows (no-op elsewhere)."""
    kwargs: dict[str, Any] = {"creationflags": _CREATE_NO_WINDOW}
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = startupinfo
    return kwargs


def _spawn_kwargs() -> dict[str, Any]:
    """Popen kwargs for spawning a model so its whole tree can be killed later.

    On POSIX the child starts its own session, making it a process-group leader, so a single
    ``killpg`` takes down the model *and* anything it spawns (e.g. an adapter that runs the real
    binary). On Windows ``taskkill /T`` walks the PID tree instead, so nothing extra is needed
    there. Keeps the windowless console flags either way.
    """
    kwargs = _no_window_kwargs()
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    return kwargs


def _terminate_tree(proc: subprocess.Popen[str]) -> None:
    """Kill ``proc`` and every descendant it spawned.

    Models may be launched through a thin launcher (e.g. a Python script) that itself spawns the
    real binary. Killing only the direct child would orphan that
    grandchild, which keeps running to completion -- producing outputs and holding the stdout
    pipe open. Killing the whole tree stops the actual computation.
    """
    if proc.poll() is not None:
        return  # already gone
    if sys.platform == "win32":
        # /T terminates the tree rooted at the PID, /F forces it. Fall back to a direct kill.
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                **_no_window_kwargs(),
            )
            return
        except Exception:
            proc.kill()
            return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        proc.kill()


def run_one(
    manifest: ModelManifest,
    runspec: RunSpec,
    *,
    on_progress: ProgressCallback | None = None,
    env: Mapping[str, str] | None = None,
    substitutions: Mapping[str, str] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    tool_versions: Mapping[str, Mapping[str, Any]] | None = None,
) -> RunResult:
    """Execute one run and return its result.

    The run's directory is ``runspec.output_dir``; it is created if needed. ``env``, if given,
    replaces the child environment (default: inherit the parent's). For a model with an
    ``[adapter]`` it is the environment handed to the adapter's ``prepare``, which returns the
    binary's; ``substitutions`` and ``[invocation]`` placeholders then do not apply.

    Invocation placeholders resolved by default: ``{runspec}``, ``{rundir}``, ``{outdir}``,
    ``{python}`` (the interpreter running the engine), and the manifest placeholders
    ``{model_dir}`` (the folder holding ``model.toml``) and ``{exe}`` (``.exe`` on Windows, else
    empty). ``substitutions`` adds or overrides these -- e.g. a QGIS client passing the QGIS
    interpreter as ``{python}``.

    ``[invocation].pythonpath`` entries are prepended to the child's ``PYTHONPATH``. Runtime
    settings the manifest gives a ``default`` are set in the child environment from that
    default unless ``env`` already holds a non-empty value for them.

    ``cancel_check``, if given, is polled while the model runs; as soon as it returns True the
    model process is killed and a ``cancelled``-flagged failure result is returned. A GUI host
    can pass e.g. a task's ``isCanceled`` so a Stop button terminates the actual subprocess.

    ``tool_versions`` maps a label (e.g. ``"gui"``) to a provenance record for a client that drove
    this run; together with the engine's own version and the model's (from ``result.json``) they
    are written to ``provenance.json`` in the run folder, so each result records the code that
    produced it.
    """
    # Already cancelled before we start? Don't spawn anything. This is what lets a future sweep
    # stop: cancelling the batch means every still-queued run returns here at once, untouched,
    # instead of each starting its model only to be killed.
    if cancel_check is not None and cancel_check():
        return RunResult.failure(runspec.run_id, error="cancelled by user", duration_s=0.0)

    # The model runs inside the run folder, so every path it is given must be absolute.
    runspec = _with_absolute_paths(runspec)
    run_dir = Path(runspec.output_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    runspec_path = run_dir / RUNSPEC_FILENAME
    runspec.write(runspec_path)

    child_env = dict(env) if env is not None else dict(os.environ)
    for var, value in manifest.runtime_defaults().items():
        if not child_env.get(var):
            child_env[var] = value

    if manifest.adapter is not None:
        return _run_with_adapter(
            manifest,
            runspec,
            runspec_path,
            env=child_env,
            on_progress=on_progress,
            cancel_check=cancel_check,
            tool_versions=tool_versions,
        )
    assert manifest.invocation is not None  # a manifest has exactly one of the two

    resolved = {
        **manifest.placeholder_values(),
        "runspec": str(runspec_path),
        "rundir": str(run_dir),
        "outdir": str(run_dir),
        "python": sys.executable,
    }
    if substitutions:
        resolved.update(substitutions)
    argv = build_argv(manifest.invocation, resolved)

    # Cooperative-cancel sentinel (see the process contract): advertise its path to the model and
    # make sure no stale one is left over from a previous run of this directory.
    cancel_file = run_dir / CANCEL_FILENAME
    cancel_file.unlink(missing_ok=True)
    extra_path = manifest.resolved_pythonpath()
    if extra_path:
        inherited = child_env.get("PYTHONPATH", "")
        child_env["PYTHONPATH"] = os.pathsep.join(
            [*extra_path, *([inherited] if inherited else [])]
        )
    child_env[CANCEL_ENV] = str(cancel_file)

    started = time.monotonic()
    log_lines, timed_out, cancelled, exit_code = _spawn_and_collect(
        argv,
        cwd=run_dir,
        env=child_env,
        timeout_s=manifest.timeout_s,
        on_progress=on_progress,
        cancel_check=cancel_check,
        cancel_file=cancel_file,
    )
    duration = time.monotonic() - started
    log_tail = "\n".join(log_lines[-_LOG_TAIL:])

    # Record what produced this run (engine + any client tools + the model's own provenance from
    # result.json), whatever the outcome -- an executed run folder should explain its origin.
    _write_provenance(run_dir, tool_versions, manifest, runspec_path)

    if cancelled:
        # A cancel takes precedence over any other outcome: the process was killed on request.
        return RunResult.failure(
            runspec.run_id,
            error="cancelled by user",
            message=log_tail,
            duration_s=duration,
        )
    if timed_out:
        return RunResult.failure(
            runspec.run_id,
            error=f"timed out after {manifest.timeout_s}s",
            message=log_tail,
            duration_s=duration,
        )

    result_path = run_dir / RESULT_FILENAME
    if not result_path.exists():
        return RunResult.failure(
            runspec.run_id,
            error=f"model exited with code {exit_code} without writing {RESULT_FILENAME}",
            message=log_tail,
            duration_s=duration,
        )
    try:
        return RunResult.read(result_path)
    except Exception as exc:
        return RunResult.failure(
            runspec.run_id,
            error=f"invalid {RESULT_FILENAME}: {exc}",
            message=log_tail,
            duration_s=duration,
        )


def _run_with_adapter(
    manifest: ModelManifest,
    runspec: RunSpec,
    runspec_path: Path,
    *,
    env: dict[str, str],
    on_progress: ProgressCallback | None,
    cancel_check: Callable[[], bool] | None,
    tool_versions: Mapping[str, Mapping[str, Any]] | None,
) -> RunResult:
    """Run a model with an ``[adapter]``: prepare, start the binary, finish (see the module doc).

    Whatever happens -- the adapter fails to load, rejects the run, raises, or returns something
    invalid; the binary cannot start, crashes, times out or is cancelled -- the run folder gets a
    ``result.json`` and a ``provenance.json``, and a :class:`RunResult` is returned. Nothing the
    adapter does raises out of here.
    """
    started = time.monotonic()
    run_dir = Path(runspec.output_dir)
    run_id = runspec.run_id
    timeout_s = manifest.timeout_s

    def done(data: dict[str, Any]) -> RunResult:
        data["duration_s"] = time.monotonic() - started
        with contextlib.suppress(OSError):
            (run_dir / RESULT_FILENAME).write_text(json.dumps(data, indent=2), encoding="utf-8")
        provenance = data.get("provenance")
        _write_provenance(
            run_dir,
            tool_versions,
            manifest,
            runspec_path,
            model=provenance if isinstance(provenance, Mapping) else None,
        )
        return RunResult.from_dict(data)

    def failed(error: str, message: str = "") -> RunResult:
        return done(RunResult.failure(run_id, error=error, message=message).to_dict())

    # The run spec exactly as written to runspec.json (with the inputs' digests).
    try:
        spec = json.loads(runspec_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return failed(f"cannot read back {RUNSPEC_FILENAME}: {exc}")

    try:
        adapter = load_adapter(manifest)
    except AdapterError as exc:
        return failed(str(exc))

    try:
        launch = Launch.from_mapping(adapter.prepare(spec, str(run_dir), dict(env)))
    except ValueError as exc:  # a problem with the run the user can fix (the adapter's message)
        return failed(str(exc))
    except Exception as exc:
        return failed(_adapter_fault(manifest, "preparing the run", exc), traceback.format_exc())

    log_path = run_dir / launch.log
    tail: deque[str] = deque(maxlen=_LOG_TAIL)
    try:
        timed_out, cancelled, exit_code = _stream_logged(
            launch,
            run_dir=run_dir,
            log_path=log_path,
            model=manifest.name,
            adapter=adapter,
            tail=tail,
            timeout_s=timeout_s,
            on_progress=on_progress,
            cancel_check=cancel_check,
        )
    except OSError as exc:  # the binary could not be started, or its log not written
        return failed(f"cannot run {launch.argv[0]}: {exc}")

    stopped = (
        "cancelled by user" if cancelled else f"timed out after {timeout_s}s" if timed_out else None
    )
    try:
        data = adapter.finish(spec, str(run_dir), exit_code, str(log_path), stopped)
        if not isinstance(data, Mapping):
            raise AdapterError(f"finish must return a mapping, not {type(data).__name__}")
        data = dict(data)
        RunResult.from_dict(data)  # validate before writing it
    except Exception as exc:
        data = RunResult.failure(
            run_id,
            error=_adapter_fault(manifest, "collecting the results", exc),
            message="\n".join([*tail, "", traceback.format_exc()]),
        ).to_dict()
    if stopped is not None:
        # The engine stopped the binary: that is the outcome, whatever the adapter made of it.
        data.update(status="failed", error=stopped)
    result = done(data)
    if result.ok and on_progress is not None:
        on_progress(ProgressEvent(1.0, "done"))
    return result


def _adapter_fault(manifest: ModelManifest, stage: str, exc: BaseException) -> str:
    """The error message for an adapter that raised unexpectedly (a bug, not a user error)."""
    return (
        f"the adapter of model {manifest.name!r} {manifest.version} failed while {stage}: "
        f"{type(exc).__name__}: {exc}"
    )


def _stream_logged(
    launch: Launch,
    *,
    run_dir: Path,
    log_path: Path,
    model: str,
    adapter: LoadedAdapter,
    tail: deque[str],
    timeout_s: float | None,
    on_progress: ProgressCallback | None,
    cancel_check: Callable[[], bool] | None,
) -> tuple[bool, bool, int]:
    """Start the binary of an ``[adapter]`` model and write its output to ``log_path``.

    Every line is stamped with the local date and time and flushed at once, so a run that is
    stopped or crashes still leaves its log; the log opens and closes with a start and end
    marker and notes a stop. Each line also goes to the adapter's ``progress`` (an error there
    only loses that progress report) and into ``tail``, for a failure message.
    """
    with open(log_path, "w", encoding="utf-8") as log:

        def write(text: str) -> None:
            log.write(f"{_timestamp()} {text}\n")
            log.flush()

        def on_line(line: str) -> None:
            write(line)
            tail.append(line)
            if on_progress is None:
                return
            try:
                value = adapter.progress(line)
            except Exception:
                return
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                on_progress(ProgressEvent(max(0.0, min(1.0, float(value))), line))

        write(f"=== {model} run started: {' '.join(launch.argv)} ===")
        if on_progress is not None:
            on_progress(ProgressEvent(0.0, f"starting {model}"))
        try:
            timed_out, cancelled, exit_code = _stream_process(
                launch.argv,
                cwd=run_dir,
                env=launch.env,
                timeout_s=timeout_s,
                on_line=on_line,
                cancel_check=cancel_check,
            )
        except OSError as exc:
            write(f"*** Could not start {launch.argv[0]}: {exc} ***")
            raise
        if cancelled:
            write("*** Run stopped by the user (Stop button). ***")
        elif timed_out:
            write(f"*** Run stopped: it exceeded the time limit of {timeout_s} s. ***")
        write(f"=== {model} run finished (exit code {exit_code}) ===")
    return timed_out, cancelled, exit_code


def _timestamp() -> str:
    """A bracketed local date-time stamp for a log line, e.g. ``[2026-10-21 14:03:07]``."""
    return datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")


def _write_provenance(
    run_dir: Path,
    tool_versions: Mapping[str, Mapping[str, Any]] | None,
    manifest: ModelManifest,
    runspec_path: Path,
    model: Mapping[str, Any] | None = None,
) -> None:
    """Write ``provenance.json`` recording everything that produced this run.

    Captures the engine's own version, any client ``tool_versions``, the manifest that drove the
    run (name/version + SHA-256 of the ``model.toml``), and the content digests of the input files
    (surfaced from the just-written ``runspec.json``) -- so a single run folder fully pins the code,
    the model definition and the data it used. If the model wrote a ``provenance`` block into
    ``result.json`` (e.g. a model binary's version + its adapter's), it is folded in under
    ``model`` so one file holds every component; ``model`` gives that block directly (the
    adapter path has it in memory), sparing a re-read. Best-effort: never fails the run.
    """
    record: dict[str, Any] = {
        "schema": "1.1",
        "engine": engine_provenance(),
        "tools": {k: dict(v) for k, v in (tool_versions or {}).items()},
        "manifest": {
            "name": manifest.name,
            "version": manifest.version,
            "sha256": manifest.source_sha256,
        },
        "inputs": _input_digests_from_runspec(runspec_path),
    }
    if model is None:
        result_file = run_dir / RESULT_FILENAME
        if result_file.exists():
            try:
                raw = json.loads(result_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = {}
            model = raw.get("provenance") if isinstance(raw, dict) else None
    if isinstance(model, Mapping):
        record["model"] = dict(model)
    with contextlib.suppress(OSError):
        (run_dir / PROVENANCE_FILENAME).write_text(json.dumps(record, indent=2), encoding="utf-8")


def _with_absolute_paths(runspec: RunSpec) -> RunSpec:
    """``runspec`` with its run folder and input paths made absolute (relative to the caller's
    working directory), as the model process starts in the run folder."""

    def absolute(path: str) -> str:
        return path if Path(path).is_absolute() else os.path.abspath(path)

    return dataclasses.replace(
        runspec,
        output_dir=absolute(runspec.output_dir),
        inputs={name: absolute(path) for name, path in runspec.inputs.items()},
    )


def _input_digests_from_runspec(runspec_path: Path) -> dict[str, Any]:
    """The input content digests recorded in ``runspec.json`` (``{}`` if unreadable).

    ``RunSpec.write`` already hashed each input (SHA-256 + size); we read them back rather than
    re-hashing so large DEMs are not streamed twice.
    """
    try:
        raw = json.loads(runspec_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    digests = raw.get("input_digests") if isinstance(raw, dict) else None
    return digests if isinstance(digests, dict) else {}


def _spawn_and_collect(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None,
    timeout_s: float | None,
    on_progress: ProgressCallback | None,
    cancel_check: Callable[[], bool] | None = None,
    cancel_file: Path | None = None,
) -> tuple[list[str], bool, bool, int]:
    """Run an ``[invocation]`` model: forward its progress lines, collect the rest as log lines.

    Returns the collected log lines, whether the run timed out, whether it was cancelled, and the
    process exit code. See :func:`_stream_process` for timeout and cancellation.
    """
    log_lines: list[str] = []

    def on_line(line: str) -> None:
        event = parse_progress_line(line)
        if event is not None:
            if on_progress is not None:
                on_progress(event)
        elif line:
            log_lines.append(line)

    timed_out, cancelled, exit_code = _stream_process(
        argv,
        cwd=cwd,
        env=env,
        timeout_s=timeout_s,
        on_line=on_line,
        cancel_check=cancel_check,
        cancel_file=cancel_file,
    )
    return log_lines, timed_out, cancelled, exit_code


def _stream_process(
    argv: list[str] | tuple[str, ...],
    *,
    cwd: Path,
    env: dict[str, str] | None,
    timeout_s: float | None,
    on_line: Callable[[str], None],
    cancel_check: Callable[[], bool] | None = None,
    cancel_file: Path | None = None,
) -> tuple[bool, bool, int]:
    """Spawn the process and pass each line of its output (without the newline) to ``on_line``.

    stderr is merged into stdout so a single pipe cannot deadlock; the output is decoded as
    UTF-8, with undecodable bytes replaced. Returns whether the run timed out, whether it was
    cancelled, and the process exit code. :raises OSError: if the process cannot be started.

    With a ``cancel_file`` (the cooperative stop sentinel), a cancel first creates it and gives
    the model a short grace period to stop cleanly on its own; if it does not, or without a
    sentinel, the whole process tree is killed. The timeout path kills immediately. Killing the
    process closes its stdout, which ends the streaming loop below, so a model that emits no
    output (or is mid-compute) is still interrupted promptly.
    """
    timed_out = False
    cancelled = False
    with subprocess.Popen(
        list(argv),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd),
        env=env,
        **_spawn_kwargs(),
    ) as proc:
        timer: threading.Timer | None = None
        if timeout_s is not None:

            def _kill() -> None:
                nonlocal timed_out
                timed_out = True
                _terminate_tree(proc)

            timer = threading.Timer(timeout_s, _kill)
            timer.start()

        # A cancel watcher polls ``cancel_check`` off-thread. On a stop it raises the cooperative
        # sentinel (if any) and waits a grace period for the model to exit on its own (so it can
        # write a final log note), then hard-kills the tree. ``watch_stop`` retires it the
        # instant the process ends -- including the moment it exits cleanly during that wait.
        watcher: threading.Thread | None = None
        watch_stop = threading.Event()
        if cancel_check is not None:

            def _watch() -> None:
                nonlocal cancelled
                while not watch_stop.wait(0.1):
                    if cancel_check():
                        cancelled = True
                        if cancel_file is not None:
                            with contextlib.suppress(OSError):
                                cancel_file.write_text("1", encoding="utf-8")
                            deadline = time.monotonic() + _CANCEL_GRACE_S
                            while proc.poll() is None and time.monotonic() < deadline:
                                if watch_stop.wait(0.1):
                                    break  # exited on its own -> no hard kill needed
                        if proc.poll() is None:
                            _terminate_tree(proc)
                        return

            watcher = threading.Thread(target=_watch, name="slab-sweep-run-cancel", daemon=True)
            watcher.start()

        try:
            assert proc.stdout is not None  # PIPE guarantees a stream
            for line in proc.stdout:
                on_line(line.rstrip("\r\n"))
            exit_code = proc.wait()
        finally:
            if timer is not None:
                timer.cancel()
            watch_stop.set()
            if watcher is not None:
                watcher.join(timeout=1.0)

    return timed_out, cancelled, exit_code
