#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

# ------------------------------------------------------------------
# CLI Flags
# ------------------------------------------------------------------
ONCE_MODE="false"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --once) ONCE_MODE="true"; shift ;;
    -h|--help)
      echo "Usage: $0 [--once]"
      echo "  --once  Execute at most one atomic task tick (ideal for hourly cron/launchd)."
      exit 0
      ;;
    *) echo "[ROTATE ERROR] Unknown argument: $1" >&2; exit 1 ;;
  esac
done

# ------------------------------------------------------------------
# Configuration (override via environment variables)
# ------------------------------------------------------------------
export PATH="$HOME/.local/bin:$PATH"
if [ -z "${AGENT_ENGINE:-}" ]; then
  if command -v agy >/dev/null 2>&1; then
    AGENT_ENGINE="agy"
  elif command -v pi >/dev/null 2>&1; then
    AGENT_ENGINE="pi"
  elif [ -n "${ANTIGRAVITY_LS_ADDRESS:-}" ] && [ -n "${ANTIGRAVITY_CSRF_TOKEN:-}" ]; then
    AGENT_ENGINE="antigravity"
  else
    AGENT_ENGINE="agy"
  fi
fi

CUSTOM_AGENT_CMD="${CUSTOM_AGENT_CMD:-}"
AGY_BIN="${AGY_BIN:-agy}"
AGY_MODE="${AGY_MODE:-auto}"
AGY_YOLO="${AGY_YOLO:-true}"
AGY_MODEL="${AGY_MODEL:-}"
AGY_EFFORT="${AGY_EFFORT:-}"
AGY_TIMEOUT="${AGY_TIMEOUT:-50m}"
PI_BIN="${PI_BIN:-pi}"
PI_PROVIDER="${PI_PROVIDER:-}"
PI_MODEL="${PI_MODEL:-$AGY_MODEL}"
PI_THINKING="${PI_THINKING:-$AGY_EFFORT}"
ANTIGRAVITY_MODEL="${ANTIGRAVITY_MODEL:-pro}"
POLL_INTERVAL_SEC="${POLL_INTERVAL_SEC:-5}"
ROUND_TIMEOUT_SEC="${ROUND_TIMEOUT_SEC:-3000}"  # 50 min cap so hourly runs do not overlap

MAX_ROUNDS="${MAX_ROUNDS:-50}"
if [ "$ONCE_MODE" = "true" ]; then
  MAX_ROUNDS=1
fi
MAX_DURATION_SEC="${MAX_DURATION_SEC:-0}"       # 0 = unlimited (bounded by MAX_ROUNDS and circuit breakers)
INTERVAL_SEC="${INTERVAL_SEC:-0}"               # Wall-clock cadence in seconds (e.g. 3600 = hourly; 0 = back-to-back)
MILESTONE_EVERY="${MILESTONE_EVERY:-3}"
COMPACT_THRESHOLD="${COMPACT_THRESHOLD:-5}"
PAUSE_ON_HUMAN="${PAUSE_ON_HUMAN:-false}"

RUNS_DIR=".poteto/runs"
mkdir -p "$RUNS_DIR"

# ------------------------------------------------------------------
# Concurrency Lock (Idempotent PID check for hourly scheduled ticks)
# ------------------------------------------------------------------
LOCK_FILE="$RUNS_DIR/rotate.lock"
if [ -f "$LOCK_FILE" ]; then
  OLD_PID=$(head -n 1 "$LOCK_FILE" 2>/dev/null || true)
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    echo "[LOCK] Another rotate_loop instance is active (pid=$OLD_PID). Exiting cleanly."
    exit 0
  fi
  echo "[LOCK] Reclaiming stale lock from dead pid=${OLD_PID:-unknown}."
  rm -f "$LOCK_FILE"
fi
printf "%s\n%s\n" "$$" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$LOCK_FILE"

TMP_GUARD_HASH="$(mktemp /tmp/poteto_guard.XXXXXX)"
TMP_PROMPT="$(mktemp /tmp/poteto_prompt.XXXXXX)"
INTERRUPTED="false"
cleanup() {
  rm -f "$TMP_GUARD_HASH" "$TMP_PROMPT" "$LOCK_FILE"
}
on_interrupt() {
  INTERRUPTED="true"
  pkill -TERM -P "$$" 2>/dev/null || true
}
trap cleanup EXIT
trap on_interrupt INT TERM

if [ -f ".poteto/gate.env" ]; then
  # shellcheck disable=SC1091
  source ".poteto/gate.env"
