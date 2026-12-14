"""Elements of the Runs and Trace pages.

Runs: the list of runs (saved and live) and a run's summary with its
budget gauges. Trace: the steps of one run, one step's Thought / Code /
Observation, and the budget as it stood at that step.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

import consts
import molecules
import theme
from canvas import Canvas, Rect
from models import Limits, Step, Trace
from molecules import Line, fmt_int, fmt_seconds, truncate
from runs import LiveRun


# --------------------------------------------------------------- Runs
def run_label(trace: Trace) -> str:
    model = trace.model.rsplit("/", 1)[-1] or "?"
    return f"{trace.task_id}  {model}"


def run_list(canvas: Canvas, rect: Rect, traces: Sequence[Trace], live: Optional[LiveRun],
             selected: int, focused: bool, spinner: str) -> None:
    """Live run first (when there is one), then saved runs, newest first."""
    count = len(traces) + (1 if live else 0)
    inner = molecules.frame(canvas, rect, "Runs", focused, note=f"{count} runs" if count else "")
    if inner.h <= 0:
        return
    if not count:
        molecules.centered(canvas, inner, [
            ("No run found.", theme.MUTED),
            ("Run an agent, or open one with --solution FILE", theme.ACCENT)])
        return
    rows: List[tuple] = []
    if live:
        glyph = spinner if not live.finished else theme.STATE_GLYPHS[live.state]
        rows.append((glyph, f"live · {live.title}", theme.STATE_STYLES[live.state]))
    for t in traces:
        rows.append((theme.STATE_GLYPHS[t.state], run_label(t), theme.STATE_STYLES[t.state]))
    top = molecules.scroll_window(selected, len(rows), inner.h)
    for i, (glyph, text, style) in enumerate(rows[top:top + inner.h]):
        y, index = inner.y + i, top + i
        if index == selected:
            molecules.list_row(canvas, inner, y, f"{glyph} {text}", True, focused)
        else:
            canvas.put(inner.x, y, glyph, style)
            canvas.put(inner.x + 2, y, truncate(text, inner.w - 2), theme.BASE)


def run_summary(canvas: Canvas, rect: Rect, trace: Optional[Trace], limits: Optional[Limits],
                live: Optional[LiveRun], now: float) -> None:
    """Task, model, verdict, the four budgets, and the answer's head."""
    inner = molecules.frame(canvas, rect, "Run", False)
    if inner.h <= 0:
        return
    if trace is None:
        text = "Waiting for the first step…" if live and not live.finished else "Select a run."
        molecules.centered(canvas, inner, [(text, theme.MUTED)])
        return
    w, y = inner.w, inner.y
    canvas.put(inner.x, y, truncate(f"{trace.task_id} {theme.ICON_SEP} {trace.benchmark}", w), theme.HEADING)
    y += 1
    for label, value in (("model", trace.model or "–"), ("provider", trace.provider or "–")):
        molecules.labeled_value(canvas, inner.x, y, w, label, truncate(value, w - 10), theme.BASE)
        y += 1
    state = trace.state
    verdict = {theme.SOLVED: "solved", theme.UNSOLVED: "not solved", theme.FAILED: "failed"}.get(state, state)
    if trace.validated is not None:
        verdict += " (moulinette)" if trace.validated else " (moulinette: FAILED)"
    elif live is not None and not live.finished:
        verdict = "running"
    molecules.status(canvas, inner.x, y, theme.STATE_GLYPHS[state], verdict, theme.STATE_STYLES[state], w)
    y += 2
    if limits is not None:
        elapsed = live.elapsed(now) if live is not None and not live.finished else trace.total_time_seconds
        gauges = [
            ("steps", trace.iterations, limits.iterations, f"{trace.iterations} / {limits.iterations}"),
            ("input", trace.total_input_tokens, limits.input_tokens,
             f"{fmt_int(trace.total_input_tokens)} / {fmt_int(limits.input_tokens)}"),
            ("output", trace.total_output_tokens, limits.output_tokens,
             f"{fmt_int(trace.total_output_tokens)} / {fmt_int(limits.output_tokens)}"),
            ("time", elapsed, limits.seconds, f"{fmt_seconds(elapsed)} / {fmt_seconds(limits.seconds)}"),
        ]
        for label, value, limit, text in gauges:
            if y >= inner.y + inner.h:
                return
            molecules.budget_gauge(canvas, inner.x, y, w, label, value, limit, text)
            y += 1
        y += 1
    molecules.labeled_value(canvas, inner.x, y, w, "requests · retries",
                            f"{trace.total_requests} · {trace.retries}", theme.BASE)
    y += 2
    if trace.error:
        for line in molecules.wrap(f"{theme.ICON_ERR} {trace.error}", w)[:3]:
            canvas.put(inner.x, y, line, theme.ERR)
            y += 1
        y += 1
    if y >= inner.y + inner.h:
        return
    molecules.heading(canvas, inner.x, y, "Answer" if trace.benchmark == "mbpp" else "Patch", w)
    y += 1
    answer = trace.solution.splitlines() or ["(empty)"]
    lines: List[Line] = [("", ln, _diff_style(ln, trace.benchmark), theme.CODE_GUTTER) for ln in answer]
    molecules.text_block(canvas, Rect(inner.x, y, w, inner.y + inner.h - y), lines, 0)


