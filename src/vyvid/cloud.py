# SPDX-License-Identifier: MIT
"""``vyd cloud script``: a setup script a person pastes into their own cloud environment.

A cloud session cannot clone a private repository, and the only place private text can reach it is the setup script. So the
script carries the files of the private domains the person names, each as base64, and the configuration that makes them
domains, and clones the public ones. It is written to a file and never printed, since it holds private text. Nothing is
embedded that was not named. The configuration inside it is checked by the real loader before the script is written.

A cloud session has a guard only where the script is told to write one: ``--guard`` names the embedded domains whose lists it
reads, since the lists on the person's machine are not the cloud's. The script then installs the hooks, as ``vyd install`` does.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from . import config as cf
from .configure import Refusal, _block
from .credentials import private_file

LIMIT = 64 * 1024  # what an environment's setup script may hold, about
FILE_LIMIT = 256 * 1024
ALWAYS = ".vyd-cloud"  # where a generated always-on rule is written in an embedded domain
INSTALL = "git+https://github.com/nebularis/vyvid.git"
SCP = re.compile(r"^[^@/:]+@([^/:]+):(?!\d)(.*)$")
SSH = re.compile(r"^ssh://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.*)$")


def https(url: str) -> str:
    """A remote with an ssh form written as the https URL of the same repository, since a cloud setup has no key."""
    for form in (SCP, SSH):
        if m := form.match(url.strip()):
            return f"https://{m.group(1)}/{m.group(2)}"
    return url.strip()


def _git(folder: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True)


def _place(label: str, given: str) -> str:
    """A path under the cloud's home folder, as ``~/...``. Raises Refusal naming ``label`` for anything else."""
    if not given.startswith("~/") or len(given.rstrip("/")) <= 2:
        raise Refusal(f"{label}: the path '{given}' must start with ~/ and name a folder under it")
    if ".." in given.split("/"):
        raise Refusal(f"{label}: the path '{given}' must not hold '..'")
    return given.rstrip("/")


def destination(name: str, scope: cf.Scope, given: str | None) -> str:
    """Where a domain is written in the cloud, as ``~/...``."""
    if given is not None:
        return _place(f"domain {name}", given)
    home = Path.home().resolve()
    folder = scope.path.resolve()
    if folder == home or not folder.is_relative_to(home):
        raise Refusal(f"domain {name}: its folder is outside the home folder, so give the place to write it in the cloud as --domain {name}=~/PATH")
    return "~/" + folder.relative_to(home).as_posix()


def tracked(name: str, folder: Path) -> list[tuple[str, bytes]]:
    """Each file git tracks in the domain's folder, as name and bytes. Refuses what could leave the folder or is too large."""
    if not folder.is_dir() or _git(folder, "rev-parse", "--is-inside-work-tree").returncode:
        raise Refusal(f"domain {name}: its folder is not a git repository, and only the files git tracks are embedded")
    listed = _git(folder, "ls-files", "-z")
    if listed.returncode:
        raise Refusal(f"domain {name}: git could not list its files")
    root, files, problems = folder.resolve(), [], []
    for rel in cf.git_names(listed.stdout):
        path = folder / rel
        shown = f"domain {name}: {rel}"
        if rel.startswith("/") or ".." in Path(rel).parts or not path.resolve().is_relative_to(root):
            problems.append(f"{shown} leaves the domain's folder, so it is not embedded")
        elif not path.is_file():
            problems.append(f"{shown} is tracked and not a readable file here. Restore or commit its removal")
        elif path.stat().st_size > FILE_LIMIT:
            problems.append(f"{shown} is over {FILE_LIMIT // 1024} KB")
        else:
            files.append((rel, path.read_bytes()))
    if problems:
        raise Refusal(*problems)
    return files


def skill_files(scope: cf.Scope, files: list[tuple[str, bytes]]) -> list[str]:
    """The tracked ``SKILL.md`` of each skill in the domain's skill folders, as names in the domain."""
    root = scope.path.resolve()
    folders = [p.resolve().relative_to(root).as_posix() for p in scope.skills if p.resolve().is_relative_to(root)]
    return [rel for rel, _ in files for f in folders if re.fullmatch(re.escape(f) + r"/[^/]+/SKILL\.md", rel)]


