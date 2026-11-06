"""MEGA integration package (protocol layer).

Public surface lives in :mod:`core.mega_authenticator` so existing imports keep
working. Internals are split out here so the transport, crypto and the
proof-of-work solver can be unit tested in isolation.
"""

from .client import MegaAuthError, MegaClient
from .pow import SolverPool, solve_challenge, threshold_for

__all__ = [
    "MegaClient",
    "MegaAuthError",
    "SolverPool",
    "solve_challenge",
    "threshold_for",
]
