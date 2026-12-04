# SPDX-License-Identifier: MIT
"""``vyd cloud script``: the setup script it writes embeds only the private domains named, writes them byte for byte, clones the
public ones and exits 0. Scratch homes, stub tools and local git repositories only, no network and nothing of the real home."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from subprocess_support import POSIX, environment, git, vyd
from vyvid import __version__, cli, cloud
from vyvid import config as cf

SENTINEL = "SENTINEL-UNNAMED-7731"
TRAP = b"line before\nVYD_B64\nVYD_CONFIG\nEOF\n$(echo no) `no` \\ '\"\nlast, no newline"
FILES = {"rules.md": "Правила, вивід. Naïve café ☃\n".encode(), "notes/trap.txt": TRAP, "empty.txt": b"", "deep/a/b/c.md": b"nested\n",
         "bin.dat": bytes(range(256))}


def repo(root: Path, files: dict[str, bytes]) -> Path:
    root.mkdir(parents=True)
    git(root, "init", "-q")
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "x")
    return root


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A local home holding a configuration of two private and two public domains, and the folder of a cloud home."""
    home = tmp_path / "local"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for k, v in environment(home).items():
        if k.startswith(("GIT_",)):
            monkeypatch.setenv(k, v)
    named = repo(home / "work" / "mine", FILES)
    repo(home / "work" / "other", {"secret.md": SENTINEL.encode()})
    withkey = repo(home / "work" / "pub1", {"a.md": b"a"})
    viaorigin = repo(home / "work" / "pub2", {"a.md": b"a"})
    git(viaorigin, "remote", "add", "origin", "git@github.com:Owner/Repo.git")
    git(withkey, "remote", "add", "origin", "https://example.org/ignored.git")
    cf.config_path().parent.mkdir(parents=True, exist_ok=True)
    cf.config_path().write_text(
        f'[framework]\nkb = "~/kb"\n\n[[domains]]\nname = "mine"\npath = "{named.as_posix()}"\ntrust = "own"\n\n'
        f'[[domains]]\nname = "other"\npath = "{(home / "work" / "other").as_posix()}"\ntrust = "own"\n\n'
        f'[[domains]]\nname = "pub-key"\npath = "{withkey.as_posix()}"\nvisibility = "public"\nremote = "https://github.com/example/pub-key.git"\ntrust = "own"\n\n'
        f'[[domains]]\nname = "pub-origin"\npath = "{viaorigin.as_posix()}"\nvisibility = "public"\ntrust = "knowledge"\n', encoding="utf-8")
    return tmp_path


def make(tmp_path, capsys, *args) -> tuple[int, str, str, Path]:
    out = tmp_path / "out" / "cloud.sh"
    code = cli.main(["cloud", "script", "--output", str(out), *args])
    seen = capsys.readouterr()
    return code, seen.out, seen.err, out


def test_only_the_named_domain_is_embedded_and_the_rest_is_said(world, capsys):
    code, out, err, script = make(world, capsys, "--domain", "mine")
    assert code == 0, err
    text = script.read_text(encoding="utf-8")
    assert SENTINEL not in text and "secret.md" not in text
    assert "domain mine: embedded, 5 files at ~/work/mine" in out
    assert "domain other: left out, it was not named" in out
    assert "domain pub-key: cloned from https://github.com/example/pub-key.git" in out
    assert "domain pub-origin: cloned from https://github.com/Owner/Repo.git" in out
    assert out.splitlines()[0] == f"written {script}" and "fingerprint " in out and "bytes of 65536" in out
    assert text.startswith("#!/bin/sh\n# Written by vyd cloud script")
    assert "private text" in text.splitlines()[3]
    assert f"@v{__version__}" in text


def test_the_output_is_owner_only_and_prints_no_content(world, capsys):
    code, out, err, script = make(world, capsys, "--domain", "mine")
    assert code == 0
    if os.name == "posix":
        assert stat.S_IMODE(script.stat().st_mode) == 0o600
    for shown in (out, err):
        assert "Правила" not in shown and "VYD_B64" not in shown and "nested" not in shown


