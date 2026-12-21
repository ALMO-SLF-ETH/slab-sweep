"""Tests for models with an in-process ``[adapter]``: loading it, and runs through it.

A toy adapter package is written into a temporary model folder (next to its ``model.toml``) by
:func:`_toy_model`; it starts ``fixtures/toy_binary.py`` as its "binary". The run-spec param
``mode`` makes the adapter or the binary misbehave in a chosen way.
"""

from __future__ import annotations

import json
import os
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from slab_sweep.contracts import (
    ADAPTER_API_VERSION,
    AdapterError,
    ModelManifest,
    ProgressEvent,
    RunSpec,
    load_manifest,
)
from slab_sweep.run import load_adapter, run_one

TOY_BINARY = Path(__file__).parent / "fixtures" / "toy_binary.py"

_ADAPTER = '''
"""The toy model's adapter."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .version import VERSION

API_VERSION = {api}
_TIME = re.compile(r"Time: ([0-9.]+) / ([0-9.]+)")


def prepare(runspec, run_dir, env):
    mode = runspec["params"].get("mode", "success")
    if mode == "bad_input":
        raise ValueError("the toy needs a DEM")
    if mode == "prepare_bug":
        raise KeyError("oops")
    if mode == "bad_launch":
        return {{"argv": []}}
    config = Path(run_dir) / "toy_config.json"
    config.write_text(
        json.dumps(
            {{
                "mode": mode,
                "version": VERSION,
                "out": run_dir,
                "only_in_run": env.get("ONLY_IN_RUN", ""),
                "has_digests": "input_digests" in runspec,
            }}
        )
    )
    if mode == "no_binary":
        argv = [str(Path(run_dir) / "missing-binary.exe")]
    else:
        argv = [sys.executable, {binary!r}, str(config)]
    return {{"argv": argv, "env": dict(env), "log": "toy_log.txt"}}


def progress(line):
    if line == "progress_bug":
        raise RuntimeError("progress broke")
    match = _TIME.search(line)
    return float(match[1]) / float(match[2]) if match else None


def _seen(run_dir):
    try:
        config = json.loads((Path(run_dir) / "toy_config.json").read_text())
    except OSError:
        return {{}}
    return {{"only_in_run": config["only_in_run"], "has_digests": config["has_digests"]}}


def finish(runspec, run_dir, exit_code, log_path, stopped):
    mode = runspec["params"].get("mode", "success")
    if mode == "finish_bug":
        raise RuntimeError("finish broke")
    if mode == "finish_invalid":
        return {{"status": "maybe"}}
    base = {{
        "schema": "1.0",
        "run_id": runspec["run_id"],
        "provenance": {{"toy": VERSION, "seen": _seen(run_dir)}},
        "warnings": [{{"id": "toy_warning"}}],
    }}
    if stopped or exit_code != 0:
        return {{**base, "status": "failed", "error": stopped or f"toy exited with {{exit_code}}"}}
    log = Path(log_path).read_text(encoding="utf-8")
    return {{
        **base,
        "status": "success",
        "outputs": {{"out": str(Path(run_dir) / "out.txt")}},
        "metrics": {{"log_lines": float(len(log.splitlines()))}},
        "message": f"toy {{VERSION}}",
    }}
'''


def _toy_model(
    root: Path,
    version: str = "1.0.0",
    *,
    api: int = ADAPTER_API_VERSION,
    manifest_api: int | None = None,
    timeout_s: float | None = None,
) -> ModelManifest:
    """Write a toy model package (``model.toml`` + ``toy_adapter/``) into ``root``; load it."""
    package = root / "toy_adapter"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text('"""Toy adapter package."""\n', encoding="utf-8")
    (package / "version.py").write_text(f'VERSION = "{version}"\n', encoding="utf-8")
    (package / "adapter.py").write_text(
        _ADAPTER.format(api=api, binary=str(TOY_BINARY)), encoding="utf-8"
    )
    timeout = f"timeout_s = {timeout_s}\n" if timeout_s is not None else ""
    (root / "model.toml").write_text(
        textwrap.dedent(
            f"""\
            [model]
            name = "toy"
            version = "{version}"
            schema = "1.3"

            [adapter]
            package = "{{model_dir}}/toy_adapter"
            module = "adapter"
            api = {manifest_api if manifest_api is not None else api}
            """
        )
        + timeout,
        encoding="utf-8",
    )
    return load_manifest(root / "model.toml")


