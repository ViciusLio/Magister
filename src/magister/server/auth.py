"""Browser sessions and the authentication-failure limiter. In memory only (ADR 0006)."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass

from ..principals import Principal

MAX_SESSIONS = 10_000
MAX_SESSIONS_PER_PRINCIPAL = 5
MAX_TRACKED_CLIENTS = 10_000


def _key(session_id: str) -> str:
    # Sessions are looked up by a digest of the id, so the id itself is never a dict key.
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


@dataclass
class Session:
    principal: Principal
    csrf_token: str
    created: float
    last_seen: float


class SessionStore:
    def __init__(
        self,
        *,
        idle_seconds: float,
        max_age_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        per_principal: int = MAX_SESSIONS_PER_PRINCIPAL,
    ) -> None:
        self._per_principal = per_principal
        self._idle = idle_seconds
        self._max_age = max_age_seconds
        self._clock = clock
        self._sessions: OrderedDict[str, Session] = OrderedDict()
        self._lock = threading.Lock()

    def create(self, principal: Principal) -> tuple[str, Session]:
        session_id = secrets.token_urlsafe(32)
        now = self._clock()
        session = Session(principal, secrets.token_urlsafe(32), now, now)
        with self._lock:
            # One principal can hold only a few sessions: a new one evicts that principal's
            # oldest, never someone else's.
            mine = [k for k, v in self._sessions.items() if v.principal.id == principal.id]
            for key in mine[: max(0, len(mine) - self._per_principal + 1)]:
                del self._sessions[key]
            self._sessions[_key(session_id)] = session
            while len(self._sessions) > MAX_SESSIONS:
                self._sessions.popitem(last=False)
        return session_id, session

    def get(self, session_id: str, *, touch: bool = True) -> Session | None:
        """The live session, or None. `touch=False` (background polling) does not extend the
        idle timeout, so an open tab nobody looks at still expires."""
        if not session_id or len(session_id) > 128:
            return None
        key = _key(session_id)
        now = self._clock()
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            if now - session.last_seen >= self._idle or now - session.created >= self._max_age:
                del self._sessions[key]
                return None
            if touch:
                session.last_seen = now
            return session

    def people_signed_in(self, active_within: float | None = None) -> int:
        """How many different principals hold a live session (read only: expiry is applied
        when a session is next used). With `active_within` (seconds), only sessions used that
        recently count: an open page polls every few seconds, a forgotten tab does not."""
        now = self._clock()
        window = self._idle if active_within is None else min(self._idle, active_within)
        with self._lock:
            return len(
                {
                    s.principal.id
                    for s in self._sessions.values()
                    if now - s.last_seen < window and now - s.created < self._max_age
                }
            )

    def delete(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(_key(session_id), None)


class FailureLimiter:
    """At most `limit` failed authentications per client in a sliding window."""

    def __init__(
        self, *, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def _recent(self, client: str, now: float) -> deque[float]:
        hits = self._failures.get(client)
        if hits is None:
            return deque()
        while hits and now - hits[0] > self._window:
            hits.popleft()
        if not hits:
            del self._failures[client]
        return hits

    def blocked(self, client: str) -> bool:
        with self._lock:
            return len(self._recent(client, self._clock())) >= self._limit

    def record_failure(self, client: str) -> None:
        now = self._clock()
        with self._lock:
            hits = self._recent(client, now)
            hits.append(now)
            self._failures[client] = hits
            self._failures.move_to_end(client)
            while len(self._failures) > MAX_TRACKED_CLIENTS:
                self._failures.popitem(last=False)
