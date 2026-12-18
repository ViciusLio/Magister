"""HTTP adapters for real models (ADR 0007). Needs the `live` extra (httpx).

- `OpenAICompatibleAdapter`: Chat Completions wire format, one class for many providers.
- `AnthropicAdapter`: the native Messages API.

Both implement `LLMAdapter` and `BudgetAware`. Keys travel only in request headers, are never
put in URLs, messages, records or `repr`; every error text is redacted before it is shortened.

Accounting (ADR 0007, review 2026-12-04):
- every attempt reserves its worst case in the provider ledger atomically before it is sent;
- an attempt that was sent and did not come back as a clean, parsed 200 is charged its worst
  case (the provider may have billed it); one that was never sent, or was refused before any
  processing (429, other 4xx, redirects), releases its reservation;
- a clean answer is charged from the reported usage, never less than reported; reported usage
  above the worst case is charged in full and flagged `estimate_exceeded`.
"""

from __future__ import annotations

import base64
import contextlib
import email.utils
import json
import logging
import math
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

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
from .ledger import BudgetExceededError, Ledger, ProviderError, Reservation, SpendLedger

__all__ = [
    "AnthropicAdapter",
    "BudgetExceededError",
    "LiveExtraMissing",
    "OpenAICompatibleAdapter",
    "ProviderError",
    "SpendLedger",
    "build_adapter",
    "quiet_transport_logs",
    "redact",
    "redact_secrets",
]

log = logging.getLogger("magister.live")
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504, 529})
MAX_REPORTED_TOKENS = 10**8  # larger usage figures are refused as implausible
MESSAGE_OVERHEAD_TOKENS = 64  # role markers, special tokens
UNKNOWN_PRICE_TOKENS_PER_CAP = 1024  # max_call_cost_usd covers this many output tokens
_KEY_SHAPES = re.compile(
    r"(sk-ant-[A-Za-z0-9_\-]{6,}|sk-[A-Za-z0-9_\-]{6,}|gsk_[A-Za-z0-9]{6,}|AIza[0-9A-Za-z_\-]{10,}"
    r"|nvapi-[A-Za-z0-9_\-]{6,}|(?i:bearer)\s+[A-Za-z0-9._~+/\-]{6,}=*)"
)
# whitespace, controls, zero-width and bidi characters a hostile echo may insert in a key
_GAP = "[\\s\\x00-\\x1f\\x7f-\\x9f\\u00ad\\u200b-\\u200f\\u2028-\\u202f\\u2060-\\u206f\\ufeff]*"


class LiveExtraMissing(MagisterError):
    """The `live` extra (httpx) is not installed."""


def printable(text: str, limit: int | None = None) -> str:
    """Replace control, format and surrogate characters with '?'; optionally truncate."""
    out = "".join(
        ch if ch.isprintable() and not 0xD800 <= ord(ch) <= 0xDFFF else "?" for ch in text
    )
    return out if limit is None else out[:limit]


def _b64_cores(secret: bytes) -> list[str]:
    """Base64 fragments of the secret that appear whatever its alignment in a longer blob."""
    cores = []
    for offset in range(3):
        for enc in (base64.b64encode, base64.urlsafe_b64encode):
            text = enc(b"\0" * offset + secret).decode("ascii").rstrip("=")
            core = text[math.ceil(offset * 4 / 3) + 1 : -2]
            if len(core) >= 8:
                cores.append(core)
    return cores


def redact(text: str, secrets: list[str] | None = None) -> str:
    """Remove secrets (also case-changed, split by blanks or invisible characters, base64-encoded,
    or cut short at the end of the text) and common key shapes."""
    for secret in secrets or []:
        if not secret or len(secret) < 8:
            continue
        gap_tolerant = _GAP.join(re.escape(ch) for ch in secret)
        text = re.sub(gap_tolerant, "***", text, flags=re.IGNORECASE)
        for core in _b64_cores(secret.encode("utf-8")):
            text = text.replace(core, "***")
        for n in range(len(secret) - 1, 7, -1):  # a prefix left at the end by a truncation
            if text.lower().endswith(secret[:n].lower()):
                text = text[:-n] + "***"
                break
    return _KEY_SHAPES.sub("***", text)


