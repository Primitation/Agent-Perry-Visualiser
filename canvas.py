"""A grid of styled cells that renders to ANSI text in one write
(as in the Codexion and RAG viewers)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import theme
from theme import Style


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    def inset(self, dx: int, dy: int) -> Rect:
        return Rect(self.x + dx, self.y + dy,
                    max(0, self.w - 2 * dx), max(0, self.h - 2 * dy))


class Canvas:
    """Characters and styles for the whole screen."""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.chars = [[" "] * width for _ in range(height)]
        self.styles = [[theme.BASE] * width for _ in range(height)]
        self.clip: Optional[Rect] = None  # when set, nothing drawn outside

    def put(self, x: int, y: int, text: str, style: Style,
            limit: Optional[int] = None) -> int:
        """Write ``text`` at ``(x, y)``, clipped; return its width."""
        if limit is not None:
            text = text[:max(0, limit)]
        if not 0 <= y < self.height:
            return len(text)
        clip = self.clip
        if clip is not None and not clip.y <= y < clip.y + clip.h:
            return len(text)
        lo, hi = (0, self.width) if clip is None else (
            max(0, clip.x), min(self.width, clip.x + clip.w))
        for i, ch in enumerate(text):
            col = x + i
            if lo <= col < hi:
                self.chars[y][col] = ch
                self.styles[y][col] = style
        return len(text)

    def fill(self, rect: Rect, style: Style) -> None:
        for y in range(rect.y, rect.y + rect.h):
            self.put(rect.x, y, " " * rect.w, style)

    def text(self) -> str:
        """The characters only (for tests)."""
        return "\n".join("".join(row) for row in self.chars)

    def render(self) -> str:
        out: list[str] = []
        for y in range(self.height):
            out.append(f"\x1b[{y + 1};1H")
            current: Optional[Style] = None
            for ch, style in zip(self.chars[y], self.styles[y]):
                if style != current:
                    out.append(style.sgr())
                    current = style
                out.append(ch)
        out.append("\x1b[0m")
        return "".join(out)
