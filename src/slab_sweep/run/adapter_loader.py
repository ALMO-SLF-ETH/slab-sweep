"""Load a model's in-process Python adapter (see :mod:`slab_sweep.contracts.adapter`).

An adapter package is loaded from its folder under a module name of its own, derived from that
folder and the state of its code, instead of its plain package name. So two installed versions
of one model (``.../slab-pro-0.2.0/slab_pro_interface`` and ``.../slab-pro-0.3.0/...``) are two
independent modules in one process, and an adapter whose files change (an update installed into
the same folder, or a developer's edit) is loaded afresh at its next run. ``sys.path`` is never
changed. Loading is thread-safe and happens once per package state; later calls reuse it.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from slab_sweep.contracts.adapter import ADAPTER_API_VERSION, ADAPTER_FUNCTIONS, AdapterError
from slab_sweep.contracts.errors import ManifestError
from slab_sweep.contracts.manifest import ModelManifest

#: Prefix of the module names adapters are loaded under.
_MODULE_PREFIX = "_slab_sweep_adapter_"

_lock = threading.Lock()
_loaded: dict[tuple[Any, ...], LoadedAdapter] = {}


@dataclass(frozen=True)
class LoadedAdapter:
    """A loaded adapter module and its three functions."""

    module: ModuleType
    package_dir: Path
    prepare: Callable[..., Any]
    progress: Callable[[str], Any]
    finish: Callable[..., Any]


def load_adapter(manifest: ModelManifest) -> LoadedAdapter:
    """The adapter of ``manifest`` (``[adapter]``), loaded on first use.

    :raises AdapterError: if the package is missing, fails to import, implements another
        interface version than this engine calls, or lacks one of the adapter functions. The
        message names the model and the package folder, for the user.
    """
    spec = manifest.adapter
    label = f"model {manifest.name!r} {manifest.version}"
    if spec is None:
        raise AdapterError(f"{label} has no [adapter]")
    if spec.api != ADAPTER_API_VERSION:
        raise AdapterError(
            f"{label} needs adapter interface {spec.api}, but this slab-sweep calls interface "
            f"{ADAPTER_API_VERSION}: install a matching version of the model or of slab-sweep"
        )
    try:
        package_dir = manifest.adapter_package_dir()
    except ManifestError as exc:
        raise AdapterError(str(exc)) from exc
    if not (package_dir / "__init__.py").is_file():
        raise AdapterError(f"{label}: no adapter package (no __init__.py) in {package_dir}")

    key = (str(package_dir), spec.module, _code_state(package_dir))
    with _lock:
        loaded = _loaded.get(key)
        if loaded is None:
            loaded = _import(package_dir, spec.module, key, label)
            _loaded[key] = loaded
        return loaded


def _code_state(package_dir: Path) -> tuple[tuple[str, int, int], ...]:
    """Name, modification time and size of the package's Python files: changes when its code
    does, so an updated adapter is loaded afresh."""
    state = []
    for path in sorted(package_dir.rglob("*.py")):
        try:
            stat = path.stat()
        except OSError:
            continue
        state.append((path.relative_to(package_dir).as_posix(), stat.st_mtime_ns, stat.st_size))
    return tuple(state)


def _import(package_dir: Path, module: str, key: tuple[Any, ...], label: str) -> LoadedAdapter:
    name = _MODULE_PREFIX + hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:16]
    module_spec = importlib.util.spec_from_file_location(
        name, package_dir / "__init__.py", submodule_search_locations=[str(package_dir)]
    )
    if module_spec is None or module_spec.loader is None:  # pragma: no cover - defensive
        raise AdapterError(f"{label}: cannot load the adapter package in {package_dir}")
    package = importlib.util.module_from_spec(module_spec)
    # Registered before running it, so the package's relative imports find their parent.
    sys.modules[name] = package
    try:
        module_spec.loader.exec_module(package)
        target = importlib.import_module(f"{name}.{module}") if module else package
    except Exception as exc:
        for loaded_name in [n for n in sys.modules if n == name or n.startswith(name + ".")]:
            del sys.modules[loaded_name]
        raise AdapterError(
            f"{label}: its adapter in {package_dir} failed to load: {type(exc).__name__}: {exc}"
        ) from exc

    api = getattr(target, "API_VERSION", None)
    if api != ADAPTER_API_VERSION:
        raise AdapterError(
            f"{label}: its adapter implements interface {api!r}, but the manifest and this "
            f"slab-sweep expect {ADAPTER_API_VERSION}"
        )
    missing = [f for f in ADAPTER_FUNCTIONS if not callable(getattr(target, f, None))]
    if missing:
        raise AdapterError(f"{label}: its adapter lacks {', '.join(missing)}")
    return LoadedAdapter(
        module=target,
        package_dir=package_dir,
        prepare=target.prepare,
        progress=target.progress,
        finish=target.finish,
    )


__all__ = ["LoadedAdapter", "load_adapter"]
