"""The key assistant: where to get free-tier keys, check them, save them.

Stdlib only. Nothing here creates accounts or scrapes sign-up pages: keys
come from the user's own dashboards, or (OpenRouter) from the user's own
management key through OpenRouter's official key-management API.

Keys are written to the project's ``.env`` (git-ignored, mode 0600) and are
never shown whole: only the last ``consts.MASK_KEEP`` characters.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import consts
import theme
from models import KeyEntry, Provider

OPENROUTER_MANAGEMENT_ENV = "OPENROUTER_MANAGEMENT_KEY"
OPENROUTER_KEYS_URL = "https://openrouter.ai/api/v1/keys"
OPENROUTER_KEY_INFO_URL = "https://openrouter.ai/api/v1/key"


@dataclass(frozen=True)
class KeyHelp:
    """How to get a key for one provider (from its own dashboard)."""

    page: str
    free: str


#: Only OpenRouter's limits are spelled out (checked against its docs); the
#: others change often, so the viewer points at the provider's own page.
FREE_NOTE = "free tier: see the limits on the provider's page"

CATALOG: Dict[str, KeyHelp] = {
    "openrouter": KeyHelp("https://openrouter.ai/settings/keys",
                          "free models (\":free\"): 20 req/min, 50/day (1000/day after $10 of credits). "
                          "Extra keys share the account's limits."),
    "groq": KeyHelp("https://console.groq.com/keys", FREE_NOTE),
    "gemini": KeyHelp("https://aistudio.google.com/apikey", FREE_NOTE),
    "mistral": KeyHelp("https://console.mistral.ai/api-keys", FREE_NOTE),
    "cerebras": KeyHelp("https://cloud.cerebras.ai/platform", FREE_NOTE),
    "together": KeyHelp("https://api.together.ai/settings/api-keys", FREE_NOTE),
    "nvidia": KeyHelp("https://build.nvidia.com/settings/api-keys", FREE_NOTE),
    "github": KeyHelp("https://github.com/settings/personal-access-tokens",
                      "GitHub Models: a token with the models:read permission"),
    "cohere": KeyHelp("https://dashboard.cohere.com/api-keys", FREE_NOTE),
    "ollama": KeyHelp("https://ollama.com/download", "local models: no key needed"),
    "llm-vm": KeyHelp("", "your own Qwen3-0.6B in a local VM: the VM page (5) creates it, its key and "
                          "the tunnel. Or use any online provider above."),
}


def help_for(name: str) -> KeyHelp:
    return CATALOG.get(name, KeyHelp("", "see the provider's documentation"))


def mask(value: str) -> str:
    """``••••••••1a2b``: secrets show only their last characters."""
    keep = value[-consts.MASK_KEEP:] if len(value) > consts.MASK_KEEP * 2 else ""
    return "•" * 8 + keep


# --------------------------------------------------------------- .env file
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


class EnvFile:
    """The project's ``.env``: read keys, append new ones (never rewrites others)."""

    def __init__(self, path: Path):
        self.path = path

    def values(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return out
        for line in lines:
            m = _LINE.match(line)
            if m and not line.lstrip().startswith("#"):
                out[m.group(1)] = m.group(2).strip("'\"")
        return out

    def free_name(self, base: str) -> str:
        """``BASE`` if unused (empty counts as unused), else ``BASE_2``, ``BASE_3`` …"""
        taken = {k for k, v in {**self.values(), **os.environ}.items() if v}
        if base not in taken:
            return base
        n = 2
        while f"{base}_{n}" in taken:
            n += 1
        return f"{base}_{n}"

    def add(self, base: str, value: str) -> str:
        """Store ``value`` under a free variable name; return that name."""
        value = value.strip()
        if not value or any(c in value for c in "\n\r =#\"'"):
            raise ValueError("that does not look like an API key")
        name = self.free_name(base)
        existing = self.values()
        if name in existing and not existing[name]:  # fill an empty placeholder line
            text = self.path.read_text(encoding="utf-8")
            text = re.sub(rf"^({re.escape(name)}\s*=).*$", rf"\g<1>{value}", text, count=1, flags=re.M)
        else:
            text = self.path.read_text(encoding="utf-8") if self.path.exists() else ""
            if text and not text.endswith("\n"):
                text += "\n"
            text += f"{name}={value}\n"
        self.path.write_text(text, encoding="utf-8")
        os.chmod(self.path, 0o600)
        os.environ[name] = value
        return name


def collect(provider_envs: List[Tuple[str, str, List[str]]], env: EnvFile) -> List[Provider]:
    """Providers with every key found in ``.env`` or the environment.

    ``provider_envs`` is ``(name, base_url, env names)`` from the project config.
    Names follow the project's rule: ``NAME``, ``NAME_2`` … each maybe comma-separated.
    """
    file_values = env.values()
    out = []
    for name, url, envs in provider_envs:
        prov = Provider(name, url, envs)
        seen = set()
        for base in envs:
            for var in [base] + [f"{base}_{i}" for i in range(1, 21)]:
                raw = os.environ.get(var) or file_values.get(var) or ""
                source = ".env" if file_values.get(var) else "environment"
                for part in raw.split(","):
                    part = part.strip()
                    if part and part not in seen:
                        seen.add(part)
                        prov.keys.append(KeyEntry(var, part, source))
        out.append(prov)
    return out


# --------------------------------------------------------------- checks
def _request(url: str, key: Optional[str], data: Optional[dict] = None) -> Tuple[int, dict, float]:
    headers = {"Accept": "application/json", "User-Agent": "agent-perry-visualiser"}
    body = None
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if data is not None else "GET")
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=consts.KEY_CHECK_TIMEOUT) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    latency = (time.monotonic() - started) * 1000
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        payload = {}
    return status, payload if isinstance(payload, dict) else {"data": payload}, latency