def _runspec(run_dir: Path, mode: str = "success", run_id: str = "run-1") -> RunSpec:
    return RunSpec(
        run_id=run_id,
        model_name="toy",
        params={"mode": mode},
        inputs={},
        output_dir=str(run_dir),
        store_outputs=("out",),
    )


def _result_json(run_dir: Path) -> dict:
    return json.loads((run_dir / "result.json").read_text(encoding="utf-8"))


# -- a successful run --------------------------------------------------------------------------
def test_successful_run_through_the_adapter(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    run_dir = tmp_path / "run"
    events: list[ProgressEvent] = []
    result = run_one(manifest, _runspec(run_dir), on_progress=events.append)

    assert result.ok, result.error
    assert result.message == "toy 1.0.0"
    assert Path(result.outputs["out"]).read_text(encoding="utf-8") == "1.0.0"
    assert result.duration_s is not None and result.duration_s > 0
    # progress: the start, the binary's two Time lines through the adapter, then done
    assert [e.progress for e in events] == [0.0, 0.5, 1.0, 1.0]
    assert events[-1].message == "done"


def test_run_folder_holds_runspec_result_provenance_and_a_timestamped_log(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    run_dir = tmp_path / "run"
    run_one(manifest, _runspec(run_dir), tool_versions={"gui": {"name": "toy-gui"}})

    assert (run_dir / "runspec.json").is_file()
    data = _result_json(run_dir)
    # keys beyond the result contract are kept in result.json
    assert data["warnings"] == [{"id": "toy_warning"}]
    provenance = json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))
    assert provenance["model"]["toy"] == "1.0.0"
    assert provenance["tools"]["gui"] == {"name": "toy-gui"}
    log = (run_dir / "toy_log.txt").read_text(encoding="utf-8").splitlines()
    assert log[0].endswith(" ===") and "=== toy run started: " in log[0]
    assert "toy binary 1.0.0" in log[1]
    assert log[-1].endswith("=== toy run finished (exit code 0) ===")
    assert all(line.startswith("[") and line[20:22] == "] " for line in log)


def test_prepare_gets_the_runspec_as_written_and_the_runs_environment(tmp_path: Path) -> None:
    # The environment is the run's (with the manifest's runtime defaults), not the host
    # process's: a variable only the run's env holds reaches the adapter.
    manifest = _toy_model(tmp_path / "model")
    run_dir = tmp_path / "run"
    run_one(manifest, _runspec(run_dir), env={**os.environ, "ONLY_IN_RUN": "1"})
    seen = _result_json(run_dir)["provenance"]["seen"]
    assert seen == {"only_in_run": "1", "has_digests": True}  # runspec.json's content


# -- failures, each leaving a result -----------------------------------------------------------
@pytest.mark.parametrize(
    ("mode", "error"),
    [
        ("bad_input", "the toy needs a DEM"),
        ("prepare_bug", "failed while preparing the run: KeyError: 'oops'"),
        ("bad_launch", "argv"),
        ("fail", "toy exited with 3"),
        ("finish_bug", "failed while collecting the results: RuntimeError: finish broke"),
        ("finish_invalid", "failed while collecting the results: ResultError"),
        ("no_binary", "cannot run"),
    ],
)
def test_failures_become_failed_results(tmp_path: Path, mode: str, error: str) -> None:
    manifest = _toy_model(tmp_path / "model")
    run_dir = tmp_path / "run"
    result = run_one(manifest, _runspec(run_dir, mode))

    assert not result.ok
    assert result.error is not None and error in result.error
    assert _result_json(run_dir)["status"] == "failed"
    assert (run_dir / "provenance.json").is_file()


