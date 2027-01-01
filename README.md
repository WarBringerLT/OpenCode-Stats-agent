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
4. Run setup with `--enrollment-token TOKEN_FROM_DASHBOARD`. It automatically
   downloads the public CA and verifies the fingerprint in the token before
   sending the invitation. No certificate copying or interactive prompt is
   needed. Keep this process running.
5. Approve, deny or block the pending request in the dashboard. If possible,
   compare the printed agent fingerprint before approval. Do not approve unknown
   requests: anyone with the one-use token could request approval.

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

Reconnect with `agent/client.py run` using the same local state. Running
`setup` again with the same saved server is idempotent and does not resend a
used token, useful for container restarts with a persistent state volume.
After denial/expiry, create a fresh token and use
`run --enroll --enrollment-token NEW_TOKEN`. A token for a different CA fails
closed; never silently change saved trust or the agent identity. Blocked or
revoked identities cannot re-enroll. Ctrl+C stops the client.

`--server https://PRIVATE_IP:PORT` remains an alternative to `--host`/`--port`.
Legacy setups may still use `--ca /trusted/ca.crt` with the original interactive
invitation prompt. For automatic TLS, the only unauthenticated request downloads
the public CA; its hash is checked against the owner-delivered token before any
secret or signed check-in is sent. Subsequent requests validate the TLS chain
and hostname. The token is a bearer secret in command arguments: protect shell
history, container definitions, and process listings; never put it in logs.
The token is never persisted in `connection.json`. Server and agent keys are
generated and kept locally; the existing Ed25519 signed challenge protocol
provides client identity. TLS supplies authenticated encrypted transport rather
than an improvised RSA/AES application protocol.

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

Executable and model roots must already exist, be absolute paths visible to the
agent process, and be separate. Mount a NAS in the host/container first, then
approve its mapped path with `--model-root` on **each** agent; the WebUI folder
browser can navigate approved roots and select shared GGUFs without downloading
copies. Direct UNC paths are not supported. Repeat `--executable` or
`--model-root` for up to eight entries. On Windows, ensure the agent service
account can see the mapped drive; on Linux/Docker, use the path inside the
container.
Do not approve interpreters/shells, writable model directories as executable
locations, or executables you do not trust. Run under an unprivileged account.
The default model bind policy is `127.0.0.1`; exposing inference requires a
deliberate local `--bind-host PRIVATE_IP` permission and appropriate network
protection. `--max-models` defaults to eight.

For optional Hugging Face downloads, add a separate **agent-local cache** folder
as both `--model-root /path/to/cache` and `--download-root /path/to/cache`
when running `configure`. Download roots must exactly match approved model
roots; leave out `--download-root` to deny downloads. The WebUI also requires
an explicit **Allow this server to download** checkbox. Downloads use the
approved llama-server executable and its Hugging Face option, not a dashboard
file transfer. Ensure adequate disk space and network access on that agent.
For example, add `--model-root C:\ModelCache --download-root C:\ModelCache`
to the Windows configuration command, or
`--model-root /var/cache/llama --download-root /var/cache/llama` to Linux;
create those folders first and configure with the client stopped.
The first operation acknowledges the definition, not the download or readiness:
refresh the agent's model snapshot in **Agents** to inspect starting, running,
or failed state and recent logs.

The main server cannot change `agent/data/policy.json`. Folder/model queries
stay within configured roots; executable inspection and launches use exact
approved executable paths. Environment overrides, arbitrary extra flags,
file-writing options and model deletion remain denied. Stop owned models and
the client before reviewing policy changes locally.

Approved configured agents expose **Inspect resources** in the Agents dashboard.
The authenticated operations API additionally supports bounded desired-state
reconciliation, snapshots, and owned-model start/stop/restart/disable/remove.
These controls are also available through the normal LLM editor's remote targeting.
Remove deletes a definition, never a model file.

Operations have IDs and deadlines. Duplicate delivery cannot repeat side effects;
an uncertain result across a connection-client restart is reported as unknown
instead of silently replayed. Desired settings are encrypted locally. The
operation journal stores IDs/hashes/status only, not console output. Dashboard
restart loses outstanding operations instead of replaying them. After an unknown
outcome, inspect model state before issuing a new action.

Start/restart revalidates the complete candidate definition set against local
policy and distinct enabled inference ports before saving or touching processes.
Stop/disable/remove remain available for owned definitions if model files have
disappeared. Desired-state writes commit before in-memory state changes or
supervisor calls; a failed write leaves the previous desired state intact.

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

See [the protocol and cross-repository contribution contract](docs/protocol.md)
before changing compatibility or moving code between the two repositories.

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
