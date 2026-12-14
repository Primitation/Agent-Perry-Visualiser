"""Agent Perry viewer: watch the agent think, code and observe, step by
step (saved runs or live), see how the project is built, and get it a
model (free-tier API keys, or a local VM), in the terminal.

Usage, from the Agent Perry root: ``make visual``. Everything is done
inside the viewer (n on Runs starts a new run). The options below are
shortcuts for scripts::

    make visual ARGS="--run TASK [--model-name M --provider-url URL]"
    make visual ARGS="--summary"          # print the runs, no terminal needed
    make visual ARGS="--check-keys"       # check every API key, no terminal needed
    make visual ARGS="--vm create|start|stop|tunnel|status|repair|destroy"
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional

import bridge
import keys
import runs
import theme
import vm
from models import ModelChoice, Provider, TaskChoice, Trace
from molecules import fmt_int, fmt_seconds
from page import KEYS, PROJECT, RUNS, TRACE, VM, Services, Viewer, run_viewer

PAGES = {"runs": RUNS, "trace": TRACE, "project": PROJECT, "keys": KEYS, "vm": VM}
VM_DIR = runs.HERE / "llm-vm"


def parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="visualize.py", description="Agent Perry viewer (terminal). "
                                "Everything is available inside it; these options are shortcuts.")
    p.add_argument("--solution", action="append", default=[], metavar="FILE",
                   help="also show this solution.json (repeatable)")
    p.add_argument("--run", metavar="TASK_FILE", help="run the agent live on this task (MBPP or SWE-bench)")
    p.add_argument("--model-name", help="model for --run (default: the project's)")
    p.add_argument("--provider-url", help="provider for --run (default: the project's)")
    p.add_argument("--page", choices=sorted(PAGES), default=None, help="page to open first")
    p.add_argument("--summary", action="store_true", help="print the runs and exit")
    p.add_argument("--check-keys", action="store_true", help="check every API key and exit")
    p.add_argument("--vm-model", metavar="ALIAS", help="with --vm create/model: the local model (see --vm status)")
    p.add_argument("--vm", choices=("create", "start", "stop", "tunnel", "status", "destroy", "repair", "model"),
                   help="manage the local LLM VM without the viewer (tunnel: stays open until Ctrl+C)")
    return p.parse_args(argv)


# --------------------------------------------------------------- services
def providers() -> List[Provider]:
    return keys.collect(bridge.provider_envs(), keys.EnvFile(bridge.env_path()))


class Launcher:
    """Starts live runs: picks the task and the model, and readies the VM
    (boot, tunnel) when its model is chosen. Blocking: call it from a thread."""

    def __init__(self, machine: vm.LlmVm) -> None:
        self.vm = machine

    def tasks(self) -> List[TaskChoice]:
        found = runs.discover_tasks(bridge.ROOT)
        if bridge.moulinette_dir() is not None:
            found += [TaskChoice("New random MBPP task (moulinette)", dump="mbpp"),
                      TaskChoice("New random SWE-bench task (moulinette)", dump="swebench")]
        return found

    def models(self) -> List[ModelChoice]:
        out = [ModelChoice(label, model, url, ready, "" if ready else "no key: add one on 4 Keys")
               for label, model, url, ready in bridge.model_options()]
        made = self.vm.key() is not None
        alias = self.vm.model_alias()
        out.append(ModelChoice(f"{alias} (local VM)", alias, vm.base_url(), made,
                               "starts the VM and its tunnel if needed" if made else "create it first on 5 VM",
                               local_vm=True))
        return out

    def new_run(self, task: TaskChoice, model: ModelChoice) -> runs.LiveRun:
        path = task.path
        if task.dump:
            path = str(bridge.dump_task(task.dump, runs.TASKS_DIR / f"{task.dump}_{time.strftime('%Y%m%d-%H%M%S')}.json"))
        return self.start(path, model.model, model.url)

    def rerun(self, trace: Trace) -> runs.LiveRun:
        task = runs.task_file_for(trace)
        if task is None:
            raise bridge.BridgeError("no task file next to this run: n starts a new run")
        url = next((s.api_url for s in trace.steps if s.api_url), None)
        return self.start(str(task), trace.model or None, url)

    def start(self, task_file: str, model: Optional[str], url: Optional[str]) -> runs.LiveRun:
        bench = bridge.benchmark_of(task_file)
        env = self._vm_env() if url and url.rstrip("/") == vm.base_url() else {}
        runs.RUNS_DIR.mkdir(parents=True, exist_ok=True)
        out = runs.RUNS_DIR / f"{bench}_{Path(task_file).stem}_{time.strftime('%Y%m%d-%H%M%S')}.json"
        cmd = bridge.agent_command(bench, task_file, str(out), model, url)
        live = runs.LiveRun(cmd, str(bridge.ROOT), out, f"{bench} · {Path(task_file).stem}", env=env)
        live.start()
        return live

    def _vm_env(self) -> Dict[str, str]:
        """Boot the VM and open the tunnel if needed; the key for the agent."""
        key = self.vm.key()
        if key is None:
            raise bridge.BridgeError("the local VM does not exist yet: create it on 5 VM (c)")
        st = self.vm.probe()
        if not st.model:
            job = "start" if not st.running else "tunnel"
            self.vm.start_job(job)
            while self.vm.busy:
                time.sleep(0.2)
            if self.vm.job_error:
                raise bridge.BridgeError(f"VM: {self.vm.job_error}")
        return {vm.RUN_KEY_ENV: key}


def services(extra: List[str], machine: Optional[vm.LlmVm] = None) -> Services:
    env = keys.EnvFile(bridge.env_path())
    machine = machine or vm.LlmVm(VM_DIR)
    launcher = Launcher(machine)
    return Services(
        discover=lambda: runs.discover(bridge.ROOT, extra),
        limits=bridge.limits,
        load_project=lambda info: bridge.load_project(info),
        providers=providers,
        check_key=keys.check,
        add_key=env.add,
        create_openrouter_key=keys.openrouter_create_key,
        management_key=lambda: bridge_env(keys.OPENROUTER_MANAGEMENT_ENV),
        open_url=_open_url,
        start_live=launcher.rerun,
        key_page=lambda name: keys.help_for(name).page,
        vm=machine,
        vm_chat=lambda key, prompt: vm.chat(key, prompt, machine.model_alias()),
        tasks=launcher.tasks,
        models=launcher.models,
        new_run=launcher.new_run,
    )


def machine() -> vm.LlmVm:
    return vm.LlmVm(VM_DIR)


def vm_command(action: str, model: Optional[str] = None) -> int:
    """``--vm ACTION``: the VM page's jobs, printed as they go."""
    m = machine()
    if model:
        try:
            m.choose(model)
        except ValueError as exc:
            print(f"Error: {model}: {exc}", file=sys.stderr)
            return 1
    if action == "status":
        for p in m.plans():
            mark = theme.ICON_OK if p.ok else theme.ICON_ERR
            print(f"{mark} {p.model.alias:11s} {p.speed:22s} {p.reason or p.warning or p.model.about}")
    missing = m.missing_tools()
    if missing and action != "status":
        print(f"Error: missing tools: {', '.join(missing)}", file=sys.stderr)
        return 1
    if action != "status":
        m.start_job(action)
        shown = 0
        try:
            while m.busy:
                lines = list(m.log)
                for line in lines[shown:]:
                    print(line, flush=True)
                shown = len(lines)
                time.sleep(0.5)
        except KeyboardInterrupt:
            print("interrupted: the job goes on until this process exits", file=sys.stderr)
            m.close_tunnel()
            return 130
        for line in list(m.log)[shown:]:
            print(line)
        if m.job_error:
            return 1
    st = m.probe()
    for label, ok in (("VM defined", st.defined), ("running", st.running), ("SSH", st.ssh),
                      ("tunnel", st.tunnel), ("server answers with the key", st.model)):
        print(f"{theme.ICON_OK if ok else '○'} {label}")
    if action != "tunnel":
        m.close_tunnel()  # only --vm tunnel keeps it open (until Ctrl+C)
        if st.model:
            print("The tunnel closes with this command: use --vm tunnel, or the VM page (t), to keep it open.")
    if action == "tunnel" and st.tunnel:
        print(f"Tunnel open: {vm.base_url()} (model {m.model_alias()}); Ctrl+C closes it.")
        try:
            while m.tunnel is not None and m.tunnel.poll() is None:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        m.close_tunnel()
    return 0


