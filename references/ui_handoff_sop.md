# Hourly Automation and UI Finite-Window SOP (Antigravity)

Use this playbook to run `poteto-longrun` either on an hourly schedule in Antigravity or interactively across bounded fresh windows.

## Rhythm Rule
- One session handles one atomic task (or pauses at ~45% context watermark).
- Never wait for auto-compaction. Starting a fresh conversation is zero-loss garbage collection.

## Mode A: Antigravity Native Hourly Automation (Recommended for Hourly Runs)

Antigravity's built-in Scheduled Automations (`~/.gemini/config/sidecars/<id>/sidecar.json` with `"builtin": "schedule"`) spawn a fresh zero-history conversation on every hourly tick using `agentapi new-conversation`.

Example cron schedule (top of every hour, Shanghai time):
`CRON_TZ=Asia/Shanghai 0 * * * *`

Self-contained hourly prompt (substitute `<TARGET_REPO>`):
> Operate in `<TARGET_REPO>` using the `poteto-longrun` skill (`~/.gemini/config/skills/poteto-longrun/SKILL.md`). Record `BASELINE_SHA=$(git rev-parse HEAD)`. If `git status --porcelain` is non-empty from an interrupted run, resolve or revert broken edits before starting. Cold-load ONLY `.poteto/SPEC.md`, `.poteto/INVARIANTS.md`, `.poteto/HANDOFF.md`, the last 20 lines of `.poteto/decisions.tsv`, and the next unblocked `pending` task in `.poteto/TASKS.json`. If no runnable pending task remains, print a concise status summary and STOP. Otherwise implement that single task, run real verification, update `TASKS.json` + `decisions.tsv` + overwrite `HANDOFF.md` (<=100 lines), make one atomic git commit, run `bash .poteto/verify_gate.sh --mode fast --task-id <TASK_ID> --baseline "$BASELINE_SHA"`, and STOP.

If the user wants Antigravity to manage the outer rollback loop itself from an active Antigravity session, run:
`AGENT_ENGINE=antigravity ./.poteto/rotate_loop.sh --once`

## Mode B: Interactive UI Finite-Window SOP

### Prompt 1: Initialize Workspace (Window #0)
> Use the `poteto-longrun` skill. Run `bash ~/.gemini/config/skills/poteto-longrun/scripts/init_workspace.sh .`, fill `.poteto/SPEC.md`, `.poteto/INVARIANTS.md`, `.poteto/TASKS.json`, and `.poteto/gate.env` for our goal: [INSERT GOAL]. Re-run `init_workspace.sh .` to refresh `.poteto/immutable.sha256`, commit cleanly, and STOP.

### Prompt 2: Cold-Start Single Atomic Task (Window #N)
> Follow `poteto-longrun`. Cold-load ONLY `.poteto/SPEC.md`, `.poteto/INVARIANTS.md`, `.poteto/HANDOFF.md`, and the last 20 lines of `.poteto/decisions.tsv`. Pick the next unblocked `pending` task in `.poteto/TASKS.json`, implement it, run real verification (`verify_gate.sh`), update `TASKS.json` + `decisions.tsv` + overwrite `HANDOFF.md` (<=100 lines), make one atomic git commit, and STOP.

### Prompt 3: Emergency Mid-Task Pause (~45% Watermark)
> Pause safely now. Do not write more features. Commit partial work as `wip(poteto): <task-id> checkpoint`, overwrite `.poteto/HANDOFF.md` (<=100 lines) with exact file paths, test failures, and the first command the next window should run, then STOP.

### Human Gate Check Before Closing Window
Run in terminal:
`bash .poteto/verify_gate.sh --mode fast --task-id <T-XXX> --baseline <PREV_SHA>`
Open the next window only after seeing `[VERIFY GATE] ALL CHECKS PASSED`.
