---
name: poteto-longrun
description: Long-running autonomous engineering protocol built on Compute-State Decoupling and Filesystem-as-SSOT. Use for multi-hour or hourly scheduled builds, migrations, and refactors across fresh zero-history sessions in Google Antigravity (native hourly automations, ConversationService, or agy CLI) and compatible CLI engines.
---

# Poteto Long-Run Protocol

**Core Axiom:** Git commits, `.poteto/` state files, and runnable build/test artifacts are the only persistent memory. Every agent session is ephemeral compute that executes one atomic unit and exits before context compaction.

## 1. Initialization (First Run Only)

If `.poteto/TASKS.json` does not exist in the target git repository:
1. Run `bash ~/.gemini/config/skills/poteto-longrun/scripts/init_workspace.sh <target_repo_path>`.
2. Fill `.poteto/SPEC.md`, `.poteto/INVARIANTS.md`, and decompose the goal into verifiable atomic tasks inside `.poteto/TASKS.json`.
3. Configure `FAST_GATE_CMD`, `MILESTONE_GATE_CMD`, and optional `PRE_CLEAN_CMD` inside `.poteto/gate.env`.
4. Re-run `init_workspace.sh <target_repo_path>` to refresh `.poteto/immutable.sha256`.
5. Commit `.poteto/` and `.gitignore` cleanly before starting execution.

## 2. Single-Session Execution Loop (One Atomic Unit Only)

Run this exact sequence on every fresh conversation or hourly scheduled tick:

1. **Pre-Flight Check (Idempotent Cold Start):**
   - Check `git status --porcelain`. If the tree is dirty from an interrupted prior run, inspect `git diff --stat`: either finish and verify that unfinished task or revert broken half-edits (`git checkout -- .`) before picking a new task.
   - Verify protected referee hashes exist (`.poteto/immutable.sha256`) before trusting `.poteto/gate.env`.
2. **Cold Load (Bounded O(1) Working Set):**
   - Read only: `.poteto/SPEC.md`, `.poteto/INVARIANTS.md`, `.poteto/HANDOFF.md`, the last 20 lines of `.poteto/decisions.tsv`, and the single next unblocked `pending` task in `.poteto/TASKS.json`.
   - Never scan `.poteto/runs/` or `.poteto/TASKS.archive.json`.
   - If the target task has `attempts > 0`, read its `last_error_excerpt` field in `TASKS.json` so you do not repeat the prior failure.
3. **Execute and Prove It Works:**
   - Implement only the single target task.
   - Run the task's `acceptance_cmd` and real runtime checks against the actual artifact.
4. **Commit and Overwrite State:**
   - Set the target task's `status` to `"done"` in `.poteto/TASKS.json`.
   - Append 1 concise 5-column row to `.poteto/decisions.tsv` (`timestamp\ttask_id\tdecision\trationale\tartifact_evidence`).
   - **Overwrite** (never append) `.poteto/HANDOFF.md` within 100 lines: verified commit SHA, gotchas not obvious from git diff, and the exact first action for the next session.
   - Create one atomic `git commit` leaving `git status` clean.
5. **Run Deterministic Gate Before Exiting:**
   - Run `bash .poteto/verify_gate.sh --mode fast --task-id <TASK_ID> --baseline <BASELINE_SHA>`.
   - If the gate passes, stop immediately. Do not start a second task in the same session.
   - If context usage crosses ~45% mid-task in interactive mode, commit a `wip(poteto): <TASK_ID> checkpoint`, overwrite `.poteto/HANDOFF.md` with exact resume state, and stop.

## 3. Human Escalation Protocol (Legal Exit)

If blocked by missing secrets, ambiguous product semantics, destructive migrations, or external outages:
1. Do not fabricate mocks, skip assertions, or guess credentials.
2. Write `.poteto/BLOCKED.md` with: Task ID, Exact Blocker, Options Considered, and Required Human Decision.
3. Set the task's `status` to `"needs_human"` in `.poteto/TASKS.json`, commit `.poteto/BLOCKED.md` and `.poteto/TASKS.json`, and exit cleanly.

## 4. Non-Negotiable Prohibitions (Enforced by Deterministic Gate)

- **Referee Immutability:** Never modify `.poteto/SPEC.md`, `.poteto/verify_gate.sh`, `.poteto/rotate_loop.sh`, `.poteto/gate.env`, or any path in `protected_paths` unless the task sets `"allow_modify_gate": true`. Violations return exit code `42` and trigger hard rollback.
- **No Test Weakening:** Never add `.skip`, `xit`, `xdescribe`, `pytest.mark.skip`, `@ts-ignore`, `@ts-nocheck`, or delete assertions to turn a red gate green.
- **No Meta-State Bloat:** Keep `.poteto/HANDOFF.md` within 100 lines and `.poteto/INVARIANTS.md` within 30 lines.

## 5. One-Command CLI Launch & Hourly Execution Modes

- **One-Command Launcher (`run.sh`)**: Auto-bootstraps `.poteto/` from `--goal` and runs fresh sessions (`agy -p --mode auto --print-timeout 50m` or `pi -p --no-session`) continuously (`--every 0`) or hourly (`--every 3600`):
  - Direct from public GitHub (no GitHub login needed): `curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | bash -s -- --goal "<goal>" --every 3600`
  - With `pi-agent`: add `--engine pi` (and optional `--provider` / `--model` / `--effort`)
  - Local: `~/.gemini/config/skills/poteto-longrun/run.sh --goal "<goal>" --every 3600`
- **Antigravity Native Hourly Automation:** Schedule a fresh conversation every hour (`CRON_TZ=Asia/Shanghai 0 * * * *`) via Antigravity's built-in Scheduled Automations (`agentapi new-conversation`). See [ui_handoff_sop.md](./references/ui_handoff_sop.md) for the exact automation config and cold-start prompt.
- **Direct Outer-Loop Runner:**
  - Continuous rotation: `./.poteto/rotate_loop.sh`
  - Single-tick hourly cron: `./.poteto/rotate_loop.sh --once`
  - Supported engines: `agy`, `pi` (`pi-agent`), `antigravity` (native `ConversationService`), `grok`, `claude`, `codex`, `custom`.
- **Anti-Hallucination Audit:** See [evidence_rubric.md](./references/evidence_rubric.md).
