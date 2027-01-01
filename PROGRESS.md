# PROGRESS

## Status
active — Ubuntu container onboarding for mounted models verified by local tests; PR submission pending.

## Goal
- **Objective:** Provide an Ubuntu Docker Compose/Portainer deployment where any pre-mounted host/NAS model directory maps read-only to `/AI_Models` and becomes browsable under the agent's local policy without an interactive shell.
- **Verify:** Container bootstrap tests for first enrollment, persisted policy, restart, optional cache and fail-closed mount change; full agent suite, release archive, source/diff checks. Docker build/compose validation where Docker is available.
- **Scope:** Companion agent repository only: Dockerfile, Compose starter, first-run bootstrap, docs and packaging. No direct SMB login, automatic llama.cpp/GPU installation, privileged container or dashboard changes.

## Decisions
- `compose.yaml` uses an explicit bind source (example with spaces), read-only `/AI_Models`, `create_host_path: false`, and separate persistent state. Executable and GPU runtime remain user-provided; a local cache mount is optional.
- First run configures exact container paths and enrolls with one-use token. Restarts use saved identity without token; changed root/executable/bind policy fails closed. Stack administrator removes token after enrollment.
- Portainer remote stack build support is limited; build image on Ubuntu host first and deploy the Compose stack referencing that image. No Docker CLI available in this Windows workspace.

## Key files / sources
- `Dockerfile`, `.dockerignore`, `compose.yaml`, `agent/scripts/container_start.py` — image, safe build context and bootstrap.
- `agent/tests/test_container_start.py` — synthetic container-start regression checks.
- `README.md`, `scripts/release.py` — deployment guidance and source-only release allowlist.

## Done (verified)
- [x] Three container bootstrap tests pass on Windows, including a model source path containing spaces; full agent suite: 42 tests, one OS-permission skip; Python compile and diff whitespace pass.

## Failed / blocked (do not repeat)
- Docker CLI is unavailable in this workspace; build and Compose engine behavior remain unverified locally.
- Actual NAS permissions, compatible llama binary and GPU setup require the Ubuntu host.

## Next
1. Audit staged files and submit feature PR. Do not claim Docker/Ubuntu runtime verification until deployed.
