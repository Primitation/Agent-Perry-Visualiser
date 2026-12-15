"""The only module that imports the Agent Perry project (``agent_smith``).

The viewer shows what the project really does: budgets come from its
config files, the sandbox status from a real sandbox worker, the tool lists
from its real MCP servers, and live runs are the real agents. Run the viewer
from the project root with the project's environment (``make visual``).
"""

from __future__ import annotations

import importlib
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, List, Optional, Tuple
from urllib.parse import urlparse

import consts
from models import Limits, ProjectInfo, Tool

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BENCHMARKS = ("mbpp", "swebench")
SERVERS = {"mbpp": "mcp_tools_mbpp.py", "swebench": "mcp_tools_swebench.py"}


class BridgeError(Exception):
    """The project cannot be imported or used."""


def _project() -> None:
    try:
        importlib.import_module("agent_smith.config")
    except ImportError as exc:
        raise BridgeError(f"cannot import Agent Perry from {ROOT} ({exc}); run the viewer from the "
                          "project root with `make visual`") from exc


def load_env() -> None:
    _project()
    from agent_smith.config import load_environment
    load_environment(None)


def env_path() -> Path:
    return ROOT / ".env"


# --------------------------------------------------------------- config
def limits() -> dict:
    """Budget per benchmark from ``config/agent_*.json`` (moulinette limits if unreadable)."""
    out = {b: Limits(*consts.DEFAULT_LIMITS[b]) for b in BENCHMARKS}
    try:
        _project()
        from agent_smith.config import AgentConfig
        for b in BENCHMARKS:
            c = AgentConfig.load(b)
            out[b] = Limits(c.max_iterations, c.max_input_tokens, c.max_output_tokens, c.time_limit_s)
    except Exception:  # noqa: BLE001 - defaults are fine for display
        pass
    return out


def provider_envs() -> List[Tuple[str, str, List[str]]]:
    """``(name, base_url, env names)`` of every provider in ``config/models.json``."""
    _project()
    from agent_smith.config import ModelsConfig
    return [(p.name, p.base_url, list(p.api_key_envs)) for p in ModelsConfig.load().providers]


def defaults() -> Tuple[str, str]:
    """Default ``(model, provider base URL)``."""
    _project()
    from agent_smith.config import ModelsConfig, env_first
    m = ModelsConfig.load()
    prov = m.provider_by_name(m.default_provider)
    model = env_first("AGENT_MODEL_NAME", "MODEL_NAME") or m.default_model
    url = env_first("AGENT_PROVIDER_URL", "PROVIDER_URL") or (prov.base_url if prov else "")
    return model, url


# --------------------------------------------------------------- project page
def load_project(info: ProjectInfo, done: Callable[[], None] = lambda: None) -> None:
    """Fill ``info`` in the background: config first, then sandbox, then tools."""
    info.loading = ["sandbox"] + [f"tools:{b}" for b in BENCHMARKS]
    info.limits = limits()
    try:
        info.default_model, info.default_provider = defaults()
    except Exception as exc:  # noqa: BLE001
        info.errors["config"] = str(exc)

    def work() -> None:
        _sandbox(info)
        for b in BENCHMARKS:
            _tools(info, b)
        done()

    threading.Thread(target=work, daemon=True).start()


def _sandbox(info: ProjectInfo) -> None:
    try:
        _project()
        from agent_smith.config import SandboxConfig
        from agent_smith.sandbox import Sandbox
        cfg = SandboxConfig.load(None)
        info.sandbox = cfg.model_dump()
        with Sandbox(cfg) as sandbox:
            info.hardening = dict(sandbox.hardening)
    except Exception as exc:  # noqa: BLE001 - shown in the panel
        info.errors["sandbox"] = f"{type(exc).__name__}: {exc}"
    finally:
        info.loading.remove("sandbox")


