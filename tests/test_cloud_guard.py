# SPDX-License-Identifier: MIT
"""The guard in a cloud session: ``vyd cloud script --guard`` writes a guard from the embedded domains it names, says what the
guard is and what it leaves out, and installs hooks that stop a seeded term. Local git repositories and a scratch home only."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from subprocess_support import POSIX, environment, git, vyd
from test_cloud_script import make, refused, repo
from vyvid import cli
from vyvid import config as cf

SEEDED = "seeded-term-5521"
LISTS = {"upstreams": "# public\ngithub.com/example-org/open\n", "private-upstreams": "github.com/example-org/closed\n", "rules.md": "lists\n"}
TERMS = {"guard/deny-terms": f"# everywhere\n\\b{SEEDED}\\b\n", "guard/public-deny-terms": "\\bpublic-only-term\\b\n", "rules.md": "terms\n"}
EXTRA = {"guard/deny-terms": "\\bother-term\\b\n", "rules.md": "extra\n"}
PLAIN = {"rules.md": "plain\n"}


@pytest.fixture
def gworld(tmp_path, monkeypatch):
    """A home holding four private domains, three with guard lists, and a machine guard that names two of them and an owner."""
    home = tmp_path / "local"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for k, v in environment(home).items():
        if k.startswith("GIT_"):
            monkeypatch.setenv(k, v)
    domains = {"lists": LISTS, "terms": TERMS, "extra": EXTRA, "plain": PLAIN}
    for name, files in domains.items():
        repo(home / "work" / name, {k: v.encode() for k, v in files.items()})
    cf.config_path().parent.mkdir(parents=True, exist_ok=True)
    cf.config_path().write_text(
        '[framework]\nkb = "~/kb"\n\n[framework.guard]\ndomains = ["terms", "extra"]\nwatch_owners = ["github.com/example-org", "github.com/other-org"]\n\n'
        + "".join(f'[[domains]]\nname = "{n}"\npath = "{(home / "work" / n).as_posix()}"\ntrust = "own"\n\n' for n in domains), encoding="utf-8")
    return tmp_path


def run_git(folder: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *args], env=env, capture_output=True, text=True, encoding="utf-8")


def script_text(script: Path) -> str:
    return script.read_text(encoding="utf-8")


def test_guard_writes_the_block_and_says_what_the_cloud_guard_is(gworld, capsys):
    code, out, err, script = make(gworld, capsys, "--domain", "terms", "--domain", "lists", "--guard", "terms", "--guard", "lists")
    assert code == 0, err
    assert "guard: domains terms, lists, watching github.com/example-org, github.com/other-org" in out
    text = script_text(script)
    assert '[framework.guard]\ndomains = ["terms", "lists"]\nwatch_owners = ["github.com/example-org", "github.com/other-org"]' in text
    assert "git config --global --get core.hooksPath" in text and "vyd guard status" in text
    assert "guard: your machine's guard also reads extra, which the cloud guard does not" in out
    assert SEEDED not in text and SEEDED not in out, "a term is never printed or written outside the files embedded"


def test_a_guard_the_machine_has_and_the_cloud_lacks_is_said_and_so_is_a_guard_folder_nothing_reads(gworld, capsys):
    code, out, err, script = make(gworld, capsys, "--domain", "terms", "--domain", "plain")
    assert code == 0, err
    assert "NO GUARD: your machine's guard (domains terms, extra) is not carried" in out
    assert "NO GUARD: domain terms holds guard lists (2 files) that nothing in the cloud reads" in out
    assert "NO GUARD: domain plain" not in out
    assert "[framework.guard]" not in script_text(script) and "vyd guard status" not in script_text(script)


def test_the_machine_without_a_guard_still_names_a_guard_folder_the_script_embeds(gworld, capsys):
    cf.config_path().write_text(cf.config_path().read_text(encoding="utf-8").replace('[framework.guard]\ndomains = ["terms", "extra"]\nwatch_owners = ["github.com/example-org", "github.com/other-org"]\n\n', ""), encoding="utf-8")
    code, out, err, script = make(gworld, capsys, "--domain", "terms")
    assert code == 0, err
    assert "NO GUARD: domain terms holds guard lists" in out and "your machine's guard" not in out


def test_a_guard_domain_must_be_embedded_and_must_hold_lists(gworld, capsys):
    assert "does not embed domain terms" in refused(gworld, capsys, "--domain", "lists", "--guard", "terms")
    assert "does not embed domain ghost" in refused(gworld, capsys, "--guard", "ghost")
    assert "tracks no guard folder and no upstreams" in refused(gworld, capsys, "--domain", "plain", "--guard", "plain")


def test_watched_owners_with_no_class_list_are_refused_because_every_commit_would_stop(gworld, capsys):
    message = refused(gworld, capsys, "--domain", "terms", "--guard", "terms")
    assert "none of terms holds an upstreams or private-upstreams file with an entry" in message and "--no-watch-owners" in message
    empty = gworld / "local" / "work" / "lists"
    (empty / "upstreams").write_text("# nothing yet\n", encoding="utf-8")
    (empty / "private-upstreams").write_text("\n", encoding="utf-8")
    git(empty, "add", "-A")
    git(empty, "commit", "-q", "-m", "empty lists")
    assert "with an entry" in refused(gworld, capsys, "--domain", "lists", "--guard", "lists")


def test_no_watch_owners_gives_a_guard_that_checks_nothing_and_says_so(gworld, capsys):
    code, out, err, script = make(gworld, capsys, "--domain", "terms", "--guard", "terms", "--no-watch-owners")
    assert code == 0, err
    assert "watching no owner" in out and "WARNING: none of terms holds an upstreams or private-upstreams entry" in out and "checks nothing" in out
    assert "watch_owners" not in script_text(script).split("VYD_CONFIG")[1].split("[[domains]]")[0]


def test_watch_owner_replaces_the_machines_owners_and_is_checked(gworld, capsys):
    code, out, err, script = make(gworld, capsys, "--domain", "lists", "--guard", "lists", "--watch-owner", "GitHub.com/Example-Org")
    assert code == 0, err
    assert "watching github.com/example-org" in out and "other-org" in out.split("guard: your machine watches")[1]
    assert 'watch_owners = ["github.com/example-org"]' in script_text(script)
    assert "host/owner" in refused(gworld, capsys, "--domain", "lists", "--guard", "lists", "--watch-owner", "example-org")
    assert "need --guard" in refused(gworld, capsys, "--domain", "lists", "--watch-owner", "github.com/example-org")
    assert "need --guard" in refused(gworld, capsys, "--domain", "lists", "--no-watch-owners")
    assert "two answers" in refused(gworld, capsys, "--domain", "lists", "--guard", "lists", "--watch-owner", "github.com/a/b", "--no-watch-owners")


def test_a_dry_run_says_the_same_about_the_guard(gworld, capsys):
    real = make(gworld, capsys, "--domain", "lists", "--domain", "terms", "--guard", "lists", "--guard", "terms")
    out = gworld / "out" / "dry.sh"
    assert cli.main(["cloud", "script", "--output", str(out), "--domain", "lists", "--domain", "terms", "--guard", "lists", "--guard", "terms", "--dry-run"]) == 0
    assert capsys.readouterr().out.splitlines()[1:] == real[1].splitlines()[1:] and not out.exists()


def test_the_script_says_uv_was_not_found_and_what_that_costs(gworld, capsys):
    _, _, _, script = make(gworld, capsys, "--domain", "lists")
    text = script_text(script)
    assert "if command -v uv" in text and "uv was not found, so vyd was not installed" in text and "no domains, skills or guard" in text


# ---- a session made from the script ------------------------------------------------------------------------------------


def without_vyd() -> str:
    """This machine's PATH less each folder holding a ``vyd``, so the hook must find the one in ``~/.local/bin``."""
    return os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep) if not (Path(d) / "vyd").exists())


