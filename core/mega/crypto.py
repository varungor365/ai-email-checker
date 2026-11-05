"""MEGA login cryptography.

MEGA never sees the password. The client derives a login hash and an AES key,
sends only the hash, and then uses the AES key to unwrap the master key and the
RSA private key before decrypting the session id out of ``csid``.

Two account generations exist:

* ``v == 2`` -- salt returned by ``us0``; ``PBKDF2-HMAC-SHA512`` (100k rounds)
  over the password; ``uh`` is urlsafe-base64 of the derived tail; the AES key
  is the first 16 bytes.
* ``v == 1`` -- legacy, saltless; an AES-CBC key-stretching loop (0x10000
  rounds) plus a hash loop.

All primitives here are `AES-128-CBC` with a zero IV and big-endian 32-bit word
packing, matching MEGA's implementation.
"""

from __future__ import annotations

import base64
import hashlib
import struct
from typing import Sequence

from Crypto.Cipher import AES
from Crypto.Math.Numbers import Integer
from Crypto.PublicKey import RSA

_EMPTY_IV = b"\0" * AES.block_size
_V1_KEY: tuple[int, ...] = (0x93C467E3, 0x7DB0C7A4, 0xD1BE3F81, 0x0152CB56)


def b64d(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _pad(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % AES.block_size)


def _pad4(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % 4)


def str_to_a32(data: str | bytes) -> tuple[int, ...]:
    """Pack into big-endian 32-bit words, zero-padded to a word boundary.

    MEGA pads to 4 bytes here; the 16-byte padding used for AES operands is a
    separate concern (see ``_pad``). Getting this wrong silently breaks every
    version-1 login, which is why it is pinned by a test.
    """
    raw = _pad4(data.encode() if isinstance(data, str) else data)
    return struct.unpack(f">{len(raw) // 4}I", raw)


def a32_to_bytes(array: Sequence[int]) -> bytes:
    return struct.pack(f">{len(array)}I", *array)


def _cbc_encrypt_a32(data: Sequence[int], key: Sequence[int]) -> tuple[int, ...]:
    out = AES.new(a32_to_bytes(key), AES.MODE_CBC, _EMPTY_IV).encrypt(a32_to_bytes(data))
    return str_to_a32(out)


def _cbc_decrypt(data: bytes, key: bytes) -> bytes:
    return AES.new(key, AES.MODE_CBC, _EMPTY_IV).decrypt(data)


def prepare_v1_key(password: str) -> tuple[int, ...]:
    """Legacy AES key stretching for account version 1."""
    arr = str_to_a32(password)
    pkey = _V1_KEY
    for _ in range(0x10000):
        for j in range(0, len(arr), 4):
            block = [0, 0, 0, 0]
            for i in range(4):
                if i + j < len(arr):
                    block[i] = arr[i + j]
            pkey = _cbc_encrypt_a32(pkey, block)
    return pkey


def v1_user_hash(email: str, aes_key: Sequence[int]) -> str:
    h32 = [0, 0, 0, 0]
    s32 = str_to_a32(email)
    for i, word in enumerate(s32):
        h32[i % 4] ^= word
    for _ in range(0x4000):
        h32 = list(_cbc_encrypt_a32(h32, aes_key))
    return b64e(a32_to_bytes((h32[0], h32[2])))


def derive_credentials(email: str, password: str, version: int, salt: str | None) -> tuple[str, tuple[int, ...]]:
    """Return ``(user_hash, aes_key)`` for an account of the given version."""
    email = email.lower()
    if version == 2:
        if not salt:
            raise ValueError("v2 account without salt")
        derived = hashlib.pbkdf2_hmac("sha512", password.encode(), b64d(salt), 100_000, dklen=32)
        return b64e(derived[-16:]), str_to_a32(derived[:16])
    if version == 1:
        key = prepare_v1_key(password)
        return v1_user_hash(email, key), key
    raise ValueError(f"unsupported MEGA account version: {version}")


def decrypt_a32(array: Sequence[int], key: Sequence[int]) -> tuple[int, ...]:
    out = b"".join(
        _cbc_decrypt(a32_to_bytes(array[i : i + 4]), a32_to_bytes(key))
        for i in range(0, len(array), 4)
    )
    return str_to_a32(out)


def _mpi_to_int(data: bytes) -> int:
    return int.from_bytes(data[2:], "big")


def _rsa_from_private_key(private_key: bytes) -> RSA.RsaKey:
    """Parse the four concatenated MPIs that make up MEGA's private key blob."""
    components = []
    for _ in range(4):
        bit_len = (private_key[0] << 8) | private_key[1]
        chunk = bit_len // 8 + 2
        components.append(_mpi_to_int(private_key[:chunk]))
        private_key = private_key[chunk:]
    p, q, d, u = components
    n = p * q
    phi = (p - 1) * (q - 1)
    e = int(Integer(d).inverse(phi))
    return RSA.construct((n, e, d, p, q, u), consistency_check=True)


def unwrap_session_id(csid: str, master_key_b64: str, private_key_b64: str, aes_key: Sequence[int]) -> str:
    """Decrypt ``csid`` into the ``sid`` used on subsequent API calls."""
    master_key = decrypt_a32(str_to_a32(b64d(master_key_b64)), aes_key)
    private_key = a32_to_bytes(decrypt_a32(str_to_a32(b64d(private_key_b64)), master_key))
    rsa_key = _rsa_from_private_key(private_key)

    encrypted = _mpi_to_int(b64d(csid))
    decrypted = int(rsa_key._decrypt(encrypted))
    sid_bytes = decrypted.to_bytes((decrypted.bit_length() + 7) // 8 or 1, "big")
    return b64e(sid_bytes[:43])
