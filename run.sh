#!/usr/bin/env bash
set -euo pipefail

# [A1] Thin Bootstrap Shell for poteto-longrun v3.
# Works locally or anonymously via curl | bash -s -- with zero GitHub login.
export PATH="$HOME/.local/bin:$PATH"

POTETO_REPO_URL="${POTETO_REPO_URL:-https://github.com/ltqcn/poteto-longrun.git}"
POTETO_SKILL_HOME="${POTETO_SKILL_HOME:-$HOME/.gemini/config/skills/poteto-longrun}"

NO_SYNC="false"
for arg in "$@"; do
  if [ "$arg" = "--no-sync" ]; then
    NO_SYNC="true"
    break
  fi
done

if [ ! -f "$POTETO_SKILL_HOME/scripts/poteto_runner.py" ]; then
  echo "[BOOTSTRAP] Cloning poteto-longrun from $POTETO_REPO_URL -> $POTETO_SKILL_HOME ..." >&2
  PARENT_DIR="$(dirname "$POTETO_SKILL_HOME")"
  mkdir -p "$PARENT_DIR"
  TMP_CLONE="$(mktemp -d "$PARENT_DIR/.poteto-clone.XXXXXX")"
  trap 'rm -rf "$TMP_CLONE"' EXIT
  git clone --quiet "$POTETO_REPO_URL" "$TMP_CLONE/repo"
  rm -rf "$POTETO_SKILL_HOME"
  mv "$TMP_CLONE/repo" "$POTETO_SKILL_HOME"
  rmdir "$TMP_CLONE" 2>/dev/null || true
  trap - EXIT
  chmod +x "$POTETO_SKILL_HOME/run.sh" "$POTETO_SKILL_HOME/scripts/"*.sh "$POTETO_SKILL_HOME/scripts/"*.py
elif [ "$NO_SYNC" != "true" ] && [ -d "$POTETO_SKILL_HOME/.git" ]; then
  git -C "$POTETO_SKILL_HOME" pull --ff-only --quiet 2>/dev/null || true
fi

export POTETO_SKILL_HOME
exec python3 -B -u "$POTETO_SKILL_HOME/scripts/poteto_runner.py" "$@" </dev/null
