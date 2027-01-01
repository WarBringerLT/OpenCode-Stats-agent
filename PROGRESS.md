# PROGRESS

## Status
active — installer PR submitted; Ubuntu fixture correction and container-build CI check pending.

## Goal
- **Objective:** On first container launch, install an official Ubuntu CPU llama-server archive into a user-mapped writable `llama-server` volume, then use the existing agent supervisor and bounded console snapshots.
- **Verify:** Synthetic release metadata/download/archive checks, official archive unpack smoke, container bootstrap/restart tests, full agent suite and release packaging. Docker build on Ubuntu still required.
- **Scope:** Agent repository installer, image, Compose, docs/tests. No unverified archive, silent upgrades, dashboard-driven binary installation, NVIDIA GPU autodetection or shell command.

## Decisions
- The official `releases/latest` currently contains no Ubuntu binaries. Select the newest numbered `b...` release in GitHub's recent releases with an exact Ubuntu CPU asset and SHA-256 digest; fail closed when metadata/digest is absent. Preserve installed version on restarts.
- Download only from GitHub allowlisted HTTPS hosts; verify declared size and digest, unpack bounded regular files and materialize safe in-archive library aliases. Keep install under `/opt/llama/active` inside an owner-writable bind mount.
- `AGENT_INSTALL_LLAMA=1` is local container opt-in. Default manual/previous installs remain unchanged. Companion UI in `stats-llama-console-dashboard` displays only sampled signed console output.

## Key files / sources
- `agent/llama_install.py`, `agent/scripts/container_start.py`, `compose.yaml`, `Dockerfile` — installer/bootstrap.
- `agent/tests/test_llama_install.py`, `agent/tests/test_container_start.py` — regressions.
- `README.md`, `scripts/release.py` — setup and release allowlist.

## Done (verified)
- [x] 48 agent tests passed locally (one OS-permission skip), compileall and diff whitespace passed. Official x64 archive b13886 SHA-256 matched GitHub metadata and safely unpacked with materialized library aliases.

## Failed / blocked (do not repeat)
- First Ubuntu CI run failed on a fixture-only collision (`test_container_start.py` created a `llama-server` directory over a same-named synthetic file). Renamed fixture to `llama-install`, pushed; next CI must verify.
- Docker CLI unavailable here; new Ubuntu CI builds the image. GPU runtime and actual model load remain unverified.

## Next
1. Verify corrected Ubuntu CI and image build on PR #7; do not manually merge or publish.
