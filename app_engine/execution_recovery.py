"""Bounded, process-local receipts for explicitly prepared owner-state writes."""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from typing import Callable, Literal

from .diagnostics import record_write


_UNKNOWN = "Write outcome unknown. Check the saved state before deciding on a new write."
_STALE = "App state changed. Read it again and prepare a new write."


@dataclass
class _Write:
    owner: bytes = field(repr=False)
    app_id: str
    revision: str
    deadline: float
    proposed: str | None = None
    outcome: Literal["prepared", "cancelled", "committed", "stale", "unknown"] = "prepared"


class PreparedWrites:
    """One ledger per MCP router on its serving event loop.

    There is deliberately no await between the revision check, publishing
    the save, and recording its receipt. Never wrap an external tool in this
    operation. Missing IDs must fail closed even after expiry or restart.
    """

    VERSION = 1
    TTL_SECONDS = 300
    PER_OWNER = 16
    CAPACITY = 256

    def __init__(self, *, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._writes: dict[str, _Write] = {}

    def prepare(self, owner: bytes, app_id: str, revision: str) -> dict:
        now = self._clock()
        for key in [key for key, write in self._writes.items() if write.deadline <= now]:
            del self._writes[key]
        if (len(self._writes) >= self.CAPACITY or
                sum(write.owner == owner for write in self._writes.values()) >= self.PER_OWNER):
            record_write(None, "full")
            raise ValueError("Prepared write limit reached. Wait for existing receipts to expire.")
        execution_id = secrets.token_hex(16)
        self._writes[execution_id] = _Write(owner, app_id, revision, now + self.TTL_SECONDS)
        record_write(execution_id, "prepared")
        return {"execution_id": execution_id, "execution_version": self.VERSION,
                "expires_in_seconds": self.TTL_SECONDS}

    def execute(self, execution_id: str, owner: bytes, app_id: str, revision: str, proposed: str,
                *, cancel: bool, current_revision: Callable[[], str], publish: Callable[[], None]) -> dict:
        write = self._writes.get(execution_id)
        if (write is None or write.owner != owner or write.app_id != app_id
                or self._clock() >= write.deadline or write.outcome == "unknown"):
            record_write(None, "unknown")
            raise ValueError(_UNKNOWN)
        if revision != write.revision or (write.proposed is not None and proposed != write.proposed):
            raise ValueError("Write execution conflicts with the supplied revision or state.")
        if write.outcome == "stale":
            raise ValueError(_STALE)
        if write.outcome == "prepared":
            write.proposed = proposed
            if cancel:
                write.outcome = "cancelled"
                record_write(execution_id, "cancelled")
            else:
                if current_revision() != revision:
                    write.outcome = "stale"
                    record_write(execution_id, "stale")
                    raise ValueError(_STALE)
                if self._clock() >= write.deadline:
                    record_write(execution_id, "unknown")
                    raise ValueError(_UNKNOWN)
                # A failure may follow os.replace. Mark uncertainty *before*
                # invoking storage, including when cancellation escapes.
                write.outcome = "unknown"
                try:
                    publish()
                except asyncio.CancelledError:
                    record_write(execution_id, "unknown")
                    raise
                except Exception:
                    record_write(execution_id, "unknown")
                    raise ValueError(_UNKNOWN) from None
                write.outcome = "committed"
                record_write(execution_id, "committed")
        else:
            record_write(execution_id, "reused")
        receipt = {"execution_id": execution_id, "execution_version": self.VERSION,
                   "outcome": write.outcome}
        if write.outcome == "cancelled":
            if not cancel:
                raise ValueError("Write execution was cancelled before publication.")
            return {**receipt, "saved": False}
        if write.outcome == "committed":
            return {**receipt, "saved": True, "revision": proposed}
        raise ValueError(_UNKNOWN)
