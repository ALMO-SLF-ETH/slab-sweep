"""The adapter contract: a model's Python adapter, called by the engine in-process.

A manifest with an ``[adapter]`` table names a Python package that ships with the model. The
engine loads it once (per model package and version) and, for every run, calls three functions
in the module ``[adapter].module`` of that package, while it starts the model's binary itself.
Compared with an ``[invocation]`` command, no Python process is started per run -- only the
binary -- which matters for studies of many short runs.

The module implements version :data:`ADAPTER_API_VERSION` of this interface:

``API_VERSION: int``
    The interface version the module implements; must equal :data:`ADAPTER_API_VERSION` and
    the manifest's ``[adapter].api``.

``prepare(runspec: dict, run_dir: str, env: dict[str, str]) -> dict``
    Prepare one run: check its inputs, write the model's own configuration into ``run_dir``
    and say how to start the binary. ``runspec`` is the content of ``runspec.json``; ``env`` the
    environment the host configured for the run (the model's runtime settings, e.g. the path of
    its binary, are in it). Returns a :class:`Launch` mapping::

        {"argv": [...], "env": {...}, "log": "model_log.txt"}

    ``argv`` is the binary's command line, ``env`` its complete environment, and ``log`` the
    file name (in ``run_dir``) the engine writes the binary's output to. The binary starts in
    ``run_dir``. Raise :class:`ValueError` with a message for the user for a problem they can
    fix (a missing input, the binary not found); the run then fails with that message.

``progress(line: str) -> float | None``
    The run's progress in ``[0, 1]`` from one line of the binary's output, or ``None`` if the
    line reports none.

``finish(runspec: dict, run_dir: str, exit_code: int, log_path: str, stopped: str | None) -> dict``
    The run's ``result.json`` content (see :mod:`slab_sweep.contracts.result`), after the binary
    has exited with ``exit_code``. ``log_path`` is the log of its output. ``stopped`` is the
    reason the engine stopped the binary (``"cancelled by user"``, ``"timed out after …"``), or
    ``None`` if it ended by itself; the result is then a failure with that error, whatever the
    adapter returns. Keys beyond the result contract (e.g. ``provenance``, ``warnings``) are kept
    in ``result.json``.

The functions are called from several threads at once, for different runs, in the host's
process (e.g. QGIS): they must not change process-wide state (``os.environ``, the working
directory, ``sys.path``), and an exception they raise fails only that run. The package must
import its own modules relatively (``from .simconfig import ...``), as it is loaded under a
name of its own; that is what lets several versions of one model be loaded side by side.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from slab_sweep.contracts.errors import ContractError

#: Version of the adapter interface this engine calls.
ADAPTER_API_VERSION = 1

#: The functions an adapter module must provide.
ADAPTER_FUNCTIONS = ("prepare", "progress", "finish")

#: Log file name used when ``prepare`` names none.
DEFAULT_LOG_FILENAME = "model_log.txt"


class AdapterError(ContractError):
    """A model adapter could not be loaded, or returned something that breaks the contract."""


@dataclass(frozen=True)
class Launch:
    """How to start the model binary for one run, as returned by an adapter's ``prepare``."""

    argv: tuple[str, ...]
    env: dict[str, str]
    log: str = DEFAULT_LOG_FILENAME

    @classmethod
    def from_mapping(cls, data: Any) -> Launch:
        """Validate ``prepare``'s return value.

        :raises AdapterError: if it is not a mapping with a non-empty ``argv`` list of strings,
            an ``env`` mapping of strings, and (optionally) a plain file name as ``log``.
        """
        if not isinstance(data, Mapping):
            raise AdapterError(f"prepare must return a mapping, not {type(data).__name__}")
        argv = data.get("argv")
        if (
            not isinstance(argv, (list, tuple))
            or not argv
            or not all(isinstance(a, str) for a in argv)
        ):
            raise AdapterError("prepare must return 'argv', a non-empty list of strings")
        env = data.get("env")
        if not isinstance(env, Mapping) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in env.items()
        ):
            raise AdapterError("prepare must return 'env', a mapping of strings to strings")
        log = data.get("log", DEFAULT_LOG_FILENAME)
        if not isinstance(log, str) or not log or "/" in log or "\\" in log or log in (".", ".."):
            raise AdapterError("prepare's 'log' must be a plain file name")
        return cls(argv=tuple(argv), env=dict(env), log=log)


__all__ = [
    "ADAPTER_API_VERSION",
    "ADAPTER_FUNCTIONS",
    "DEFAULT_LOG_FILENAME",
    "AdapterError",
    "Launch",
]