def test_an_adapter_bug_puts_its_traceback_in_the_result(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    result = run_one(manifest, _runspec(tmp_path / "run", "finish_bug"))
    assert "Traceback" in result.message and "finish broke" in result.message
    assert "toy binary 1.0.0" in result.message  # the binary's last lines, for context


def test_a_progress_error_only_loses_that_report(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    events: list[ProgressEvent] = []
    result = run_one(manifest, _runspec(tmp_path / "run", "noisy"), on_progress=events.append)
    assert result.ok
    assert 0.5 in [e.progress for e in events]


def test_timeout_stops_the_binary(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model", timeout_s=1.0)
    run_dir = tmp_path / "run"
    started = time.monotonic()
    result = run_one(manifest, _runspec(run_dir, "sleep"))

    assert time.monotonic() - started < 15
    assert not result.ok and result.error == "timed out after 1.0s"
    assert "time limit" in (run_dir / "toy_log.txt").read_text(encoding="utf-8")


def test_cancel_stops_the_binary_and_is_noted_in_the_log(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    run_dir = tmp_path / "run"
    stop = threading.Event()
    threading.Timer(1.0, stop.set).start()
    started = time.monotonic()
    result = run_one(manifest, _runspec(run_dir, "sleep"), cancel_check=stop.is_set)

    assert time.monotonic() - started < 15
    assert not result.ok and result.error == "cancelled by user"
    assert "Run stopped by the user" in (run_dir / "toy_log.txt").read_text(encoding="utf-8")
    assert _result_json(run_dir)["provenance"]["toy"] == "1.0.0"  # finish still ran


# -- loading -----------------------------------------------------------------------------------
def test_adapter_is_loaded_once_and_reloaded_when_its_code_changes(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    first = load_adapter(manifest)
    assert load_adapter(manifest) is first

    (tmp_path / "model" / "toy_adapter" / "version.py").write_text(
        'VERSION = "1.0.1-dev"\n', encoding="utf-8"
    )
    second = load_adapter(manifest)
    assert second is not first
    result = run_one(manifest, _runspec(tmp_path / "run"))
    assert result.message == "toy 1.0.1-dev"


def test_the_adapter_is_not_loaded_under_its_own_package_name(tmp_path: Path) -> None:
    load_adapter(_toy_model(tmp_path / "model"))
    assert "toy_adapter" not in sys.modules
    assert str(tmp_path / "model") not in sys.path


def test_two_versions_of_one_model_run_side_by_side(tmp_path: Path) -> None:
    # Both packages are called toy_adapter; each run must use its own version's code.
    manifests = {v: _toy_model(tmp_path / v, v) for v in ("1.0.0", "2.0.0")}
    jobs = [(v, i) for i in range(4) for v in manifests]

    def one(job: tuple[str, int]) -> tuple[str, str]:
        version, i = job
        run_dir = tmp_path / "runs" / f"{version}-{i}"
        result = run_one(manifests[version], _runspec(run_dir, run_id=f"r{i}"))
        assert result.ok, result.error
        return version, result.message

    with ThreadPoolExecutor(8) as pool:
        outcomes = list(pool.map(one, jobs))
    assert all(message == f"toy {version}" for version, message in outcomes)
    assert load_adapter(manifests["1.0.0"]).module is not load_adapter(manifests["2.0.0"]).module


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"manifest_api": ADAPTER_API_VERSION + 1}, "needs adapter interface"),
        ({"api": ADAPTER_API_VERSION + 1, "manifest_api": ADAPTER_API_VERSION}, "implements"),
    ],
)
def test_interface_version_mismatch_is_reported(tmp_path: Path, kwargs: dict, error: str) -> None:
    manifest = _toy_model(tmp_path / "model", **kwargs)
    with pytest.raises(AdapterError, match=error):
        load_adapter(manifest)
    result = run_one(manifest, _runspec(tmp_path / "run"))
    assert not result.ok and result.error is not None and error in result.error


def test_adapter_that_fails_to_import_is_reported_and_left_unloaded(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    (tmp_path / "model" / "toy_adapter" / "adapter.py").write_text(
        "raise ImportError('needs numpy')\n", encoding="utf-8"
    )
    with pytest.raises(AdapterError, match="failed to load: ImportError: needs numpy"):
        load_adapter(manifest)
    assert not [n for n in sys.modules if n.startswith("_slab_sweep_adapter_") and "numpy" in n]


def test_adapter_missing_a_function_is_reported(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    path = tmp_path / "model" / "toy_adapter" / "adapter.py"
    path.write_text(path.read_text(encoding="utf-8").replace("def progress(", "def _progress("))
    with pytest.raises(AdapterError, match="lacks progress"):
        load_adapter(manifest)


def test_missing_adapter_package_is_reported(tmp_path: Path) -> None:
    manifest = _toy_model(tmp_path / "model")
    (tmp_path / "model" / "toy_adapter" / "__init__.py").unlink()
    with pytest.raises(AdapterError, match="no adapter package"):
        load_adapter(manifest)
