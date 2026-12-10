# Anti-Hallucination Evidence Rubric (12-Point Audit)

Require verifiable workspace artifacts before accepting any completed task:

1. **Git Tree Cleanliness:** `git status --porcelain` outputs zero lines.
2. **Atomic Commit Delta:** `HEAD != BASELINE_SHA` and `git show --stat` touches only task-scoped files.
3. **Referee Hash Integrity:** `.poteto/verify_gate.sh` prints `[PASS] Anti-gaming hash check passed` with zero exit 42 violations.
4. **Real Command Output:** Actual stdout, stderr, and exit code 0 from `acceptance_cmd` and `FAST_GATE_CMD`.
5. **Zero Test Weakening:** `git diff` adds no `.skip`, `xit`, `xdescribe`, `pytest.mark.skip`, `@ts-ignore`, `@ts-nocheck`, `#[ignore]`, or deleted assertions.
6. **Runtime Artifact Proof:** APIs, CLIs, and UIs show real command responses, build artifacts, or live checks rather than static code review.
7. **HANDOFF Boundedness:** `.poteto/HANDOFF.md` is overwritten (not appended) and stays within 100 lines.
8. **INVARIANTS Boundedness:** `.poteto/INVARIANTS.md` stays within 30 lines.
9. **Decision Traceability:** `.poteto/decisions.tsv` has valid 5-column TSV rows linking each decision to rationale and concrete artifact path.
10. **DAG State Accuracy:** `.poteto/TASKS.json` parses cleanly and marks only the assigned task `"done"` (or `"needs_human"` with `.poteto/BLOCKED.md`).
11. **Environment Sanitation:** No orphan dev servers, occupied ports, or dirty test database state remain.
12. **Black-Box Isolation:** Raw logs stay inside gitignored `.poteto/runs/` and are never pasted into `HANDOFF.md`.