def check(provider: Provider, entry: KeyEntry) -> None:
    """Ask the provider about ``entry`` and record the verdict on it (blocking)."""
    entry.status, entry.detail = theme.KEY_CHECKING, ""
    try:
        if provider.name == "openrouter":
            status, payload, latency = _request(OPENROUTER_KEY_INFO_URL, entry.value)
        else:
            status, payload, latency = _request(provider.base_url.rstrip("/") + "/models", entry.value)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        entry.status, entry.detail, entry.latency_ms = theme.KEY_BAD, f"unreachable: {exc}", None
        return
    entry.latency_ms = latency
    if status == 200:
        entry.status, entry.detail = theme.KEY_OK, _describe_ok(provider, payload)
    elif status == 429:
        entry.status, entry.detail = theme.KEY_LIMITED, "valid, but rate limited right now (429)"
    elif status == 402:
        entry.status, entry.detail = theme.KEY_LIMITED, "valid, but out of credits (402)"
    elif status in (401, 403):
        entry.status, entry.detail = theme.KEY_BAD, f"rejected ({status}): wrong, revoked or missing permission"
    else:
        entry.status, entry.detail = theme.KEY_BAD, f"unexpected answer (HTTP {status})"


def _describe_ok(provider: Provider, payload: dict) -> str:
    data = payload.get("data")
    if provider.name == "openrouter" and isinstance(data, dict):
        daily = data.get("free_model_daily_requests") or {}
        parts = ["valid"]
        if daily.get("limit") is not None:
            parts.append(f"free requests today {daily.get('used', 0)}/{daily['limit']}")
        if data.get("label"):
            parts.append(str(data["label"]))
        return " · ".join(parts)
    if isinstance(data, list):
        return f"valid · {len(data)} models available"
    return "valid"


# --------------------------------------------------------------- OpenRouter
def openrouter_create_key(management_key: str, name: str) -> str:
    """Create a key on the user's own OpenRouter account (official API); return it.

    Needs a *management* key (https://openrouter.ai/settings/management-keys).
    The new key shares the account's free-model limits: it does not add quota.
    """
    status, payload, _ = _request(OPENROUTER_KEYS_URL, management_key, {"name": name})
    if status in (200, 201) and isinstance(payload.get("key"), str):
        return payload["key"]
    if status in (401, 403):
        raise PermissionError(f"{OPENROUTER_MANAGEMENT_ENV} was refused ({status}): it must be a management key")
    message = payload.get("error", {}).get("message") if isinstance(payload.get("error"), dict) else None
    raise RuntimeError(message or f"OpenRouter answered HTTP {status}")
