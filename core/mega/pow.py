"""MEGA xhashcash proof-of-work solver.

MEGA fronts ``g.api.mega.co.nz`` with a proof-of-work gate. Above a per-IP
command-weight budget the API answers ``HTTP 402`` and hands back::

    X-Hashcash: 1:<easiness>:<unix-ts>:<urlsafe-b64 token>

A client must then find a 4-byte little-endian nonce such that::

    be32(sha256(LE32(nonce) || token * 262144)[:4]) <= threshold

where ``threshold`` is derived from ``easiness`` as::

    (((easiness & 63) << 1) + 1) << (((easiness >> 6) * 7) + 3)

and replay the *identical* request (same ``?id=``) carrying
``X-Hashcash: 1:<token>:<urlsafe-b64 nonce>``.

At ``easiness == 192`` the threshold is ``1 << 24``, i.e. ~1/256 of the space,
so a solve is ~256 hashes of a 12.58 MB buffer. Everything below is derived
from MEGA's own web client (``webclient/js/utils/api.js``, ``gencash``).

Two properties matter for throughput:

* The buffer is allocated once and only the 4 nonce bytes mutate, so hashing
  never reallocates. ``hashlib`` releases the GIL, so a thread pool scales.
* Solves are CPU bound (~1.9 s single threaded, ~0.2 s across 8 threads), so
  concurrency is bounded by a semaphore instead of unbounded task spawning.
"""

from __future__ import annotations

import base64
import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

__all__ = [
    "SolverPool",
    "solve_challenge",
    "parse_challenge",
    "threshold_for",
    "TOKEN_REPEATS",
]

#: Number of times the 48-byte token is repeated in the hashed buffer.
TOKEN_REPEATS = 262_144

#: Hard cap on independent nonces before we give up (~10x the expected work).
_MAX_ATTEMPTS = 1 << 24


def _b64d(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def parse_challenge(header: str) -> tuple[int, int, str]:
    """Split an ``X-Hashcash`` header into ``(version, easiness, token)``."""
    parts = header.strip().split(":")
    if len(parts) != 4:
        raise ValueError(f"malformed X-Hashcash challenge: {header!r}")
    version, easiness, _timestamp, token = parts
    version = int(version)
    if version != 1:
        raise ValueError(f"unsupported X-Hashcash version: {version}")
    if not token:
        raise ValueError("empty X-Hashcash token")
    return version, int(easiness), token


def threshold_for(easiness: int) -> int:
    """Decode ``easiness`` into the integer threshold a digest must fall under.

    Mirrors MEGA's expression, whose JS operator precedence groups as
    ``(((easiness & 63) << 1) + 1) << (((easiness >> 6) * 7) + 3)``.
    """
    if not 0 <= easiness < 256:
        raise ValueError(f"easiness out of range: {easiness}")
    return (((easiness & 63) << 1) + 1) << (((easiness >> 6) * 7) + 3)


def _build_buffer(token: bytes) -> bytearray:
    buf = bytearray(4 + len(token) * TOKEN_REPEATS)
    buf[4:] = token * TOKEN_REPEATS
    return buf


def solve(token: str, easiness: int, threads: int = 1) -> bytes:
    """Find a valid nonce for ``token``. Returns the 4 raw nonce bytes.

    ``threads`` splits the nonce space with a stride so workers never collide.
    """
    threshold = threshold_for(easiness)
    token_bytes = _b64d(token)
    # Expected attempts is space/threshold; give up after a wide margin.
    expected = (1 << 32) / max(threshold, 1)
    limit = min(_MAX_ATTEMPTS, max(4096, int(expected * 64)))

    if threads <= 1:
        buf = _build_buffer(token_bytes)
        view = memoryview(buf)
        nonce = 1
        while nonce < limit:
            buf[0:4] = nonce.to_bytes(4, "little")
            if int.from_bytes(hashlib.sha256(view).digest()[:4], "big") <= threshold:
                return bytes(buf[0:4])
            nonce += 1
        raise TimeoutError(f"no nonce found in {limit} attempts (easiness={easiness})")

    found: Optional[bytes] = None
    lock = threading.Lock()

    def worker(slot: int) -> None:
        nonlocal found
        # Each worker owns its buffer: they all mutate the first 4 bytes, so
        # sharing one would let a thread hash another thread's nonce.
        local = _build_buffer(token_bytes)
        local_view = memoryview(local)
        nonce = slot + 1
        while nonce < limit:
            if found is not None:
                return
            local[0:4] = nonce.to_bytes(4, "little")
            if int.from_bytes(hashlib.sha256(local_view).digest()[:4], "big") <= threshold:
                with lock:
                    if found is None:
                        found = bytes(local[0:4])
                return
            nonce += threads

    pool = ThreadPoolExecutor(max_workers=threads)
    try:
        for done in [pool.submit(worker, i) for i in range(threads)]:
            done.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if found is None:
        raise TimeoutError(f"no nonce found in {limit} attempts (easiness={easiness})")
    return found


def solve_challenge(header: str, threads: int = 1) -> str:
    """Turn a full ``X-Hashcash`` header into the value to echo back."""
    version, easiness, token = parse_challenge(header)
    nonce = solve(token, easiness, threads=threads)
    return f"{version}:{token}:{_b64e(nonce)}"


class SolverPool:
    """Bounded executor for concurrent solves.

    Each solve is itself multi-threaded, so the pool size is
    ``cpu_count // threads_per_solve`` to avoid oversubscribing the CPU.
    """

    def __init__(self, cpu_count: Optional[int] = None, threads_per_solve: Optional[int] = None):
        cpus = cpu_count or os.cpu_count() or 4
        # 8 threads solves in ~0.2s; beyond that we gain queueing, not speed.
        self.threads_per_solve = threads_per_solve or max(1, min(8, cpus // 2))
        self.max_parallel = max(1, cpus // self.threads_per_solve)
        self._sem = threading.BoundedSemaphore(self.max_parallel)
        self._executor = ThreadPoolExecutor(max_workers=self.max_parallel, thread_name_prefix="pow")

    def solve(self, header: str) -> str:
        with self._sem:
            return solve_challenge(header, threads=self.threads_per_solve)

    @property
    def capacity(self) -> int:
        return self.max_parallel

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
