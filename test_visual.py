"""Tests of the viewer, without a terminal, a network or API keys.

Run from the project root: ``python -m unittest discover -s visual``.
Providers are a local HTTP server, the agent is a small script, and the
``.env`` is a temporary file: nothing real is read or written.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import keymap as k  # noqa: E402
import keys  # noqa: E402
import molecules  # noqa: E402
import page  # noqa: E402
import runs  # noqa: E402
import theme  # noqa: E402
from canvas import Canvas  # noqa: E402
from models import KeyEntry, Limits, ProjectInfo, Provider, Step, Trace  # noqa: E402

LIMITS = {"mbpp": Limits(10, 6000, 1500, 120.0), "swebench": Limits(30, 300000, 10000, 900.0)}


def solution(task="2", benchmark="mbpp", steps=2, success=True, error=None) -> dict:
    return {
        "task_id": task, "benchmark": benchmark, "success": success,
        "solution": "def f(x):\n    return x\n", "iterations": steps, "total_requests": steps,
        "total_input_tokens": 1000 * steps, "total_output_tokens": 50 * steps,
        "total_time_seconds": 3.5, "system_prompt": "You are Agent Perry.", "error": error,
        "timestamp": f"2026-12-14T10:0{steps}:00",
        "steps": [{
            "step": i + 1, "input_tokens": 1000, "output_tokens": 50, "request_time_ms": 800.0,
            "timestamp": "2026-12-14T10:00:00", "model_name": "qwen/qwen3-coder:free",
            "api_url": "https://openrouter.ai/api/v1",
            "llm_output": f"Thought: try {i}.\n```python\nprint(run_tests(code, test_list))\n```",
            "sandbox_input": "print(run_tests(code, test_list))" if i < steps - 1 else "final_answer(code)",
            "sandbox_output": "ok" if i < steps - 1 else "[final_answer received]", "retries": 0,
        } for i in range(steps)],
    }


def write(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


# --------------------------------------------------------------- fake provider
class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}

    def _answer(self) -> None:
        key = self.headers.get("Authorization", "").removeprefix("Bearer ")
        status, body = self.routes.get((self.command, self.path, key), (401, {"error": {"message": "bad"}}))
        if self.command == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            type(self).posted = json.loads(self.rfile.read(length) or b"{}")
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = _answer

    def log_message(self, *args) -> None:
        pass


class FakeProvider:
    def __enter__(self) -> "FakeProvider":
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()


# --------------------------------------------------------------- models / runs
class TraceTest(unittest.TestCase):
    def test_load_and_derived_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Trace.load(write(Path(tmp) / "solution.json", solution(steps=3)))
        self.assertIsNotNone(t)
        assert t is not None
        self.assertEqual((t.task_id, t.iterations, len(t.steps)), ("2", 3, 3))
        self.assertEqual(t.model, "qwen/qwen3-coder:free")
        self.assertEqual(t.provider, "openrouter.ai")
        self.assertEqual(t.state, theme.SOLVED)
        self.assertEqual(t.totals_at(1), (2000, 100))
        self.assertEqual(t.steps[0].thought, "try 0.")
        self.assertEqual(t.steps[0].tools, ["run_tests"])
        self.assertTrue(t.steps[-1].final)

    def test_partial_or_foreign_files_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "x.json"
            p.write_text('{"steps": [')          # a file being rewritten
            self.assertIsNone(Trace.load(p))
            p.write_text('{"task_id": "2"}')      # a task file, not a solution
            self.assertIsNone(Trace.load(p))
            self.assertIsNone(Trace.load(Path(tmp) / "missing.json"))

    def test_missing_fields_get_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Trace.load(write(Path(tmp) / "s.json", {"benchmark": "mbpp", "steps": [{"step": 1}]}))
        assert t is not None
        self.assertEqual(t.steps[0].input_tokens, 0)
        self.assertTrue(t.steps[0].no_code)

    def test_moulinette_verdict_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write(folder / "solution.json", solution(success=True))
            (folder / "validation.log").write_text("...\nOverall: FAILED\n")
            t = Trace.load(folder / "solution.json")
        assert t is not None
        self.assertEqual(t.state, theme.FAILED)

    def test_tools_ignore_names_inside_strings(self) -> None:
        step = Step(1, sandbox_input='print(edit_file("a.py", "x = f(1)", "y = g(2)"))\nrun_tests()')
        self.assertEqual(step.tools, ["edit_file", "run_tests"])
        self.assertEqual(Step(1, sandbox_input="read_file('a' +").tools, ["read_file"])

    def test_patch_files(self) -> None:
        t = Trace.from_dict("x", {**solution(benchmark="swebench"),
                                  "solution": "diff --git a/sympy/a.py b/sympy/a.py\n+x\n"})
        self.assertEqual(t.patch_files, ["sympy/a.py"])


class ViewerFolders(unittest.TestCase):
    """Point the viewer's own runs/ and tasks/ at an empty folder."""

    def setUp(self) -> None:
        self._folders = tempfile.TemporaryDirectory()
        self._old_dirs = runs.RUNS_DIR, runs.TASKS_DIR
        runs.RUNS_DIR = Path(self._folders.name) / "runs"
        runs.TASKS_DIR = Path(self._folders.name) / "tasks"

    def tearDown(self) -> None:
        runs.RUNS_DIR, runs.TASKS_DIR = self._old_dirs
        self._folders.cleanup()


