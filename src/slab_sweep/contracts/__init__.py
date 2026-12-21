"""Frozen data contracts shared across the engine, the models, and every client.

These modules define the *shape* of the data that flows between components:

- :mod:`slab_sweep.contracts.manifest` -- ``model.toml``: what a model declares.
- :mod:`slab_sweep.contracts.distributions` / :mod:`~slab_sweep.contracts.sweep` -- a study:
  distributions per parameter and the sampling that expands them.
- :mod:`slab_sweep.contracts.runspec` -- ``runspec.json``: one resolved job into a model.
- :mod:`slab_sweep.contracts.result` -- ``result.json``: the outcome a model writes back.
- :mod:`slab_sweep.contracts.process` -- the spawn / progress / exit protocol between them.
- :mod:`slab_sweep.contracts.adapter` -- the functions of an in-process Python adapter.

They are intentionally dependency-light (standard library only) so that clients such
as the QGIS plugin can import them inside constrained interpreters.
"""

from __future__ import annotations

from slab_sweep.contracts.adapter import ADAPTER_API_VERSION, AdapterError, Launch
from slab_sweep.contracts.distributions import (
    Constant,
    Distribution,
    DistributionError,
    Normal,
    Uniform,
)
from slab_sweep.contracts.errors import ContractError, ManifestError
from slab_sweep.contracts.manifest import (
    MANIFEST_SCHEMA_VERSION,
    AdapterSpec,
    GroupSpec,
    InputKind,
    InputSpec,
    Invocation,
    ModelManifest,
    OutputKind,
    OutputSpec,
    ParamSpec,
    ParamType,
    RuntimeKind,
    RuntimeSpec,
    VisibilityClause,
    load_manifest,
    parse_manifest,
)
from slab_sweep.contracts.process import (
    CANCEL_ENV,
    CANCEL_FILENAME,
    RESULT_FILENAME,
    RUNSPEC_FILENAME,
    ProcessError,
    ProgressEvent,
    build_argv,
    emit_progress,
    parse_progress_line,
)
from slab_sweep.contracts.result import (
    RESULT_SCHEMA_VERSION,
    ResultError,
    RunResult,
    RunStatus,
)
from slab_sweep.contracts.runspec import (
    RUNSPEC_SCHEMA_VERSION,
    RunSpec,
    RunSpecError,
)
from slab_sweep.contracts.selection import (
    GridSelection,
    LatinHypercubeSelection,
    MonteCarloSelection,
    Sample,
    SelectionError,
    SelectionStrategy,
)
from slab_sweep.contracts.sweep import SweepConfig, SweepError, build_sweep

__all__ = [
    "ADAPTER_API_VERSION",
    "CANCEL_ENV",
    "CANCEL_FILENAME",
    "MANIFEST_SCHEMA_VERSION",
    "RESULT_FILENAME",
    "RESULT_SCHEMA_VERSION",
    "RUNSPEC_FILENAME",
    "RUNSPEC_SCHEMA_VERSION",
    "AdapterError",
    "AdapterSpec",
    "Constant",
    "ContractError",
    "Distribution",
    "DistributionError",
    "GridSelection",
    "GroupSpec",
    "InputKind",
    "InputSpec",
    "Invocation",
    "LatinHypercubeSelection",
    "Launch",
    "ManifestError",
    "ModelManifest",
    "MonteCarloSelection",
    "Normal",
    "OutputKind",
    "OutputSpec",
    "ParamSpec",
    "ParamType",
    "ProcessError",
    "ProgressEvent",
    "ResultError",
    "RunResult",
    "RunSpec",
    "RunSpecError",
    "RunStatus",
    "RuntimeKind",
    "RuntimeSpec",
    "Sample",
    "SelectionError",
    "SelectionStrategy",
    "SweepConfig",
    "SweepError",
    "Uniform",
    "VisibilityClause",
    "build_argv",
    "build_sweep",
    "emit_progress",
    "load_manifest",
    "parse_manifest",
    "parse_progress_line",
]