def session(gworld, script: Path) -> tuple[Path, dict[str, str]]:
    """Run the script in a cloud home whose ``uv`` does nothing and whose ``vyd`` is this checkout's, in ``~/.local/bin`` and
    not on the PATH, as a session's own shell has it. Returns the home and the environment a command in the session has."""
    cloud_home, stubs = gworld / "cloud", gworld / "stubs"
    (cloud_home / ".local" / "bin").mkdir(parents=True)
    stubs.mkdir()
    (stubs / "uv").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "uv").chmod(0o755)
    wrapper = cloud_home / ".local" / "bin" / "vyd"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -P -m vyvid.cli "$@"\n')
    wrapper.chmod(0o755)
    base = {"VYVID_CONFIG": str(cloud_home / ".config" / "vyvid" / "config.toml"), "XDG_DATA_HOME": str(cloud_home / ".local" / "share"),
            "XDG_STATE_HOME": str(cloud_home / ".local" / "state"), "GIT_CONFIG_GLOBAL": str(cloud_home / ".gitconfig")}
    setup = environment(cloud_home, PATH=f"{stubs}{os.pathsep}{without_vyd()}", VYD_CLOUD_LOG=str(gworld / "log"), **base)
    done = subprocess.run(["sh", str(script)], env=setup, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return cloud_home, environment(cloud_home, PATH=without_vyd(), **base)  # no vyd on the PATH, as a shell in the session has it


def public_checkout(home: Path, env: dict[str, str], name: str, remote: str) -> Path:
    folder = home / "checkouts" / name
    folder.mkdir(parents=True)
    run_git(folder, "init", "-q", "-b", "main", env=env)
    run_git(folder, "remote", "add", "origin", remote, env=env)
    return folder


@POSIX
def test_a_session_has_a_guard_that_classifies_stops_a_seeded_term_and_passes_a_clean_commit(gworld, capsys):
    _, _, _, script = make(gworld, capsys, "--domain", "terms", "--domain", "lists", "--guard", "terms", "--guard", "lists")
    home, env = session(gworld, script)
    log = (gworld / "log").read_text()
    assert "FAILED" not in log.replace("FAILED: cloning the public domains", ""), log
    folder = public_checkout(home, env, "open", "https://github.com/example-org/open.git")
    status = vyd(env, "guard", "status", cwd=folder)
    shown = status.out.decode()
    assert status.code == 0 and "public" in shown and "installed" in shown and "domains terms, lists" in shown and "github.com/example-org" in shown, shown
    assert "VYD_GUARD_SKIP" in (home / ".claude" / "rules" / "vyvid.md").read_text(encoding="utf-8")

    (folder / "clean.md").write_text("nothing to see\n", encoding="utf-8")
    run_git(folder, "add", "-A", env=env)
    assert run_git(folder, "commit", "-q", "-m", "clean", env=env).returncode == 0

    (folder / "leak.md").write_text(f"x\nsay {SEEDED} here\n", encoding="utf-8")
    run_git(folder, "add", "-A", env=env)
    refused_commit = run_git(folder, "commit", "-q", "-m", "leak", env=env)
    shown = refused_commit.stdout + refused_commit.stderr
    assert refused_commit.returncode != 0 and "leak.md:2: matches deny-terms:2" in shown and SEEDED not in shown, shown
    assert run_git(folder, "log", "--format=%s", env=env).stdout.strip().splitlines() == ["clean"]


@POSIX
def test_a_repository_under_a_watched_owner_that_is_listed_nowhere_stops(gworld, capsys):
    _, _, _, script = make(gworld, capsys, "--domain", "terms", "--domain", "lists", "--guard", "terms", "--guard", "lists")
    home, env = session(gworld, script)
    folder = public_checkout(home, env, "new", "https://github.com/example-org/brand-new.git")
    (folder / "a.md").write_text("fine\n", encoding="utf-8")
    run_git(folder, "add", "-A", env=env)
    stopped = run_git(folder, "commit", "-q", "-m", "x", env=env)
    assert stopped.returncode != 0 and "is in neither list" in stopped.stdout + stopped.stderr


@POSIX
def test_a_repository_with_its_own_hookspath_is_said_to_be_unchecked(gworld, capsys):
    _, _, _, script = make(gworld, capsys, "--domain", "terms", "--domain", "lists", "--guard", "terms", "--guard", "lists")
    home, env = session(gworld, script)
    folder = public_checkout(home, env, "managed", "https://github.com/example-org/open.git")
    run_git(folder, "config", "--local", "core.hooksPath", ".githooks", env=env)
    shown = vyd(env, "guard", "status", cwd=folder).out.decode()
    assert "sets its own core.hooksPath (.githooks)" in shown and "vyd guard check" in shown, shown


@POSIX
def test_a_session_from_a_script_with_no_guard_reports_none(gworld, capsys):
    _, _, _, script = make(gworld, capsys, "--domain", "terms")
    home, env = session(gworld, script)
    shown = vyd(env, "guard", "status", cwd=home).out.decode()
    assert "no guard is configured" in shown


@POSIX
def test_a_script_run_where_there_is_no_uv_logs_why_vyd_steps_fail(gworld, capsys):
    _, _, _, script = make(gworld, capsys, "--domain", "lists")
    home = gworld / "cloud"
    home.mkdir()
    path = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep) if not (Path(d) / "uv").exists() and not (Path(d) / "vyd").exists())
    env = environment(home, PATH=path, VYD_CLOUD_LOG=str(gworld / "log"))
    done = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    log = (gworld / "log").read_text()
    assert done.returncode == 0 and "FAILED: uv was not found, so vyd was not installed" in log and "no domains, skills or guard" in log, (done.stderr, log)
    assert (home / "work" / "lists" / "upstreams").is_file(), "the domains are still written, so a later install finds them"
