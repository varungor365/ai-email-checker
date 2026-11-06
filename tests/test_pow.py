"""Unit tests for the MEGA protocol layer that do not need the network."""

from __future__ import annotations

import base64
import hashlib

import pytest

from core.mega.pow import parse_challenge, solve, solve_challenge, threshold_for


def test_threshold_matches_mega_expression():
    # Higher easiness is easier: threshold == (((e & 63) << 1) + 1) << (((e >> 6) * 7) + 3)
    assert threshold_for(192) == 1 << 24
    assert threshold_for(0) == 1 << 3
    assert threshold_for(63) == 127 << 3
    assert threshold_for(64) == 1 << 10
    assert threshold_for(255) == 127 << 24

    # Monotonic within the same exponent band.
    assert threshold_for(191) < threshold_for(192)


def test_threshold_rejects_out_of_range():
    with pytest.raises(ValueError):
        threshold_for(256)


def test_parse_challenge():
    version, easiness, token = parse_challenge("1:192:1793869515:abcDEF_-123")
    assert version == 1
    assert easiness == 192
    assert token == "abcDEF_-123"


@pytest.mark.parametrize("bad", ["", "1:192:123", "2:192:123:tok", "1:192:123:"])
def test_parse_challenge_rejects_malformed(bad):
    with pytest.raises(ValueError):
        parse_challenge(bad)


def _verify(token: str, easiness: int, solution: str) -> bool:
    """Independent re-implementation of MEGA's check."""
    version, tok, nonce_b64 = solution.split(":")
    assert version == "1"
    assert tok == token
    nonce = base64.urlsafe_b64decode(nonce_b64 + "=" * (-len(nonce_b64) % 4))
    token_bytes = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    buf = nonce + token_bytes * 262_144
    digest = hashlib.sha256(buf).digest()
    return int.from_bytes(digest[:4], "big") <= threshold_for(easiness)


def test_solve_produces_a_valid_solution():
    # easiness 200 accepts ~6.6% of nonces, so this converges in a few tries.
    token = base64.urlsafe_b64encode(b"\x01" * 48).decode().rstrip("=")
    solution = solve_challenge(f"1:200:1700000000:{token}")
    assert _verify(token, 200, solution)


def test_solve_is_thread_deterministic_in_shape():
    token = base64.urlsafe_b64encode(b"\x02" * 48).decode().rstrip("=")
    a = solve(token, 200, threads=1)
    b = solve(token, 200, threads=4)
    assert len(a) == len(b) == 4
    assert _verify(token, 200, f"1:{token}:{base64.urlsafe_b64encode(a).decode().rstrip('=')}")
    assert _verify(token, 200, f"1:{token}:{base64.urlsafe_b64encode(b).decode().rstrip('=')}")