def test_a_dry_run_prints_the_same_lines_and_writes_nothing(world, capsys):
    real = make(world, capsys, "--domain", "mine")
    script = real[3]
    script.unlink()
    out = world / "out" / "dry.sh"
    assert cli.main(["cloud", "script", "--output", str(out), "--domain", "mine", "--dry-run"]) == 0
    dry = capsys.readouterr().out
    assert not out.exists() and not script.exists()
    assert dry.splitlines()[1:] == real[1].splitlines()[1:]


def test_a_script_over_the_limit_warns(world, capsys, monkeypatch):
    monkeypatch.setattr(cloud, "LIMIT", 100)
    code, out, _, script = make(world, capsys, "--domain", "mine")
    assert code == 0 and "WARNING" in out and script.exists()


def test_a_named_domain_can_be_written_where_asked(world, capsys):
    code, out, err, script = make(world, capsys, "--domain", "mine=~/elsewhere/rules")
    assert code == 0, err
    assert "at ~/elsewhere/rules" in out and 'path = "~/elsewhere/rules"' in script.read_text(encoding="utf-8")


@POSIX
def test_the_script_writes_every_file_byte_for_byte_and_a_loadable_configuration(world, capsys, monkeypatch):
    _, _, _, script = make(world, capsys, "--domain", "mine", "--grant", "github.com/example/project")
    cloud_home = world / "cloud"
    stubs = world / "stubs"
    stubs.mkdir()
    cloud_home.mkdir()
    for tool in ("uv", "git", "vyd"):
        (stubs / tool).write_text(f'#!/bin/sh\necho {tool} "$@" >>"$HOME/calls"\nexit "${{STUB_EXIT:-0}}"\n')
        (stubs / tool).chmod(0o755)
    env = environment(cloud_home, PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}", VYD_CLOUD_LOG=str(world / "log"))
    done = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    for name, data in FILES.items():
        assert (cloud_home / "work" / "mine" / name).read_bytes() == data, name
    calls = (cloud_home / "calls").read_text().splitlines()
    assert f"uv tool install --force git+https://github.com/nebularis/vyvid.git@v{__version__}" in calls
    assert "vyd kb clone" in calls and "vyd install --client claude-code" in calls
    monkeypatch.setenv("HOME", str(cloud_home))
    monkeypatch.setenv("USERPROFILE", str(cloud_home))
    config = cf.load(cloud_home / ".config" / "vyvid" / "config.toml")
    assert set(config.domains) == {"mine", "pub-key", "pub-origin"}
    assert config.domains["mine"].path == cloud_home / "work" / "mine" and config.domains["mine"].trust == "own"
    assert config.domains["mine"].visibility == "private" and config.glue == "stop"
    assert config.trusted_repositories == ("github.com/example/project",)
    assert config.domains["pub-origin"].remote == "https://github.com/Owner/Repo.git" and config.domains["pub-origin"].trust == "knowledge"
    assert config.domains["pub-key"].git.pull == config.domains["pub-key"].git.push == "manual"
    assert SENTINEL not in (world / "log").read_text()

    # A tool that fails leaves the exit at 0 and the failure in the log.
    failing = subprocess.run(["sh", str(script)], env={**env, "STUB_EXIT": "1"}, capture_output=True, text=True)
    assert failing.returncode == 0
    log = (world / "log").read_text()
    assert "FAILED: installing vyd" in log and "FAILED: cloning the public domains" in log


@POSIX
def test_a_real_install_from_the_written_files_matches_installing_from_the_domain(world, capsys):
    _, _, _, script = make(world, capsys, "--domain", "mine")
    cloud_home, local = world / "cloud", world / "local"
    stubs = world / "stubs"
    stubs.mkdir()
    cloud_home.mkdir()
    for tool in ("uv", "git", "vyd"):
        (stubs / tool).write_text("#!/bin/sh\nexit 0\n")
        (stubs / tool).chmod(0o755)
    env = environment(cloud_home, PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}", VYD_CLOUD_LOG=str(world / "log"))
    assert subprocess.run(["sh", str(script)], env=env, capture_output=True).returncode == 0

    real = environment(cloud_home, VYVID_CONFIG=str(cloud_home / ".config" / "vyvid" / "config.toml"))
    assert vyd(real, "install", "--client", "claude-code").code == 0

    original = world / "orig"
    original.mkdir()
    (original / "config.toml").write_text(f'[framework]\nglue = "stop"\n\n[[domains]]\nname = "mine"\npath = "{local / "work" / "mine"}"\ntrust = "own"\nvisibility = "private"\n')
    base = environment(original, VYVID_CONFIG=str(original / "config.toml"))
    assert vyd(base, "install", "--client", "claude-code").code == 0

    def tree(home: Path) -> dict[str, bytes]:
        return {p.relative_to(home / ".claude").as_posix(): p.read_bytes() for p in (home / ".claude").rglob("*") if p.is_file()}

    wrote = tree(cloud_home)
    assert wrote == tree(original) and any("mine" in k for k in wrote)
    assert "rules/vyvid.md" in wrote


