"""HTTP adapters for real models (ADR 0007). Needs the `live` extra (httpx).

- `OpenAICompatibleAdapter`: Chat Completions wire format, one class for many providers.
- `AnthropicAdapter`: the native Messages API.

Both implement `LLMAdapter` and `BudgetAware`. Keys travel only in request headers, are never
put in URLs, messages, records or `repr`; every error text is redacted.
"""

from __future__ import annotations

import email.utils
import json
import math
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from ..errors import MagisterError
from ..llm import LLMResponse
from .config import (
    ModelsConfigError,
    Price,
    ResolvedProvider,
    Secret,
    expanded_base_url,
    is_loopback,
)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504, 529})
_KEY_SHAPES = re.compile(
    r"(sk-ant-[A-Za-z0-9_\-]{6,}|sk-[A-Za-z0-9_\-]{6,}|gsk_[A-Za-z0-9]{6,}|AIza[0-9A-Za-z_\-]{10,}"
    r"|nvapi-[A-Za-z0-9_\-]{6,}|(?i:bearer)\s+[A-Za-z0-9._~+/\-]{6,}=*)"
)


class ProviderError(MagisterError):
    """A provider call failed. The message is redacted and short; it never holds the key."""


class BudgetExceededError(ProviderError):
    """The provider's own budget cap (`budget_usd` in the models config) would be exceeded."""


class LiveExtraMissing(MagisterError):
    """The `live` extra (httpx) is not installed."""


def redact(text: str, secrets: list[str] | None = None) -> str:
    """Remove configured secrets and common key shapes from a text."""
    for secret in secrets or []:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "***")
    return _KEY_SHAPES.sub("***", text)


def _httpx() -> Any:
    try:
        import httpx  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        raise LiveExtraMissing(
            "real models need the live extra: pip install 'magister[live]'"
        ) from None
    return httpx


class SpendLedger:
    """What one provider has spent in this process, against its optional cap."""

    def __init__(self, cap_usd: float | None) -> None:
        self.cap_usd = cap_usd
        self._spent = 0.0
        self._lock = threading.Lock()

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return self._spent

    def charge(self, usd: float) -> None:
        with self._lock:
            self._spent = round(self._spent + max(usd, 0.0), 8)

    def remaining(self) -> float | None:
        if self.cap_usd is None:
            return None
        with self._lock:
            return round(self.cap_usd - self._spent, 8)


@dataclass(frozen=True)
class _Reply:
    text: str
    model_version: str
    tokens_in: int | None
    tokens_out: int | None


def estimate_input_tokens(system: str, prompt: str) -> int:
    """Conservative: one token per 3 UTF-8 bytes (CJK: one per character), plus overhead."""
    return math.ceil(len((system + prompt).encode("utf-8")) / 3) + 16


