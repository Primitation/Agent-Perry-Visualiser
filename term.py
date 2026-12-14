"""Terminal plumbing: alternate screen, key reading, size.

Keys come through ``termios`` (Linux, macOS, as in the FlyIn viewer);
drawing uses ANSI sequences.
"""

from __future__ import annotations

import os
import select
import shutil
import sys
import termios
import tty
from contextlib import contextmanager
from typing import Iterator

import keymap as k

_SEQUENCES = {
    "\x1b[A": k.UP, "\x1b[B": k.DOWN, "\x1b[C": k.RIGHT, "\x1b[D": k.LEFT,
    "\x1bOA": k.UP, "\x1bOB": k.DOWN, "\x1bOC": k.RIGHT, "\x1bOD": k.LEFT,
    "\x1b[H": k.HOME, "\x1b[1~": k.HOME, "\x1bOH": k.HOME,
    "\x1b[F": k.END, "\x1b[4~": k.END, "\x1bOF": k.END,
    "\x1b[5~": k.PGUP, "\x1b[6~": k.PGDN,
}
_SINGLE = {
    "\t": k.TAB, "\r": k.ENTER, "\n": k.ENTER, " ": k.SPACE,
    "\x7f": k.BACKSPACE, "\x08": k.BACKSPACE, "\x0b": k.CTRL_K,
    "\x1b": k.ESC,
}


def parse_keys(data: str) -> list[str]:
    """Split raw terminal input (ANSI sequences) into key names."""
    keys: list[str] = []
    i = 0
    while i < len(data):
        if data[i] == "\x1b":
            for seq, name in _SEQUENCES.items():
                if data.startswith(seq, i):
                    keys.append(name)
                    i += len(seq)
                    break
            else:
                if data.startswith("\x1b[", i):  # unknown sequence: skip it
                    j = i + 2
                    while j < len(data) and not data[j].isalpha() \
                            and data[j] != "~":
                        j += 1
                    i = j + 1
                else:
                    keys.append(k.ESC)
                    i += 1
            continue
        ch = data[i]
        keys.append(_SINGLE.get(ch, ch))
        i += 1
    return keys


class Terminal:
    def __init__(self) -> None:
        self.fd = sys.stdin.fileno()

    def size(self) -> tuple[int, int]:
        size = shutil.get_terminal_size()
        return size.columns, size.lines

    def read_keys(self, timeout: float) -> list[str]:
        """Keys pressed within ``timeout`` seconds (maybe none)."""
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            return []
        data = os.read(self.fd, 64).decode("utf-8", errors="ignore")
        return parse_keys(data)

    @staticmethod
    def write(text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()


@contextmanager
def terminal() -> Iterator[Terminal]:
    """Raw keys on the alternate screen; always restored on exit."""
    saved = termios.tcgetattr(sys.stdin.fileno())
    tty.setcbreak(sys.stdin.fileno())
    try:
        Terminal.write("\x1b[?1049h\x1b[?25l\x1b[2J")
        yield Terminal()
    finally:
        Terminal.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, saved)