def refused(world, capsys, *args, output=True) -> str:
    out = world / "out" / "x.sh"
    argv = ["cloud", "script", *(["--output", str(out)] if output else []), *args]
    try:
        code = cli.main(argv)
    except SystemExit as stop:
        code = stop.code
    assert code != 0
    assert not out.exists()
    seen = capsys.readouterr()
    return seen.out + seen.err


def test_no_output_is_refused(world, capsys):
    assert "--output" in refused(world, capsys, "--domain", "mine", output=False)


def test_a_domain_not_configured_is_refused(world, capsys):
    assert "domain nope is not in the configuration" in refused(world, capsys, "--domain", "nope")


def test_a_folder_outside_home_needs_a_path(world, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(world / "elsewhere"))
    monkeypatch.setenv("USERPROFILE", str(world / "elsewhere"))
    assert "outside the home folder" in refused(world, capsys, "--domain", "mine")


def test_a_path_must_start_with_the_home_folder(world, capsys):
    assert "must start with ~/" in refused(world, capsys, "--domain", "mine=/etc/x")
    assert "must not hold '..'" in refused(world, capsys, "--domain", "mine=~/../x")


@POSIX
def test_a_link_leaving_the_folder_is_refused(world, capsys):
    folder = world / "local" / "work" / "mine"
    (world / "outside.txt").write_text("x")
    (folder / "link").symlink_to(world / "outside.txt")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "link")
    assert "link leaves the domain's folder" in refused(world, capsys, "--domain", "mine")


def test_a_file_over_the_limit_is_refused(world, capsys):
    folder = world / "local" / "work" / "mine"
    (folder / "big.bin").write_bytes(b"x" * (cloud.FILE_LIMIT + 1))
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "big")
    assert "big.bin is over 256 KB" in refused(world, capsys, "--domain", "mine")


def test_an_unnormalised_grant_is_refused(world, capsys):
    assert "must be written as github.com/example/project" in refused(world, capsys, "--domain", "mine", "--grant", "https://github.com/Example/project.git")


def run_and_install(world, script) -> Path:
    """Runs the script into a cloud home with stub tools, then the real install there, and returns the cloud home."""
    cloud_home, stubs = world / "cloud", world / "stubs"
    stubs.mkdir()
    cloud_home.mkdir()
    for tool in ("uv", "git", "vyd"):
        (stubs / tool).write_text("#!/bin/sh\nexit 0\n")
        (stubs / tool).chmod(0o755)
    env = environment(cloud_home, PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}", VYD_CLOUD_LOG=str(world / "log"))
    assert subprocess.run(["sh", str(script)], env=env, capture_output=True).returncode == 0
    real = environment(cloud_home, VYVID_CONFIG=str(cloud_home / ".config" / "vyvid" / "config.toml"))
    assert vyd(real, "install", "--client", "claude-code").code == 0
    return cloud_home


@pytest.mark.skipif(not POSIX, reason="runs the script with sh")
def test_a_named_domain_with_skills_is_always_on_in_the_cloud_only(world, capsys):
    local = world / "local"
    skilled = repo(local / "work" / "skilled", {"domain.toml": b'name = "skilled"\n', "skills/careful/SKILL.md": b"---\nname: careful\ndescription: x\n---\n\nBe careful.\n",
                                               "skills/careful/notes.md": b"n\n"})
    ruled = repo(local / "work" / "ruled", {"domain.toml": b'name = "ruled"\nalways_rules = "self:rules/on.md"\n', "rules/on.md": b"On.\n",
                                           "skills/other/SKILL.md": b"---\nname: other\ndescription: y\n---\n"})
    with cf.config_path().open("a", encoding="utf-8") as f:
        f.write(f'\n[[domains]]\nname = "skilled"\npath = "{skilled.as_posix()}"\ntrust = "own"\n\n[[domains]]\nname = "ruled"\npath = "{ruled.as_posix()}"\ntrust = "own"\n')
    code, out, err, script = make(world, capsys, "--domain", "skilled", "--domain", "ruled")
    assert code == 0, err
    assert "domain skilled: its 1 skill always on in the cloud" in out and "domain ruled: its" not in out
    rules = run_and_install(world, script) / ".claude" / "rules"
    on = (rules / "skilled.md").read_text(encoding="utf-8")
    assert "@~/work/skilled/skills/careful/SKILL.md" in on and "notes.md" not in on
    assert (rules / "on.md").is_file() and not (rules / "ruled.md").exists()
    assert "always_rules" not in cf.config_path().read_text(encoding="utf-8")


