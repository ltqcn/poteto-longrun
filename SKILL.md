---
name: poteto-longrun
description: Long-running autonomous engineering protocol built on Compute-State Decoupling, Filesystem-as-SSOT, and Architecture-as-Contract. Use for multi-hour or hourly scheduled builds, migrations, and refactors across fresh zero-history sessions in Google Antigravity (`agy`, native automations, `ConversationService`) and compatible CLI engines (`pi`, `claude`, `codex`).
---

# Poteto Long-Run Protocol (v3)

Git commits, `.poteto/` state files, and runnable artifacts are the only persistent memory. Every agent session is ephemeral compute that completes one atomic unit and exits before context compaction.

See [ARCHITECTURE.md](./ARCHITECTURE.md) for the component registry (`--check-arch`) and failure taxonomy.

## 1. Cold-Start Session Contract (One Atomic Unit Only)

1. **Cold Load (`O(1)` Working Set):** Read only `.poteto/SPEC.md`, `.poteto/INVARIANTS.md`, `.poteto/HANDOFF.md`, the last 20 lines of `.poteto/decisions.tsv`, and the assigned task in `.poteto/TASKS.json` (including `last_error_excerpt` if `attempts > 0`). Never scan `.poteto/runs/` or `.poteto/TASKS.archive.json`.
2. **Execute & Prove Against Real Artifacts:** Implement only the assigned task. Prove behavior by running the real binary, API, test, or file probe (not static reading). Leave no orphan dev servers or occupied ports.
3. **Architecture Traceability:** Every structural change must map to a Node ID in `.poteto/SPEC.md` (Architecture Map) and cite that Node ID in `.poteto/decisions.tsv` and the commit message.
4. **Commit & Overwrite State:**
   - Set the assigned task's `status` to `"done"` in `.poteto/TASKS.json`.
   - Append 1 concise 5-column TSV row to `.poteto/decisions.tsv`.
   - Overwrite `.poteto/HANDOFF.md` (<=100 lines) with the verified commit SHA, non-obvious gotchas, and the first action for the next session.
   - Make one atomic `git commit` leaving `git status` clean, then exit.

## 2. Human Escalation (Legal Exit)

If blocked by missing secrets, ambiguous semantics, destructive migrations, or external outages:
1. Never fabricate mocks, skip assertions, or guess credentials.
2. Write `.poteto/BLOCKED.md` (Task ID, Exact Blocker, Options Considered, Required Human Decision).
3. Set the task's `status` to `"needs_human"` in `.poteto/TASKS.json` and exit cleanly.

## 3. Launch & Verification

- **One-Command CLI (`run.sh`):**
  - `curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | bash -s -- --goal "<goal>" --every 3600`
  - Add `--engine pi` for `pi-agent`, `--once` for single-tick cron, `--check-arch` for architecture bijection check.
- **Manual Referee Check:** `bash ~/.gemini/config/skills/poteto-longrun/scripts/verify_gate.sh --mode fast --task-id <T-XXX> --baseline <PREV_SHA>`
- **Antigravity Native Hourly Automation / UI Handoff:** See [references/ui_handoff_sop.md](./references/ui_handoff_sop.md).
