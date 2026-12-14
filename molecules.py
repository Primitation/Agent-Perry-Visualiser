"""Molecules: small drawn parts made of atoms (as in the Codexion and RAG viewers).

They arrange atoms and never pick colors themselves: styles come from
``theme`` roles passed in or chosen by state (focused, selected).
"""

from __future__ import annotations

from typing import List, Sequence, Tuple

import consts
import theme
from canvas import Canvas, Rect
from theme import Style

ROUNDED = ("╭", "╮", "╰", "╯", "─", "│")
EIGHTHS = "▏▎▍▌▋▊▉"
LEVELS = " ▁▂▃▄▅▆▇█"


def frame(canvas: Canvas, rect: Rect, title: str, focused: bool,
          popup: bool = False, note: str = "") -> Rect:
    """Rounded border with a title (and a note on the bottom border);
    return the padded inner area.

    Everything drawn after it, until the next frame (or :func:`unclip`),
    is clipped to the inside of the border, so a panel's content can
    never spill over its edges.
    """
    canvas.clip = None
    if rect.w < 4 or rect.h < 3:
        return Rect(rect.x, rect.y, 0, 0)
    if popup:
        line, title_style, inner = (theme.POPUP_BORDER,
                                    theme.TITLE_FOCUSED.on(theme.RAISED),
                                    theme.POPUP)
    elif focused:
        line, title_style, inner = (theme.BORDER_FOCUSED,
                                    theme.TITLE_FOCUSED, theme.BASE)
    else:
        line, title_style, inner = (theme.BORDER_LINE, theme.TITLE,
                                    theme.BASE)
    canvas.fill(rect, inner)
    tl, tr, bl, br, hz, vt = ROUNDED
    right, bottom = rect.x + rect.w - 1, rect.y + rect.h - 1
    canvas.put(rect.x, rect.y, tl + hz * (rect.w - 2) + tr, line)
    canvas.put(rect.x, bottom, bl + hz * (rect.w - 2) + br, line)
    for y in range(rect.y + 1, bottom):
        canvas.put(rect.x, y, vt, line)
        canvas.put(right, y, vt, line)
    if title:
        canvas.put(rect.x + 2, rect.y, f" {title} ", title_style,
                   limit=rect.w - 4)
    if note and len(note) + 6 < rect.w:
        canvas.put(right - len(note) - 3, bottom, f" {note} ",
                   theme.MUTED.on(inner.bg))
    pad_x, pad_y = (3, 2) if popup else (2, 1)
    canvas.clip = Rect(rect.x + 1, rect.y + 1, rect.w - 2, rect.h - 2)
    return Rect(rect.x + pad_x, rect.y + pad_y,
                max(0, rect.w - 2 * pad_x), max(0, rect.h - 2 * pad_y))


def unclip(canvas: Canvas) -> None:
    """Stop clipping to the last frame (before drawing outside panels)."""
    canvas.clip = None


def key_hints(canvas: Canvas, rect: Rect,
              hints: List[Tuple[str, str]], status: str = "",
              status_style: Style = theme.HINT) -> None:
    """Bottom bar: bold keys, muted labels, faint separators; a status
    message on the right."""
    unclip(canvas)
    canvas.fill(rect, theme.BAR)
    end = rect.x + rect.w - (len(status) + 2 if status else 0)
    x = rect.x + 1
    for i, (key, label) in enumerate(hints):
        need = len(key) + 1 + len(label) + (3 if i else 0)
        if x + need > end:
            break
        if i:
            x += canvas.put(x, rect.y, f" {theme.ICON_SEP} ", theme.HINT_SEP)
        x += canvas.put(x, rect.y, key, theme.KEY)
        x += canvas.put(x, rect.y, " " + label, theme.HINT)
    if status:
        canvas.put(rect.x + rect.w - len(status) - 1, rect.y, status,
                   status_style.on(theme.SURFACE))


def tabs(canvas: Canvas, x: int, y: int, names: Sequence[str],
         active: int) -> int:
    """``1 Chunks  2 Stats …``: the active one bold and underlined."""
    start = x
    for i, name in enumerate(names):
        if i:
            x += canvas.put(x, y, "  ", theme.BASE)
        x += canvas.put(x, y, f"{i + 1} ", theme.TAG)
        x += canvas.put(x, y, name, theme.TAB_ACTIVE if i == active
                        else theme.TAB)
    return x - start


def tabs_width(names: Sequence[str]) -> int:
    """Width :func:`tabs` needs."""
    return sum(len(n) + 2 for n in names) + 2 * (len(names) - 1)


def gauge(canvas: Canvas, x: int, y: int, width: int, value: float,
          total: float, style: Style = theme.GAUGE_FILL) -> None:
    """A filled bar on a track, in eighths of a cell."""
    if width <= 0:
        return
    ratio = 0.0 if total <= 0 else min(1.0, max(0.0, value / total))
    filled = ratio * width
    full = int(filled)
    part = int((filled - full) * 8)
    bar = "█" * full
    if full < width and part:
        bar += EIGHTHS[part - 1]
    canvas.put(x, y, bar.ljust(width), style)


def level(ratio: float) -> str:
    """One cell showing a ratio as a block height (``▁`` to ``█``)."""
    ratio = min(1.0, max(0.0, ratio))
    return LEVELS[round(ratio * (len(LEVELS) - 1))]


def labeled_value(canvas: Canvas, x: int, y: int, width: int,
                  label: str, value: str, value_style: Style) -> None:
    """``label ........ value`` on one line, the value right-aligned."""
    canvas.put(x, y, label, theme.MUTED, limit=width - len(value) - 1)
    canvas.put(x + width - len(value), y, value, value_style)


