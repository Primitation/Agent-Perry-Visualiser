"""One keymap per page: the bottom hints, the help and the command
palette all read it (as in the Codexion and RAG viewers)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# Names produced by the terminal reader for special keys.
UP, DOWN, LEFT, RIGHT = "up", "down", "left", "right"
HOME, END, TAB, ENTER, ESC = "home", "end", "tab", "enter", "esc"
SPACE, BACKSPACE, CTRL_K = "space", "backspace", "ctrl+k"
PGUP, PGDN = "pgup", "pgdn"

KEY_LABELS = {
    UP: "↑", DOWN: "↓", LEFT: "←", RIGHT: "→", HOME: "Home", END: "End",
    TAB: "Tab", ENTER: "Enter", ESC: "Esc", SPACE: "Space",
    CTRL_K: "Ctrl K", PGUP: "PgUp", PGDN: "PgDn",
}


@dataclass(frozen=True)
class Binding:
    keys: tuple[str, ...]
    action: str
    label: str
    help: str
    hint: bool = True  # shown in the bottom bar

    @property
    def key_label(self) -> str:
        return " ".join(KEY_LABELS.get(k, k) for k in self.keys)


class Keymap:
    """Ordered bindings; a key not in here does nothing."""

    def __init__(self, bindings: list[Binding]) -> None:
        self.bindings = bindings
        self._by_key = {k: b for b in bindings for k in b.keys}

    def find(self, key: str) -> Optional[Binding]:
        return self._by_key.get(key)

    def hints(self) -> list[tuple[str, str]]:
        return [(b.key_label, b.label) for b in self.bindings if b.hint]

    def commands(self) -> list[Binding]:
        return list(self.bindings)
