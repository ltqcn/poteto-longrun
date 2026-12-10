# poteto-longrun

Long-running autonomous engineering skill for Google Antigravity and compatible CLI agents, built on Compute-State Decoupling and Filesystem-as-SSOT.

## Install Globally in Antigravity

```bash
git clone git@github.com:ltqcn/poteto-longrun.git ~/.gemini/config/skills/poteto-longrun
chmod +x ~/.gemini/config/skills/poteto-longrun/scripts/*.sh ~/.gemini/config/skills/poteto-longrun/scripts/*.py
```

## Quick Start on a Target Git Repo

```bash
bash ~/.gemini/config/skills/poteto-longrun/scripts/init_workspace.sh /path/to/your-repo
# Edit .poteto/SPEC.md, .poteto/INVARIANTS.md, .poteto/TASKS.json, .poteto/gate.env
bash ~/.gemini/config/skills/poteto-longrun/scripts/init_workspace.sh /path/to/your-repo
git -C /path/to/your-repo add .poteto .gitignore && git -C /path/to/your-repo commit -m "chore(poteto): init long-run workspace"
```

Run continuously or one hourly tick at a time:

```bash
./.poteto/rotate_loop.sh         # continuous outer loop (defaults to native Antigravity ConversationService when available)
./.poteto/rotate_loop.sh --once  # single atomic tick for hourly scheduling
```

See [SKILL.md](./SKILL.md), [references/ui_handoff_sop.md](./references/ui_handoff_sop.md), and [references/evidence_rubric.md](./references/evidence_rubric.md) for full protocol and Antigravity native hourly automation setup.
