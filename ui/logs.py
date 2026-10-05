"""Bounded, read-only mirror of application log records for the local dashboard."""

import logging
from collections import deque
from threading import Lock


class LogBuffer(logging.Handler):
    def __init__(self, capacity=500):
        super().__init__(level=logging.INFO)
        self.entries = deque(maxlen=capacity)
        self.cursor = 0
        self.guard = Lock()

    def emit(self, record):
        message = " ".join(record.getMessage().split())[:1500]
        with self.guard:
            self.cursor += 1
            self.entries.append({"id": self.cursor, "time": record.created,
                                 "level": record.levelname, "source": record.name,
                                 "message": message})

    def snapshot(self, after=0):
        with self.guard:
            # A restarted server has a new sequence; let the client recover.
            reset = after > self.cursor
            return {"cursor": self.cursor, "reset": reset,
                    "entries": [dict(e) for e in self.entries if reset or e["id"] > after]}


BUFFER = LogBuffer()


def attach_logs():
    for name in ("src", "uvicorn.error", "groq._base_client"):
        logger = logging.getLogger(name)
        if BUFFER not in logger.handlers:
            logger.addHandler(BUFFER)


def detach_logs():
    for name in ("src", "uvicorn.error", "groq._base_client"):
        logging.getLogger(name).removeHandler(BUFFER)