def _diff_style(line: str, benchmark: str) -> theme.Style:
    if benchmark != "swebench":
        return theme.CODE
    if line.startswith("+") and not line.startswith("+++"):
        return theme.OK.on(theme.SURFACE)
    if line.startswith("-") and not line.startswith("---"):
        return theme.ERR.on(theme.SURFACE)
    return theme.CODE


# --------------------------------------------------------------- Trace
def step_glyph(step: Step) -> tuple:
    if step.final:
        return theme.ICON_OK, theme.OK
    if step.no_code:
        return "○", theme.MUTED
    if step.error:
        return theme.ICON_ERR, theme.ERR
    if step.interpreted or step.noted:
        return theme.ICON_WARN, theme.WARN
    return "●", theme.BASE


def step_list(canvas: Canvas, rect: Rect, trace: Optional[Trace], selected: int, focused: bool,
              thinking: bool, spinner: str) -> None:
    """``● 3  read_file, edit_file   2.1k``: one row per step, tools called."""
    n = len(trace.steps) if trace else 0
    inner = molecules.frame(canvas, rect, "Steps", focused, note=f"{n} steps" if n else "")
    if inner.h <= 0:
        return
    if not n and not thinking:
        molecules.centered(canvas, inner, [("No step yet.", theme.MUTED)])
        return
    steps = trace.steps if trace else []
    rows = len(steps) + (1 if thinking else 0)
    top = molecules.scroll_window(selected, rows, inner.h)
    num_w = len(str(rows))
    for i in range(top, min(rows, top + inner.h)):
        y = inner.y + i - top
        if i == len(steps):  # the call in flight
            canvas.put(inner.x, y, f"{spinner} {str(i + 1).rjust(num_w)}  thinking…", theme.MUTED)
            continue
        s = steps[i]
        glyph, gstyle = step_glyph(s)
        tools = ", ".join(s.tools) or ("no code" if s.no_code else "python")
        tokens = f"{s.input_tokens / 1000:.1f}k"
        body = truncate(f"{str(s.step).rjust(num_w)}  {tools}", inner.w - len(tokens) - 3)
        if i == selected:
            molecules.list_row(canvas, inner, y, f"{glyph} {body}", True, focused)
            canvas.put(inner.x + inner.w - len(tokens), y, tokens,
                       theme.SELECTED_FOCUSED if focused else theme.SELECTED)
        else:
            canvas.put(inner.x, y, glyph, gstyle)
            canvas.put(inner.x + 2, y, body, theme.BASE)
            canvas.put(inner.x + inner.w - len(tokens), y, tokens, theme.MUTED)


def step_lines(step: Step, width: int) -> List[Line]:
    """Thought, Code (numbered, on a raised strip) and Observation as lines."""
    lines: List[Line] = []
    none = theme.CODE_GUTTER

    def section(title: str) -> None:
        if lines:
            lines.append(("", "", theme.BASE, none))
        lines.append(("", title, theme.HEADING, none))

    section("Thought")
    for ln in molecules.wrap(step.thought or "(no thought written)", width):
        lines.append(("", ln, theme.THOUGHT if step.thought else theme.MUTED, none))
    section("Code")
    if step.no_code:
        lines.append(("", "(no code was found in the reply)", theme.MUTED, none))
    for n, ln in enumerate(step.sandbox_input.splitlines(), 1):
        lines.append((str(n), ln.expandtabs(4), theme.CODE, none))
    section("Observation")
    style = theme.OBSERVATION
    for raw in step.sandbox_output.splitlines() or ["(empty)"]:
        if raw.startswith("[error]"):
            style = theme.ERR
        elif raw.startswith(("[sandbox notes]", "[how your reply was interpreted]")):
            style = theme.NOTE
        elif raw.startswith("[final_answer received]"):
            style = theme.OK
        elif raw.startswith("[budget]"):
            style = theme.FAINT
        for ln in molecules.wrap(raw.expandtabs(4), width) or [""]:
            lines.append(("", ln, style, none))
    return lines


