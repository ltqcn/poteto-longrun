#!/usr/bin/env bash
set -euo pipefail

# Single-command launcher for poteto-longrun.
# Works locally OR anonymously from public GitHub (no GitHub login required):
#   curl -fsSL https://raw.githubusercontent.com/ltqcn/poteto-longrun/main/run.sh | \
#     bash -s -- --goal "Build and test feature X" --every 3600

export PATH="$HOME/.local/bin:$PATH"

POTETO_REPO_URL="${POTETO_REPO_URL:-https://github.com/ltqcn/poteto-longrun.git}"
POTETO_SKILL_HOME="${POTETO_SKILL_HOME:-$HOME/.gemini/config/skills/poteto-longrun}"

TARGET_REPO="$(pwd)"
GOAL=""
EVERY="${INTERVAL_SEC:-0}"
MAX_ROUNDS="${MAX_ROUNDS:-50}"
AGENT_ENGINE="${AGENT_ENGINE:-agy}"
AGY_MODE="${AGY_MODE:-auto}"
AGY_YOLO="${AGY_YOLO:-true}"
AGY_MODEL="${AGY_MODEL:-}"
AGY_EFFORT="${AGY_EFFORT:-}"
AGY_TIMEOUT="${AGY_TIMEOUT:-50m}"
PI_PROVIDER="${PI_PROVIDER:-}"
CUSTOM_AGENT_CMD="${CUSTOM_AGENT_CMD:-}"
ONCE_MODE="false"
SYNC_SKILL="true"

usage() {
  cat <<'EOF'
Usage: run.sh [options]

Options:
  --goal <text>        Goal for auto-bootstrapping .poteto/ if not initialized yet
  --repo <path>        Target repository directory (default: current directory)
  --every <seconds>    Wall-clock interval between rounds (e.g. 3600 for hourly; default: 0 = continuous)
  --max-rounds <N>     Maximum task rounds to run (default: 50)
  --once               Run at most one task round and exit
  --engine <name>      Agent engine: agy | pi | antigravity | claude | codex | grok | custom (default: agy)
  --provider <name>    Provider passed to pi (e.g. anthropic, openai, google)
  --model <slug>       Model slug passed to agy or pi
  --effort <level>     Reasoning/thinking effort passed to agy (--effort) or pi (--thinking)
  --timeout <dur>      Per-round agy --print-timeout (default: 50m)
  --safe-mode          Use agy --mode auto instead of --dangerously-skip-permissions (personal accounts only)
  --yolo               Explicitly pass --dangerously-skip-permissions to agy (default for unattended runs)
  --no-sync            Skip git pull on local poteto-longrun skill cache
  -h, --help           Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --goal)       GOAL="$2"; shift 2 ;;
    --repo)       TARGET_REPO="$2"; shift 2 ;;
    --every)      EVERY="$2"; shift 2 ;;
    --max-rounds) MAX_ROUNDS="$2"; shift 2 ;;
    --once)       ONCE_MODE="true"; shift ;;
    --engine)     AGENT_ENGINE="$2"; shift 2 ;;
    --provider)   PI_PROVIDER="$2"; shift 2 ;;
    --model)      AGY_MODEL="$2"; shift 2 ;;
    --effort)     AGY_EFFORT="$2"; shift 2 ;;
    --timeout)    AGY_TIMEOUT="$2"; shift 2 ;;
    --safe-mode)  AGY_YOLO="false"; shift ;;
    --yolo)       AGY_YOLO="true"; shift ;;
    --no-sync)    SYNC_SKILL="false"; shift ;;
    -h|--help)    usage; exit 0 ;;
    *) echo "[RUN ERROR] Unknown argument: $1" >&2; usage >&2; exit 1 ;;
  esac
done

# 1. Ensure poteto-longrun skill package is installed locally (self-bootstrap from GitHub)
if [ ! -f "$POTETO_SKILL_HOME/scripts/init_workspace.sh" ]; then
  echo "[BOOTSTRAP] Cloning poteto-longrun from $POTETO_REPO_URL -> $POTETO_SKILL_HOME ..."
  mkdir -p "$(dirname "$POTETO_SKILL_HOME")"
  git clone "$POTETO_REPO_URL" "$POTETO_SKILL_HOME"
  chmod +x "$POTETO_SKILL_HOME/run.sh" "$POTETO_SKILL_HOME/scripts/"*.sh "$POTETO_SKILL_HOME/scripts/"*.py
elif [ "$SYNC_SKILL" = "true" ] && [ -d "$POTETO_SKILL_HOME/.git" ]; then
  git -C "$POTETO_SKILL_HOME" pull --ff-only --quiet 2>/dev/null || true