def always_rule(name: str, place: str, skills: list[str]) -> bytes:
    """A rule file that imports each skill, so a domain carried into the cloud applies in every session there, as the person
    chose by naming it. On their own machine its skills still load only when relevant."""
    lines = [f"# {name}, always on in this cloud session", "",
             "The setup script carried this domain into the session, so each of its skills applies in every session here.", ""]
    return "\n".join(lines + [f"@{place}/{rel}" for rel in skills]).encode() + b"\n"


def _home(path: str) -> str:
    """A ``~/x`` path as shell words that expand ``$HOME``."""
    return '"$HOME"/' + shlex.quote(path[2:])


def project_spec(item: str, domains: set[str], taken: list[str]) -> tuple[str, str, str]:
    """A ``--project NAME=REMOTE[=~/PATH]`` as the project's name, the https remote to clone and where, as ``~/...``.
    Raises Refusal for a name the configuration cannot hold, a remote that is not plain https or carries a credential, and a
    path outside the home folder or on another project's."""
    name, _, rest = item.partition("=")
    remote, path = rest, f"~/vyvid-projects/{name}"
    if "=~/" in rest:
        remote, _, given = rest.rpartition("=")
        path = given
    label = f"--project {name or item}"
    if not cf.NAME_RE.match(name) or name == "general":
        raise Refusal(f"{label}: '{name}' is not a name a project can have, which is lower case letters, digits and '-' starting with a letter")
    if name in domains:
        raise Refusal(f"{label}: the script already makes a domain of that name, and a project and a domain cannot share one")
    if not remote:
        raise Refusal(f"{label}: give the repository to clone, as --project {name}=https://host/owner/repository")
    remote = https(remote)
    parts = urlsplit(remote)
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc or parts.query or parts.fragment \
            or any(c.isspace() or ord(c) < 32 for c in remote):
        shown = f"{parts.scheme}://{parts.hostname}{parts.path}" if parts.hostname else "the remote"  # never echo a credential that was typed
        raise Refusal(f"{label}: '{shown}' must be a public https URL of a repository, with no user, password, query or fragment, since a cloud setup holds no key")
    place = _place(label, path)
    for other in taken:
        if place == other or place.startswith(other + "/") or other.startswith(place + "/"):
            raise Refusal(f"{label}: {place} overlaps {other}, which another project or domain is written to")
    return name, remote, place


def project_lines(name: str, remote: str, place: str) -> list[str]:
    """The script's lines that clone a project in full, so the commit a reader pins is in it, or bring an earlier clone up to date."""
    where = _home(place)
    return [f"# Project {name}, read as knowledge alone by a project that pins a commit of it.",
            f'if [ -d {where}/.git ]; then git -C {where} fetch --quiet origin || fail "updating project {name}"',
            f'else mkdir -p "$(dirname {where})" && GIT_TERMINAL_PROMPT=0 git clone --quiet {shlex.quote(remote)} {where} || fail "cloning project {name} from {shlex.quote(remote)}"; fi']


def reviewed_spec(item: str, projects: set[str]) -> tuple[str, str, str]:
    """A ``--reviewed READER:NAME=COMMIT`` as the reader, the project it reads and the full commit reviewed. Raises Refusal for a
    read of a project the script does not clone, a reader that is itself cloned, and anything but a whole commit, since a person
    reviews one commit and a prefix could name another later."""
    head, sep, commit = item.partition("=")
    reader, colon, name = head.partition(":")
    label = f"--reviewed {item}"
    if not (sep and colon and cf.NAME_RE.match(reader) and cf.NAME_RE.match(name)):
        raise Refusal(f"{label}: write it as READER:NAME=COMMIT, the project that reads, the project it reads and the full commit you reviewed")
    if reader == name:
        raise Refusal(f"{label}: a project never reads itself")
    if name not in projects:
        raise Refusal(f"{label}: '{name}' is not cloned by this script, so name it with --project {name}=REMOTE")
    if reader in projects:
        raise Refusal(f"{label}: '{reader}' is cloned with --project, and the reader is the session's own checkout")
    if not cf.FULL_COMMIT_RE.fullmatch(commit):  # `$` also matches before a newline, which would write a second line
        raise Refusal(f"{label}: the commit must be a full commit of 40 or 64 hexadecimal characters")
    return reader, name, commit.lower()


