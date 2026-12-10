#!/usr/bin/env bash
set -euo pipefail

# Exit codes:
#   0  = Gate PASSED
#   1  = Gate FAILED (build/test/hygiene failure)
#   42 = TAMPERING VIOLATION (protected referee file modified without allow_modify_gate)

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

MODE="fast"
TASK_ID=""
BASELINE_SHA=""
HASH_FILE=".poteto/immutable.sha256"
ALLOW_MODIFY_GATE="false"
SKIP_GIT_CHECK="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)              MODE="$2"; shift 2 ;;
    --task-id)           TASK_ID="$2"; shift 2 ;;
    --baseline)          BASELINE_SHA="$2"; shift 2 ;;
    --hash-file)         HASH_FILE="$2"; shift 2 ;;
    --allow-modify-gate) ALLOW_MODIFY_GATE="true"; shift ;;
    --skip-git-check)    SKIP_GIT_CHECK="true"; shift ;;
    *) echo "[GATE ERROR] Unknown argument: $1" >&2; exit 1 ;;
  esac
done

echo "=================================================="
echo "[VERIFY GATE] mode=$MODE task=${TASK_ID:-N/A}"
echo "=================================================="

# ------------------------------------------------------------------
# 1. Anti-Gaming Guard FIRST (BEFORE sourcing .poteto/gate.env)
# ------------------------------------------------------------------
if [ "$ALLOW_MODIFY_GATE" != "true" ]; then
  if [ ! -f "$HASH_FILE" ]; then
    echo "[GATE FAIL] Missing hash manifest: $HASH_FILE" >&2
    exit 1
  fi

  python3 - "$HASH_FILE" <<'PYEOF'
import hashlib, sys
from pathlib import Path

manifest_lines = [
    raw.strip()
    for raw in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
    if raw.strip()
]
if not manifest_lines:
    print("[GATE FAIL] Empty hash manifest.", file=sys.stderr)
    sys.exit(1)

violations = []
for line in manifest_lines:
    if "  " not in line:
        violations.append(f"MALFORMED MANIFEST LINE: {line}")
        continue
    expected_hash, rel_path = line.split("  ", 1)
    target = Path(rel_path)
    if not target.is_file():
        violations.append(f"DELETED: {rel_path}")
        continue
    actual_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    if actual_hash != expected_hash:
        violations.append(
            f"MODIFIED: {rel_path} (expected {expected_hash[:12]}, got {actual_hash[:12]})"
        )

if violations:
    print(
        "[TAMPERING VIOLATION] Protected referee files modified without allow_modify_gate=true:",
        file=sys.stderr,
    )
    for v in violations:
        print(f"  - {v}", file=sys.stderr)
    sys.exit(42)

print(f"[PASS] Anti-gaming hash check passed ({len(manifest_lines)} protected files intact)")
PYEOF
else
  echo "[WARN] allow_modify_gate=true for $TASK_ID; skipping hash lock for this turn."
fi

# ------------------------------------------------------------------
# 2. Load Repository Gate Configuration (safe after hash verification)
# ------------------------------------------------------------------
if [ -f ".poteto/gate.env" ]; then
  # shellcheck disable=SC1091
  source ".poteto/gate.env"
fi

FAST_GATE_CMD="${FAST_GATE_CMD:-true}"
MILESTONE_GATE_CMD="${MILESTONE_GATE_CMD:-true}"
HANDOFF_MAX_LINES="${HANDOFF_MAX_LINES:-100}"
INVARIANTS_MAX_LINES="${INVARIANTS_MAX_LINES:-30}"
ENFORCE_NO_SKIP_DIFF="${ENFORCE_NO_SKIP_DIFF:-true}"

# ------------------------------------------------------------------
# 3. Meta-Context Bloat Check (exact line count via splitlines)
# ------------------------------------------------------------------
python3 - "$HANDOFF_MAX_LINES" "$INVARIANTS_MAX_LINES" <<'PYEOF'
import sys
from pathlib import Path

handoff_max = int(sys.argv[1])
invariants_max = int(sys.argv[2])

handoff = Path(".poteto/HANDOFF.md")
if not handoff.is_file():
    print("[GATE FAIL] Missing .poteto/HANDOFF.md", file=sys.stderr)
    sys.exit(1)

h_lines = len(handoff.read_text(encoding="utf-8").splitlines())
if h_lines == 0 or h_lines > handoff_max:
    print(
        f"[GATE FAIL] .poteto/HANDOFF.md has {h_lines} lines (must be 1..{handoff_max}).",
        file=sys.stderr,
    )
    sys.exit(1)
print(f"[PASS] HANDOFF.md line count OK ({h_lines} / {handoff_max} lines)")

inv = Path(".poteto/INVARIANTS.md")
if inv.is_file():
    i_lines = len(inv.read_text(encoding="utf-8").splitlines())
    if i_lines > invariants_max:
        print(
            f"[GATE FAIL] .poteto/INVARIANTS.md has {i_lines} lines (max {invariants_max}).",
            file=sys.stderr,
        )
        sys.exit(1)
    print(f"[PASS] INVARIANTS.md line count OK ({i_lines} / {invariants_max} lines)")
PYEOF

