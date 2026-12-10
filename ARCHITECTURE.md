# Poteto Long-Run Architecture (v3)

This document is the structural contract for `poteto-longrun` (Chinese design walkthrough: [ARCHITECTURE.zh-CN.md](./ARCHITECTURE.zh-CN.md)).
Every tracked file in this repository must map 1-to-1 to a registered Node ID below.
Run `python3 scripts/poteto_runner.py --check-arch` to verify bijection before committing.

## 1. System Topology & Trust Boundary

```mermaid
flowchart LR
    OP["Operator / Cron / Hourly"] --> A1["[A1] run.sh\nThin Bootstrap Shell"]

    subgraph CONTROL["Immutable Control Plane ($POTETO_SKILL_HOME, Out-of-Repo)"]
        direction TB
        G0["[G0] ARCHITECTURE.md\nBijective Contract"]
        A2["[A2] poteto_runner.py\nA2.1 Lock & Crash Reconciler\nA2.2 Round-0 Plan Validator\nA2.3 Process-Group & NDJSON View\nA2.4 5-Class Taxonomy & Watchdog\nA2.5 Embedded State Compactor"]
        A3["[A3] verify_gate.sh\nImmutable External Referee"]
        A4["[A4] init_workspace.sh\nData-Only Scaffolder"]
    end

    subgraph TARGET["Mutable Target Git Repo"]
        direction TB
        E0["[E0] Ephemeral Worker CLI\nagy / pi / claude / codex"]
        S0["[S0] .poteto/ Git SSOT\nSPEC, INVARIANTS, HANDOFF\nTASKS.json, decisions.tsv\ngate.env, immutable.sha256"]
        S1["[S1] .poteto/runs/ (gitignored)\nrunner.lock, control.json\nSTATUS.json, raw logs"]
    end

    A1 -->|"exec stdin=/dev/null"| A2
    A2 -.->|"--check-arch"| G0
    A2 -->|"scaffold & seal"| A4
    A4 -->|"data templates only"| S0
    A2 -->|"Popen start_new_session"| E0
    E0 -->|"stream-json NDJSON"| A2
    E0 -->|"atomic commit"| S0
    A2 <-->|"flock + atomic JSON"| S1
    A2 -->|"verify locked hashes first"| A3
    A3 -->|"read-only audit"| S0
```

## 2. Single-Round Execution & 5-Class Failure State Machine

```mermaid
flowchart TD
    S(["Start Tick"]) --> L["[A2.1] Acquire flock runner.lock\n& Reconcile Crash State"]
    L -->|"No TASKS.json"| R0["[A2.2] Round-0 Planner\n+ Plan Validator Gate"]
    R0 -->|"Valid Plan Sealed"| PICK["Pick Next Unblocked Pending Task"]
    L -->|"TASKS.json Exists"| PICK

    PICK -->|"Queue Empty"| FIN["Final Milestone Gate & Summary"]
    PICK -->|"Task Selected"| SUP["[A2.3] Spawn Fresh Worker (Zero History)\n+ Live NDJSON Projection + STATUS.json"]

    SUP -->|"SIGINT / SIGTERM"| F1["OPERATOR_INTERRUPT\nKill pgid -> Rollback -> 0 Penalty -> Exit 130"]
    SUP -->|"Structured Auth/Perm Error"| F2["CONFIG_FATAL\nKill pgid -> Rollback -> Fail-Fast Exit 3"]
    SUP -->|"Stream Stall / Timeout"| F3["INFRA_TRANSIENT\nRollback -> infra_retries++ (0 logic attempts)"]
    SUP -->|"status == needs_human"| ESC["Clean Tree -> Commit BLOCKED.md\nSkip Dependents -> Next Task"]
    SUP -->|"Normal Exit"| GATE["[A3] External Referee (verify_gate.sh)"]

    GATE -->|"Exit 42"| F4["TAMPER_42\nHard Rollback -> Block Task"]
    GATE -->|"Exit 1"| F5["LOGIC_GATE_FAIL\nRollback -> last_error_excerpt\nThrashing / Max Attempts Breaker"]
    GATE -->|"Exit 0"| OK["[A2.5] Commit Verified -> Compact Archive\nPeriodic Milestone Gate"]

    F3 --> PICK
    F4 --> PICK
    F5 --> PICK
    ESC --> PICK
    OK -->|"--every N wait / next tick"| PICK
```

## Component Registry (Bijective Source of Truth)

<!-- ARCH_REGISTRY_START -->
| Node ID | Tracked Path | Owner Role & Hard Boundary |
| --- | --- | --- |
| `[G0]` | `ARCHITECTURE.md` | Structural contract and bijective registry verified by `--check-arch`. |
| `[G0]` | `ARCHITECTURE.zh-CN.md` | Chinese architecture & verifier traceability walkthrough mapped to user design intent. |
| `[A1]` | `run.sh` | Thin bootstrap shell (~36 LOC): atomic HTTPS clone/sync of skill cache, then `exec python3 -B -u scripts/poteto_runner.py "$@" </dev/null`. Zero business logic. |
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

## Traceability Rules

1. Update `ARCHITECTURE.md` (and `ARCHITECTURE.zh-CN.md`) in the same commit as any structural addition, removal, or boundary change.
2. Prefix structural commits and `decisions.tsv` entries with the affected Node ID (for example, `fix(A2.4): ...`).
3. Verify bijection with `python3 scripts/poteto_runner.py --check-arch`.