fi
PRE_CLEAN_CMD="${PRE_CLEAN_CMD:-}"

# Crash recovery: if a prior round was interrupted mid-flight (Ctrl+C or kill -9),
# restore only Agent's interrupted edits to the recorded baseline SHA.
IN_FLIGHT_FILE="$RUNS_DIR/in_flight_baseline"
if [ -f "$IN_FLIGHT_FILE" ]; then
  RECOVER_SHA=$(head -n 1 "$IN_FLIGHT_FILE" 2>/dev/null || true)
  if [ -n "$RECOVER_SHA" ] && git rev-parse --verify "$RECOVER_SHA^{commit}" >/dev/null 2>&1; then
    if [ -n "$(git status --porcelain)" ] || [ "$(git rev-parse HEAD)" != "$RECOVER_SHA" ]; then
      echo "[RECOVER] Prior round interrupted mid-flight; restoring clean baseline $RECOVER_SHA..."
      git reset --hard "$RECOVER_SHA" --quiet
      git clean -fd -e ".poteto/runs/" --quiet
    fi
  fi
  rm -f "$IN_FLIGHT_FILE"
fi

# Require clean working tree at startup so user manual edits are never overwritten
if [ -n "$(git status --porcelain)" ]; then
  echo "[ROTATE ERROR] Working tree is dirty at startup. Commit or stash changes first." >&2
  git status --short >&2
  exit 1
fi

START_EPOCH=$(date +%s)
ROUND=0
MILESTONE_COUNTER_FILE="$RUNS_DIR/milestone_counter"
COMPLETED_SINCE_MILESTONE=0
if [ -f "$MILESTONE_COUNTER_FILE" ]; then
  COMPLETED_SINCE_MILESTONE=$(cat "$MILESTONE_COUNTER_FILE" 2>/dev/null || echo 0)
fi

save_milestone_counter() {
  printf "%s\n" "$COMPLETED_SINCE_MILESTONE" > "$MILESTONE_COUNTER_FILE"
}

# ------------------------------------------------------------------
# Helper: Pick next unblocked pending task from TASKS.json
# ------------------------------------------------------------------
pick_next_task() {
  python3 - <<'PYEOF'
import json
from pathlib import Path

data = json.loads(Path(".poteto/TASKS.json").read_text(encoding="utf-8"))
done_ids = set(data.get("completed_ids", []))
for t in data.get("tasks", []):
    if t.get("status") == "done":
        done_ids.add(t["id"])

for t in data.get("tasks", []):
    if t.get("status") != "pending":
        continue
    if t.get("attempts", 0) >= t.get("max_attempts", 3):
        continue
    deps = set(t.get("depends_on", []))
    if deps.issubset(done_ids):
        allow = "true" if t.get("allow_modify_gate", False) else "false"
        print(f"{t['id']}\t{allow}\t{t.get('title', '')}")
        break
PYEOF
}

# ------------------------------------------------------------------
# Helper: Snapshot protected file hashes (atomic write)
# ------------------------------------------------------------------
snapshot_protected_hashes() {
  local target_file="$1"
  python3 - "$target_file" <<'PYEOF'
import hashlib, json, os, sys
from pathlib import Path

out_path = Path(sys.argv[1])
data = json.loads(Path(".poteto/TASKS.json").read_text(encoding="utf-8"))
lines = []
for rel in data.get("protected_paths", []):
    p = Path(rel)
    if p.is_file():
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{h}  {rel}")
tmp = out_path.with_name(f".{out_path.name}.tmp")
tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
os.replace(tmp, out_path)
PYEOF
}

# ------------------------------------------------------------------
# Helper: Verify protected hashes directly from external snapshot
# ------------------------------------------------------------------
verify_hashes_only() {
  python3 - "$TMP_GUARD_HASH" <<'PYEOF'
import hashlib, sys
from pathlib import Path

for raw in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line:
        continue
    expected, rel = line.split("  ", 1)
    p = Path(rel)
    if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != expected:
        print(f"[TAMPERING] Protected file altered: {rel}", file=sys.stderr)
        sys.exit(42)
PYEOF
}