def _tools(info: ProjectInfo, benchmark: str) -> None:
    key = f"tools:{benchmark}"
    try:
        _project()
        from agent_smith.sandbox import MCPBridge
        from agent_smith.sandbox.manual import signature
        server = f"{sys.executable} {ROOT / SERVERS[benchmark]}"
        with tempfile.TemporaryDirectory() as tmp, \
                MCPBridge(stdio_command=server, env={"TESTBED_PATH": tmp},
                          connect_timeout_s=consts.TOOLS_TIMEOUT) as mcp:
            info.tools[benchmark] = [Tool(signature(t), (t.description or "").strip().split("\n")[0])
                                     for t in mcp.list_tools()]
    except Exception as exc:  # noqa: BLE001
        info.errors[key] = f"{type(exc).__name__}: {exc}"
    finally:
        info.loading.remove(key)


# --------------------------------------------------------------- live runs
def agent_command(benchmark: str, task_file: str, output: str, model: Optional[str],
                  provider_url: Optional[str]) -> List[str]:
    """The exact command the moulinette runs (with the project's interpreter)."""
    if benchmark not in BENCHMARKS:
        raise BridgeError(f"unknown benchmark '{benchmark}' (mbpp or swebench)")
    cmd = [sys.executable, "-m", f"agent_{benchmark}", "--task-file", str(Path(task_file).resolve()),
           "--output", str(Path(output).resolve())]
    if model:
        cmd += ["--model-name", model]
    if provider_url:
        cmd += ["--provider-url", provider_url]
    return cmd


def benchmark_of(task_file: str) -> str:
    """``mbpp`` or ``swebench``, from the task's fields."""
    import json
    try:
        data = json.loads(Path(task_file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BridgeError(f"cannot read task {task_file}: {exc}") from exc
    if "instance_id" in data:
        return "swebench"
    if "task_definition" in data:
        return "mbpp"
    raise BridgeError(f"{task_file} is not an MBPP or SWE-bench task")


# --------------------------------------------------------------- new runs
def model_options() -> List[Tuple[str, str, str, bool]]:
    """``(label, model, base URL, has a key)``: the default model, then the
    benchmark's models (``config/benchmark.json``), without duplicates."""
    _project()
    import json
    import os
    from agent_smith.config import ModelsConfig
    models = ModelsConfig.load()
    model, url = defaults()
    rows = [(f"{model} (default)", model, url)]
    try:
        bench = json.loads((ROOT / "config" / "benchmark.json").read_text(encoding="utf-8"))
        rows += [(m["label"], m["model"], m["provider_url"]) for m in bench.get("models", [])]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    out, seen = [], set()
    for label, model, url in rows:
        if (model, url) in seen:
            continue
        seen.add((model, url))
        provider = models.provider_by_url(url)
        local = (urlparse(url).hostname or "") in ("localhost", "127.0.0.1", "::1")
        names = [f"{base}{suffix}" for base in provider.api_key_envs for suffix in [""] + [f"_{i}" for i in range(2, 21)]]
        out.append((label, model, url, local or any(os.environ.get(n) for n in names)))
    return out


def moulinette_dir() -> Optional[Path]:
    """The moulinette next to the project (it is not part of it), if any."""
    folder = ROOT / "moulinette"
    return folder if (folder / "pyproject.toml").exists() else None


def dump_task(benchmark: str, output: Path) -> Path:
    """Ask the moulinette for a random task (it downloads its dataset on first use)."""
    folder = moulinette_dir()
    if folder is None:
        raise BridgeError("no moulinette folder next to the project")
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(["uv", "run", "--python", consts.MOULINETTE_PYTHON,
                               "moulinette_eval", "dump", benchmark, "--output", str(output)],
                              cwd=folder, capture_output=True, text=True, timeout=consts.DUMP_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BridgeError(f"moulinette dump failed: {exc}") from exc
    if proc.returncode != 0 or not output.exists():
        last = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["no output"]
        raise BridgeError(f"moulinette dump failed: {last[0]}")
    return output
