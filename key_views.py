"""Elements of the Keys page: providers, their keys (masked) and how to
get more, plus the rules the assistant follows."""

from __future__ import annotations

from typing import List, Sequence

import keys
import molecules
import theme
from canvas import Canvas, Rect
from models import Provider
from molecules import Line, truncate


def provider_state(p: Provider) -> str:
    """Worst-first summary of a provider's keys."""
    if not p.keys:
        return theme.KEY_UNCHECKED
    states = {k.status for k in p.keys}
    for s in (theme.KEY_BAD, theme.KEY_CHECKING, theme.KEY_LIMITED, theme.KEY_OK):
        if s in states:
            return s
    return theme.KEY_UNCHECKED


def provider_list(canvas: Canvas, rect: Rect, providers: Sequence[Provider], selected: int,
                  focused: bool, spinner: str) -> None:
    inner = molecules.frame(canvas, rect, "Providers", focused,
                            note=f"{sum(len(p.keys) for p in providers)} keys")
    if inner.h <= 0:
        return
    if not providers:
        molecules.centered(canvas, inner, [("No provider configured.", theme.MUTED),
                                           ("Add one in config/models.json", theme.ACCENT)])
        return
    top = molecules.scroll_window(selected, len(providers), inner.h)
    for i, p in enumerate(providers[top:top + inner.h]):
        y, index = inner.y + i, top + i
        state = provider_state(p)
        glyph = spinner if state == theme.KEY_CHECKING else theme.KEY_GLYPHS[state]
        count = _count(p)
        body = truncate(p.name, inner.w - len(count) - 3)
        if index == selected:
            molecules.list_row(canvas, inner, y, f"{glyph} {body}", True, focused)
            canvas.put(inner.x + inner.w - len(count), y, count,
                       theme.SELECTED_FOCUSED if focused else theme.SELECTED)
        else:
            canvas.put(inner.x, y, glyph, theme.KEY_STYLES[state])
            canvas.put(inner.x + 2, y, body, theme.BASE)
            canvas.put(inner.x + inner.w - len(count), y, count, theme.MUTED if p.keys else theme.FAINT)


def _count(p: Provider) -> str:
    if not p.env_names:
        return "local"
    n = len(p.keys)
    return f"{n} key{'s' if n != 1 else ''}" if n else "no key"


def _no_key_text(p: Provider) -> str:
    if not p.env_names:
        return "Runs on this machine: no key needed."
    return "No key yet: o opens the page above, a adds the key you copied."


def provider_detail(canvas: Canvas, rect: Rect, p: Provider, key_index: int, focused: bool,
                    spinner: str, management: bool) -> None:
    """Where to get a key, the keys found (masked) and their last check."""
    inner = molecules.frame(canvas, rect, p.name, focused, note=p.base_url)
    if inner.h <= 0:
        return
    help_ = keys.help_for(p.name)
    w, y = inner.w, inner.y
    molecules.heading(canvas, inner.x, y, "Get a key", w)
    y += 1
    if help_.page:
        canvas.put(inner.x, y, truncate(help_.page, w), theme.LINK)
        y += 1
    for ln in molecules.wrap(help_.free, w):
        canvas.put(inner.x, y, ln, theme.MUTED)
        y += 1
    if p.env_names:
        for ln in molecules.wrap(f"saved as {', '.join(p.env_names)} (then _2, _3 …) in .env", w):
            canvas.put(inner.x, y, ln, theme.MUTED)
            y += 1
    y += 1
    molecules.heading(canvas, inner.x, y, "Keys", w)
    y += 1
    if not p.keys:
        for ln in molecules.wrap(_no_key_text(p), w):
            canvas.put(inner.x, y, ln, theme.MUTED)
            y += 1
        y += 1
    for i, k in enumerate(p.keys):
        if y >= inner.y + inner.h - 1:
            break
        glyph = spinner if k.status == theme.KEY_CHECKING else theme.KEY_GLYPHS[k.status]
        label = f"{k.env_name}  {keys.mask(k.value)}  {k.source}"
        if i == key_index and focused:
            molecules.list_row(canvas, inner, y, f"{glyph} {label}", True, True)
        else:
            canvas.put(inner.x, y, glyph, theme.KEY_STYLES[k.status])
            canvas.put(inner.x + 2, y, truncate(label, w - 2), theme.SECRET)
        y += 1
        detail = k.detail or ("not checked yet (c)" if k.status == theme.KEY_UNCHECKED else "")
        if k.latency_ms is not None:
            detail += f" · {k.latency_ms:.0f} ms"
        if detail:
            canvas.put(inner.x + 2, y, truncate(detail, w - 2),
                       theme.KEY_STYLES[k.status] if k.status != theme.KEY_UNCHECKED else theme.FAINT)
            y += 1
    if p.name == "openrouter" and y + 3 < inner.y + inner.h:
        y += 1
        molecules.heading(canvas, inner.x, y, "Create keys on your account", w)
        y += 1
        text = (f"g creates a key with your {keys.OPENROUTER_MANAGEMENT_ENV} "
                "(openrouter.ai/settings/management-keys)" if management else
                f"g asks for a management key once (not saved; or set {keys.OPENROUTER_MANAGEMENT_ENV}).")
        for ln in molecules.wrap(text + " New keys share your account's free limits.", w):
            if y >= inner.y + inner.h:
                break
            canvas.put(inner.x, y, ln, theme.MUTED)
            y += 1


RULES = [
    "Keys come from your own dashboards. Nothing here creates accounts or scrapes sign-up pages.",
    "Keys are saved to the project's .env (git-ignored, mode 600) and shown masked: only the last "
    "4 characters.",
    "c asks the provider about the key (its model list, or OpenRouter's key info). Nothing else "
    "is sent.",
    "The agents rotate every key they find: NAME, NAME_2, … and comma-separated values.",
]


def rules(canvas: Canvas, rect: Rect) -> None:
    inner = molecules.frame(canvas, rect, "How keys are handled", False)
    lines: List[Line] = []
    for paragraph in RULES:
        if lines:
            lines.append(("", "", theme.MUTED, theme.CODE_GUTTER))
        lines += [("", ln, theme.MUTED, theme.CODE_GUTTER) for ln in molecules.wrap(paragraph, inner.w)]
    molecules.text_block(canvas, inner, lines, 0)
