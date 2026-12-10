# Antigravity Hourly Automation & UI Finite-Window SOP

Use this reference when running `poteto-longrun` via Antigravity Scheduled Automations or interactive UI windows instead of `run.sh`.

## Mode A: Antigravity Native Hourly Automation

Schedule a fresh zero-history conversation at the top of every hour (`CRON_TZ=Asia/Shanghai 0 * * * *`) via Antigravity Scheduled Automations (`agentapi new-conversation`):

> Operate in `<TARGET_REPO>` using `poteto-longrun` (`~/.gemini/config/skills/poteto-longrun/SKILL.md`). Record `BASELINE_SHA=$(git rev-parse HEAD)`. Cold-load ONLY `.poteto/SPEC.md`, `.poteto/INVARIANTS.md`, `.poteto/HANDOFF.md`, the last 20 lines of `.poteto/decisions.tsv`, and the next unblocked `pending` task in `.poteto/TASKS.json`. If no runnable task remains, print a status summary and STOP. Otherwise implement that single task, update `TASKS.json` + `decisions.tsv` + overwrite `HANDOFF.md` (<=100 lines), commit atomically, run `bash ~/.gemini/config/skills/poteto-longrun/scripts/verify_gate.sh --mode fast --task-id <TASK_ID> --baseline "$BASELINE_SHA"`, and STOP.

## Mode B: Interactive UI Finite-Window Prompts

- **Window #0 (Bootstrap):** Run `bash ~/.gemini/config/skills/poteto-longrun/scripts/init_workspace.sh .`, populate `.poteto/SPEC.md` (including Architecture Map), `.poteto/INVARIANTS.md`, `.poteto/TASKS.json`, and `.poteto/gate.env` for `[GOAL]`, re-run `init_workspace.sh .`, commit cleanly, and STOP.
- **Window #N (Single Task):** Cold-load `.poteto/` state files, finish one unblocked task, pass `verify_gate.sh`, commit atomically, and STOP (or pause at ~45% context watermark with a `wip(poteto): <T-XXX>` checkpoint and updated `HANDOFF.md`).
