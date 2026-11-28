"""Bound total provider concurrency; prefer interactive calls with bounded batch starvation."""

import threading
from contextlib import contextmanager


class ModelGate:
    def __init__(self, capacity=1):
        self.capacity = capacity
        self.active = 0
        self.interactive_waiting = 0
        self.batch_waiting = 0
        self.interactive_streak = 0
        self.condition = threading.Condition()

    @contextmanager
    def slot(self, interactive, ensure):
        waiting = "interactive_waiting" if interactive else "batch_waiting"
        acquired = False
        with self.condition:
            setattr(self, waiting, getattr(self, waiting) + 1)
            try:
                while True:
                    ensure()
                    batch_turn = self.batch_waiting > 0 and self.interactive_streak >= 3
                    priority = (
                        (not batch_turn) if interactive else (batch_turn or self.interactive_waiting == 0)
                    )
                    if self.active < self.capacity and priority:
                        self.active += 1
                        self.interactive_streak = self.interactive_streak + 1 if interactive else 0
                        acquired = True
                        break
                    self.condition.wait(0.1)
            finally:
                setattr(self, waiting, getattr(self, waiting) - 1)
                self.condition.notify_all()
        try:
            yield
        finally:
            if acquired:
                with self.condition:
                    self.active -= 1
                    self.condition.notify_all()
