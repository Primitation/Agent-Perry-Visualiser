"""The viewer: five pages (Runs, Trace, Project, Keys, VM), one keymap each,
the layout and the clock (built like the Codexion and RAG viewers).

Layout (≥ 120 columns; narrower terminals stack or drop zones)::

    ◆ Agent Perry · sympy__sympy-14711        1 Runs  2 Trace  3 Project  4 Keys
    ╭ Steps ─────╮╭ Step 3 ───────────────────────────╮╭ Budget ─────╮
    │ nav        ││ content                           ││ inspector   │
    ╰────────────╯╰───────────────────────────────────╯╰─────────────╯
    ← → Step · Space Play · f Follow · p Prompt · …            ✓ status

``Viewer`` holds every page's state and has no terminal access, so it is
tested without one; ``run_viewer`` connects it to the terminal.
"""

from __future__ import annotations

import sys
import threading
import time as clock
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import consts
import key_views
import keymap as k
import keys
import molecules
import overlays
import project_views
import run_views
import theme
import vm_plan
import vm_views
from canvas import Canvas, Rect
from keymap import Binding, Keymap
from models import KeyEntry, Limits, ModelChoice, ProjectInfo, Provider, TaskChoice, Trace
from runs import LiveRun
from vm import LlmVm

TABS = ("Runs", "Trace", "Project", "Keys", "VM")
RUNS, TRACE, PROJECT, KEYS, VM = range(len(TABS))

_COMMON = [
    Binding(("1", "2", "3", "4", "5"), "tab", "Pages", "Switch page: 1 Runs, 2 Trace, 3 Project, 4 Keys, 5 VM"),
    Binding((k.TAB,), "focus", "Focus", "Move focus between the list and the content"),
    Binding(("?",), "help", "Help", "Show every key of this page"),
    Binding((k.CTRL_K,), "palette", "Commands", "Open the command palette"),
    Binding(("q", k.ESC), "quit", "Quit", "Close what is open, then quit"),
]

KEYMAPS = {
    RUNS: Keymap([
        Binding((k.UP, k.DOWN), "move", "Move", "Select a run"),
        Binding((k.ENTER,), "open", "Trace", "Open the selected run step by step (Trace)"),
        Binding(("n",), "new_run", "New run", "Pick a task and a model, then run the agent live"),
        Binding(("r",), "rerun", "Run again", "Run the agent live again on this run's task"),
        Binding(("s",), "stop", "Stop", "Stop the live run (SIGTERM: it cleans up and saves)"),
        Binding(("u",), "reload", "Reload", "Look for new solution files"),
    ] + _COMMON),
    TRACE: Keymap([
        Binding((k.LEFT, k.RIGHT), "step", "Step", "Previous / next step"),
        Binding((k.UP, k.DOWN), "move", "Move", "Select a step (list) or scroll the step (content)"),
        Binding((k.SPACE,), "play", "Play", "Play or pause the steps"),
        Binding(("f",), "follow", "Follow", "Live run: always show the newest step"),
        Binding(("p",), "prompt", "Prompt", "Show the system prompt sent to the model"),
        Binding(("s",), "stop", "Stop", "Stop the live run (SIGTERM: it cleans up and saves)"),
        Binding((k.PGUP, k.PGDN), "page", "Scroll", "Scroll the step by a page", hint=False),
        Binding((k.HOME, k.END), "ends", "Ends", "First / last step", hint=False),
    ] + _COMMON),
    PROJECT: Keymap([
        Binding((k.UP, k.DOWN), "move", "Scroll", "Scroll the tool list"),
        Binding(("r",), "refresh", "Check again", "Start a sandbox and the MCP servers again"),
    ] + _COMMON),
    KEYS: Keymap([
        Binding((k.UP, k.DOWN), "move", "Move", "Select a provider (list) or a key (content)"),
        Binding(("c",), "check", "Check", "Check this provider's keys with the provider"),
        Binding(("C",), "check_all", "Check all", "Check every key of every provider"),
        Binding(("a",), "add", "Add key", "Paste a key you copied; it is saved to .env"),
        Binding(("o",), "page_open", "Get a key", "Open the provider's key page in the browser"),
        Binding(("g",), "generate", "Generate", "OpenRouter: create a key on your account (official API)"),
        Binding(("u",), "reload", "Reload", "Read the keys again from .env and the environment"),
    ] + _COMMON),
    VM: Keymap([
        Binding(("m",), "vm_model", "Model", "Choose the local model: speed and fit for this PC"),
        Binding(("c",), "vm_create", "Create", "Create the VM sized for this PC: Debian, llama.cpp, the model, key, tunnel"),
        Binding(("s",), "vm_power", "Start/Stop", "Start the VM (and its tunnel), or shut it down"),
        Binding(("t",), "vm_tunnel", "Tunnel", "Open or close the SSH tunnel to the LLM"),
        Binding(("k",), "vm_chat", "Test", "Send one short prompt with the key and show the reply"),
        Binding(("r",), "vm_repair", "Repair", "Install llama.cpp, the model and the key again"),
        Binding(("d",), "vm_destroy", "Delete", "Delete the VM (press twice); the Debian image is kept"),
        Binding(("u",), "vm_probe", "Check", "Check the VM, SSH, tunnel and server now"),
    ] + _COMMON),
}

