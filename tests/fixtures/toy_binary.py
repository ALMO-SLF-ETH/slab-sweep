"""A stand-in for a model binary, started by the toy adapter in ``test_adapter_runs.py``.

Reads the configuration the adapter's ``prepare`` wrote (its path is the only argument) and acts
on its ``mode``: ``success`` reports progress and writes ``out.txt``; ``fail`` exits with code 3;
``sleep`` sleeps far longer than any test timeout (for timeouts and cancellation); ``noisy``
prints a line the toy adapter's ``progress`` raises on, then succeeds.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path


def main() -> int:
    config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    mode = config["mode"]
    print(f"toy binary {config['version']}", flush=True)
    if mode == "fail":
        print("Error: something went wrong", flush=True)
        return 3
    if mode == "sleep":
        print("sleeping", flush=True)
        time.sleep(30)
        return 0
    if mode == "noisy":
        print("progress_bug", flush=True)
    print("Time: 1 / 2 s", flush=True)
    print("Time: 2 / 2 s", flush=True)
    (Path(config["out"]) / "out.txt").write_text(config["version"], encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