@pytest.mark.skipif(not POSIX, reason="runs the script with sh")
def test_lines_pasted_after_the_script_run_with_their_own_output(world, capsys):
    _, _, _, script = make(world, capsys, "--domain", "mine")
    stubs = world / "stubs"
    stubs.mkdir()
    for tool in ("uv", "git", "vyd"):
        (stubs / tool).write_text("#!/bin/sh\nexit 1\n")
        (stubs / tool).chmod(0o755)
    combined = world / "combined.sh"
    combined.write_text(script.read_text(encoding="utf-8") + "echo after-the-script\n", encoding="utf-8")
    env = environment(world / "cloud", PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}", VYD_CLOUD_LOG=str(world / "log"))
    done = subprocess.run(["sh", str(combined)], env=env, capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout == "after-the-script\n"
    assert "FAILED: installing vyd" in (world / "log").read_text(encoding="utf-8")
    plain = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert plain.returncode == 0 and plain.stdout == ""


@pytest.mark.skipif(not POSIX, reason="runs the script with sh")
def test_run_adds_the_projects_own_setup_after_the_rest(world, capsys):
    code, out, err, script = make(world, capsys, "--domain", "mine", "--run", "tools/setup.sh")
    assert code == 0, err
    assert "then runs tools/setup.sh from the session's checkout" in out
    checkout = world / "checkout"
    (checkout / "tools").mkdir(parents=True)
    (checkout / "tools" / "setup.sh").write_text('echo "project setup ran in $PWD"\nexit 3\n')
    stubs = world / "stubs"
    stubs.mkdir()
    for tool in ("uv", "git", "vyd"):
        (stubs / tool).write_text("#!/bin/sh\nexit 0\n")
        (stubs / tool).chmod(0o755)
    env = environment(world / "cloud", PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}", VYD_CLOUD_LOG=str(world / "log"))
    done = subprocess.run(["sh", str(script)], env=env, cwd=checkout, capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout == f"project setup ran in {checkout}\n"
    assert "project setup" not in (world / "log").read_text(encoding="utf-8")
    elsewhere = subprocess.run(["sh", str(script)], env=env, cwd=world, capture_output=True, text=True)
    assert elsewhere.returncode == 0 and "no tools/setup.sh in a checkout" in elsewhere.stdout


def test_without_run_the_script_runs_nothing_of_the_projects(world, capsys):
    _, _, _, script = make(world, capsys, "--domain", "mine")
    assert "/home/user/" not in script.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", ["/etc/setup.sh", "~/setup.sh", "../setup.sh", "tools/../x.sh", "./setup.sh", "tools/set up.sh",
                                  "tools/$(id).sh", "tools/`id`.sh", "tools/a;b.sh", "tools/*.sh", "tools\\setup.sh", ""])
def test_run_refuses_anything_but_a_plain_path_in_the_repository(world, capsys, path):
    assert "must be a path inside the repository" in refused(world, capsys, "--domain", "mine", "--run", path)


# -- --project: a project another project reads, cloned in full and configured as knowledge alone ---------------------

LIB = "https://github.com/example/lib"


def stubbed(world, *tools: str) -> dict[str, str]:
    """A cloud home and stubs for the named tools that do nothing and succeed, with the real tools after them. Returns its environment."""
    stubs = world / "stubs"
    stubs.mkdir(exist_ok=True)
    (world / "cloud").mkdir(exist_ok=True)
    for tool in tools:
        (stubs / tool).write_text("#!/bin/sh\nexit 0\n")
        (stubs / tool).chmod(0o755)
    return environment(world / "cloud", PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}", VYD_CLOUD_LOG=str(world / "log"))