def redact_secrets(text: str, secrets: list[str]) -> str:
    """Remove only the given secrets (in every form `redact` catches), leaving other text,
    including other key-shaped strings, as it is. Used on model answers."""
    for secret in secrets:
        if not secret or len(secret) < 8:
            continue
        gap_tolerant = _GAP.join(re.escape(ch) for ch in secret)
        text = re.sub(gap_tolerant, "***", text, flags=re.IGNORECASE)
        for core in _b64_cores(secret.encode("utf-8")):
            text = text.replace(core, "***")
    return text


def quiet_transport_logs() -> None:
    """httpx logs every request URL at INFO and httpcore every header at DEBUG (a provider
    can echo the key in a response header): keep both at WARNING (review 2026-12-04)."""
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        if logger.level == logging.NOTSET or logger.level < logging.WARNING:
            logger.setLevel(logging.WARNING)


def _httpx() -> Any:
    try:
        import httpx  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        raise LiveExtraMissing(
            "real models need the live extra: pip install 'magister[live]'"
        ) from None
    return httpx


@dataclass(frozen=True)
class _Reply:
    text: str
    model_version: str
    tokens_in: int | None
    tokens_out: int | None
    cache_write: int = 0  # Anthropic cache writes: charged as input twice (worst case)


@dataclass
class _Attempt:
    sent: bool = False
    status: int = 0
    data: bytes = b""
    retry_after: str | None = None
    problem: str | None = None
    billable: bool = False  # sent and may have been processed and billed
    retryable: bool = False


class _Unusable(Exception):
    """A 200 answer that cannot be used. Raised inside the adapter only."""


class _TooLarge(Exception):
    pass


class _Expired(Exception):
    pass


def estimate_input_tokens(system: str, prompt: str) -> int:
    """An upper bound: one token per UTF-8 byte (no tokenizer emits a token for less than a
    byte), plus a fixed overhead for message markup."""
    size = len(system.encode("utf-8", "replace")) + len(prompt.encode("utf-8", "replace"))
    return size + MESSAGE_OVERHEAD_TOKENS


