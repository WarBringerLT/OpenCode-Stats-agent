# OpenCode Stats Agent

Windows and Ubuntu, Python 3.10+. This lightweight background client registers
with OpenCode Stats and reports presence. Optional **agent-local policy** enables
bounded resource discovery and managed LLM operations. The normal dashboard LLM
editor supports approved online agent targets; service installers and
in-app agent updates are not implemented.

There is no externally reachable agent management listener or shell. An internal,
authenticated TLS supervisor binds only to loopback and owns LLM child processes
across connection-client restarts. Agent control traffic never carries inference
requests, OpenCode databases or dashboard owner credentials.

1. Enable the dedicated HTTPS agent listener on the main server (see the main
   README). Do not forward it to the public internet.
2. Install the agent dependencies in a virtual environment.
3. Create a one-use enrollment token in **Agents** on the signed-in dashboard.
4. Run setup with `--enrollment-token TOKEN_FROM_DASHBOARD`. The agent
   downloads the public CA, checks the token's fingerprint before sending
   enrollment data, and stores only that public CA for verified reconnects.
5. Approve, deny or block the pending request in the dashboard. If possible,
   compare the printed fingerprint with the pending request; do not approve
   unknown machines or share the bearer token.

Windows PowerShell, from the extracted package root:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r agent\requirements.txt
.\.venv\Scripts\python.exe agent\client.py setup --host MAIN_PRIVATE_IP --port 48761 --enrollment-token TOKEN_FROM_DASHBOARD --name GPU-PC
```

Ubuntu, from the extracted package root (install Python's venv support first if
your installation does not include it):

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r agent/requirements.txt
.venv/bin/python agent/client.py setup --host MAIN_PRIVATE_IP --port 48761 --enrollment-token TOKEN_FROM_DASHBOARD --name HomeVault
```

Reconnect with `agent/client.py run` using the same persistent state directory.
Repeating `setup` with the saved server is safe for container restarts and does
not resend the old token. After denial/expiry use
`run --enroll --enrollment-token NEW_TOKEN`. Blocked/revoked identities cannot
re-enroll. `--server https://PRIVATE_IP:PORT` is an alternative to `--host` and
`--port`; legacy `--ca` plus the invitation prompt remains supported.
Command-line tokens can appear in process listings, shell history and container
specifications: keep them private and never log them. Ctrl+C stops the client.

## Optional agent-local model permissions

By default, enrollment does not grant model/filesystem permissions. Stop the
connection client before running `configure` on the agent machine:

```powershell
.\.venv\Scripts\python.exe agent\client.py configure --executable C:\LLM\llama-server.exe --model-root C:\Models
.\.venv\Scripts\python.exe agent\client.py run
```

```sh
.venv/bin/python agent/client.py configure --executable /opt/llama/llama-server --model-root /srv/models
.venv/bin/python agent/client.py run
```

Executable and model roots must already exist, be absolute/local, and be
separate. Repeat `--executable` or `--model-root` for up to eight entries.
Do not approve interpreters/shells, writable model directories as executable
locations, or executables you do not trust. Run under an unprivileged account.
The default model bind policy is `127.0.0.1`; exposing inference requires a
deliberate local `--bind-host PRIVATE_IP` permission and appropriate network
protection. `--max-models` defaults to eight.

The main server cannot change `agent/data/policy.json`. Folder/model queries
stay within configured roots; executable inspection and launches use exact
approved executable paths. Local GGUF only: remote downloads, environment
overrides, arbitrary extra flags, file-writing options and model deletion are
denied. Stop owned models and the client before reviewing policy changes locally.

Approved configured agents expose **Inspect resources** in the Agents dashboard.
The authenticated operations API additionally supports bounded desired-state
reconciliation, snapshots, and owned-model start/stop/restart/disable/remove.
These controls are also available through the normal LLM editor's remote targeting.
Mount a NAS on the host or in the container, then add its visible path as
`--model-root` when configuring each agent. Browse approved roots in the WebUI
to select already-downloaded GGUFs; direct UNC shares are not supported.
For per-agent Hugging Face downloads, configure a separate local cache as both
`--model-root` and `--download-root`, and opt in per server in the WebUI.
Check a refreshed agent model snapshot for running/failed state after a
reconciliation acknowledgement; that acknowledgement does not prove readiness.
Remove deletes a definition, never a model file.

Operations have IDs and deadlines. Duplicate delivery cannot repeat side effects;
an uncertain result across a connection-client restart is reported as unknown
instead of silently replayed. Desired settings are encrypted locally. The
operation journal stores IDs/hashes/status only, not console output. Dashboard
restart loses outstanding operations instead of replaying them. After an unknown
outcome, inspect model state before issuing a new action.

Stopping/revoking the connection client does **not** guarantee running LLMs stop:
the independent supervisor intentionally preserves them. There is no host power
control or image-name-wide process kill.

Run under a dedicated unprivileged account. `agent/data/identity.key` and
`connection.json` are local state, never release files. Protect this directory
with account-only filesystem permissions (on Windows, configure account-only
ACLs; Unix mode bits alone do not set Windows ACLs). Back up the identity
securely. Do not share it between machines. Never delete/recreate it to bypass
an owner's block.

HTTP, redirects, ambient proxies, public destination IPs and unpinned
enrollment are not supported. No settings, credentials or OpenCode database
are needed from the dashboard host.

## Independent repository and releases

This is [OpenCode-Stats-agent](https://github.com/WarBringerLT/OpenCode-Stats-agent),
the independently released companion to
[OpenCode Stats](https://github.com/WarBringerLT/OpenCode-Stats), with its own `VERSION`,
Windows/Ubuntu tests, source compilation and release workflow. The version is
independent of OpenCode Stats. Each passing owner-authored, same-repository,
non-draft PR against `master` can auto-merge only while its tested head still
matches. A post-merge run tests the merged source, advances the decimal odometer
(`0.1.9` → `0.2.0`) and publishes an agent-only GitHub ZIP release.

The source `VERSION` is a baseline (`0.1.0`); tags and the version embedded in
the release archive identify published builds. Do not manually bump it per PR.
Duplicate/superseded releases are skipped. A partially published tag requires
owner inspection rather than an automatic second version bump.

The default branch is `master`. Both Windows and Ubuntu checks are required,
and the workflow only auto-merges matching owner PRs from this repository.
Other authors or forks do not auto-merge. Releases are Python source distributions, not native
executables, and are not yet signed packages for automatic installation.

Run the standalone checks with:

```sh
python -m unittest discover -s agent/tests -v
python -m compileall -q agent scripts
```
