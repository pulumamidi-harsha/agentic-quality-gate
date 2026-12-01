#!/usr/bin/env python3
"""Run the repo's own test suite with coverage so a report exists (local, opt-in).

This does what CI does before Sonar imports a report: run the unit tests with a
coverage reporter. Nothing is instrumented by the gate itself.

Modes (--mode):
  run   always run
  auto  run only when no report exists or the newest report is older than the
        newest changed source file
Override command: --command "<shell>" (or AGENTIC_COVERAGE_COMMAND).

Writes a status JSON (coverage-run.json) that normalize-coverage.py reads.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

sys.path.insert(0, str(Path(__file__).resolve().parent))
import coverage_lib as cl  # noqa: E402

Command = Union[str, List[str]]

NODE_COV_SCRIPTS = ("test:cov", "test:coverage", "coverage", "test:unit:cov", "cov")


def log(msg: str) -> None:
    print(f"  {msg}", file=sys.stderr, flush=True)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def node_runner(root: Path) -> Tuple[Optional[Command], str]:
    pkg_path = root / "package.json"
    if not pkg_path.is_file():
        return None, ""
    pkg = read_json(pkg_path)
    scripts = pkg.get("scripts") or {}
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    if (root / "pnpm-lock.yaml").is_file():
        pm, exec_ = "pnpm", ["pnpm", "exec"]
    elif (root / "yarn.lock").is_file():
        pm, exec_ = "yarn", ["yarn"]
    else:
        pm, exec_ = "npm", ["npx", "--no-install"]
    if not (root / "node_modules").is_dir():
        return None, f"dependencies not installed — run `{pm} install` first"
    for name in NODE_COV_SCRIPTS:
        if name in scripts:
            return [pm, "run", name], f"{pm} run {name}"
    if "jest" in deps:
        cmd = exec_ + [
            "jest",
            "--coverage",
            "--coverageReporters=lcov",
            "--coverageReporters=json-summary",
        ]
        return cmd, " ".join(cmd)
    if "vitest" in deps:
        cmd = exec_ + ["vitest", "run", "--coverage", "--coverage.reporter=lcov"]
        return cmd, " ".join(cmd)
    return None, "no coverage script (add `test:cov`) or jest/vitest dependency"


def python_runner(root: Path) -> Tuple[Optional[Command], str]:
    markers = ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", "requirements.txt")
    if not any((root / m).is_file() for m in markers) and not (root / "tests").is_dir():
        return None, ""
    py = None
    for cand in (".venv/bin/python", "venv/bin/python"):
        if (root / cand).is_file():
            py = str(root / cand)
            break
    py = py or sys.executable or "python3"
    probe = subprocess.run(
        [py, "-c", "import pytest, pytest_cov"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        return None, "pytest/pytest-cov not installed (pip install pytest pytest-cov)"
    cmd = [py, "-m", "pytest", "--cov=.", "--cov-report=xml:coverage.xml", "-q"]
    return cmd, " ".join(cmd)


def go_runner(root: Path) -> Tuple[Optional[Command], str]:
    if not (root / "go.mod").is_file():
        return None, ""
    cmd = ["go", "test", "./...", "-coverprofile=coverage.out"]
    return cmd, " ".join(cmd)


def java_runner(root: Path) -> Tuple[Optional[Command], str]:
    pom = root / "pom.xml"
    if pom.is_file():
        if "jacoco" not in pom.read_text(encoding="utf-8", errors="replace").lower():
            return None, "pom.xml has no jacoco plugin (add jacoco-maven-plugin)"
        mvn = "./mvnw" if (root / "mvnw").is_file() else "mvn"
        cmd = [mvn, "-q", "-B", "test", "jacoco:report"]
        return cmd, " ".join(cmd)
    for gf in ("build.gradle", "build.gradle.kts"):
        g = root / gf
        if g.is_file():
            if "jacoco" not in g.read_text(encoding="utf-8", errors="replace").lower():
                return None, f"{gf} has no jacoco plugin"
            gw = "./gradlew" if (root / "gradlew").is_file() else "gradle"
            cmd = [gw, "test", "jacocoTestReport"]
            return cmd, " ".join(cmd)
    return None, ""


def dotnet_runner(root: Path, tmp: Path) -> Tuple[Optional[Command], str]:
    if not (list(root.glob("*.sln")) or list(root.glob("*.csproj"))):
        return None, ""
    out = tmp / "dotnet-coverage"
    cmd = [
        "dotnet",
        "test",
        "--collect:XPlat Code Coverage",
        "--results-directory",
        str(out),
    ]
    return cmd, " ".join(shlex.quote(c) for c in cmd)


def detect(root: Path, tmp: Path) -> Tuple[Optional[Command], str, str]:
    """Return (command, display, reason_if_none)."""
    reasons: List[str] = []
    for fn in (node_runner, python_runner, go_runner, java_runner):
        cmd, info = fn(root)
        if cmd:
            return cmd, info, ""
        if info:
            reasons.append(info)
    cmd, info = dotnet_runner(root, tmp)
    if cmd:
        return cmd, info, ""
    if info:
        reasons.append(info)
    return None, "", "; ".join(reasons) or (
        "no known test runner — set `coverage_command:` in .agentic-quality-gate.yml"
    )


def newest_source_mtime(changed_file: Optional[Path], root: Path) -> float:
    if not changed_file or not changed_file.is_file():
        return 0.0
    newest = 0.0
    for ln in changed_file.read_text().splitlines():
        p = root / ln.strip()
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            continue
    return newest


def execute(cmd: Command, root: Path, timeout: int) -> Tuple[int, str]:
    shell = isinstance(cmd, str)
    env = dict(os.environ, CI=os.environ.get("CI", "1"), FORCE_COLOR="0")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=root,
            shell=shell,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        return 127, f"failed to start: {exc}"
    tail: List[str] = []
    timed_out = threading.Event()

    def _kill() -> None:
        timed_out.set()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()

    watchdog = threading.Timer(timeout, _kill)
    watchdog.daemon = True
    watchdog.start()
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            tail.append(line.rstrip())
            tail[:] = tail[-25:]
            print(f"    | {line.rstrip()}", file=sys.stderr, flush=True)
        proc.wait()
    finally:
        watchdog.cancel()
    if timed_out.is_set():
        return 124, f"timed out after {timeout}s"
    return proc.returncode or 0, "\n".join(tail[-8:])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo_root")
    ap.add_argument("status_out")
    ap.add_argument("--mode", choices=["run", "auto"], default="run")
    ap.add_argument("--command", default=os.environ.get("AGENTIC_COVERAGE_COMMAND", ""))
    ap.add_argument("--timeout", type=int, default=int(os.environ.get("AGENTIC_COVERAGE_TIMEOUT", "900")))
    ap.add_argument("--changed-files")
    ap.add_argument("--tmp", default=os.environ.get("AGENTIC_TMP", "."))
    args = ap.parse_args()

    root = Path(args.repo_root).resolve()
    tmp = Path(args.tmp)
    status = {"ran": False, "command": None, "exit_code": None, "reason": None, "seconds": 0}

    if args.mode == "auto":
        disc = cl.discover([root, tmp], root)
        if disc.reports:
            newest_src = newest_source_mtime(
                Path(args.changed_files) if args.changed_files else None, root
            )
            if disc.newest_mtime >= newest_src:
                status["reason"] = "fresh coverage report exists — tests not re-run"
                log(status["reason"])
                Path(args.status_out).write_text(json.dumps(status, indent=2) + "\n")
                return 0
            log("coverage report is older than your changes — re-running tests")

    if args.command.strip():
        cmd: Optional[Command] = args.command.strip()
        shown, why = args.command.strip(), ""
    else:
        cmd, shown, why = detect(root, tmp)

    if not cmd:
        status["reason"] = why
        log(f"cannot run tests with coverage: {why}")
        Path(args.status_out).write_text(json.dumps(status, indent=2) + "\n")
        return 0

    log(f"running: {shown}  (timeout {args.timeout}s)")
    t0 = time.time()
    rc, detail = execute(cmd, root, args.timeout)
    status.update(
        ran=True,
        command=shown,
        exit_code=rc,
        seconds=round(time.time() - t0, 1),
        reason=None if rc == 0 else detail,
    )
    if rc == 0:
        log(f"tests finished in {status['seconds']}s")
    else:
        log(f"tests exited {rc} ({detail.splitlines()[-1] if detail else 'see log'}) — "
            "using whatever coverage was written")
    Path(args.status_out).write_text(json.dumps(status, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
