"""Elements of the VM page: the job's steps, the VM's state and how to use
it, and the job log."""

from __future__ import annotations

from typing import List, Optional, Tuple

import molecules
import overlays
import theme
import vm
import vm_plan
from canvas import Canvas, Rect
from molecules import Line, truncate

STEP_GLYPHS = {vm.TODO: ("○", theme.MUTED), vm.DONE: (theme.ICON_OK, theme.OK),
               vm.SKIPPED: (theme.ICON_OK, theme.MUTED), vm.FAILED: (theme.ICON_ERR, theme.ERR)}


def steps(canvas: Canvas, rect: Rect, machine: vm.LlmVm, spinner: str) -> None:
    title = {"create": "Create", "start": "Start", "stop": "Stop", "destroy": "Delete", "repair": "Repair",
             "tunnel": "Tunnel", "model": "Switch model"}.get(machine.job, "Steps")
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
    for ln in molecules.wrap("A Qwen3 model in a small Debian VM (no graphics), sized for this PC, reached "
                             "through an SSH tunnel and protected by an API key. Optional: an online "
                             "provider's key works too (4 Keys).", w):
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
    molecules.heading(canvas, inner.x, y, "Model and size", w)
    y += 1
    for label, value in settings_rows(machine):
        if y >= inner.y + inner.h:
            return
        molecules.labeled_value(canvas, inner.x, y, w, label, truncate(value, w - len(label) - 2), theme.BASE)
        y += 1
    y += 1
    usage = [
        ("Use it", theme.HEADING),
        (f"--model-name {machine.model_alias()}", theme.ACCENT),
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


def gb(value: int) -> str:
    return f"{value / vm_plan.GB:.1f} GB"


def settings_rows(machine: vm.LlmVm) -> List[Tuple[str, str]]:
    """This PC, the model (installed or chosen) and the VM's size."""
    h = machine.host
    kvm = "KVM ✓" if h.kvm else "KVM ✗"
    rows = [("this PC", f"{h.cpus} cores · {gb(h.ram)} RAM ({gb(h.ram_available)} free) · "
                        f"{h.disk_free / vm_plan.GB:.0f} GB disk free · {kvm}")]
    inst = machine.installed()
    if inst:
        plan = machine.plan_for(inst["alias"])
        rows += [("model", f"{plan.model.label} · {plan.speed} (estimate)"),
                 ("VM size", f"{inst['cpus']} vCPUs · {inst['memory_mb'] / 1024:.1f} GB · "
                             f"{int(inst['context']):,} tokens context")]
        if machine.needs_switch:
            plan = machine.plan_for(machine.wanted())
            what = "too small for it now" if machine.wanted() == inst["alias"] else machine.wanted() + " chosen"
            rows.append(("⚠ " + what, f"needs {plan.memory_mb / 1024:.1f} GB: m then Enter resizes"))
    else:
        plan = machine.plan_for(machine.wanted())
        rows += [("model (c creates)", f"{plan.model.label} · {plan.speed} (estimate)"),
                 ("VM size", f"{plan.cpus} vCPUs · {plan.memory_mb / 1024:.1f} GB · {plan.disk_gb} GB disk · "
                             f"{plan.context:,} tokens context")]
    rows += [("SSH · API", f"127.0.0.1:{vm.consts.VM_SSH_PORT} · {vm.base_url()}"), ("connection", vm.CONNECT)]
    return rows


def model_picker(canvas: Canvas, screen: Rect, plans: List[vm_plan.Plan], selected: int,
                 installed: Optional[str], recommended: Optional[str]) -> None:
    """Every local model: speed and what it is for; those this PC cannot run greyed, with why."""
    rows = []
    for p in plans:
        tag = " (installed)" if p.model.alias == installed else (" (recommended)" if p.model.alias == recommended
                                                                  else "")
        detail = p.reason if not p.ok else (p.warning or p.model.about)
        rows.append((p.model.label + tag, p.speed, detail, p))
    name_w = max(len(r[0]) for r in rows) + 2
    speed_w = max(len(r[1]) for r in rows) + 2
    width = min(screen.w - 4, name_w + speed_w + max(len(r[2]) for r in rows) + 6)
    rect = overlays.popup_rect(screen, width, len(rows) + 6)
    inner = molecules.frame(canvas, rect, "Local model · sized for this PC", True, popup=True)
    for i, (name, speed, detail, p) in enumerate(rows):
        y = inner.y + i
        if i == selected:
            canvas.put(inner.x - 1, y, " " * (inner.w + 1), theme.SELECTED_FOCUSED)
            canvas.put(inner.x - 1, y, theme.ICON_SELECT, theme.SELECTED_FOCUSED)
        bg = theme.RAISED
        base = theme.SELECTED_FOCUSED if i == selected else (theme.POPUP if p.ok else theme.FAINT.on(bg))
        canvas.put(inner.x, y, truncate(name, name_w - 1), base)
        speed_style = base if i == selected else (
            theme.FAINT.on(bg) if not p.ok else theme.WARN.on(bg) if p.warning else theme.OK.on(bg))
        canvas.put(inner.x + name_w, y, speed, speed_style)
        detail_style = base if i == selected else (
            theme.FAINT.on(bg) if not p.ok else theme.WARN.on(bg) if p.warning else theme.MUTED.on(bg))
        canvas.put(inner.x + name_w + speed_w, y, truncate(detail, inner.w - name_w - speed_w), detail_style)
    y = inner.y + len(rows) + 1
    canvas.put(inner.x, y, truncate("Speeds are estimates for this PC (k measures the installed model).", inner.w),
               theme.MUTED.on(theme.RAISED))
    canvas.put(inner.x, y + 1, truncate("↑ ↓ choose · Enter use it (resizes the VM if needed) · Esc cancel",
                                        inner.w), theme.MUTED.on(theme.RAISED))
