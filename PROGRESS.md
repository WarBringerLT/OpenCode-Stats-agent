# PROGRESS

## Status
active — opt-in per-agent downloads, approved-root browsing and health snapshots verified; PR submission pending.

## Goal
- **Objective:** Allow agent-local mounted GGUF discovery and optional HF downloads into an exact, locally approved cache, reporting HTTP-verified readiness.
- **Verify:** Policy/reconcile/browser/health tests, full agent suite, Python compile and staged diff audit; companion dashboard tests.
- **Scope:** Agent policy, CLI configure, runtime and tests; no direct UNC/SMB access, credential transfer, arbitrary flags, or dashboard-owned agent runtime.

## Decisions
- One cache per agent per user choice. Root must be both `--model-root` and `--download-root`, never inferred or authorized by dashboard.
- Listing empty path returns only configured roots; symlink escapes rejected by existing canonical path checks.
- `/health` probe only for owned process and validated host/port; no redirects or ambient proxies. A reconcile result is not a ready result.
- Prior token-pinning PR #4 merged; separate branch from updated `origin/master`, companion worktree `stats-remote-model-dashboard`.

## Key files / sources
- `agent/policy.py`, `agent/client.py`, `agent/runtime.py`, `agent/llama_server_controller.py` — enforcement, browsing, launch/readiness.
- `agent/tests/test_agent_policy.py`, `agent/tests/test_agent_runtime.py` — synthetic checks.
- `README.md`, `agent/AGENT.md` — setup and operational contract.

## Done (verified)
- [x] 39 agent tests passed (one OS-permission skip), including opt-in policy, bounded root browser, reconciliation and health status; Python compile/diff whitespace passed.

## Failed / blocked (do not repeat)
- Actual NAS permissions and large remote model download require deployed agents; not tested here.

## Next
1. Audit staged files, commit/push feature branch and open companion PR; do not merge/publish manually.
