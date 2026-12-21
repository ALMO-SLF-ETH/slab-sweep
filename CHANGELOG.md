# Changelog

All notable changes to slab-sweep are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-21

Contract change: manifest schema 1.3 adds `[adapter]`. Manifests of schema 1.0–1.2 work
unchanged; slab-sweep 0.1.0 cannot run a model that declares `[adapter]`, so such a model needs
this engine.

### Added

- Manifest schema 1.3: `[adapter]`, an in-process Python adapter as the alternative to
  `[invocation]`. The engine loads the model's adapter package once and calls its `prepare`,
  `progress` and `finish` functions (adapter interface 1, `slab_sweep.contracts.adapter`); per
  run it starts only the model's binary, writes the binary's output to a timestamped log,
  enforces the timeout and Stop, and writes `result.json` and `provenance.json`. This removes the
  Python process start per run: 1000 Slab-Pro runs on 20 cores took 74 s instead of 181 s
  (68 s calling the binary directly, measured alongside). Every adapter or binary failure becomes
  a failed result with a message; nothing the adapter raises reaches the host.
- Each adapter package is loaded under a module name of its own, so several installed versions
  of one model run side by side in one process, and an adapter whose files change is loaded
  afresh. `load_adapter` loads one (and reports a broken or mismatched one) ahead of a run.

### Changed

- The engine's own provenance (version and git state, written into every run's
  `provenance.json`) is looked up once per process instead of once per run. The lookup starts up
  to three `git` processes, which cost ~0.3 s per run (about 1 s with 20 runs in parallel).
- A model's output is decoded as UTF-8 (undecodable bytes replaced) instead of the system code
  page, so a non-ASCII line can no longer end a run with a decoding error.

## [0.1.0] - 2026-11-26

The first public release.

### Added

- Contracts: the model manifest (`model.toml`, schema 1.2), the run spec (`runspec.json`), the
  result (`result.json`) and the process protocol (spawn, progress lines, exit, cooperative
  cancel through `SLAB_SWEEP_CANCEL_FILE`), specified in `docs/manifest-spec.md`.
- Manifest presentation metadata (labels, groups, `visible_when`) and host runtime settings with
  defaults; schema 1.2 adds the `{model_dir}` and `{exe}` placeholders and
  `[invocation].pythonpath`, so a model package finds its own binary and adapter.
- Studies: distributions (constant, uniform, normal) and selection strategies (grid, Latin
  hypercube, Monte Carlo), with a post-processing weight per sample.
- Execution: `resolve_runspec`, `run_one` (subprocess, progress, timeout, cancellation) and
  `run_sweep` (parallel runs, retries, shared cancellation, a `runs.json` run index written as
  runs finish).
- Provenance for every run (`provenance.json`): versions and git state of the engine, the model
  adapter and binary and the client, the manifest digest and input digests.
- Releases from a tag: GitHub release with wheel, sdist and checksums; optional PyPI publishing;
  slab-qgis is notified to bundle the new release.

### Fixed

- A relative run folder or input path no longer breaks a run: `run_one` makes them absolute
  before starting the model in the run folder.
