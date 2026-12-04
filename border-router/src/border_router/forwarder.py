"""Forwards completed messages to the backend over HTTP, off the radio thread.

The radio loop must never wait on the network (it also sends ACK/NACK), so `submit()`
only queues a request; one worker thread sends them in arrival order.

  ENTRY      -> POST {base}/entrance/<message_id>                  (no body)
  IMAGE      -> POST {base}/images/<message_id>   image/jpeg        raw JPEG
  TELEMETRY  -> POST {base}/telemetry             application/json  {"id": ..., "battery": ...}

The backend uses the arrival time of the entrance as the event time, so requests are sent
immediately and in order (FIFO). While the backend is unreachable or answers 5xx/408/429
the head request is retried with exponential backoff; any other 4xx is a permanent
rejection and the request is dropped (logged). The queue lives in memory: requests still
queued when the process stops are lost (logged on shutdown).
"""
from __future__ import annotations

import logging
import queue
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger("forwarder")

RETRYABLE_STATUS = {408, 429}


@dataclass(frozen=True)
class Request:
    path: str                       # e.g. "/images/123"
    body: bytes = b""
    content_type: str | None = None
    label: str = ""                 # for log lines


class PermanentError(Exception):
    """The backend rejected the request; retrying will not help."""


def http_post(url: str, req: Request, timeout_s: float) -> int:
    """Send one POST. Returns the status code; raises PermanentError or OSError."""
    headers = {"Content-Type": req.content_type} if req.content_type else {}
    r = urllib.request.Request(url, data=req.body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=timeout_s) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        detail = exc.read(200).decode("utf-8", "replace")
        if 400 <= exc.code < 500 and exc.code not in RETRYABLE_STATUS:
            raise PermanentError(f"HTTP {exc.code}: {detail}") from exc
        raise OSError(f"HTTP {exc.code}: {detail}") from exc


class Forwarder:
    def __init__(self, base_url: str, *, timeout_s: float = 15.0, max_queue: int = 200,
                 backoff_min_s: float = 1.0, backoff_max_s: float = 60.0,
                 send: Callable[[str, Request, float], int] = http_post) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.backoff_min_s, self.backoff_max_s = backoff_min_s, backoff_max_s
        self._send = send
        self._queue: queue.Queue[Request] = queue.Queue(maxsize=max_queue)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="forwarder", daemon=True)
        self.sent = 0
        self.dropped = 0

    # ---- API used by the radio thread --------------------------------------
    def start(self) -> None:
        self._thread.start()
        log.info("forwarding to %s", self.base_url)

    def submit(self, req: Request) -> None:
        try:
            self._queue.put_nowait(req)
        except queue.Full:
            self.dropped += 1
            log.error("queue full (%d), DROPPED %s", self._queue.maxsize, req.label or req.path)

    def stop(self, timeout_s: float = 5.0) -> None:
        self._stop.set()
        self._thread.join(timeout_s)
        left = self._queue.qsize()
        if left:
            log.warning("stopped with %d unsent request(s); they are lost", left)

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    # ---- worker -------------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                req = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            self._deliver(req)

    def _deliver(self, req: Request) -> None:
        url = self.base_url + req.path
        delay = self.backoff_min_s
        attempt = 1
        while True:
            try:
                status = self._send(url, req, self.timeout_s)
                self.sent += 1
                log.info("HTTP %d  POST %s  %s", status, req.path, req.label)
                return
            except PermanentError as exc:
                self.dropped += 1
                log.error("backend rejected POST %s (%s), DROPPED: %s", req.path, req.label, exc)
                return
            except OSError as exc:  # connection refused, timeout, DNS, 5xx
                log.warning("POST %s failed (attempt %d): %s; retry in %.0f s",
                            req.path, attempt, exc, delay)
            if self._stop.wait(delay):
                # shutting down: put it back so stop() counts it as unsent
                try:
                    self._queue.put_nowait(req)
                except queue.Full:
                    pass
                return
            delay = min(delay * 2, self.backoff_max_s)
            attempt += 1