fi

# 2. Verify CLI engine availability
if [ "$AGENT_ENGINE" = "agy" ] && ! command -v agy >/dev/null 2>&1; then
  echo "[ERROR] Antigravity CLI (agy) not found in PATH or ~/.local/bin." >&2
  echo "Install it once with:" >&2
  echo "  curl -fsSL https://antigravity.google/cli/install.sh | bash" >&2
  echo "Then authenticate once by running: agy" >&2
  exit 1
fi
if { [ "$AGENT_ENGINE" = "pi" ] || [ "$AGENT_ENGINE" = "pi-agent" ]; } && ! command -v pi >/dev/null 2>&1; then
  echo "[ERROR] pi-agent CLI (pi) not found in PATH." >&2
  echo "Install it with: npm install -g @mariozechner/pi-coding-agent" >&2
  exit 1
fi

# 3. Resolve target directory and initialize git if needed
mkdir -p "$TARGET_REPO"
TARGET_REPO="$(cd "$TARGET_REPO" && pwd)"
cd "$TARGET_REPO"

if [ ! -d "$TARGET_REPO/.git" ]; then
  if [ -z "$GOAL" ]; then
    echo "[ERROR] $TARGET_REPO is not a git repository. Pass --goal \"...\" to auto-initialize it." >&2
    exit 1
  fi
  echo "[INIT] Initializing git repository in $TARGET_REPO ..."
  git init -q
  if [ -z "$(ls -A "$TARGET_REPO" | grep -v '^\.git$' || true)" ]; then
    touch "$TARGET_REPO/.gitkeep"
  fi
  git add -A
  git commit -q -m "chore: initial baseline commit"
fi

# 4. Auto-bootstrap .poteto/ contract via Round #0 if not initialized yet
if [ ! -f "$TARGET_REPO/.poteto/TASKS.json" ]; then
  if [ -z "$GOAL" ]; then
    echo "[ERROR] .poteto/TASKS.json not found in $TARGET_REPO. Pass --goal \"...\" to bootstrap tasks automatically." >&2
    exit 1
  fi

  bash "$POTETO_SKILL_HOME/scripts/init_workspace.sh" "$TARGET_REPO"

  PLAN_PROMPT="$(mktemp /tmp/poteto_plan.XXXXXX)"
  trap 'rm -f "$PLAN_PROMPT"' EXIT
  trap 'rm -f "$PLAN_PROMPT"; rm -rf "$TARGET_REPO/.poteto"; echo "[STOPPED] Round #0 interrupted; cleaned partial .poteto/." >&2; exit 130' INT TERM

  cat > "$PLAN_PROMPT" <<EOF
You are Round #0 (bootstrap planner) for poteto-longrun in repository: $TARGET_REPO.
Inspect the codebase and populate the initial planning contract for the goal below, then exit cleanly.

=== GOAL ===
$GOAL

