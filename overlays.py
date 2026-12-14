"""Popups drawn over the page: key help, command palette and the file
filter (as in the Codexion and RAG viewers)."""

from __future__ import annotations

from typing import List

import molecules
import theme
from canvas import Canvas, Rect
from keymap import Binding


def popup_rect(screen: Rect, width: int, height: int) -> Rect:
    """A centred box, never bigger than the screen."""
    w, h = min(width, screen.w - 2), min(height, screen.h - 2)
    return Rect(screen.x + (screen.w - w) // 2,
                screen.y + (screen.h - h) // 2, w, h)


def help_overlay(canvas: Canvas, screen: Rect, title: str,
                 bindings: List[Binding]) -> None:
    """Every key of the page, from its keymap."""
    key_w = max(len(b.key_label) for b in bindings) + 2
    width = key_w + max(len(b.help) for b in bindings) + 8
    rect = popup_rect(screen, width, len(bindings) + 4)
    inner = molecules.frame(canvas, rect, f"Keys {theme.ICON_SEP} {title}",
                            True, popup=True)
    for i, b in enumerate(bindings[:inner.h]):
        canvas.put(inner.x, inner.y + i, b.key_label,
                   theme.TAG.on(theme.RAISED))
        canvas.put(inner.x + key_w, inner.y + i, b.help, theme.POPUP,
                   limit=inner.w - key_w)


def palette_overlay(canvas: Canvas, screen: Rect, query: str,
                    matches: List[Binding], selected: int) -> None:
    """Every action by name; type to filter, Enter runs."""
    rect = popup_rect(screen, 56, min(len(matches), 12) + 6)
    inner = molecules.frame(canvas, rect, "Commands", True, popup=True)
    input_line(canvas, inner, query)
    if not matches:
        canvas.put(inner.x, inner.y + 2, "No command matches.",
                   theme.MUTED.on(theme.RAISED))
        return
    for i, b in enumerate(matches[:inner.h - 2]):
        y = inner.y + 2 + i
        key = b.key_label
        if i == selected:
            molecules.list_row(canvas, inner, y, b.help, True, True)
        else:
            canvas.put(inner.x, y, b.help, theme.POPUP,
                       limit=inner.w - len(key) - 1)
        style = theme.SELECTED_FOCUSED if i == selected \
            else theme.TAG.on(theme.RAISED)
        canvas.put(inner.x + inner.w - len(key), y, key, style)


def input_line(canvas: Canvas, inner: Rect, text: str) -> None:
    """``› text▏`` on the first line of a popup."""
    canvas.put(inner.x, inner.y, "› ", theme.ACCENT.on(theme.RAISED))
    canvas.put(inner.x + 2, inner.y, text[-(inner.w - 3):] + theme.CURSOR,
               theme.POPUP, limit=inner.w - 2)
