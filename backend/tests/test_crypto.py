from datetime import timedelta

import pytest

from app import crypto


def test_canonical_json_is_order_independent_and_compact():
    assert crypto.canonical_json({"b": 1, "a": [1, 2]}) == b'{"a":[1,2],"b":1}'
    assert crypto.canonical_json({"a": 1, "b": 2}) == crypto.canonical_json({"b": 2, "a": 1})


def test_canonical_json_rejects_nan():
    with pytest.raises(ValueError):
        crypto.canonical_json({"x": float("nan")})


def test_agent_id_is_did_plus_16_hex_of_sha256():
    key = crypto.new_private_key()
    pub = crypto.public_key_hex(key)
    agent_id = crypto.agent_id_for(pub)
    assert agent_id == "did:agent:" + crypto.sha256_hex(bytes.fromhex(pub))[:16]
    assert len(agent_id) == len("did:agent:") + 16


def test_private_key_round_trips_through_hex():
    key = crypto.new_private_key()
    again = crypto.private_key_from_hex(crypto.private_key_to_hex(key))
    assert crypto.public_key_hex(again) == crypto.public_key_hex(key)


def test_sign_verify_and_tamper():
    key, other = crypto.new_private_key(), crypto.new_private_key()
    msg = {"action": "bid", "price": 1}
    sig = crypto.sign(key, msg)
    assert crypto.verify(crypto.public_key_hex(key), msg, sig)
    assert not crypto.verify(crypto.public_key_hex(key), {**msg, "price": 2}, sig)  # changed payload
    assert not crypto.verify(crypto.public_key_hex(other), msg, sig)               # wrong key
    assert not crypto.verify(crypto.public_key_hex(key), msg, "zz")                # garbage, no exception
    assert not crypto.verify(crypto.public_key_hex(key), {"x": float("nan")}, sig)


def test_envelope_signature_covers_all_four_fields():
    key = crypto.new_private_key()
    pub = crypto.public_key_hex(key)
    env = crypto.make_envelope(key, crypto.agent_id_for(pub), {"action": "bid"})
    assert crypto.verify(pub, crypto.envelope_body(env), env["signature"])
    for field, value in [("sender_id", "did:agent:0000000000000000"), ("timestamp_iso", "2020-01-01T00:00:00+00:00"),
                         ("nonce", "ab" * 16), ("payload", {"action": "review"})]:
        assert not crypto.verify(pub, crypto.envelope_body({**env, field: value}), env["signature"]), field


def test_make_envelope_requires_action():
    with pytest.raises(ValueError):
        crypto.make_envelope(crypto.new_private_key(), "did:agent:x", {"no": "action"})


def test_freshness_window_both_directions():
    now = crypto.utc_now()
    assert crypto.is_fresh(now.isoformat(), now)
    assert crypto.is_fresh((now - timedelta(seconds=60)).isoformat(), now)
    assert not crypto.is_fresh((now - timedelta(seconds=61)).isoformat(), now)
    assert not crypto.is_fresh((now + timedelta(seconds=61)).isoformat(), now)
    assert not crypto.is_fresh(now.replace(tzinfo=None).isoformat(), now)  # no timezone
    assert not crypto.is_fresh("not a time", now)
