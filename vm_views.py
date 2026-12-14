"""Elements of the VM page: the job's steps, the VM's state and how to use
it, and the job log."""

from __future__ import annotations

from typing import List, Optional, Tuple

import molecules
import theme
import vm
from canvas import Canvas, Rect
from molecules import Line, truncate

STEP_GLYPHS = {vm.TODO: ("○", theme.MUTED), vm.DONE: (theme.ICON_OK, theme.OK),
               vm.SKIPPED: (theme.ICON_OK, theme.MUTED), vm.FAILED: (theme.ICON_ERR, theme.ERR)}


def steps(canvas: Canvas, rect: Rect, machine: vm.LlmVm, spinner: str) -> None:
    title = {"create": "Create", "start": "Start", "stop": "Stop", "destroy": "Delete", "repair": "Repair",
             "tunnel": "Tunnel"}.get(machine.job, "Steps")
    inner = molecules.frame(canvas, rect, title, True, note="failed" if machine.job_error else "")
    if inner.h <= 0:
        return
    if not machine.steps:
        molecules.centered(canvas, inner, [("No job yet.", theme.MUTED), ("c creates the VM", theme.ACCENT)])
        return
    y = inner.y
    for step in machine.steps:
        if y >= inner.y + inner.h:
            break
        glyph, style = (spinner, theme.ACCENT) if step.state == vm.RUNNING else STEP_GLYPHS[step.state]
        canvas.put(inner.x, y, glyph, style)
        canvas.put(inner.x + 2, y, truncate(step.name, inner.w - 2),
                   theme.MUTED if step.state in (vm.TODO, vm.SKIPPED) else theme.BASE)
        y += 1
        if step.detail and y < inner.y + inner.h:
            canvas.put(inner.x + 2, y, truncate(step.detail, inner.w - 2),
                       theme.ERR if step.state == vm.FAILED else theme.FAINT)
            y += 1


def _check(ok: bool, busy: bool = False) -> Tuple[str, theme.Style]:
    if ok:
        return theme.ICON_OK, theme.OK
    return ("○", theme.MUTED) if not busy else ("◌", theme.INFO)


def overview(canvas: Canvas, rect: Rect, machine: vm.LlmVm, chat: Optional[Tuple[int, str, float]],
             probing: bool, missing: List[str]) -> None:
    inner = molecules.frame(canvas, rect, "Local LLM VM", False, note="llm-vm/")
    if inner.h <= 0:
        return
    w, y = inner.w, inner.y
    for ln in molecules.wrap("Qwen3-0.6B in a small Debian VM (no graphics), reached through an SSH tunnel "
                             "and protected by an API key. Optional: an online provider's key works too "
                             "(4 Keys).", w):
        canvas.put(inner.x, y, ln, theme.MUTED)
        y += 1
    y += 1
    if missing:
        canvas.put(inner.x, y, truncate(f"{theme.ICON_ERR} missing: {', '.join(missing)}", w), theme.ERR)
        y += 2
    st = machine.status
    molecules.heading(canvas, inner.x, y, "State" + (" (checking…)" if probing else ""), w)
    y += 1
    rows = [("VM defined", st.defined), ("running", st.running), ("SSH (127.0.0.1:%d)" % vm.consts.VM_SSH_PORT,
            st.ssh), ("tunnel" + (" (another process)" if st.tunnel_external else ""), st.tunnel), ("server answers with the key", st.model)]
    for label, ok in rows:
        glyph, style = _check(ok)
        canvas.put(inner.x, y, glyph, style)
        canvas.put(inner.x + 2, y, truncate(label, w - 2), theme.BASE if ok else theme.MUTED)
        y += 1
    if st.detail:
        canvas.put(inner.x, y, truncate(f"{theme.ICON_WARN} {st.detail}", w), theme.WARN)
        y += 1
    if chat is not None and y + 2 < inner.y + inner.h:
        y += 1
        code, text, seconds = chat
        molecules.heading(canvas, inner.x, y, "Test reply", w)
        y += 1
        if code == 200:
            canvas.put(inner.x, y, truncate(f"{theme.ICON_OK} {seconds:.1f} s · {text!r}", w), theme.OK)
        else:
            canvas.put(inner.x, y, truncate(f"{theme.ICON_ERR} HTTP {code} {text}", w), theme.ERR)
        y += 1
    y += 1
    if y >= inner.y + inner.h:
        return
    molecules.heading(canvas, inner.x, y, "Settings", w)
    y += 1
    for label, value in vm.Settings().rows.items():
        if y >= inner.y + inner.h:
            return
        molecules.labeled_value(canvas, inner.x, y, w, label, truncate(value, w - len(label) - 2), theme.BASE)
        y += 1
    y += 1
    usage = [
        ("Use it", theme.HEADING),
        (f"--model-name {vm.MODEL_ALIAS}", theme.ACCENT),
        (f"--provider-url {vm.base_url()}", theme.ACCENT),
        ("key: llm-vm/api-key (n on Runs passes it to the agent)", theme.MUTED),
        (f"console: virsh -c {vm.CONNECT} console {vm.NAME}", theme.MUTED),
        ("virt-manager: add the connection \"QEMU/KVM user session\"", theme.MUTED),
    ]
    for text, style in usage:
        if y >= inner.y + inner.h:
            return
        canvas.put(inner.x, y, truncate(text, w), style)
        y += 1


def log(canvas: Canvas, rect: Rect, machine: vm.LlmVm, scroll_end: bool = True) -> None:
    inner = molecules.frame(canvas, rect, "Log", False, note="llm-vm/vm.log")
    lines: List[Line] = []
    for raw in list(machine.log):
        style = theme.ERR if raw.startswith(theme.ICON_ERR) else (
            theme.OK if raw.startswith(theme.ICON_OK) else theme.MUTED)
        lines += [("", ln, style, theme.CODE_GUTTER) for ln in molecules.wrap(raw, inner.w) or [""]]
    if not lines:
        lines = [("", "Nothing yet.", theme.FAINT, theme.CODE_GUTTER)]
    molecules.text_block(canvas, inner, lines, len(lines) if scroll_end else 0)
