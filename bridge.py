"""The only module that imports the Agent Perry project (``agent_smith``).

The viewer shows what the project really does: budgets come from its
config files, the sandbox status from a real sandbox worker, the tool lists
from its real MCP servers, and live runs are the real agents. Run the viewer
from the project root with the project's environment (``make visual``).
"""

from __future__ import annotations

import importlib
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, List, Optional, Tuple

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
