"""Plain data: a run's trace and its steps, budgets, providers and keys.

Nothing here draws or imports the project. ``Trace.load`` reads any
``solution.json`` written by the agents (the moulinette's SolutionOutput)
and never raises on a partial file (a live run rewrites it every step).
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

import theme

FINAL_MARK = "[final_answer received]"
_CALL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_NOT_TOOLS = {"print", "len", "range", "str", "int", "list", "dict", "set", "tuple", "sorted", "open",
              "enumerate", "zip", "map", "filter", "sum", "min", "max", "any", "all", "isinstance",
              "repr", "type", "abs", "round", "bool", "float", "def", "if", "for", "while", "return",
              "loads", "dumps", "join", "split", "strip", "format", "append", "get", "items", "keys",
              "values", "replace", "startswith", "endswith", "splitlines", "lower", "upper"}


@dataclass(frozen=True)
class Limits:
    iterations: int
    input_tokens: int
    output_tokens: int
    seconds: float


@dataclass
class Step:
    """One LLM call + one sandbox execution (the moulinette's StepMetrics)."""

    step: int
    input_tokens: int = 0
    output_tokens: int = 0
    request_time_ms: float = 0.0
    timestamp: str = ""
    model_name: str = ""
    api_url: str = ""
    llm_output: str = ""
    sandbox_input: str = ""
    sandbox_output: str = ""
    retries: int = 0

    @classmethod
    def from_dict(cls, d: dict) -> "Step":
        return cls(
            step=int(d.get("step") or 0), input_tokens=int(d.get("input_tokens") or 0),
            output_tokens=int(d.get("output_tokens") or 0), request_time_ms=float(d.get("request_time_ms") or 0),
            timestamp=str(d.get("timestamp") or ""), model_name=str(d.get("model_name") or ""),
            api_url=str(d.get("api_url") or ""), llm_output=str(d.get("llm_output") or ""),
            sandbox_input=str(d.get("sandbox_input") or ""), sandbox_output=str(d.get("sandbox_output") or ""),
            retries=int(d.get("retries") or 0),
        )

    @property
    def thought(self) -> str:
        """The prose before the first code block (``Thought:`` removed)."""
        text = self.llm_output.split("```", 1)[0]
        text = re.sub(r"^\s*Thought:\s*", "", text.strip())
        return text.strip()

    @property
    def tools(self) -> List[str]:
        """Functions called in the code, in order, without builtins."""
        try:
            tree = ast.parse(self.sandbox_input)
        except SyntaxError:  # still show something for code that did not parse
            names = _CALL.findall(self.sandbox_input)
        else:
            calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
            calls.sort(key=lambda n: (n.lineno, n.col_offset))
            names = [n.func.id for n in calls]  # type: ignore[attr-defined]
        seen: List[str] = []
        for name in names:
            if name not in _NOT_TOOLS and name not in seen:
                seen.append(name)
        return seen

    @property
    def final(self) -> bool:
        return FINAL_MARK in self.sandbox_output

    @property
    def error(self) -> bool:
        return "[error]" in self.sandbox_output

    @property
    def interpreted(self) -> bool:
        return "[how your reply was interpreted]" in self.sandbox_output

    @property
    def noted(self) -> bool:
        return "[sandbox notes]" in self.sandbox_output

    @property
    def no_code(self) -> bool:
        return not self.sandbox_input.strip()


@dataclass
class Trace:
    """A whole run: the SolutionOutput fields the viewer uses."""

    path: str
    task_id: str = "?"
    benchmark: str = "?"
    success: bool = False
    solution: str = ""
    iterations: int = 0
    total_requests: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_time_seconds: float = 0.0
    system_prompt: str = ""
    error: Optional[str] = None
    timestamp: str = ""
    steps: List[Step] = field(default_factory=list)
    validated: Optional[bool] = None  # moulinette verdict when known

    @classmethod
    def from_dict(cls, path: str, d: dict) -> "Trace":
        steps = [Step.from_dict(s) for s in d.get("steps") or [] if isinstance(s, dict)]
        return cls(
            path=path, task_id=str(d.get("task_id", "?")), benchmark=str(d.get("benchmark", "?")),
            success=bool(d.get("success")), solution=str(d.get("solution") or ""),
            iterations=int(d.get("iterations") or len(steps)), total_requests=int(d.get("total_requests") or 0),
            total_input_tokens=int(d.get("total_input_tokens") or 0),
            total_output_tokens=int(d.get("total_output_tokens") or 0),
            total_time_seconds=float(d.get("total_time_seconds") or 0.0),
            system_prompt=str(d.get("system_prompt") or ""), error=d.get("error"),
            timestamp=str(d.get("timestamp") or ""), steps=steps,
        )

    @classmethod
    def load(cls, path: str | Path) -> Optional["Trace"]:
        """The trace in ``path``, or None if it is not a solution file (yet)."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or "steps" not in data or "benchmark" not in data:
            return None
        trace = cls.from_dict(str(path), data)
        trace.validated = _verdict(Path(path).parent)
        return trace

    @property
    def model(self) -> str:
        return next((s.model_name for s in self.steps if s.model_name), "")

    @property
    def provider(self) -> str:
        url = next((s.api_url for s in self.steps if s.api_url), "")
        return urlparse(url).hostname or url

    @property
    def state(self) -> str:
        if self.validated is not None:
            return theme.SOLVED if self.validated else theme.FAILED
        if self.error and not self.success:
            return theme.FAILED
        return theme.SOLVED if self.success else theme.UNSOLVED

    def totals_at(self, index: int) -> tuple[int, int]:
        """Cumulative input / output tokens up to step ``index`` (0-based, inclusive)."""
        upto = self.steps[: index + 1]
        return sum(s.input_tokens for s in upto), sum(s.output_tokens for s in upto)

    @property
    def patch_files(self) -> List[str]:
        return re.findall(r"^diff --git a/(\S+) b/", self.solution, flags=re.M)

    @property
    def retries(self) -> int:
        return sum(s.retries for s in self.steps)


def _verdict(folder: Path) -> Optional[bool]:
    """``passed`` from a benchmark ``run.json``, or the moulinette's validation.log."""
    run = folder / "run.json"
    if run.exists():
        try:
            return bool(json.loads(run.read_text()).get("passed"))
        except (OSError, ValueError):
            pass
    log = folder / "validation.log"
    if log.exists():
        try:
            text = log.read_text(errors="replace")
        except OSError:
            return None
        if "Overall:" in text:
            return "Overall: PASSED" in text
    return None


@dataclass
class Provider:
    """A provider of ``config/models.json`` and the keys found for it."""

    name: str
    base_url: str
    env_names: List[str]
    keys: List["KeyEntry"] = field(default_factory=list)


@dataclass
class KeyEntry:
    """One API key: where it comes from and the last check of it."""

    env_name: str
    value: str
    source: str                       # ".env" or "environment"
    status: str = theme.KEY_UNCHECKED
    detail: str = ""
    latency_ms: Optional[float] = None


@dataclass
class Tool:
    signature: str
    description: str


@dataclass
class ProjectInfo:
    """What the Project page shows (filled by the bridge, maybe in parts)."""

    limits: Dict[str, Limits] = field(default_factory=dict)
    default_model: str = ""
    default_provider: str = ""
    sandbox: Dict[str, object] = field(default_factory=dict)
    hardening: Dict[str, str] = field(default_factory=dict)
    tools: Dict[str, List[Tool]] = field(default_factory=dict)
    errors: Dict[str, str] = field(default_factory=dict)
    loading: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class TaskChoice:
    """A task for a new run: a task file, or a new one from the moulinette."""

    label: str
    path: str = ""
    dump: str = ""          # "mbpp" / "swebench": ask the moulinette for a random task


@dataclass(frozen=True)
class ModelChoice:
    """A model for a new run, and whether it can be used now."""

    label: str
    model: str
    url: str
    ready: bool
    note: str = ""          # why it is not ready, or where it runs
    local_vm: bool = False
