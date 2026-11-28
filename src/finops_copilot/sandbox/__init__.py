"""Sandboxed Python execution for every calculation the copilot makes.

Two backends:
- "process" (default): a separate, isolated Python process (-I: no user site, no env vars,
  no working directory on sys.path) with a hard timeout, running runner.py's AST allow-list.
- "docker": the same runner in a throwaway container with no network, a read-only file
  system, and memory, CPU and process limits. Used when FINOPS_SANDBOX=docker and Docker runs.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RUNNER = Path(__file__).with_name("runner.py")
TIMEOUT_S = 5.0
DOCKER_IMAGE = "python:3.12-slim"


@dataclass
class SandboxResult:
    ok: bool
    result: Any = None
    error: str | None = None
    stdout: str = ""
    elapsed_ms: float = 0.0
    backend: str = "process"


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        r = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=5
        )
        return r.returncode == 0 and bool(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def backend_name() -> str:
    want = os.environ.get("FINOPS_SANDBOX", "process").lower()
    return "docker" if want == "docker" and docker_available() else "process"


def run_python(code: str, inputs: dict[str, Any] | None = None, timeout: float = TIMEOUT_S) -> SandboxResult:
    payload = json.dumps({"code": code, "inputs": inputs or {}}, default=str)
    backend = backend_name()
    if backend == "docker":
        cmd = [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--memory",
            "256m",
            "--cpus",
            "1",
            "--pids-limit",
            "64",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "65534:65534",
            "-v",
            f"{RUNNER}:/sandbox/runner.py:ro",
            DOCKER_IMAGE,
            "python",
            "-I",
            "/sandbox/runner.py",
        ]
        timeout += 20  # container start-up
    else:
        cmd = [sys.executable, "-I", str(RUNNER)]
    env = {"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd, input=payload, capture_output=True, text=True, timeout=timeout, env=env, cwd=RUNNER.parent
        )
    except subprocess.TimeoutExpired:
        return SandboxResult(
            False,
            error=f"Timed out after {timeout:.0f} s",
            elapsed_ms=(time.perf_counter() - t0) * 1000,
            backend=backend,
        )
    elapsed = (time.perf_counter() - t0) * 1000
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        return SandboxResult(
            False, error=f"Sandbox crashed: {proc.stderr.strip()[-300:]}", elapsed_ms=elapsed, backend=backend
        )
    return SandboxResult(
        bool(out.get("ok")), out.get("result"), out.get("error"), str(out.get("stdout", "")), elapsed, backend
    )