class _HTTPAdapter:
    path = ""
    input_multiplier = 1  # Anthropic: 2, a cache write costs at most twice the input price

    def __init__(
        self,
        provider: ResolvedProvider,
        *,
        env: Mapping[str, str],
        ledger: Ledger | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        transport: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._httpx = _httpx()
        quiet_transport_logs()
        self.provider = provider.name
        self._cfg = provider.config
        self.model = model or provider.model or ""
        if not self.model:
            raise ModelsConfigError(f"provider {provider.name}: no model configured")
        if provider.key_source == "invalid":
            raise ModelsConfigError(
                f"provider {provider.name}: the key must be 8 to 4096 printable ASCII "
                "characters without spaces (check for pasted quotes or line breaks)"
            )
        if provider.requires_key and provider.key is None:
            env_name = provider.api_key_env
            where = f"environment variable {env_name}" if env_name else "key"
            raise ModelsConfigError(f"provider {provider.name}: {where} is not set")
        self._key: Secret | None = provider.key
        try:
            self._url = self._httpx.URL(expanded_base_url(provider, env) + self.path)
        except (self._httpx.InvalidURL, ValueError, TypeError):
            raise ModelsConfigError(f"provider {provider.name}: invalid base_url") from None
        host = self._url.host or ""
        if self._url.scheme != "https" and not (self._url.scheme == "http" and is_loopback(host)):
            raise ModelsConfigError(
                f"provider {provider.name}: plain http is only allowed to a loopback host"
            )
        self._trust_env = not is_loopback(host)  # local models: never through a proxy
        self._max_tokens = max_tokens or self._cfg.max_tokens
        cap = self._cfg.max_output_tokens.get(self.model)
        if cap is not None and self._max_tokens > cap:
            raise ModelsConfigError(
                f"provider {provider.name}: max_tokens {self._max_tokens} is above the "
                f"max_output_tokens of model {self.model[:80]!r} ({cap})"
            )
        self._tokens_field = provider.max_tokens_field
        self._price: Price | None = provider.price(self.model)
        self._ledger: Ledger = ledger if ledger is not None else SpendLedger(self._cfg.budget_usd)
        self._sleep = sleep
        self._transport = transport

    def __repr__(self) -> str:
        return f"{type(self).__name__}(provider={self.provider!r}, model={self.model!r})"

    @property
    def max_tokens(self) -> int:
        """The output limit of every call of this adapter (its worst case uses it)."""
        return self._max_tokens

    def close(self) -> None:  # clients are per attempt; nothing stays open
        pass

    # ---------------------------------------------------------------- cost
    @property
    def cost_basis(self) -> str:
        if self._price is not None:
            return "priced"
        return "assumed" if self._cfg.assume_price is not None else "cap"

    def _unknown_price_cap(self) -> float:
        units = max(1, math.ceil(self._max_tokens / UNKNOWN_PRICE_TOKENS_PER_CAP))
        return round(self._cfg.max_call_cost_usd * units, 8)

    def _cost(self, tokens_in: int, tokens_out: int) -> float:
        price = self._price or self._cfg.assume_price
        if price is None:
            return self._unknown_price_cap()
        return round((tokens_in * price.input + tokens_out * price.output) / 1_000_000, 8)

    def _worst(self, system: str, prompt: str) -> float:
        tokens_in = estimate_input_tokens(system, prompt) * self.input_multiplier
        return self._cost(tokens_in, self._max_tokens)

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        """The most one attempt can be charged."""
        return self._worst(system, prompt)

    def remaining_budget_usd(self) -> float | None:
        return self._ledger.remaining()

    # ---------------------------------------------------------------- calls
    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        return self.complete_bounded(
            system=system, prompt=prompt, station_id=station_id, max_cost_usd=None
        )

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        """One call, with retries. `max_cost_usd`: what the caller (the run's budget) still
        allows; no attempt starts whose worst case would go beyond it."""
        worst = self._worst(system, prompt)
        payload = self._body(system, prompt)
        cfg = self._cfg
        started = time.monotonic()
        deadline = started + cfg.deadline_s
        charged = 0.0
        attempts = cfg.max_retries + 1
        for attempt in range(attempts):
            if max_cost_usd is not None and charged + worst > max_cost_usd + 1e-12:
                raise self._fail("the run's budget does not cover another attempt", charged)
            failure = ""
            try:
                reserved = self._ledger.reserve_attempt(worst)
            except BudgetExceededError as exc:
                raise BudgetExceededError(f"{self.provider}: {exc}", charged_usd=charged) from None
            except Exception as exc:  # the ledger is unavailable (e.g. database locked)
                failure = type(exc).__name__
            if failure:  # nothing was sent: nothing more is charged
                raise self._fail(f"spend ledger unavailable ({failure}); not sent", charged)
            outcome = self._attempt(payload, deadline)
            # our own request log: provider and outcome only (no URL, no header, no body)
            log.info(
                "model call %s attempt %d: %s",
                self.provider,
                attempt + 1,
                outcome.problem or f"HTTP {outcome.status}",
            )
            if outcome.problem is None and outcome.status == 200:
                unusable = ""
                try:
                    reply = self._parse(outcome.data)
                    response = self._response(reply, system, prompt, worst, started)
                except _Unusable as exc:
                    unusable = str(exc)
                if unusable:  # raised outside the handler: no chained exception
                    self._settle(reserved, worst, charged + worst)  # answered: may be billed
                    raise self._fail(unusable, charged + worst)
                self._settle(reserved, response.cost_usd, charged + max(worst, response.cost_usd))
                return response
            if outcome.billable:
                self._settle(reserved, worst, charged + worst)
                charged = round(charged + worst, 8)
            else:
                self._settle(reserved, 0.0, charged, release=True)
            problem = outcome.problem or f"HTTP {outcome.status}{self._error_detail(outcome.data)}"
            if not outcome.retryable or attempt == attempts - 1:
                suffix = f" after {attempt + 1} attempts" if outcome.retryable else ""
                raise self._fail(problem + suffix, charged)
            wait = self._wait(attempt, outcome.retry_after)
            if wait is None:
                raise self._fail(f"{problem}; Retry-After exceeds max_retry_wait_s", charged)
            if time.monotonic() + wait >= deadline:
                raise self._fail(f"{problem}; no time left before deadline_s", charged)
            self._sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    def _settle(
        self, reserved: Reservation, actual: float, charged: float, *, release: bool = False
    ) -> None:
        """Settle (or release) an attempt in the ledger. If the ledger cannot be written (for
        example the database is locked longer than its timeout), the call fails with a
        ProviderError charging what the provider may have billed (`charged`), so the engine
        records it as `llm.call_failed` and the run's cost includes it. The reservation stays
        open in the ledger and keeps counting against the cap until it is recovered (review
        2026-12-04, item 1)."""
        failure = ""
        try:
            if release:
                self._ledger.release_attempt(reserved)
            else:
                self._ledger.settle_attempt(reserved, actual)
        except Exception as exc:
            failure = type(exc).__name__
        if failure:
            raise self._fail(f"spend ledger unavailable ({failure}) after the attempt", charged)

    def _response(
        self, reply: _Reply, system: str, prompt: str, worst: float, started: float
    ) -> LLMResponse:
        text = reply.text.encode("utf-8", "replace").decode("utf-8")  # no lone surrogates
        # The answer is untrusted model output and is stored as an artifact: a provider that
        # echoes the configured key must not put it in the run (review 2026-12-04, item 6).
        text = redact_secrets(text, self._secrets())
        tokens_in, tokens_out = reply.tokens_in, reply.tokens_out
        reported = tokens_in is not None and tokens_out is not None
        implausible = reported and (tokens_in == 0 or (tokens_out == 0 and text != ""))
        if tokens_in is None or tokens_out is None or implausible:
            # missing or implausible usage: charge the worst case
            tokens_in = estimate_input_tokens(system, prompt)
            tokens_out = self._max_tokens
            cost = worst
        else:
            cost = self._cost(tokens_in + reply.cache_write, tokens_out)
        version = printable(redact(reply.model_version, self._secrets()), 120) or self.model
        return LLMResponse(
            text=text,
            provider=self.provider,
            model=self.model,
            model_version=version,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            latency_ms=int((time.monotonic() - started) * 1000),
            cost_basis=self.cost_basis,
            usage_reported=bool(reported and not implausible),
            estimate_exceeded=cost > worst + 1e-12,
        )

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _body(self, system: str, prompt: str) -> dict[str, Any]:
        raise NotImplementedError

    def _parse(self, body: bytes) -> _Reply:
        raise NotImplementedError

    def _secrets(self) -> list[str]:
        return [self._key.reveal()] if self._key is not None else []

    def _fail(self, message: str, charged: float) -> ProviderError:
        text = redact(f"{self.provider}: {message}", self._secrets())
        return ProviderError(printable(text, 400), charged_usd=round(charged, 8))

    def _attempt(self, payload: dict[str, Any], deadline: float) -> _Attempt:
        """One HTTP exchange, bounded as a whole (connect, headers, body) by `timeout_s` and
        by the call's `deadline`.

        A watchdog shuts the socket down at the deadline, so neither a slow drip nor slow
        headers can hold a call open. Exceptions are turned into an `_Attempt` here, so the
        httpx exception (which holds the request and its headers) is never chained."""
        httpx = self._httpx
        out = _Attempt()
        now = time.monotonic()
        if deadline - now <= 0:
            out.problem = "deadline_s exceeded"
            return out
        # timeout_s bounds the whole attempt (not each read); deadline_s the whole call
        left = min(self._cfg.timeout_s, deadline - now)
        deadline = now + left
        socks: list[Any] = []
        expired = threading.Event()

        def trace(event: str, info: Mapping[str, Any]) -> None:
            if event in ("connection.connect_tcp.complete", "connection.start_tls.complete"):
                stream = info.get("return_value")
                if stream is not None:
                    socks.append(stream.get_extra_info("socket"))
            elif event.endswith("send_request_headers.started"):
                out.sent = True

        def stop() -> None:
            expired.set()
            for sock in socks:
                with contextlib.suppress(OSError, AttributeError):
                    sock.shutdown(socket.SHUT_RDWR)

        watchdog = threading.Timer(left, stop)
        watchdog.daemon = True
        watchdog.start()
        try:
            with (
                httpx.Client(
                    timeout=httpx.Timeout(min(self._cfg.timeout_s, left)),
                    follow_redirects=False,  # a redirect is an error, never followed with the key
                    transport=self._transport,
                    trust_env=self._trust_env,
                ) as client,
                client.stream(
                    "POST",
                    self._url,
                    json=payload,
                    headers=self._headers(),
                    extensions={"trace": trace},
                ) as response,
            ):
                out.sent = True
                out.status = response.status_code
                out.retry_after = response.headers.get("retry-after")
                out.data = self._read_capped(response, deadline, expired)
        except _TooLarge:
            out.problem = "response larger than max_response_bytes"
        except _Expired:
            out.problem = "timed out (the provider may still bill it)"
        except (httpx.ConnectError, httpx.ConnectTimeout):
            out.problem, out.sent = "cannot connect", False
        except httpx.TimeoutException:
            out.problem = "timed out (the provider may still bill it)"
        except httpx.HTTPError as exc:
            if expired.is_set():
                out.problem = "timed out (the provider may still bill it)"
            else:
                out.problem = f"transport error ({type(exc).__name__})"
        except (ValueError, OverflowError, RecursionError, UnicodeError) as exc:
            out.problem = f"invalid request or response ({type(exc).__name__})"
        finally:
            watchdog.cancel()
        status = out.status
        if out.problem is None and status != 200:
            out.retryable = status in RETRY_STATUSES
            # 2xx other than 200 and 5xx may have been processed; 429, 4xx and 3xx were not
            out.billable = 200 <= status < 300 or status >= 500
        elif out.problem is not None:
            out.retryable = out.problem == "cannot connect"
            out.billable = out.sent
        return out

    def _read_capped(self, response: Any, deadline: float, expired: threading.Event) -> bytes:
        cap = self._cfg.max_response_bytes
        length = response.headers.get("content-length", "")
        if length.isdigit() and int(length) > cap:
            raise _TooLarge
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            if expired.is_set() or time.monotonic() > deadline:
                raise _Expired
            size += len(chunk)
            if size > cap:
                raise _TooLarge
            chunks.append(chunk)
        if expired.is_set():
            raise _Expired
        return b"".join(chunks)

    def _wait(self, attempt: int, retry_after: str | None) -> float | None:
        cap = float(self._cfg.max_retry_wait_s)
        wait: float = min(0.5 * 2**attempt, cap)
        if retry_after:
            value = retry_after.strip()
            asked: float | None = None
            if re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6})?", value):
                asked = float(value)
            else:
                try:
                    when = email.utils.parsedate_to_datetime(value)
                    asked = max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    asked = None
            if asked is not None:
                if asked > cap:
                    return None
                wait = asked
        return wait

    def _error_detail(self, data: bytes) -> str:
        try:
            obj = json.loads(data[:20_000].decode("utf-8", "replace"))
        except (ValueError, RecursionError):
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
        # redact the whole text first, then make it printable, then shorten it
        text = printable(redact(str(text), self._secrets()), 200)
        text = redact(text, self._secrets())  # a key prefix left at the end by the cut
        return f" ({text})" if text.strip() else ""

    def _json(self, body: bytes) -> dict[str, Any]:
        obj: Any = None
        valid = True
        try:
            obj = json.loads(body)
        except (ValueError, RecursionError):  # UnicodeDecodeError is a ValueError
            valid = False  # raised below, outside the handler: JSONDecodeError.doc is the body
        if not valid:
            raise _Unusable("the response is not valid JSON")
        if not isinstance(obj, dict):
            raise _Unusable("the response is not a JSON object")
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
                raise _Unusable(f"usage.{name} is not a non-negative integer")
            if value > MAX_REPORTED_TOKENS:
                raise _Unusable(f"usage.{name} is implausibly large")
            total += value
            found = True
        return total if found else None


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
            raise _Unusable("the response has no choices")
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):  # some servers return content parts
            content = "".join(
                p["text"] for p in content if isinstance(p, dict) and isinstance(p.get("text"), str)
            )
        if not isinstance(content, str):
            raise _Unusable("the response has no text content")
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
    input_multiplier = 2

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
            raise _Unusable("the response has no content blocks")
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
            # cache reads are input tokens; cache writes cost more than input: charged twice
            tokens_in=self._count(
                usage, "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"
            ),
            tokens_out=self._count(usage, "output_tokens"),
            cache_write=self._count(usage, "cache_creation_input_tokens") or 0,
        )


def build_adapter(
    provider: ResolvedProvider,
    *,
    env: Mapping[str, str],
    ledger: Ledger | None = None,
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
