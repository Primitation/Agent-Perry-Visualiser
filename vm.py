"""The local LLM VM: a small Debian VM (no graphics) that runs Qwen3-0.6B
behind llama.cpp's OpenAI-compatible server, reached through an SSH tunnel.

This is one way to get a model for the agent; an online provider's key
(Keys page) is the other. The project knows nothing about it: everything
lives in the viewer's own ``llm-vm/`` folder (its key included) and in
libvirt's *user session* (``qemu:///session``): no root, and virt-manager
shows the VM once that connection is added. Runs started from the viewer
on the VM's model get the key as ``LLM_API_KEY`` in their environment.

Nothing is reachable from the network: SSH is forwarded on 127.0.0.1 only,
the LLM listens on the VM's own 127.0.0.1, and the tunnel binds 127.0.0.1.
The server requires an API key generated here (``llm-vm/api-key``, 0600).

Commands go through a ``Runner`` so tests run without libvirt or SSH.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional, Sequence, Tuple

import consts
import vm_plan

# --------------------------------------------------------------- what is installed
CONNECT = "qemu:///session"
NAME = "agent-perry-llm"
RUN_KEY_ENV = "LLM_API_KEY"   # how the agent receives the key for a custom URL

IMAGE_URL = "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2"
IMAGE_SUMS_URL = "https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS"
IMAGE_NAME = "debian-13-genericcloud-amd64.qcow2"

LLAMA_URL = ("https://github.com/ggml-org/llama.cpp/releases/download/b13263/"
             "llama-b13263-bin-ubuntu-x64.tar.gz")
LLAMA_SHA256 = "b4cf70ee8598335b5b22c8a6b31f83470a2504095180a5bd9793ed9aa655443d"

# Step states (drawn by vm_views with the theme's glyphs).
TODO, RUNNING, DONE, FAILED, SKIPPED = "todo", "running", "done", "failed", "skipped"


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def base(self) -> Path:
        return self.root / "base" / IMAGE_NAME

    @property
    def disk(self) -> Path:
        return self.root / "disk.qcow2"

    @property
    def seed(self) -> Path:
        return self.root / "seed.iso"

    @property
    def cloud_init(self) -> Path:
        return self.root / "cloud-init"

    @property
    def key(self) -> Path:
        return self.root / "ssh" / "id_ed25519"

    @property
    def known_hosts(self) -> Path:
        return self.root / "ssh" / "known_hosts"

    @property
    def api_key(self) -> Path:
        return self.root / "api-key"

    @property
    def state(self) -> Path:
        return self.root / "vm.json"

    @property
    def log(self) -> Path:
        return self.root / "vm.log"


# --------------------------------------------------------------- commands
Runner = Callable[[Sequence[str], Optional[str], float], Tuple[int, str]]


def system_env() -> Dict[str, str]:
    """The environment without the viewer's virtualenv. ``uv run`` puts the project's
    ``.venv/bin`` first on PATH, so system tools written in Python (virt-install's
    ``#!/usr/bin/env python3``) would run on it and miss their modules (``gi``)."""
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")}
    venvs = {str(Path(p, "bin")) for p in (sys.prefix, os.environ.get("VIRTUAL_ENV", "")) if p}
    if sys.prefix != sys.base_prefix or os.environ.get("VIRTUAL_ENV"):
        env["PATH"] = os.pathsep.join(d for d in env.get("PATH", "").split(os.pathsep)
                                      if d and os.path.normpath(d) not in venvs)
    return env


def run_command(cmd: Sequence[str], stdin: Optional[str] = None, timeout: float = 60.0) -> Tuple[int, str]:
    """Run ``cmd`` (C locale, so libvirt answers in English); return (code, output)."""
    env = {**system_env(), "LC_ALL": "C", "LANG": "C"}
    try:
        proc = subprocess.run(list(cmd), input=stdin, capture_output=True, text=True, timeout=timeout,
                              env=env, errors="replace")
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not installed"
    except subprocess.TimeoutExpired:
        return 124, f"{cmd[0]}: timed out after {timeout:.0f} s"
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def virsh(*args: str) -> List[str]:
    return ["virsh", "-c", CONNECT, *args]


def ssh_base(paths: Paths) -> List[str]:
    return ["ssh", "-i", str(paths.key), "-p", str(consts.VM_SSH_PORT),
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={paths.known_hosts}",
            "-o", "LogLevel=ERROR"]


def ssh(paths: Paths, remote: str) -> List[str]:
    return ssh_base(paths) + ["debian@127.0.0.1", remote]


def tunnel_command(paths: Paths) -> List[str]:
    forward = f"127.0.0.1:{consts.VM_LOCAL_PORT}:127.0.0.1:{consts.VM_LLM_PORT}"
    return ssh_base(paths) + ["-N", "-L", forward, "-o", "ExitOnForwardFailure=yes",
                              "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                              "debian@127.0.0.1"]


def virt_install(paths: Paths, plan: vm_plan.Plan) -> List[str]:
    """Define and boot the VM: no graphics, serial console, SSH on 127.0.0.1 only."""
    return [
        "virt-install", "--connect", CONNECT, "--name", NAME,
        "--memory", str(plan.memory_mb), "--vcpus", str(plan.cpus), "--cpu", "host-passthrough",
        "--osinfo", "debian13", "--import",
        "--disk", f"path={paths.disk},format=qcow2,bus=virtio",
        "--disk", f"path={paths.seed},device=cdrom",
        "--network", ("passt,model=virtio,portForward0.proto=tcp,portForward0.address=127.0.0.1,"
                      f"portForward0.range0.start={consts.VM_SSH_PORT},portForward0.range0.to=22"),
        "--graphics", "none", "--console", "pty,target_type=serial", "--noautoconsole",
    ]


def base_url() -> str:
    return f"http://127.0.0.1:{consts.VM_LOCAL_PORT}/v1"


# --------------------------------------------------------------- files
def user_data(public_key: str) -> str:
    """cloud-init: one user, key login only, updates; nothing else."""
    return "\n".join([
        "#cloud-config",
        "hostname: llm-vm",
        "users:",
        "  - name: debian",
        "    sudo: \"ALL=(ALL) NOPASSWD:ALL\"",
        "    shell: /bin/bash",
        "    lock_passwd: true",
        "    ssh_authorized_keys:",
        f"      - {public_key.strip()}",
        "ssh_pwauth: false",
        "disable_root: true",
        "package_update: true",
        "packages: [qemu-guest-agent, unattended-upgrades, curl, ca-certificates, libgomp1]",
        "runcmd:",
        "  - [systemctl, enable, --now, qemu-guest-agent]",
        "",
    ])


def meta_data() -> str:
    return f"instance-id: {NAME}-{int(time.time())}\nlocal-hostname: llm-vm\n"


def provision_script(plan: vm_plan.Plan) -> str:
    """Run as root in the VM (idempotent): llama.cpp, the model, a hardened service.

    Downloads are checked against pinned SHA-256 sums. The API key was put
    in /root/llm-vm.key beforehand; it moves to /etc/llama/env (0640).
    Only the planned model is kept: other GGUF files are deleted.
    """
    model = plan.model
    return f"""set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
cloud-init status --wait >/dev/null 2>&1 || true
echo "== packages"
apt-get install -y -q curl ca-certificates libgomp1 >/dev/null
id llama >/dev/null 2>&1 || useradd --system --home-dir /var/lib/llama --shell /usr/sbin/nologin llama
install -d -o llama -g llama /var/lib/llama
install -d /opt/llama
if [ ! -x /opt/llama/bin/llama-server ]; then
  echo "== llama.cpp"
  curl -fsSL -o /tmp/llama.tgz {LLAMA_URL}
  echo "{LLAMA_SHA256}  /tmp/llama.tgz" | sha256sum -c --quiet
  rm -rf /tmp/llama-x && mkdir /tmp/llama-x && tar xzf /tmp/llama.tgz -C /tmp/llama-x
  dir=$(dirname "$(find /tmp/llama-x -name llama-server -type f | head -1)")
  install -d /opt/llama/bin && cp -a "$dir"/. /opt/llama/bin/
  rm -rf /tmp/llama-x /tmp/llama.tgz
fi
find /var/lib/llama -maxdepth 1 \\( -name '*.gguf' -o -name '*.part' \\) ! -name '{model.file}' -delete
if [ ! -f /var/lib/llama/{model.file} ]; then
  echo "== model ({model.label}, {model.size / 1e9:.1f} GB)"
  curl -fL --progress-bar -o /var/lib/llama/model.part {model.url} 2>&1 | tr '\\r' '\\n' | tail -1
  echo "{model.sha256}  /var/lib/llama/model.part" | sha256sum -c --quiet
  mv /var/lib/llama/model.part /var/lib/llama/{model.file} && chown llama:llama /var/lib/llama/{model.file}
fi
if [ -f /root/llm-vm.key ]; then
  install -d -m 750 -g llama /etc/llama
  printf 'LLAMA_API_KEY=%s\\n' "$(cat /root/llm-vm.key)" > /etc/llama/env
  chgrp llama /etc/llama/env && chmod 640 /etc/llama/env && rm -f /root/llm-vm.key
fi
echo "== service"
cat > /etc/systemd/system/llama.service <<'UNIT'
[Unit]
Description=llama.cpp server (Qwen3-0.6B) for Agent Perry
After=network-online.target

[Service]
User=llama
Group=llama
EnvironmentFile=/etc/llama/env
Environment=LD_LIBRARY_PATH=/opt/llama/bin
ExecStart=/opt/llama/bin/llama-server -m /var/lib/llama/{model.file} --alias {model.alias} \\
  --host 127.0.0.1 --port {consts.VM_LLM_PORT} -c {plan.context} -t {plan.cpus} \\
  --jinja --reasoning off
Restart=on-failure
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=/var/lib/llama

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable llama.service >/dev/null 2>&1
systemctl restart llama.service
for i in $(seq 1 120); do
  if curl -sf http://127.0.0.1:{consts.VM_LLM_PORT}/health >/dev/null; then echo "== server ready"; exit 0; fi
  sleep 1
done
journalctl -u llama.service -n 20 --no-pager
exit 1
"""


# --------------------------------------------------------------- state
@dataclass
class Step:
    name: str
    state: str = TODO
    detail: str = ""


@dataclass
class Status:
    """What a probe found (all False when libvirt is not reachable)."""

    defined: bool = False
    running: bool = False
    ssh: bool = False
    tunnel: bool = False
    tunnel_external: bool = False   # open, but by another process (--vm tunnel, another viewer)
    model: bool = False
    detail: str = ""
    checked: float = 0.0


CREATE_STEPS = ["Download Debian image", "Check image (SHA-512)", "SSH key", "API key", "cloud-init seed",
                "Disk", "Define and boot", "Wait for SSH", "Install llama.cpp + model", "Open tunnel",
                "Test the key"]
START_STEPS = ["Boot", "Wait for SSH", "Open tunnel", "Test the key"]
MODEL_STEPS = ["Close tunnel", "Shut down", "Resize VM", "Boot", "Wait for SSH", "Install llama.cpp + model",
               "Open tunnel", "Test the key"]


class LlmVm:
    """The VM, its tunnel and the job running on it (one at a time)."""

    def __init__(self, root: Path, runner: Runner = run_command,
                 http: Optional[Callable[[str, str], Tuple[int, str]]] = None,
                 download: Optional[Callable[[str, Path, Callable[[str], None]], None]] = None,
                 spawn: Callable[[List[str]], subprocess.Popen] = None,  # type: ignore[assignment]
                 host: Optional[Callable[[], vm_plan.Host]] = None):
        self.paths = Paths(root)
        self._detect = host or (lambda: vm_plan.detect_host(root))
        self.host = self._detect()
        self.job_plan: Optional[vm_plan.Plan] = None
        self.run = runner
        self.http = http or _http_get
        self.download = download or _download
        self.spawn = spawn or (lambda cmd: subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                                            text=True, start_new_session=True))
        self.status = Status()
        self.steps: List[Step] = []
        self.job = ""                 # "", "create", "start", "stop", "destroy", "repair"
        self.job_error = ""
        self.log: Deque[str] = deque(maxlen=consts.LOG_LINES)
        self.tunnel: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        try:  # history of earlier jobs
            for line in self.paths.log.read_text(encoding="utf-8").splitlines()[-consts.LOG_LINES:]:
                self.log.append(line[9:] if line[:2].isdigit() else line)
        except OSError:
            pass

    # ------------------------------------------------------------ model and size
    def _state(self) -> Dict:
        try:
            data = json.loads(self.paths.state.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self, **changes) -> None:
        data = {**self._state(), **changes}
        self.paths.root.mkdir(parents=True, exist_ok=True)
        self.paths.state.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def plans(self) -> List[vm_plan.Plan]:
        """Every model on this PC (refreshes the host: RAM and disk change)."""
        self.host = self._detect()
        return vm_plan.plans(self.host, self.paths.base.exists())

    def plan_for(self, alias: str) -> vm_plan.Plan:
        model = vm_plan.model_by_alias(alias) or vm_plan.MODELS[0]
        return vm_plan.plan(model, self.host, self.paths.base.exists())

    def installed(self) -> Optional[Dict]:
        """What runs in the VM now: alias, memory_mb, cpus, context (None before the first install)."""
        found = self._state().get("installed")
        return found if isinstance(found, dict) and found.get("alias") else None

    def wanted(self) -> str:
        """The model chosen on the page, else the installed one, else the recommended one."""
        alias = self._state().get("wanted")
        if alias and vm_plan.model_by_alias(alias):
            return alias
        if self.installed():
            return self.installed()["alias"]  # type: ignore[index]
        rec = vm_plan.recommended(self.host, self.paths.base.exists())
        return rec.model.alias if rec else vm_plan.DEFAULT_ALIAS

    def model_alias(self) -> str:
        """The model name runs should ask for."""
        inst = self.installed()
        return inst["alias"] if inst else self.wanted()

    def choose(self, alias: str) -> vm_plan.Plan:
        """Pick the model for the next create or switch; ValueError if it cannot run here."""
        self.host = self._detect()
        plan = self.plan_for(alias)
        if not plan.ok:
            raise ValueError(plan.reason)
        self._save_state(wanted=alias)
        return plan

    @property
    def needs_switch(self) -> bool:
        """Another model is chosen, or the VM is smaller than this model needs now."""
        inst = self.installed()
        if inst is None:
            return False
        if inst["alias"] != self.wanted():
            return True
        plan = self.plan_for(inst["alias"])
        return plan.ok and int(inst.get("memory_mb", 0)) < plan.memory_mb

    # ------------------------------------------------------------ queries
    @property
    def busy(self) -> bool:
        return bool(self.job) and not self.job_error and any(s.state in (TODO, RUNNING) for s in self.steps)

    def key(self) -> Optional[str]:
        try:
            return self.paths.api_key.read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def port_open(self) -> bool:
        """Something listens on the tunnel's local end."""
        try:
            with socket.create_connection(("127.0.0.1", consts.VM_LOCAL_PORT), timeout=1):
                return True
        except OSError:
            return False

    def missing_tools(self) -> List[str]:
        return [t for t in ("virsh", "virt-install", "qemu-img", "genisoimage", "ssh", "ssh-keygen")
                if shutil.which(t) is None]

    def probe(self) -> Status:
        """Ask libvirt, SSH and the server how things are (blocking, a few seconds)."""
        st = Status(checked=time.monotonic())
        code, out = self.run(virsh("domstate", NAME), None, 10)
        st.defined = code == 0
        st.running = code == 0 and out.strip().startswith("running")
        if code != 0 and "failed to get domain" not in out.lower() and "not found" not in out.lower():
            st.detail = out.splitlines()[-1] if out else "libvirt is not reachable"
        if st.running and self.paths.key.exists():
            st.ssh = self.run(ssh(self.paths, "true"), None, 15)[0] == 0
        own = self.tunnel is not None and self.tunnel.poll() is None
        st.tunnel_external = not own and self.port_open()
        st.tunnel = own or st.tunnel_external
        if st.tunnel and self.key():
            st.model = self.http(base_url() + "/models", self.key() or "")[0] == 200
        self.status = st
        return st

    # ------------------------------------------------------------ jobs
    def start_job(self, job: str) -> bool:
        """Run ``job`` in the background; False if one is already running."""
        with self._lock:
            if self.busy:
                return False
            if job in ("create", "model"):
                self.job_plan = self.plan_for(self.wanted())
            elif job == "repair":
                inst = self.installed()
                self.job_plan = self._installed_plan(inst) if inst else self.plan_for(self.wanted())
            plan = {"create": CREATE_STEPS, "start": START_STEPS, "model": MODEL_STEPS, "repair": ["Wait for SSH",
                    "Install llama.cpp + model", "Open tunnel", "Test the key"],
                    "stop": ["Close tunnel", "Shut down"], "destroy": ["Close tunnel", "Remove VM", "Remove files"],
                    "tunnel": ["Open tunnel", "Test the key"]}[job]
            self.job, self.job_error = job, ""
            self.steps = [Step(n) for n in plan]
        threading.Thread(target=self._run_job, daemon=True).start()
        return True

    def _installed_plan(self, inst: Dict) -> vm_plan.Plan:
        """The plan as installed (the VM keeps its size until a switch)."""
        base = self.plan_for(inst["alias"])
        return vm_plan.Plan(base.model, True, "", int(inst.get("context", base.context)),
                            int(inst.get("memory_mb", base.memory_mb)), int(inst.get("cpus", base.cpus)),
                            base.disk_gb, base.tokens_per_s)

    def _run_job(self) -> None:
        actions = {
            "Download Debian image": self._download_image, "Check image (SHA-512)": self._check_image,
            "SSH key": self._ssh_key, "API key": self._api_key, "cloud-init seed": self._seed,
            "Disk": self._disk, "Define and boot": self._define, "Boot": self._boot,
            "Wait for SSH": self._wait_ssh, "Install llama.cpp + model": self._provision,
            "Open tunnel": self._open_tunnel, "Test the key": self._test_key,
            "Close tunnel": lambda s: self.close_tunnel(), "Shut down": self._shutdown,
            "Remove VM": self._undefine, "Remove files": self._remove_files, "Resize VM": self._resize,
        }
        if self.job in ("create", "model") and self.job_plan is not None and not self.job_plan.ok:
            self.job_error = f"{self.job_plan.model.label} cannot run on this PC: {self.job_plan.reason}"
            for step in self.steps:
                step.state = SKIPPED
            self._log(f"✗ {self.job_error}")
            return
        self._log(f"── {self.job}")
        for step in self.steps:
            step.state = RUNNING
            try:
                result = actions[step.name](step)
            except Exception as exc:  # noqa: BLE001 - shown on the page, the job stops
                step.state, step.detail = FAILED, str(exc)
                self.job_error = f"{step.name}: {exc}"
                self._log(f"✗ {self.job_error}")
                break
            step.state = SKIPPED if result == SKIPPED else DONE
            self._log(f"✓ {step.name}{' (already done)' if result == SKIPPED else ''}")
        try:
            self.probe()
        except Exception:  # noqa: BLE001
            pass

    def _log(self, line: str) -> None:
        self.log.append(line)
        try:
            self.paths.root.mkdir(parents=True, exist_ok=True)
            with self.paths.log.open("a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + line + "\n")
        except OSError:
            pass

    def _must(self, cmd: List[str], stdin: Optional[str] = None, timeout: float = 120.0) -> str:
        code, out = self.run(cmd, stdin, timeout)
        if code != 0:
            raise RuntimeError(out.splitlines()[-1] if out else f"{cmd[0]} exited with {code}")
        return out

    # steps -------------------------------------------------------------
    def _download_image(self, step: Step) -> Optional[str]:
        if self.paths.base.exists():
            return SKIPPED
        self.paths.base.parent.mkdir(parents=True, exist_ok=True)
        part = self.paths.base.with_suffix(".part")

        def progress(text: str) -> None:
            step.detail = text
        self.download(IMAGE_URL, part, progress)
        part.rename(self.paths.base)
        return None

    def _check_image(self, step: Step) -> Optional[str]:
        sums = self.paths.base.parent / "SHA512SUMS"
        if not sums.exists():
            self.download(IMAGE_SUMS_URL, sums, lambda _t: None)
        wanted = next((ln.split()[0] for ln in sums.read_text().splitlines() if ln.endswith(" " + IMAGE_NAME)),
                      None)
        if wanted is None:
            raise RuntimeError("the image is not listed in SHA512SUMS")
        digest = hashlib.sha512()
        with self.paths.base.open("rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest() != wanted:
            self.paths.base.unlink()
            sums.unlink()
            raise RuntimeError("checksum mismatch: image deleted, create again to download it again")
        return None

    def _ssh_key(self, step: Step) -> Optional[str]:
        if self.paths.key.exists():
            return SKIPPED
        self.paths.key.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._must(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "agent-perry-llm-vm",
                    "-f", str(self.paths.key)])
        return None

    def _api_key(self, step: Step) -> Optional[str]:
        if self.key():
            return SKIPPED
        self.paths.root.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.paths.api_key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("sk-local-" + secrets.token_urlsafe(32) + "\n")
        step.detail = "saved in llm-vm/api-key"
        return None

    def _seed(self, step: Step) -> Optional[str]:
        ci = self.paths.cloud_init
        ci.mkdir(parents=True, exist_ok=True)
        (ci / "user-data").write_text(user_data(self.paths.key.with_suffix(".pub").read_text()))
        (ci / "meta-data").write_text(meta_data())
        self._must(["genisoimage", "-quiet", "-output", str(self.paths.seed), "-volid", "cidata", "-joliet",
                    "-rock", str(ci / "user-data"), str(ci / "meta-data")])
        return None

    def _disk(self, step: Step) -> Optional[str]:
        if self.paths.disk.exists():
            return SKIPPED
        self._must(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(self.paths.base.resolve()),
                    str(self.paths.disk), f"{self._plan().disk_gb}G"])
        return None

    def _define(self, step: Step) -> Optional[str]:
        if self.run(virsh("domstate", NAME), None, 10)[0] == 0:
            return self._boot(step)
        self._must(virt_install(self.paths, self._plan()), timeout=180)
        return None

    def _boot(self, step: Step) -> Optional[str]:
        code, out = self.run(virsh("domstate", NAME), None, 10)
        if code != 0:
            raise RuntimeError("the VM does not exist: create it first")
        if out.strip().startswith("running"):
            return SKIPPED
        self._must(virsh("start", NAME))
        return None

    def _wait_ssh(self, step: Step) -> Optional[str]:
        deadline = time.monotonic() + consts.VM_BOOT_TIMEOUT
        while time.monotonic() < deadline:
            if self.run(ssh(self.paths, "true"), None, 15)[0] == 0:
                return None
            step.detail = f"booting… {consts.VM_BOOT_TIMEOUT - (deadline - time.monotonic()):.0f} s"
            time.sleep(consts.VM_POLL_SECONDS)
        raise RuntimeError(f"no SSH after {consts.VM_BOOT_TIMEOUT:.0f} s (console: virsh -c {CONNECT} console {NAME})")

    def _provision(self, step: Step) -> Optional[str]:
        key = self.key()
        if not key:
            raise RuntimeError("llm-vm/api-key is missing: create the VM again")
        self._must(ssh(self.paths, "sudo install -m 600 /dev/stdin /root/llm-vm.key"), key + "\n", 30)
        plan = self._plan()
        step.detail = f"{plan.model.label} · {plan.context:,} tokens context"
        out = self._must(ssh(self.paths, "sudo bash -s"), provision_script(plan), consts.VM_PROVISION_TIMEOUT)
        for line in out.splitlines()[-6:]:
            self._log("  " + line)
        self._save_state(installed={"alias": plan.model.alias, "memory_mb": plan.memory_mb, "cpus": plan.cpus,
                                    "context": plan.context}, wanted=plan.model.alias)
        return None

    def _plan(self) -> vm_plan.Plan:
        return self.job_plan or self.plan_for(self.wanted())

    def _resize(self, step: Step) -> Optional[str]:
        """Memory, vCPUs and disk to the plan (the VM is off; cloud-init grows the partition)."""
        plan = self._plan()
        out = self._must(virsh("dominfo", NAME))
        info = {k.strip(): v.strip() for k, _, v in (ln.partition(":") for ln in out.splitlines())}
        old_kib = int((info.get("Max memory") or "0 KiB").split()[0])
        old_cpus = int(info.get("CPU(s)") or 0)
        new_kib = plan.memory_mb * 1024
        mem = [virsh("setmaxmem", NAME, f"{new_kib}K", "--config"), virsh("setmem", NAME, f"{new_kib}K", "--config")]
        cpus = [virsh("setvcpus", NAME, str(plan.cpus), "--config", "--maximum"),
                virsh("setvcpus", NAME, str(plan.cpus), "--config")]
        for cmd in (mem if new_kib >= old_kib else mem[::-1]) + (cpus if plan.cpus >= old_cpus else cpus[::-1]):
            self._must(cmd)
        code, out = self.run(["qemu-img", "info", "--output", "json", str(self.paths.disk)], None, 30)
        size = json.loads(out).get("virtual-size", 0) if code == 0 else 0
        if size and size < plan.disk_gb * 1024 ** 3:
            self._must(["qemu-img", "resize", "-q", str(self.paths.disk), f"{plan.disk_gb}G"])
        step.detail = f"{plan.cpus} vCPUs · {plan.memory_mb / 1024:.1f} GB · {plan.disk_gb} GB disk"
        return None

    def _open_tunnel(self, step: Step) -> Optional[str]:
        if self.tunnel is not None and self.tunnel.poll() is None:
            return SKIPPED
        if self.port_open():
            step.detail = f"already open on 127.0.0.1:{consts.VM_LOCAL_PORT} (another process)"
            return SKIPPED
        self.tunnel = self.spawn(tunnel_command(self.paths))
        time.sleep(consts.VM_TUNNEL_SETTLE)
        if self.tunnel.poll() is not None:
            err = self.tunnel.stderr.read().strip() if self.tunnel.stderr else ""
            self.tunnel = None
            raise RuntimeError(err or f"port {consts.VM_LOCAL_PORT} may already be in use")
        step.detail = base_url()
        return None

    def _test_key(self, step: Step) -> Optional[str]:
        key = self.key() or ""
        code, _ = self.http(base_url() + "/models", "wrong-key")
        if code != 401:
            raise RuntimeError(f"the server accepted a wrong key (HTTP {code})")
        started = time.monotonic()
        code, body = self.http(base_url() + "/models", key)
        if code != 200:
            raise RuntimeError(f"the key was refused (HTTP {code})")
        step.detail = f"key accepted, wrong key refused · {(time.monotonic() - started) * 1000:.0f} ms"
        return None

    def _shutdown(self, step: Step) -> Optional[str]:
        code, out = self.run(virsh("domstate", NAME), None, 10)
        if code != 0 or not out.strip().startswith("running"):
            return SKIPPED
        self._must(virsh("shutdown", NAME))
        deadline = time.monotonic() + consts.VM_BOOT_TIMEOUT
        while time.monotonic() < deadline:
            if not self.run(virsh("domstate", NAME), None, 10)[1].strip().startswith("running"):
                return None
            time.sleep(consts.VM_POLL_SECONDS)
        self._must(virsh("destroy", NAME))
        step.detail = "did not shut down in time: powered off"
        return None

    def _undefine(self, step: Step) -> Optional[str]:
        if self.run(virsh("domstate", NAME), None, 10)[0] != 0:
            return SKIPPED
        self.run(virsh("destroy", NAME), None, 30)
        self._must(virsh("undefine", NAME, "--nvram"))
        return None

    def _remove_files(self, step: Step) -> Optional[str]:
        """Everything but the downloaded base image (kept for the next create)."""
        for path in (self.paths.disk, self.paths.seed, self.paths.known_hosts, self.paths.api_key, self.paths.state):
            if path.exists():
                path.unlink()
        shutil.rmtree(self.paths.cloud_init, ignore_errors=True)
        step.detail = "kept the Debian image in llm-vm/base"
        return None

    def close_tunnel(self) -> Optional[str]:
        if self.tunnel is None or self.tunnel.poll() is not None:
            self.tunnel = None
            return SKIPPED
        self.tunnel.terminate()
        try:
            self.tunnel.wait(5)
        except subprocess.TimeoutExpired:
            self.tunnel.kill()
        self.tunnel = None
        return None


# --------------------------------------------------------------- network
def _http_get(url: str, key: str) -> Tuple[int, str]:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=consts.KEY_CHECK_TIMEOUT) as resp:
            return resp.status, resp.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError):
        return 0, ""


def _download(url: str, dest: Path, progress: Callable[[str], None]) -> None:
    with urllib.request.urlopen(url, timeout=60) as resp, dest.open("wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        for block in iter(lambda: resp.read(1 << 20), b""):
            out.write(block)
            done += len(block)
            mb = done / 1e6
            progress(f"{mb:.0f} / {total / 1e6:.0f} MB" if total else f"{mb:.0f} MB")


def chat(key: str, prompt: str, model: str = "") -> Tuple[int, str, float]:
    """One tiny completion through the tunnel: (status, text, seconds)."""
    body = json.dumps({"model": model or "local", "max_tokens": 24, "temperature": 0,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(base_url() + "/chat/completions", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=consts.VM_CHAT_TIMEOUT) as resp:
            data = json.loads(resp.read())
        text = data["choices"][0]["message"]["content"]
        return 200, text.strip(), time.monotonic() - started
    except urllib.error.HTTPError as exc:
        return exc.code, "", time.monotonic() - started
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        return 0, str(exc), time.monotonic() - started