class RunsTest(ViewerFolders):
    def test_discover_newest_first_and_task_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root / "cache" / "mbpp_solution.json", solution(steps=1))
            write(root / "cache" / "mbpp_task.json", {"task_id": 2})
            write(root / "results" / "runs" / "m" / "t" / "solution.json", solution(task="9", steps=3))
            found = runs.discover(root)
            self.assertEqual([t.task_id for t in found], ["9", "2"])
            self.assertEqual(runs.task_file_for(found[1]), (root / "cache" / "mbpp_task.json"))

    def test_live_run_follows_the_file_until_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "solution.json"
            script = ("import json,sys,time\n"
                      f"data=json.loads({json.dumps(json.dumps(solution(steps=2)))})\n"
                      "print('step 1', file=sys.stderr, flush=True)\n"
                      f"open({str(out)!r},'w').write(json.dumps(data))\n")
            live = runs.LiveRun([sys.executable, "-c", script], tmp, out, "mbpp · 2")
            live.start()
            deadline = time.monotonic() + 10
            while not live.finished and time.monotonic() < deadline:
                live.poll(time.monotonic() + 1)
                time.sleep(0.05)
            live.poll(time.monotonic() + 2)
            self.assertTrue(live.finished)
            self.assertEqual(live.exit_code, 0)
            assert live.trace is not None
            self.assertEqual(len(live.trace.steps), 2)
            self.assertIn("step 1", list(live.log))

    def test_stop_sends_sigterm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            live = runs.LiveRun([sys.executable, "-c", "import time; time.sleep(30)"], tmp,
                                Path(tmp) / "s.json", "x")
            live.start()
            live.stop()
            deadline = time.monotonic() + 10
            while not live.finished and time.monotonic() < deadline:
                live.poll(time.monotonic() + 1)
                time.sleep(0.05)
            self.assertTrue(live.finished)
            self.assertNotEqual(live.exit_code, 0)
            self.assertEqual(live.state, theme.FAILED)


# --------------------------------------------------------------- keys
class EnvFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / ".env"
        self.saved = {n: os.environ.pop(n) for n in list(os.environ) if n.startswith("TESTPROV_")}

    def tearDown(self) -> None:
        for n in [n for n in os.environ if n.startswith("TESTPROV_")]:
            del os.environ[n]
        os.environ.update(self.saved)
        self.tmp.cleanup()

    def test_add_uses_free_names_and_fills_placeholders(self) -> None:
        self.path.write_text("# keys\nTESTPROV_KEY=\nOTHER=1\n")
        env = keys.EnvFile(self.path)
        self.assertEqual(env.add("TESTPROV_KEY", "sk-aaaa1111"), "TESTPROV_KEY")
        self.assertEqual(env.add("TESTPROV_KEY", "sk-bbbb2222"), "TESTPROV_KEY_2")
        text = self.path.read_text()
        self.assertIn("TESTPROV_KEY=sk-aaaa1111\n", text)
        self.assertIn("TESTPROV_KEY_2=sk-bbbb2222\n", text)
        self.assertIn("OTHER=1", text)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_rejects_things_that_are_not_keys(self) -> None:
        env = keys.EnvFile(self.path)
        for bad in ("", "two words", "a\nB=c", "x#y"):
            with self.assertRaises(ValueError):
                env.add("TESTPROV_KEY", bad)

    def test_collect_reads_numbered_and_comma_separated(self) -> None:
        self.path.write_text("TESTPROV_KEY=k1,k2\nTESTPROV_KEY_3=k3\n")
        os.environ["TESTPROV_KEY_2"] = "k4"
        [p] = keys.collect([("prov", "http://x", ["TESTPROV_KEY"])], keys.EnvFile(self.path))
        self.assertEqual([e.value for e in p.keys], ["k1", "k2", "k4", "k3"])
        self.assertEqual(p.keys[2].source, "environment")

    def test_mask_shows_only_the_end(self) -> None:
        self.assertEqual(keys.mask("sk-or-v1-abcdef123456"), "••••••••3456")
        self.assertEqual(keys.mask("short"), "••••••••")


class KeyCheckTest(unittest.TestCase):
    def test_verdicts(self) -> None:
        with FakeProvider() as fake:
            _Handler.routes = {
                ("GET", "/v1/models", "good"): (200, {"data": [{"id": "a"}, {"id": "b"}]}),
                ("GET", "/v1/models", "busy"): (429, {}),
                ("GET", "/v1/models", "broke"): (402, {}),
            }
            p = Provider("groq", fake.url + "/v1", ["GROQ_API_KEY"])
            verdicts = {}
            for value in ("good", "busy", "broke", "wrong"):
                e = KeyEntry("GROQ_API_KEY", value, ".env")
                keys.check(p, e)
                verdicts[value] = (e.status, e.detail)
        self.assertEqual(verdicts["good"], (theme.KEY_OK, "valid · 2 models available"))
        self.assertEqual(verdicts["busy"][0], theme.KEY_LIMITED)
        self.assertEqual(verdicts["broke"][0], theme.KEY_LIMITED)
        self.assertEqual(verdicts["wrong"][0], theme.KEY_BAD)

    def test_unreachable(self) -> None:
        e = KeyEntry("X", "k", ".env")
        keys.check(Provider("x", "http://127.0.0.1:9", ["X"]), e)
        self.assertEqual(e.status, theme.KEY_BAD)
        self.assertIn("unreachable", e.detail)

    def test_openrouter_info_and_create(self) -> None:
        with FakeProvider() as fake:
            _Handler.routes = {
                ("GET", "/api/v1/key", "or-key"): (200, {"data": {
                    "label": "mine", "free_model_daily_requests": {"used": 3, "limit": 50}}}),
                ("POST", "/api/v1/keys", "mgmt"): (201, {"data": {"hash": "h"}, "key": "sk-or-new"}),
            }
            info_url, keys_url = keys.OPENROUTER_KEY_INFO_URL, keys.OPENROUTER_KEYS_URL
            keys.OPENROUTER_KEY_INFO_URL = fake.url + "/api/v1/key"
            keys.OPENROUTER_KEYS_URL = fake.url + "/api/v1/keys"
            try:
                e = KeyEntry("OPENROUTER_API_KEY", "or-key", ".env")
                keys.check(Provider("openrouter", "unused", ["OPENROUTER_API_KEY"]), e)
                self.assertEqual(e.detail, "valid · free requests today 3/50 · mine")
                self.assertEqual(keys.openrouter_create_key("mgmt", "agent-perry-test"), "sk-or-new")
                self.assertEqual(_Handler.posted, {"name": "agent-perry-test"})
                with self.assertRaises(PermissionError):
                    keys.openrouter_create_key("not-management", "x")
            finally:
                keys.OPENROUTER_KEY_INFO_URL, keys.OPENROUTER_KEYS_URL = info_url, keys_url


