"""What this PC can run: host detection, the local model catalog, and the
VM size each model needs (pure logic, no side effects except reading the
host in ``detect_host``).

Sizing rule: VM memory = model file + context cache (KV, f16) + the OS and
runtime. The VM may take at most the PC's RAM minus a reserve, so the PC
stays usable. A model that does not fit even at the smaller context is
not compatible: the VM page greys it out with the reason.
"""

from __future__ import annotations

import math
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import consts

GB = 1024 ** 3
MB = 1024 ** 2


@dataclass(frozen=True)
class LocalModel:
    """One Qwen3 GGUF from Qwen's official repository."""

    alias: str
    label: str
    url: str
    sha256: str
    size: int                 # bytes
    layers: int
    kv_heads: int
    head_dim: int
    about: str                # what it is good for

    @property
    def file(self) -> str:
        return self.url.rsplit("/", 1)[-1]

    def kv_bytes(self, context: int) -> int:
        """Context cache: keys and values, f16, every layer."""
        return 2 * self.layers * self.kv_heads * self.head_dim * 2 * context


def _hf(repo: str, file: str) -> str:
    return f"https://huggingface.co/Qwen/{repo}/resolve/main/{file}"


MODELS: List[LocalModel] = [
    LocalModel("qwen3-0.6b", "Qwen3 0.6B (Q8_0)", _hf("Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q8_0.gguf"),
               "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031", 639446688, 28, 8, 128,
               "tiny: runs anywhere, tests the pipeline; solves only easy tasks"),
    LocalModel("qwen3-1.7b", "Qwen3 1.7B (Q8_0)", _hf("Qwen3-1.7B-GGUF", "Qwen3-1.7B-Q8_0.gguf"),
               "061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a", 1834426016, 28, 8, 128,
               "small: better code, still quick"),
    LocalModel("qwen3-4b", "Qwen3 4B (Q4_K_M)", _hf("Qwen3-4B-GGUF", "Qwen3-4B-Q4_K_M.gguf"),
               "7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5", 2497280256, 36, 8, 128,
               "medium: good at simple tasks, slower"),
    LocalModel("qwen3-8b", "Qwen3 8B (Q4_K_M)", _hf("Qwen3-8B-GGUF", "Qwen3-8B-Q4_K_M.gguf"),
               "d98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785", 5027783488, 36, 8, 128,
               "large: the best of these, needs a strong PC"),
]
DEFAULT_ALIAS = "qwen3-1.7b"


def model_by_alias(alias: str) -> Optional[LocalModel]:
    return next((m for m in MODELS if m.alias == alias), None)