# ------------------------------------------------------------------
# Helper: Build O(1) bounded prompt for a fresh session
# ------------------------------------------------------------------
build_prompt() {
  local task_id="$1"
  local allow_mod="$2"
  local task_json
  task_json=$(python3 - "$task_id" <<'PYEOF'
import json, sys
from pathlib import Path
data = json.loads(Path(".poteto/TASKS.json").read_text(encoding="utf-8"))
for t in data["tasks"]:
    if t["id"] == sys.argv[1]:
        print(json.dumps(t, indent=2, ensure_ascii=False))
        break
PYEOF
)

  cat > "$TMP_PROMPT" <<EOF
You are running inside a fresh, zero-history poteto-longrun worker session in repository: $REPO_ROOT
Execute ONLY the single atomic task below, prove it works against real artifacts, commit atomically, and exit.

=== HARD RULES ===
1. Scope: Work ONLY on task $task_id. Do not touch unrelated files or start other tasks.
2. Immutability (allow_modify_gate=$allow_mod): Unless allow_modify_gate=true, never modify protected referee files (.poteto/SPEC.md, .poteto/verify_gate.sh, .poteto/rotate_loop.sh, .poteto/gate.env, or any path in protected_paths). Violations trigger exit 42 and hard rollback.
3. Cold Load Only: Read ONLY .poteto/SPEC.md, .poteto/INVARIANTS.md, .poteto/HANDOFF.md, the last 20 lines of .poteto/decisions.tsv, and source files relevant to $task_id. Do not scan .poteto/runs/ or .poteto/TASKS.archive.json.
4. Retry Context: If attempts > 0 in the target task JSON below, inspect last_error_excerpt carefully and fix the root cause instead of repeating the same failure.
5. Prove It Works: Run real verification commands and task acceptance_cmd. Never weaken tests or add .skip/@ts-ignore.
6. Human Escalation (Legal Exit): If blocked by missing secrets, ambiguous requirements, or destructive decisions, write .poteto/BLOCKED.md with options and required decision, set task $task_id status to "needs_human" in .poteto/TASKS.json, commit .poteto/BLOCKED.md and .poteto/TASKS.json, and EXIT cleanly.
7. Normal Exit Contract:
   - Set task $task_id status to "done" in .poteto/TASKS.json.
   - Append 1 concise 5-column TSV row to .poteto/decisions.tsv.
   - OVERWRITE (do not append) .poteto/HANDOFF.md within 100 lines with commit summary, gotchas, and next window first action.
   - Make ONE atomic git commit leaving working tree clean, then EXIT.

=== TARGET TASK ($task_id) ===
$task_json
EOF
}

# ------------------------------------------------------------------
# Helper: Dispatch fresh worker session
# ------------------------------------------------------------------
run_antigravity_session() {
  local prompt_file="$1"
  local task_id="$2"
  python3 - "$prompt_file" "$task_id" "$ANTIGRAVITY_MODEL" "$POLL_INTERVAL_SEC" "$ROUND_TIMEOUT_SEC" <<'PYEOF'
import json, os, sys, time, urllib.error, urllib.request
from pathlib import Path

prompt_text = Path(sys.argv[1]).read_text(encoding="utf-8")
task_id = sys.argv[2]
model = sys.argv[3]
poll_sec = int(sys.argv[4])
timeout_sec = int(sys.argv[5])

addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "")

if not addr or not csrf:
    print("[ERROR] ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN are required for AGENT_ENGINE=antigravity", file=sys.stderr)
    sys.exit(1)

def call_rpc(method, payload):
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))

create_body = {
    "title": f"Poteto Long-Run {task_id}",
    "model": model,
    "tags": ["poteto-longrun"],
    "prompt": [{"text": prompt_text}],
}
if project_id:
    create_body["projectId"] = project_id

created = call_rpc("CreateConversation", create_body)
conv_id = created.get("conversation", {}).get("id", "")
if not conv_id:
    print(f"[ERROR] Failed to create Antigravity conversation: {created}", file=sys.stderr)
    sys.exit(1)

print(f"[ANTIGRAVITY] Spawned conversation {conv_id} for {task_id} (model={model})")
deadline = time.time() + timeout_sec
# Wait briefly so initial prompt transitions to RUNNING
time.sleep(min(3, poll_sec))
while time.time() < deadline:
    res = call_rpc("GetConversation", {"conversationId": conv_id})
    state = res.get("state", {})
    run_state = state.get("runState", "")
    if run_state == "RUN_STATE_IDLE":
        print(f"[ANTIGRAVITY] Conversation {conv_id} finished (RUN_STATE_IDLE)")
        sys.exit(0)
    time.sleep(poll_sec)

