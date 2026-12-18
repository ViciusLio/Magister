"""The scheduler of parallel steps (ADR 0016) and of orchestration waves (ADR 0025): the
branches of one step, their deterministic turns in a rehearsal, and how a branch stops at a
check. Moved out of `engine.py` unchanged; the engine starts and joins the branches."""

from __future__ import annotations

import queue
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .errors import LineStopped, MagisterError
from .line import StationDef, StationKind

if TYPE_CHECKING:
    from .engine import Engine, Run
    from .orchestration import TaskState


class _Cancelled(LineStopped):
    """A branch stops at a check: a sibling failed (`sibling_failed:<id>`) or an Andon."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"branch cancelled ({reason})")
        self.reason = reason


class _Dead(BaseException):
    """A sibling branch raised a BaseException (the process is going down): write nothing."""


class _Turns:
    """Deterministic round-robin turns (ADR 0016, section 5). Only the branch holding the turn
    runs; it passes the turn on at fixed points (after `station.started`, before each model
    call, before committing its artifacts) to the next running branch in line order. At most
    `width` branches run; the next waiting one joins when one ends. The interleaving of the
    records is then a pure function of the line and the script, so a rehearsal's chain head is
    reproducible, and still shows branches overlapping. The order is defined within one
    process, which is all a golden chain needs. Waiting for the turn has a timeout: a branch
    that keeps the turn too long fails the step with a clear error instead of hanging the run;
    a branch always passes the turn on when it ends (`done`, in a `finally`)."""

    def __init__(self, order: Sequence[str], width: int, timeout: float) -> None:
        self._timeout = timeout
        self._rank = {bid: i for i, bid in enumerate(order)}
        self._active = list(order[:width])
        self._waiting = list(order[width:])
        self._turn: str | None = self._active[0] if self._active else None
        self._cv = threading.Condition()

    def _next_after(self, bid: str) -> str | None:
        if not self._active:
            return None
        later = [b for b in self._active if self._rank[b] > self._rank[bid]]
        return later[0] if later else self._active[0]

    def _await(self, bid: str) -> None:
        if not self._cv.wait_for(lambda: self._turn == bid, timeout=self._timeout):
            raise MagisterError(
                f"branch '{bid}' waited more than {self._timeout:g} s for its turn: another "
                "branch of the parallel step kept it"
            )

    def wait(self, bid: str) -> None:
        with self._cv:
            self._await(bid)

    def pass_turn(self, bid: str) -> None:
        with self._cv:
            self._turn = self._next_after(bid)
            self._cv.notify_all()
            self._await(bid)

    def done(self, bid: str) -> None:
        with self._cv:
            if bid in self._active:
                self._active.remove(bid)
                if self._waiting:
                    self._active.append(self._waiting.pop(0))
                    self._active.sort(key=self._rank.__getitem__)
            elif bid in self._waiting:
                self._waiting.remove(bid)
            if self._turn == bid or self._turn is None:
                self._turn = self._next_after(bid)
            self._cv.notify_all()


class _Step:
    """One execution of a parallel step: what its branches share."""

    def __init__(
        self,
        group: str,
        order: Sequence[str],
        width: int,
        deterministic: bool,
        turn_timeout: float,
    ) -> None:
        self.group = group
        self.turns = _Turns(order, width, turn_timeout) if deterministic else None
        self.slots = None if deterministic else threading.BoundedSemaphore(width)
        self.results: queue.Queue[tuple[str, str, BaseException | None]] = queue.Queue()
        self.failed_by: str | None = None  # the first branch that failed: the others stop
        self.failure: str | None = None  # the reason the run ends with
        self.dead = False
        self._lock = threading.Lock()

    def enter(self, bid: str) -> None:
        if self.turns is not None:
            self.turns.wait(bid)
        else:
            assert self.slots is not None  # noqa: S101
            self.slots.acquire()

    def leave(self, bid: str) -> None:
        if self.turns is not None:
            self.turns.done(bid)
        else:
            assert self.slots is not None  # noqa: S101
            self.slots.release()

    def fail(self, bid: str, reason: str) -> None:
        with self._lock:
            if self.failed_by is None:
                self.failed_by, self.failure = bid, reason


class _Branch:
    """One member of a parallel step, run on its own thread."""

    def __init__(
        self,
        engine: Engine,
        run: Run,
        step: _Step,
        station: StationDef,
        attempt: int,
        share: float | None,
        task: TaskState | None = None,
        report_failure: bool = False,
    ):
        self.engine = engine
        self.run = run
        self.step = step
        self.station = station
        self.attempt = attempt
        # ADR 0025: a task of a wave; `station` is its master. Its id is the branch's id.
        self.task = task
        self.bid = task.id if task is not None else station.id
        # on_worker_failure: report_to_master: a failure ends this task only, not the wave.
        self.report_failure = report_failure
        self.error_type: str | None = None
        self.started = False  # its `station.started` is written
        # ADR 0016, section 3: this member's reserved share of the run budget (None: no share,
        # a simulated run without bounds) and what it has been charged so far.
        self.share = share
        self.charged = 0.0

    @property
    def share_left(self) -> float:
        return round((self.share or 0.0) - self.charged, 8)

    def release_share(self) -> None:
        """Give the unused share back to the run budget (the branch has ended)."""
        if self.share is None:
            return
        with self.run.commit:
            unused = max(self.share_left, 0.0)
            self.run.reserved_usd = max(round(self.run.reserved_usd - unused, 8), 0.0)
            self.share = self.charged  # nothing left to release

    @property
    def group(self) -> str:
        return self.step.group

    @property
    def actor(self) -> str:
        st = self.station
        if self.task is not None:
            w = st.orchestrates.kind(self.task.kind) if st.orchestrates is not None else None
            kind = w.station_kind if w is not None else StationKind.AGENT
            prefix = "tool" if kind is StationKind.TOOL else "agent"
            return f"{prefix}:{st.id}/{self.task.kind}/{self.task.id}"
        return f"agent:{st.id}" if st.kind is not StationKind.TOOL else f"tool:{st.id}"

    @property
    def tags(self) -> dict[str, Any]:
        """What a branch's records carry: its parallel group, or the worker it is (ADR 0025)."""
        if self.task is not None:
            return {"worker": self.worker}
        return {"parallel": self.group}

    @property
    def worker(self) -> dict[str, Any]:
        assert self.task is not None  # noqa: S101
        return {"kind": self.task.kind, "task": self.task.id, "round": self.task.round}

    def check(self) -> None:
        """Stop here if the process is going down, a sibling failed or an Andon is pulled."""
        step = self.step
        if step.dead:
            raise _Dead
        if step.failed_by is not None and step.failed_by != self.bid:
            raise _Cancelled(f"sibling_failed:{step.failed_by}")
        if self.engine._stopped(self.run):
            raise _Cancelled("andon")

    def checkpoint(self) -> None:
        """A fixed point: pass the turn on (rehearsals), then check."""
        if self.step.turns is not None:
            self.step.turns.pass_turn(self.bid)
        self.check()


@dataclass
class _StepOutcome:
    outcome: str  # completed, failed, stopped
    failure: str | None = None
