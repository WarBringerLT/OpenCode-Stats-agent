# PROGRESS

## Status
active — OTP-pinned non-interactive enrollment verified; PR pending CI.

## Goal
- **Objective:** Enroll and reconnect an outbound agent using arguments and automatic public-CA pinning without interactive prompts or manual certificate transfer.
- **Verify:** Client trust/pin mismatch, persistent identity, no token persistence, standalone Windows/Ubuntu CI; local suite/compile/diff checks.
- **Scope:** Client setup/docs/tests only. No dashboard imports, remote shell, model deletion, raw owner credentials, or unverified traffic after bootstrap.

## Decisions
- First unauthenticated GET obtains public CA bytes only; fingerprint from authenticated dashboard OTP must match before the client sends invitation/signature. Verified TLS chain and hostname thereafter; Ed25519 agent identity unchanged.
- `setup --host IP --port PORT --enrollment-token TOKEN` is non-interactive; repeated setup with unchanged saved server reuses trust and identity without resending token. Legacy `--ca` remains available. Tokens in arguments can leak through process listings; no token persisted.
- Dashboard counterpart in `C:/Users/WarBringerLT/AppData/Local/Temp/opencode/stats-agent-otp-dashboard`; preserve original companion checkout's modified PROGRESS.md.

## Key files / sources
- `agent/client.py` — bootstrap and CLI.
- `agent/tests/test_agent_client.py` — fail-closed tests.
- `README.md`, `docs/protocol.md` — setup and wire/security contract.

## Done (verified)
- [x] New feature worktree from `origin/master`, no original checkout changes.
- [x] Client full suite: 36 passed, one OS symlink-permission skip; actual loopback TLS bootstrap rejects wrong pin before POST; compileall and diff whitespace checks pass.

## Failed / blocked (do not repeat)
- Real remote-machine enrollment and service deployment remain unverified.

## Next
1. Let owner CI verify and merge the agent PR on Windows/Ubuntu; do not manually publish.
