# visual: the Agent Perry viewer

A full-screen terminal viewer for
[Agent-Perry](https://github.com/Primitation/Agent-Perry), a 42 "Agent
Smith" code agent. It shows the agent's Thought → Code → Observation loop
step by step, from saved runs or from a live run as it happens. It shows how
the project is built: architecture, budgets, the sandbox's hardening checked
live, and the MCP tools. It also gets the agent a model, either way: it helps set up
free-tier API keys for online providers, or it creates a small local
Debian VM that runs Qwen3-0.6B behind an API key. It is built like the Codexion and RAG viewers (same layers, same
look), with the Python standard library only.

It is a development tool and is not part of the graded project. It lives in
its own repository, and the project's Makefile clones it into `visual/` the
first time `make visual` runs. It imports the project (`agent_smith`)
through one module, `bridge.py`, so it always shows what the project really
does. Its live runs are the real agents, started with the moulinette's
command line.

## Usage

From the Agent Perry root:

```sh
make visual
```

That is all: the first time, it clones this repository into `visual/`.
Everything happens inside the viewer: `n` on Runs starts a new run (pick a
task, then a model), the Keys page sets up online keys, and the VM page
creates a local model. The options below are only shortcuts for scripts
(`make visual ARGS="..."`):

| Option | Meaning |
|---|---|
| `--run TASK_FILE` | start the agent on an MBPP or SWE-bench task and follow it live |
| `--model-name`, `--provider-url` | as in the agents' CLI (default: the project's config) |
| `--solution FILE` | also show this `solution.json` (repeatable) |
| `--page runs\|trace\|project\|keys\|vm` | page to open first |
| `--summary` | print one line per saved run, then exit |
| `--check-keys` | check every API key found, then exit (exit code 1 if one is rejected) |
| `--vm create\|start\|stop\|tunnel\|status\|repair\|model\|destroy` | manage the local LLM VM without the viewer (`status` lists the models for this PC; `tunnel` stays open until Ctrl+C) |
| `--vm-model ALIAS` | with `--vm create` or `--vm model`: the model (`qwen3-0.6b`, `qwen3-1.7b`, `qwen3-4b`, `qwen3-8b`) |

The viewer keeps what it makes in its own folder (git-ignored here):
`runs/` (live runs), `tasks/` (tasks it fetched) and `llm-vm/` (the VM).
The project itself is never changed, apart from the keys you add to its
`.env` on the Keys page.

Saved runs are found in `runs/` (live runs started here), the project's `cache/*.json`, `results/runs/*/*/solution.json`
(the benchmark script) and `evaluations/*/*/*/solution.json` (the
moulinette). The moulinette's verdict (`validation.log`, `run.json`) is used
when it is there. The interactive viewer needs Linux or macOS (`termios`)
and a terminal of at least 60×20. Truecolor is used when
`COLORTERM=truecolor`, otherwise 256 colors (`QUAG_FORCE_256=1` forces it).

## Pages

```
 ◆ Agent Perry · sympy__sympy-14711                                                1 Runs  2 Trace  3 Project  4 Keys
╭─ Steps ─────────────────────╮╭─ Step 2 ────────────────────────────────────────────────────────────────────────────╮
│ ● 1  search_function_… 1.4k ││   Thought                                                                           │
│▌● 2  edit_file, run_t… 1.7k ││   handle 0.                                                                         │
│ ✓ 3  final_answer, ge… 2.3k ││                                                                                     │
│                             ││   Code                                                                              │
│                             ││ 1 print(edit_file("/testbed/sympy/physics/vector/vector.py", "        other = _che… │
│                             ││ 2 out = run_tests()                                                                 │
│                             ││ 3 print(out[:1500])                                                                 │
╰─────────────────── 3 steps ─╯╰─────────────────────────────────────────────────────────────────────────────────────╯
 ← → Step · ↑ ↓ Move · Space Play · f Follow · p Prompt · s Stop · 1 2 3 4 Pages · Tab Focus · ? Help
```