def test_a_project_is_cloned_at_a_default_place_and_configured_with_a_name_and_a_folder_alone(world, capsys):
    code, out, err, script = make(world, capsys, "--project", f"lib={LIB}")
    assert code == 0, err
    assert f"project lib: cloned in full from {LIB} to ~/vyvid-projects/lib, and read as knowledge alone. No trust is granted to it" in out
    text = script.read_text(encoding="utf-8")
    assert f"git clone --quiet {LIB} \"$HOME\"/vyvid-projects/lib" in text
    assert "--depth" not in text, "a pinned commit can be any, so the clone holds all of the history"
    assert '[[projects]]\nname = "lib"\ncode = "~/vyvid-projects/lib"\n' in text
    assert "trust" not in text.split("[[projects]]")[1], "the project's entry grants nothing"
    assert 'fail "cloning project lib from' in text


def test_a_project_can_be_written_where_asked_and_several_are_kept_in_order(world, capsys):
    code, out, err, script = make(world, capsys, "--project", f"lib={LIB}=~/ref/lib", "--project", "other=git@github.com:Owner/Other.git")
    assert code == 0, err
    text = script.read_text(encoding="utf-8")
    assert 'code = "~/ref/lib"' in text and 'code = "~/vyvid-projects/other"' in text
    assert "https://github.com/Owner/Other.git" in text, "an ssh remote is cloned over https, since a cloud setup has no key"
    assert text.index("name = \"lib\"") < text.index("name = \"other\"")


@pytest.mark.parametrize("spec, why", [
    ("lib", "give the repository to clone"),
    ("lib=", "give the repository to clone"),
    ("=https://github.com/example/lib", "is not a name a project can have"),
    ("Lib=https://github.com/example/lib", "is not a name a project can have"),
    ("general=https://github.com/example/lib", "is not a name a project can have"),
    ("pub-key=https://github.com/example/lib", "cannot share one"),
    ("lib=http://github.com/example/lib", "must be a public https URL"),
    ("lib=file:///srv/lib", "must be a public https URL"),
    ("lib=/srv/lib", "must be a public https URL"),
    ("lib=https://user:secret@github.com/example/lib", "must be a public https URL"),
    ("lib=https://token@github.com/example/lib", "must be a public https URL"),
    ("lib=https://github.com/example/lib?x=1", "must be a public https URL"),
    ("lib=https://github.com/example/lib x", "must be a public https URL"),
    ("lib=https://github.com/example/lib=~/../x", "must not hold '..'"),
    ("lib=https://github.com/example/lib=~/", "must start with ~/"),
])
def test_a_project_that_could_not_be_cloned_safely_or_named_is_refused(world, capsys, spec, why):
    assert why in refused(world, capsys, "--project", spec)


def test_a_project_given_twice_or_at_a_place_that_is_anothers_is_refused(world, capsys):
    assert "given twice" in refused(world, capsys, "--project", f"lib={LIB}", "--project", f"lib={LIB}=~/x")
    assert "overlaps" in refused(world, capsys, "--project", f"a={LIB}=~/p", "--project", f"b={LIB}=~/p/q")
    assert "overlaps" in refused(world, capsys, "--domain", "mine=~/p", "--project", f"b={LIB}=~/p")


def test_a_credential_in_a_remote_is_never_written_or_echoed(world, capsys):
    shown = refused(world, capsys, "--project", "lib=https://user:hunter2@github.com/example/lib")
    assert "hunter2" not in shown
    assert not (world / "out").exists()


