"""Versioned, size-bounded agent identity messages (TLS is always required)."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PROTOCOL_VERSION = 1
try:
    AGENT_VERSION = Path(__file__).with_name("VERSION").read_text(encoding="ascii").strip()
except FileNotFoundError:
    AGENT_VERSION = "0.1.0"
MAX_BODY = 262_144
DOMAIN = b"opencode-stats-agent-check-in-v1\n"


def encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode(value: object, length: int) -> bytes:
    if not isinstance(value, str) or len(value) > length * 2:
        raise ValueError("Invalid identity encoding.")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Invalid identity encoding.") from exc
    if len(raw) != length or encode(raw) != value:
        raise ValueError("Invalid identity encoding.")
    return raw


def identity(public_key: object) -> str:
    return hashlib.sha256(decode(public_key, 32)).hexdigest()


def message(body: dict) -> bytes:
    """Sign all fields except signature, with a protocol-specific domain."""
    return DOMAIN + json.dumps(
        {key: value for key, value in body.items() if key != "signature"},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode("ascii")


def verify(body: dict) -> str:
    if set(body) - {"protocol", "public_key", "nonce", "name", "platform", "version",
                    "invitation", "signature", "capabilities", "results"}:
        raise ValueError("Unsupported check-in fields.")
    if type(body.get("protocol")) is not int or body["protocol"] != PROTOCOL_VERSION:
        raise ValueError("Unsupported agent protocol.")
    for key, limit in (("name", 64), ("version", 32)):
        value = body.get(key)
        if (not isinstance(value, str) or not 1 <= len(value.strip()) <= limit
                or any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise ValueError(f"Invalid agent {key}.")
    if body.get("platform") not in ("windows", "linux"):
        raise ValueError("Supported agent platforms are Windows and Linux.")
    decode(body.get("nonce"), 32)
    invitation = body.get("invitation", "")
    if not isinstance(invitation, str) or len(invitation) > 128:
        raise ValueError("Invalid enrollment code.")
    if invitation:
        decode(invitation, 32)
    capabilities = body.get("capabilities", [])
    if (not isinstance(capabilities, list) or len(capabilities) > 4
            or any(item != "operations_v1" for item in capabilities)):
        raise ValueError("Unsupported agent capabilities.")
    results = body.get("results", [])
    if not isinstance(results, list) or len(results) > 1:
        raise ValueError("An agent may report one bounded operation result per check-in.")
    for result in results:
        if (not isinstance(result, dict)
                or set(result) - {"id", "status", "result", "error"}
                or not isinstance(result.get("id"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", result["id"])
                or result.get("status") not in ("succeeded", "failed", "unknown")
                or not isinstance(result.get("error", ""), str)
                or len(result.get("error", "")) > 500):
            raise ValueError("Invalid agent operation result.")
    public = decode(body.get("public_key"), 32)
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(
            decode(body.get("signature"), 64), message(body))
    except InvalidSignature as exc:
        raise ValueError("Invalid agent signature.") from exc
    return hashlib.sha256(public).hexdigest()