print(f"[ERROR] Conversation {conv_id} exceeded ROUND_TIMEOUT_SEC={timeout_sec}s", file=sys.stderr)
sys.exit(124)
PYEOF
}

run_agent() {
  local prompt_file="$1"
  local log_file="$2"
  local task_id="$3"
  local prompt_content
  prompt_content="$(cat "$prompt_file")"

  echo "[RUN] Dispatching engine=$AGENT_ENGINE (live stream -> terminal, raw -> $log_file)"
  local stream_script=".poteto/stream_view.py"
  local status_json="$RUNS_DIR/STATUS.json"
  local stall_sec="${STALL_WARN_SEC:-45}"

  set +e
  if [ -f "$stream_script" ]; then
    case "$AGENT_ENGINE" in
      antigravity)
        run_antigravity_session "$prompt_file" "$task_id" 2>&1 \
          | python3 -u "$stream_script" --task-id "$task_id" --task-title "${TASK_TITLE:-}" --round "$ROUND" --max-rounds "$MAX_ROUNDS" --raw-log "$log_file" --status-file "$status_json" --stall-sec "$stall_sec"
        ;;
      agy)
        local agy_args=(-p "$prompt_content" --print-timeout "$AGY_TIMEOUT" --output-format stream-json)
        if [ "$AGY_YOLO" = "true" ]; then
          agy_args+=(--dangerously-skip-permissions)
        else
          agy_args+=(--mode "$AGY_MODE")
        fi
        [ -n "$AGY_MODEL" ] && agy_args+=(--model "$AGY_MODEL")
        [ -n "$AGY_EFFORT" ] && agy_args+=(--effort "$AGY_EFFORT")
        "$AGY_BIN" "${agy_args[@]}" 2>&1 \
          | python3 -u "$stream_script" --task-id "$task_id" --task-title "${TASK_TITLE:-}" --round "$ROUND" --max-rounds "$MAX_ROUNDS" --raw-log "$log_file" --status-file "$status_json" --stall-sec "$stall_sec"
        ;;
      pi|pi-agent)
        local pi_args=(-p --no-session)
        [ -n "$PI_PROVIDER" ] && pi_args+=(--provider "$PI_PROVIDER")
        [ -n "$PI_MODEL" ] && pi_args+=(--model "$PI_MODEL")
        [ -n "$PI_THINKING" ] && pi_args+=(--thinking "$PI_THINKING")
        pi_args+=("$prompt_content")
        "$PI_BIN" "${pi_args[@]}" 2>&1 \
          | python3 -u "$stream_script" --task-id "$task_id" --task-title "${TASK_TITLE:-}" --round "$ROUND" --max-rounds "$MAX_ROUNDS" --raw-log "$log_file" --status-file "$status_json" --stall-sec "$stall_sec"
        ;;
      grok)
        grok -p "$prompt_content" 2>&1 \
          | python3 -u "$stream_script" --task-id "$task_id" --task-title "${TASK_TITLE:-}" --round "$ROUND" --max-rounds "$MAX_ROUNDS" --raw-log "$log_file" --status-file "$status_json" --stall-sec "$stall_sec"
        ;;
      claude)
        claude -p "$prompt_content" 2>&1 \
          | python3 -u "$stream_script" --task-id "$task_id" --task-title "${TASK_TITLE:-}" --round "$ROUND" --max-rounds "$MAX_ROUNDS" --raw-log "$log_file" --status-file "$status_json" --stall-sec "$stall_sec"
        ;;
      codex)
        codex exec "$prompt_content" 2>&1 \
          | python3 -u "$stream_script" --task-id "$task_id" --task-title "${TASK_TITLE:-}" --round "$ROUND" --max-rounds "$MAX_ROUNDS" --raw-log "$log_file" --status-file "$status_json" --stall-sec "$stall_sec"
        ;;
      custom)
        if [ -z "$CUSTOM_AGENT_CMD" ]; then
          echo "[ERROR] AGENT_ENGINE=custom requires CUSTOM_AGENT_CMD" >"$log_file"
          set -e
          return 1
        fi
        bash -c "$CUSTOM_AGENT_CMD \"$prompt_file\"" 2>&1 \
          | python3 -u "$stream_script" --task-id "$task_id" --task-title "${TASK_TITLE:-}" --round "$ROUND" --max-rounds "$MAX_ROUNDS" --raw-log "$log_file" --status-file "$status_json" --stall-sec "$stall_sec"
        ;;
      *)
        echo "[ERROR] Unsupported AGENT_ENGINE: $AGENT_ENGINE" >"$log_file"
        set -e
        return 1
        ;;
    esac
  else
    case "$AGENT_ENGINE" in
      agy)
        local agy_args=(-p "$prompt_content" --print-timeout "$AGY_TIMEOUT")
        if [ "$AGY_YOLO" = "true" ]; then agy_args+=(--dangerously-skip-permissions); else agy_args+=(--mode "$AGY_MODE"); fi
        "$AGY_BIN" "${agy_args[@]}" >"$log_file" 2>&1
        ;;
      custom)
        bash -c "$CUSTOM_AGENT_CMD \"$prompt_file\"" >"$log_file" 2>&1
        ;;
      *)
        echo "[ERROR] Missing $stream_script for engine=$AGENT_ENGINE" >"$log_file"
        set -e
        return 1
        ;;
    esac
  fi
  local rc=$?
  set -e
  return "$rc"
}