def review_entry(reader: str, reads: dict[str, str], code: str = "%s") -> str:
    """The user's record of what was reviewed for ``reader``, as TOML with ``\\n`` written for ``printf`` to turn into lines."""
    text = f'[[projects]]\nname = "{reader}"\ncode = "{code}"\n\n[projects.reviewed_reads]\n' + "".join(f'{n} = "{c}"\n' for n, c in reads.items())
    return "\\n" + text.replace("\n", "\\n")


def reviewed_lines(reader: str, reads: dict[str, str]) -> list[str]:
    """Lines that write that record once ``reader``'s checkout is found, which is where a cloud session starts setup, or a folder
    under /home/user holding the ``vyvid.toml`` that names it. The record needs a code folder, and the script cannot know it before
    the session has one. Without a checkout nothing is written, and the read gives knowledge alone."""
    find = (f'd=$(for f in /home/user/*/{cf.PROJECT_FILE} "$PWD/{cf.PROJECT_FILE}"; do '
            f'grep -Eq \'^name[[:space:]]*=[[:space:]]*"{reader}"\' "$f" 2>/dev/null && {{ dirname "$f"; break; }}; done)')
    return [f"# The review of what {reader} reads, recorded once its checkout is found.", find, 'case "$d" in',
            f'  ""|*[!A-Za-z0-9._/@+-]*) fail "finding the checkout of {reader}, so its review is not recorded and its reads give knowledge alone" ;;',
            f"  *) printf '{review_entry(reader, reads)}' \"$d\" >>\"$HOME/.config/vyvid/config.toml\" || fail \"recording the review for {reader}\" ;;", "esac"]


RUNNABLE = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")


def run_lines(path: str) -> list[str]:
    """Lines that run a setup script of the project's own from the session's checkout, which a cloud session clones under
    /home/user and starts setup in. Raises Refusal for anything but a plain path inside a repository, so it needs no quoting."""
    if not RUNNABLE.fullmatch(path) or any(part in (".", "..") for part in path.split("/")):
        raise Refusal(f"--run '{path}' must be a path inside the repository of letters, digits, '.', '_', '-' and '/', such as tools/setup.sh")
    return ["# The project's own setup, run from the session's checkout.",
            f's=$(ls -d /home/user/*/{path} "$PWD"/{path} 2>/dev/null | head -1)',
            f'if [ -n "$s" ]; then bash "$s"; else echo "vyd cloud script: no {path} in a checkout, so the project\'s own setup did not run"; fi',
            "true"]


CLASSES = ("upstreams", "private-upstreams")  # the files that say which repositories are public and which are private, at a domain's root or in its guard folder


def guard_files(files: list[tuple[str, bytes]]) -> list[str]:
    """The tracked files a guard reads: its folder, and the lists of repositories that a domain may keep at its root."""
    return [rel for rel, _ in files if rel.startswith("guard/") or rel in CLASSES]


def classifies(files: list[tuple[str, bytes]]) -> bool:
    """Whether a domain's upstreams or private-upstreams holds an entry, which is all that makes a repository public or private."""
    return any(rel in CLASSES + tuple(f"guard/{c}" for c in CLASSES) and any(line.strip() and not line.strip().startswith("#")
                                                                              for line in data.decode("utf-8", "replace").splitlines())
               for rel, data in files)


def owner_spec(item: str) -> str:
    """A ``--watch-owner`` as the guard reads it. Raises Refusal for anything but host/owner."""
    owner = item.strip().lower()
    if not cf.OWNER_RE.match(owner):
        raise Refusal(f"--watch-owner {item}: write it as host/owner, such as github.com/example")
    return owner


# The keys of a domain's entry that the script writes itself, for where the cloud keeps the domain and how far it trusts it.
WRITTEN_BY_SCRIPT = {"name", "path", "remote", "trust", "commit", "visibility", "git"}
LOCAL_PATH = re.compile(r"(?:[~/\\]|kb:|[A-Za-z]:[\\/])")


def strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings(v)]
    return [s for v in value for s in strings(v)] if isinstance(value, list) else []


