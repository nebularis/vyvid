# SPDX-License-Identifier: MIT
"""The memory of a failed fetch: persisted per clone, a shrinking limit and a growing wait, cleared by success, a moved pin or a
moved origin, and ignored when a person forces an attempt. A fake clock and a fake runner, so nothing sleeps and no network is used."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from vyvid import fetch

A, B = "a" * 40, "b" * 40


class World:
    """A clone with an origin, a clock the test moves and a runner that records the limit of each attempt and answers as told."""

    def __init__(self, tmp_path, monkeypatch):
        self.clone = tmp_path / "clone"
        self.clone.mkdir()
        for args in (["init", "-q"], ["remote", "add", "origin", "https://example.org/up.git"]):
            subprocess.run(["git", "-C", str(self.clone), *args], check=True, capture_output=True)
        self.now = 1_000_000.0
        self.limits: list[float] = []
        self.answer: tuple[int, str] = (128, "fatal: unable to access 'https://example.org/up.git/': Could not resolve host: example.org\n")
        monkeypatch.setattr(fetch, "clock", lambda: self.now)
        monkeypatch.setattr(fetch, "_run", self.run)

    def run(self, command, seconds):
        self.limits.append(seconds)
        return self.answer

    def fetch(self, commit=A, force=False):
        return fetch.fetch(self.clone, commit, force)

    def fail_until(self, count: int):
        """Fail ``count`` times in a row, each as soon as the wait before it is over."""
        out = None
        for _ in range(count):
            out = self.fetch()
            while out.waiting:
                self.now = out.next_at
                out = self.fetch()
        return out


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_the_limit_of_an_attempt_halves_with_each_failure_down_to_a_floor_of_a_second():
    assert [fetch.limit_after(n) for n in range(9)] == [60, 30, 15, 7.5, 3.75, 1.875, 1, 1, 1]


def test_the_wait_doubles_with_each_failure_up_to_a_ceiling_of_an_hour():
    assert [fetch.wait_after(n) for n in range(9)] == [0, 60, 120, 240, 480, 960, 1920, 3600, 3600]


def test_each_attempt_is_allowed_less_time_than_the_one_before_and_the_wait_between_them_grows(world):
    waits = []
    for _ in range(9):
        before = world.now
        out = world.fail_until(1)
        waits.append(world.now - before)
    assert world.limits == [60, 30, 15, 7.5, 3.75, 1.875, 1, 1, 1]
    assert waits == [0, 60, 120, 240, 480, 960, 1920, 3600, 3600], "the wait before each attempt, to the ceiling"
    assert out.failures == 9 and out.next_at - out.last == 3600


def test_a_failure_is_remembered_in_the_state_folder_and_holds_the_next_attempt_back(world):
    first = world.fetch()
    assert first.tried and not first.ok and first.failures == 1 and first.next_at == world.now + 60
    saved = json.loads(fetch.state_file().read_text(encoding="utf-8"))
    (record,) = saved.values()
    assert record["commit"] == A and record["failures"] == 1 and record["last"] == world.now and "Could not resolve host" in record["reason"]
    assert "example.org" not in record["origin"], "the origin is kept as a digest"
    world.now += 59
    held = world.fetch()
    assert held.waiting and not held.tried and held.failures == 1 and held.next_at == first.next_at
    assert held.reason == first.reason and world.limits == [60], "nothing was tried inside the wait, and the answer was immediate"
    world.now += 1
    assert world.fetch().tried and world.limits == [60, 30]


def test_another_process_reads_the_memory_from_the_file_alone(world, monkeypatch):
    world.fetch()
    for name in dir(fetch):
        assert not isinstance(getattr(fetch, name), dict) or name == "__builtins__", f"{name} would remember a failure in one process only"
    world.now += 10
    assert world.fetch().waiting and world.limits == [60]


def test_a_success_clears_the_record_and_the_next_failure_starts_again(world):
    world.fail_until(3)
    world.answer = (0, "")
    world.now += 10_000
    assert world.fetch().ok
    assert json.loads(fetch.state_file().read_text(encoding="utf-8")) == {}
    world.answer = (1, "fatal: gone\n")
    after = world.fetch()
    assert after.failures == 1 and world.limits[-1] == 60


def test_a_moved_pin_clears_the_record(world):
    world.fetch(A)
    world.now += 1
    out = world.fetch(B)
    assert out.tried and out.failures == 1 and world.limits == [60, 60], "the new commit is tried at once, with the first limit"
    (record,) = json.loads(fetch.state_file().read_text(encoding="utf-8")).values()
    assert record["commit"] == B and fetch.remembered(world.clone, A) is None and fetch.remembered(world.clone, B).failures == 1


def test_a_moved_origin_clears_the_record(world):
    world.fail_until(2)
    subprocess.run(["git", "-C", str(world.clone), "remote", "set-url", "origin", "https://example.org/elsewhere.git"], check=True, capture_output=True)
    world.now += 1
    out = world.fetch()
    assert out.tried and out.failures == 1 and world.limits[-1] == 60


def test_a_forced_attempt_ignores_the_wait_and_has_the_first_limit(world):
    world.fail_until(3)
    held = world.fetch()
    assert held.waiting
    out = world.fetch(force=True)
    assert out.tried and out.failures == 4 and world.limits[-1] == 60
    world.answer = (0, "")
    assert world.fetch(force=True).ok and fetch.remembered(world.clone, A) is None


def test_a_clone_with_no_origin_is_not_tried_and_leaves_no_record(tmp_path, monkeypatch):
    bare = tmp_path / "bare"
    bare.mkdir()
    subprocess.run(["git", "-C", str(bare), "init", "-q"], check=True, capture_output=True)
    monkeypatch.setattr(fetch, "_run", lambda *a: pytest.fail("a fetch was run"))
    out = fetch.fetch(bare, A)
    assert not out.ok and out.failures == 0 and "no origin" in out.reason and not fetch.state_file().exists()


def test_a_credential_in_what_git_said_is_not_kept(world):
    world.answer = (128, "fatal: unable to access 'https://user:hunter2@example.org/up.git/': The requested URL returned error: 403\n")
    out = world.fetch()
    assert "hunter2" not in out.reason and "hunter2" not in fetch.state_file().read_text(encoding="utf-8")
    assert "https://example.org/up.git" in out.reason


def test_a_clock_set_back_never_holds_a_fetch_for_more_than_the_ceiling(world):
    world.fail_until(8)
    world.now -= 10 * 86_400
    held = world.fetch()
    assert held.waiting and held.next_at <= world.now + fetch.WAIT_CEILING


def test_a_damaged_or_unwritable_state_folder_costs_the_memory_and_nothing_else(world, tmp_path, monkeypatch):
    fetch.state_file().parent.mkdir(parents=True, exist_ok=True)
    fetch.state_file().write_text("{not json", encoding="utf-8")
    assert world.fetch().tried
    fetch.state_file().write_text(json.dumps({str(world.clone.resolve()): {"failures": "many"}}), encoding="utf-8")
    assert world.fetch().tried and world.fetch().waiting
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the state folder should be")
    monkeypatch.setattr(fetch, "state_file", lambda: blocker / "fetches.json")
    assert world.fetch(B).tried and world.fetch(B).tried, "with nowhere to write, nothing is remembered and every attempt is a first"


@pytest.mark.skipif(sys.platform == "win32", reason="a process group")
def test_an_attempt_that_outlasts_its_limit_is_ended_with_everything_it_started():
    started = time.monotonic()
    code, said = fetch._run([sys.executable, "-c", "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); time.sleep(30)"], 0.5)
    assert code == -1 and "did not finish in 0.5 seconds" in said and time.monotonic() - started < 10


def test_a_real_fetch_of_a_commit_origin_lacks_fails_with_git_s_reason(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(origin), *args], check=True, capture_output=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", f"file://{origin.as_posix()}", str(clone)], check=True, capture_output=True)
    out = fetch.fetch(clone, "c" * 40)
    assert out.tried and not out.ok and out.failures == 1 and out.reason
    assert Path(fetch.state_file()).is_file()
