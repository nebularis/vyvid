# SPDX-License-Identifier: MIT
"""The configuration: the general scope, the domains and their graph, the projects, and each scope's
identifier families.

One TOML file, found at ``$VYVID_CONFIG`` or in the platform's user configuration folder. A path in
it may start with a token: ``kb:`` the knowledge base, ``code:`` a project's code folder, ``docs:``
a project's documents folder, ``self:`` a domain's own folder, or ``~``. A configuration that names
something it does not define, or whose domains form a cycle, is refused with every problem listed,
never loaded in part. A domain whose own ``domain.toml`` is refused is set aside instead, with the domains
that descend from it, and the rest load (``Config.set_aside``).

A domain is a folder, and its ``domain.toml`` may declare what the configuration's entry for it
declares. A key the configuration sets replaces the manifest's, so a user can override a domain
locally. A domain brings extractors by kind, and each project that uses the domain runs them over
its own files (``extractor_runs``).

A manifest comes from whoever wrote the domain, so it is held to its folder. Every path it names must
stay inside the folder after symlinks are resolved, and it may not set ``git``, ``remote``, ``trust`` or
``commit``. The same keys in the user's configuration are the user's own and stay free. A file under a domain's folder that
is a symlink leaving it is never read (``escapes``).

A repository may declare its own project in a ``vyvid.toml`` at its root, under ``[project]``, with
what a ``[[projects]]`` entry holds. It comes from whoever wrote the repository, so it is held to what a
clone may be trusted with (``read_project_file``), and its glue and command extractors run only once a
person has trusted its bytes (``file_trusted``, ``may_run``).
"""

from __future__ import annotations

import glob
import difflib
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

import platformdirs
import regex

from . import extractors
from .credentials import credential_problems, host_of, private_dir, private_file, remote_problem
from .embed import ModelSpec
from .patterns import SECONDS as PATTERN_SECONDS, Pattern
from .symbols import LANGUAGES
from .work import settings as work_settings

NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
# A skill's name as the Agent Skills specification has it: 1 to 64 lower-case letters, digits and hyphens, no hyphen first, last or twice.
SKILL_NAME_RE = re.compile(r"^(?!.*--)[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
FAMILY_RE = re.compile(r"^[A-Za-z#][A-Za-z0-9#]*$")
# How a family's identifiers are defined: a table row of a register, a file named by the identifier,
# a heading that opens with it, or a bold lead or table row of a plan or sketch that raises a question.
RULES = ("table", "file", "heading", "question")
# The keys a domain may declare, in its manifest or in the configuration.
DOMAIN_KEYS = {"description", "visibility", "parents", "families", "delegates", "facets", "register_types", "rules", "skills", "skill_values", "skill_prefix", "skill_form", "always_rules", "user_skills", "vocabulary", "extractors", "remote", "git", "recipes", "trust", "commit"}
# How a domain's skills are installed: composed with the project's values, additions and the index header, or copied as they are,
# every file of each skill's folder, for skills written to the Agent Skills specification by someone else.
SKILL_FORMS = ("composed", "verbatim")
# Whether a scope's entries may be cited in a public project's text. A domain is private until its author says otherwise.
VISIBILITIES = ("public", "private")
# The file a repository names its own project in, and what it may not set or hold.
PROJECT_FILE = "vyvid.toml"
PROJECT_REFUSED = ("code", "git", "remote", "trust", "match", "reviewed_reads")
PROJECT_KEYS = {"name", "visibility", "docs", "contract", "skills", "facets", "register_types", "vocabulary", "families", "delegates",
                "domains", "uses", "moves", "extractors", "recipes", "specialises", "identifiers", "symbols", "code_index", "doc_share", "work",
                "skill_values", "skill_additions", "skill_prefix", "skill_targets", "skip_skills", "hook_clients", "reads", "catalogue"}
# What the user's own [[projects]] entry may hold: all a vyvid.toml may, and what only the user may.
ENTRY_KEYS = PROJECT_KEYS | set(PROJECT_REFUSED) | {"docs_visibility"}
# What the user's configuration holds outside an entry. A key elsewhere, such as a domain's key written above every table, did nothing.
TOP_KEYS = {"framework", "general", "domains", "projects", "embedding"}
FRAMEWORK_KEYS = {"kb", "store", "commit_trailers", "glue", "logs", "fetch_reads", "trusted_repositories", "doc_share", "guard", "table", "colour", "colours"}
# What a manifest may not set, since only the user decides where a domain comes from and how it is kept.
MANIFEST_REFUSED = ("git", "remote", "trust", "commit")
# What a domain gives an agent: its rules, skills and recipes too (own, or reviewed at its commit), or knowledge alone.
TRUSTS = ("own", "reviewed", "knowledge")
COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
# The keys of a manifest whose value is a path or a list of them.
MANIFEST_PATHS = ("rules", "always_rules", "skills", "facets", "register_types", "vocabulary")
# What each key of a managed domain's git policy may be, the first being the default.
GIT_CHOICES = {"pull": ("on-start", "daily", "manual"), "commit": ("manual", "auto"), "push": ("manual", "auto")}
# The edges a recipe's linked step may follow, which the index stores between entries.
LINK_EDGES = ("supports", "refines", "decidedBy", "evidencedBy", "enforcedBy", "dependsOn", "waitsOn",
              "distinguishedFrom", "bearsOn", "answers", "supersededBy")
DIRECTIONS = ("out", "in", "both")
FILTER_KEYS = ("kind", "exclude", "activity", "quality", "tech", "phase", "audience", "scope")
# The steps of a recipe, each with the keys it requires and the keys it may also take.
STEPS = {
    "find": (("words",), (*FILTER_KEYS, "limit")),
    "linked": (("edges",), ("direction",)),
    "include": (("ids",), ()),
    "take": (("n",), ("per_kind",)),
    "glue": (("command",), ("seconds", "env")),
}
EXPECTS = {"words": "a string", "limit": "a whole number above zero", "n": "a whole number above zero",
           "edges": f"a list of {', '.join(LINK_EDGES)}", "ids": "a list of identifiers", "command": "a non-empty list of strings", "code": "a list of strings", "env": "a list of variable names",
           "direction": f"one of {', '.join(DIRECTIONS)}", "per_kind": "true or false", "seconds": "a number of seconds above zero",
           **dict.fromkeys(FILTER_KEYS, "a string or a list of strings")}
DEFAULT_BUDGET = 1000
GLUE_CHOICES = ("run", "stop")
# What only a project's own entry may set on an extractor, which makes it run as a command.
COMMAND_KEYS = ("command", "code", "seconds", "env")
# The variables glue and a command extractor are given, by exact name. A prefix would let in MISE_GITHUB_TOKEN,
# so none is matched, and SSH_AUTH_SOCK and VIRTUAL_ENV are left out on purpose.
GLUE_ENV = frozenset((
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "TEMP", "TMP", "TERM",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"))


def read_toml_text(path: Path) -> str:
    """A TOML file's text. It may open on a byte order mark or be UTF-16, as many Windows editors and shells save it, and TOML
    itself allows neither, so reading it here spares a person a failure over bytes they cannot see. UnicodeError where it is neither."""
    data = path.read_bytes()
    return data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")


class ConfigError(Exception):
    """The configuration cannot be used, with every reason found."""

    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class GitPolicy:
    """When Вивід pulls, commits and pushes a managed domain. The defaults change nothing unasked."""

    pull: str = "on-start"
    commit: str = "manual"
    push: str = "manual"


@dataclass(frozen=True)
class Family:
    """An identifier family of one scope: how its local identifiers are written, and where defined."""

    name: str
    pattern: Pattern
    defined: Path | None = None  # a file, a folder of Markdown files, or a glob
    type: str | None = None  # the register type of the register that defines it
    rule: str = "table"  # one of RULES
    also: tuple[Path, ...] = ()  # more places it is defined, after ``defined``
    root: Path | None = None  # the folder of the domain that declares it, whose links may not leave it
    removable: bool = False  # its entries are meant to disappear, so an unresolved mention is reported and never failed
    defined_only: bool = False  # a bare match of the pattern is a mention only where its source defines the identifier
    exceptions: Path | None = None  # a baseline of identifiers mentioned and defined nowhere, each with its reason

    def paths(self) -> list[Path]:
        """The files that define this family, minus any that escape its domain's folder (``refused``)."""
        return [p for p in self._listed() if not escapes(p, self.root)]

    def refused(self) -> list[Path]:
        """The files that define this family and are links leaving its domain's folder."""
        return [p for p in self._listed() if escapes(p, self.root)]

    def _listed(self) -> list[Path]:
        """The files that define this family, in the order they were named. A glob is expanded and a
        folder stands for its Markdown files, each sorted, so a plan's definition comes before a sketch's."""
        found: list[Path] = []
        for place in [self.defined, *self.also]:
            if place is None:
                continue
            if glob.has_magic(str(place)):
                names = sorted(glob.glob(str(place), recursive=True), key=Path)
            elif place.is_dir():
                names = sorted(map(str, place.glob("*.md")), key=Path)
            else:
                names = [str(place)]
            found += [p for n in names if (p := Path(n)).is_file() and p not in found]
        return found


@dataclass(frozen=True)
class Scan:
    """What ``vyd check identifiers`` reads of a project: the tracked files to leave out, by glob on the
    path or the name, the pattern a generated copy's first 200 characters match, and a baseline file."""

    skip: tuple[str, ...] = ()
    generated: Pattern | None = None
    exceptions: Path | None = None
    # A region between lines starting with these is derived from elsewhere, so what it mentions is not a mention.
    regions: tuple[tuple[str, str], ...] = (("<!-- BEGIN GENERATED", "<!-- END GENERATED"),)


@dataclass(frozen=True)
class SymbolSpec:
    """A language and the tracked files of a project to parse for symbols, as globs under its code folder."""

    language: str
    paths: tuple[Path, ...]


@dataclass(frozen=True)
class CodeIndex:
    """A compiler index a person or a pipeline builds and Вивід never runs: its kind, the database, the text of the
    command that builds it, and the sources it indexes. Only the kind and the database are required."""

    kind: str
    database: Path
    built_by: str = ""
    sources: Path | None = None


@dataclass(frozen=True)
class Recipe:
    """A named chain of steps that narrows an answer to the work, declared by a domain or a project.
    Each step is a table with a ``step`` key, its values checked at load. The budget is in tokens."""

    name: str
    description: str
    steps: tuple[dict, ...]
    budget: int = DEFAULT_BUDGET
    scope: str = ""  # the scope that declares it, in which its identifiers are resolved


@dataclass(frozen=True)
class Move:
    """A family, or some rows of it, that a project's knowledge now has in a domain.

    A whole family is delegated to the domain at load, so a bare identifier written in the project resolves
    there. ``rows`` maps the project's identifiers to the domain's, and covers those alone. The project's
    own definition of a moved whole family may stay configured until its copy is removed. The move wins
    over it, and the build leaves the copy out of the index."""

    family: str
    to: str
    source: Path | None  # the file the knowledge came from, as it stood at ``commit``
    commit: str
    rows: dict[str, str] = field(default_factory=dict)
    copy_removed: bool = False  # the project has removed its copy, so ``vyd move check`` does not compare it


@dataclass(frozen=True)
class CatalogueSpec:
    """Where a project's repository catalogue is, and where its modules have their READMEs (see ``catalogue``)."""

    file: Path
    module_root: str = ""


def _catalogue(raw, bases: dict, where: str, problems: list[str]) -> CatalogueSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"file", "module_root"} or not isinstance(raw.get("file"), str):
        problems.append(f"{where}: catalogue is a table with a file, and optionally a module_root")
        return None
    root = raw.get("module_root", "")
    if not isinstance(root, str) or Path(root).is_absolute() or ".." in Path(root).parts:
        problems.append(f"{where}: catalogue module_root must be a folder inside the project")
        return None
    file = _expand(raw["file"], bases, where, problems)
    return CatalogueSpec(file, root) if file is not None else None


FULL_COMMIT_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
READ_KEYS = {"commit", "skills", "recipes", "domains"}


@dataclass(frozen=True)
class Read:
    """Another project a project reads for its knowledge, at a full commit. ``skills`` and ``recipes`` name what of the
    read project's own the reader takes, which comes only once a person has reviewed the read at this commit."""

    name: str
    commit: str
    skills: tuple[str, ...] = ()
    recipes: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()  # domains of the reader whose extractors run over the read (RD-P6)

    def standing(self, reader: "Scope") -> str:
        """``reviewed`` when the user recorded a review of this commit for ``reader``, else ``knowledge``."""
        seen = reader.reviewed_reads.get(self.name, "")
        return "reviewed" if len(seen) >= 7 and self.commit.lower().startswith(seen.lower()) else "knowledge"


@dataclass
class Scope:
    """A layer of rules: the general scope, a domain or a project."""

    name: str
    kind: str  # general, domain or project
    visibility: str = "public"  # one of VISIBILITIES
    rules: list[Path] = field(default_factory=list)
    skills: list[Path] = field(default_factory=list)
    skill_values: dict[str, str] = field(default_factory=dict)  # what ``{{name}}`` in a skill becomes
    always_rules: list[Path] = field(default_factory=list)  # domains only: rule files a client loads in every session
    user_skills: bool = False  # domains only: its skills go to the user's folder, which a private domain's always do
    skill_additions: Path | None = None  # projects only: the folder of <domain>/<skill>.md it adds to a domain's skills
    skill_prefix: str | None = None  # projects only: what its composed skills' names start with
    skill_form: str = "composed"  # domains only, one of SKILL_FORMS
    skip_skills: tuple[str, ...] = ()  # projects only: installed skill names its install leaves out
    skill_targets: tuple[str, ...] = (".claude/skills",)  # projects only: where in the checkout composed skills are written
    hook_clients: tuple[str, ...] = ("claude-code",)  # projects only: the clients install registers the reminder hook for
    facets: list[Path] = field(default_factory=list)
    register_types: list[Path] = field(default_factory=list)
    families: dict[str, Family] = field(default_factory=dict)
    delegates: dict[str, str] = field(default_factory=dict)
    parents: list[str] = field(default_factory=list)  # domains only
    description: str = ""  # domains only: when to use the domain, for the skill generated from it
    recipes: list[Recipe] = field(default_factory=list)
    remote: str | None = None  # domains only: the repository a managed domain is a clone of
    git: GitPolicy = field(default_factory=GitPolicy)  # domains only
    path: Path | None = None
    trust: str = "own"  # domains only, one of TRUSTS
    commit: str | None = None  # domains only: the commit a reviewed domain was reviewed at, a prefix
    vocabulary: list[Path] = field(default_factory=list)  # Turtle, loaded into the T-Box graph
    # Each a kind and its settings, ``paths`` unexpanded. A domain's are the kinds it brings and their
    # defaults, a project's the extractors it declares itself.
    extractors: list[dict] = field(default_factory=list)
    # projects only
    uses: dict[str, dict[str, dict]] = field(default_factory=dict)  # domain -> kind -> the project's settings
    moves: list[Move] = field(default_factory=list)
    code: Path | None = None
    docs: Path | None = None
    remotes: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    specialises: dict[str, Path] = field(default_factory=dict)
    checkout: Path | None = None  # set by ``resolve.rebase``: the linked checkout this project is answered from
    identifiers: Scan = field(default_factory=Scan)  # projects only
    symbols: list[SymbolSpec] = field(default_factory=list)  # projects only: what to parse for symbols
    doc_share: float | None = None  # projects only: its own share of places for documentation
    work: work_settings.Work | None = None  # projects only: where its status records are and the words of its work board
    code_index: list[CodeIndex] = field(default_factory=list)  # projects only: the compiler indexes it registers
    private_docs: bool = False  # projects only: the documents folder lies outside the code folder and is not declared public
    docs_git: GitPolicy = field(default_factory=GitPolicy)  # projects only: commit and push of the private documents (``git.docs``)
    file: Path | None = None  # projects only: the vyvid.toml this project was declared in, if any
    file_keys: frozenset[str] = frozenset()  # the keys that file gave, and the user's entry did not override
    dropped: list[str] = field(default_factory=list)  # projects only: domains its vyvid.toml names that this user has not configured
    reads: dict[str, Read] = field(default_factory=dict)  # projects only: the projects it reads, by name
    catalogue: CatalogueSpec | None = None  # projects only: its repository catalogue
    unread: list[str] = field(default_factory=list)  # projects only: reads it names that this user has not configured
    read_notes: list[str] = field(default_factory=list)  # projects only: why a read could not be made, for this run
    reviewed_reads: dict[str, str] = field(default_factory=dict)  # projects only, the user's entry alone: read -> the commit a person reviewed
    read_of: str | None = None  # a read scope: the project that reads it
    read_commit: str | None = None  # a read scope: the commit it is a snapshot of
    read_standing: str = "knowledge"  # a read scope: its reader's standing for it

    @property
    def standing(self) -> str:
        """What the scope gives now. A reviewed domain whose HEAD is not its commit gives knowledge alone, and so
        does a project declared by a vyvid.toml whose bytes nobody has trusted."""
        if self.read_of is not None:
            return self.read_standing
        if self.kind == "project":
            return "own" if self.file is None or file_trusted(self.file) else "knowledge"
        if self.kind != "domain" or self.trust == "own":
            return "own"
        if self.trust == "reviewed" and self.commit and self.path is not None:
            head = subprocess.run(["git", "-C", str(self.path), "rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
            if head.lower().startswith(self.commit.lower()):
                return "reviewed"
        return "knowledge"

    @property
    def stamp(self) -> str:
        """What the store records of the scope it was built for: its name, and for a read the commit too, so a new pin is a rebuild."""
        return f"{self.name}@{self.read_commit}" if self.read_commit else self.name

    @property
    def trusted(self) -> bool:
        """Whether the domain's rules, skills and recipes count, and its results need no label as data."""
        return self.standing != "knowledge"

    def readable(self, files: list[Path]) -> list[Path]:
        """The files that may be read, which leaves out any that escape this domain's folder."""
        return [p for p in files if not escapes(p, self.path if self.kind == "domain" else None)]

    def refused(self) -> list[Path]:
        """Every file this domain reads that is a link leaving its folder, once each."""
        if self.kind != "domain":
            return []
        named = [*self.rules, *self.skills, *self.facets, *self.register_types, *self.vocabulary]
        return [*(p for p in named if escapes(p, self.path)), *(p for f in self.families.values() for p in f.refused())]


GUARD_KEYS = {"domains", "watch_owners", "terms", "public_terms"}
OWNER_RE = re.compile(r"^[a-z0-9.-]+/[a-z0-9._-]+$")


@dataclass(frozen=True)
class GuardSettings:
    """The user's guard against private terms reaching a public repository (see ``guard``). Nothing is guarded
    unless a domain or an owner is named."""

    domains: tuple[str, ...] = ()  # domains whose ``guard`` folder holds the lists
    watch_owners: tuple[str, ...] = ()  # ``host/owner``: a repository under one that is in neither list fails closed
    terms: tuple[Path, ...] = ()  # extra files of terms applied to every guarded repository
    public_terms: tuple[Path, ...] = ()  # extra files of terms applied to public repositories alone

    @property
    def on(self) -> bool:
        return bool(self.domains or self.watch_owners or self.terms or self.public_terms)


def _table_style(value, problems: list[str]) -> str | None:
    if value is not None and value not in ("plain", "pretty", "md", "auto"):
        problems.append("[framework]: table must be plain, pretty, md or auto")
        return None
    return value


def _colour_choice(value, problems: list[str]) -> str | None:
    if value is not None and value not in ("auto", "always", "never"):
        problems.append("[framework]: colour must be auto, always or never")
        return None
    return value


def _colours(raw, problems: list[str]) -> dict[str, str]:
    """The user's colour specs by role, each checked against the grammar of ``table.parse_spec``."""
    from . import table

    if raw is None:
        return {}
    if not isinstance(raw, dict) or not all(isinstance(v, str) for v in raw.values()):
        problems.append("[framework]: colours must be a table of a role and a colour spec")
        return {}
    try:
        table.palette(raw)
    except ValueError as error:
        problems.append(f"[framework.colours]: {error}")
        return {}
    return dict(raw)


def _guard(raw, domains: dict, set_aside: dict, problems: list[str]) -> GuardSettings:
    where = "[framework.guard]"
    if raw is None:
        return GuardSettings()
    if not isinstance(raw, dict):
        problems.append(f"{where}: must be a table")
        return GuardSettings()
    if unknown := sorted(set(raw) - GUARD_KEYS):
        problems.append(f"{where}: unknown keys {', '.join(unknown)}")
    lists = {}
    for key in ("domains", "watch_owners", "terms", "public_terms"):
        value = raw.get(key, [])
        if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            problems.append(f"{where}: {key} must be a list of strings")
            value = []
        lists[key] = value
    problems += [f"{where}: domain '{d}' is not configured" for d in lists["domains"] if d not in domains and d not in set_aside]
    owners = [o.strip().lower() for o in lists["watch_owners"]]
    problems += [f"{where}: watch_owners entry '{o}' must be written host/owner, such as github.com/example" for o in owners if not OWNER_RE.match(o)]
    return GuardSettings(tuple(d for d in lists["domains"] if d in domains), tuple(owners),
                         tuple(Path(p).expanduser() for p in lists["terms"]), tuple(Path(p).expanduser() for p in lists["public_terms"]))


@dataclass
class Config:
    source: Path | None
    kb: Path | None
    general: Scope
    domains: dict[str, Scope]
    projects: dict[str, Scope]
    embedding: ModelSpec = field(default_factory=ModelSpec)
    store: Path | None = None  # where the index is built, else the platform's data folder
    commit_trailers: tuple[str, ...] = ()  # appended to every message ``vyd kb record`` commits
    glue: str = "run"  # ``stop`` means vyd never runs glue itself, one of GLUE_CHOICES
    logs: bool = True  # false means no question is written to the ask and miss logs
    set_aside: dict[str, list[str]] = field(default_factory=dict)  # domain -> why its manifest or a parent's was refused
    entries: dict[str, dict] = field(default_factory=dict)  # the user's [[projects]] entries as written, by name, those with no code joining a vyvid.toml by origin
    domain_entries: dict[str, dict] = field(default_factory=dict)  # the user's [[domains]] entries as written, by name, without name and path
    files_aside: dict[str, list[str]] = field(default_factory=dict)  # vyvid.toml path -> why the project it declares is set aside
    trusted_repositories: tuple[str, ...] = ()  # normalised origins whose committed vyvid.toml is trusted, in the user's own configuration only
    doc_share: float = 0.4  # the share of find --kind symbol's places documentation may take
    table: str | None = None  # how a table prints when no flag or environment variable says: plain, pretty, md or auto
    colour: str | None = None  # whether a pretty table is painted when nothing else says: auto, always or never
    colours: dict[str, str] = field(default_factory=dict)  # a colour spec for a role of a pretty table, in place of the default
    guard: GuardSettings = field(default_factory=GuardSettings)
    fetch_reads: bool = False  # true means a read fetches a pinned commit its clone lacks from the clone's origin, by itself

    def scope(self, name: str) -> Scope | None:
        if name == self.general.name:
            return self.general
        return self.domains.get(name) or self.projects.get(name)

    def domain_order(self, project: Scope) -> list[str]:
        """The domains a project uses and their ancestors, parents first.

        Of two domains with no order between them, the one named first in the project comes first, so
        the order is the same on every run. The graph must be acyclic, as ``load`` ensures."""
        ordered: list[str] = []

        def visit(name: str) -> None:
            if name in ordered:
                return
            for parent in self.domains[name].parents:
                visit(parent)
            ordered.append(name)

        for name in project.domains:
            visit(name)
        return ordered


@dataclass(frozen=True)
class Run:
    """One extractor run for a project: the kind, its settings with ``paths`` expanded to a list, the
    domain that brings it (None for the project's own), and where each setting came from."""

    kind: str
    settings: dict
    domain: str | None
    sources: dict[str, str]


STOP_SECONDS = 2


PLAIN = re.compile(r"[\w@%+=:,./\\-]+")


def command_line(args: list[str]) -> str:
    """A command as a person pastes it into the shell of this platform: PowerShell on Windows, whose single quotes are
    literal and doubled to hold one, and a POSIX shell elsewhere."""
    if os.name != "nt":
        return shlex.join(args)
    return " ".join(a if PLAIN.fullmatch(a) else "'" + a.replace("'", "''") + "'" for a in args)


def _signal_group(process: subprocess.Popen, sig) -> None:
    if sig is not None and hasattr(os, "killpg"):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def _stop_tree(process: subprocess.Popen) -> None:
    """End a process and every process it started, on Windows, which has no process group to signal. ``taskkill`` is named
    from the system folder, so no program of that name on ``PATH`` runs instead."""
    taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
    subprocess.run([str(taskkill), "/T", "/F", "/PID", str(process.pid)], capture_output=True)


def run_limited(command: list[str], request: str, folder: Path, env: dict[str, str], seconds: float) -> subprocess.CompletedProcess:
    """Run a command in a session of its own, so a time limit also stops what it started, such as the
    program a wrapper like ``mise run`` runs: SIGTERM to the group, a moment to finish, then SIGKILL.
    As the session's leader, ``mise run`` keeps its task in the group. On Windows the tree of processes is
    ended at once. Raises ``subprocess.TimeoutExpired`` at the limit."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                               cwd=folder, env=env, start_new_session=True)
    try:
        out, err = process.communicate(request, timeout=seconds)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            _stop_tree(process)
        _signal_group(process, signal.SIGTERM if hasattr(signal, "SIGKILL") else None)
        try:
            process.wait(timeout=STOP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        _signal_group(process, getattr(signal, "SIGKILL", None))
        process.kill()
        process.wait()
        raise
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def glue_env(step: dict) -> dict[str, str]:
    """The environment glue or a command extractor is given: GLUE_ENV and the variables ``env`` names, those that are set."""
    allowed = GLUE_ENV | set(step.get("env", ()))
    return {k: v for k, v in os.environ.items() if k in allowed}


def config_path() -> Path:
    """Where the configuration is read from: ``$VYVID_CONFIG``, or the platform's folder for it."""
    if env := os.environ.get("VYVID_CONFIG"):
        return Path(env).expanduser()
    return own_config()


def own_config() -> Path:
    """The user's own configuration file, which is trusted whatever it holds."""
    return platformdirs.user_config_path("vyvid") / "config.toml"


def trust_file() -> Path:
    return platformdirs.user_state_path("vyvid") / "trusted.json"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _recorded() -> dict[str, str]:
    try:
        return json.loads(trust_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def trusted(config: Config) -> bool:
    """Whether the configuration may run glue and command extractors: it is the user's own file, or its
    path is recorded with the hash of its bytes now. A changed file is untrusted again."""
    if config.source is None:
        return True
    path = config.source.resolve()
    return path == own_config().resolve() or _recorded().get(str(path)) == _digest(path)


def git_names(raw: bytes) -> list[str]:
    """The NUL-separated names ``git ls-files -z`` gives, decoded as Python decodes a file name, so each opens the file
    it names. Git writes a name's bytes as they are, which are UTF-8 on Windows and macOS and on Linux whatever the file
    system holds. A name the file system's encoding cannot decode is left out, with a note, since text an index or a log
    stores cannot hold it."""
    names = []
    for raw_name in (n for n in raw.split(b"\0") if n):
        try:
            name = os.fsdecode(raw_name)
        except UnicodeDecodeError:  # Windows decodes a name strictly, so there its bytes come back as surrogates here
            name = raw_name.decode("utf-8", "surrogateescape")
        if any("\udc80" <= c <= "\udcff" for c in name):
            print(f"vyd: {name.encode('utf-8', 'backslashreplace').decode()} is a tracked name the file system's encoding cannot decode, so it is not read", file=sys.stderr)
            continue
        names.append(name)
    return names


def git_path(raw: bytes) -> str:
    """One path git printed, such as a top level, decoded as Python decodes a file name."""
    return os.fsdecode(raw.strip())


_LAYOUT: dict[tuple[str, ...], str] = {}
_LAYOUT_ASKS = {("rev-parse", "--show-toplevel"), ("rev-parse", "--git-common-dir")}


def _git_out(folder: Path, *args: str) -> str:
    """Git's answer, or "" where it failed. A folder's top level and common directory that git gave are kept for the
    rest of the run, since one command asks them several times and each asking starts a process. Nothing else is kept,
    since a commit changes what ``HEAD`` names, and a failure is asked again, so a repository made during the run is found."""
    key = (str(folder), *args)
    if key in _LAYOUT:
        return _LAYOUT[key]
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True)
    out = git_path(done.stdout)
    out = out if done.returncode == 0 and "\0" not in out and len(out) < 4096 else ""
    if out and args in _LAYOUT_ASKS:
        _LAYOUT[key] = out
    return out


def file_key(path: Path) -> str:
    """What a project file's trust is recorded under: the git common directory and the path from the
    repository's root, so every worktree of one repository holding the same bytes shares a record, and
    otherwise the resolved path."""
    path = path.resolve()
    common, top = _git_out(path.parent, "rev-parse", "--git-common-dir"), _git_out(path.parent, "rev-parse", "--show-toplevel")
    if common and top:
        try:
            return f"git:{(path.parent / common).resolve()}:{path.relative_to(Path(top).resolve()).as_posix()}"
        except ValueError:
            pass
    return str(path)


def file_recorded(path: Path) -> bool:
    """Whether the vyvid.toml at ``path`` is recorded as trusted with the hash of its bytes now."""
    try:
        return _recorded().get(file_key(path)) == _digest(path)
    except OSError:
        return False


def granted_repositories() -> list[str]:
    """``[framework] trusted_repositories`` as the user's own configuration gives it, and from no other file, so
    ``$VYVID_CONFIG`` never grants it. The platform's folder still follows ``XDG_CONFIG_HOME`` (SEC-36). Unreadable or malformed means none."""
    try:
        listed = tomllib.loads(read_toml_text(own_config())).get("framework", {}).get("trusted_repositories", [])
    except (OSError, ValueError, AttributeError):
        return []
    return listed if isinstance(listed, list) and all(isinstance(r, str) for r in listed) else []


def file_granted(path: Path) -> bool:
    """Whether the vyvid.toml at ``path`` is in a checkout whose ``origin`` the user's own configuration lists and
    holds the bytes committed at HEAD, so an uncommitted edit lapses it. Only ``origin`` counts, never ``upstream``."""
    if not (listed := granted_repositories()):
        return False
    from .resolve import normalise_remote  # resolve imports this module
    try:
        folder = path.resolve().parent
        origin, top = _git_out(folder, "remote", "get-url", "origin"), _git_out(folder, "rev-parse", "--show-toplevel")
        if not origin or not top or normalise_remote(origin) not in listed:
            return False
        rel = path.resolve().relative_to(Path(top).resolve()).as_posix()
        # hash-object applies the line-ending conversion git would, so core.autocrlf does not lapse the grant
        # and, unlike diff, an --assume-unchanged edit is still seen
        committed = _git_out(folder, "rev-parse", f"HEAD:{rel}")
        return bool(committed) and committed == _git_out(folder, "hash-object", f"--path={rel}", "--", str(path.resolve()))
    except (OSError, ValueError):
        return False


def file_trusted(path: Path) -> bool:
    """Whether the vyvid.toml at ``path`` is trusted, by a person's ``vyd trust`` or by the user's own grant."""
    return file_recorded(path) or file_granted(path)


def may_run(config: Config, project: Scope, key: str) -> bool:
    """Whether the glue (``recipes``) or command extractors (``extractors``) of ``project`` may run. A key
    its vyvid.toml gave needs that file trusted, and the user's own entry or configuration needs that trusted."""
    if project.file is not None and key in project.file_keys:
        return file_trusted(project.file)
    return trusted(config)


def not_trusted(config: Config, project: Scope, key: str) -> str:
    """Why ``may_run`` said no, as a clause."""
    if project.file is not None and key in project.file_keys:
        return f"the vyvid.toml at {project.file} is not trusted"
    return "this configuration is not trusted"


def _record(key: str, path: Path) -> None:
    file = trust_file()
    private_dir(file.parent)
    private_file(file)
    file.write_text(json.dumps({**_recorded(), key: _digest(path)}, indent=2) + "\n", encoding="utf-8", newline="\n")


def record_trust(path: Path) -> None:
    """Record the hash of the file at ``path`` as trusted, in a file only the user can read."""
    _record(str(path.resolve()), path)


def record_file_trust(path: Path) -> None:
    """Record the hash of the vyvid.toml at ``path`` as trusted, under its ``file_key``."""
    _record(file_key(path), path)


def declared(projects) -> list[str]:
    """A line for each glue command and command extractor the projects declare."""
    lines = [f"project {p.name}, recipe {r.name}, glue in {p.code}: {shlex.join(s['command'])}"
             for p in projects for r in p.recipes for s in r.steps if s["step"] == "glue"]
    return lines + [f"project {p.name}, extractor {e['kind']}: {shlex.join(e['settings']['command'])}"
                    for p in projects for e in p.extractors if "command" in e["settings"]]


def escapes(path: Path, root: Path | None) -> bool:
    """Whether ``path``, written under ``root``, resolves through a symlink to somewhere outside it. A
    path written elsewhere is the user's own choice, so it never escapes."""
    if root is None:
        return False
    written, base = Path(os.path.abspath(path)), Path(os.path.abspath(root))
    return written.is_relative_to(base) and not written.resolve().is_relative_to(base.resolve())


def refusals(scopes: list[Scope]) -> list[str]:
    """A line for each file of a domain that is a link leaving its folder, and so is not read."""
    return [f"{s.name}: {p} is a link that leaves the domain's folder, so it is not read" for s in scopes for p in s.refused()]


def timeouts(scopes: list[Scope]) -> list[str]:
    """A line for each family whose pattern ran out of time in this run, and so matched nothing after."""
    return [f"{s.name}: family {f.name} has a pattern that ran past {PATTERN_SECONDS} seconds, so the family is disabled for this run"
            for s in scopes for f in s.families.values() if f.pattern.timed_out]


def _inside(value: str, root: Path, tokens: dict[str, Path] | None = None) -> bool:
    """Whether a manifest's path stays in the folder: relative or starting with one of ``tokens`` (``self:``
    by default, each naming the folder its rest is read from), with no other token, no ``~``, and not
    leaving ``root`` through ``..`` or a symlink."""
    rest, base = value.replace("\\", "/"), root
    for token, folder in (tokens or {"self": root}).items():
        if rest.startswith(token + ":"):
            rest, base = rest[len(token) + 1 :], folder
            break
    if rest.startswith(("~", "/")) or re.match(r"[A-Za-z][\w-]*:", rest):
        return False
    try:
        return Path(os.path.realpath(base / rest)).is_relative_to(Path(os.path.realpath(root)))
    except UnicodeEncodeError:
        # The machine cannot name the path, so it is no file here and no symlink can lead out of it. Its text still must
        # not climb out through "..", and that it cannot be named is reported where it is read (_nameable).
        return Path(os.path.normpath(base / rest)).is_relative_to(Path(os.path.normpath(root)))


def leaving(manifest: dict, root: Path, tokens: dict[str, Path] | None = None, paths: tuple[str, ...] = MANIFEST_PATHS,
            project: bool = False) -> list[tuple[str, str]]:
    """The key and value of each path in a manifest that leaves ``root``. For a project's file, ``paths`` are its
    own keys and ``project`` adds the paths in its identifiers, specialises and moves."""
    found: list[tuple[str, str]] = []

    def check(key: str, values) -> None:
        for v in [values] if isinstance(values, str) else values if isinstance(values, list) else []:
            if isinstance(v, str) and not _inside(v, root, tokens):
                found.append((key, v))

    for key in paths:
        check(key, manifest.get(key))
    families = manifest.get("families")
    for name, spec in (families.items() if isinstance(families, dict) else []):
        for key in ("defined", "also", "exceptions"):
            check(f"families.{name}.{key}", spec.get(key) if isinstance(spec, dict) else None)
    for item in manifest.get("extractors") if isinstance(manifest.get("extractors"), list) else []:
        for key in ("paths", "code"):
            check(f"extractors.{key}", item.get(key) if isinstance(item, dict) else None)
    if project:
        identifiers = manifest.get("identifiers")
        check("identifiers.exceptions", identifiers.get("exceptions") if isinstance(identifiers, dict) else None)
        specialises = manifest.get("specialises")
        for domain, value in (specialises.items() if isinstance(specialises, dict) else []):
            check(f"specialises.{domain}", value)
        for item in manifest.get("moves") if isinstance(manifest.get("moves"), list) else []:
            check("moves.source", item.get("source") if isinstance(item, dict) else None)
        for item in manifest.get("symbols") if isinstance(manifest.get("symbols"), list) else []:
            check("symbols.paths", item.get("paths") if isinstance(item, dict) else None)
        work = manifest.get("work")
        for key in work_settings.PATH_KEYS + work_settings.LIST_PATH_KEYS:
            check(f"work.{key}", work.get(key) if isinstance(work, dict) else None)
        for item in manifest.get("code_index") if isinstance(manifest.get("code_index"), list) else []:
            for key in ("database", "sources"):
                check(f"code_index.{key}", item.get(key) if isinstance(item, dict) else None)
    return found


def _nameable(path: Path, value: str, where: str, problems: list[str]) -> Path | None:
    """``path`` where this machine can name it as a file. On Linux a file name is held in the locale's encoding, so a
    folder named in Ukrainian cannot exist under a GBK locale, and asking the system for it would raise."""
    try:
        os.fsencode(path)
    except UnicodeEncodeError:
        problems.append(f"{where}: '{value}' cannot be a file name on this machine, whose file names are "
                        f"{sys.getfilesystemencoding()}, so it is not read")
        return None
    return path


def _expand(value: str, bases: dict[str, Path | None], where: str, problems: list[str]) -> Path | None:
    """A path by its token, and a bare relative one under the scope's own folder, never the folder a
    command happens to run in, where a domain's manifest could name a file outside it."""
    for token, base in bases.items():
        if value.startswith(token + ":"):
            if base is None and token == "self":  # a domain whose own folder could not be named, which was reported once already
                return None
            if base is None:
                hint = ". Set kb in the [framework] table of your configuration, or run vyd setup" if token == "kb" else ""
                problems.append(f"{where}: '{value}' needs '{token}', which is not set{hint}")
                return None
            return _nameable((base / value[len(token) + 1 :]).expanduser(), value, where, problems)
    own = next((bases[t] for t in ("self", "code", "kb") if bases.get(t) is not None), None)
    path = Path(value).expanduser()
    return _nameable(own / path if own is not None else path, value, where, problems)


def _families(raw: dict, where: str, problems: list[str], bases: dict[str, Path | None] | None = None) -> dict[str, Family]:
    out = {}
    for name, spec in (raw or {}).items():
        spec = spec if isinstance(spec, dict) else {}
        if not FAMILY_RE.match(name):
            problems.append(f"{where}: family '{name}' is not a family name")
            continue
        pattern = spec.get("pattern", rf"{re.escape(name)}-\d+[a-z]?")
        rule = spec.get("rule", "table")
        if rule not in RULES:
            problems.append(f"{where}: family '{name}' has the rule '{rule}', not one of {', '.join(RULES)}")
            continue
        flags = {k: spec.get(k, False) for k in ("removable", "defined_only")}
        if not all(isinstance(v, bool) for v in flags.values()):
            problems.append(f"{where}: family '{name}' needs removable and defined_only to be true or false")
            continue
        try:
            places = _paths(spec.get("defined"), bases or {}, where, problems)
            baseline = _paths(spec.get("exceptions"), bases or {}, where, problems)
            out[name] = Family(name, Pattern(pattern), places[0] if places else None, spec.get("type"), rule, tuple(places[1:]),
                               (bases or {}).get("self"), flags["removable"], flags["defined_only"], baseline[0] if baseline else None)
        except (regex.error, TypeError) as error:
            problems.append(f"{where}: family '{name}' has a pattern that does not compile: {error}")
    return out


def _scan(raw, bases: dict[str, Path | None], where: str, problems: list[str]) -> Scan:
    """The ``identifiers`` table of a project: ``skip``, ``generated`` and ``exceptions``."""
    raw = raw if isinstance(raw, dict) else {}
    if unknown := sorted(set(raw) - {"skip", "generated", "exceptions", "regions"}):
        problems.append(f"{where}: identifiers has unknown keys {', '.join(unknown)}")
    skip, generated = raw.get("skip", []), raw.get("generated")
    if not isinstance(skip, list) or not all(isinstance(g, str) for g in skip):
        problems.append(f"{where}: identifiers.skip must be a list of globs")
        skip = []
    try:
        pattern = Pattern(generated) if isinstance(generated, str) else None
    except regex.error as error:
        problems.append(f"{where}: identifiers.generated does not compile: {error}")
        pattern = None
    baseline = _paths(raw.get("exceptions"), bases, where, problems)
    regions = raw.get("regions", [{"begin": b, "end": e} for b, e in Scan.regions])
    if not isinstance(regions, list) or not all(isinstance(r, dict) and set(r) == {"begin", "end"} and all(isinstance(v, str) and v for v in r.values()) for r in regions):
        problems.append(f"{where}: identifiers.regions must be a list of tables, each with a begin and an end")
        regions = []
    return Scan(tuple(skip), pattern, baseline[0] if baseline else None, tuple((r["begin"], r["end"]) for r in regions))


def _moves(raw, bases: dict[str, Path | None], where: str, problems: list[str]) -> list[Move]:
    """The ``[[projects.moves]]`` of a project. Each problem is reported and the entry dropped."""
    out: list[Move] = []
    for spec in raw or []:
        spec = spec if isinstance(spec, dict) else {}
        family, to, commit, rows = spec.get("family"), spec.get("to"), spec.get("commit"), spec.get("rows", {})
        here = f"{where}: move of '{family}'"
        issues = []
        if not isinstance(family, str) or not FAMILY_RE.match(family):
            issues.append(f"{where}: a move needs a family name")
        if not isinstance(to, str) or not NAME_RE.match(to):
            issues.append(f"{here} needs the domain it went to, as 'to'")
        if not isinstance(commit, str) or not COMMIT_RE.match(commit):
            issues.append(f"{here} needs a 'commit' in hexadecimal, at least 7 characters")
        if not isinstance(spec.get("source"), str):
            issues.append(f"{here} needs a 'source' path")
        if not isinstance(rows, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in rows.items()) or ("rows" in spec and not rows):
            issues.append(f"{here} has 'rows' that is not a table of local identifiers to identifiers in '{to}'")
        if not isinstance(spec.get("copy_removed", False), bool):
            issues.append(f"{here} needs copy_removed to be true or false")
        if issues:
            problems += issues
            continue
        if any(m.family == family and (not m.rows or not rows) for m in out):
            problems.append(f"{here} is declared twice, and a whole family cannot also be moved row by row")
            continue
        source = _expand(spec["source"], bases, where, problems)
        out.append(Move(family, to, source, commit.lower(), dict(rows), spec.get("copy_removed", False)))
    return out


def _move_problems(config: Config, project: Scope) -> list[str]:
    """A move to a domain outside the project's stack, or a row whose target no family of the domain matches."""
    out = []
    stack = config.domain_order(project)
    for move in project.moves:
        where = f"project '{project.name}': move of '{move.family}'"
        if move.to not in stack:
            out.append(f"{where} goes to '{move.to}', which is not in its stack of domains")
            continue
        families = config.domains[move.to].families
        if not move.rows and move.family not in families:
            out.append(f"{where} goes to '{move.to}', which declares no such family")
        out += [f"{where} sends {key} to {target}, which no family of '{move.to}' matches"
                for key, target in move.rows.items() if not any(f.pattern.fullmatch(target) for f in families.values())]
    return out


def _visibility(raw: dict, default: str, where: str, problems: list[str]) -> str:
    value = raw.get("visibility", default)
    if value not in VISIBILITIES:
        problems.append(f"{where}: visibility is '{value}', not one of {', '.join(VISIBILITIES)}")
        return default
    return value


def _paths(values, bases, where, problems) -> list[Path]:
    values = [values] if isinstance(values, str) else (values or [])
    return [p for v in values if (p := _expand(v, bases, where, problems)) is not None]


def _skill_values(value, where: str, problems: list[str]) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        problems.append(f"{where}: skill_values must map names to text")
        return {}
    return dict(value)


def _skill_prefix(value, where: str, problems: list[str]) -> str | None:
    if value is not None and not (isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]*", value)):
        problems.append(f"{where}: skill_prefix must be lower-case letters, digits and dashes")
        return None
    return value


def _skill_prefix_or_empty(value, where: str, problems: list[str]) -> str | None:
    """A domain's prefix, where empty means each skill keeps its folder's name."""
    return "" if value == "" else _skill_prefix(value, where, problems)


def _inside_checkout(value, key: str, where: str, problems: list[str]) -> tuple[str, ...]:
    """Folders named relative to a checkout, none of which may climb out of it by name."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        problems.append(f"{where}: {key} must be a list of folders")
        return ()
    bad = [v for v in value if Path(v).is_absolute() or Path(v).drive or v.replace("\\", "/").startswith("/") or ".." in Path(v).parts
           or v.startswith("~")]
    if bad:
        problems.append(f"{where}: {key} names {', '.join(bad)}, which leaves the checkout")
    return tuple(v for v in value if v not in bad)


def _skill_form(value, where: str, problems: list[str]) -> str:
    if value is None:
        return "composed"
    if value not in SKILL_FORMS:
        problems.append(f"{where}: skill_form must be one of {', '.join(SKILL_FORMS)}")
        return "composed"
    return value


def _skip_skills(value, where: str, problems: list[str]) -> tuple[str, ...]:
    """The installed names of skills a project leaves out, each a skill's name."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and SKILL_NAME_RE.match(v) for v in value):
        problems.append(f"{where}: skip_skills must be a list of skill names, as vyd install --project writes them")
        return ()
    return tuple(dict.fromkeys(value))


def _hook_clients(value, where: str, problems: list[str]) -> tuple[str, ...]:
    known = ("claude-code", "copilot", "codex")
    if value is None:
        return ("claude-code",)
    if not isinstance(value, list) or any(v not in known for v in value):
        problems.append(f"{where}: hook_clients must be a list of {', '.join(known)}")
        return ()
    return tuple(value)


def _share(value, default, where: str, problems: list[str]):
    """A share of places, from 0 to 1. Anything else is a problem and leaves the default."""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        problems.append(f"{where}: doc_share is {value!r}, not a number from 0 to 1")
        return default
    return float(value)


def _symbols(raw, bases, where: str, problems: list[str]) -> list[SymbolSpec]:
    """The ``[[project.symbols]]`` tables: a ``language`` this version parses and the ``paths`` to parse."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        problems.append(f"{where}: symbols must be an array of tables")
        return []
    out = []
    for item in raw:
        language, paths = item.get("language"), item.get("paths")
        if unknown := sorted(set(item) - {"language", "paths"}):
            problems.append(f"{where}: symbols has unknown keys {', '.join(unknown)}")
        elif language not in LANGUAGES:
            problems.append(f"{where}: symbols needs a language of {', '.join(LANGUAGES)}, not '{language}'")
        elif not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
            problems.append(f"{where}: symbols of {language} needs paths, a list of globs")
        else:
            out.append(SymbolSpec(language, tuple(_paths(paths, bases, where, problems))))
    return out


def _code_index(raw, bases, where: str, problems: list[str]) -> list[CodeIndex]:
    """The ``[[project.code_index]]`` tables. The kind may be one this version knows nothing of, which ``handoff`` says."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        problems.append(f"{where}: code_index must be an array of tables")
        return []
    out = []
    for item in raw:
        kind, database, built_by, sources = item.get("kind"), item.get("database"), item.get("built_by", ""), item.get("sources")
        if unknown := sorted(set(item) - {"kind", "database", "built_by", "sources"}):
            problems.append(f"{where}: code_index has unknown keys {', '.join(unknown)}")
        elif not isinstance(kind, str) or not NAME_RE.match(kind) or not isinstance(database, str) or not isinstance(built_by, str) \
                or not (sources is None or isinstance(sources, str)):
            problems.append(f"{where}: code_index needs a lower-case kind and a database path, and takes built_by and sources as strings")
        else:
            there, read = _paths(database, bases, where, problems), _paths(sources, bases, where, problems)
            if there:
                out.append(CodeIndex(kind, there[0], " ".join(built_by.split()), read[0] if read else None))
    return out


def _extractors(raw, where, problems, own=False) -> list[dict]:
    """Each extractor as ``{"kind": ..., "settings": {...}}``. Its kind is installed, unless a project's
    own entry gives a ``command``, which only such an entry may, with the keys of COMMAND_KEYS."""
    out = []
    for item in raw or []:
        kind, given = item.get("kind"), [k for k in COMMAND_KEYS if k in item]
        if given and not own:
            problems.append(f"{where}: an extractor sets {', '.join(given)}, which only a project's own entry in the user's configuration may")
        elif given and "command" not in item:
            problems.append(f"{where}: extractor '{kind}' sets {', '.join(given)} without a command")
        elif "command" in item:
            before = len(problems)
            if not isinstance(kind, str) or not NAME_RE.match(kind):
                problems.append(f"{where}: a command extractor needs a lower-case kind")
            settings = {k: v for k, v in item.items() if k != "kind"}
            problems += credential_problems(settings, f"{where}, extractor '{kind}'")
            for key in given:
                try:
                    settings[key] = _step_value(key, [item[key]] if key == "code" and isinstance(item[key], str) else item[key])
                except ValueError as error:
                    problems.append(f"{where}, extractor '{kind}': {error}")
            if len(problems) == before:
                out.append({"kind": kind, "settings": settings})
        elif kind not in extractors.kinds():
            problems.append(f"{where}: an extractor needs an installed kind of {', '.join(extractors.kinds()) or 'none installed'}, not '{kind}'")
        else:
            out.append({"kind": kind, "settings": {k: v for k, v in item.items() if k != "kind"}})
            problems += credential_problems(out[-1]["settings"], f"{where}, extractor '{kind}'")
    return out


def _remotes(urls, where: str, problems: list[str]) -> None:
    """A remote that holds a credential, named by its host and never its URL."""
    for url in [urls] if isinstance(urls, str) else (urls if isinstance(urls, list) else []):
        if isinstance(url, str) and (why := remote_problem(url)):
            problems.append(f"{where}: the remote at {host_of(url)} {why}")


def _git_policy(raw, where: str, problems: list[str]) -> GitPolicy:
    """A domain's ``git`` table as a policy. An unknown key or value, or a push with nothing committed to push, is a problem."""
    if not isinstance(raw, dict):
        if raw is not None:
            problems.append(f"{where}: git must be a table")
        return GitPolicy()
    if unknown := sorted(set(raw) - set(GIT_CHOICES)):
        problems.append(f"{where}: unknown git keys {', '.join(unknown)}")
    for key, choices in GIT_CHOICES.items():
        if raw.get(key, choices[0]) not in choices:
            problems.append(f"{where}: git.{key} is '{raw[key]}', not one of {', '.join(choices)}")
    policy = GitPolicy(**{k: raw[k] for k in GIT_CHOICES if raw.get(k) in GIT_CHOICES[k]})
    if policy.push == "auto" and policy.commit == "manual":
        problems.append(f"{where}: git.push is auto and git.commit is manual, so nothing would be pushed")
    return policy


def _docs_git(raw, where: str, problems: list[str]) -> GitPolicy:
    """A project's ``git`` table: ``docs`` holds the commit and push policy of its private documents, and nothing else is read."""
    if raw is None:
        return GitPolicy()
    docs = raw.get("docs", {}) if isinstance(raw, dict) else None
    if not isinstance(docs, dict) or set(raw) - {"docs"} or "pull" in docs:
        problems.append(f"{where}: git is a table holding docs = {{ commit, push }} alone")
        return GitPolicy()
    return _git_policy(docs, f"{where}, git.docs", problems)


def _step_value(key: str, value):
    """The value a step key takes as a recipe stores it. Raises ValueError for one it cannot take."""
    strings = isinstance(value, list) and bool(value) and all(isinstance(v, str) for v in value)
    whole = isinstance(value, int) and not isinstance(value, bool) and value > 0
    if (key in FILTER_KEYS or key == "words") and isinstance(value, str):
        return value
    if key in FILTER_KEYS and strings:
        return ",".join(value)
    if key in ("limit", "n") and whole:
        return value
    if key in ("edges", "ids", "command", "env", "code") and strings and (key != "edges" or set(value) <= set(LINK_EDGES)):
        return list(value)
    if key == "seconds" and isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return value
    if (key == "direction" and value in DIRECTIONS) or (key == "per_kind" and isinstance(value, bool)):
        return value
    raise ValueError(f"'{key}' must be {EXPECTS[key]}")


def _step(raw, where: str, problems: list[str]) -> dict | None:
    if not isinstance(raw, dict) or raw.get("step") not in STEPS:
        problems.append(f"{where}: a step needs a 'step' of {', '.join(STEPS)}")
        return None
    name = raw["step"]
    required, optional = STEPS[name]
    here = f"{where}, step '{name}'"
    before = len(problems)
    problems += credential_problems({k: v for k, v in raw.items() if k != "env"}, here)
    problems += [f"{here}: needs '{k}'" for k in required if k not in raw]
    if unknown := sorted(set(raw) - {"step", *required, *optional}):
        problems.append(f"{here}: unknown keys {', '.join(unknown)}")
    out = {"step": name}
    for key in [k for k in raw if k in (*required, *optional)]:
        try:
            out[key] = _step_value(key, raw[key])
        except ValueError as error:
            problems.append(f"{here}: {error}")
    return out if len(problems) == before else None


def _recipes(raw, scope: str, kind: str, where: str, problems: list[str]) -> list[Recipe]:
    """The recipes a domain or a project declares. A domain's may run no code, so a glue step in one is
    a problem, since a cloned domain must not execute anything."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        problems.append(f"{where}: recipes must be an array of tables")
        return []
    out: list[Recipe] = []
    for item in raw:
        name = item.get("name", "")
        here = f"{where}: recipe '{name}'"
        if not isinstance(name, str) or not NAME_RE.match(name) or any(r.name == name for r in out):
            problems.append(f"{where}: a recipe needs a unique lower-case name, not '{name}'")
            continue
        if unknown := sorted(set(item) - {"name", "description", "steps", "budget"}):
            problems.append(f"{here}: unknown keys {', '.join(unknown)}")
        description, budget, steps = item.get("description"), item.get("budget", DEFAULT_BUDGET), item.get("steps")
        if not isinstance(description, str) or not description.strip():
            problems.append(f"{here}: needs a description, saying when to use it")
        if not isinstance(budget, int) or isinstance(budget, bool) or budget < 1:
            problems.append(f"{here}: budget must be a whole number of tokens above zero")
        if not isinstance(steps, list) or not steps:
            problems.append(f"{here}: needs a list of steps")
            continue
        parsed = [_step(s, here, problems) for s in steps]
        if kind != "project" and any(isinstance(s, dict) and s.get("step") == "glue" for s in steps):
            problems.append(f"{here}: has a glue step, and a cloned domain runs no code. Only a project's recipe may")
        if all(parsed) and isinstance(description, str) and isinstance(budget, int):
            out.append(Recipe(name, description.strip(), tuple(parsed), budget, scope))
    return out


def _manifest(root: Path | None, name: str, where: str, problems: list[str]) -> dict:
    """A domain's ``domain.toml``. A missing one is no error, since the configuration may say it all."""
    if root is None or not (root / "domain.toml").is_file():
        return {}
    try:
        manifest = tomllib.loads(read_toml_text(root / "domain.toml"))
    except (UnicodeError, tomllib.TOMLDecodeError) as error:
        problems.append(f"{where}: {root / 'domain.toml'} does not parse ({error})")
        return {}
    if manifest.get("name", name) != name:
        problems.append(f"{where}: domain.toml names the domain '{manifest['name']}'")
    problems += [f"{where}: domain.toml sets '{k}', which only the user's configuration may" for k in MANIFEST_REFUSED if k in manifest]
    problems += [f"{where}: domain.toml {key} names '{value}', which leaves the domain's folder" for key, value in leaving(manifest, root)]
    return {k: v for k, v in manifest.items() if k not in ("name", *MANIFEST_REFUSED)}


def _domain(name: str, root: Path | None, merged: dict, kb: Path | None, where: str, problems: list[str]) -> Scope:
    """A domain's scope from its manifest and the configuration's entry, merged."""
    if unknown := sorted(set(merged) - DOMAIN_KEYS):
        problems.append(f"{where}: unknown keys {', '.join(unknown)}")
    bases = {"kb": kb, "self": root}
    _remotes(merged.get("remote"), where, problems)
    trust, commit = _trust(merged, where, problems)
    return Scope(
        name, "domain", _visibility(merged, "private", where, problems), path=root, parents=list(merged.get("parents", [])),
        description=" ".join(str(merged.get("description", "")).split()), recipes=_recipes(merged.get("recipes"), name, "domain", where, problems),
        remote=merged.get("remote"), git=_git_policy(merged.get("git"), where, problems), trust=trust, commit=commit,
        rules=_paths(merged.get("rules", "self:rules.md"), bases, where, problems),
        skills=_paths(merged.get("skills", "self:skills"), bases, where, problems),
        skill_values=_skill_values(merged.get("skill_values"), where, problems),
        skill_prefix=_skill_prefix_or_empty(merged.get("skill_prefix"), where, problems),
        skill_form=_skill_form(merged.get("skill_form"), where, problems),
        always_rules=_paths(merged.get("always_rules"), bases, where, problems),
        user_skills=merged.get("user_skills") is True,
        facets=_paths(merged.get("facets", "self:facets.md"), bases, where, problems),
        register_types=_paths(merged.get("register_types", "self:register-types.toml"), bases, where, problems),
        vocabulary=_paths(merged.get("vocabulary"), bases, where, problems),
        families=_families(merged.get("families"), where, problems, bases),
        delegates=dict(merged.get("delegates", {})),
        extractors=_extractors(merged.get("extractors"), where, problems),
    )


def _trust(merged: dict, where: str, problems: list[str]) -> tuple[str, str | None]:
    """A domain's trust and the commit it was reviewed at. A domain with a remote is knowledge unless the
    user says otherwise, and one with none is the user's own."""
    trust, commit = merged.get("trust", "knowledge" if merged.get("remote") else "own"), merged.get("commit")
    if trust not in TRUSTS:
        problems.append(f"{where}: trust is '{trust}', not one of {', '.join(TRUSTS)}")
        return "knowledge", None
    if trust == "reviewed" and not (isinstance(commit, str) and COMMIT_RE.match(commit)):
        problems.append(f"{where}: trust is reviewed, which needs a commit of at least 7 hexadecimal characters")
    elif trust != "reviewed" and commit is not None:
        problems.append(f"{where}: commit is for a reviewed domain, and this one is {trust}")
    return trust, commit if isinstance(commit, str) else None


def _set_aside_descendants(domains: dict[str, Scope], set_aside: dict[str, list[str]], unlisted: set[str]) -> None:
    """Set aside each domain with a parent that is set aside, and each whose manifest names a parent that
    is no domain, until no more follow."""
    again = True
    while again:
        again = False
        for name, domain in list(domains.items()):
            why = [f"domain '{name}': its parent '{p}' is set aside" for p in domain.parents if p in set_aside]
            why += [f"domain '{name}': parent '{p}' is no domain" for p in domain.parents if name in unlisted and p not in domains and p not in set_aside]
            if why:
                set_aside[name] = why
                del domains[name]
                again = True


def extractor_runs(config: Config, project: Scope) -> list[Run]:
    """The extractors a project runs, in order: each the domains of its stack bring, parents first,
    then its own. A domain's settings are its defaults updated by the project's
    ``[projects.uses.<domain>.<kind>]``. An installed extractor left with no ``paths`` has nothing to
    read and is skipped, and a command always runs, since it decides what it reads. Raises ConfigError for a ``uses`` that names a domain outside the project's stack or
    a kind the domain does not bring."""
    problems: list[str] = []
    where = f"project '{project.name}'"
    bases = {"code": project.code, "docs": project.docs, "kb": config.kb}
    order = config.domain_order(project)
    runs: list[Run] = []
    for domain, kinds in project.uses.items():
        if domain not in order:
            problems.append(f"{where}: uses '{domain}', which is not in its stack of domains")
        else:
            problems += [f"{where}: uses {domain}.{k}, and {domain} brings no such extractor"
                         for k in kinds if k not in {e["kind"] for e in config.domains[domain].extractors}]
            problems += [f"{where}: uses {domain}.{k} sets {key}, which a domain's extractor may not run as"
                         for k, settings in kinds.items() for key in COMMAND_KEYS if key in settings]

    def run(kind: str, settings: dict, sources: dict[str, str], domain: str | None, self_path: Path | None) -> None:
        # A path comes from the domain's defaults, which may start with self:, or from the project.
        mine = {**bases, "self": self_path} if sources.get("paths", "").startswith("domain") else bases
        paths = _paths(settings.get("paths"), mine, where, problems)
        if paths or "command" in settings:
            code = {"code": _paths(settings["code"], mine, where, problems)} if "code" in settings else {}
            runs.append(Run(kind, {**settings, "paths": paths, **code}, domain, sources))

    for domain in order:
        for brought in config.domains[domain].extractors:
            kind = brought["kind"]
            settings = dict(brought["settings"])
            sources = {k: f"domain '{domain}'" for k in settings}
            for key, value in project.uses.get(domain, {}).get(kind, {}).items():
                settings[key], sources[key] = value, f"project '{project.name}', uses.{domain}.{kind}"
            run(kind, settings, sources, domain, config.domains[domain].path)
    for own in project.extractors:
        run(own["kind"], dict(own["settings"]), {k: f"project '{project.name}', extractors" for k in own["settings"]}, None, None)
    if problems:
        raise ConfigError(problems)
    return runs


def _reads(raw, reviewed, where: str, problems: list[str]) -> tuple[dict[str, Read], dict[str, str]]:
    """A project's ``reads`` table, each a full commit and optional allow-lists of names, and the user's record of what was reviewed."""
    out: dict[str, Read] = {}
    if raw is not None and not isinstance(raw, dict):
        problems.append(f"{where}: reads must be a table of projects")
        raw = {}
    for name, item in (raw or {}).items():
        here = f"{where}, reads.{name}"
        if not NAME_RE.match(str(name)) or not isinstance(item, dict):
            problems.append(f"{here}: a read needs a lower-case project name and a table")
            continue
        if unknown := sorted(set(item) - READ_KEYS):
            problems.append(f"{here}: unknown keys {', '.join(unknown)}")
        commit = item.get("commit")
        if not (isinstance(commit, str) and FULL_COMMIT_RE.match(commit)):
            problems.append(f"{here}: commit must be a full commit of 40 or 64 hexadecimal characters, since a tag or a branch moves")
            continue
        lists = {}
        for key in ("skills", "recipes", "domains"):
            value = item.get(key, [])
            if not (isinstance(value, list) and all(isinstance(v, str) and NAME_RE.match(v) for v in value)):
                problems.append(f"{here}: {key} must be a list of lower-case names")
                value = []
            lists[key] = tuple(value)
        out[name] = Read(name, commit.lower(), lists["skills"], lists["recipes"], lists["domains"])
    seen: dict[str, str] = {}
    if reviewed is not None and not (isinstance(reviewed, dict) and all(isinstance(v, str) and COMMIT_RE.match(v) for v in reviewed.values())):
        problems.append(f"{where}: reviewed_reads must map a project to a commit of at least 7 hexadecimal characters")
    elif reviewed:
        seen = {str(k): v for k, v in reviewed.items()}
    return out, seen


def read_problems(config: Config, project: Scope) -> list[str]:
    """What stops a project's reads from standing. A read of a project this user has not configured is only noted, in
    ``project.unread``, since a contributor who clones the repository may not have it. A project never reads itself, and a
    public project never reads a private one: the refusal is here, in loading, and costs no graph work."""
    problems: list[str] = []
    project.unread = []
    for name in list(project.reads):
        source = config.projects.get(name)
        if name == project.name:
            problems.append(f"project '{project.name}': reads itself")
        elif source is None:
            project.unread.append(name)
            del project.reads[name]
        elif project.visibility == "public" and source.visibility == "private":
            problems.append(f"project '{project.name}' is public and reads '{name}', which is private, so its knowledge could reach public text")
    return problems


def _project(p: dict, name: str, code: Path, kb: Path | None, set_aside: dict[str, list[str]], problems: list[str]) -> Scope:
    """A project's scope from its entry ``p``: a ``[[projects]]`` entry, or a vyvid.toml merged under one."""
    where = f"project '{name}'"
    docs = _expand(p.get("docs", "code:docs"), {"code": code, "kb": kb}, where, problems)
    bases = {"code": code, "docs": docs, "kb": kb}
    outside = docs is not None and not Path(os.path.realpath(docs)).is_relative_to(Path(os.path.realpath(code)))
    docs_visibility = _visibility({"visibility": p.get("docs_visibility", "private")}, "private", f"{where}, docs_visibility", problems)
    match = p.get("match", {})
    remotes = match.get("remote", [])
    _remotes(remotes, where, problems)
    for domain, kinds in p.get("uses", {}).items():
        for kind, settings in kinds.items():
            problems += credential_problems(settings, f"{where}, uses {domain}.{kind}")
    moves = [m for m in _moves(p.get("moves"), bases, where, problems) if m.to not in set_aside]
    reads, reviewed_reads = _reads(p.get("reads"), p.get("reviewed_reads"), where, problems)
    return Scope(
        name, "project", _visibility(p, "public", where, problems), code=code, docs=docs,
        private_docs=outside and docs_visibility == "private",
        docs_git=_docs_git(p.get("git"), where, problems),
        remotes=[remotes] if isinstance(remotes, str) else list(remotes),
        domains=[d for d in p.get("domains", []) if d not in set_aside], recipes=_recipes(p.get("recipes"), name, "project", where, problems),
        rules=_paths(p.get("contract"), bases, where, problems),
        skills=_paths(p.get("skills"), bases, where, problems),
        skill_values=_skill_values(p.get("skill_values"), where, problems),
        skill_additions=_expand(p.get("skill_additions", "code:.vyvid/skills"), bases, where, problems) if code is not None else None,
        skill_prefix=_skill_prefix(p.get("skill_prefix"), where, problems),
        skill_targets=_inside_checkout(p.get("skill_targets", [".claude/skills"]), "skill_targets", where, problems),
        hook_clients=_hook_clients(p.get("hook_clients"), where, problems),
        skip_skills=_skip_skills(p.get("skip_skills"), where, problems),
        facets=_paths(p.get("facets"), bases, where, problems),
        register_types=_paths(p.get("register_types"), bases, where, problems),
        vocabulary=_paths(p.get("vocabulary"), bases, where, problems),
        families=_families(p.get("families"), where, problems, bases), identifiers=_scan(p.get("identifiers"), bases, where, problems),
        delegates={**p.get("delegates", {}), **{m.family: m.to for m in moves if not m.rows}}, moves=moves,
        extractors=_extractors(p.get("extractors"), where, problems, own=True),
        work=work_settings.parse(p.get("work"), lambda v: _expand(v, bases, where, problems), where, problems),
        doc_share=_share(p.get("doc_share"), None, where, problems), symbols=_symbols(p.get("symbols"), bases, where, problems), code_index=_code_index(p.get("code_index"), bases, where, problems),
        uses={d: {k: dict(v) for k, v in kinds.items()} for d, kinds in p.get("uses", {}).items() if d not in set_aside},
        reads=reads, reviewed_reads=reviewed_reads, catalogue=_catalogue(p.get("catalogue"), bases, where, problems),
        specialises={k: v for k, s in p.get("specialises", {}).items()
                     if k not in set_aside and (v := _expand(s, bases, where, problems)) is not None},
    )


def read_project_file(path: Path, text: str | None = None) -> tuple[dict, list[str]]:
    """The ``[project]`` table of a repository's vyvid.toml, and each reason it cannot be used. The file comes
    from whoever wrote the repository, so it may not set ``code``, ``git``, ``remote``, ``trust`` or ``match``, and
    every path it names must stay inside its folder after symlinks are resolved, with ``code:`` and ``docs:``
    allowed. The table is empty when the file cannot be read at all. ``text`` is what the file would hold, to check an edit before it is written."""
    root = path.parent
    if not Path(os.path.realpath(path)).is_relative_to(Path(os.path.realpath(root))):
        return {}, [f"{path}: is a link that leaves the repository, so it is not read"]
    try:
        raw = tomllib.loads(read_toml_text(path) if text is None else text)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        return {}, [f"{path}: does not parse ({error})"]
    table = raw.get("project")
    if not isinstance(table, dict):
        return {}, [f"{path}: needs a [project] table"]
    problems = [f"{path}: has {k} outside [project]" for k in sorted(set(raw) - {"project"})]
    problems += [f"{path}: sets '{k}', which only the user's configuration may" for k in PROJECT_REFUSED if k in table]
    if unknown := sorted(set(table) - PROJECT_KEYS - set(PROJECT_REFUSED)):
        problems.append(f"{path}: [project] has unknown keys {', '.join(unknown)}")
    docs = table.get("docs", "code:docs")
    docs_dir = root / (docs.removeprefix("code:") if isinstance(docs, str) else "docs")
    names = ("docs", "contract", "skills", "skill_additions", "facets", "register_types", "vocabulary")
    problems += [f"{path}: {key} names '{value}', which leaves the repository" for key, value in
                 leaving(table, root, {"code": root, "docs": docs_dir}, names, project=True)]
    return table, problems


def file_project(config: Config, path: Path, table: dict, code: Path, entry: dict | None) -> tuple[Scope | None, list[str]]:
    """The project a vyvid.toml declares, with ``code`` as its code folder and the user's ``entry`` of that
    name, if any, overriding the file's keys one by one. None, with every reason, when it cannot be used."""
    name = table.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name) or name == "general" or name in config.domains or name in config.set_aside:
        return None, [f"{path}: [project] needs a unique lower-case name, distinct from every domain and from general, not '{name}'"]
    problems: list[str] = []
    # A contributor who clones the repository has not configured every domain it names, which is no reason to set the
    # project aside. The user's own entry naming one stays an error, since the user can fix that.
    named = table.get("domains") if isinstance(table.get("domains"), list) else []
    dropped = [d for d in named if "domains" not in (entry or {}) and d not in config.domains and d not in config.set_aside]
    if dropped:
        table = {**table, "domains": [d for d in named if d not in dropped],
                 **{k: {d: v for d, v in table[k].items() if d not in dropped} for k in ("specialises", "uses") if isinstance(table.get(k), dict)}}
    scope = _project({**table, **(entry or {}), "name": name, "code": str(code)}, name, code, config.kb, config.set_aside, problems)
    scope.dropped = dropped
    scope.file, scope.file_keys = path, frozenset(k for k in table if k != "name" and k not in (entry or {}))
    if "families" in scope.file_keys:
        scope.families = {k: replace(f, root=path.parent) for k, f in scope.families.items()}
    candidate = replace(config, projects={**config.projects, name: scope})
    problems += _check(candidate)
    if not problems:
        try:
            extractor_runs(candidate, scope)
        except ConfigError as error:
            problems += error.problems
        problems += _move_problems(candidate, scope)
    return (None, [f"{path}: {p}" for p in problems]) if problems else (scope, [])


def _joining(entry: dict, where: str, problems: list[str]) -> list[str]:
    """The origins an entry with no code folder joins, written as ``trusted_repositories`` is. Such an entry adds its keys, its
    reviews among them, to the vyvid.toml of every checkout whose origin is one of them, wherever the checkout is."""
    from .resolve import normalise_remote  # resolve imports this module

    match = entry.get("match")
    given = match.get("remote") if isinstance(match, dict) else None
    given = [given] if isinstance(given, str) else given
    if not given or not isinstance(given, list) or not all(isinstance(r, str) for r in given):
        problems.append(f"{where}: a project needs a code folder, or match = {{ remote = [...] }} to join the vyvid.toml of each checkout "
                        "whose origin is one of them")
        return []
    if wrong := [r for r in given if r != normalise_remote(r)]:
        problems.append(f"{where}: match remote '{wrong[0]}' must be written as {normalise_remote(wrong[0])}")
        return []
    return list(given)


def _stray(table: dict, known: set[str], where: str, holds: str) -> list[str]:
    """A problem for each key of ``table`` that nothing reads, naming the entry that reads it where one does, since a key written
    a line too high lands in the table above it and would otherwise do nothing."""
    out = []
    for key in sorted(set(table) - known):
        owner = "domains" if key in DOMAIN_KEYS else "projects" if key in ENTRY_KEYS else None
        near = difflib.get_close_matches(key, sorted(known), n=1, cutoff=0.6)
        hint = (f", which only an entry of [[{owner}]] reads. Move it below the [[{owner}]] line of the entry it is for" if owner else
                f", did you mean '{near[0]}'?" if near else f", which {holds} does not read. Remove it")
        out.append(f"{where}: unknown key '{key}'{hint}")
    return out


def load(path: Path | None = None, text: str | None = None) -> Config:
    """The configuration at ``path``, or at ``config_path()``. A missing file is an empty
    configuration with only the general scope, so an unconfigured machine still answers. ``text`` is what the
    file would hold, to check an edit before it is written."""
    path = path or config_path()
    try:
        raw = tomllib.loads(text if text is not None else read_toml_text(path)) if text is not None or path.exists() else {}
    except (UnicodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError([f"{path}: does not parse ({error}). Save it as UTF-8 (in PowerShell, Set-Content -Encoding UTF8)"]) from error
    problems: list[str] = []
    framework = raw.get("framework", {})
    kb = Path(framework["kb"]).expanduser() if "kb" in framework else None
    problems += _stray(raw, TOP_KEYS, "the top of the file, outside any table", "a table")
    problems += _stray(framework if isinstance(framework, dict) else {}, FRAMEWORK_KEYS, "[framework]", "[framework]")

    g = raw.get("general", {})
    general = Scope(
        "general", "general", _visibility(g, "public", "[general]", problems),
        rules=_paths(g.get("rules"), {"kb": kb}, "[general]", problems),
        skills=_paths(g.get("skills"), {"kb": kb}, "[general]", problems),
        facets=_paths(g.get("facets"), {"kb": kb}, "[general]", problems),
        register_types=_paths(g.get("register_types"), {"kb": kb}, "[general]", problems),
        vocabulary=_paths(g.get("vocabulary"), {"kb": kb}, "[general]", problems),
        families=_families(g.get("families"), "[general]", problems, {"kb": kb}),
    )

    domains: dict[str, Scope] = {}
    domain_entries: dict[str, dict] = {}
    set_aside: dict[str, list[str]] = {}
    unlisted: set[str] = set()  # domains whose parents the manifest names, since the user's entry does not
    for d in raw.get("domains", []):
        name = d.get("name", "")
        where = f"domain '{name}'"
        if not NAME_RE.match(name) or name in domains or name in set_aside or name == "general":
            problems.append(f"{where}: a domain needs a unique lower-case name")
            continue
        if "path" not in d and kb is None:
            problems.append(f"{where}: has no path, and its default folder, kb:domains/{name}, needs 'kb', which is not set. Give the domain a path, "
                            "or set kb in the [framework] table of your configuration, or run vyd setup")
            root = None
        else:
            root = _expand(d.get("path", f"kb:domains/{name}"), {"kb": kb}, where, problems)
        # The configuration's keys replace the manifest's, so a user can override a domain locally.
        given = {k: v for k, v in d.items() if k not in ("name", "path")}
        theirs: list[str] = []
        manifest = _manifest(root, name, where, theirs)
        found: list[str] = []
        domains[name] = _domain(name, root, {**manifest, **given}, kb, where, found)
        domain_entries[name] = given
        if manifest:  # what the user's entry alone does not cause is the manifest's
            mine: list[str] = []
            _domain(name, root, given, kb, where, mine)
            theirs += [p for p in found if p not in mine]
            found = mine
        problems += found
        if theirs:
            set_aside[name] = theirs
            del domains[name]
        elif "parents" not in given:
            unlisted.add(name)
    _set_aside_descendants(domains, set_aside, unlisted)

    projects: dict[str, Scope] = {}
    entries: dict[str, dict] = {}
    for p in raw.get("projects", []):
        name = p.get("name", "")
        where = f"project '{name}'"
        for key in sorted(set(p) - ENTRY_KEYS):
            near = difflib.get_close_matches(key, sorted(ENTRY_KEYS), n=1, cutoff=0.6)
            problems.append(f"{where}: unknown key '{key}'" + (f", did you mean '{near[0]}'?" if near else ", which a project entry does not read. Remove it"))
        if not NAME_RE.match(name) or name in entries or name in domains or name == "general":
            problems.append(f"{where}: a project needs a unique lower-case name, distinct from every domain")
            continue
        if "code" not in p:
            if joined := _joining(p, where, problems):
                entries[name] = {**p, "match": {**p["match"], "remote": joined}}
            continue
        if (code := _nameable(Path(p["code"]).expanduser(), p["code"], f"project '{name}'", problems)) is None:
            continue
        entries[name] = p
        projects[name] = _project(p, name, code, kb, set_aside, problems)

    trailers = framework.get("commit_trailers", [])
    if not isinstance(trailers, list) or not all(isinstance(t, str) for t in trailers):
        problems.append("[framework]: commit_trailers must be a list of strings")
        trailers = []
    from .resolve import normalise_remote  # resolve imports this module
    granted = framework.get("trusted_repositories", [])
    if not isinstance(granted, list) or not all(isinstance(r, str) for r in granted):
        problems.append("[framework]: trusted_repositories must be a list of strings")
        granted = []
    for r in granted:
        if r != normalise_remote(r):
            problems.append(f"[framework]: trusted_repositories entry '{r}' must be written as {normalise_remote(r)}")
    glue = framework.get("glue", "run")
    if glue not in GLUE_CHOICES:
        problems.append(f"[framework]: glue must be one of {', '.join(GLUE_CHOICES)}")
        glue = "run"
    logs = framework.get("logs", True)
    if not isinstance(logs, bool):
        problems.append("[framework]: logs must be true or false")
        logs = True
    fetch_reads = framework.get("fetch_reads", False)
    if not isinstance(fetch_reads, bool):
        problems.append("[framework]: fetch_reads must be true or false")
        fetch_reads = False
    config = Config(path if path.exists() else None, kb, general, domains, projects, _embedding(raw.get("embedding", {}), problems),
                    Path(framework["store"]).expanduser() if "store" in framework else None, tuple(trailers), glue, logs, set_aside, entries,
                    fetch_reads=fetch_reads, domain_entries={n: e for n, e in domain_entries.items() if n in domains},
                    trusted_repositories=tuple(granted), doc_share=_share(framework.get("doc_share"), 0.4, "[framework]", problems),
                    guard=_guard(framework.get("guard"), domains, set_aside, problems), table=_table_style(framework.get("table"), problems),
                    colour=_colour_choice(framework.get("colour"), problems), colours=_colours(framework.get("colours"), problems))
    problems += _check(config)
    if not problems:  # the stacks are only walked once the graph is known to be acyclic
        for project in projects.values():
            try:
                extractor_runs(config, project)
            except ConfigError as error:
                problems += error.problems
            problems += _move_problems(config, project)
    if problems:
        raise ConfigError(problems)
    return config


def _embedding(raw: dict, problems: list[str]) -> ModelSpec:
    """The ``[embedding]`` table as a model spec. A model other than the default must be pinned by
    its revision and the SHA-256 of each file, since an unpinned model can change under the vectors."""
    if not raw:
        return ModelSpec()
    known = {"model", "revision", "files", "query_prefix", "weak", "near", "facet_boost", "cache"}
    if unknown := sorted(set(raw) - known):
        problems.append(f"[embedding]: unknown keys {', '.join(unknown)}")
    default = ModelSpec()
    if raw.get("model", default.repo) != default.repo and not (raw.get("revision") and raw.get("files")):
        problems.append("[embedding]: a model other than the default needs its revision and the SHA-256 of each file")
    kwargs = {k: raw[k] for k in ("revision", "files", "query_prefix", "weak", "near", "facet_boost") if k in raw}
    if "model" in raw:
        kwargs["repo"] = raw["model"]
    if "cache" in raw:
        kwargs["cache"] = Path(raw["cache"]).expanduser()
    return ModelSpec(**kwargs)


def _check(config: Config) -> list[str]:
    """Every reference names something defined, and the domains form a directed acyclic graph."""
    problems = []
    for d in config.domains.values():
        problems += [f"domain '{d.name}': parent '{p}' is no domain" for p in d.parents if p not in config.domains and p not in config.set_aside]
    for p in config.projects.values():
        problems += [f"project '{p.name}': domain '{d}' is not configured" for d in p.domains if d not in config.domains]
        problems += [f"project '{p.name}': specialises '{d}', which it does not use" for d in p.specialises if d not in p.domains]
        problems += read_problems(config, p)
    for s in [config.general, *config.domains.values(), *config.projects.values()]:
        for family, target in s.delegates.items():
            other = config.scope(target)
            if target in config.set_aside:
                continue
            if other is None:
                problems.append(f"{s.kind} '{s.name}': delegates '{family}' to '{target}', which is no scope")
            elif family not in other.families:
                problems.append(f"{s.kind} '{s.name}': delegates '{family}' to '{target}', which declares no such family")
            if family in s.families and not any(m.family == family and not m.rows for m in s.moves):
                problems.append(f"{s.kind} '{s.name}': both declares and delegates '{family}'")
    # A cycle among domains is refused: depth-first, colouring each domain as it is entered and left.
    state: dict[str, int] = {}

    def visit(name: str, trail: list[str]) -> None:
        if state.get(name) == 2 or name not in config.domains:
            return
        if state.get(name) == 1:
            problems.append("domains form a cycle: " + " -> ".join(trail[trail.index(name):] + [name]))
            return
        state[name] = 1
        for parent in config.domains[name].parents:
            visit(parent, trail + [name])
        state[name] = 2

    for name in sorted(config.domains):
        visit(name, [])
    return problems
