# System Invariants (Max 30 Lines - Hard Constraints Only)

- All public API changes must preserve backward compatibility unless specified in SPEC.md.
- No hardcoded secrets or mock fallbacks in production code paths.
- Every task commit must pass Fast Gate with zero skipped assertions.