# ------------------------------------------------------------------
# Helper: Compute normalized error signature for thrashing detection
# ------------------------------------------------------------------
compute_error_sig() {
  local log_file="$1"
  python3 - "$log_file" <<'PYEOF'
import hashlib, re, sys
from pathlib import Path

text = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
lines = [l.strip() for l in text.splitlines() if l.strip()]
tail = "\n".join(lines[-40:])
norm = re.sub(r"\b[0-9a-f]{7,40}\b", "<SHA>", tail)
norm = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[Z.\d+-]*", "<TS>", norm)
norm = re.sub(r"/tmp/poteto_[a-zA-Z0-9_.-]+", "<TMP>", norm)
norm = re.sub(r"\b\d+ms\b|\b\d+\.\d+s\b", "<DUR>", norm)
print(hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16])
PYEOF
}

get_task_status() {
  local task_id="$1"
  python3 - "$task_id" <<'PYEOF'
import json, sys
from pathlib import Path
try:
    data = json.loads(Path(".poteto/TASKS.json").read_text(encoding="utf-8"))
    for t in data.get("tasks", []):
        if t.get("id") == sys.argv[1]:
            print(t.get("status", ""))
            break
except Exception:
    print("")
PYEOF
}

# ------------------------------------------------------------------
# Helper: Record failure with bounded excerpt, detect thrashing, commit
# ------------------------------------------------------------------
record_failure_and_circuit_break() {
  local task_id="$1"
  local err_sig="$2"
  local gate_rc="$3"
  local log_ref="$4"

  python3 - "$task_id" "$err_sig" "$gate_rc" "$log_ref" <<'PYEOF'
import json, os, sys
from pathlib import Path

task_id, err_sig, gate_rc, log_ref = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
p = Path(".poteto/TASKS.json")
data = json.loads(p.read_text(encoding="utf-8"))

log_text = Path(log_ref).read_text(encoding="utf-8", errors="replace") if Path(log_ref).is_file() else ""
excerpt_lines = [l.rstrip() for l in log_text.splitlines() if l.strip()][-25:]
excerpt = "\n".join(excerpt_lines)[-1500:]

for t in data.get("tasks", []):
    if t.get("id") == task_id:
        prev_sig = t.get("last_error_sig", "")
        attempts = int(t.get("attempts", 0)) + 1
        max_attempts = int(t.get("max_attempts", 3))
        t["attempts"] = attempts
        t["last_error_sig"] = err_sig
        t["last_failure_log"] = log_ref
        t["last_error_excerpt"] = excerpt

        if gate_rc == 42:
            t["status"] = "blocked"
            t["block_reason"] = f"TAMPERING VIOLATION (exit 42). See {log_ref}"
            print(f"[CIRCUIT BREAK] {task_id} blocked due to referee tampering (exit 42).")
        elif prev_sig and prev_sig == err_sig:
            t["status"] = "blocked"
            t["block_reason"] = f"THRASHING DETECTED: identical error signature ({err_sig}) twice. See {log_ref}"
            print(f"[CIRCUIT BREAK] {task_id} blocked due to consecutive identical error ({err_sig}).")
        elif attempts >= max_attempts:
            t["status"] = "blocked"
            t["block_reason"] = f"MAX ATTEMPTS EXHAUSTED ({attempts}/{max_attempts}). See {log_ref}"
            print(f"[CIRCUIT BREAK] {task_id} blocked after {attempts}/{max_attempts} failed attempts.")
        else:
            t["status"] = "pending"
            print(f"[RETRY SCHEDULED] {task_id} attempt {attempts}/{max_attempts} failed (sig={err_sig}).")
        break

tmp = p.with_name(".TASKS.json.tmp")
tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
os.replace(tmp, p)
PYEOF

  git add .poteto/TASKS.json
  git commit -m "chore(poteto): record failure state for $task_id (sig=$err_sig)" --quiet
}