=== REQUIRED ACTIONS ===
1. Fill .poteto/SPEC.md with the concrete end-state deliverable, non-goals, and acceptance criteria.
2. Fill .poteto/INVARIANTS.md with hard constraints (max 30 lines).
3. Decompose the goal into small, verifiable atomic tasks inside .poteto/TASKS.json (preserve top-level "version", "protected_paths", "completed_ids", and set realistic "acceptance_cmd" per task).
4. Configure real FAST_GATE_CMD and MILESTONE_GATE_CMD inside .poteto/gate.env suitable for this repository. Keep gate.env black-box (run test suites and CLI/file checks rather than importing unimplemented internal Python/code field names that could drift across tasks).
5. Do NOT implement product features yet. Only edit .poteto/SPEC.md, .poteto/INVARIANTS.md, .poteto/TASKS.json, and .poteto/gate.env, then EXIT.
EOF

  echo "[BOOTSTRAP] Running Round #0 planner with engine=$AGENT_ENGINE (live stream -> terminal) ..."
  PLAN_LOG="$TARGET_REPO/.poteto/runs/round0_plan_$(date -u +%Y%m%dT%H%M%SZ).log"
  STREAM_VIEW="$TARGET_REPO/.poteto/stream_view.py"
  PLAN_RC=0
  set +e
  case "$AGENT_ENGINE" in
    agy)
      AGY_ARGS=(-p "$(cat "$PLAN_PROMPT")" --print-timeout "$AGY_TIMEOUT" --output-format stream-json)
      if [ "$AGY_YOLO" = "true" ]; then
        AGY_ARGS+=(--dangerously-skip-permissions)
      else
        AGY_ARGS+=(--mode "$AGY_MODE")
      fi
      [ -n "$AGY_MODEL" ] && AGY_ARGS+=(--model "$AGY_MODEL")
      [ -n "$AGY_EFFORT" ] && AGY_ARGS+=(--effort "$AGY_EFFORT")
      agy "${AGY_ARGS[@]}" 2>&1 | python3 -u "$STREAM_VIEW" --task-id "ROUND-0" --task-title "Bootstrap planner" --raw-log "$PLAN_LOG" --status-file "$TARGET_REPO/.poteto/runs/STATUS.json"
      ;;
    pi|pi-agent)
      PI_ARGS=(-p --no-session)
      [ -n "$PI_PROVIDER" ] && PI_ARGS+=(--provider "$PI_PROVIDER")
      [ -n "$AGY_MODEL" ] && PI_ARGS+=(--model "$AGY_MODEL")
      [ -n "$AGY_EFFORT" ] && PI_ARGS+=(--thinking "$AGY_EFFORT")
      PI_ARGS+=("$(cat "$PLAN_PROMPT")")
      pi "${PI_ARGS[@]}" 2>&1 | python3 -u "$STREAM_VIEW" --task-id "ROUND-0" --task-title "Bootstrap planner" --raw-log "$PLAN_LOG" --status-file "$TARGET_REPO/.poteto/runs/STATUS.json"
      ;;
    custom)
      bash -c "$CUSTOM_AGENT_CMD \"$PLAN_PROMPT\"" 2>&1 | python3 -u "$STREAM_VIEW" --task-id "ROUND-0" --task-title "Bootstrap planner" --raw-log "$PLAN_LOG" --status-file "$TARGET_REPO/.poteto/runs/STATUS.json"
      ;;
    claude)
      claude -p "$(cat "$PLAN_PROMPT")" 2>&1 | python3 -u "$STREAM_VIEW" --task-id "ROUND-0" --task-title "Bootstrap planner" --raw-log "$PLAN_LOG" --status-file "$TARGET_REPO/.poteto/runs/STATUS.json"
      ;;
    codex)
      codex exec "$(cat "$PLAN_PROMPT")" 2>&1 | python3 -u "$STREAM_VIEW" --task-id "ROUND-0" --task-title "Bootstrap planner" --raw-log "$PLAN_LOG" --status-file "$TARGET_REPO/.poteto/runs/STATUS.json"
      ;;
    grok)
      grok -p "$(cat "$PLAN_PROMPT")" 2>&1 | python3 -u "$STREAM_VIEW" --task-id "ROUND-0" --task-title "Bootstrap planner" --raw-log "$PLAN_LOG" --status-file "$TARGET_REPO/.poteto/runs/STATUS.json"
      ;;
    *)
      echo "[ERROR] Round #0 auto-bootstrap supports agy|pi|claude|codex|grok|custom (got: $AGENT_ENGINE)" >&2
      exit 1
      ;;
  esac
  PLAN_RC=$?
  set -e

  rm -f "$PLAN_PROMPT"
  trap - INT TERM EXIT

  # Verify Round #0 actually customized TASKS.json (catch silent permission auto-denies)
  if [ "$PLAN_RC" -ne 0 ] || cmp -s "$TARGET_REPO/.poteto/TASKS.json" "$POTETO_SKILL_HOME/templates/TASKS.json" || grep -qiE "auto-denied|no output produced" "$PLAN_LOG" 2>/dev/null; then
    echo "[BOOTSTRAP ERROR] Round #0 planner failed to populate .poteto/TASKS.json. Log ($PLAN_LOG):" >&2
    tail -n 20 "$PLAN_LOG" >&2 || true
    rm -rf "$TARGET_REPO/.poteto"
    exit 1
  fi

  # Lock protected file hashes after Round #0 planning and commit cleanly
  bash "$POTETO_SKILL_HOME/scripts/init_workspace.sh" "$TARGET_REPO"
  git add .poteto .gitignore
  git commit -q -m "chore(poteto): bootstrap long-run spec and task queue"
  echo "[BOOTSTRAP] Round #0 complete. Starting continuous outer-loop execution..."
fi

# 5. Launch deterministic outer-loop rotation
export AGENT_ENGINE AGY_MODE AGY_YOLO AGY_MODEL AGY_EFFORT AGY_TIMEOUT PI_PROVIDER CUSTOM_AGENT_CMD
export PI_MODEL="$AGY_MODEL" PI_THINKING="$AGY_EFFORT"
export MAX_ROUNDS INTERVAL_SEC="$EVERY"
if [ "$ONCE_MODE" = "true" ]; then
  exec bash "$TARGET_REPO/.poteto/rotate_loop.sh" --once
else
  exec bash "$TARGET_REPO/.poteto/rotate_loop.sh"
fi