# --------------------------------------------------------------- molecules
class GaugeTest(unittest.TestCase):
    def style_of(self, value: float) -> theme.Style:
        c = Canvas(40, 1)
        molecules.budget_gauge(c, 0, 0, 40, "input", value, 100, f"{value}/100")
        return c.styles[0][10]

    def test_colors_follow_the_budget(self) -> None:
        self.assertEqual(self.style_of(50), theme.GAUGE_FILL)
        self.assertEqual(self.style_of(85), theme.GAUGE_WARN)
        self.assertEqual(self.style_of(120), theme.GAUGE_OVER)

    def test_over_budget_has_an_icon(self) -> None:
        c = Canvas(40, 1)
        molecules.budget_gauge(c, 0, 0, 40, "input", 120, 100, "120/100")
        self.assertIn(theme.ICON_ERR, c.text())


# --------------------------------------------------------------- viewer
class FakeServices:
    def __init__(self, traces, providers=None) -> None:
        self.traces = traces
        self.provs = providers or []
        self.added: list = []
        self.opened: list = []
        self.created: list = []
        self.live = None

    def make(self) -> page.Services:
        def add_key(base: str, value: str) -> str:
            self.added.append((base, value))
            prov = next(p for p in self.provs if base in p.env_names)
            prov.keys.append(KeyEntry(base, value, ".env"))
            return base

        def create(mgmt: str, name: str) -> str:
            self.created.append((mgmt, name))
            return "sk-or-generated-0001"

        def load_project(info: ProjectInfo) -> None:
            info.limits = LIMITS
            info.hardening = {"landlock": "on (ABI 6, tcp denied)", "network_namespace": "off"}

        return page.Services(
            discover=lambda: list(self.traces), limits=lambda: LIMITS, load_project=load_project,
            providers=lambda: self.provs, check_key=lambda p, e: setattr(e, "status", theme.KEY_OK),
            add_key=add_key, create_openrouter_key=create, management_key=lambda: None,
            open_url=lambda url: self.opened.append(url) or True,
            start_live=lambda trace: self.live, key_page=lambda name: keys.help_for(name).page)


def traces(n: int = 2) -> list:
    return [Trace.from_dict(f"/x/{i}.json", solution(task=str(i), steps=i + 2)) for i in range(n)]