@dataclass(frozen=True)
class Host:
    cpus: int
    ram: int                  # bytes, total
    ram_available: int        # bytes, now
    disk_free: int            # bytes, where llm-vm/ lives
    kvm: bool
    kvm_detail: str = ""

    @property
    def vm_ram_budget(self) -> int:
        """The most the VM may take: the PC keeps max(reserve, share) for itself."""
        keep = max(consts.HOST_RESERVE_MB * MB, int(self.ram * consts.HOST_RESERVE_SHARE))
        return max(0, self.ram - keep)

    @property
    def vm_cpus(self) -> int:
        """Leave about a quarter of the cores (at least one) to the PC."""
        if self.cpus <= 2:
            return 1
        return max(1, min(consts.VM_MAX_CPUS, self.cpus - max(1, self.cpus // 4)))


def detect_host(folder: Path) -> Host:
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    ram = available = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            value = int(rest.split()[0]) * 1024
            if key == "MemTotal":
                ram = value
            elif key == "MemAvailable":
                available = value
    except (OSError, ValueError, IndexError):
        pass
    probe = folder
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        disk = shutil.disk_usage(probe).free
    except OSError:
        disk = 0
    kvm, detail = os.access("/dev/kvm", os.R_OK | os.W_OK), ""
    if not kvm:
        detail = "/dev/kvm missing or not writable (enable virtualization, join the kvm group)"
    return Host(cpus, ram, available, disk, kvm, detail)


@dataclass(frozen=True)
class Plan:
    """A model on this PC: the VM it needs, or why it cannot run."""

    model: LocalModel
    ok: bool
    reason: str               # why not, when not ok
    context: int
    memory_mb: int
    cpus: int
    disk_gb: int
    tokens_per_s: float

    @property
    def speed(self) -> str:
        """``~20 tok/s · fast``: a rough estimate, measured with k after install."""
        t = self.tokens_per_s
        word = ("very fast" if t >= 25 else "fast" if t >= 12 else "usable" if t >= consts.SLOW_TOKENS_PER_S
                else "slow")
        return f"~{t:.0f} tok/s · {word}"

    @property
    def warning(self) -> str:
        notes = []
        if self.ok and self.tokens_per_s < consts.SLOW_TOKENS_PER_S:
            notes.append("may not finish MBPP's 120 s budget")
        if self.ok and self.context < consts.SHORT_CONTEXT:
            notes.append(f"{self.context // 1024}k context: MBPP only, too short for SWE-bench")
        return "; ".join(notes)


def memory_needed(model: LocalModel, context: int) -> int:
    """The model file must stay in the page cache (it is mmap'd): when it does not, every token
    re-reads it from disk and speed drops ~10× (seen: 1.7B at 16k in 4.25 GB, 13 → 1.3 tok/s)."""
    compute = consts.VM_COMPUTE_MB * MB * context // 16384
    return model.size + model.kv_bytes(context) + compute + consts.VM_OS_MB * MB


def estimate_speed(model: LocalModel, cpus: int) -> float:
    """Generation is bound by memory bandwidth and cores: tokens/s ≈ per-core
    rate × cores ÷ model size, capped (calibrated: 0.6B Q8 on 4 vCPUs ≈ 20 tok/s)."""
    rate = min(cpus * consts.SPEED_GB_PER_S_PER_CPU, consts.SPEED_GB_PER_S_MAX)
    return rate / (model.size / GB)


def plan(model: LocalModel, host: Host, have_image: bool = False) -> Plan:
    cpus = host.vm_cpus
    speed = estimate_speed(model, cpus)
    disk_gb = max(consts.VM_DISK_GB, math.ceil(model.size / GB + consts.VM_DISK_SPARE_GB))
    for context in consts.VM_CONTEXTS:
        need = memory_needed(model, context)
        if need <= host.vm_ram_budget:
            break
    memory_mb = math.ceil(need / MB / 256) * 256
    if not host.kvm:
        return Plan(model, False, f"no KVM: {host.kvm_detail}", context, memory_mb, cpus, disk_gb, speed)
    if need > host.vm_ram_budget:
        return Plan(model, False, f"needs {need / GB:.1f} GB RAM; this PC can give {host.vm_ram_budget / GB:.1f} GB",
                    context, memory_mb, cpus, disk_gb, speed)
    if speed < consts.MIN_TOKENS_PER_S:
        return Plan(model, False, f"too slow on this PC (~{speed:.0f} tok/s with {cpus} vCPUs)",
                    context, memory_mb, cpus, disk_gb, speed)
    disk_need = model.size + consts.VM_DISK_SPARE_GB * GB + (0 if have_image else consts.IMAGE_BYTES)
    if host.disk_free < disk_need:
        return Plan(model, False, f"needs {disk_need / GB:.1f} GB disk; {host.disk_free / GB:.1f} GB free",
                    context, memory_mb, cpus, disk_gb, speed)
    return Plan(model, True, "", context, memory_mb, cpus, disk_gb, speed)


def plans(host: Host, have_image: bool = False) -> List[Plan]:
    return [plan(m, host, have_image) for m in MODELS]


def recommended(host: Host, have_image: bool = False) -> Optional[Plan]:
    """The default model if it fits, else the largest that fits and is not slow, else any that fits."""
    options = [p for p in plans(host, have_image) if p.ok]
    default = next((p for p in options if p.model.alias == DEFAULT_ALIAS and not p.warning), None)
    if default:
        return default
    quick = [p for p in options if not p.warning]
    return (quick or options or [None])[-1]
