#!/usr/bin/env bash
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_REPO="${1:-$(pwd)}"

if [ ! -d "$TARGET_REPO/.git" ]; then
  echo "[ERROR] Target directory is not a git repository: $TARGET_REPO" >&2
  exit 1
fi

POTETO_DIR="$TARGET_REPO/.poteto"
mkdir -p "$POTETO_DIR/runs"

for f in SPEC.md INVARIANTS.md HANDOFF.md TASKS.json decisions.tsv; do
  if [ ! -f "$POTETO_DIR/$f" ]; then
    cp "$SKILL_DIR/templates/$f" "$POTETO_DIR/$f"
    echo "[INIT] Created .poteto/$f"
  else
    echo "[SKIP] .poteto/$f already exists"
  fi
done

cp "$SKILL_DIR/scripts/verify_gate.sh" "$POTETO_DIR/verify_gate.sh"
cp "$SKILL_DIR/scripts/rotate_loop.sh" "$POTETO_DIR/rotate_loop.sh"
cp "$SKILL_DIR/scripts/compact_state.py" "$POTETO_DIR/compact_state.py"
cp "$SKILL_DIR/scripts/stream_view.py" "$POTETO_DIR/stream_view.py"
chmod +x "$POTETO_DIR/verify_gate.sh" "$POTETO_DIR/rotate_loop.sh" "$POTETO_DIR/compact_state.py" "$POTETO_DIR/stream_view.py"

if [ ! -f "$POTETO_DIR/gate.env" ]; then
  cat > "$POTETO_DIR/gate.env" <<'EOF'
# Deterministic verification commands for this repository.
# Edit before running, then re-run init_workspace.sh to refresh .poteto/immutable.sha256.

# Fast Gate: runs after EVERY atomic task (e.g., "npm run typecheck && npm test")
FAST_GATE_CMD="echo '[FAST GATE] Configure FAST_GATE_CMD in .poteto/gate.env'"

# Milestone Gate: runs every MILESTONE_EVERY tasks and at final completion
MILESTONE_GATE_CMD="echo '[MILESTONE GATE] Configure MILESTONE_GATE_CMD in .poteto/gate.env'"

# Optional pre-run sanitation: kill orphan ports, reset test DB, clear stale locks
PRE_CLEAN_CMD=""

# Meta-context size bounds
HANDOFF_MAX_LINES=100
INVARIANTS_MAX_LINES=30

# Reject newly added .skip / xit / pytest.mark.skip / @ts-ignore in task diffs
ENFORCE_NO_SKIP_DIFF=true
EOF
  echo "[INIT] Created .poteto/gate.env"
fi

GITIGNORE="$TARGET_REPO/.gitignore"
touch "$GITIGNORE"
if ! grep -qxF ".poteto/runs/" "$GITIGNORE"; then
  printf "\n# Poteto long-run black-box execution logs\n.poteto/runs/\n" >> "$GITIGNORE"
  echo "[INIT] Added .poteto/runs/ to .gitignore"
fi

python3 - "$TARGET_REPO" <<'PYEOF'
import hashlib, json, os, sys
from pathlib import Path

repo = Path(sys.argv[1])
tasks_data = json.loads((repo / ".poteto/TASKS.json").read_text(encoding="utf-8"))
lines = []
for rel in tasks_data.get("protected_paths", []):
    p = repo / rel
    if p.is_file():
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{h}  {rel}")

target = repo / ".poteto/immutable.sha256"
tmp = repo / ".poteto/.immutable.sha256.tmp"
tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
os.replace(tmp, target)
print(f"[INIT] Recorded {len(lines)} protected file hashes in .poteto/immutable.sha256")
PYEOF

echo ""
echo "[READY] Next steps:"
echo "  1. Edit .poteto/SPEC.md, .poteto/INVARIANTS.md, .poteto/TASKS.json, and .poteto/gate.env"
echo "  2. Re-run this script to refresh .poteto/immutable.sha256 after editing protected files"
echo "  3. Commit .poteto/ and .gitignore so git status is clean"
echo "  4. Run continuously:  ./.poteto/rotate_loop.sh"
echo "     Run one hourly tick: ./.poteto/rotate_loop.sh --once"
echo "     Or schedule via Antigravity Native Hourly Automation (see references/ui_handoff_sop.md)"