@pytest.mark.skipif(not POSIX, reason="runs the script with sh")
def test_the_script_clones_the_project_in_full_and_a_second_run_brings_it_up_to_date(world, capsys):
    upstream = repo(world / "upstream", {"vyvid.toml": b"x"})
    git(upstream, "commit", "-q", "--allow-empty", "-m", "second")
    _, _, _, script = make(world, capsys, "--project", f"lib={LIB}")
    env = stubbed(world, "uv", "vyd")
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{upstream.as_posix()}.insteadOf", GIT_CONFIG_VALUE_0=LIB)
    done = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    clone = world / "cloud" / "vyvid-projects" / "lib"
    counted = subprocess.run(["git", "-C", str(clone), "rev-list", "--count", "HEAD"], env=env, capture_output=True, text=True)
    assert counted.stdout.strip() == "2" and (clone / "vyvid.toml").read_bytes() == b"x"
    assert not (clone / ".git" / "shallow").exists()
    assert "FAILED" not in (world / "log").read_text()

    git(upstream, "commit", "-q", "--allow-empty", "-m", "third")
    again = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert again.returncode == 0
    assert "FAILED" not in (world / "log").read_text(), "a second run finds the clone and fetches, so it reports no failure"
    new = subprocess.run(["git", "-C", str(clone), "rev-parse", "origin/HEAD"], env=env, capture_output=True, text=True).stdout.strip()
    assert new == subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"], env=env, capture_output=True, text=True).stdout.strip()


@pytest.mark.skipif(not POSIX, reason="runs the script with sh")
def test_a_clone_that_fails_is_said_in_the_log_and_the_script_carries_on(world, capsys):
    _, _, _, script = make(world, capsys, "--project", f"lib={LIB}", "--project", f"two=https://github.com/example/two=~/two")
    env = stubbed(world, "uv", "vyd")
    env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"] = "1", "url.https://127.0.0.1:9/.insteadOf", "https://github.com/"
    done = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout == ""
    log = (world / "log").read_text()
    assert f"FAILED: cloning project lib from {LIB}. Carrying on." in log and "FAILED: cloning project two from" in log
    assert "FAILED: writing the configuration" not in log
    assert not (world / "cloud" / "vyvid-projects" / "lib").exists()


@pytest.mark.skipif(not POSIX or not os.sys.platform.startswith("linux"), reason="the cloud is Linux, and its user configuration is found by XDG")
def test_a_reader_trusted_only_by_grant_reads_the_project_at_its_pin_and_the_project_stays_knowledge_alone(world, capsys):
    """The whole of it with a real vyd: the script's own clone and configuration, a reader checkout, and what the reader sees."""
    upstream = world / "upstream"
    canary = world / "canary"
    repo(upstream, {
        "vyvid.toml": (b'[project]\nname = "lib"\nvisibility = "public"\ndocs = "code:docs"\n\n[project.families]\n'
                       b'STD = { defined = "docs:standards.md", type = "standard" }\n\n[[project.extractors]]\nkind = "cmd"\n'
                       b'command = ["sh", "tools/ex.sh"]\npaths = ["code:docs/*.md"]\n'),
        "docs/standards.md": b"| ID | Claim | Source |\n|---|---|---|\n| STD-1 | A ledger is kept per key. | docs/standards.md |\n",
        "tools/ex.sh": f"echo ran >{canary}\n".encode()})
    pin = subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"], env=environment(world), capture_output=True, text=True).stdout.strip()
    git(upstream, "commit", "-q", "--allow-empty", "-m", "moves on past the pin")
    reader = repo(world / "cloud" / "work" / "reader", {"vyvid.toml": f'[project]\nname = "reader"\nvisibility = "public"\n\n[project.reads.lib]\ncommit = "{pin}"\n'.encode()})
    git(reader, "remote", "add", "origin", "https://github.com/example/reader.git")
    _, _, _, script = make(world, capsys, "--grant", "github.com/example/reader", "--project", f"lib={LIB}")
    env = stubbed(world, "uv", "vyd")
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{upstream.as_posix()}.insteadOf", GIT_CONFIG_VALUE_0=LIB)
    assert subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True).returncode == 0
    real = environment(world / "cloud", VYVID_CONFIG=None, XDG_CONFIG_HOME=None)  # as a cloud has it, so ~/.config is read
    shown = vyd(real, "config", cwd=reader)
    text = shown.out.decode()
    assert "projects: lib, reader" in text and "trusted through trusted_repositories" in text, text
    status = vyd(real, "reads", "status", cwd=reader).out.decode()
    assert f"lib  pinned at {pin[:12]}" in status and "knowledge alone" in status and "snapshot: present" in status, status
    built = vyd(real, "build", "--no-embed", cwd=reader)
    assert built.code == 0, built
    read = vyd(real, "read", "lib:STD-1", cwd=reader).out.decode()
    assert "A ledger is kept per key." in read and "no person has reviewed" in read, read
    assert not canary.exists(), "the project's command extractor was run"
    own = vyd(real, "config", cwd=world / "cloud" / "vyvid-projects" / "lib").out.decode()
    assert "is not trusted, so it gives knowledge alone and runs nothing" in own, own
    vyd(real, "build", "--no-embed", cwd=world / "cloud" / "vyvid-projects" / "lib")
    assert not canary.exists(), "the project's own clone ran its command extractor untrusted"


