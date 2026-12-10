# Poteto Long-Run Architecture (v3)

This document is the structural contract for `poteto-longrun`.
Every tracked executable script, template, and doc in this repository must map 1-to-1 to a registered Node ID below.
Run `python3 scripts/poteto_runner.py --check-arch` to verify architecture-to-code bijection before committing.

## Global Architecture Diagram

```mermaid
flowchart TD
    USER["Operator / Cron / Hourly Trigger"] --> A1["[A1] run.sh (Thin Bootstrap Shell)"]
    A1 -->|"exec with stdin=/dev/null"| A2["[A2] scripts/poteto_runner.py (Out-of-Repo Orchestrator)"]

    subgraph ORCH["[A2] Single-Core Orchestrator (Pure Python stdlib, runs from SKILL_HOME)"]
        A2_1["[A2.1] Lock, Control State & Crash Reconciler"]
        A2_2["[A2.2] Round-0 Plan Validator"]
        A2_3["[A2.3] Process-Group Supervisor & NDJSON Projector"]
        A2_4["[A2.4] 5-Class Failure Taxonomy & Active Watchdog"]
        A2_5["[A2.5] Embedded State Compactor"]
    end

    A2 --> A2_1
    A2_1 <-->|"flock runner.lock + atomic control.json"| S1["[S1] .poteto/runs/ (runner.lock, control.json, STATUS.json, logs)"]
    A2_1 -->|"init if missing"| A4["[A4] scripts/init_workspace.sh (Data-Only Scaffolder)"]
    A4 -->|"scaffold data + seal SHA-256"| S0["[S0] Target Repo .poteto/ (Data-Only Git SSOT)"]

    A2_1 -->|"no TASKS.json"| A2_2
    A2_2 -->|"validate DAG, acceptance_cmd, target_files, black-box gate.env"| S0

    A2_1 -->|"pick next unblocked task"| A2_3
    A2_3 -->|"Popen start_new_session stdin=DEVNULL"| E0["[E0] Ephemeral Worker CLI (agy / pi / claude / codex)"]
    E0 -->|"NDJSON stream-json / stdout"| A2_3
    A2_3 -->|"live timeline + ERROR/WAIT"| USER
    A2_3 -->|"atomic STATUS.json"| S1
    A2_3 -->|"SIGINT / fatal / stall"| A2_4

    A2_4 -->|"OPERATOR_INTERRUPT (0 penalty)"| RB["Wait Child Exit -> Git Reset"]
    A2_4 -->|"CONFIG_FATAL (fail-fast)"| USER
    A2_4 -->|"INFRA_TRANSIENT (bounded infra_retries)"| A2_3
    A2_4 -->|"worker exit -> verify"| A3["[A3] scripts/verify_gate.sh (Out-of-Repo External Referee)"]

    A3 -->|"verify SHA-256 & TASKS invariants before sourcing gate.env"| S0
    A3 -->|"exit 42 TAMPER / exit 1 LOGIC_FAIL"| A2_4
    A3 -->|"exit 0 PASS"| A2_5
    A2_5 -->|"archive done tasks -> O(1) SSOT"| S0
    A2_5 -->|"wall-clock --every / next tick"| A2_1
```

## Component Registry (Bijective Source of Truth)

