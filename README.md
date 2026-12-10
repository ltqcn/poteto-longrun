# poteto-longrun

Long-running autonomous engineering protocol and CLI launcher for Google Antigravity (`agy`), Pi coding agent (`pi`), and compatible CLI agents, built on Compute-State Decoupling and Filesystem-as-SSOT.

## One-Line Launch Directly From Public GitHub (No GitHub Login Needed)

Run from any terminal with `curl`, `git`, and your chosen CLI (`agy` or `pi`):

```bash
# With Antigravity CLI (agy) - continuous until all tasks pass
curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | \
  bash -s -- --goal "Your long-running engineering goal"

# With Antigravity CLI (agy) - once per hour (3600s)
curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | \
  bash -s -- --goal "Your long-running engineering goal" --every 3600

# With pi-agent (pi) - runs ephemeral zero-history `pi -p --no-session` per task
curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | \
  bash -s -- --engine pi --goal "Your long-running engineering goal" --every 3600

# Resume an already-initialized repo (omit --goal)
curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | \
  bash -s -- --engine pi --every 3600
```

## Key Options for `run.sh`

- `--engine <name>`: `agy` (default), `pi` (alias `pi-agent`), `antigravity`, `claude`, `codex`, `grok`, `custom`.
- `--goal "<text>"`: Auto-initializes `.poteto/` and runs Round #0 planner if `.poteto/TASKS.json` does not exist.
- `--repo <path>`: Target directory (default `.`).
- `--every <sec>`: Wall-clock cadence between rounds (`0` = back-to-back, `3600` = hourly).
- `--once`: Run a single atomic task round and exit.
- `--provider <name>`: Provider passed to `pi` (`--provider`).
- `--model <slug>` / `--effort <level>`: Passed to `agy` (`--model` / `--effort`) or `pi` (`--model` / `--thinking`).
- `--timeout <dur>`: Per-round `agy --print-timeout` (default `50m`).
- `--safe-mode`: Pass `--mode auto` instead of `--dangerously-skip-permissions` (personal accounts only; enterprise/business accounts require `--dangerously-skip-permissions` for headless tool execution).

See [SKILL.md](./SKILL.md), [references/ui_handoff_sop.md](./references/ui_handoff_sop.md), and [references/evidence_rubric.md](./references/evidence_rubric.md) for the full protocol.
