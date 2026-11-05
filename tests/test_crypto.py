"""Tests for the login crypto helpers (no network)."""

from __future__ import annotations

import base64
import hashlib

import pytest

from core.mega.crypto import derive_credentials, prepare_v1_key, str_to_a32, v1_user_hash


def test_str_to_a32_pads_to_block():
    assert str_to_a32("abcd") == (0x61626364,)
    assert str_to_a32("abc") == (0x61626300,)
    assert len(str_to_a32("abcde")) == 2


def test_v2_derivation_matches_pbkdf2():
    salt = base64.urlsafe_b64encode(b"s" * 16).decode().rstrip("=")
    uh, key = derive_credentials("User@Example.com", "secret", 2, salt)
    derived = hashlib.pbkdf2_hmac("sha512", b"secret", b"s" * 16, 100_000, dklen=32)
    assert uh == base64.urlsafe_b64encode(derived[-16:]).decode().rstrip("=")
    assert key == str_to_a32(derived[:16])


def test_v2_requires_salt():
    with pytest.raises(ValueError):
        derive_credentials("a@b.co", "pw", 2, None)


def test_unknown_version_raises():
    with pytest.raises(ValueError):
        derive_credentials("a@b.co", "pw", 7, None)


def test_v1_derivation_is_deterministic():
    key = prepare_v1_key("hunter2")
    assert key == prepare_v1_key("hunter2")
    assert len(key) == 4
    assert v1_user_hash("a@b.co", key) == v1_user_hash("a@b.co", key)
