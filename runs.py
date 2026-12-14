"""Runs: saved ``solution.json`` files, and live runs of the agents.

A live run starts the real agent (``python -m agent_mbpp`` / ``agent_swebench``)
as a child process. The agent rewrites its ``solution.json`` after every
step, so the viewer simply re-reads that file: what you see is exactly what
the moulinette will get. The agent's progress log (stderr) is kept too.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Deque, Dict, Iterable, List, Optional

import consts
import theme
from models import TaskChoice, Trace

#: Where solution files are looked for, relative to the project root.
SEARCH = ("cache/*.json", "results/runs/*/*/solution.json", "evaluations/*/*/*/solution.json")
TASKS = ("cache/*task*.json", "results/runs/*/*/task.json", "evaluations/*/*/*/task.json")
#: The viewer's own folders (inside its clone, git-ignored there).
HERE = Path(__file__).resolve().parent
RUNS_DIR = HERE / "runs"
TASKS_DIR = HERE / "tasks"


def discover(root: Path, extra: Iterable[str] = ()) -> List[Trace]:
    """Every readable solution file, newest first."""
    paths = {p.resolve() for pattern in SEARCH for p in root.glob(pattern)}
    paths.update(p.resolve() for p in RUNS_DIR.glob("*.json"))
    paths.update(Path(e).resolve() for e in extra)
    traces = [t for t in (Trace.load(p) for p in sorted(paths)) if t is not None]
    traces.sort(key=lambda t: t.timestamp, reverse=True)
    return traces


def discover_tasks(root: Path) -> List[TaskChoice]:
    """Every MBPP / SWE-bench task file found, newest first."""
    paths = {p.resolve() for pattern in TASKS for p in root.glob(pattern)}
    paths.update(p.resolve() for p in TASKS_DIR.glob("*.json"))
    found = []
    for path in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if "instance_id" in data:
            label = f"swebench · {data['instance_id']}"
        elif "task_definition" in data:
            label = f"mbpp · {data.get('task_id', '?')}"
        else:
            continue
        try:
            where = path.relative_to(root)
        except ValueError:
            where = path.relative_to(HERE.parent) if HERE.parent in path.parents else path
        found.append(TaskChoice(f"{label}  ({where})", path=str(path)))
    return found


def task_file_for(trace: Trace) -> Optional[Path]:
    """The task the run solved, when it sits next to its solution."""
    folder = Path(trace.path).parent
    for name in ("task.json", f"{trace.benchmark}_task.json"):
        if (folder / name).exists():
            return folder / name
    return None


class LiveRun:
    """One agent process and the solution file it keeps rewriting."""

    def __init__(self, command: List[str], cwd: str, solution: Path, title: str,
                 env: Optional[Dict[str, str]] = None):
        self.command = command
        self.env = env or {}
        self.cwd = cwd
        self.solution = solution
        self.title = title
        self.log: Deque[str] = deque(maxlen=consts.LOG_LINES)
        self.trace: Optional[Trace] = None
        self.started = 0.0
        self.ended: Optional[float] = None
        self.exit_code: Optional[int] = None
        self.updated = 0.0           # when the trace last changed
        self._mtime = 0.0
        self._last_poll = 0.0
        self._proc: Optional[subprocess.Popen] = None

    # ------------------------------------------------------------ control
    def start(self) -> None:
        if self.solution.exists():
            self.solution.unlink()
        self.started = time.monotonic()
        self.log.append("$ " + " ".join(self.command))
        try:
            self._proc = subprocess.Popen(self.command, cwd=self.cwd, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.PIPE, text=True, errors="replace",
                                          start_new_session=True, env={**os.environ, **self.env})
        except OSError as exc:
            self.log.append(f"{theme.ICON_ERR} could not start: {exc}")
            self.exit_code, self.ended = 127, time.monotonic()
            return
        threading.Thread(target=self._read_log, daemon=True).start()

    def _read_log(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        with self._proc.stderr:
            for line in self._proc.stderr:
                self.log.append(line.rstrip("\n"))

    def stop(self) -> None:
        """SIGTERM, like the moulinette's timeout: the agent cleans up and writes its file."""
        if self._proc is not None and self._proc.poll() is None:
            try:
                os.killpg(self._proc.pid, signal.SIGTERM)
            except OSError:
                pass

    # ------------------------------------------------------------ state
    @property
    def finished(self) -> bool:
        return self.exit_code is not None

    @property
    def state(self) -> str:
        if not self.finished:
            return theme.LIVE
        if self.trace is None:
            return theme.FAILED
        return self.trace.state

    def elapsed(self, now: float) -> float:
        return (self.ended or now) - self.started if self.started else 0.0

    def poll(self, now: float) -> bool:
        """Re-read the solution file if it changed; return True if anything changed."""
        if now - self._last_poll < consts.POLL_SECONDS and not self._just_exited():
            return False
        self._last_poll = now
        changed = False
        try:
            mtime = self.solution.stat().st_mtime
        except OSError:
            mtime = 0.0
        if mtime and mtime != self._mtime:
            trace = Trace.load(self.solution)
            if trace is not None:
                self.trace, self._mtime, self.updated, changed = trace, mtime, now, True
        if self._proc is not None and self.exit_code is None and self._proc.poll() is not None:
            self.exit_code, self.ended, changed = self._proc.returncode, now, True
            self._mtime = 0.0  # read the final file once more
        return changed

    def _just_exited(self) -> bool:
        return self._proc is not None and self.exit_code is None and self._proc.poll() is not None
