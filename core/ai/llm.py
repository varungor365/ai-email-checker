"""Shared LLM transport for the AI-backed components.

Normalises a local Ollama daemon and any hosted OpenAI-compatible endpoint
behind one small interface.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Dict, List, Mapping, Optional

import aiohttp

logger = logging.getLogger(__name__)

__all__ = [
    "LLMClient",
    "LLMError",
    "OllamaClient",
    "OpenAICompatibleClient",
    "from_env",
    "parse_json_block",
]

DEFAULT_TIMEOUT = 120.0
RETRIES = 2


class LLMError(RuntimeError):
    """Raised when an LLM backend cannot be reached or returns garbage."""


class LLMClient:
    """Abstract async LLM client. Build one with :func:`from_env`."""

    backend: str = "none"
    model: str = ""

    async def generate(
        self,
        prompt: str,
        *,
        temperature: float = 0.3,
        max_tokens: int = 500,
        system: Optional[str] = None,
    ) -> str:
        raise NotImplementedError

    async def generate_json(
        self,
        prompt: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 500,
        system: Optional[str] = None,
    ) -> Optional[Any]:
        """Generate, then parse the first JSON value in the reply."""
        text = await self.generate(
            prompt, temperature=temperature, max_tokens=max_tokens, system=system
        )
        return parse_json_block(text)

    async def close(self) -> None:
        """Release the underlying HTTP session, if any."""

    async def __aenter__(self) -> "LLMClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


class OpenAICompatibleClient(LLMClient):
    """A hosted OpenAI-compatible chat completions endpoint."""

    backend = "openai"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._session: Optional[aiohttp.ClientSession] = None

    async def _ensure(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                }
            )
        return self._session

    async def generate(
        self,
        prompt: str,
        *,
        temperature: float = 0.3,
        max_tokens: int = 500,
        system: Optional[str] = None,
    ) -> str:
        session = await self._ensure()
        messages: List[Dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }

        # Reasoning models (GLM, DeepSeek-R1 style) spend completion tokens in
        # ``reasoning_content`` before writing ``content``. A small budget can
        # be exhausted mid-thought, which returns HTTP 200 with empty content
        # and ``finish_reason: length``; widen the budget and retry, and only
        # fall back to the reasoning text if the model still never answers.
        fallback_text = ""
        last_error: Optional[Exception] = None
        # Reasoning models can legitimately think for minutes; scale the
        # per-request deadline with the completion budget instead of failing
        # every wide request at the default timeout.
        request_timeout = max(
            self.timeout, min(600.0, 2.0 + payload["max_tokens"] * 0.15)
        )
        for _ in range(2):
            last_error = None
            try:
                async with session.post(
                    f"{self.base_url}/chat/completions",
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=request_timeout),
                ) as resp:
                    body = await resp.text()
                    if resp.status == 429 or resp.status >= 500:
                        last_error = LLMError(f"HTTP {resp.status}: {body[:200]}")
                    elif resp.status != 200:
                        raise LLMError(f"HTTP {resp.status}: {body[:300]}")
                    else:
                        data = json.loads(body)
                        choices = data.get("choices") or []
                        if not choices:
                            raise LLMError(f"empty choices: {body[:200]}")
                        message = choices[0].get("message") or {}
                        text = (message.get("content") or "").strip()
                        if text:
                            return text
                        fallback_text = fallback_text or (
                            message.get("reasoning_content") or ""
                        ).strip()
                        if choices[0].get("finish_reason") == "length":
                            payload["max_tokens"] = max(payload["max_tokens"] * 4, 4096)
                            continue
                        last_error = LLMError(f"empty completion: {body[:200]}")
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                detail = str(exc) or type(exc).__name__
                last_error = LLMError(f"request failed: {detail}")
            if last_error is None:
                break
            await asyncio.sleep(1.5)

        if last_error:
            raise LLMError(f"{self.base_url} unavailable: {last_error}")
        return fallback_text

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None


class OllamaClient(LLMClient):
    """A local Ollama daemon."""

    backend = "ollama"

    def __init__(self, host: str, model: str, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.host = host.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._session: Optional[aiohttp.ClientSession] = None

    async def _ensure(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def generate(
        self,
        prompt: str,
        *,
        temperature: float = 0.3,
        max_tokens: int = 500,
        system: Optional[str] = None,
    ) -> str:
        session = await self._ensure()
        text = f"{system}\n\n{prompt}" if system else prompt
        async with session.post(
            f"{self.host}/api/generate",
            json={
                "model": self.model,
                "prompt": text,
                "stream": False,
                "options": {"temperature": temperature, "num_predict": max_tokens},
            },
            timeout=aiohttp.ClientTimeout(total=self.timeout),
        ) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise LLMError(f"ollama HTTP {resp.status}: {body[:200]}")
            data = await resp.json()
        return data.get("response", "")

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None


def parse_json_block(text: str) -> Optional[Any]:
    """Extract the first balanced JSON object or array from a model reply.

    Models like to wrap answers in prose or fenced code blocks, so plain
    json.loads is too strict unless temperature is exactly zero.
    """
    if not text:
        return None

    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    for part in stripped.split("```"):
        candidate = part.strip()
        if candidate.lower().startswith("json"):
            candidate = candidate[4:].strip()
        if candidate[:1] in "{[":
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue

    starts = [i for i, ch in enumerate(stripped) if ch in "{["]
    if not starts:
        return None
    end = max(stripped.rfind("}"), stripped.rfind("]"))
    if end <= starts[0]:
        return None
    try:
        return json.loads(stripped[starts[0] : end + 1])
    except json.JSONDecodeError:
        return None


def from_env(env: Optional[Mapping[str, str]] = None) -> Optional[LLMClient]:
    """Build a client from the environment, or None if unconfigured."""
    environ = os.environ if env is None else env

    base = environ.get("LLM_BASE_URL") or environ.get("OPENAI_BASE_URL")
    key = environ.get("LLM_API_KEY") or environ.get("OPENAI_API_KEY")
    model = environ.get("LLM_MODEL") or environ.get("OPENAI_MODEL")
    if base and key:
        return OpenAICompatibleClient(base, key, model or "gpt-4o-mini")

    host = environ.get("OLLAMA_HOST")
    if host:
        return OllamaClient(host, environ.get("OLLAMA_MODEL", "mistral"))

    return None