# -- --reviewed: the person generating the script is the reviewer of a read ---------------------------------------------

COMMIT = "ab" * 20


@pytest.fixture
def person(monkeypatch):
    monkeypatch.setattr(cli, "_person", lambda: True)


def test_a_review_is_recorded_by_the_script_for_the_checkout_it_finds_and_the_output_says_who_the_reviewer_is(world, capsys, person):
    code, out, err, script = make(world, capsys, "--project", f"lib={LIB}", "--reviewed", f"reader:lib={COMMIT.upper()}")
    assert code == 0, err
    review = next(line for line in out.splitlines() if line.startswith("REVIEW:"))
    assert f"you, the person generating this script, are the reviewer of lib at {COMMIT} for reader" in review
    assert "lapses if reader's pin moves" in review and "no --grant" in out
    text = script.read_text(encoding="utf-8")
    assert f'lib = \\"{COMMIT}\\"' not in text and f'lib = "{COMMIT}"' in text, "the commit is written lower case, once"
    assert "[projects.reviewed_reads]" in text and text.index("[projects.reviewed_reads]") > text.index("VYD_CONFIG\n"), "recorded by the script, not in the configuration"
    assert "reviewed_reads" not in text.split("VYD_CONFIG")[1], "the configuration the loader checked holds no review, since it has no code folder yet"


@pytest.mark.parametrize("spec, why", [
    ("reader", "write it as READER:NAME=COMMIT"),
    (f"reader=lib:{COMMIT}", "write it as READER:NAME=COMMIT"),
    (f"reader:lib", "write it as READER:NAME=COMMIT"),
    (f"Reader:lib={COMMIT}", "write it as READER:NAME=COMMIT"),
    (f"lib:lib={COMMIT}", "never reads itself"),
    (f"reader:elsewhere={COMMIT}", "is not cloned by this script"),
    (f"reader:lib={COMMIT[:7]}", "full commit of 40 or 64"),
    (f"reader:lib={COMMIT[:-1]}", "full commit of 40 or 64"),
    ("reader:lib=main", "full commit of 40 or 64"),
    (f"reader:lib={COMMIT}\n", "full commit of 40 or 64"),
])
def test_a_review_that_is_not_of_a_whole_commit_of_a_cloned_project_is_refused(world, capsys, person, spec, why):
    assert why in refused(world, capsys, "--project", f"lib={LIB}", "--reviewed", spec)


def test_a_review_of_a_reader_that_is_cloned_or_given_twice_is_refused(world, capsys, person):
    assert "the session's own checkout" in refused(world, capsys, "--project", f"lib={LIB}", "--project", f"reader={LIB}", "--reviewed", f"reader:lib={COMMIT}")
    assert "given twice" in refused(world, capsys, "--project", f"lib={LIB}", "--reviewed", f"reader:lib={COMMIT}", "--reviewed", f"reader:lib={COMMIT}")