# Palette entries run one fixed direction for two-way actions.
_PALETTE_KEYS = {"move": k.DOWN, "step": k.RIGHT, "ends": k.END, "page": k.PGDN, "tab": ""}


@dataclass
class Services:
    """What the viewer needs from outside (the bridge in real use, fakes in tests)."""

    discover: Callable[[], List[Trace]]
    limits: Callable[[], Dict[str, Limits]]
    load_project: Callable[[ProjectInfo], None]
    providers: Callable[[], List[Provider]]
    check_key: Callable[[Provider, KeyEntry], None]
    add_key: Callable[[str, str], str]
    create_openrouter_key: Callable[[str, str], str]
    management_key: Callable[[], Optional[str]]
    open_url: Callable[[str], bool]
    start_live: Callable[[Trace], LiveRun]
    key_page: Callable[[str], str]
    vm: Optional["LlmVm"] = None
    vm_chat: Optional[Callable[[str, str], Tuple[int, str, float]]] = None
    tasks: Callable[[], List[TaskChoice]] = list
    models: Callable[[], List[ModelChoice]] = list
    new_run: Optional[Callable[[TaskChoice, ModelChoice], LiveRun]] = None


@dataclass(frozen=True)
class Zones:
    header: Rect
    nav: Rect
    content: Rect
    inspector: Rect
    hints: Rect

    @classmethod
    def compute(cls, width: int, height: int, focus: int) -> "Zones":
        body = Rect(0, 1, width, height - 2)
        header, hints = Rect(0, 0, width, 1), Rect(0, height - 1, width, 1)
        none = Rect(0, 0, 0, 0)
        if width >= consts.WIDE:
            nav_w = _clamp(int(width * consts.NAV_SHARE), consts.NAV_MIN, consts.NAV_MAX)
            side_w = _clamp(int(width * consts.SIDE_SHARE), consts.SIDE_MIN, consts.SIDE_MAX)
            return cls(header, Rect(0, body.y, nav_w, body.h),
                       Rect(nav_w, body.y, width - nav_w - side_w, body.h),
                       Rect(width - side_w, body.y, side_w, body.h), hints)
        under = min(consts.INSPECTOR_UNDER, body.h // 3)
        if width >= consts.MEDIUM:
            nav_w = _clamp(int(width * consts.NAV_SHARE), consts.NAV_MIN - 6, consts.NAV_MAX)
            return cls(header, Rect(0, body.y, nav_w, body.h),
                       Rect(nav_w, body.y, width - nav_w, body.h - under),
                       Rect(nav_w, body.y + body.h - under, width - nav_w, under), hints)
        if focus == 0:  # narrow: only the focused zone
            return cls(header, body, none, none, hints)
        return cls(header, none, Rect(0, body.y, width, body.h - under),
                   Rect(0, body.y + body.h - under, width, under), hints)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


@dataclass
class TraceState:
    step: int = 0
    scroll: int = 0
    playing: bool = False
    last_step: float = 0.0
    follow: bool = True
    prompt: bool = False


@dataclass
class KeysState:
    providers: List[Provider] = field(default_factory=list)
    provider: int = 0
    key: int = 0


class Viewer:
    """Every page's state, key handling and drawing (no terminal)."""

    def __init__(self, services: Services, live: Optional[LiveRun] = None, start_tab: int = RUNS) -> None:
        self.services = services
        self.tab = start_tab
        self.focus = [0] * len(TABS)
        self.traces: List[Trace] = services.discover()
        self.limits = services.limits()
        self.live = live
        self.run_sel = 0                 # row in the Runs list (row 0 = live run)
        self.opened: Optional[Trace] = None   # saved run shown in Trace (None: the live one)
        self.trace = TraceState()
        self.project: Optional[ProjectInfo] = None
        self.tools_scroll = 0
        self.keys = KeysState()
        self.overlay: Optional[str] = None   # help, palette, add, management
        self.query = ""
        self.pick = 0
        self.status: Tuple[str, theme.Style, float] = ("", theme.HINT, 0.0)
        self._actions: Dict[str, Callable[[str], None]] = {
            "tab": self._tab, "focus": self._focus, "move": self._move, "open": self._open,
            "rerun": self._rerun, "stop": self._stop, "reload": self._reload, "step": self._step,
            "play": self._play, "follow": self._follow, "prompt": self._prompt, "page": self._page,
            "ends": self._ends, "refresh": self._refresh, "check": self._check, "add": self._add,
            "page_open": self._page_open, "generate": self._generate,
            "vm_create": self._vm_job("create"), "vm_power": self._vm_power, "vm_tunnel": self._vm_tunnel,
            "vm_chat": self._vm_chat, "vm_repair": self._vm_job("repair"), "vm_destroy": self._vm_destroy,
            "vm_probe": lambda _k: self._vm_probe(force=True),
            "new_run": self._new_run, "check_all": self._check_all, "vm_model": self._vm_model,
        }
        self.pick_stage = ""                      # "task" or "model" while the picker is open
        self.pick_tasks: List[TaskChoice] = []
        self.pick_models: List[ModelChoice] = []
        self.pick_task: Optional[TaskChoice] = None
        self._starting: Optional[str] = None      # title of a run being prepared
        self._started: Optional[LiveRun] = None   # handed over by the worker thread
        self.vm = services.vm
        self.vm_chat: Optional[Tuple[int, str, float]] = None
        self._vm_probing = False
        self._vm_probed = -1e9
        self._vm_confirm = 0.0
        self.vm_plans: List[vm_plan.Plan] = []
        if start_tab == KEYS:
            self._load_keys()
        if start_tab == PROJECT:
            self._refresh("")

    # -------------------------------------------------------------- data
    def current(self) -> Tuple[Optional[Trace], Optional[LiveRun]]:
        """The run shown in Trace: a saved one, or the live one."""
        if self.opened is not None:
            return self.opened, None
        if self.live is not None:
            return self.live.trace, self.live
        return (self.traces[0], None) if self.traces else (None, None)

    def selected_run(self) -> Tuple[Optional[Trace], Optional[LiveRun]]:
        """The run under the cursor in Runs."""
        row = self.run_sel
        if self.live is not None:
            if row == 0:
                return self.live.trace, self.live
            row -= 1
        return (self.traces[row], None) if 0 <= row < len(self.traces) else (None, None)

    def _limits_for(self, trace: Optional[Trace]) -> Optional[Limits]:
        return self.limits.get(trace.benchmark) if trace is not None else None

    @property
    def _run_rows(self) -> int:
        return len(self.traces) + (1 if self.live else 0)

    # -------------------------------------------------------------- keys
    @property
    def keymap(self) -> Keymap:
        return KEYMAPS[self.tab]

    def handle(self, key: str) -> bool:
        """Apply one key; return False to quit."""
        if self.overlay == "palette":
            return self._palette_key(key)
        if self.overlay == "picker":
            self._picker_key(key)
            return True
        if self.overlay == "vm_model":
            self._vm_model_key(key)
            return True
        if self.overlay in ("add", "management"):
            self._input_key(key)
            return True
        if self.overlay is not None:
            self.overlay = None
            return True
        binding = self.keymap.find(key)
        return True if binding is None else self.run(binding.action, key)

    def run(self, action: str, key: str) -> bool:
        if action == "quit":
            if self.tab == TRACE and self.trace.prompt:
                self.trace.prompt = False  # Esc closes the prompt first
                return True
            if self.live is not None and not self.live.finished:
                self.live.stop()
            if self.vm is not None:
                self.vm.close_tunnel()  # the tunnel lives as long as the viewer
            return False
        if action in ("help", "palette"):
            self.overlay, self.query, self.pick = action, "", 0
            return True
        self._actions[action](key)
        return True

    def say(self, text: str, style: theme.Style = theme.HINT) -> None:
        self.status = (text, style, clock.monotonic())

    def _tab(self, key: str) -> None:
        self.tab = int(key) - 1 if key.isdigit() else (self.tab + 1) % len(TABS)
        if self.tab == PROJECT and self.project is None:
            self._refresh("")
        if self.tab == KEYS and not self.keys.providers:
            self._load_keys()

    def _focus(self, _key: str) -> None:
        if self.tab != PROJECT:
            self.focus[self.tab] ^= 1

    def _move(self, key: str) -> None:
        d = 1 if key == k.DOWN else -1
        focus = self.focus[self.tab]
        if self.tab == RUNS:
            self.run_sel = _clamp(self.run_sel + d, 0, max(0, self._run_rows - 1))
        elif self.tab == TRACE:
            if focus == 0:
                self._select_step(self.trace.step + d)
            else:
                self.trace.scroll = max(0, self.trace.scroll + d)
        elif self.tab == PROJECT:
            self.tools_scroll = max(0, self.tools_scroll + d)
        elif self.tab == KEYS:
            ks = self.keys
            if focus == 0:
                ks.provider = _clamp(ks.provider + d, 0, max(0, len(ks.providers) - 1))
                ks.key = 0
            elif ks.providers:
                count = len(ks.providers[ks.provider].keys)
                ks.key = _clamp(ks.key + d, 0, max(0, count - 1))

    # Runs ---------------------------------------------------------------
    def _open(self, _key: str) -> None:
        trace, live = self.selected_run()
        if trace is None and live is None:
            return
        self.opened = None if live is not None else trace
        self.trace = TraceState(follow=live is not None)
        if trace is not None and live is None:
            self.trace.step = 0
        elif trace is not None:
            self.trace.step = len(trace.steps) - 1
        self.tab = TRACE

    def _rerun(self, _key: str) -> None:
        trace, live = self.selected_run()
        if live is not None and not live.finished:
            self.say("A live run is already going (s stops it)")
            return
        if self.live is not None and not self.live.finished:
            self.say("Stop the live run first (s)")
            return
        if trace is None:
            return
        try:
            self.live = self.services.start_live(trace)
        except Exception as exc:  # noqa: BLE001 - shown, the viewer keeps going
            self.say(f"{theme.ICON_ERR} {exc}", theme.ERR)
            return
        self.opened, self.run_sel = None, 0
        self.trace = TraceState(follow=True)
        self.tab = TRACE
        self.say(f"Started {self.live.title}")

    def _stop(self, _key: str) -> None:
        if self.live is None or self.live.finished:
            self.say("No live run to stop")
            return
        self.live.stop()
        self.say("Stopping: the agent saves its solution and cleans up")

    def _reload(self, _key: str) -> None:
        if self.tab == KEYS:
            self._load_keys()
            self.say("Keys read again")
            return
        self.traces = self.services.discover()
        self.run_sel = _clamp(self.run_sel, 0, max(0, self._run_rows - 1))
        self.say(f"{len(self.traces)} runs found")

    # Trace --------------------------------------------------------------
    def _steps_count(self) -> int:
        trace, _ = self.current()
        return len(trace.steps) if trace else 0

    def _select_step(self, index: int) -> None:
        n = self._steps_count()
        if n:
            new = _clamp(index, 0, n - 1)
            if new != self.trace.step:
                self.trace.scroll = 0
            self.trace.step = new
            self.trace.follow = new == n - 1 and self.trace.follow

    def _step(self, key: str) -> None:
        self.trace.playing = False
        self._select_step(self.trace.step + (1 if key == k.RIGHT else -1))

    def _play(self, _key: str) -> None:
        if self.trace.step >= self._steps_count() - 1:
            self.trace.step = 0
        self.trace.playing = not self.trace.playing
        self.trace.last_step = clock.monotonic()

    def _follow(self, _key: str) -> None:
        _, live = self.current()
        if live is None:
            self.say("Follow is for a live run")
            return
        self.trace.follow = not self.trace.follow
        if self.trace.follow:
            self.trace.step = max(0, self._steps_count() - 1)
        self.say("Following the newest step" if self.trace.follow else "Follow off")

    def _prompt(self, _key: str) -> None:
        self.trace.prompt = not self.trace.prompt
        self.trace.scroll = 0
        self.focus[TRACE] = 1

    def _page(self, key: str) -> None:
        self.focus[TRACE] = 1
        d = consts.SCROLL_PAGE if key == k.PGDN else -consts.SCROLL_PAGE
        self.trace.scroll = max(0, self.trace.scroll + d)

    def _ends(self, key: str) -> None:
        self._select_step(self._steps_count() - 1 if key == k.END else 0)

    # Project ------------------------------------------------------------
    def _refresh(self, _key: str) -> None:
        if self.project is not None and self.project.loading:
            self.say("Still checking…")
            return
        self.project = ProjectInfo()
        self.services.load_project(self.project)

    # Keys ---------------------------------------------------------------
    def _load_keys(self) -> None:
        try:
            self.keys.providers = self.services.providers()
        except Exception as exc:  # noqa: BLE001
            self.say(f"{theme.ICON_ERR} {exc}", theme.ERR)
        self.keys.provider = _clamp(self.keys.provider, 0, max(0, len(self.keys.providers) - 1))
        self.keys.key = 0

    def _provider(self) -> Optional[Provider]:
        ps = self.keys.providers
        return ps[self.keys.provider] if ps else None

    def _check(self, _key: str) -> None:
        p = self._provider()
        if p is None or not p.keys:
            self.say("No key to check: a adds one")
            return
        for entry in p.keys:
            entry.status = theme.KEY_CHECKING
            threading.Thread(target=self.services.check_key, args=(p, entry), daemon=True).start()
        self.say(f"Checking {len(p.keys)} {p.name} key(s)…")

    def _add(self, _key: str) -> None:
        p = self._provider()
        if p is None:
            return
        if not p.env_names:
            self.say(f"{p.name} needs no key")
            return
        self.overlay, self.query = "add", ""

    def _page_open(self, _key: str) -> None:
        p = self._provider()
        if p is None:
            return
        url = self.services.key_page(p.name)
        if not url:
            self.say("No key page known for this provider")
            return
        opened = self.services.open_url(url)
        self.say(("Opened " if opened else "Open ") + url, theme.HINT)

    def _generate(self, _key: str) -> None:
        p = self._provider()
        if p is None or p.name != "openrouter":
            self.say("Generating keys works with OpenRouter's official API only (select openrouter)")
            return
        management = self.services.management_key()
        if management:
            self._create_openrouter(management)
        else:
            self.overlay, self.query = "management", ""

    def _create_openrouter(self, management: str) -> None:
        name = f"agent-perry-{clock.strftime('%Y%m%d-%H%M%S')}"
        self.say("Creating an OpenRouter key…")

        def work() -> None:
            try:
                new_key = self.services.create_openrouter_key(management, name)
                saved = self.services.add_key("OPENROUTER_API_KEY", new_key)
            except Exception as exc:  # noqa: BLE001
                self.say(f"{theme.ICON_ERR} {exc}", theme.ERR)
                return
            self._load_keys()
            self.say(f"{theme.ICON_OK} Created {name}, saved as {saved}", theme.OK)
        threading.Thread(target=work, daemon=True).start()

    def _input_key(self, key: str) -> None:
        mode = self.overlay
        if key == k.ESC:
            self.overlay, self.query = None, ""
        elif key == k.BACKSPACE:
            self.query = self.query[:-1]
        elif key == k.ENTER:
            value, self.overlay, self.query = self.query.strip(), None, ""
            if not value:
                return
            if mode == "management":
                self._create_openrouter(value)  # used once, never stored
                return
            p = self._provider()
            if p is None:
                return
            try:
                saved = self.services.add_key(p.env_names[0], value)
            except (ValueError, OSError) as exc:
                self.say(f"{theme.ICON_ERR} {exc}", theme.ERR)
                return
            self._load_keys()
            self.say(f"{theme.ICON_OK} Saved as {saved} in .env (c checks it)", theme.OK)
        elif key == k.SPACE:
            pass  # keys never contain spaces
        elif len(key) == 1 and key.isprintable():
            self.query += key

    # New run ------------------------------------------------------------
    def _new_run(self, _key: str) -> None:
        if self.services.new_run is None:
            self.say("New runs are not available here")
            return
        if self._starting:
            self.say(f"Already starting {self._starting}…")
            return
        if self.live is not None and not self.live.finished:
            self.say("A live run is going: s stops it")
            return
        self.pick_tasks = self.services.tasks()
        self.pick_models = self.services.models()
        if not self.pick_tasks:
            self.say("No task file found (cache/, results/runs/) and no moulinette to get one")
            return
        self.overlay, self.pick_stage, self.pick, self.pick_task = "picker", "task", 0, None

    def _picker_key(self, key: str) -> None:
        items = self.pick_tasks if self.pick_stage == "task" else self.pick_models
        if key == k.ESC:
            if self.pick_stage == "model":
                self.pick_stage, self.pick = "task", self.pick_tasks.index(self.pick_task) if self.pick_task else 0
            else:
                self.overlay = None
        elif key in (k.UP, k.DOWN):
            self.pick = _clamp(self.pick + (1 if key == k.DOWN else -1), 0, max(0, len(items) - 1))
        elif key == k.ENTER and items:
            if self.pick_stage == "task":
                self.pick_task, self.pick_stage = items[self.pick], "model"
                self.pick = next((i for i, m in enumerate(self.pick_models) if m.ready), 0)
                return
            model = self.pick_models[self.pick]
            if not model.ready:
                self.say(f"{model.label}: {model.note}", theme.WARN)
                return
            self.overlay = None
            assert self.pick_task is not None
            self._launch(self.pick_task, model)

    def _launch(self, task: TaskChoice, model: ModelChoice) -> None:
        title = task.label.split("  (")[0]
        self._starting = title
        self.say(f"Starting {title} with {model.model}…")
        start = self.services.new_run
        assert start is not None

        def work() -> None:
            try:
                self._started = start(task, model)
            except Exception as exc:  # noqa: BLE001 - shown, the viewer keeps going
                self.say(f"{theme.ICON_ERR} {exc}", theme.ERR)
            finally:
                self._starting = None
        threading.Thread(target=work, daemon=True).start()

    def _check_all(self, _key: str) -> None:
        count = 0
        for p in self.keys.providers:
            for entry in p.keys:
                entry.status = theme.KEY_CHECKING
                threading.Thread(target=self.services.check_key, args=(p, entry), daemon=True).start()
                count += 1
        self.say(f"Checking {count} key(s)…" if count else "No key to check: a adds one")

    # VM -----------------------------------------------------------------
    def _vm_ready(self) -> bool:
        if self.vm is None:
            self.say("The VM is not available here")
            return False
        if self.vm.busy:
            self.say(f"Busy: {self.vm.job}…")
            return False
        return True

    def _vm_job(self, job: str) -> Callable[[str], None]:
        def action(_key: str) -> None:
            if not self._vm_ready():
                return
            assert self.vm is not None
            missing = self.vm.missing_tools()
            if missing:
                self.say(f"{theme.ICON_ERR} missing: {', '.join(missing)}", theme.ERR)
                return
            self.vm.start_job(job)
            self.say(f"{job.capitalize()}: see the steps on the left")
        return action

    def _vm_model(self, _key: str) -> None:
        if not self._vm_ready():
            return
        assert self.vm is not None
        self.vm_plans = self.vm.plans()
        wanted = self.vm.wanted()
        self.pick = next((i for i, p in enumerate(self.vm_plans) if p.model.alias == wanted), 0)
        self.overlay = "vm_model"

    def _vm_model_key(self, key: str) -> None:
        if key == k.ESC:
            self.overlay = None
        elif key in (k.UP, k.DOWN):
            self.pick = _clamp(self.pick + (1 if key == k.DOWN else -1), 0, max(0, len(self.vm_plans) - 1))
        elif key == k.ENTER and self.vm_plans and self.vm is not None:
            plan = self.vm_plans[self.pick]
            if not plan.ok:
                self.say(f"{plan.model.label}: {plan.reason}", theme.WARN)
                return
            self.overlay = None
            self.vm.choose(plan.model.alias)
            inst = self.vm.installed()
            if inst is None:
                self.say(f"{plan.model.label} chosen: c creates the VM ({plan.memory_mb / 1024:.1f} GB, "
                         f"{plan.cpus} vCPUs)")
            elif inst["alias"] == plan.model.alias and not self.vm.needs_switch:
                self.say(f"{plan.model.label} is already installed")
            else:
                self.vm.start_job("model")
                self.say(f"{'Resizing for' if inst['alias'] == plan.model.alias else 'Switching to'} "
                         f"{plan.model.label}: see the steps on the left")

    def _vm_power(self, key: str) -> None:
        if self.vm is not None:
            self._vm_job("stop" if self.vm.status.running else "start")(key)

    def _vm_tunnel(self, key: str) -> None:
        if not self._vm_ready():
            return
        assert self.vm is not None
        if self.vm.status.tunnel_external:
            self.say("That tunnel belongs to another process (--vm tunnel): stop it there")
        elif self.vm.status.tunnel:
            self.vm.close_tunnel()
            self.say("Tunnel closed")
            self._vm_probe(force=True)
        else:
            self._vm_job("tunnel")(key)

    def _vm_destroy(self, key: str) -> None:
        now = clock.monotonic()
        if now - self._vm_confirm > consts.STATUS_SECONDS:
            self._vm_confirm = now
            self.say("Press d again to delete the VM (the Debian image is kept)", theme.WARN)
            return
        self._vm_confirm = 0.0
        self._vm_job("destroy")(key)

    def _vm_chat(self, _key: str) -> None:
        if self.vm is None or self.services.vm_chat is None:
            return
        key = self.vm.key()
        if not key or not self.vm.status.tunnel:
            self.say("Open the tunnel first (t)")
            return
        self.say("Asking the model…")
        chat = self.services.vm_chat

        def work() -> None:
            self.vm_chat = chat(key, "Reply with one short sentence: what is 2 + 2?")
            self.say("Reply received" if self.vm_chat[0] == 200 else f"{theme.ICON_ERR} no reply",
                     theme.OK if self.vm_chat[0] == 200 else theme.ERR)
        threading.Thread(target=work, daemon=True).start()

    def _vm_probe(self, force: bool = False) -> None:
        if self.vm is None or self._vm_probing or self.vm.busy:
            return
        now = clock.monotonic()
        if not force and now - self._vm_probed < consts.VM_PROBE_SECONDS:
            return
        self._vm_probing, self._vm_probed = True, now
        machine = self.vm

        def work() -> None:
            try:
                machine.probe()
            finally:
                self._vm_probing = False
        threading.Thread(target=work, daemon=True).start()

    # Palette ------------------------------------------------------------
    def matches(self) -> List[Binding]:
        q = self.query.lower()
        return [b for b in self.keymap.commands() if b.action not in ("help", "palette")
                and (q in b.help.lower() or q in b.label.lower())]

    def _palette_key(self, key: str) -> bool:
        found = self.matches()
        if key == k.ESC:
            self.overlay = None
        elif key == k.UP:
            self.pick = max(0, self.pick - 1)
        elif key == k.DOWN:
            self.pick = min(max(0, len(found) - 1), self.pick + 1)
        elif key == k.BACKSPACE:
            self.query, self.pick = self.query[:-1], 0
        elif key == k.ENTER:
            self.overlay = None
            if found:
                action = found[self.pick].action
                return self.run(action, _PALETTE_KEYS.get(action, ""))
        elif key == k.SPACE or (len(key) == 1 and key.isprintable()):
            self.query, self.pick = self.query + (" " if key == k.SPACE else key), 0
        return True

    # -------------------------------------------------------------- time
    def tick(self, now: float) -> bool:
        """Advance what moves by itself; return True if a redraw is due."""
        moving = False
        if self._started is not None:  # a new run is ready: show it
            self.live, self._started = self._started, None
            self.opened, self.run_sel = None, 0
            self.trace = TraceState(follow=True)
            self.tab = TRACE
            moving = True
        if self._starting:
            moving = True
        live = self.live
        if live is not None:
            if live.poll(now):
                moving = True
                if live.finished:
                    self.traces = self.services.discover()
                    self.say(f"Live run ended (exit {live.exit_code})",
                             theme.OK if live.exit_code == 0 else theme.ERR)
            if self.opened is None and self.trace.follow and live.trace is not None and live.trace.steps:
                last = len(live.trace.steps) - 1
                if self.trace.step != last:
                    self.trace.step, self.trace.scroll = last, 0
            if not live.finished:
                moving = True  # spinner, elapsed time
        if self.trace.playing and now - self.trace.last_step >= consts.PLAY_STEP_SECONDS:
            self.trace.last_step = now
            if self.trace.step < self._steps_count() - 1:
                self.trace.step += 1
                self.trace.scroll = 0
            else:
                self.trace.playing = False
            moving = True
        if self.project is not None and self.project.loading:
            moving = True
        if any(e.status == theme.KEY_CHECKING for p in self.keys.providers for e in p.keys):
            moving = True
        if self.tab == VM and self.vm is not None:
            self._vm_probe()
            if self.vm.busy or self._vm_probing:
                moving = True
        if self.status[0] and now - self.status[2] > consts.STATUS_SECONDS:
            self.status = ("", theme.HINT, 0.0)
            moving = True
        return moving or self.trace.playing

    # -------------------------------------------------------------- draw
    def draw(self, width: int, height: int, now: float) -> Canvas:
        canvas = Canvas(width, height)
        spinner = theme.SPINNER[int(now / consts.FRAME_SECONDS) % len(theme.SPINNER)]
        if width < consts.TOO_SMALL[0] or height < consts.TOO_SMALL[1]:
            molecules.centered(canvas, Rect(0, 0, width, height), [
                ("Window too small", theme.HEADING),
                (f"needs {consts.TOO_SMALL[0]}×{consts.TOO_SMALL[1]}", theme.MUTED)])
            return canvas
        zones = Zones.compute(width, height, self.focus[self.tab])
        self._header(canvas, zones.header)
        if self.tab == RUNS:
            self._draw_runs(canvas, zones, spinner, now)
        elif self.tab == TRACE:
            self._draw_trace(canvas, zones, spinner, now)
        elif self.tab == PROJECT:
            self._draw_project(canvas, Rect(0, 1, width, height - 2), spinner)
        elif self.tab == KEYS:
            self._draw_keys(canvas, zones, spinner)
        else:
            self._draw_vm(canvas, zones, spinner)
        text, style, _ = self.status
        molecules.key_hints(canvas, zones.hints, self.keymap.hints(), text, style)
        screen = Rect(0, 0, width, height)
        if self.overlay == "help":
            overlays.help_overlay(canvas, screen, f"{TABS[self.tab]} page", self.keymap.commands())
        elif self.overlay == "palette":
            overlays.palette_overlay(canvas, screen, self.query, self.matches(), self.pick)
        elif self.overlay in ("add", "management"):
            self._draw_input(canvas, screen)
        elif self.overlay == "picker":
            self._draw_picker(canvas, screen)
        elif self.overlay == "vm_model" and self.vm is not None:
            inst = self.vm.installed()
            rec = vm_plan.recommended(self.vm.host, self.vm.paths.base.exists())
            vm_views.model_picker(canvas, screen, self.vm_plans, self.pick, inst["alias"] if inst else None,
                                  rec.model.alias if rec else None)
        return canvas

    def _header(self, canvas: Canvas, rect: Rect) -> None:
        molecules.unclip(canvas)
        canvas.fill(rect, theme.BASE)
        x = rect.x + 1 + canvas.put(rect.x + 1, rect.y, f"{theme.ICON_APP} Agent Perry", theme.APP_TITLE)
        tabs_w = molecules.tabs_width(TABS)
        where = self._location()
        if where:
            canvas.put(x, rect.y, molecules.truncate(f" {theme.ICON_SEP} {where}", rect.w - x - tabs_w - 3),
                       theme.MUTED)
        molecules.tabs(canvas, rect.x + rect.w - tabs_w - 1, rect.y, TABS, self.tab)

    def _location(self) -> str:
        if self.tab == TRACE:
            trace, live = self.current()
            if live is not None:
                return f"live {theme.ICON_SEP} {live.title}"
            return trace.task_id if trace else ""
        if self.tab == KEYS:
            p = self._provider()
            return p.name if p else ""
        if self.tab == VM and self.vm is not None:
            return f"{self.vm.job} {theme.ICON_SEP} working" if self.vm.busy else ""
        if self._starting:
            return f"starting {self._starting}…"
        if self.tab == RUNS and self.live is not None and not self.live.finished:
            return f"live run {theme.ICON_SEP} {self.live.title}"
        return ""

    def _draw_runs(self, canvas: Canvas, zones: Zones, spinner: str, now: float) -> None:
        run_views.run_list(canvas, zones.nav, self.traces, self.live, self.run_sel, self.focus[RUNS] == 0, spinner)
        trace, live = self.selected_run()
        run_views.run_summary(canvas, zones.content, trace, self._limits_for(trace), live, now)
        if zones.inspector.w:
            last = len(trace.steps) - 1 if trace and trace.steps else 0
            run_views.budget_at(canvas, zones.inspector, trace, last, self._limits_for(trace), live, now)

    def _draw_trace(self, canvas: Canvas, zones: Zones, spinner: str, now: float) -> None:
        trace, live = self.current()
        focus = self.focus[TRACE]
        thinking = live is not None and not live.finished
        n = len(trace.steps) if trace else 0
        self.trace.step = _clamp(self.trace.step, 0, max(0, n - 1))
        run_views.step_list(canvas, zones.nav, trace, self.trace.step, focus == 0, thinking, spinner)
        if self.trace.prompt and trace is not None:
            self.trace.scroll = run_views.prompt_view(canvas, zones.content, trace, self.trace.scroll, focus == 1)
        else:
            step = trace.steps[self.trace.step] if n else None
            title = f"Step {step.step}" if step else "Step"
            self.trace.scroll = run_views.step_detail(canvas, zones.content, step, self.trace.scroll,
                                                      focus == 1, title)
        if zones.inspector.w:
            run_views.budget_at(canvas, zones.inspector, trace, self.trace.step, self._limits_for(trace), live, now)

    def _draw_project(self, canvas: Canvas, body: Rect, spinner: str) -> None:
        if self.project is None:
            self._refresh("")
        info = self.project
        assert info is not None
        left_w = body.w // 2 if body.w >= consts.MEDIUM else body.w
        arch_h = len(project_views.ARCHITECTURE) + 4
        budget_h = len(info.limits) + 5
        project_views.architecture(canvas, Rect(body.x, body.y, left_w, arch_h))
        project_views.budgets(canvas, Rect(body.x, body.y + arch_h, left_w, budget_h), info)
        rest = body.h - arch_h - budget_h
        if left_w == body.w:  # narrow: sandbox then tools under each other
            half = rest // 2
            project_views.sandbox(canvas, Rect(body.x, body.y + arch_h + budget_h, body.w, half), info, spinner)
            self.tools_scroll = project_views.tools(
                canvas, Rect(body.x, body.y + arch_h + budget_h + half, body.w, rest - half), info,
                self.tools_scroll, True, spinner)
            return
        project_views.sandbox(canvas, Rect(body.x, body.y + arch_h + budget_h, left_w, rest), info, spinner)
        self.tools_scroll = project_views.tools(canvas, Rect(body.x + left_w, body.y, body.w - left_w, body.h),
                                                info, self.tools_scroll, True, spinner)

    def _draw_keys(self, canvas: Canvas, zones: Zones, spinner: str) -> None:
        ks, focus = self.keys, self.focus[KEYS]
        key_views.provider_list(canvas, zones.nav, ks.providers, ks.provider, focus == 0, spinner)
        p = self._provider()
        if p is not None and zones.content.w:
            key_views.provider_detail(canvas, zones.content, p, ks.key, focus == 1, spinner,
                                      bool(self.services.management_key()))
        if zones.inspector.w:
            key_views.rules(canvas, zones.inspector)

    def _draw_vm(self, canvas: Canvas, zones: Zones, spinner: str) -> None:
        if self.vm is None:
            molecules.centered(canvas, Rect(0, 1, canvas.width, canvas.height - 2),
                               [("The VM is not available here.", theme.MUTED)])
            return
        if zones.nav.w:
            vm_views.steps(canvas, zones.nav, self.vm, spinner)
        if zones.content.w:
            vm_views.overview(canvas, zones.content, self.vm, self.vm_chat, self._vm_probing,
                              self.vm.missing_tools())
        if zones.inspector.w:
            vm_views.log(canvas, zones.inspector, self.vm)

    def _draw_picker(self, canvas: Canvas, screen: Rect) -> None:
        tasks = self.pick_stage == "task"
        rows = [(t.label, True, "") for t in self.pick_tasks] if tasks else \
            [(m.label, m.ready, m.note) for m in self.pick_models]
        title = "New run · 1/2 task" if tasks else f"New run · 2/2 model · {self.pick_task.label.split('  (')[0]}" \
            if self.pick_task else "New run"
        width = min(screen.w - 4, max(60, max(len(r[0]) + len(r[2]) for r in rows) + 10))
        rect = overlays.popup_rect(screen, width, min(len(rows), consts.PICKER_ROWS) + 5)
        inner = molecules.frame(canvas, rect, title, True, popup=True)
        top = molecules.scroll_window(self.pick, len(rows), inner.h - 2)
        for i, (label, ready, note) in enumerate(rows[top:top + inner.h - 2]):
            y, index = inner.y + i, top + i
            if index == self.pick:
                molecules.list_row(canvas, inner, y, label, True, True)
            else:
                canvas.put(inner.x, y, molecules.truncate(label, inner.w), (theme.POPUP if ready
                           else theme.FAINT.on(theme.RAISED)))
            if note:
                style = theme.SELECTED_FOCUSED if index == self.pick else theme.MUTED.on(theme.RAISED)
                canvas.put(inner.x + inner.w - len(note), y, note, style)
        hint = "↑ ↓ choose · Enter " + ("next" if tasks else "run") + " · Esc " + ("cancel" if tasks else "back")
        canvas.put(inner.x, inner.y + inner.h - 1, molecules.truncate(hint, inner.w), theme.MUTED.on(theme.RAISED))

    def _draw_input(self, canvas: Canvas, screen: Rect) -> None:
        p = self._provider()
        title = "OpenRouter management key (used once, not saved)" if self.overlay == "management" \
            else f"Paste a {p.name if p else ''} key"
        rect = overlays.popup_rect(screen, max(56, len(title) + 8), 6)
        inner = molecules.frame(canvas, rect, title, True, popup=True)
        shown = keys.mask(self.query) if self.query else ""
        overlays.input_line(canvas, inner, shown)
        canvas.put(inner.x, inner.y + 1, "Enter saves · Esc cancels", theme.MUTED.on(theme.RAISED))


def run_viewer(viewer: Viewer) -> int:
    """Open the interactive viewer; return the process exit code."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("Error: the viewer needs an interactive terminal (use --summary otherwise)", file=sys.stderr)
        return 1
    from term import terminal

    try:
        with terminal() as term:
            shown = None
            dirty = True
            while True:
                size = term.size()
                now = clock.monotonic()
                if dirty or size != shown:
                    term.write(viewer.draw(size[0], size[1], now).render())
                    shown, dirty = size, False
                pressed = term.read_keys(consts.FRAME_SECONDS)
                for key in pressed:
                    if not viewer.handle(key):
                        return 0
                dirty = bool(pressed) or viewer.tick(clock.monotonic())
    except KeyboardInterrupt:
        if viewer.live is not None and not viewer.live.finished:
            viewer.live.stop()
        return 0
