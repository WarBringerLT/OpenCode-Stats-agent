# PROGRESS

## Status
active — continuing the remote-agent roadmap after Stats checkpoint PR #73 merged; fixing runtime lifecycle validation.

## Goal
- **Objective:** Validate lifecycle transitions before persistence/process effects and keep memory consistent when desired-state writes fail.
- **Verify:** Synthetic duplicate-port, missing-resource and persistence-failure regressions; standalone suite/compile/diff checks and protected Windows/Ubuntu owner-PR CI.
- **Scope:** Agent runtime and its tests/docs only. No deployed service, real model execution, host power controls, protocol change or manual version bump.

## Decisions
- Branch `fix/validate-model-lifecycle` starts from current `origin/master`.
- Start/restart must revalidate the full candidate definition set, including enabled-port conflicts and current local path policy.
- Stop/disable/remove must remain possible when owned model files disappear.
- Persist candidate desired state before updating in-memory desired state or invoking the supervisor.
- Dashboard roadmap/checkpoint lives in `../OpenCode Stats Agents/docs/agent-roadmap.md`; Stats PR #74 owns local/remote host isolation.

## Key files / sources
- `agent/runtime.py` — execution boundary, desired-state persistence and operation journal.
- `agent/tests/test_agent_runtime.py` — synthetic process-owner and failure regressions.
- `README.md`, `docs/protocol.md` — permissions and lifecycle guarantees.
- `.github/workflows/ci-release.yml` — complete matrix and tested-head merge/release gates.

## Done (verified)
- [x] Independent repository bootstrapped/protected/released — prior hosted matrix and owner PRs #1/#2, release `v0.1.3`.
- [x] Current baseline — 29 standalone tests pass with one Windows symlink-permission skip.
- [x] Stats checkpoint #73 passed CI and merged as `504bef3d`.
- [x] Reproduced missing lifecycle validation and memory mutation on failed persistence with failing regressions; corrected candidate validation and persist-before-assignment ordering.
- [x] Stats host-isolation PR #74 passed hosted checks and merged as `94c385eb`.
- [x] Local verification — 33 tests pass (one Windows symlink-permission skip), compileall and whitespace checks pass; uncertain post-commit supervisor outcomes remain unknown and are not replayed.

## Failed / blocked (do not repeat)
- Real GPU, service-installation and HomeVault execution remain unverified and undeployed.

## Next
1. Audit explicit source paths and open companion PR.
2. Inspect full platform matrix/CI merge and record its result.
3. Continue host-aware editor/routing in the dashboard; retain independent runtime ownership.
