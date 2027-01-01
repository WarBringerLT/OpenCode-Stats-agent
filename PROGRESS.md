# PROGRESS

## Status
active — public repository created; publishing initial source and verifying hosted CI/release.

## Goal
- **Objective:** Establish the independently released OpenCode Stats Agent repository with protected, tested owner-PR automation.
- **Verify:** Windows/Ubuntu CI, source-only release, branch protection and a real owner PR auto-merge/release cycle.
- **Scope:** Public source only; no identity, policy, keys, model files or logs. OpenCode Stats retains only the server side of the wire protocol.

## Decisions
- Owner explicitly approved public `WarBringerLT/OpenCode-Stats-agent`.
- Bootstrap the empty repository on `master`; subsequent changes use feature PRs.
- Keep default workflow token read-only; grant write scopes only to merge/release jobs.
- Runtime permissions stay agent-local, independent of main-server approval.

## Key files / sources
- `.github/workflows/ci-release.yml` — matrix, tested-head merge and independent release.
- `agent/policy.py`, `agent/runtime.py` — execution boundary and durable operation journal.
- `scripts/release.py` — fixed source-only release allowlist.

## Done (verified)
- [x] Exported self-contained source — Verified by: standalone tests and no dashboard imports in the bootstrap checkout.
- [x] Created public repository — Verified by: GitHub repository creation URL.

## Failed / blocked (do not repeat)
- Local Windows symlink test requires unavailable permission; Ubuntu CI must cover it.

## Next
1. Publish audited source, configure required checks and verify hosted tests/release.
2. Validate owner-PR automation through a meaningful protocol-documentation PR.