class ViewerTest(unittest.TestCase):
    SIZES = ((160, 45), (130, 34), (100, 30), (70, 22), (40, 10))

    def draw_all(self, v: page.Viewer) -> None:
        for w, h in self.SIZES:
            c = v.draw(w, h, 1.0)
            self.assertEqual(len(c.text().splitlines()), h)

    def test_every_page_draws_at_every_size(self) -> None:
        providers = [Provider("openrouter", "https://openrouter.ai/api/v1", ["OPENROUTER_API_KEY"],
                              [KeyEntry("OPENROUTER_API_KEY", "sk-or-v1-secret-9999", ".env")]),
                     Provider("ollama", "http://localhost:11434/v1", [])]
        v = page.Viewer(FakeServices(traces(), providers).make())
        for tab in "1234":
            v.handle(tab)
            self.draw_all(v)
            v.handle(k.TAB)
            self.draw_all(v)
            v.handle("?")
            self.draw_all(v)
            v.handle(k.ESC)

    def test_empty_project_draws(self) -> None:
        v = page.Viewer(FakeServices([]).make())
        for tab in "1234":
            v.handle(tab)
            self.draw_all(v)
        self.assertIn("No run found", v.draw(130, 34, 0).text() if v.handle("1") else "")

    def test_open_a_run_then_step_and_play(self) -> None:
        v = page.Viewer(FakeServices(traces()).make())
        v.handle(k.DOWN)
        v.handle(k.ENTER)
        self.assertEqual(v.tab, page.TRACE)
        trace, live = v.current()
        self.assertIsNone(live)
        assert trace is not None
        self.assertEqual(trace.task_id, "1")
        self.assertIn("Step 1", v.draw(130, 34, 0).text())
        v.handle(k.RIGHT)
        self.assertEqual(v.trace.step, 1)
        v.handle(k.END)
        self.assertEqual(v.trace.step, 2)
        v.handle(k.RIGHT)  # stays on the last step
        self.assertEqual(v.trace.step, 2)
        v.handle(k.SPACE)  # at the end: replays from the start
        self.assertEqual(v.trace.step, 0)
        self.assertTrue(v.tick(v.trace.last_step + 2))
        self.assertEqual(v.trace.step, 1)
        v.handle("p")
        self.assertIn("System prompt", v.draw(130, 34, 0).text())
        v.handle(k.ESC)  # closes the prompt first
        self.assertFalse(v.trace.prompt)

    def test_secrets_never_drawn_whole(self) -> None:
        secret = "sk-or-v1-verysecretvalue-4242"
        prov = Provider("openrouter", "u", ["OPENROUTER_API_KEY"], [KeyEntry("OPENROUTER_API_KEY", secret, ".env")])
        v = page.Viewer(FakeServices([], [prov]).make(), start_tab=page.KEYS)
        v.handle(k.TAB)
        screen = v.draw(130, 34, 0).text()
        self.assertNotIn(secret[:-4], screen)
        self.assertIn("4242", screen)

    def test_add_key_flow_masks_input(self) -> None:
        fake = FakeServices([], [Provider("groq", "u", ["GROQ_API_KEY"])])
        v = page.Viewer(fake.make(), start_tab=page.KEYS)
        v.handle("a")
        self.assertEqual(v.overlay, "add")
        for ch in "gsk_abcdef987654":
            v.handle(ch)
        self.assertNotIn("gsk_abcdef", v.draw(130, 34, 0).text())
        v.handle(k.ENTER)
        self.assertEqual(fake.added, [("GROQ_API_KEY", "gsk_abcdef987654")])
        self.assertIsNone(v.overlay)
        self.assertEqual(len(v.keys.providers[0].keys), 1)

    def test_generate_asks_for_a_management_key_once(self) -> None:
        fake = FakeServices([], [Provider("openrouter", "u", ["OPENROUTER_API_KEY"])])
        v = page.Viewer(fake.make(), start_tab=page.KEYS)
        v.handle("g")
        self.assertEqual(v.overlay, "management")
        for ch in "mgmt-key":
            v.handle(ch)
        v.handle(k.ENTER)
        deadline = time.monotonic() + 5
        while not fake.added and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(fake.created[0][0], "mgmt-key")
        self.assertEqual(fake.added, [("OPENROUTER_API_KEY", "sk-or-generated-0001")])  # not the management key

    def test_generate_only_for_openrouter(self) -> None:
        fake = FakeServices([], [Provider("groq", "u", ["GROQ_API_KEY"])])
        v = page.Viewer(fake.make(), start_tab=page.KEYS)
        v.handle("g")
        self.assertIsNone(v.overlay)
        self.assertIn("OpenRouter", v.status[0])

    def test_open_key_page_and_check(self) -> None:
        prov = Provider("groq", "u", ["GROQ_API_KEY"], [KeyEntry("GROQ_API_KEY", "k", ".env")])
        fake = FakeServices([], [prov])
        v = page.Viewer(fake.make(), start_tab=page.KEYS)
        v.handle("o")
        self.assertEqual(fake.opened, ["https://console.groq.com/keys"])
        v.handle("c")
        deadline = time.monotonic() + 5
        while prov.keys[0].status != theme.KEY_OK and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(prov.keys[0].status, theme.KEY_OK)

    def test_palette_runs_actions(self) -> None:
        v = page.Viewer(FakeServices(traces()).make())
        v.handle(k.CTRL_K)
        for ch in "step by step":
            v.handle(ch if ch != " " else k.SPACE)
        v.handle(k.ENTER)
        self.assertEqual(v.tab, page.TRACE)

    def test_hints_help_and_palette_share_the_keymap(self) -> None:
        for keymap in page.KEYMAPS.values():
            actions = {b.action for b in keymap.commands()}
            self.assertTrue({"help", "palette", "quit", "tab", "focus"} <= actions)
            keys_seen = [key for b in keymap.commands() for key in b.keys]
            self.assertEqual(len(keys_seen), len(set(keys_seen)), "a key bound twice")

    def test_follow_live_run(self) -> None:
        class FakeLive:
            title, finished, exit_code, updated, started, ended = "mbpp · 2", False, None, 0.0, 0.0, None
            log: list = []
            trace = Trace.from_dict("x", solution(steps=1))
            state = theme.LIVE

            def poll(self, now):
                return False

            def elapsed(self, now):
                return 1.0

            def stop(self):
                self.finished = True

        live = FakeLive()
        v = page.Viewer(FakeServices([]).make(), live=live, start_tab=page.TRACE)  # type: ignore[arg-type]
        self.assertTrue(v.tick(0))
        live.trace = Trace.from_dict("x", solution(steps=3))
        v.tick(1)
        self.assertEqual(v.trace.step, 2)
        self.assertIn("thinking", v.draw(130, 34, 0).text())
        self.assertFalse(v.handle("q"))  # quitting stops the live agent
        self.assertTrue(live.finished)


# --------------------------------------------------------------- VM
import hashlib  # noqa: E402

import vm  # noqa: E402
from unittest import mock  # noqa: E402


class SystemEnvTest(unittest.TestCase):
    def test_virtualenv_left_out(self) -> None:
        """virt-install (#!/usr/bin/env python3) must not run on the viewer's venv."""
        venv = "/proj/.venv"
        environ = {"PATH": os.pathsep.join([venv + "/bin", "/usr/local/bin", "/usr/bin"]),
                   "VIRTUAL_ENV": venv, "HOME": "/home/me"}
        with mock.patch.dict(os.environ, environ, clear=True):
            env = vm.system_env()
        self.assertEqual(env["PATH"], os.pathsep.join(["/usr/local/bin", "/usr/bin"]))
        self.assertNotIn("VIRTUAL_ENV", env)
        self.assertEqual(env["HOME"], "/home/me")


