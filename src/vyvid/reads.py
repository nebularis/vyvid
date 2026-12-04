# SPDX-License-Identifier: MIT
"""One project reading another's knowledge, from a snapshot of a commit it is pinned to.

The snapshot is ``git archive`` of the pinned commit from the clone the user configured for the read project, extracted
into the base store under the project's name and the commit, with a record of its tree. It is never a checkout, so the index
is reproducible, and a different pin is a different folder and so a rebuild. A snapshot whose files no longer match its record
is extracted again. A pinned commit the clone does not hold can be fetched from the clone's ``origin`` by its hash, since a pin
moves in the reader's repository and the clone may be older than the pin, as it is in a cloud environment that kept its setup.
That reaches the network, so a read does it by itself only where ``[framework] fetch_reads`` is true, and ``vyd reads fetch`` does
it when a person asks. ``fetch`` holds the memory of failures that keeps a machine with no network from paying for it on every command.

The read scope is built from the snapshot's own ``vyvid.toml`` cut down to knowledge: its families, vocabulary, facets,
register types and built-in extractors, and the extractors of the reader's domains it names. Its rules, contract, domains, delegates, moves, hooks and command extractors are
dropped. Its recipes and skills stay only by name in the reader's allow-list, and only under review.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import replace
from pathlib import Path

from . import fetch
from .config import COMMAND_KEYS, Config, Read, Scope, file_project, read_project_file

RECORD = "record"
# What of a read project's vyvid.toml survives: knowledge, and the names its skills and recipes would have.
KEPT = ("name", "visibility", "docs", "facets", "register_types", "vocabulary", "families", "extractors", "skills", "skill_prefix",
        "skill_values", "recipes", "catalogue")


def folder(config: Config, name: str, commit: str) -> Path:
    from .build import store_dir  # build imports resolve, which imports this module

    return store_dir(config) / "reads" / name / commit


def fingerprint(root: Path) -> str:
    """A digest of every file's name, size and modification time under ``root``, which an edit to the snapshot changes."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file() or p.is_symlink()):
        stat = path.lstat()
        digest.update(f"{path.relative_to(root).as_posix()}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode("utf-8"))
    return digest.hexdigest()


def _git(source: Path, *args: str, binary: bool = False):
    return subprocess.run(["git", "-C", str(source), *args], capture_output=True, text=not binary, **({} if binary else {"encoding": "utf-8", "errors": "replace"}))


ANNOUNCE = True  # whether a failed fetch is said on standard error, which ``vyd reads`` turns off since it says it in its own output
_told: set[tuple[str, str]] = set()  # the fetches said so far in this process, so a command says each once and a question never repeats it


def _missing(config: Config, read: Read, source: Path) -> tuple[bool, str]:
    """Try to bring the read's commit into the clone ``source``. Whether it is there now, and the note that says how."""
    where = f"reads {read.name}: commit {read.commit[:12]} is not in {source}"
    if not config.fetch_reads:
        return False, f"{where}. Fetching it from origin is off, so run vyd reads fetch {read.name}, fetch it there, or run vyd reads pin"
    outcome = fetch.fetch(source, read.commit)
    if outcome.ok:
        return True, f"reads {read.name}: commit {read.commit[:12]} was not in {source}, so it was fetched from origin"
    if not outcome.failures:
        return False, f"{where}, and {outcome.reason}. Fetch it there, or run vyd reads pin"
    note = f"{where}, and {outcome.failed()}. Run vyd reads fetch {read.name} to try now, fetch it there, or run vyd reads pin"
    if ANNOUNCE and (key := (str(source), read.commit)) not in _told:
        _told.add(key)
        print(f"NOTE: {note}", file=sys.stderr)
    return False, note


def fetch_command(config: Config, project: Scope, name: str) -> int:
    """``vyd reads fetch``: a person asks for one attempt now, whatever the wait and the ``fetch_reads`` setting say."""
    read = project.reads.get(name)
    source = source_of(config, name)
    if read is None:
        print(f"vyd: project {project.name} does not read {name}", file=sys.stderr)
        return 1
    if source is None or not source.is_dir():
        print(f"vyd: {name} has no configured code folder to fetch into", file=sys.stderr)
        return 1
    if _git(source, "rev-parse", "--verify", "--quiet", f"{read.commit}^{{tree}}").returncode == 0:
        print(f"commit {read.commit[:12]} is already in {source}, so nothing was fetched")
        return 0
    outcome = fetch.fetch(source, read.commit, force=True)
    if outcome.ok:
        print(f"fetched commit {read.commit[:12]} from origin into {source}")
        return 0
    print(f"vyd: commit {read.commit[:12]} is not in {source}, and " + (outcome.failed() if outcome.failures else outcome.reason), file=sys.stderr)
    return 1


def source_of(config: Config, name: str) -> Path | None:
    """The clone the user configured for the project ``name``."""
    code = config.entries.get(name, {}).get("code")
    return Path(code).expanduser() if code else None


def snapshot(config: Config, read: Read) -> tuple[Path | None, list[str]]:
    """The folder holding the read's commit, extracted now if it is missing or was changed, and the notes on how it got here."""
    source = source_of(config, read.name)
    base = folder(config, read.name, read.commit)
    tree, record = base / "tree", base / RECORD
    if source is None or not source.is_dir():
        return None, [f"reads {read.name}: the project has no configured code folder to take commit {read.commit[:12]} from"]
    notes: list[str] = []
    head = _git(source, "rev-parse", "--verify", "--quiet", f"{read.commit}^{{tree}}")
    if head.returncode != 0 or not head.stdout.strip():
        got, note = _missing(config, read, source)
        head = _git(source, "rev-parse", "--verify", "--quiet", f"{read.commit}^{{tree}}") if got else head
        if head.returncode != 0 or not head.stdout.strip():
            return None, [note]
        notes.append(note)
    wanted = head.stdout.strip()
    if tree.is_dir() and record.is_file():
        if record.read_text(encoding="utf-8").split() == [wanted, fingerprint(tree)]:
            return tree, notes
        notes.append(f"reads {read.name}: the snapshot of {read.commit[:12]} did not match its record, so it was extracted again")
    shutil.rmtree(base, ignore_errors=True)
    packed = _git(source, "archive", "--format=tar", read.commit, binary=True)
    if packed.returncode != 0:
        return None, [f"reads {read.name}: git archive of {read.commit[:12]} failed: {packed.stderr.decode('utf-8', 'replace').strip()}"]
    base.mkdir(parents=True)
    staged = Path(tempfile.mkdtemp(dir=base))
    with tarfile.TarFile(fileobj=io.BytesIO(packed.stdout)) as archive:
        archive.extractall(staged, filter="data")  # refuses a link or a path that leaves the folder
    os.replace(staged, tree)
    record.write_text(f"{wanted}\n{fingerprint(tree)}\n", encoding="utf-8", newline="\n")
    return tree, notes


def _cut(table: dict, read: Read, reviewed: bool, reader: Scope) -> dict:
    """The knowledge of a read project's vyvid.toml: no command extractor, and recipes only by name once reviewed, never with glue.
    It keeps the reader's domains the read names, with the settings the read project gives them, since their extractors are the reader's."""
    kept = {k: v for k, v in table.items() if k in KEPT}
    named = [d for d in read.domains if d in reader.domains]
    kept["domains"] = named
    kept["uses"] = {d: v for d, v in table.get("uses", {}).items() if d in named} if isinstance(table.get("uses"), dict) else {}
    kept["extractors"] = [e for e in table.get("extractors", []) if isinstance(e, dict) and not any(k in e for k in COMMAND_KEYS)]
    kept["recipes"] = [r for r in table.get("recipes", []) if reviewed and isinstance(r, dict) and r.get("name") in read.recipes
                       and not any(isinstance(s, dict) and s.get("step") == "glue" for s in r.get("steps", []))]
    return kept


def read_scope(config: Config, reader: Scope, read: Read) -> tuple[Scope | None, list[str]]:
    """The scope that is ``reader``'s read of ``read``, answered from the snapshot, with the notes on how it was made."""
    root, notes = snapshot(config, read)
    if root is None:
        return None, notes
    file = root / "vyvid.toml"
    if not file.is_file():
        return None, notes + [f"reads {read.name}: commit {read.commit[:12]} has no vyvid.toml to say where its knowledge is"]
    table, problems = read_project_file(file)
    if problems:
        return None, notes + [f"reads {read.name}: {p}" for p in problems]
    if table.get("name") != read.name:
        return None, notes + [f"reads {read.name}: its vyvid.toml at {read.commit[:12]} names the project '{table.get('name')}'"]
    standing = read.standing(reader)
    scope, problems = file_project(config, file, _cut(table, read, standing == "reviewed", reader), root, None)
    if scope is None:
        return None, notes + [f"reads {read.name}: {p}" for p in problems]
    return replace(scope, remotes=[], read_of=reader.name, read_commit=read.commit, read_standing=standing), notes


def realise(config: Config, reader: Scope) -> Config:
    """``config`` with each of ``reader``'s reads replaced by its scope from the snapshot, and ``reader.read_notes`` saying what failed."""
    made: dict[str, Scope] = {}
    reader.read_notes = []
    for name, read in list(reader.reads.items()):
        scope, notes = read_scope(config, reader, read)
        reader.read_notes += notes
        if scope is None:
            del reader.reads[name]
        else:
            made[name] = scope
    return replace(config, projects={**config.projects, **made}) if made else config


# ---- vyd reads ------------------------------------------------------------------------------------


def default_branch(source: Path) -> str | None:
    """The branch a pin must be reachable from: the remote's default, else main or master."""
    head = _git(source, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    candidates = [head.stdout.strip()] if head.returncode == 0 and head.stdout.strip() else []
    for name in (*candidates, "main", "master"):
        if _git(source, "rev-parse", "--verify", "--quiet", name).returncode == 0:
            return name
    return None


def resolve_pin(source: Path, ref: str) -> tuple[str | None, str]:
    """The full commit ``ref`` names in ``source``, else why not. It must be reachable from the source's default branch,
    since a tag or a branch moves and a commit on a side branch may never be merged."""
    found = _git(source, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if found.returncode != 0 or not found.stdout.strip():
        return None, f"{ref} names no commit in {source}"
    commit = found.stdout.strip()
    trunk = default_branch(source)
    if trunk is None:
        return None, f"{source} has no main or master branch to hold {commit[:12]} against"
    if _git(source, "merge-base", "--is-ancestor", commit, trunk).returncode != 0:
        return None, f"{commit[:12]} is not reachable from {trunk}, so it may never be merged. Pin a commit of {trunk}"
    return commit, ""


def status(config: Config, project: Scope) -> int:
    """For each read of ``project``: its pin against the source's default branch, its standing, what it is allowed to bring and whether its
    snapshot is here. 1 when a read could not be made."""
    failed = bool(project.read_notes)
    from . import table

    if table.tabular() and (project.reads or project.unread or project.read_notes):
        rows = []
        for name, read in project.reads.items():
            source = source_of(config, name)
            trunk = default_branch(source) if source is not None else None
            against = ""
            if trunk is not None:
                count = _git(source, "rev-list", "--count", f"{read.commit}..{trunk}").stdout.strip()
                against = f"{count} behind {trunk}" if count not in ("", "0") else f"at the tip of {trunk}"
            taken = config.projects.get(name)
            rows.append({"read": name, "pinned": read.commit[:12], "against source": against,
                         "standing": "reviewed at this pin" if read.standing(project) == "reviewed" else "knowledge alone",
                         "skills": ", ".join(read.skills) or "none", "recipes": ", ".join(read.recipes) or "none", "domains": ", ".join(read.domains) or "none",
                         "snapshot": "present" if taken is not None and taken.read_of == project.name else "absent"})
        if rows:
            table.show(rows, ("read", "pinned", "against source", "standing", "skills", "recipes", "domains", "snapshot"))
        notes = [{"note": note} for note in project.read_notes] + [{"note": f"{name} is not configured here, so it is left out"} for name in project.unread]
        if notes:
            table.show(notes, ("note",))
        return 1 if failed else 0
    for name, read in project.reads.items():
        source = source_of(config, name)
        trunk = default_branch(source) if source is not None else None
        behind = ""
        if trunk is not None:
            count = _git(source, "rev-list", "--count", f"{read.commit}..{trunk}").stdout.strip()
            behind = f", {count} commit{'' if count == '1' else 's'} behind {trunk}" if count not in ("", "0") else f", at the tip of {trunk}"
        taken = config.projects.get(name)
        present = taken is not None and taken.read_of == project.name
        print(f"{name}  pinned at {read.commit[:12]}{behind}")
        print(f"   {'reviewed at this pin' if read.standing(project) == 'reviewed' else 'knowledge alone'}"
              f"; skills: {', '.join(read.skills) or 'none'}; recipes: {', '.join(read.recipes) or 'none'}; domains run over it: {', '.join(read.domains) or 'none'}")
        print(f"   snapshot: {'present' if present else 'absent'}")
    for note in project.read_notes:
        print(f"   {note}")
    for name in project.unread:
        print(f"{name}  is not configured here, so it is left out")
    if not project.reads and not project.unread and not project.read_notes:
        print(f"project {project.name} reads nothing")
    return 1 if failed else 0


def review_text(config: Config, project: Scope, name: str) -> list[str]:
    """What a person approves by reviewing the read ``name``: the skills and recipes it is allowed to bring, as they stand in the snapshot,
    and the command that shows what changed since the last review."""
    read = project.reads[name]
    root, _ = snapshot(config, read)
    lines = [f"Reviewing the read of {name} at {read.commit}, for project {project.name}."]
    table, _ = read_project_file(root / "vyvid.toml") if root is not None else ({}, [])
    have = _skills_scope(root, table)
    for skill in read.skills:
        path = have.get(skill)
        lines.append(f"skill {skill}: " + (str(path) if path else "not in the snapshot"))
    by_name = {r.get("name"): r for r in table.get("recipes", []) if isinstance(r, dict)}
    for recipe in read.recipes:
        item = by_name.get(recipe)
        steps = ", ".join(s.get("step", "?") for s in item.get("steps", []) if isinstance(s, dict)) if item else "not in the snapshot"
        lines.append(f"recipe {recipe}: {steps}" + ("   (runs a command, so it is not carried)" if item and "glue" in steps else ""))
    before = project.reviewed_reads.get(name)
    source = source_of(config, name)
    if before and source is not None:
        lines.append(f"Read what changed since your last review: git -C {source} diff {before}..{read.commit} -- .vyvid vyvid.toml")
    else:
        lines.append(f"Read it at the snapshot: {root}")
    return lines


def _skills_scope(root: Path | None, table: dict) -> dict[str, Path]:
    """The skills a snapshot ships, by name, from the folders its vyvid.toml names."""
    out: dict[str, Path] = {}
    if root is None:
        return out
    listed = table.get("skills", [])
    for entry in [listed] if isinstance(listed, str) else listed:
        base = root / entry.removeprefix("code:") if isinstance(entry, str) else None
        if base is not None and base.is_dir():
            out.update({p.parent.name: p for p in sorted(base.glob("*/SKILL.md"))})
    return out
