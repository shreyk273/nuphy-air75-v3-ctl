"""Where air75ctl keeps its backups and lock file."""
from __future__ import annotations

import contextlib
import fcntl
import os
import time

HOME = os.environ.get("AIR75CTL_HOME") or os.path.expanduser("~/.config/air75ctl")
BACKUPS = os.path.join(HOME, "backups")
LOCK = os.path.join(HOME, "lock")
KEEP_BACKUPS = 200


def ensure():
    os.makedirs(BACKUPS, exist_ok=True)


@contextlib.contextmanager
def device_lock(timeout: float = 20.0):
    """One process talks to the keyboard at a time (CLI, panel, MCP server)."""
    ensure()
    f = open(LOCK, "w")
    end = time.time() + timeout
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.time() > end:
                f.close()
                raise TimeoutError("another air75ctl process is using the keyboard")
            time.sleep(0.05)
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def backup(state: dict, reason: str) -> str:
    import json
    ensure()
    # microseconds in the name, so that sorted names are in creation order (undo and pruning rely on it)
    us = time.time_ns() // 1000
    while True:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(us // 10**6)) + f"-{us % 10**6:06d}"
        path = os.path.join(BACKUPS, f"{stamp}-{reason}.json")
        if not os.path.exists(path):
            break
        us += 1
    with open(path, "w") as f:
        json.dump(state, f, indent=1)
    files = sorted(os.listdir(BACKUPS))
    for old in files[:-KEEP_BACKUPS]:
        os.remove(os.path.join(BACKUPS, old))
    return path


def backups() -> list[str]:
    ensure()
    return sorted(os.listdir(BACKUPS))
