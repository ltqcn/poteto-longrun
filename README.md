# poteto-longrun (v3)

Out-of-repo durable orchestrator and external referee for Google Antigravity (`agy`), Pi (`pi`), and compatible CLI agents. Runs continuous or hourly zero-history sessions with $O(1)$ bounded context, live NDJSON telemetry, crash-safe `Ctrl+C` resume, and SHA-256 referee enforcement.

## One-Line Public Launch (No GitHub Login Needed)

```bash
# Continuous execution with Antigravity CLI (agy)
curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | \
  bash -s -- --goal "Your long-running goal"

# Hourly cadence (3600s wall-clock interval)
curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | \
  bash -s -- --goal "Your long-running goal" --every 3600

# Using pi-agent (--engine pi)
curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | \
  bash -s -- --engine pi --goal "Your long-running goal" --every 3600

# Resume anytime after Ctrl+C (omit --goal)
curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | bash -s --
```

Run `run.sh --help` for all flags (`--once`, `--repo`, `--model`, `--effort`, `--provider`, `--safe-mode`, `--check-arch`).

## Architecture Contract

Every file and runtime state artifact in this repo is registered in [ARCHITECTURE.md](./ARCHITECTURE.md) and enforced by:

```bash
python3 scripts/poteto_runner.py --check-arch
```

See [SKILL.md](./SKILL.md) for the agent protocol and [references/ui_handoff_sop.md](./references/ui_handoff_sop.md) for Antigravity native hourly automations.