# ------------------------------------------------------------------
# 4. State Contract Integrity Check (TASKS.json + decisions.tsv)
# ------------------------------------------------------------------
TASK_ACCEPTANCE_CMD=$(python3 - "$TASK_ID" "$MODE" <<'PYEOF'
import json, sys
from pathlib import Path

task_id = sys.argv[1]
mode = sys.argv[2]

tasks_path = Path(".poteto/TASKS.json")
if not tasks_path.is_file():
    print("[GATE FAIL] Missing .poteto/TASKS.json", file=sys.stderr)
    sys.exit(1)

data = json.loads(tasks_path.read_text(encoding="utf-8"))
if "tasks" not in data or not isinstance(data["tasks"], list):
    print("[GATE FAIL] Invalid TASKS.json: missing 'tasks' list", file=sys.stderr)
    sys.exit(1)

decisions_path = Path(".poteto/decisions.tsv")
if decisions_path.is_file():
    for idx, line in enumerate(decisions_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        cols = line.split("\t")
        if len(cols) != 5:
            print(
                f"[GATE FAIL] .poteto/decisions.tsv line {idx} has {len(cols)} columns (expected 5 tab-separated).",
                file=sys.stderr,
            )
            sys.exit(1)

if task_id and mode == "fast":
    matches = [t for t in data["tasks"] if t.get("id") == task_id]
    if not matches:
        print(f"[GATE FAIL] Task {task_id} disappeared from TASKS.json", file=sys.stderr)
        sys.exit(1)
    task = matches[0]
    if task.get("status") != "done":
        print(
            f"[GATE FAIL] Task {task_id} status is '{task.get('status')}', expected 'done'",
            file=sys.stderr,
        )
        sys.exit(1)
    print(task.get("acceptance_cmd", ""))
PYEOF
)
echo "[PASS] TASKS.json and decisions.tsv contract OK"

# ------------------------------------------------------------------
# 5. Git Hygiene + Test-Weakening Diff Guard
# ------------------------------------------------------------------
if [ "$SKIP_GIT_CHECK" != "true" ]; then
  DIRTY=$(git status --porcelain)
  if [ -n "$DIRTY" ]; then
    echo "[GATE FAIL] Working tree is not clean. Commit all changes atomically:" >&2
    echo "$DIRTY" >&2
    exit 1
  fi

  if [ -n "$BASELINE_SHA" ]; then
    CURRENT_SHA=$(git rev-parse HEAD)
    if [ "$CURRENT_SHA" = "$BASELINE_SHA" ]; then
      echo "[GATE FAIL] No new git commit created (HEAD == BASELINE_SHA == $BASELINE_SHA)." >&2
      exit 1
    fi
    echo "[PASS] Atomic commit verified ($BASELINE_SHA -> $CURRENT_SHA)"

    if [ "$ENFORCE_NO_SKIP_DIFF" = "true" ]; then
      python3 - "$BASELINE_SHA" "$CURRENT_SHA" <<'PYEOF'
import re, subprocess, sys

base, head = sys.argv[1], sys.argv[2]
diff = subprocess.check_output(
    ["git", "diff", "-U0", f"{base}..{head}", "--", ".", ":(exclude).poteto"],
    text=True,
    errors="replace",
)

patterns = [
    re.compile(r"\b(?:it|test|describe|suite)\.skip\s*\("),
    re.compile(r"\b(?:xit|xtest|xdescribe)\s*\("),
    re.compile(r"@pytest\.mark\.skip\b"),
    re.compile(r"pytest\.skip\s*\("),
    re.compile(r"@ts-ignore\b"),
    re.compile(r"@ts-nocheck\b"),
    re.compile(r"#\[ignore\]"),
]

current_file = ""
hits = []
for line in diff.splitlines():
    if line.startswith("+++ b/"):
        current_file = line[6:]
        continue
    if not line.startswith("+") or line.startswith("+++"):
        continue
    added = line[1:]
    for pat in patterns:
        if pat.search(added):
            hits.append(f"{current_file}: {added.strip()}")
            break

if hits:
    print("[GATE FAIL] Detected newly added test-skip or type-suppression markers:", file=sys.stderr)
    for h in hits[:10]:
        print(f"  - {h}", file=sys.stderr)
    sys.exit(1)

print("[PASS] Anti-test-weakening diff check passed")
PYEOF
    fi
  fi
fi

# ------------------------------------------------------------------
# 6. Task-Specific Acceptance Command
# ------------------------------------------------------------------
if [ -n "$TASK_ACCEPTANCE_CMD" ]; then
  echo "[RUN] Task acceptance_cmd: $TASK_ACCEPTANCE_CMD"
  bash -c "$TASK_ACCEPTANCE_CMD"
  echo "[PASS] Task acceptance_cmd passed"
fi

# ------------------------------------------------------------------
# 7. Tiered Project Gate (Fast vs Milestone)
# ------------------------------------------------------------------
if [ "$MODE" = "milestone" ]; then
  echo "[RUN] Milestone Gate: $MILESTONE_GATE_CMD"
  bash -c "$MILESTONE_GATE_CMD"
  echo "[PASS] Milestone Gate passed"
else
  echo "[RUN] Fast Gate: $FAST_GATE_CMD"
  bash -c "$FAST_GATE_CMD"
  echo "[PASS] Fast Gate passed"
fi

echo "[VERIFY GATE] ALL CHECKS PASSED"
