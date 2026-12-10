#!/usr/bin/env bash
set -euo pipefail

# [A4] Data-Only Workspace Scaffolder for poteto-longrun v3.
# Never copies executable runner/referee scripts into target repos.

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

if [ ! -f "$POTETO_DIR/gate.env" ]; then
  cat > "$POTETO_DIR/gate.env" <<'EOF'
# Deterministic black-box verification commands for this repository.
# Edit before running, then re-run init_workspace.sh to refresh .poteto/immutable.sha256.

FAST_GATE_CMD="echo '[FAST GATE] Configure FAST_GATE_CMD in .poteto/gate.env'"
MILESTONE_GATE_CMD="echo '[MILESTONE GATE] Configure MILESTONE_GATE_CMD in .poteto/gate.env'"
PRE_CLEAN_CMD=""

HANDOFF_MAX_LINES=100
INVARIANTS_MAX_LINES=30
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

python3 -B - "$TARGET_REPO" <<'PYEOF'
import hashlib, json, os, sys, tempfile
from pathlib import Path

repo = Path(sys.argv[1])
tasks_data = json.loads((repo / ".poteto/TASKS.json").read_text(encoding="utf-8"))
protected = tasks_data.get("protected_paths", [])
if not isinstance(protected, list) or not protected:
    print("[INIT ERROR] .poteto/TASKS.json must declare a non-empty protected_paths list.", file=sys.stderr)
    sys.exit(1)

missing = []
lines = []
for rel in protected:
    p = repo / rel
    if not p.is_file():
        missing.append(rel)
        continue
    h = hashlib.sha256(p.read_bytes()).hexdigest()
    lines.append(f"{h}  {rel}")

if missing:
    print(f"[INIT ERROR] Missing protected_paths files: {', '.join(missing)}", file=sys.stderr)
    sys.exit(1)

poteto_dir = repo / ".poteto"
target = poteto_dir / "immutable.sha256"
fd, tmp_name = tempfile.mkstemp(prefix=".immutable.", dir=poteto_dir)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp_name, target)
except Exception:
    if os.path.exists(tmp_name):
        os.unlink(tmp_name)
    raise

print(f"[INIT] Sealed {len(lines)} protected file hashes in .poteto/immutable.sha256")
PYEOF