class _HTTPAdapter:
    path = ""

    def __init__(
        self,
        provider: ResolvedProvider,
        *,
        env: Mapping[str, str],
        ledger: SpendLedger | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        transport: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._httpx = _httpx()
        self.provider = provider.name
        self._cfg = provider.config
        self.model = model or provider.model or ""
        if not self.model:
            raise ModelsConfigError(f"provider {provider.name}: no model configured")
        if provider.requires_key and provider.key is None:
            env_name = provider.api_key_env
            where = f"environment variable {env_name}" if env_name else "key"
            raise ModelsConfigError(f"provider {provider.name}: {where} is not set")
        self._key: Secret | None = provider.key
        self._url = expanded_base_url(provider, env) + self.path
        self._max_tokens = max_tokens or self._cfg.max_tokens
        self._tokens_field = provider.max_tokens_field
        self._price: Price | None = provider.price(self.model)
        self._ledger = ledger if ledger is not None else SpendLedger(self._cfg.budget_usd)
        self._sleep = sleep
        host = urlsplit(self._url).hostname or ""
        self._client = self._httpx.Client(
            timeout=self._httpx.Timeout(self._cfg.timeout_s),
            follow_redirects=False,  # a redirect is an error, never followed with the key
            transport=transport,
            trust_env=not is_loopback(host),  # local models: never through a proxy
        )

    def __repr__(self) -> str:
        return f"{type(self).__name__}(provider={self.provider!r}, model={self.model!r})"

    def close(self) -> None:
        self._client.close()

    # ---------------------------------------------------------------- cost
    @property
    def cost_basis(self) -> str:
        if self._price is not None:
            return "priced"
        return "assumed" if self._cfg.assume_price is not None else "cap"

    def _cost(self, tokens_in: int, tokens_out: int) -> float:
        price = self._price or self._cfg.assume_price
        if price is None:
            return self._cfg.max_call_cost_usd
        return round((tokens_in * price.input + tokens_out * price.output) / 1_000_000, 8)

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return self._cost(estimate_input_tokens(system, prompt), self._max_tokens)

    def remaining_budget_usd(self) -> float | None:
        return self._ledger.remaining()

    # ---------------------------------------------------------------- calls
    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        worst = self.estimate_max_cost_usd(system=system, prompt=prompt)
        left = self._ledger.remaining()
        if left is not None and worst > left:
            raise BudgetExceededError(
                f"{self.provider}: budget cap reached (next call up to ${worst:.6f}, "
                f"${max(left, 0):.6f} left of ${self._ledger.cap_usd:.4f})"
            )
        started = time.monotonic()
        body = self._post(self._body(system, prompt), worst)
        reply = self._parse(body)
        latency = int((time.monotonic() - started) * 1000)
        tokens_in = reply.tokens_in
        tokens_out = reply.tokens_out
        if tokens_in is None or tokens_out is None:  # no usage reported: assume the worst
            tokens_in = estimate_input_tokens(system, prompt)
            tokens_out = self._max_tokens
        cost = self._cost(tokens_in, tokens_out)
        self._ledger.charge(cost)
        return LLMResponse(
            text=reply.text,
            provider=self.provider,
            model=self.model,
            model_version=reply.model_version[:120] or self.model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            latency_ms=latency,
            cost_basis=self.cost_basis,
        )

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _body(self, system: str, prompt: str) -> dict[str, Any]:
        raise NotImplementedError

    def _parse(self, body: bytes) -> _Reply:
        raise NotImplementedError

    def _secrets(self) -> list[str]:
        return [self._key.reveal()] if self._key is not None else []

    def _fail(self, message: str) -> ProviderError:
        return ProviderError(redact(f"{self.provider}: {message}", self._secrets())[:400])

    def _post(self, payload: dict[str, Any], worst_case: float) -> bytes:
        """POST with bounded retries. Errors are built outside `except` blocks so the httpx
        exception (which holds the request and its headers) is never chained."""
        httpx = self._httpx
        attempts = self._cfg.max_retries + 1
        for attempt in range(attempts):
            problem: str | None = None
            charge_worst = False
            retry = False
            status = 0
            data = b""
            retry_after: str | None = None
            try:
                with self._client.stream(
                    "POST", self._url, json=payload, headers=self._headers()
                ) as response:
                    status = response.status_code
                    retry_after = response.headers.get("retry-after")
                    data = self._read_capped(response)
            except _TooLarge:
                problem, charge_worst = "response larger than max_response_bytes", True
            except (httpx.ConnectError, httpx.ConnectTimeout):
                problem, retry = "cannot connect", True  # nothing was sent: safe to retry
            except httpx.TimeoutException:
                problem, charge_worst = "timed out (the provider may still bill it)", True
            except httpx.HTTPError as exc:
                problem, charge_worst = f"transport error ({type(exc).__name__})", True
            if problem is None and status == 200:
                return data
            if problem is None:
                retry = status in RETRY_STATUSES
                problem = f"HTTP {status}{self._error_detail(data)}"
            if charge_worst:
                self._ledger.charge(worst_case)  # outcome unknown: assume it was billed
                raise self._fail(problem)
            if not retry or attempt == attempts - 1:
                raise self._fail(problem + (f" after {attempt + 1} attempts" if retry else ""))
            wait = self._wait(attempt, retry_after)
            if wait is None:
                raise self._fail(f"{problem}; Retry-After exceeds max_retry_wait_s")
            self._sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    def _read_capped(self, response: Any) -> bytes:
        cap = self._cfg.max_response_bytes
        length = response.headers.get("content-length")
        if length and length.isdigit() and int(length) > cap:
            raise _TooLarge
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > cap:
                raise _TooLarge
            chunks.append(chunk)
        return b"".join(chunks)

    def _wait(self, attempt: int, retry_after: str | None) -> float | None:
        cap = float(self._cfg.max_retry_wait_s)
        wait: float = min(0.5 * 2**attempt, cap)
        if retry_after:
            value = retry_after.strip()
            asked: float | None = None
            if re.fullmatch(r"\d{1,6}(\.\d+)?", value):
                asked = float(value)
            else:
                try:
                    when = email.utils.parsedate_to_datetime(value)
                    asked = max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError):
                    asked = None
            if asked is not None:
                if asked > cap:
                    return None
                wait = asked
        return wait

    def _error_detail(self, data: bytes) -> str:
        try:
            obj = json.loads(data[:20_000])
        except (ValueError, UnicodeDecodeError):
            return ""
        err = obj.get("error") if isinstance(obj, dict) else None
        if isinstance(err, dict):
            kind = err.get("type") or err.get("code") or ""
            msg = err.get("message") or ""
            text = f"{kind}: {msg}" if kind else str(msg)
        elif isinstance(err, str):
            text = err
        else:
            return ""
        text = "".join(ch if ch.isprintable() else " " for ch in str(text))[:200]
        return f" ({text})" if text.strip() else ""

    def _json(self, body: bytes) -> dict[str, Any]:
        try:
            obj = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise self._fail("the response is not valid JSON") from None
        if not isinstance(obj, dict):
            raise self._fail("the response is not a JSON object")
        return obj

    def _count(self, usage: Any, *names: str) -> int | None:
        if not isinstance(usage, dict):
            return None
        total = 0
        found = False
        for name in names:
            value = usage.get(name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise self._fail(f"usage.{name} is not a non-negative integer")
            total += value
            found = True
        return total if found else None


class _TooLarge(Exception):
    pass


class OpenAICompatibleAdapter(_HTTPAdapter):
    """Chat Completions (`POST {base_url}/chat/completions`, `Authorization: Bearer`)."""

    path = "/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers = {"content-type": "application/json", "accept": "application/json"}
        if self._key is not None:
            headers["authorization"] = f"Bearer {self._key.reveal()}"
        return headers

    def _body(self, system: str, prompt: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            self._tokens_field: self._max_tokens,
            "stream": False,
        }
        if self._cfg.temperature is not None:
            body["temperature"] = self._cfg.temperature
        return body

    def _parse(self, body: bytes) -> _Reply:
        obj = self._json(body)
        choices = obj.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise self._fail("the response has no choices")
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):  # some servers return content parts
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        if not isinstance(content, str):
            raise self._fail("the response has no text content")
        usage = obj.get("usage")
        model = obj.get("model")
        return _Reply(
            text=content,
            model_version=model if isinstance(model, str) else "",
            tokens_in=self._count(usage, "prompt_tokens"),
            tokens_out=self._count(usage, "completion_tokens"),
        )


