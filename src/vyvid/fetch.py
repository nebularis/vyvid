# SPDX-License-Identifier: MIT
"""Fetching a commit a clone lacks from its ``origin``, with a memory of failure that outlasts the process.

A read pins a commit of a project and takes its snapshot from the user's clone of that project. When the clone is behind the pin,
the commit can be fetched by its hash. The fetch reaches the network, so a failure is remembered in Вивід's state folder, per clone,
and the next attempt waits longer and is allowed less time, until it fails almost at once:

- after ``n`` consecutive failures the next attempt is allowed ``FETCH_SECONDS / 2**n`` seconds, never fewer than ``FETCH_FLOOR``,
- and it is not made until ``min(WAIT_CEILING, WAIT_FIRST * 2**(n - 1))`` seconds after the last one.

Inside the wait no fetch is tried and the remembered reason is returned with the time of the next attempt. A success, a different
commit or a different origin for the clone clears the record, and a person forcing an attempt ignores the wait.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import platformdirs

FETCH_SECONDS = 60.0  # what the first attempt may take
FETCH_FLOOR = 1.0  # what the last attempts may take, however many have failed
WAIT_FIRST = 60.0  # the wait after the first failure, doubled by each further one
WAIT_CEILING = 3600.0  # the longest wait, so a machine that was offline is tried again within the hour whatever came before
CREDENTIAL = re.compile(r"(?<=//)[^/@\s]+@")

clock = time.time  # replaced by a test, which has no business sleeping


def state_file() -> Path:
    return platformdirs.user_state_path("vyvid") / "fetches.json"


def limit_after(failures: int) -> float:
    """Seconds an attempt may take when ``failures`` have failed in a row: the first limit, halved by each, down to the floor."""
    return max(FETCH_FLOOR, FETCH_SECONDS / 2 ** max(failures, 0))


def wait_after(failures: int) -> float:
    """Seconds to wait after the last of ``failures`` failures: the first wait, doubled by each further one, up to the ceiling."""
    return min(WAIT_CEILING, WAIT_FIRST * 2 ** max(failures - 1, 0)) if failures > 0 else 0.0


@dataclass(frozen=True)
class Outcome:
    """What a request to fetch came to. ``tried`` is false when it was held back by the wait or could not be made."""

    ok: bool
    reason: str = ""
    failures: int = 0
    last: float = 0.0  # when the last attempt failed
    next_at: float = 0.0  # when the next may be made
    tried: bool = False
    waiting: bool = False  # held back by the wait, so nothing was tried

    def when(self, at: float) -> str:
        return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")

    def failed(self) -> str:
        """The failure as a sentence for a note: how many times, why, and when the next attempt may be made."""
        times = f"{self.failures} time{'' if self.failures == 1 else 's'} in a row"
        again = f"The next attempt is not made before {self.when(self.next_at)}" if self.next_at else ""
        return f"fetching it from origin has failed {times}, last at {self.when(self.last)}: {self.reason}. {again}".rstrip()


def _clean(text: str) -> str:
    """A reason with any credential in a URL taken out, since a note is printed and logged."""
    return CREDENTIAL.sub("", text)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _origin(source: Path) -> str | None:
    done = subprocess.run(["git", "-C", str(source), "remote", "get-url", "origin"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


def _load() -> dict:
    try:
        data = json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(records: dict) -> None:
    """Write the records beside where they live and move them into place, so a reader never sees half of them. A state folder
    that cannot be written costs only the memory, and the fetch carries on without it."""
    path = state_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".fetches-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(records, handle, indent=1, sort_keys=True)
        os.replace(name, path)
    except OSError:
        pass


def _valid(record) -> bool:
    return (isinstance(record, dict) and isinstance(record.get("failures"), int) and record["failures"] > 0
            and isinstance(record.get("last"), (int, float)) and isinstance(record.get("reason"), str))


def remembered(source: Path, commit: str) -> Outcome | None:
    """The failure remembered for ``commit`` in the clone, or None when there is none, or it was for another commit or origin."""
    record = _load().get(str(source.resolve()))
    if not _valid(record) or record.get("commit") != commit or record.get("origin") != _digest(_origin(source) or ""):
        return None
    return Outcome(False, record["reason"], record["failures"], float(record["last"]), min(record["last"] + wait_after(record["failures"]), clock() + WAIT_CEILING))


def _run(command: list[str], seconds: float) -> tuple[int, str]:
    """Run ``command`` for at most ``seconds`` and return its exit code and what it said on standard error. Nothing is asked of a
    person, and on the limit the whole group of processes ends, since a transport git started can hold the pipes open."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    group = {"start_new_session": True} if os.name == "posix" else {}
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                               errors="replace", env=env, **group)
    try:
        _, err = process.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL) if group else process.kill()
        except OSError:
            pass
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return -1, f"it did not finish in {seconds:g} seconds"
    return process.returncode, err


def fetch(source: Path, commit: str, force: bool = False) -> Outcome:
    """Fetch ``commit`` from the origin of the clone ``source`` into it, adding objects and moving no branch.

    A failure is remembered, and while its wait lasts nothing is tried and the remembered failure comes back, unless ``force``,
    which a person asks for and which is allowed the first limit. The record of a clone is dropped when it was for another commit
    or origin, and when the fetch works."""
    origin = _origin(source)
    if origin is None:
        return Outcome(False, "it has no origin to fetch from")
    key, records = str(source.resolve()), _load()
    record = records.get(key)
    if record is not None and (not _valid(record) or record.get("commit") != commit or record.get("origin") != _digest(origin)):
        records.pop(key)
        record = None
        _save(records)
    failures = record["failures"] if record else 0
    if record and not force:
        now = clock()
        next_at = min(record["last"] + wait_after(failures), now + WAIT_CEILING)  # a clock set back never holds a fetch for longer than the ceiling
        if now < next_at:
            return Outcome(False, record["reason"], failures, float(record["last"]), next_at, tried=False, waiting=True)
    shallow = subprocess.run(["git", "-C", str(source), "rev-parse", "--is-shallow-repository"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip() == "true"
    code, said = _run(["git", "-C", str(source), "fetch", "--no-tags", "--quiet", *(["--depth=1"] if shallow else []), "origin", commit],
                      FETCH_SECONDS if force else limit_after(failures))
    if code == 0:
        if key in records:
            records.pop(key)
            _save(records)
        return Outcome(True, tried=True)
    last = next((line.strip() for line in reversed(said.splitlines()) if line.strip()), "git gave no reason")
    now = clock()
    failures += 1
    records[key] = {"commit": commit, "origin": _digest(origin), "failures": failures, "last": now, "reason": _clean(last)}
    _save(records)
    return Outcome(False, _clean(last), failures, now, now + wait_after(failures), tried=True)