def carried(config: cf.Config, name: str, notes: list[str]) -> dict:
    """The keys of the user's entry for a domain that the script does not write itself, such as its parents, skill_form and
    description, so the cloud reads the domain as this machine does. A key naming a path of this machine is left out, with a
    note, since the cloud has no such folder, and the cloud reads the domain's own manifest or default there."""
    out = {}
    for key, value in config.domain_entries.get(name, {}).items():
        if key in WRITTEN_BY_SCRIPT:
            continue
        if any(LOCAL_PATH.match(s) for s in strings(value)):
            notes.append(f"domain {name}: its {key} names a path of this machine, so it is left out and the cloud reads the domain's own")
            continue
        out[key] = value
    return out


def build(config: cf.Config, named: list[str], grants: list[str], run: str | None = None,
          projects: list[str] | None = None, reviewed: list[str] | None = None, guard: list[str] | None = None,
          owners: list[str] | None = None) -> tuple[str, list[str], str]:
    """The script's text, the lines that say what went into it, and its fingerprint. Raises Refusal.
    ``guard`` names embedded domains that supply the cloud guard's lists. ``owners`` are the watched ``host/owner`` entries, the
    configuration's own where it is None and none where it is empty."""
    chosen: dict[str, str | None] = {}
    for item in named:
        name, _, given = item.partition("=")
        if name not in config.domains:
            raise Refusal(f"domain {name} is not in the configuration")
        chosen[name] = given if "=" in item else None
    embedded, notes, public, always, held, listed = {}, [], [], {}, {}, {}
    for name, scope in config.domains.items():
        if name in chosen:
            if scope.path is None:
                raise Refusal(f"domain {name} has no folder")
            files = tracked(name, scope.path)
            place = destination(name, scope, chosen[name])
            embedded[name] = (place, files)
            held[name], listed[name] = guard_files(files), classifies(files)
            notes.append(f"domain {name}: embedded, {len(files)} file{'' if len(files) == 1 else 's'} at {place}")
            if not scope.always_rules and (skills := skill_files(scope, files)):
                always[name] = always_rule(name, place, skills)
                notes.append(f"domain {name}: its {len(skills)} skill{'' if len(skills) == 1 else 's'} always on in the cloud")
        elif scope.visibility == "private":
            notes.append(f"domain {name}: left out, it was not named with --domain")
        else:
            remote = scope.remote[0] if isinstance(scope.remote, list) and scope.remote else scope.remote
            if not remote and scope.path is not None:
                done = _git(scope.path, "config", "--get", "remote.origin.url")
                remote = done.stdout.decode("utf-8", "replace").strip() if not done.returncode else None
            if not remote:
                notes.append(f"domain {name}: left out, it has no remote")
                continue
            entry = {"name": name, **carried(config, name, notes), "remote": https(remote), "trust": scope.trust, **({"commit": scope.commit} if scope.commit else {}),
                     "visibility": "public", "git": {"pull": "manual", "commit": "manual", "push": "manual"}}
            public.append(entry)
            notes.append(f"domain {name}: cloned from {https(remote)}")
    guarded = list(dict.fromkeys(guard or []))
    if owners is not None and not guarded:
        raise Refusal("--watch-owner and --no-watch-owners need --guard, since only a guard watches owners")
    for g in guarded:
        if g not in embedded:
            raise Refusal(f"--guard {g}: the script does not embed domain {g}, and a guard reads only the lists of a domain it carries. Name it with --domain {g} as well")
        if not held[g]:
            raise Refusal(f"--guard {g}: domain {g} tracks no guard folder and no upstreams or private-upstreams file, so it holds no list for a guard to read")
    watching = tuple(dict.fromkeys(owner_spec(o) for o in (config.guard.watch_owners if owners is None else owners))) if guarded else ()
    if watching and not any(listed[g] for g in guarded):
        raise Refusal(f"the guard would watch {', '.join(watching)}, and none of {', '.join(guarded)} holds an upstreams or private-upstreams file with an entry. "
                      "Every repository under a watched owner would be in neither list, so every commit in one would stop. Add the lists to a guard domain, or watch no owner with --no-watch-owners")
    if guarded:
        notes.append(f"guard: domains {', '.join(guarded)}, watching {', '.join(watching) or 'no owner'}. The script installs its git hooks and writes the guard's state to its log")
        if not any(listed[g] for g in guarded):
            notes.append(f"WARNING: none of {', '.join(guarded)} holds an upstreams or private-upstreams entry, so no repository is public or private to the guard, and it checks nothing")
        if left := [d for d in config.guard.domains if d not in guarded]:
            notes.append(f"guard: your machine's guard also reads {', '.join(left)}, which the cloud guard does not, so the lists of {'it' if len(left) == 1 else 'them'} do not apply in the cloud")
        if config.guard.terms or config.guard.public_terms:
            notes.append("guard: your machine's extra term files (terms, public_terms) are not carried, so they do not apply in the cloud")
        if dropped := [o for o in config.guard.watch_owners if o not in watching]:
            notes.append(f"guard: your machine watches {', '.join(dropped)}, which the cloud guard does not")
    elif config.guard.on:
        notes.append(f"NO GUARD: your machine's guard (domains {', '.join(config.guard.domains) or 'none'}) is not carried, and this script configures none, so a cloud session has no guard. Name an embedded domain with --guard")
    for name in embedded:
        if held[name] and name not in guarded:
            notes.append(f"{'guard: ' if guarded else 'NO GUARD: '}domain {name} holds guard lists ({len(held[name])} file{'' if len(held[name]) == 1 else 's'}) that "
                         + ("the cloud guard does not read. Add --guard " + name if guarded else "nothing in the cloud reads, since this script configures no guard. Add --guard " + name))
    kept: list[tuple[str, str, str]] = []
    taken = [place for place, _ in embedded.values()]
    for item in projects or []:
        spec = project_spec(item, set(embedded) | {e['name'] for e in public}, taken)
        if any(spec[0] == k[0] for k in kept):
            raise Refusal(f"--project {spec[0]} is given twice")
        kept.append(spec)
        taken.append(spec[2])
        notes.append(f"project {spec[0]}: cloned in full from {spec[1]} to {spec[2]}, and read as knowledge alone. No trust is granted to it,"
                     f" so its own vyvid.toml runs nothing. A project that pins a commit of it reads that commit")
    reviews: dict[str, dict[str, str]] = {}
    for item in reviewed or []:
        reader, name, commit = reviewed_spec(item, {k[0] for k in kept})
        if name in reviews.get(reader, {}):
            raise Refusal(f"--reviewed {reader}:{name} is given twice")
        reviews.setdefault(reader, {})[name] = commit
        notes.append(f"REVIEW: you, the person generating this script, are the reviewer of {name} at {commit} for {reader}. {reader} will carry the "
                     f"skills and recipes it names from {name} at that commit into its sessions, as if you had run vyd reads review there. "
                     f"Read what {name} would bring at that commit first. It lapses if {reader}'s pin moves, and then the read gives knowledge alone")
        if not grants:
            notes.append(f"{reader}: no --grant, so its vyvid.toml may not be trusted in the cloud, and the read it declares may not be made")
    framework = {"kb": "~/vyvid-kb", "glue": "stop", **({"fetch_reads": True} if kept else {}), **({"trusted_repositories": grants} if grants else {})}
    if kept:
        notes.append("fetch_reads is on in the cloud configuration, so a read whose pin the clone lacks fetches it from origin, and after a failure waits longer and tries for less time")
    blocks = [_block("framework", framework, array=False)]
    if guarded:
        blocks.append(_block("framework.guard", {"domains": guarded, **({"watch_owners": list(watching)} if watching else {})}, array=False))
    blocks += [_block("domains", {"name": n, **carried(config, n, notes), "path": place, "trust": "own", "visibility": "private",
                                  **({"always_rules": f"self:{ALWAYS}/{n}.md"} if n in always else {})}) for n, (place, _) in embedded.items()]
    blocks += [_block("domains", e) for e in public]
    blocks += [_block("projects", {"name": n, "code": place}) for n, _, place in kept]
    toml = "\n\n".join("\n".join(b) for b in blocks) + "\n"
    # The reviews are appended by the script once the reader's checkout is found. Here they are checked with a stand-in folder.
    checked = toml + "".join("\n" + review_entry(r, v, "~/checkout").replace("\\n", "\n") for r, v in reviews.items())
    try:
        cf.load(Path("cloud-config.toml"), checked)
    except cf.ConfigError as error:
        raise Refusal("the configuration for the cloud environment cannot be used:", *error.problems) from error
    if "VYD_CONFIG" in toml:
        raise Refusal("the configuration holds the text that ends its here-document")

    body = ['LOG="${VYD_CLOUD_LOG:-/tmp/vyd-cloud-setup.log}"', 'exec 3>&1 4>&2 >"$LOG" 2>&1',
            'fail() { echo "FAILED: $1. Carrying on."; }',
            'export PATH="$HOME/.local/bin:$PATH"',
            'if command -v uv >/dev/null 2>&1; then',
            f'  uv tool install --force "{INSTALL}@v{__version__}" || fail "installing vyd"',
            'else',
            '  fail "uv was not found, so vyd was not installed. Each step below that runs vyd fails, and this session has no domains, skills or guard. Put uv in the environment\'s image, or install it before this script"',
            'fi',
            'put() { mkdir -p "$(dirname "$1")" && base64 -d >"$1"; }']
    for name, (place, files) in embedded.items():
        for rel, data in files + ([(f"{ALWAYS}/{name}.md", always[name])] if name in always else []):
            body += [f'put {_home(place + "/" + rel)} <<\'VYD_B64\' || fail "writing {shlex.quote(name + "/" + rel)}"',
                     *base64.encodebytes(data).decode().splitlines(), "VYD_B64"]
    for name, remote, place in kept:
        body += project_lines(name, remote, place)
    body += ['mkdir -p "$HOME/.config/vyvid" || fail "making the configuration folder"',
             "# The cloud runs Linux, so this is where the configuration is read from.",
             'cat >"$HOME/.config/vyvid/config.toml" <<\'VYD_CONFIG\' || fail "writing the configuration"', toml.rstrip("\n"), "VYD_CONFIG",
             *[line for reader, reads in reviews.items() for line in reviewed_lines(reader, reads)],
             'vyd kb clone || fail "cloning the public domains"',
             'vyd install --client claude-code || fail "installing the client files"',
             *(['# The guard\'s hooks are in git\'s global configuration, so the log says whether they are in place.',
                'git config --global --get core.hooksPath >/dev/null || fail "the guard\'s git hooks are not in place, so no commit in this session is checked"',
                'vyd guard status || fail "reading the guard\'s state"'] if guarded else []),
             "vyd --version", "vyd config | grep -E '^(configuration|domains):'",
             "# Output goes back where it went, and the script ends with success without exit, so lines pasted after it run.",
             'exec 1>&3 2>&4 3>&- 4>&-', "true", *(run_lines(run) if run is not None else [])]
    text = "\n".join(body) + "\n"
    digest = hashlib.sha256(text.encode()).hexdigest()[:12]
    head = ["#!/bin/sh", f"# Written by vyd cloud script, version {__version__}.",
            f"# Fingerprint {digest}, the first 12 hex digits of the SHA-256 of everything after these comments.",
            "# This script holds private text. Paste it only into a cloud environment that no one else uses."]
    return "\n".join(head) + "\n" + text, notes, digest