class FakeTunnel:
    stderr = None

    def __init__(self) -> None:
        self.alive = True

    def poll(self):
        return None if self.alive else 0

    def terminate(self) -> None:
        self.alive = False

    def wait(self, timeout=None) -> int:
        return 0

    def kill(self) -> None:
        self.alive = False


class FakeHost:
    """libvirt, ssh, downloads and the server, as the VM module sees them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list = []
        self.stdins: list = []
        self.defined = False
        self.running = False
        self.image = b"debian image bytes"
        self.kib = self.cpus = self.disk_gb = 0

    def run(self, cmd, stdin=None, timeout=60.0):
        cmd = list(cmd)
        self.calls.append(cmd)
        self.stdins.append(stdin)
        tool = cmd[0]
        if tool == "virsh":
            sub = cmd[3]
            if sub == "domstate":
                if not self.defined:
                    return 1, "error: failed to get domain 'agent-perry-llm'"
                return 0, "running" if self.running else "shut off"
            if sub == "start":
                self.running = True
            if sub in ("shutdown", "destroy"):
                self.running = False
            if sub == "undefine":
                self.defined = False
            if sub == "dominfo":
                return 0, f"Name: x\nCPU(s):         {self.cpus}\nMax memory:     {self.kib} KiB\n"
            if sub in ("setmaxmem", "setmem"):
                self.kib = int(cmd[5].rstrip("K"))
            if sub == "setvcpus":
                self.cpus = int(cmd[5])
            return 0, ""
        if tool == "virt-install":
            self.defined = self.running = True
            self.kib = int(cmd[cmd.index("--memory") + 1]) * 1024
            self.cpus = int(cmd[cmd.index("--vcpus") + 1])
            return 0, ""
        if tool == "ssh-keygen":
            key = Path(cmd[cmd.index("-f") + 1])
            key.write_text("PRIVATE")
            key.with_suffix(".pub").write_text("ssh-ed25519 AAAAfake agent-perry-llm-vm")
            return 0, ""
        if tool == "genisoimage":
            Path(cmd[cmd.index("-output") + 1]).write_bytes(b"iso")
            return 0, ""
        if tool == "qemu-img" and cmd[1] == "info":
            return 0, json.dumps({"virtual-size": self.disk_gb * 1024 ** 3})
        if tool == "qemu-img" and cmd[1] == "resize":
            self.disk_gb = int(cmd[-1].rstrip("G"))
            return 0, ""
        if tool == "qemu-img":
            Path(cmd[-2]).write_bytes(b"qcow2")
            self.disk_gb = int(cmd[-1].rstrip("G"))
            return 0, ""
        if tool == "ssh":
            return (0, "== server ready") if self.running else (255, "Connection refused")
        return 127, "unknown"

    def download(self, url, dest, progress):
        if url.endswith("SHA512SUMS"):
            digest = hashlib.sha512(self.image).hexdigest()
            dest.write_text(f"{digest}  {vm.IMAGE_NAME}\n")
        else:
            progress("1 / 1 MB")
            dest.write_bytes(self.image)

    def http(self, url, key):
        return (200, "{}") if key.startswith("sk-local-") else (401, "")


import vm_plan  # noqa: E402

GiB = 1024 ** 3
PC16 = vm_plan.Host(cpus=8, ram=16 * GiB, ram_available=10 * GiB, disk_free=200 * GiB, kvm=True)


def wait_job(machine: vm.LlmVm) -> None:
    deadline = time.monotonic() + 10
    while machine.busy and time.monotonic() < deadline:
        time.sleep(0.01)


class VmBase(unittest.TestCase):
    """A VM on a fake host (no libvirt, SSH or network)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.host = FakeHost(root)
        self.project_env = root / ".env"  # must never be touched by the VM
        self.pc = PC16
        self.machine = vm.LlmVm(root / "llm-vm", runner=self.host.run, http=self.host.http,
                                download=self.host.download, spawn=lambda cmd: FakeTunnel(),
                                host=lambda: self.pc)
        self.machine.port_open = lambda: False  # type: ignore[method-assign]  # never the real host
        self.patch = [("VM_TUNNEL_SETTLE", 0.0), ("VM_POLL_SECONDS", 0.0)]
        self.old = {n: getattr(vm.consts, n) for n, _ in self.patch}
        for n, v in self.patch:
            setattr(vm.consts, n, v)

    def tearDown(self) -> None:
        for n, v in self.old.items():
            setattr(vm.consts, n, v)
        self.tmp.cleanup()