def list_row(canvas: Canvas, rect: Rect, y: int, text: str,
             selected: bool, focused: bool,
             style: Style = theme.BASE) -> None:
    """A list row; the selected one gets the ``▌`` marker."""
    if selected:
        row_style = theme.SELECTED_FOCUSED if focused else theme.SELECTED
        canvas.put(rect.x - 1, y, " " * (rect.w + 1), row_style)
        canvas.put(rect.x - 1, y, theme.ICON_SELECT, row_style)
        canvas.put(rect.x, y, truncate(text, rect.w), row_style)
    else:
        canvas.put(rect.x, y, truncate(text, rect.w), style)


def status(canvas: Canvas, x: int, y: int, icon: str, text: str,
           style: Style, limit: int) -> None:
    """Status message: color plus icon plus short text."""
    canvas.put(x, y, truncate(f"{icon} {text}", limit), style)


def heading(canvas: Canvas, x: int, y: int, text: str, width: int) -> None:
    """A section heading inside a panel."""
    canvas.put(x, y, truncate(text, width), theme.HEADING)


def truncate(text: str, width: int) -> str:
    """Cut ``text`` to ``width`` cells, ending with ``…`` when cut."""
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    return text[:width - 1] + theme.ELLIPSIS


def wrap(text: str, width: int) -> List[str]:
    """Split text into lines of at most ``width`` cells, at spaces when
    possible; existing line breaks are kept."""
    if width <= 0:
        return []
    lines: List[str] = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split(" "):
            while len(word) > width:
                if line:
                    lines.append(line)
                    line = ""
                lines.append(word[:width])
                word = word[width:]
            candidate = f"{line} {word}" if line else word
            if len(candidate) <= width:
                line = candidate
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines


def scroll_window(selected: int, count: int, height: int) -> int:
    """First row to show so ``selected`` stays visible, near the middle."""
    if count <= height:
        return 0
    return min(max(0, selected - height // 2), count - height)


def centered(canvas: Canvas, rect: Rect, lines: Sequence[Tuple[str, Style]]
             ) -> None:
    """Lines centred in ``rect`` (empty, loading and error states)."""
    top = rect.y + max(0, (rect.h - len(lines)) // 2)
    for i, (text, style) in enumerate(lines):
        text = truncate(text, rect.w)
        canvas.put(rect.x + max(0, (rect.w - len(text)) // 2), top + i,
                   text, style)


def bar_chart(canvas: Canvas, rect: Rect, labels: Sequence[str],
              values: Sequence[int], style: Style = theme.GAUGE_FILL) -> None:
    """One horizontal bar per label, with the value after it."""
    if not values or rect.w <= 0:
        return
    label_w = max(len(label) for label in labels) + 1
    value_w = max(len(f"{v:,}") for v in values) + 1
    bar_w = rect.w - label_w - value_w
    top = max(values) or 1
    for i, (label, value) in enumerate(zip(labels, values)):
        if i >= rect.h:
            break
        y = rect.y + i
        canvas.put(rect.x, y, label.rjust(label_w - 1), theme.MUTED)
        gauge(canvas, rect.x + label_w, y, bar_w, value, top, style)
        canvas.put(rect.x + rect.w - value_w + 1, y,
                   f"{value:,}".rjust(value_w - 1), theme.BASE)


def budget_gauge(canvas: Canvas, x: int, y: int, width: int, label: str,
                 value: float, limit: float, text: str) -> None:
    """``label ███▌░░ text``: Quag under 80 % of the budget, yellow with
    ``!`` from 80 %, red with ``✗`` over it (never color alone)."""
    ratio = value / limit if limit else 0.0
    if ratio > 1:
        style, icon = theme.GAUGE_OVER, theme.ICON_ERR
    elif ratio >= consts.METER_WARN:
        style, icon = theme.GAUGE_WARN, theme.ICON_WARN
    else:
        style, icon = theme.GAUGE_FILL, " "
    label_w = min(10, width // 3)
    text = f" {icon} {text}"
    bar_w = max(0, width - label_w - len(text))
    canvas.put(x, y, truncate(label, label_w - 1), theme.MUTED)
    gauge(canvas, x + label_w, y, bar_w, value, limit, style)
    value_style = theme.ERR if ratio > 1 else (theme.WARN if icon == theme.ICON_WARN else theme.BASE)
    canvas.put(x + label_w + bar_w, y, text, value_style, limit=width - label_w)


Line = Tuple[str, str, Style, Style]  # gutter, text, text style, gutter style


def text_block(canvas: Canvas, rect: Rect, lines: Sequence[Line],
               scroll: int) -> int:
    """Styled lines with an optional gutter, scrolled; return the scroll
    actually used (clamped so the last line can reach the bottom)."""
    scroll = max(0, min(scroll, max(0, len(lines) - rect.h)))
    gutter_w = max((len(g) for g, _, _, _ in lines), default=0)
    gap = 1 if gutter_w else 0
    for i, (gutter, text, style, gstyle) in enumerate(lines[scroll:scroll + rect.h]):
        y = rect.y + i
        if style.bg != theme.BG:  # a raised strip (code) spans the width
            canvas.put(rect.x, y, " " * rect.w, style)
        if gutter_w:
            canvas.put(rect.x, y, gutter.rjust(gutter_w), gstyle)
        canvas.put(rect.x + gutter_w + gap, y, truncate(text, rect.w - gutter_w - gap), style)
    return scroll


def fmt_int(value: float) -> str:
    """``12,345``: thousands separated, right-aligned by the caller."""
    return f"{int(round(value)):,}"


def fmt_seconds(value: float) -> str:
    """``8.2 s``, ``1 min 05 s``: at most 3 significant digits."""
    if value < 60:
        return f"{value:.3g} s"
    minutes, seconds = divmod(int(round(value)), 60)
    return f"{minutes} min {seconds:02d} s"