def command(output: str, domains: list[str], grants: list[str], dry_run: bool, run: str | None = None,
            projects: list[str] | None = None, reviewed: list[str] | None = None, person: Callable[[], bool] = lambda: False, *,
            guard: list[str] | None = None, owners: list[str] | None = None) -> int:
    try:
        if reviewed and not dry_run and not person():
            raise Refusal("--reviewed records a review, which lets a read bring skills and recipes into a project. A person must run this command, in a terminal")
        text, notes, digest = build(cf.load(), domains, grants, run, projects, reviewed, guard, owners)
        if run is not None:
            notes.append(f"then runs {run} from the session's checkout")
        data = text.encode()
        target = Path(output).expanduser()
        lines = [f"script {len(data)} bytes of {LIMIT} allowed", f"fingerprint {digest}", *notes]
        if len(data) > LIMIT:
            lines.insert(1, f"WARNING: {len(data)} bytes is over the {LIMIT} byte limit of a setup script. Name fewer domains")
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            private_file(target)
            try:
                target.chmod(0o600)
            except OSError:
                pass
            target.write_bytes(data)
            lines.insert(0, f"written {target}")
        else:
            lines.insert(0, f"would write {target}, and wrote nothing")
        print("\n".join(lines))
        return 0
    except Refusal as refusal:
        for problem in refusal.problems:
            print(f"vyd: {problem}", file=sys.stderr)
        return 1
    except cf.ConfigError as error:
        print(f"the configuration at {cf.config_path()} cannot be used:", file=sys.stderr)
        for problem in error.problems:
            print(f"  {problem}", file=sys.stderr)
        return 2
