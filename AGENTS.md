# OpenCode Stats Agent

This is the independently versioned agent runtime, not the dashboard. It never
reads OpenCode databases or receives dashboard owner credentials.

- Preserve the outbound-only control channel and verified TLS. The internal
  detached supervisor binds only to loopback with authenticated TLS.
- Remote commands must pass `agent/policy.py` before executing or browsing.
  Never add a shell, arbitrary file access, model deletion or host power control.
- Keep identity, policy, desired state, journals, secrets, models and logs local.
  Releases use an explicit source allowlist; never archive a working directory.
- Validate operations before effects and preserve ID/deadline/journal semantics.
- Shared controller/supervisor files were bootstrapped from OpenCode Stats.
  Once this repository is published, make agent changes here; dashboard changes
  use the versioned wire protocol, not imports from this repository.
- Test with `python -m unittest discover -s agent/tests -v` and
  `python -m compileall -q agent scripts`; run `git diff --check`.
- Work on a feature branch from current `origin/master`. Do not bump source
  VERSION manually. Owner same-repository PRs auto-merge only after the complete
  Windows/Ubuntu test matrix passes and the head still matches the tested SHA.
- Master releases are automatic. Do not manually tag/publish unmerged work.
  Release packages are Python source ZIPs, not native executables or a signed
  automatic-update mechanism.