class VmTest(VmBase):
    def test_create_runs_every_step_and_keeps_the_key_secret(self) -> None:
        self.assertTrue(self.machine.start_job("create"))
        wait_job(self.machine)
        self.assertEqual(self.machine.job_error, "")
        self.assertTrue(all(s.state == vm.DONE for s in self.machine.steps), self.machine.steps)
        key = self.machine.key()
        assert key is not None
        self.assertTrue(key.startswith("sk-local-"))
        self.assertEqual(self.machine.paths.api_key.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.project_env.exists())  # the project's .env is not the VM's business
        for cmd in self.host.calls:  # the key never appears on a command line
            self.assertNotIn(key, " ".join(cmd))
        self.assertIn(key + "\n", self.host.stdins)  # it goes through stdin
        st = self.machine.status
        self.assertEqual((st.defined, st.running, st.ssh, st.tunnel, st.model), (True,) * 5)

    def test_create_again_skips_what_exists(self) -> None:
        self.machine.start_job("create")
        wait_job(self.machine)
        self.machine.start_job("create")
        wait_job(self.machine)
        skipped = {s.name for s in self.machine.steps if s.state == vm.SKIPPED}
        self.assertTrue({"Download Debian image", "SSH key", "API key", "Disk"} <= skipped)

    def test_bad_image_checksum_stops_and_deletes(self) -> None:
        def bad(url, dest, progress):
            if url.endswith("SHA512SUMS"):
                dest.write_text(f"{'0' * 128}  {vm.IMAGE_NAME}\n")
            else:
                dest.write_bytes(b"tampered")
        self.machine.download = bad
        self.machine.start_job("create")
        wait_job(self.machine)
        self.assertIn("checksum", self.machine.job_error)
        self.assertFalse(self.machine.paths.base.exists())
        self.assertFalse(any(c[0] == "virt-install" for c in self.host.calls))

    def test_server_accepting_any_key_is_an_error(self) -> None:
        self.machine.http = lambda url, key: (200, "{}")
        self.machine.start_job("create")
        wait_job(self.machine)
        self.assertIn("wrong key", self.machine.job_error)

    def test_stop_and_destroy_keep_the_image(self) -> None:
        self.machine.start_job("create")
        wait_job(self.machine)
        self.machine.start_job("stop")
        wait_job(self.machine)
        self.assertFalse(self.host.running)
        self.assertIsNone(self.machine.tunnel)
        self.machine.start_job("destroy")
        wait_job(self.machine)
        self.assertFalse(self.host.defined)
        self.assertFalse(self.machine.paths.disk.exists())
        self.assertTrue(self.machine.paths.base.exists())

    def test_tunnel_of_another_process_is_reused(self) -> None:
        self.machine.start_job("create")
        wait_job(self.machine)
        self.machine.close_tunnel()
        self.machine.port_open = lambda: True  # type: ignore[method-assign]
        st = self.machine.probe()
        self.assertTrue(st.tunnel and st.tunnel_external and st.model)
        self.machine.start_job("tunnel")
        wait_job(self.machine)
        self.assertEqual(self.machine.steps[0].state, vm.SKIPPED)
        self.assertIsNone(self.machine.tunnel)

    def test_vm_is_private(self) -> None:
        plan = self.machine.plan_for("qwen3-0.6b")
        cmd = " ".join(vm.virt_install(self.machine.paths, plan))
        self.assertIn("portForward0.address=127.0.0.1", cmd)
        self.assertIn("--graphics none", cmd)
        tunnel = vm.tunnel_command(self.machine.paths)
        self.assertIn(f"127.0.0.1:{vm.consts.VM_LOCAL_PORT}:127.0.0.1:{vm.consts.VM_LLM_PORT}", tunnel)
        data = vm.user_data("ssh-ed25519 AAAA x")
        self.assertIn("lock_passwd: true", data)
        self.assertIn("ssh_pwauth: false", data)
        script = vm.provision_script(plan)
        self.assertIn("--host 127.0.0.1", script)
        self.assertEqual(script.count("sha256sum -c"), 2)
        self.assertIn("--reasoning off", script)

    def test_vm_page(self) -> None:
        services = FakeServices([]).make()
        services.vm = self.machine
        services.vm_chat = lambda key, prompt: (200, "4.", 0.5)
        v = page.Viewer(services, start_tab=page.VM)
        self.assertIn("No job yet", v.draw(130, 34, 0).text())
        v.handle("c")
        wait_job(self.machine)
        screen = v.draw(130, 34, 0).text()
        self.assertIn("Install llama.cpp + model", screen)
        self.assertNotIn(str(self.machine.key()), screen)
        v.handle("k")
        deadline = time.monotonic() + 5
        while v.vm_chat is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIn("'4.'", v.draw(130, 34, 0).text())
        v.handle("d")
        self.assertTrue(self.host.defined)  # one press only asks
        v.handle("d")
        wait_job(self.machine)
        self.assertFalse(self.host.defined)
        for w, h in ViewerTest.SIZES:
            v.draw(w, h, 0)
        self.assertFalse(v.handle("q"))
        self.assertIsNone(self.machine.tunnel)


