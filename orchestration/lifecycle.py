"""
Whether this process is shutting down, and the child processes it ends first.

The bench runs analyses, reports and first-look builds as child processes, each
in its own process group. When the bench is stopped, it ends them itself:

1. ``begin_shutdown`` is called from the signal handler, before anything else.
   From then on nothing new is started.
2. Each job notices within seconds, ends its own process tree, and leaves its
   record in flight. The next start marks it interrupted and carries it on,
   exactly as after a crash.
3. The server waits for those children to end (``wait_for_children``), then exits.

A job whose child fails while the bench keeps running is a real failure and is
recorded as one. systemd (KillMode=control-group) sends SIGTERM to the children
at the same moment as the bench, so a job whose child ended badly waits up to
GRACE_SECONDS to learn whether this process is shutting down before deciding.
Badly, not only by a signal: a child that catches SIGTERM exits with a code of
its own (make_report: 143, a Python traceback: 1).
(KillMode=mixed would not do: the unit's main process is ``sg``, which does not
pass the signal on, so the bench would never hear it.)
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import tempfile
import threading
import time
from typing import Optional

LOG = logging.getLogger("mea.lifecycle")

SHUTDOWN = threading.Event()
GRACE_SECONDS = 3.0

_children: set[subprocess.Popen] = set()
_lock = threading.Lock()


class ShutdownCut(Exception):
    """Work given up because the bench is shutting down; it is redone at the next start."""


def begin_shutdown(why: str) -> None:
    if not SHUTDOWN.is_set():
        # A second SIGTERM may arrive while the first handler logs the stop.
        SHUTDOWN.set()
        LOG.warning("Shutting down (%s): ending running work so the next start carries it on", why)


def ended_by_shutdown(returncode: Optional[int]) -> bool:
    """Whether a child that ended with this code was ended by this process shutting
    down. A failure as the bench stops is taken for the stop: the work is done again
    at the next start, and a real failure then fails again."""
    return returncode not in (None, 0) and SHUTDOWN.wait(GRACE_SECONDS)


def track(proc: subprocess.Popen) -> None:
    with _lock:
        # Children that have ended go now: the bench runs thousands of jobs.
        _children.difference_update([p for p in _children if p.poll() is not None])
        _children.add(proc)


def untrack(proc: subprocess.Popen) -> None:
    with _lock:
        _children.discard(proc)


def end(proc: subprocess.Popen, grace: float = 10.0) -> None:
    """End a child started with start_new_session=True and everything it started:
    SIGTERM to its process group, then SIGKILL for whatever is still there."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                proc.send_signal(sig)
            except (ProcessLookupError, OSError):
                return
        try:
            proc.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            continue


def wait_for_children(timeout: float) -> list[int]:
    """Wait until every tracked child has ended. The pids still running at the timeout."""
    end_at = time.time() + timeout
    while True:
        with _lock:
            alive = [p for p in _children if p.poll() is None]
        if not alive or time.time() >= end_at:
            return [p.pid for p in alive]
        time.sleep(0.2)


def run(cmd: list[str], *, timeout: float, **popen) -> tuple[int, str, str]:
    """subprocess.run for the bench's own children: the child gets its own process
    group, is tracked, and is ended (ShutdownCut raised) if the bench shuts down.
    Returns (exit code, stdout, stderr). After ``timeout`` seconds the child is
    ended and subprocess.TimeoutExpired raised, carrying what it had written."""
    if SHUTDOWN.is_set():
        raise ShutdownCut(f"not started: {cmd[0]}")
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, text=True,
                                start_new_session=True, **popen)
        track(proc)
        try:
            deadline = time.time() + timeout
            while True:
                try:
                    rc = proc.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if SHUTDOWN.is_set():
                    end(proc)
                    raise ShutdownCut(f"ended: {cmd[0]}")
                if time.time() > deadline:
                    end(proc)
                    raise subprocess.TimeoutExpired(cmd, timeout, *_read(out, err))
        finally:
            untrack(proc)
        if ended_by_shutdown(rc):
            raise ShutdownCut(f"ended by the shutdown: {cmd[0]}")
        return (rc, *_read(out, err))


def _read(*files) -> list[str]:
    for f in files:
        f.flush()
        f.seek(0)
    return [f.read() for f in files]