def step_detail(canvas: Canvas, rect: Rect, step: Optional[Step], scroll: int, focused: bool,
                title: str) -> int:
    inner = molecules.frame(canvas, rect, title, focused,
                            note=f"{step.request_time_ms / 1000:.3g} s · {step.retries} retries" if step else "")
    if inner.h <= 0:
        return 0
    if step is None:
        molecules.centered(canvas, inner, [("No step selected.", theme.MUTED),
                                           ("Pick a run in Runs (1), then Enter", theme.ACCENT)])
        return 0
    return molecules.text_block(canvas, inner, step_lines(step, inner.w - 5), scroll)


def prompt_view(canvas: Canvas, rect: Rect, trace: Trace, scroll: int, focused: bool) -> int:
    """The full system prompt (what the evaluators read for provenance)."""
    inner = molecules.frame(canvas, rect, "System prompt", focused,
                            note=f"{len(trace.system_prompt):,} chars")
    lines: List[Line] = [("", ln, theme.BASE, theme.CODE_GUTTER)
                         for raw in (trace.system_prompt or "(empty)").splitlines()
                         for ln in (molecules.wrap(raw, inner.w) or [""])]
    return molecules.text_block(canvas, inner, lines, scroll)


def budget_at(canvas: Canvas, rect: Rect, trace: Optional[Trace], index: int, limits: Optional[Limits],
              live: Optional[LiveRun], now: float) -> None:
    """The budgets as they stood after the selected step, the tokens per
    step, and (live) the agent's log."""
    inner = molecules.frame(canvas, rect, "Budget", False)
    if inner.h <= 0 or trace is None or not trace.steps:
        if inner.h > 0:
            _log(canvas, inner, live, now)
        return
    index = max(0, min(index, len(trace.steps) - 1))
    used_in, used_out = trace.totals_at(index)
    w, y = inner.w, inner.y
    canvas.put(inner.x, y, f"after step {index + 1} of {len(trace.steps)}", theme.MUTED)
    y += 1
    if limits is not None:
        for label, value, limit in (("steps", index + 1, limits.iterations),
                                    ("input", used_in, limits.input_tokens),
                                    ("output", used_out, limits.output_tokens)):
            molecules.budget_gauge(canvas, inner.x, y, w, label, value, limit,
                                   f"{fmt_int(value)} / {fmt_int(limit)}")
            y += 1
    step = trace.steps[index]
    y += 1
    for label, value in (("tokens", f"{fmt_int(step.input_tokens)} in · {fmt_int(step.output_tokens)} out"),
                         ("request", f"{step.request_time_ms / 1000:.3g} s"),
                         ("retries", str(step.retries))):
        molecules.labeled_value(canvas, inner.x, y, w, label, value, theme.BASE)
        y += 1
    y += 1
    if y + 3 < inner.y + inner.h:
        molecules.heading(canvas, inner.x, y, "Input tokens per step", w)
        y += 1
        top = max(s.input_tokens for s in trace.steps) or 1
        spark = "".join(molecules.level(s.input_tokens / top) for s in trace.steps)[-w:]
        offset = max(0, len(trace.steps) - w)
        for i, ch in enumerate(spark):
            style = theme.TAG if i + offset == index else theme.ACCENT
            canvas.put(inner.x + i, y, ch, style)
        y += 2
    if live is not None:
        _log(canvas, Rect(inner.x, y, w, inner.y + inner.h - y), live, now)


def _log(canvas: Canvas, rect: Rect, live: Optional[LiveRun], now: float) -> None:
    if live is None or rect.h < 2:
        return
    age = now - live.updated if live.updated else None
    head = "Agent log"
    if not live.finished and age is not None:
        head += f" {theme.ICON_SEP} updated {age:.0f} s ago"
    canvas.put(rect.x, rect.y, truncate(head, rect.w), theme.HEADING)
    if not live.finished and age is not None and age > consts.STALE_SECONDS:
        canvas.put(rect.x + rect.w - 7, rect.y, f"{theme.ICON_WARN} stale", theme.WARN)
    lines = list(live.log)[-(rect.h - 1):]
    for i, ln in enumerate(lines):
        canvas.put(rect.x, rect.y + 1 + i, truncate(ln, rect.w), theme.MUTED)
