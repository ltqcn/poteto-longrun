# poteto-longrun

Long-running autonomous engineering protocol and CLI launcher for Google Antigravity (`agy`) and compatible agents, built on Compute-State Decoupling and Filesystem-as-SSOT.

## One-Line Launch Directly From GitHub (`agy` CLI)

Run from any terminal that has `gh` (authenticated to your GitHub) and `agy` CLI installed:

```bash
# Auto-bootstrap a new goal and run continuously until all tasks pass
bash <(gh api repos/ltqcn/poteto-longrun/contents/run.sh -H "Accept: application/vnd.github.raw") \
  --goal "Your long-running engineering goal"

# Run one atomic fresh agy session every hour (3600s) without context bloat
bash <(gh api repos/ltqcn/poteto-longrun/contents/run.sh -H "Accept: application/vnd.github.raw") \
  --goal "Your long-running engineering goal" --every 3600

# Resume an already-initialized repo (in tmux or nohup for overnight runs)
bash <(gh api repos/ltqcn/poteto-longrun/contents/run.sh -H "Accept: application/vnd.github.raw") \
  --every 3600
```

### Prerequisites on a New Machine

1. Install Antigravity CLI (`agy`) and log in once interactively:
   ```bash
   curl -fsSL https://antigravity.google/cli/install.sh | bash
   agy
   ```
2. Ensure GitHub CLI (`gh auth status`) or SSH key (`ssh -T git@github.com`) has access to `ltqcn/poteto-longrun`.

## Key Options for `run.sh`

- `--goal "<text>"`: Auto-initializes `.poteto/` and runs Round #0 planner if `.poteto/TASKS.json` does not exist.
- `--repo <path>`: Target directory (default `.`).
- `--every <sec>`: Wall-clock cadence between rounds (`0` = back-to-back, `3600` = hourly).
- `--once`: Run a single atomic task round and exit.
- `--model <slug>` / `--effort <level>` / `--timeout <dur>`: Forwarded to `agy -p`.
- `--yolo`: Pass `--dangerously-skip-permissions` to `agy` (default uses safer `--mode auto`).

See [SKILL.md](./SKILL.md), [references/ui_handoff_sop.md](./references/ui_handoff_sop.md), and [references/evidence_rubric.md](./references/evidence_rubric.md) for the full protocol.