maybe_compact_state() {
  local done_count
  done_count=$(python3 - <<'PYEOF'
import json
from pathlib import Path
data = json.loads(Path(".poteto/TASKS.json").read_text(encoding="utf-8"))
print(sum(1 for t in data.get("tasks", []) if t.get("status") == "done"))
PYEOF
)
  if [ "$done_count" -ge "$COMPACT_THRESHOLD" ]; then
    python3 .poteto/compact_state.py "$REPO_ROOT"
    if [ -n "$(git status --porcelain .poteto/TASKS.json .poteto/TASKS.archive.json 2>/dev/null || true)" ]; then
      git add .poteto/TASKS.json .poteto/TASKS.archive.json
      git commit -m "chore(poteto): compact completed tasks into TASKS.archive.json" --quiet
    fi
  fi
}

print_summary() {
  echo ""
  echo "=================================================="
  echo "[POTETO LONG-RUN SUMMARY] rounds=$ROUND engine=$AGENT_ENGINE once=$ONCE_MODE"
  python3 - <<'PYEOF'
import json
from collections import Counter
from pathlib import Path

data = json.loads(Path(".poteto/TASKS.json").read_text(encoding="utf-8"))
counts = Counter(t.get("status", "unknown") for t in data.get("tasks", []))
archived = len(data.get("completed_ids", []))
print(f"  Archived Done : {archived}")
print(f"  Active Done   : {counts.get('done', 0)}")
print(f"  Pending       : {counts.get('pending', 0)}")
print(f"  Needs Human   : {counts.get('needs_human', 0)}")
print(f"  Blocked       : {counts.get('blocked', 0)}")
for t in data.get("tasks", []):
    if t.get("status") in ("blocked", "needs_human"):
        print(f"    -> [{t['status'].upper()}] {t['id']}: {t.get('block_reason', t.get('title', ''))}")
PYEOF
  echo "=================================================="
}

# ------------------------------------------------------------------
# MAIN OUTER LOOP
# ------------------------------------------------------------------
echo "[POTETO] Starting outer-loop rotation (engine=$AGENT_ENGINE, once=$ONCE_MODE, max_rounds=$MAX_ROUNDS, interval=${INTERVAL_SEC}s, max_duration=${MAX_DURATION_SEC}s)"

LAST_ROUND_START_EPOCH=0

while true; do
  NOW_EPOCH=$(date +%s)
  ELAPSED=$((NOW_EPOCH - START_EPOCH))

  if [ "$ROUND" -ge "$MAX_ROUNDS" ]; then
    echo "[STOP] Reached MAX_ROUNDS ($MAX_ROUNDS)."
    break
  fi
  if [ "$MAX_DURATION_SEC" -gt 0 ] && [ "$ELAPSED" -ge "$MAX_DURATION_SEC" ]; then
    echo "[STOP] Reached MAX_DURATION_SEC ($MAX_DURATION_SEC)."
    break
  fi

  NEXT_ROW="$(pick_next_task)"
  if [ -z "$NEXT_ROW" ]; then
    echo "[DONE] No more runnable unblocked pending tasks in queue."
    break
  fi

  if [ "$ROUND" -gt 0 ] && [ "$INTERVAL_SEC" -gt 0 ]; then
    TARGET_EPOCH=$((LAST_ROUND_START_EPOCH + INTERVAL_SEC))
    WAIT_SEC=$((TARGET_EPOCH - NOW_EPOCH))
    if [ "$WAIT_SEC" -gt 0 ]; then
      echo "[SCHEDULE] Waiting ${WAIT_SEC}s until next interval tick (every ${INTERVAL_SEC}s)..."
      sleep "$WAIT_SEC"
    fi
  fi

  LAST_ROUND_START_EPOCH=$(date +%s)
  IFS=$'\t' read -r TASK_ID ALLOW_MODIFY_GATE TASK_TITLE <<< "$NEXT_ROW"
  ROUND=$((ROUND + 1))
  TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
  AGENT_LOG="$RUNS_DIR/r${ROUND}_${TASK_ID}_${TIMESTAMP}_agent.log"
  GATE_LOG="$RUNS_DIR/r${ROUND}_${TASK_ID}_${TIMESTAMP}_gate.log"

  echo ""
  echo "--------------------------------------------------"
  python3 - "$TASK_ID" <<'PYEOF'