class NewRunTest(ViewerFolders):
    def test_discover_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root / "cache" / "mbpp_task.json", {"task_id": 2, "task_definition": "x"})
            write(root / "cache" / "swebench_task.json", {"instance_id": "sympy__sympy-1"})
            write(root / "cache" / "mbpp_solution.json", solution())   # not a task
            write(runs.TASKS_DIR / "mbpp_new.json", {"task_id": 7, "task_definition": "y"})
            labels = sorted(t.label for t in runs.discover_tasks(root))
        self.assertEqual(len(labels), 3)
        self.assertTrue(any(lb.startswith("swebench · sympy__sympy-1") for lb in labels))
        self.assertTrue(any(lb.startswith("mbpp · 7") for lb in labels))

    def picker_viewer(self, started: list):
        from models import ModelChoice, TaskChoice
        services = FakeServices([]).make()
        services.tasks = lambda: [TaskChoice("mbpp · 2  (cache/mbpp_task.json)", path="/t.json")]
        services.models = lambda: [ModelChoice("big (no key)", "big", "https://x/v1", False, "no key"),
                                   ModelChoice("qwen3-0.6b (local VM)", "qwen3-0.6b", "http://127.0.0.1:8080/v1",
                                               True, local_vm=True)]

        class Live:
            title, finished, exit_code, updated, started, ended, trace = "mbpp · t", False, None, 0.0, 0.0, None, None
            log: list = []
            state = theme.LIVE

            def poll(self, now):
                return False

            def elapsed(self, now):
                return 0.0

            def stop(self):
                self.finished = True

        def new_run(task, model):
            started.append((task.path, model.model))
            return Live()
        services.new_run = new_run
        return page.Viewer(services)

    def test_picker_task_then_model(self) -> None:
        started: list = []
        v = self.picker_viewer(started)
        v.handle("n")
        self.assertEqual((v.overlay, v.pick_stage), ("picker", "task"))
        self.assertIn("New run · 1/2 task", v.draw(130, 34, 0).text())
        v.handle(k.ENTER)
        self.assertEqual(v.pick_stage, "model")
        self.assertEqual(v.pick, 1)                 # the first usable model is preselected
        v.handle(k.UP)
        v.handle(k.ENTER)                           # a model without a key is refused
        self.assertEqual(v.overlay, "picker")
        v.handle(k.ESC)
        self.assertEqual(v.pick_stage, "task")      # Esc goes back one stage
        v.handle(k.ENTER)
        v.handle(k.ENTER)
        self.assertIsNone(v.overlay)
        deadline = time.monotonic() + 5
        while v.tab != page.TRACE and time.monotonic() < deadline:
            v.tick(time.monotonic())
            time.sleep(0.01)
        self.assertEqual(started, [("/t.json", "qwen3-0.6b")])
        self.assertEqual(v.tab, page.TRACE)
        self.assertIsNotNone(v.live)

    def test_check_all_keys(self) -> None:
        provs = [Provider("a", "u", ["A"], [KeyEntry("A", "1", ".env")]),
                 Provider("b", "u", ["B"], [KeyEntry("B", "2", ".env"), KeyEntry("B_2", "3", ".env")])]
        v = page.Viewer(FakeServices([], provs).make(), start_tab=page.KEYS)
        v.handle("C")
        deadline = time.monotonic() + 5
        while any(e.status != theme.KEY_OK for p in provs for e in p.keys) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(all(e.status == theme.KEY_OK for p in provs for e in p.keys))


class LauncherTest(VmBase):
    def test_vm_model_boots_the_vm_and_passes_the_key(self) -> None:
        import visualize
        self.machine.start_job("create")
        wait_job(self.machine)
        self.machine.start_job("stop")
        wait_job(self.machine)
        env = visualize.Launcher(self.machine)._vm_env()
        self.assertEqual(env, {"LLM_API_KEY": self.machine.key()})
        self.assertTrue(self.host.running)          # booted again for the run
        self.assertIsNotNone(self.machine.tunnel)

    def test_vm_model_without_vm(self) -> None:
        import bridge
        import visualize
        with self.assertRaises(bridge.BridgeError):
            visualize.Launcher(self.machine)._vm_env()


class VmPlanTest(unittest.TestCase):
    def table(self, host: vm_plan.Host) -> dict:
        return {p.model.alias: p for p in vm_plan.plans(host, have_image=True)}

    def test_a_16_gb_pc_runs_everything(self) -> None:
        t = self.table(PC16)
        self.assertTrue(all(p.ok for p in t.values()))
        self.assertEqual(PC16.vm_cpus, 6)                           # a quarter of the cores stays with the PC
        self.assertEqual(t["qwen3-8b"].context, 16384)
        self.assertLessEqual(t["qwen3-8b"].memory_mb * 1024 ** 2, PC16.vm_ram_budget)
        self.assertEqual(vm_plan.recommended(PC16, True).model.alias, "qwen3-1.7b")

    def test_an_8_gb_laptop_greys_out_the_8b(self) -> None:
        t = self.table(vm_plan.Host(4, 8 * GiB, 5 * GiB, 100 * GiB, True))
        self.assertFalse(t["qwen3-8b"].ok)
        self.assertRegex(t["qwen3-8b"].reason, "RAM|too slow")
        self.assertTrue(t["qwen3-0.6b"].ok and t["qwen3-4b"].ok)
        self.assertTrue(t["qwen3-4b"].warning)                     # fits, but slow on 3 vCPUs
        t = self.table(vm_plan.Host(16, 7 * GiB, 5 * GiB, 100 * GiB, True))   # fast CPU, little RAM
        self.assertFalse(t["qwen3-8b"].ok)
        self.assertIn("RAM", t["qwen3-8b"].reason)

    def test_a_4_gb_pc_uses_a_smaller_context(self) -> None:
        t = self.table(vm_plan.Host(2, 5 * GiB, 3 * GiB, 100 * GiB, True))
        self.assertEqual([a for a, p in t.items() if p.ok], ["qwen3-0.6b"])
        self.assertLess(t["qwen3-0.6b"].context, 16384)
        self.assertEqual(t["qwen3-0.6b"].cpus, 1)
        t = self.table(vm_plan.Host(2, 4 * GiB, 3 * GiB, 100 * GiB, True))   # 2 GB for a VM: nothing fits
        self.assertTrue(all(not p.ok and "RAM" in p.reason for p in t.values()))

    def test_no_kvm_or_no_disk(self) -> None:
        t = self.table(vm_plan.Host(8, 32 * GiB, 20 * GiB, 100 * GiB, False, "no /dev/kvm"))
        self.assertTrue(all(not p.ok and "KVM" in p.reason for p in t.values()))
        t = self.table(vm_plan.Host(8, 32 * GiB, 20 * GiB, 5 * GiB, True))
        self.assertFalse(t["qwen3-8b"].ok)
        self.assertIn("disk", t["qwen3-8b"].reason)
        self.assertIsNone(vm_plan.recommended(vm_plan.Host(8, 32 * GiB, 1, 1, False)))

    def test_speed_descriptions(self) -> None:
        t = self.table(PC16)
        self.assertRegex(t["qwen3-0.6b"].speed, r"^~\d+ tok/s · very fast$")
        self.assertIn("slow", t["qwen3-8b"].speed)
        self.assertIn("120 s", t["qwen3-8b"].warning)


