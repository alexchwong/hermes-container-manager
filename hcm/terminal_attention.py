"""Session-local admission for one reviewed administrator terminal."""
from dataclasses import dataclass
import secrets
import threading
import time


@dataclass(frozen=True)
class TerminalRequest:
    id: str
    family: str
    operation: str
    step: int
    deadline: float


class TerminalAttention:
    def __init__(self):
        self.condition = threading.Condition()
        self.request = None
        self.phase = "idle"
        self.closing = False

    def reserve(self, family, operation, step, deadline):
        with self.condition:
            if self.closing or self.request is not None or time.monotonic() >= deadline:
                raise ValueError("Administrator attention is unavailable. Rescan and review the operation before retrying.")
            self.request = TerminalRequest(secrets.token_hex(16), family, operation, step, deadline)
            self.phase = "pending"
            return self.request

    def status(self):
        with self.condition:
            request = self.request
            if request is None:
                return {"status": "closing" if self.closing else "idle", "needsOwner": self.closing}
            return {"status": self.phase, "id": request.id, "step": request.step, "family": request.family,
                    "operation": request.operation, "needsOwner": True}

    def acknowledge(self, request_id, step):
        with self.condition:
            request = self.request
            if (self.closing or request is None or self.phase != "pending" or type(step) is not int
                    or request.id != request_id or request.step != step or time.monotonic() >= request.deadline):
                return False
            self.phase = "acknowledged"
            self.condition.notify_all()
            return True

    def cancel(self, request_id, step):
        with self.condition:
            request = self.request
            if (request is None or type(step) is not int or request.id != request_id or request.step != step
                    or self.phase not in {"pending", "acknowledged"}):
                return False
            self.phase = "cancelled"
            self.condition.notify_all()
            return True

    def was_cancelled(self, request):
        with self.condition:
            return self.request is request and self.phase == "cancelled"

    def wait(self, request):
        with self.condition:
            while self.request is request and not self.closing and self.phase == "pending":
                remaining = request.deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.condition.wait(remaining)
            return self.request is request and not self.closing and self.phase == "acknowledged"

    def begin(self, request):
        with self.condition:
            if (self.closing or self.request is not request or self.phase != "acknowledged"
                    or time.monotonic() >= request.deadline):
                return False
            self.phase = "running"
            return True

    def finish(self, request):
        with self.condition:
            if self.request is request:
                self.request = None
                self.phase = "idle"
                self.condition.notify_all()

    def stop(self):
        with self.condition:
            self.closing = True
            self.condition.notify_all()