class AnthropicAdapter(_HTTPAdapter):
    """Messages API (`POST {base_url}/v1/messages`, `x-api-key`, `anthropic-version`)."""

    path = "/v1/messages"

    def _headers(self) -> dict[str, str]:
        headers = {
            "content-type": "application/json",
            "accept": "application/json",
            "anthropic-version": self._cfg.anthropic_version,
        }
        if self._key is not None:
            headers["x-api-key"] = self._key.reveal()
        return headers

    def _body(self, system: str, prompt: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self._max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self._cfg.temperature is not None:
            body["temperature"] = min(self._cfg.temperature, 1.0)
        return body

    def _parse(self, body: bytes) -> _Reply:
        obj = self._json(body)
        blocks = obj.get("content")
        if not isinstance(blocks, list):
            raise self._fail("the response has no content blocks")
        text = "".join(
            b["text"]
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        )
        usage = obj.get("usage")
        model = obj.get("model")
        return _Reply(
            text=text,
            model_version=model if isinstance(model, str) else "",
            # cache writes and reads are input tokens too (priced conservatively as input)
            tokens_in=self._count(
                usage, "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"
            ),
            tokens_out=self._count(usage, "output_tokens"),
        )


def build_adapter(
    provider: ResolvedProvider,
    *,
    env: Mapping[str, str],
    ledger: SpendLedger | None = None,
    model: str | None = None,
    max_tokens: int | None = None,
    transport: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> _HTTPAdapter:
    cls = AnthropicAdapter if provider.kind == "anthropic" else OpenAICompatibleAdapter
    return cls(
        provider,
        env=env,
        ledger=ledger,
        model=model,
        max_tokens=max_tokens,
        transport=transport,
        sleep=sleep,
    )