class VmModelTest(VmBase):
    def test_create_uses_the_plan_for_this_pc(self) -> None:
        self.machine.choose("qwen3-4b")
        self.machine.start_job("create")
        wait_job(self.machine)
        self.assertEqual(self.machine.job_error, "")
        plan = self.machine.plan_for("qwen3-4b")
        install = next(c for c in self.host.calls if c[0] == "virt-install")
        self.assertEqual(install[install.index("--memory") + 1], str(plan.memory_mb))
        self.assertEqual(install[install.index("--vcpus") + 1], str(plan.cpus))
        script = next(i for c, i in zip(self.host.calls, self.host.stdins) if c[-1] == "sudo bash -s")
        self.assertIn("Qwen3-4B-Q4_K_M.gguf --alias qwen3-4b", script)
        self.assertEqual(self.machine.installed()["alias"], "qwen3-4b")
        self.assertEqual(self.machine.model_alias(), "qwen3-4b")

    def test_an_incompatible_model_is_refused(self) -> None:
        self.pc = vm_plan.Host(4, 8 * GiB, 5 * GiB, 100 * GiB, True)
        with self.assertRaises(ValueError):
            self.machine.choose("qwen3-8b")

    def test_switch_resizes_and_installs_the_new_model(self) -> None:
        self.machine.choose("qwen3-0.6b")
        self.machine.start_job("create")
        wait_job(self.machine)
        small_kib = self.host.kib
        self.machine.choose("qwen3-8b")
        self.assertTrue(self.machine.needs_switch)
        self.machine.start_job("model")
        wait_job(self.machine)
        self.assertEqual(self.machine.job_error, "")
        plan = self.machine.plan_for("qwen3-8b")
        self.assertGreater(self.host.kib, small_kib)
        self.assertEqual(self.host.kib, plan.memory_mb * 1024)
        self.assertEqual(self.host.cpus, plan.cpus)
        self.assertGreaterEqual(self.host.disk_gb, plan.disk_gb)
        self.assertEqual(self.machine.installed()["alias"], "qwen3-8b")
        self.assertFalse(self.machine.needs_switch)
        sub = [c[3] for c in self.host.calls if c[0] == "virsh" and c[3].startswith("set")]
        self.assertEqual(sub[:2], ["setmaxmem", "setmem"])          # growing: the maximum first

    def test_model_picker_on_the_page(self) -> None:
        self.pc = vm_plan.Host(4, 8 * GiB, 5 * GiB, 100 * GiB, True)
        services = FakeServices([]).make()
        services.vm = self.machine
        v = page.Viewer(services, start_tab=page.VM)
        v.handle("m")
        self.assertEqual(v.overlay, "vm_model")
        screen = v.draw(150, 34, 0).text()
        self.assertIn("tok/s", screen)
        self.assertIn("this PC can give", screen)                  # the 8B greyed out, with the reason
        self.assertIn("(recommended)", screen)
        v.pick = 3
        v.handle(k.ENTER)                                          # refused: stays open
        self.assertEqual(v.overlay, "vm_model")
        v.pick = 2
        v.handle(k.ENTER)
        self.assertIsNone(v.overlay)
        self.assertEqual(self.machine.wanted(), "qwen3-4b")
        self.assertIn("c creates", v.status[0])
        self.assertIn("Qwen3 4B", v.draw(150, 34, 0).text())


class VmResizeTest(VmBase):
    def test_a_vm_too_small_for_its_model_is_resized(self) -> None:
        self.machine.choose("qwen3-1.7b")
        self.machine.start_job("create")
        wait_job(self.machine)
        self.assertFalse(self.machine.needs_switch)
        self.machine._save_state(installed={**self.machine.installed(), "memory_mb": 4352})  # an older plan
        self.assertTrue(self.machine.needs_switch)
        self.machine.start_job("model")
        wait_job(self.machine)
        self.assertEqual(self.host.kib, self.machine.plan_for("qwen3-1.7b").memory_mb * 1024)
        self.assertFalse(self.machine.needs_switch)


class BridgeTest(unittest.TestCase):
    def test_agent_command_and_benchmark(self) -> None:
        import bridge
        with tempfile.TemporaryDirectory() as tmp:
            mbpp = write(Path(tmp) / "t.json", {"task_id": 2, "task_definition": "..."})
            swe = write(Path(tmp) / "s.json", {"instance_id": "x"})
            self.assertEqual(bridge.benchmark_of(str(mbpp)), "mbpp")
            self.assertEqual(bridge.benchmark_of(str(swe)), "swebench")
            with self.assertRaises(bridge.BridgeError):
                bridge.benchmark_of(str(write(Path(tmp) / "o.json", {})))
            cmd = bridge.agent_command("mbpp", str(mbpp), "out.json", "m", None)
        self.assertEqual(cmd[1:3], ["-m", "agent_mbpp"])
        self.assertEqual(cmd[-2:], ["--model-name", "m"])


if __name__ == "__main__":
    unittest.main()
