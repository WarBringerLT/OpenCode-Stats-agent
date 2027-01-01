# Agent wire protocol v1

Enrollment may use a dashboard-issued `os1.<one-use invitation>.<SHA-256 of
public CA DER>` token. The client makes one unauthenticated GET to
`/agent/v1/trust` for public CA material only, pins it against the token
fingerprint, and then starts the existing signed check-in protocol over
chain/hostname-verified HTTPS. This is not trust-on-first-use; the token comes
from the authenticated owner dashboard. Never send the invitation or other
secrets over the bootstrap GET. Keep the one-use token out of logs and protect
command-line process listings/container specifications. The server stores only
the invitation digest; the agent stores the pinned public CA, not the token.

This repository owns the agent runtime, its local execution policy, tests,
version and releases. [OpenCode Stats](https://github.com/WarBringerLT/OpenCode-Stats)
owns enrollment approval, the restricted HTTPS listener, operation queue and
dashboard. Neither repository imports the other's implementation.

The agent implementation is `agent/protocol.py`; the dashboard counterpart is
`agent_protocol.py`. Keep the wire contract and conformance fixtures compatible
when either changes. Runtime versions advance independently of protocol version.
Breaking wire changes require explicit version negotiation, not silent fallback.

## Authenticated check-in

1. Over verified HTTPS, POST `{"public_key": "<base64url>"}` to
   `/agent/v1/challenge`. The server returns `nonce` and `protocol: 1`.
2. POST a signed JSON object to `/agent/v1/check-in` containing `protocol`,
   `public_key`, `nonce`, `name`, `platform`, `version`, and `signature`.
   Enrollment optionally includes `invitation`. Configured clients additionally
   include `capabilities: ["operations_v1"]` and at most one item in `results`.
3. The public key is 32 raw Ed25519 bytes, nonce 32 bytes, and signature 64 bytes,
   encoded as canonical unpadded URL-safe base64. The agent ID is lowercase
   SHA-256 hex of the raw public key.
4. Sign all fields except `signature`, using sorted JSON keys, compact comma/colon
   separators, ASCII escaping, and no non-finite JSON numbers, prefixed by these
   exact bytes: `opencode-stats-agent-check-in-v1\n`.
5. Challenges are single-use, expire after 60 seconds, and are bound to the key
   fingerprint and observed source IP. Failed proofs also consume the challenge.

Serialization-only conformance fixture (not a complete authenticated request):

```text
Input:  {"protocol": 1, "name": "Fixture"}
Bytes:  opencode-stats-agent-check-in-v1\n{"name":"Fixture","protocol":1}
```

Metadata limits: name 64 characters, version 32; platform is `windows` or `linux`.
An invitation encodes 32 random bytes. Control characters, unknown fields,
unknown capabilities, and unsupported protocol versions are refused.

The server's response includes membership status, ID, protocol and heartbeat
interval. Approval is separate from invitation consumption. Unapproved clients
must never execute work or receive model definitions. Dashboard owner passwords,
bearer tokens and session keys are never agent credentials.

## Operations and results

Approved locally configured clients may receive at most one `operations` item
per check-in. It has `id` (32 lowercase hex characters), `name`, object `payload`
and an absolute `expires_at` deadline. Allowed verbs are describe, folder/model
discovery, executable inspection, desired-state reconciliation, snapshots, and
owned-model start/stop/restart/disable/remove. No shell or host power control.

Before any effect, enforce the agent-local policy and durably record the ID and
payload digest. A duplicate ID cannot repeat an effect or change payload. An
uncertain outcome across restart is `unknown`, never assumed successful or
automatically replayed. Expired operations do not execute.

A signed result contains `id`, `status` (`succeeded`, `failed`, `unknown`), optional
`result`, and an optional error string up to 500 characters. The server returns
`acknowledged` IDs; retain a pending result until acknowledged. The master must
isolate results by agent identity and never overwrite terminal outcomes.

The dedicated transport body ceiling is 256 KiB. Agent output is independently
bounded; large scans/catalogs must fail clearly or use a narrower query.
Dashboard restart loses pending operations rather than replaying side effects.
Connection loss/revocation does not guarantee already running models stop.

`remote_execution: false` currently keeps normal dashboard LLM-editor targeting
gated; `operations_v1` independently enables the explicit backend operations.
Inference traffic is separate from this protocol.

## Contribution and release boundary

Make runtime/policy/service/update changes in **OpenCode-Stats-agent**. Make
dashboard/server/routing changes in **OpenCode-Stats**. Tests must run independently;
do not restore cross-checkout imports, copied build scripts or bundled runtime
trees to the dashboard repository.

Use a feature branch and PR against `master`. Both platform checks are required.
Only a matching tested, non-draft, in-repository owner PR is auto-merged. A merged
commit is tested again before its independent agent release is published. Do not
manually bump source VERSION or publish tags from a feature branch.
