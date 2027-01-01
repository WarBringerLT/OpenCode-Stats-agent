# PROGRESS

## Status
complete — independent public repository bootstrapped, protected and released by hosted CI.

## Goal
- **Objective:** Establish the independently released OpenCode Stats Agent repository with protected, tested owner-PR automation.
- **Verify:** Initial Windows/Ubuntu CI, source-only release and branch protection. The cross-repository Stats checkpoint tracks the subsequent owner-PR cycle and cleanup.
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
- [x] Published initial source — Verified by: commit `da1f608` and hosted run `53068525084`; Windows and Ubuntu jobs both succeeded.
- [x] Published initial automated release — Verified by: `v0.1.1`, versioned agent ZIP, target commit matches tested source.
- [x] Protected master — Verified by: both platform checks required, strict up-to-date checks and administrator enforcement; force pushes/deletions blocked. Default token remains read-only.

## Failed / blocked (do not repeat)
- Local Windows symlink test requires unavailable permission; hosted Ubuntu tests passed.

## Next
None — bootstrap complete. Further feature work uses tested PRs; the Stats task tracks repository separation and owner-PR lifecycle verification.
