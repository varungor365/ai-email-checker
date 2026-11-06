"""Scheduler, classification and breaker tests for the MEGA authenticator.

No network: ``MegaClient`` is replaced with an in-memory fake.
"""

from __future__ import annotations

import asyncio

import pytest

from core import mega_authenticator
from core.mega.client import MegaAuthError
from core.mega_authenticator import MegaAuthenticator


class FakeClient:
    """Stand-in for MegaClient with scripted per-email outcomes."""

    def __init__(self, outcomes, delay=0.0):
        self.outcomes = outcomes
        self.delay = delay
        self.requests = 0
        self.active = 0
        self.peak = 0
        self.pow_solves = 0
        self.requests_made = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def login(self, email, password):
        self.requests += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            outcome = self.outcomes[email]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        finally:
            self.active -= 1


def install(monkeypatch, outcomes, delay=0.0):
    holder = {}

    def factory(**kwargs):
        holder["client"] = FakeClient(outcomes, delay=delay)
        return holder["client"]

    monkeypatch.setattr(mega_authenticator, "MegaClient", factory)
    return holder


def accounts(*emails):
    return [{"email": e, "password": "pw"} for e in emails]


def run(auth, combos, **kwargs):
    return asyncio.run(auth.check_accounts(combos, **kwargs))


def test_credential_rejection_is_fail(monkeypatch):
    install(
        monkeypatch,
        {
            "a@x.com": MegaAuthError("invalid credentials (ENOENT)", code=-9),
            "b@x.com": MegaAuthError("access denied (EACCESS)", code=-11),
        },
    )
    auth = MegaAuthenticator(concurrency=2, enrich=False)
    results = run(auth, accounts("a@x.com", "b@x.com"))
    assert [r.status for r in results] == ["fail", "fail"]
    assert auth.get_stats()["fails"] == 2


def test_blocked_account_is_error_not_fail(monkeypatch):
    install(
        monkeypatch,
        {
            "a@x.com": MegaAuthError("account blocked (EBLOCKED)", code=-16),
            "b@x.com": MegaAuthError("unexpected MEGA response", code=None),
        },
    )
    auth = MegaAuthenticator(concurrency=2, enrich=False)
    results = run(auth, accounts("a@x.com", "b@x.com"))
    assert [r.status for r in results] == ["error", "error"]


def test_transport_exception_is_error(monkeypatch):
    install(monkeypatch, {"a@x.com": RuntimeError("connection reset")})
    auth = MegaAuthenticator(concurrency=1, enrich=False)
    results = run(auth, accounts("a@x.com"))
    assert results[0].status == "error"
    assert "transport" in results[0].error


def test_hit_is_enriched_off_the_hot_path(monkeypatch):
    install(monkeypatch, {"a@x.com": {"sid": "s", "master_key": None, "aes_key": (0, 0, 0, 0)}})
    auth = MegaAuthenticator(concurrency=1, enrich=False)
    results = run(auth, accounts("a@x.com"))
    assert results[0].status == "hit"


def test_malformed_credentials_never_reach_the_network(monkeypatch):
    holder = install(monkeypatch, {})
    auth = MegaAuthenticator(concurrency=2, enrich=False)
    results = run(auth, [{"email": "not-an-email", "password": "x"}, {"email": "", "password": ""}])
    assert [r.status for r in results] == ["error", "error"]
    assert holder["client"].requests == 0


def test_max_errors_breaker_stops_early(monkeypatch):
    outcomes = {f"u{i}@x.com": RuntimeError("boom") for i in range(50)}
    install(monkeypatch, outcomes)
    auth = MegaAuthenticator(concurrency=2, enrich=False)
    run(auth, accounts(*outcomes), max_errors=5)
    stats = auth.get_stats()
    assert stats["checked"] < 50
    assert stats["stop_requested"] is True
    assert "errors" in stats["stop_reason"]


def test_stop_after_hits_breaker(monkeypatch):
    outcomes = {f"u{i}@x.com": {"sid": "s", "master_key": None, "aes_key": (0, 0, 0, 0)} for i in range(50)}
    install(monkeypatch, outcomes)
    auth = MegaAuthenticator(concurrency=1, enrich=False)
    results = run(auth, accounts(*outcomes), stop_after_hits=3)
    assert auth.get_stats()["hits"] == 3
    assert len(results) == 3


def test_workers_are_bounded_by_concurrency(monkeypatch):
    holder = install(monkeypatch, {f"u{i}@x.com": RuntimeError("x") for i in range(40)}, delay=0.01)
    auth = MegaAuthenticator(concurrency=4, enrich=False)
    run(auth, accounts(*[f"u{i}@x.com" for i in range(40)]))
    assert holder["client"].peak <= 4


def test_streaming_callback_sees_every_result(monkeypatch):
    install(monkeypatch, {"a@x.com": MegaAuthError("x", code=-9), "b@x.com": MegaAuthError("x", code=-9)})
    seen = []
    auth = MegaAuthenticator(concurrency=2, enrich=False)
    run(auth, accounts("a@x.com", "b@x.com"), on_result=seen.append, retain_all=False)
    assert len(seen) == 2


def test_stats_percentiles():
    auth = MegaAuthenticator(concurrency=1, enrich=False)
    auth.stats["latencies"] = [0.1, 0.2, 0.3, 0.4, 1.0]
    stats = auth.get_stats()
    assert "latencies" not in stats
    assert stats["latency_p50"] <= stats["latency_p95"] <= stats["latency_max"]
    assert stats["latency_max"] == 1.0
