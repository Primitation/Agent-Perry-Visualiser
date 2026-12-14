"""Elements of the Project page: how Agent Perry is built, its budgets,
the live sandbox hardening, and the tools each MCP server exposes."""

from __future__ import annotations

from typing import List

import molecules
import theme
from canvas import Canvas, Rect
from models import ProjectInfo
from molecules import Line, fmt_int, fmt_seconds, truncate

# The agent, top to bottom: what calls what (README "System architecture").
ARCHITECTURE = [
    ("agent_mbpp / agent_swebench", "CLI: task.json → solution.json"),
    ("  └ Agent loop", "Thought → Code → Observation, budgets checked first"),
    ("     ├ LLM client", "OpenAI-compatible, key rotation, retries, fallback"),
    ("     ├ Extraction", "```python, <invoke>, <tool_call>, ReAct → Python"),
    ("     ├ Recorder", "solution.json rewritten after every step"),
    ("     └ Sandbox", "parent: timeout, truncation, explicit notes"),
    ("        ├ worker", "LLM code: policy + Landlock + netns + rlimits"),
    ("        └ MCP bridge", "stdio / HTTP client → tools as functions"),
    ("           ├ mcp_tools_mbpp", "run_tests"),
    ("           └ mcp_tools_swebench", "files, search, tests, patch (docker exec)"),
]

LAYER_NAMES = {
    "network_namespace": "network namespace", "socket_patch": "socket patch",
    "landlock": "Landlock (filesystem, TCP)", "rlimit_memory": "memory limit",
    "rlimit_processes": "no new processes", "rlimit_file_size": "file size limit",
    "rlimit_core": "no core dumps", "no_new_privs": "no new privileges",
    "parent_death_signal": "dies with the agent",
}


def architecture(canvas: Canvas, rect: Rect) -> None:
    inner = molecules.frame(canvas, rect, "Architecture", False)
    left = max(len(a) for a, _ in ARCHITECTURE) + 2
    for i, (part, job) in enumerate(ARCHITECTURE[:inner.h]):
        y = inner.y + i
        tree = part.rstrip()
        name_at = len(tree) - len(tree.lstrip(" ├└─│"))
        canvas.put(inner.x, y, tree[:name_at], theme.FAINT)
        canvas.put(inner.x + name_at, y, tree[name_at:], theme.HEADING if i == 0 else theme.BASE)
        canvas.put(inner.x + left, y, truncate(job, inner.w - left), theme.MUTED)


def budgets(canvas: Canvas, rect: Rect, info: ProjectInfo) -> None:
    inner = molecules.frame(canvas, rect, "Budgets", False, note="config/agent_*.json")
    if inner.h <= 0:
        return
    cols = ("steps", "input", "output", "time")
    col_w = max(10, (inner.w - 10) // len(cols))
    for j, c in enumerate(cols):
        canvas.put(inner.x + 10 + j * col_w, inner.y, c.rjust(col_w - 1), theme.HEADING)
    for i, (bench, lim) in enumerate(sorted(info.limits.items())):
        y = inner.y + 1 + i
        canvas.put(inner.x, y, bench, theme.BASE)
        values = (str(lim.iterations), fmt_int(lim.input_tokens), fmt_int(lim.output_tokens),
                  fmt_seconds(lim.seconds))
        for j, v in enumerate(values):
            canvas.put(inner.x + 10 + j * col_w, y, v.rjust(col_w - 1), theme.BASE)
    y = inner.y + 2 + len(info.limits)
    if info.default_model and y < inner.y + inner.h:
        molecules.labeled_value(canvas, inner.x, y, inner.w, "default model",
                                truncate(info.default_model, inner.w - 16), theme.BASE)
    if "config" in info.errors and y + 1 < inner.y + inner.h:
        canvas.put(inner.x, y + 1, truncate(f"{theme.ICON_ERR} {info.errors['config']}", inner.w), theme.ERR)


def sandbox(canvas: Canvas, rect: Rect, info: ProjectInfo, spinner: str) -> None:
    """Each hardening layer as reported by a real sandbox worker."""
    inner = molecules.frame(canvas, rect, "Sandbox", False, note="live check")
    if inner.h <= 0:
        return
    if "sandbox" in info.loading:
        canvas.put(inner.x, inner.y, f"{spinner} Starting a sandbox worker…", theme.MUTED)
        return
    if "sandbox" in info.errors:
        for i, ln in enumerate(molecules.wrap(f"{theme.ICON_ERR} {info.errors['sandbox']}", inner.w)[:inner.h]):
            canvas.put(inner.x, inner.y + i, ln, theme.ERR)
        return
    y = inner.y
    for key, value in info.hardening.items():
        if y >= inner.y + inner.h:
            return
        on = str(value).startswith(theme.LAYER_ON)
        glyph, style = (theme.ICON_OK, theme.OK) if on else (theme.ICON_WARN, theme.WARN)
        canvas.put(inner.x, y, glyph, style)
        name = LAYER_NAMES.get(key, key)
        canvas.put(inner.x + 2, y, truncate(name, inner.w // 2), theme.BASE)
        detail = str(value)[len("on"):].strip(" ()") if on else str(value)
        canvas.put(inner.x + 2 + inner.w // 2, y, truncate(detail, inner.w - inner.w // 2 - 2), theme.MUTED)
        y += 1
    cfg = info.sandbox
    if cfg and y + 2 < inner.y + inner.h:
        y += 1
        molecules.labeled_value(canvas, inner.x, y, inner.w, "timeout · memory",
                                f"{cfg.get('max_execution_time_seconds')} s · {cfg.get('max_memory_mb')} MB",
                                theme.BASE)
        y += 1
        dirs = ", ".join(cfg.get("allowed_directories") or [])
        molecules.labeled_value(canvas, inner.x, y, inner.w, "directories", truncate(dirs, inner.w - 13), theme.BASE)


def tools(canvas: Canvas, rect: Rect, info: ProjectInfo, scroll: int, focused: bool, spinner: str) -> int:
    """Signatures of every tool, discovered from the running MCP servers."""
    inner = molecules.frame(canvas, rect, "MCP tools", focused, note="from the servers' schemas")
    lines: List[Line] = []
    none = theme.CODE_GUTTER
    for bench in ("mbpp", "swebench"):
        key = f"tools:{bench}"
        if lines:
            lines.append(("", "", theme.BASE, none))
        lines.append(("", f"mcp_tools_{bench}.py", theme.HEADING, none))
        if key in info.loading:
            lines.append(("", f"{spinner} connecting…", theme.MUTED, none))
        elif key in info.errors:
            lines.append(("", f"{theme.ICON_ERR} {info.errors[key]}", theme.ERR, none))
        for t in info.tools.get(bench, []):
            lines.append(("", t.signature, theme.ACCENT, none))
            for ln in molecules.wrap(t.description, inner.w - 2):
                lines.append(("", "  " + ln, theme.MUTED, none))
    lines += [("", "", theme.BASE, none), ("", "final_answer(answer: str)", theme.ACCENT, none),
              ("", "  built into the sandbox, not an MCP tool", theme.MUTED, none)]
    return molecules.text_block(canvas, inner, lines, scroll)
