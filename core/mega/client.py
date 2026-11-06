"""Async MEGA transport.

Handles the three things that make MEGA awkward to talk to at volume:

1. The modern login handshake (``us0`` salt -> derived hash -> ``us`` -> RSA
   unwrap of ``csid`` into a ``sid``).
2. ``HTTP 402`` + ``X-Hashcash`` proof-of-work, including the rule that the
   solved header must be replayed on the *same* ``?id=`` request.
3. Command-level backpressure (``-3`` EAGAIN, ``-4`` ERATELIMIT) with
   exponential backoff and jitter.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any, Optional, Sequence

import aiohttp

from .crypto import derive_credentials, unwrap_session_id
from .pow import SolverPool

logger = logging.getLogger(__name__)

API_URL = "https://g.api.mega.co.nz/cs"

# MEGA command return codes we care about (see mega.io/developers).
EAGAIN = -3
ERATELIMIT = -4
ENOENT = -9
EACCESS = -11
ESID = -15
EBLOCKED = -16
ETEMPUNAVAIL = -18

RETRYABLE = {EAGAIN, ERATELIMIT, ETEMPUNAVAIL}
BAD_CREDENTIALS = {ENOENT, EACCESS}

_MAX_POW_ROUNDS = 4

#: Consecutive transport failures before a proxy is taken out of rotation.
PROXY_FAILURE_LIMIT = 3


class MegaTransportError(RuntimeError):
    """Non-retryable HTTP problem (a 4xx other than the PoW gate)."""


class MegaClient:
    """Shared HTTP client with PoW handling and bounded concurrency."""

    def __init__(
        self,
        *,
        concurrency: int = 16,
        solver: Optional[SolverPool] = None,
        proxies: Optional[Sequence[str]] = None,
        timeout: float = 25.0,
        retries: int = 4,
        user_agent: str = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    ) -> None:
        self.concurrency = concurrency
        self.solver = solver or SolverPool()
        self.proxies = list(proxies or [])
        self.timeout = timeout
        self.retries = retries
        self.user_agent = user_agent
        self._session: Optional[aiohttp.ClientSession] = None
        self._sem = asyncio.Semaphore(concurrency)
        self._seq = random.randint(1, 1 << 30)
        self.pow_solves = 0
        self.requests_made = 0
        # proxy -> consecutive failures; dead ones are skipped until reset.
        self._proxy_failures: dict[str, int] = {}


    # -- lifecycle ---------------------------------------------------------
    async def __aenter__(self) -> "MegaClient":
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def start(self) -> None:
        if self._session and not self._session.closed:
            return
        connector = aiohttp.TCPConnector(
            limit=self.concurrency + 8,
            limit_per_host=self.concurrency + 8,
            ttl_dns_cache=300,
            force_close=False,
        )
        self._session = aiohttp.ClientSession(
            connector=connector,
            headers={"User-Agent": self.user_agent, "Content-Type": "application/json"},
            timeout=aiohttp.ClientTimeout(total=self.timeout),
        )

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    # -- transport ---------------------------------------------------------
    def _next_id(self) -> int:
        self._seq = (self._seq + 1) & 0x7FFFFFFF
        return self._seq

    def _pick_proxy(self) -> Optional[str]:
        if not self.proxies:
            return None
        healthy = [p for p in self.proxies if self._proxy_failures.get(p, 0) < PROXY_FAILURE_LIMIT]
        if not healthy:
            # Every proxy is dead: reset the counters and try again rather than
            # silently falling back to a direct connection.
            self._proxy_failures.clear()
            healthy = self.proxies
        return random.choice(healthy)

    def _note_proxy(self, proxy: Optional[str], ok: bool) -> None:
        if proxy is None:
            return
        if ok:
            self._proxy_failures.pop(proxy, None)
        else:
            self._proxy_failures[proxy] = self._proxy_failures.get(proxy, 0) + 1

    async def _send(self, commands: list[dict], sid: Optional[str], rid: int, pow_header: Optional[str]) -> tuple[int, Any]:
        """One HTTP attempt. Returns ``(status, payload)``; 402 payload is the header."""
        assert self._session is not None, "client not started"
        params = {"id": rid}
        if sid:
            params["sid"] = sid
        headers = {"X-Hashcash": pow_header} if pow_header else None
        proxy = self._pick_proxy()

        try:
            async with self._session.post(
                API_URL,
                params=params,
                json=commands,
                headers=headers,
                proxy=proxy,
            ) as resp:
                self.requests_made += 1
                if resp.status == 402:
                    self._note_proxy(proxy, True)
                    return 402, resp.headers.get("X-Hashcash")
                if resp.status != 200:
                    text = await resp.text()
                    self._note_proxy(proxy, resp.status == 429 or resp.status >= 500)
                    # 429 and 5xx are worth retrying; a 4xx will not get better.
                    if resp.status == 429 or resp.status >= 500:
                        raise aiohttp.ClientResponseError(
                            resp.request_info, resp.history, status=resp.status, message=text[:200]
                        )
                    raise MegaTransportError(f"HTTP {resp.status}: {text[:200]}")
                body = await resp.json(content_type=None)
                self._note_proxy(proxy, True)
                return 200, body
        except (aiohttp.ClientError, asyncio.TimeoutError):
            self._note_proxy(proxy, False)
            raise


    async def call(self, commands: list[dict], sid: Optional[str] = None) -> Any:
        """Execute one API command batch, solving PoW and retrying as needed."""
        async with self._sem:
            last_error: Optional[Exception] = None
            for attempt in range(self.retries + 1):
                # The PoW solution is bound to the request id, so it must be
                # minted per logical request and reused across replays.
                rid = self._next_id()
                header: Optional[str] = None
                for _ in range(_MAX_POW_ROUNDS):
                    try:
                        status, payload = await self._send(commands, sid, rid, header)
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        last_error = exc
                        status, payload = 0, None
                        break

                    if status != 402:
                        break
                    if not payload:
                        raise RuntimeError("HTTP 402 without an X-Hashcash challenge")
                    header = await asyncio.to_thread(self.solver.solve, payload)
                    self.pow_solves += 1
                else:
                    raise RuntimeError("proof-of-work rejected after repeated attempts")

                if status == 0:
                    await asyncio.sleep(min(8.0, 0.4 * (2**attempt)) * (0.7 + random.random() * 0.6))
                    continue

                result = payload[0] if isinstance(payload, list) and payload else payload
                if isinstance(result, int) and result in RETRYABLE:
                    last_error = RuntimeError(f"MEGA backpressure: {result}")
                    await asyncio.sleep(min(10.0, 0.5 * (2**attempt)) * (0.7 + random.random() * 0.6))
                    continue
                return result

            if last_error:
                raise last_error
            raise RuntimeError("MEGA call exhausted retries")

    # -- login -------------------------------------------------------------
    async def login(self, email: str, password: str) -> dict:
        """Authenticate and return ``{sid, user_hash, aes_key, ...}``.

        Raises :class:`MegaAuthError` for credential rejections so callers can
        distinguish a bad password from a transport failure.
        """
        email = email.strip().lower()
        account = await self.call([{"a": "us0", "user": email}])
        if not isinstance(account, dict):
            raise MegaAuthError(_describe(account), code=account if isinstance(account, int) else None)

        version = int(account.get("v", 1))
        user_hash, aes_key = await asyncio.to_thread(
            derive_credentials, email, password, version, account.get("s")
        )

        session = await self.call([{"a": "us", "user": email, "uh": user_hash}])
        if not isinstance(session, dict):
            raise MegaAuthError(_describe(session), code=session if isinstance(session, int) else None)

        csid = session.get("csid")
        if not csid or not session.get("k") or not session.get("privk"):
            raise MegaAuthError("login response missing session material")

        sid = await asyncio.to_thread(
            unwrap_session_id, csid, session["k"], session["privk"], aes_key
        )
        return {
            "email": email,
            "sid": sid,
            "version": version,
            "user_hash": user_hash,
            "aes_key": aes_key,
            "master_key": session.get("k"),
            "session": session,
        }

    # -- account details ---------------------------------------------------
    async def storage(self, sid: str) -> dict:
        """Storage quota in bytes: ``{'used': int, 'total': int}``."""
        res = await self.call([{"a": "uq"}], sid=sid)
        if isinstance(res, list) and len(res) >= 2:
            return {"used": int(res[0] or 0), "total": int(res[1] or 0)}
        return {"used": 0, "total": 0}

    async def user_info(self, sid: str) -> dict:
        """Account metadata: type, pro expiry, MFA, transfer quota."""
        res = await self.call([{"a": "ug"}], sid=sid)
        return res if isinstance(res, dict) else {}

    async def file_counts(self, sid: str) -> tuple[int, int]:
        """``(files, folders)`` from the node tree."""
        res = await self.call([{"a": "f", "c": 1}], sid=sid)
        files = folders = 0
        if isinstance(res, dict):
            for node in (res.get("f") or []):
                if isinstance(node, dict):
                    if node.get("t") == 1:
                        folders += 1
                    elif node.get("t") == 0:
                        files += 1
        return files, folders


class MegaAuthError(Exception):
    """Credential rejection (as opposed to a transport failure)."""

    def __init__(self, message: str, code: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code


_DESCRIPTIONS = {
    ENOENT: "invalid credentials (ENOENT)",
    EACCESS: "access denied (EACCESS)",
    EBLOCKED: "account blocked (EBLOCKED)",
    ESID: "session expired (ESID)",
    EAGAIN: "temporary congestion (EAGAIN)",
    ERATELIMIT: "rate limited (ERATELIMIT)",
    ETEMPUNAVAIL: "temporarily unavailable (ETEMPUNAVAIL)",
}


def _describe(code: Any) -> str:
    if isinstance(code, int):
        return _DESCRIPTIONS.get(code, f"MEGA returned {code}")
    return "unexpected MEGA response"