def bridge_env(name: str) -> Optional[str]:
    return os.environ.get(name) or keys.EnvFile(bridge.env_path()).values().get(name) or None


def _open_url(url: str) -> bool:
    try:
        return webbrowser.open(url, new=2)
    except webbrowser.Error:
        return False


# --------------------------------------------------------------- headless
def print_summary(traces: List[Trace]) -> int:
    if not traces:
        print("No solution file found (cache/, results/runs/, evaluations/).")
        return 0
    limits = bridge.limits()
    for t in traces:
        lim = limits.get(t.benchmark)
        budget = f"/{fmt_int(lim.input_tokens)}" if lim else ""
        print(f"{theme.STATE_GLYPHS[t.state]} {t.benchmark:8s} {t.task_id:28s} {t.model or '-':34s} "
              f"{t.iterations:2d} steps  {fmt_int(t.total_input_tokens)}{budget} in  "
              f"{fmt_int(t.total_output_tokens)} out  {fmt_seconds(t.total_time_seconds)}")
    return 0


def check_all_keys() -> int:
    bad = 0
    for p in providers():
        if not p.keys:
            print(f"○ {p.name:11s} no key  ({keys.help_for(p.name).page})")
            continue
        for e in p.keys:
            keys.check(p, e)
            bad += e.status == theme.KEY_BAD
            print(f"{theme.KEY_GLYPHS[e.status]} {p.name:11s} {e.env_name:22s} {keys.mask(e.value)}  {e.detail}")
    return 1 if bad else 0


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    try:
        bridge.load_env()
        if args.summary:
            return print_summary(runs.discover(bridge.ROOT, args.solution))
        if args.check_keys:
            return check_all_keys()
        if args.vm:
            return vm_command(args.vm, args.vm_model)
        machine_ = machine()
        live = Launcher(machine_).start(args.run, args.model_name, args.provider_url) if args.run else None
    except bridge.BridgeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    start = PAGES[args.page] if args.page else (TRACE if live else RUNS)
    viewer = Viewer(services(args.solution, machine_), live=live, start_tab=start)
    return run_viewer(viewer)


if __name__ == "__main__":
    sys.exit(main())