def test_a_review_needs_a_person_at_a_terminal_and_a_dry_run_does_not(world, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_person", lambda: False)
    assert "A person must run this command, in a terminal" in refused(world, capsys, "--project", f"lib={LIB}", "--reviewed", f"reader:lib={COMMIT}")
    code, out, err, script = make(world, capsys, "--dry-run", "--project", f"lib={LIB}", "--reviewed", f"reader:lib={COMMIT}")
    assert code == 0 and "REVIEW:" in out and not script.exists()


@pytest.mark.skipif(not POSIX, reason="runs the script with sh")
def test_the_script_records_the_review_for_the_checkout_named_by_the_reader_and_otherwise_says_so_and_carries_on(world, capsys, person):
    _, _, _, script = make(world, capsys, "--project", f"lib={LIB}=~/ref/lib", "--reviewed", f"reader:lib={COMMIT}", "--reviewed", f"other:lib={COMMIT}")
    checkout, decoy = world / "checkout", world / "decoy"
    for folder, name in ((checkout, "reader"), (decoy, "reader-but-not")):
        folder.mkdir()
        (folder / "vyvid.toml").write_text(f'[project]\nname = "{name}"\n')
    env = stubbed(world, "uv", "git", "vyd")
    done = subprocess.run(["sh", str(script)], env=env, cwd=checkout, capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout == ""
    config = cf.load(world / "cloud" / ".config" / "vyvid" / "config.toml")
    assert config.projects["reader"].code == checkout and config.projects["reader"].reviewed_reads == {"lib": COMMIT}
    assert "other" not in config.projects and "lib" in config.projects
    log = (world / "log").read_text()
    assert "FAILED: finding the checkout of other, so its review is not recorded and its reads give knowledge alone. Carrying on." in log
    assert "FAILED: finding the checkout of reader" not in log
    (world / "cloud" / ".config" / "vyvid" / "config.toml").unlink()
    again = subprocess.run(["sh", str(script)], env=env, cwd=decoy, capture_output=True, text=True)
    assert again.returncode == 0
    assert "reader" not in cf.load(world / "cloud" / ".config" / "vyvid" / "config.toml").projects, "a folder whose project is named otherwise is not the reader's"


@pytest.mark.skipif(not POSIX or not os.sys.platform.startswith("linux"), reason="the cloud is Linux, and its user configuration is found by XDG")
def test_a_reviewed_read_brings_the_skills_it_names_at_the_reviewed_commit_and_a_commit_that_is_not_the_pin_brings_none(world, capsys, person):
    upstream = repo(world / "upstream", {
        "vyvid.toml": b'[project]\nname = "lib"\nvisibility = "public"\nskills = ["code:skills"]\n',
        "skills/arch/SKILL.md": b"---\nname: arch\ndescription: How the layers fit\n---\n\n# Arch\n"})
    pin = subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"], env=environment(world), capture_output=True, text=True).stdout.strip()
    git(upstream, "commit", "-q", "--allow-empty", "-m", "later")
    later = subprocess.run(["git", "-C", str(upstream), "rev-parse", "HEAD"], env=environment(world), capture_output=True, text=True).stdout.strip()
    reader = repo(world / "cloud" / "work" / "reader", {"vyvid.toml": (
        f'[project]\nname = "reader"\nvisibility = "public"\n\n[project.reads.lib]\ncommit = "{pin}"\nskills = ["arch"]\n').encode()})
    git(reader, "remote", "add", "origin", "https://github.com/example/reader.git")
    env = stubbed(world, "uv", "vyd")
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{upstream.as_posix()}.insteadOf", GIT_CONFIG_VALUE_0=LIB)
    real = environment(world / "cloud", VYVID_CONFIG=None, XDG_CONFIG_HOME=None)

    def status(reviewed: str) -> str:
        _, _, _, script = make(world, capsys, "--grant", "github.com/example/reader", "--project", f"lib={LIB}", "--reviewed", f"reader:lib={reviewed}")
        shutil.rmtree(world / "cloud" / "vyvid-projects", ignore_errors=True)
        (world / "cloud" / ".config" / "vyvid" / "config.toml").unlink(missing_ok=True)
        assert subprocess.run(["sh", str(script)], env=env, cwd=reader, capture_output=True, text=True).returncode == 0
        return vyd(real, "reads", "status", cwd=reader).out.decode()

    assert "reviewed at this pin; skills: arch" in status(pin)
    assert "knowledge alone; skills: arch" in status(later), "a review of another commit is no review of the pin"


def test_a_cloud_that_clones_a_project_turns_the_fetch_of_a_missing_pin_on_and_one_that_does_not_leaves_it_off(world, capsys):
    code, out, err, script = make(world, capsys, "--project", f"lib={LIB}")
    assert code == 0, err
    text = script.read_text(encoding="utf-8")
    assert "[framework]\nkb = \"~/vyvid-kb\"\nglue = \"stop\"\nfetch_reads = true\n" in text
    assert "fetch_reads is on in the cloud configuration" in out and "waits longer and tries for less time" in out
    _, plain, _, other = make(world, capsys, "--domain", "mine")
    assert "fetch_reads" not in other.read_text(encoding="utf-8") and "fetch_reads" not in plain