1. **Runs**: every run, newest first, with its state: `✓` solved, `!` not
   solved, `✗` failed, and a spinner for the live one. The selected run shows
   its model and provider, its verdict, the four budgets as gauges (the
   moulinette's limits from `config/agent_*.json`; yellow with `!` from 80 %,
   red with `✗` over), its requests and retries, any error, and the answer
   or the patch (`+`/`-` lines in green/red). Enter opens it in Trace. `n`
   starts a new run: pick a task (the task files found in the project,
   or a new random one from the moulinette when it sits next to the
   project), then a model (the project's default and benchmark models;
   those without a key are greyed out, with where to add one; and the
   local VM). `r` runs the agent again on the same task, live, when the
   task file sits next to the solution. `s` stops a live run with SIGTERM, as the moulinette's
   timeout does, so the agent saves its solution and removes its container.
2. **Trace**: the steps, each with the tools it called and its input
   tokens. A step shows the model's **Thought**, the **Code** the sandbox
   ran (numbered), and the **Observation**. Errors, sandbox notes ("how your
   reply was interpreted", truncation, timeouts), the final answer and the
   `[budget]` line each have their own color. ← → step, Space plays, Home /
   End jump, `p` shows the system prompt. The side panel gives the budgets as
   they stood after that step, the step's tokens, request time and retries,
   input tokens per step, and, for a live run, the agent's log. A live run
   follows the newest step (`f` turns this off) and shows the call in flight
   as "thinking…".
3. **Project**: the architecture (which part calls which), the budgets per
   benchmark, the sandbox's hardening layers as a real sandbox worker
   reports them (network namespace, Landlock, rlimits, …), and the
   signatures of every MCP tool, read from the two servers' schemas. `r`
   checks again.
4. **Keys**: the key assistant, described below.
5. **VM**: the local LLM VM, described below.

Every page has its keymap: the bottom bar, `?` (help) and `Ctrl K` (command
palette) all read it. `q` or Esc closes what is open, then quits. Quitting
during a live run stops the agent cleanly.

## The key assistant

The agent works with free-tier models, and more keys mean fewer pauses on
rate limits (the agent rotates every key it finds: `NAME`, `NAME_2`, …,
and comma-separated values). The Keys page lists every provider of
`config/models.json` with the keys found in `.env` and the environment.
Keys are always masked to their last 4 characters.

| Key | What it does |
|---|---|
| `o` | opens the provider's own key page in your browser (OpenRouter, Groq, Google AI Studio, Mistral, Cerebras, Together, NVIDIA, GitHub Models, Cohere) |
| `a` | paste the key you copied; it is appended to `.env` under the first free name (`GROQ_API_KEY`, then `GROQ_API_KEY_2`, …), mode 600 |
| `C` | checks every key of every provider |
| `c` | checks the keys with the provider: the model list (`GET /models`), or OpenRouter's key info, which includes today's free-request count |
| `g` | OpenRouter only: creates a new key on **your** account through OpenRouter's official key API, then saves it |

`g` needs an OpenRouter *management* key
([openrouter.ai/settings/management-keys](https://openrouter.ai/settings/management-keys)),
read from `OPENROUTER_MANAGEMENT_KEY` or typed once (it is used for that one
call and never written anywhere). Keys made this way share your account's
free-model limits. OpenRouter limits by account, so this gives separate keys
(for example one per machine), not more quota.

What it does not do: it never creates accounts, fills in sign-up forms,
or works around a provider's limits. Each provider's terms allow one account
per person, and the keys must be yours. The only requests it sends are the
key checks and the OpenRouter call above, each to the provider the key
belongs to.

## The local LLM VM

Instead of an online key, the agent can use your own model: a Qwen3 model
in a small Debian VM with no graphics, sized for this PC and reached
through an SSH tunnel. It lives in the viewer's own `llm-vm/` folder; the
project knows nothing about it, not even its key.

### Models, sized for this PC

The viewer reads the PC (CPU cores, RAM, free disk, KVM) and works out, for
each model, the VM it needs: memory = model file + context cache (16k
tokens, or 8k / 4k when that does not fit) + about 0.75 GB for Debian and
the server. The VM never takes more than the PC's RAM minus max(2 GB,
25 %), and gets about three quarters of the cores (at most 8). `m` lists
the models with an estimated speed and what each is for:

| Model | File | For |
|---|---|---|
| Qwen3 0.6B (Q8_0) | 0.64 GB | tiny: runs anywhere, tests the pipeline; solves only easy tasks |
| Qwen3 1.7B (Q8_0) | 1.8 GB | small: better code, still quick (recommended when it fits) |
| Qwen3 4B (Q4_K_M) | 2.5 GB | medium: good at simple tasks, slower |
| Qwen3 8B (Q4_K_M) | 5.0 GB | large: the best of these, needs a strong PC |

A model is greyed out, with the reason, when it does not fit in RAM or on
disk, when KVM is missing, or when it would be too slow to be usable
(under ~3 tokens/s). One that runs but may not finish MBPP's 120 s budget,
or only gets a 4k context (MBPP only), is marked. Speeds are estimates;
`k` measures the installed model. Choosing another model when the VM
exists switches it: shut down, resize (memory, vCPUs, disk), boot, install
the new model (the old file is deleted), test.

### Creating it

`c` creates it, step by step:

1. downloads the Debian 13 cloud image and checks it against Debian's
   `SHA512SUMS`;
2. makes an SSH key for this VM only, and an API key (`llm-vm/api-key`,
   mode 600);
3. writes a cloud-init seed (one `debian` user, SSH key login only, no
   password, automatic security updates) and a disk on top of the image;
4. defines and boots the VM in libvirt's user session (`qemu:///session`)
   with the planned memory and vCPUs, a serial console, and SSH forwarded
   on `127.0.0.1:2222` only;
5. installs a pinned llama.cpp release and the chosen model (both checked
   against SHA-256 sums), and runs `llama-server` as a hardened systemd
   service on the VM's own `127.0.0.1:8080`. It requires the API key, and
   Qwen3's "thinking" is off so it does not use up the output budget;
6. opens the tunnel `127.0.0.1:8080 → VM 127.0.0.1:8080`, then checks that
   the key is accepted and that a wrong key is refused.

Nothing is reachable from your network. The key is sent to the VM over
SSH on stdin and is never on a command line. To use it, pick the
"(local VM)" model in a new run (`n` on Runs): the viewer boots the VM and
opens the tunnel if needed, and gives the key to that run only, as
`LLM_API_KEY` in its environment (the agent's key for a custom provider
URL).

| Key | What it does |
|---|---|
| `m` | choose the model (speed and fit for this PC; switches an existing VM) |
| `c` | create (each step is skipped when already done, so it also resumes) |
| `s` | start the VM and its tunnel, or shut it down |
| `t` | open or close the tunnel (it closes when the viewer quits) |
| `k` | send one short prompt with the key and show the reply and its time |
| `r` | install llama.cpp, the model and the key again |
| `d` `d` | delete the VM and its disk (the Debian image is kept) |

The console is `virsh -c qemu:///session console agent-perry-llm`. In
virt-manager, add the connection "QEMU/KVM user session" once to see it.
It needs `virsh`, `virt-install`, `qemu-img`, `genisoimage` and `passt`,
and KVM. These small models are good for running the agent end to end
without rate limits, not for benchmark scores.

## Files

```
visualize.py     entry point: arguments, live run, --summary, --check-keys
bridge.py        the only module that imports Agent Perry (agent_smith)
models.py        plain data: Trace, Step, Limits, Provider, KeyEntry, ProjectInfo
runs.py          saved runs (discovery) and live runs (agent process, file polling)
keys.py          the key assistant: catalog, .env, checks, OpenRouter key API
vm.py            the local LLM VM: image, cloud-init, libvirt, provisioning, model switch, tunnel
vm_plan.py       this PC, the model catalog, the VM each model needs (sizes, speed, fit)
theme.py         colors and styles (the only file with hex values)
consts.py        every other number, by name
canvas.py        drawing surface: styled cells, one write per frame
term.py          raw terminal: alternate screen, keys (termios)
keymap.py        bindings shared by hints, help and palette
molecules.py     frame, gauges, budget gauge, tabs, key hints, rows, text block
run_views.py     Runs and Trace elements: run list, run summary, steps, step, budget
project_views.py Project elements: architecture, budgets, sandbox, MCP tools
key_views.py     Keys elements: providers, provider detail, rules
vm_views.py      VM elements: job steps, state, PC and model, model picker, log
overlays.py      help, command palette, input line
page.py          the five pages, their keymaps, layout, clock
test_visual.py   unittest suite: uv run python -m unittest discover -s visual
```

`Viewer` never touches the terminal, so everything except `term.py` is
tested without one. In the tests, providers are a local HTTP server, the
agent is a small script, and `.env` is a temporary file.
