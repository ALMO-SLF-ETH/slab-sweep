# slab-sweep

Headless, **manifest-driven** orchestration core for mass-movement simulation studies.

`slab-sweep` is a pure-Python library (no GUI, **no `qgis` import**) that turns a
declarative model **manifest** (`model.toml`) plus a user-authored **sweep config** into
concrete, reproducible **run specs**, executes them as isolated subprocesses, and collects
the results with full provenance.

It is one component of the Slab simulation stack, provided by ALMO-SLF-ETH:

| Component | Role |
|---|---|
| **slab-sweep** (this repository) | the engine: manifests, sampling, scheduling, execution, collection |
| [slab-qgis](https://github.com/ALMO-SLF-ETH/slab-qgis) | a QGIS plugin that drives slab-sweep from the map, and bundles it |
| [Slab-Pro](https://github.com/ALMO-SLF-ETH/Slab-Pro) | the reference model: ships a manifest and obeys the process contract |

The core deliberately depends only on the **Python standard library** plus **numpy**, so it
can be imported inside QGIS's own Python interpreter without extra installation friction.

## Install

QGIS users do not need to install slab-sweep: the [slab-qgis](https://github.com/ALMO-SLF-ETH/slab-qgis)
plugin bundles it. For scripts, notebooks or another client (Python 3.11 or newer):

```bash
pip install "slab-sweep @ git+https://github.com/ALMO-SLF-ETH/slab-sweep@v0.2.0"
```

Each [release](https://github.com/ALMO-SLF-ETH/slab-sweep/releases) also carries the wheel.

## Example

Run a model once, from its manifest:

```python
from slab_sweep.contracts import load_manifest
from slab_sweep.run import resolve_runspec, run_one

manifest = load_manifest("examples/demo_model/model.toml")
spec = resolve_runspec(
    manifest,
    run_id="demo_001",
    inputs={},  # this demo has no input files; a real model takes e.g. {"dem": "dem.tif"}
    params={"level": 2.5},  # parameters left out take their manifest default
    output_dir="runs/demo_001",
)
result = run_one(manifest, spec, on_progress=lambda e: print(f"{e.progress:.0%} {e.message}"))
print(result.status.value, result.outputs)
```

(The demo model writes a GeoTIFF with GDAL, so run this one with a Python that has GDAL, such as
QGIS's.) `run_sweep` runs the many samples of a study in parallel; see below.

## What it provides

**Contracts** (`slab_sweep.contracts`):
- **Manifest** (`manifest`) — the `model.toml` a model publishes (identity, invocation,
  inputs, params, outputs, and optional host `runtime` settings with defaults; schema 1.2 adds
  `{model_dir}`/`{exe}` placeholders so a packaged model finds its own files). Params carry presentation
  metadata — a human `label`, a `group` for layout, and `visible_when` conditions that let a
  dependent control appear only when it applies — so a client can build a well-structured
  form and generate documentation from the manifest alone.
- **Distributions + selection + sweep** (`distributions`, `selection`, `sweep`) — studies.
  A **distribution** per swept parameter (`Constant`, `Uniform`, `Normal`) is its *weight
  profile* over a range; a **selection strategy** decides which combinations are simulated:
  `MonteCarloSelection` (random draws, count fixed by `n_samples`), `LatinHypercubeSelection`
  (stratified, space-filling), or `GridSelection` (full-factorial, linear/log steps). Each
  sample carries a post-processing **weight** (equal for the samplers; the normalised per-node
  probability for the grid) used to weight *results* — e.g. an extent probability map — never
  to choose which runs happen. A new scheme is one class implementing `SelectionStrategy`.
- **Run-spec** (`runspec`) — `runspec.json`, one resolved job into a model.
- **Result** (`result`) — `result.json`, the outcome a model writes back.
- **Process** (`process`) — the spawn / progress / exit protocol.

**Execution** (`slab_sweep.run`):
- **`resolve_runspec`** — manifest + input paths + parameters → a validated run-spec.
- **`run_one`** — spawn the model process, stream progress, enforce the timeout, collect the
  result, and write a `provenance.json` (below) into the run folder.
- **`run_sweep`** — run the many samples of a study, with configurable concurrency
  (`max_workers`), per-run `retries` and shared cancellation, reporting progress through
  callbacks. It writes a project **run index** (`runs.json`) cataloguing each run's outcome,
  parameters and post-processing weight — incrementally, so an interrupted sweep still leaves a
  valid index. Models run here are single-threaded, so one run per logical CPU is the natural
  setting; `run_sweep` itself defaults to serial, and the QGIS plugin defaults its Parallel-runs
  control to the processor count. For a model that is itself multi-threaded (OpenMP), the opt-in
  `cap_model_threads` divides the CPU among the workers (`OMP_NUM_THREADS = cpu_count //
  max_workers`) so parallel runs do not oversubscribe.

**Provenance** (`slab_sweep.provenance` + `run_one`): each run's `provenance.json` records the
code, model definition and data that produced it — version + git commit/dirty/date for the engine,
the model's Python adapter and (via the model's own report, e.g. the version line Slab-Pro prints)
its binary;
any client tool (the QGIS plugin) passed as `tool_versions`; the **manifest** (name/version +
SHA-256 of the `model.toml`); and the **input content digests** (SHA-256 + size, surfaced from the
run-spec). `git_info` / `package_provenance` are best-effort and stdlib-only.

### For model authors

See **[docs/manifest-spec.md](docs/manifest-spec.md)** — the authoritative specification for
writing a `model.toml`, plus the runtime contract your executable must honour. A model that is
a binary with a Python adapter declares an `[adapter]` instead of an `[invocation]`: the engine
then calls the adapter in its own process and starts only the binary per run.

## Development

```bash
python -m pip install -e ".[dev]"
pytest
ruff check .
mypy
```

The core test suite runs on plain CPython (>= 3.11); it never requires a QGIS install.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the two-interpreter setup (a fresh conda env for
the core vs. QGIS's own Qt 6 Python for the plugin), the quality gates, and the
architectural rules. Publishing a release is described in [RELEASING.md](RELEASING.md); changes
are listed in [CHANGELOG.md](CHANGELOG.md).

## License

Copyright © 2026 ALMO. slab-sweep is free software, licensed under the **GNU General Public
License v3.0** (GPL-3.0-only) — see [LICENSE](LICENSE).