<!-- ARCH_REGISTRY_START -->
| Node ID | Tracked Path | Owner Role & Hard Boundary |
| --- | --- | --- |
| `[G0]` | `ARCHITECTURE.md` | Structural contract and bijective registry verified by `--check-arch`. |
| `[A1]` | `run.sh` | Thin bootstrap shell (~45 LOC): atomic HTTPS clone/sync of skill cache, then `exec python3 scripts/poteto_runner.py "$@" </dev/null`. Zero business logic. |
| `[A2]` | `scripts/poteto_runner.py` | Out-of-repo single-core orchestrator (Python stdlib): `[A2.1]` lock/control/recovery, `[A2.2]` Round-0 plan validator, `[A2.3]` process-group & NDJSON live projector, `[A2.4]` 5-class failure taxonomy & watchdog, `[A2.5]` embedded state compactor, and `--check-arch`. |
| `[A3]` | `scripts/verify_gate.sh` | Out-of-repo immutable external referee: verifies locked SHA-256 and immutable `TASKS.json` fields BEFORE sourcing `gate.env`, checks line caps, diff skip-guard, `acceptance_cmd`, and Fast/Milestone gates. |
| `[A4]` | `scripts/init_workspace.sh` | Idempotent data-only workspace scaffolder: writes `.poteto/` data templates, updates `.gitignore`, fails on missing protected paths, and seals `.poteto/immutable.sha256`. Never copies runner scripts into target repo. |
| `[S0]` | `SKILL.md` | Agent cold-load, single-task execution, escalation, and node-traceability protocol. |
| `[S0]` | `README.md` | Human quickstart and one-line public launch entry. |
| `[S0]` | `references/ui_handoff_sop.md` | On-demand Antigravity native hourly automation and UI finite-window SOP. |
| `[S0]` | `templates/SPEC.md` | Protected project specification template with embedded Architecture Map. |
| `[S0]` | `templates/INVARIANTS.md` | Hard constraints template (enforced max 30 lines). |
| `[S0]` | `templates/HANDOFF.md` | Overwrite-only cross-session handoff template (enforced max 100 lines). |
| `[S0]` | `templates/TASKS.json` | Atomic task DAG queue template (`arch_nodes`, `target_files`, `infra_retries`, `last_error_excerpt`). |
| `[S0]` | `templates/decisions.tsv` | Append-only 5-column decision trail template tracing decisions to architecture nodes and artifacts. |
| `[S0]` | `.gitignore` | Repository hygiene ignore rules (`__pycache__/`, `*.pyc`, `.DS_Store`). |
<!-- ARCH_REGISTRY_END -->

## Runtime State Ownership (`[S1]` inside target repo `.poteto/runs/`, gitignored)

| File | Sole Writer | Locking / Atomicity | Responsibility |
| --- | --- | --- | --- |
| `runner.lock` | `[A2.1]` startup | `fcntl.flock(LOCK_EX \| LOCK_NB)`, never `os.replace`'d | Mutual exclusion across overlapping hourly ticks |
| `control.json` | `[A2.1]` main loop | `NamedTemporaryFile` + `os.replace` | `in_flight_baseline`, `worker_pgid`, `milestone_counter`, `current_task_id` |
| `STATUS.json` | `[A2.3]` projector | `NamedTemporaryFile` + `os.replace` | Live read-only telemetry (`task_id`, `step_count`, `active_action`, `ctx_tokens`, `cache_hit_pct`) |
| `rN_T-XXX_*.log` | `[A2.3]` / `[A3]` | Write-once per round | Raw NDJSON worker stream and deterministic gate logs |

## Failure Taxonomy (`[A2.4]`)

| Class | Trigger | Rollback | Attempts / Circuit Break |
| --- | --- | --- | --- |
| `OPERATOR_INTERRUPT` | `SIGINT` / `SIGTERM` (`rc=130/143`) | Kill worker pgid -> wait -> clean rollback | 0 penalty; exit `130` ready to resume |
| `CONFIG_FATAL` | Structured `result.error` auth/permission denial or missing CLI | Kill worker pgid -> wait -> clean rollback | Fail-fast exit `3` (never spins retries) |
| `INFRA_TRANSIENT` | Stream idle stall / transport EOF / timeout | Kill worker pgid -> wait -> clean rollback | Increments `infra_retries` (bounded max 3), 0 logic `attempts` |
| `LOGIC_GATE_FAIL` | `verify_gate.sh` exit `1` | Clean rollback + capture `last_error_excerpt` | Increments `attempts`; blocks on thrashing or `max_attempts` |
| `TAMPER_42` | `verify_gate.sh` or external hash check exit `42` | Immediate hard rollback | Immediate `blocked` circuit break |

## Traceability Rules

1. Update `ARCHITECTURE.md` in the same commit as any structural addition, removal, or boundary change.
2. Prefix structural commits and `decisions.tsv` entries with the affected Node ID (for example, `fix(A2.4): ...`).
3. Verify bijection with `python3 scripts/poteto_runner.py --check-arch`.
