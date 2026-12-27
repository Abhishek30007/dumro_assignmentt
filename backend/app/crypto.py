"""Pure crypto helpers: Ed25519 keys, canonical JSON, agent IDs, signed envelopes.

No database, no network, no clock reads unless the caller passes `now`. Everything here is plain data in,
plain data out, so it can be tested and explained line by line.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

FRESHNESS_WINDOW_S = 60
ENVELOPE_SIGNED_FIELDS = ("sender_id", "timestamp_iso", "nonce", "payload")


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON bytes: sorted keys, no spaces, UTF-8, NaN/Infinity rejected (raises ValueError)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def new_private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def private_key_from_hex(hex_seed: str) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(hex_seed))


def private_key_to_hex(key: Ed25519PrivateKey) -> str:
    raw = key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    return raw.hex()


def public_key_hex(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def agent_id_for(public_key_hex_str: str) -> str:
    """`did:agent:` + first 16 hex chars of SHA-256(raw public key bytes)."""
    return "did:agent:" + sha256_hex(bytes.fromhex(public_key_hex_str))[:16]


def sign(key: Ed25519PrivateKey, obj: Any) -> str:
    return key.sign(canonical_json(obj)).hex()


def verify(public_key_hex_str: str, obj: Any, signature_hex: str) -> bool:
    """True only if `signature_hex` is a valid Ed25519 signature of canonical_json(obj). Never raises."""
    try:
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex_str))
        pub.verify(bytes.fromhex(signature_hex), canonical_json(obj))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# ---------- Agent cards ----------

def card_body(card: dict[str, Any]) -> dict[str, Any]:
    """The part of a card that its signature covers: everything except `signature`."""
    return {k: v for k, v in card.items() if k != "signature"}


def sign_card(key: Ed25519PrivateKey, body: dict[str, Any]) -> dict[str, Any]:
    return {**body, "signature": sign(key, body)}


# ---------- Envelopes ----------

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def envelope_body(envelope: dict[str, Any]) -> dict[str, Any]:
    """The four fields an envelope signature covers."""
    return {k: envelope[k] for k in ENVELOPE_SIGNED_FIELDS}


def make_envelope(
    key: Ed25519PrivateKey,
    sender_id: str,
    payload: dict[str, Any],
    now: datetime | None = None,
    nonce: str | None = None,
) -> dict[str, Any]:
    """Build and sign `{sender_id, timestamp_iso, nonce, payload, signature}`. `payload` must name an `action`."""
    if "action" not in payload:
        raise ValueError("payload must name an action")
    body = {
        "sender_id": sender_id,
        "timestamp_iso": (now or utc_now()).isoformat(),
        "nonce": nonce or secrets.token_hex(16),
        "payload": payload,
    }
    return {**body, "signature": sign(key, body)}


def parse_timestamp(timestamp_iso: str) -> datetime | None:
    """Timezone-aware datetime, or None if the string is not a valid ISO timestamp with a timezone."""
    try:
        ts = datetime.fromisoformat(timestamp_iso)
    except (ValueError, TypeError):
        return None
    return ts if ts.tzinfo is not None else None


def is_fresh(timestamp_iso: str, now: datetime, window_s: int = FRESHNESS_WINDOW_S) -> bool:
    """Within +/- window_s of now. Future timestamps beyond the window are rejected too."""
    ts = parse_timestamp(timestamp_iso)
    return ts is not None and abs((now - ts).total_seconds()) <= window_s