import json, sys
from pathlib import Path
cur = sys.argv[1]
data = json.loads(Path(".poteto/TASKS.json").read_text(encoding="utf-8"))
archived = len(data.get("completed_ids", []))
tasks = data.get("tasks", [])
done = archived + sum(1 for t in tasks if t.get("status") == "done")
total = archived + len(tasks)
bar = "#" * done + "-" * max(0, total - done)
pending = [t["id"] for t in tasks if t.get("status") == "pending" and t["id"] != cur]
nxt = pending[0] if pending else "none"
print(f"[QUEUE {done}/{total}] [{bar}] Current: {cur} | Next: {nxt}")
PYEOF
  echo "[ROUND $ROUND/$MAX_ROUNDS] Task=$TASK_ID | $TASK_TITLE"
  echo "--------------------------------------------------"

  if [ -n "$PRE_CLEAN_CMD" ]; then
    echo "[SANITATION] Running PRE_CLEAN_CMD..."
    bash -c "$PRE_CLEAN_CMD"
  fi

  BASELINE_SHA="$(git rev-parse HEAD)"
  printf "%s\n" "$BASELINE_SHA" > "$IN_FLIGHT_FILE"
  snapshot_protected_hashes "$TMP_GUARD_HASH"
  build_prompt "$TASK_ID" "$ALLOW_MODIFY_GATE"

  AGENT_RC=0
  run_agent "$TMP_PROMPT" "$AGENT_LOG" "$TASK_ID" || AGENT_RC=$?
  echo "[AGENT EXIT] rc=$AGENT_RC (raw log saved to $AGENT_LOG)"

  # If user pressed Ctrl+C / SIGTERM mid-round, roll back cleanly WITHOUT penalizing attempts or blocking the task
  if [ "$INTERRUPTED" = "true" ] || [ "$AGENT_RC" -eq 130 ] || [ "$AGENT_RC" -eq 143 ]; then
    echo "[STOPPED SAFELY] Interrupted mid-round ($TASK_ID). Restoring clean baseline $BASELINE_SHA..."
    git reset --hard "$BASELINE_SHA" --quiet
    git clean -fd -e ".poteto/runs/" --quiet
    rm -f "$IN_FLIGHT_FILE"
    echo "[RESUME READY] Re-run anytime to resume directly from $TASK_ID (0 attempts charged)."
    exit 130
  fi

  # Always verify protected referee hashes OUTSIDE repo before trusting repo scripts
  PRE_HASH_RC=0
  if [ "$ALLOW_MODIFY_GATE" != "true" ]; then
    verify_hashes_only >"$GATE_LOG" 2>&1 || PRE_HASH_RC=$?
  fi
  if [ "$PRE_HASH_RC" -eq 42 ]; then
    echo "[ROLLBACK] Protected referee file tampered! Hard resetting to $BASELINE_SHA."
    git reset --hard "$BASELINE_SHA" --quiet
    git clean -fd -e ".poteto/runs/" --quiet
    ERR_SIG="$(compute_error_sig "$GATE_LOG")"
    record_failure_and_circuit_break "$TASK_ID" "$ERR_SIG" 42 "$GATE_LOG"
    rm -f "$IN_FLIGHT_FILE"
    continue
  fi

  TASK_STATUS_AFTER="$(get_task_status "$TASK_ID")"
  if [ "$TASK_STATUS_AFTER" = "needs_human" ]; then
    echo "[ESCALATION] Task $TASK_ID requested human intervention."
    if [ -n "$(git status --porcelain)" ]; then
      git add .poteto/TASKS.json
      [ -f ".poteto/BLOCKED.md" ] && git add .poteto/BLOCKED.md
      git commit -m "chore(poteto): escalate $TASK_ID for human decision" --quiet || true
    fi
    rm -f "$IN_FLIGHT_FILE"
    if [ "$PAUSE_ON_HUMAN" = "true" ]; then
      echo "[HALT] PAUSE_ON_HUMAN=true. Inspect .poteto/BLOCKED.md and resume after resolving."
      break
    fi
    echo "[CONTINUE] Skipping $TASK_ID and its dependents; moving to next independent task."
    continue
  fi

  GATE_ARGS=(--mode fast --task-id "$TASK_ID" --baseline "$BASELINE_SHA" --hash-file "$TMP_GUARD_HASH")
  if [ "$ALLOW_MODIFY_GATE" = "true" ]; then
    GATE_ARGS+=(--allow-modify-gate)
  fi

  GATE_RC=0
  bash .poteto/verify_gate.sh "${GATE_ARGS[@]}" >"$GATE_LOG" 2>&1 || GATE_RC=$?

  if [ "$GATE_RC" -eq 0 ]; then
    rm -f "$IN_FLIGHT_FILE"
    echo "[PASS] Round $ROUND ($TASK_ID) verified cleanly."
    git show --stat --oneline -1 HEAD | sed 's/^/  [ARTIFACT] /'

    if [ "$ALLOW_MODIFY_GATE" = "true" ]; then
      snapshot_protected_hashes ".poteto/immutable.sha256"
      if [ -n "$(git status --porcelain .poteto/immutable.sha256)" ]; then
        git add .poteto/immutable.sha256
        git commit -m "chore(poteto): refresh immutable.sha256 after authorized $TASK_ID" --quiet
      fi
    fi

    COMPLETED_SINCE_MILESTONE=$((COMPLETED_SINCE_MILESTONE + 1))
    save_milestone_counter
    maybe_compact_state

    if [ "$COMPLETED_SINCE_MILESTONE" -ge "$MILESTONE_EVERY" ]; then
      MILESTONE_LOG="$RUNS_DIR/r${ROUND}_milestone_${TIMESTAMP}.log"
      echo "[MILESTONE] Running Milestone Gate after $COMPLETED_SINCE_MILESTONE tasks..."
      snapshot_protected_hashes "$TMP_GUARD_HASH"
      M_RC=0
      bash .poteto/verify_gate.sh --mode milestone --hash-file "$TMP_GUARD_HASH" --skip-git-check >"$MILESTONE_LOG" 2>&1 || M_RC=$?
      if [ "$M_RC" -ne 0 ]; then
        echo "[MILESTONE FAIL] Halting loop to prevent compounding regressions. Inspect $MILESTONE_LOG" >&2
        tail -n 15 "$MILESTONE_LOG" >&2 || true
        print_summary
        exit 2
      fi
      echo "[MILESTONE PASS] Full integration gate green."
      COMPLETED_SINCE_MILESTONE=0
      save_milestone_counter
    fi
  else
    echo "[FAIL] Gate rejected $TASK_ID (exit=$GATE_RC). See $GATE_LOG"
    grep -E "^\[GATE FAIL\]|^\[TAMPERING" "$GATE_LOG" | head -n 5 || true
    if grep -qiE "auto-denied|no output produced|permission" "$AGENT_LOG" 2>/dev/null; then
      echo "[AGENT DIAG] Permission/runtime error detected in $AGENT_LOG:"
      tail -n 5 "$AGENT_LOG"
    fi
    echo "[ROLLBACK] Restoring clean baseline $BASELINE_SHA (preserving .poteto/runs/)..."
    git reset --hard "$BASELINE_SHA" --quiet
    git clean -fd -e ".poteto/runs/" --quiet
    ERR_SIG="$(compute_error_sig "$GATE_LOG")"
    record_failure_and_circuit_break "$TASK_ID" "$ERR_SIG" "$GATE_RC" "$GATE_LOG"
    rm -f "$IN_FLIGHT_FILE"
  fi
done

# Run Final Milestone Gate when queue is empty and unverified completions remain
if [ "$ONCE_MODE" != "true" ] || [ -z "$(pick_next_task)" ]; then
  if [ "$COMPLETED_SINCE_MILESTONE" -gt 0 ]; then
    FINAL_M_LOG="$RUNS_DIR/final_milestone_$(date -u +%Y%m%dT%H%M%SZ).log"
    echo "[FINAL MILESTONE] Running final end-to-end Milestone Gate..."
    snapshot_protected_hashes "$TMP_GUARD_HASH"
    if ! bash .poteto/verify_gate.sh --mode milestone --hash-file "$TMP_GUARD_HASH" --skip-git-check >"$FINAL_M_LOG" 2>&1; then
      echo "[FINAL MILESTONE FAIL] Inspect $FINAL_M_LOG" >&2
      tail -n 15 "$FINAL_M_LOG" >&2 || true
      print_summary
      exit 2
    fi
    echo "[FINAL MILESTONE PASS]"
    COMPLETED_SINCE_MILESTONE=0
    save_milestone_counter
  fi
fi

print_summary
