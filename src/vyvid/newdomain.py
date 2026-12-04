# SPDX-License-Identifier: MIT
"""``vyd domain new <name> [--registers <type>] [--path <folder>] [--recipe <name>]``: a new domain folder, ready to fill.

It writes the manifest, a facet extension stub, an empty register of the given type and a skill stub that
names the domain's recipe, and runs ``git init`` where the folder is not in a repository. It changes nothing
in the user's configuration, since a domain's entry there is the user's own. It prints the lines to add.

The recipe is named ``how-to-in-<name>`` unless ``--recipe`` gives another. Recipes are found by name across a
stack and one declared twice replaces the earlier, so a name every scaffold shared would make each new domain
displace the last. A name a configured domain already declares is reported.
"""

from __future__ import annotations

import subprocess
import tomllib
from importlib import resources
from pathlib import Path

from .config import NAME_RE, ConfigError, load
from .configure import _rhs

SPDX = "<!-- SPDX-License-Identifier: MIT -->"
# The columns of a register of a type. A type not listed gets the default.
HEADERS = {
    "note": ["ID", "Tool", "Claim", "Problem shape", "Evidence", "Activity", "Technology", "Specialises", "Overrides"],
}
DEFAULT_HEADER = ["ID", "Claim", "Problem shape", "Activity", "Technology"]
FACETS = f"""{SPDX}

# Facet register

**Unit type:** Register

The facet values this domain adds under the general schemes, one table per scheme.

## Activity

| ID | Label | Broader | Related | Group | Definition | Scope note | Ratified |
|---|---|---|---|---|---|---|---|

## Technology

| ID | Label | Broader | Related | Group | Definition | Scope note | Ratified |
|---|---|---|---|---|---|---|---|
"""


def types() -> dict[str, str]:
    """The register types every installation has, by name."""
    return tomllib.loads(resources.files("vyvid").joinpath("data/register-types.toml").read_text(encoding="utf-8"))["types"]


def plural(word: str) -> str:
    return word[:-1] + "ies" if word.endswith("y") else word + "s"


def family(register: str) -> str:
    return register.replace("-", "").upper()


def recipe_name(name: str) -> str:
    """The name a domain's first recipe has when none is asked for."""
    return f"how-to-in-{name}"


def clashes(recipe: str, domain: str) -> list[str]:
    """The configured domains, other than ``domain``, that declare a recipe called ``recipe``."""
    try:
        config = load()
    except ConfigError:
        return []
    return sorted(n for n, scope in config.domains.items() if n != domain and any(r.name == recipe for r in scope.recipes))


def manifest(name: str, register: str, recipe: str) -> str:
    file = f"{plural(register)}.md"
    return f"""# SPDX-License-Identifier: MIT
name = "{name}"
description = "Replace with when to use this domain"
visibility = "private"
rules = []

[families]
{family(register)} = {{ defined = "{file}", type = "{register}" }}

[[recipes]]
name = "{recipe}"
description = "When asking how to do something in {name}"
budget = 1200
steps = [
  {{ step = "find", words = "{{question}}", kind = "{register}", limit = 6 }},
  {{ step = "take", n = 4 }},
]
"""


def skill(name: str, recipe: str) -> str:
    return f"""---
name: {name}
description: Use when working on {name}. Say here which tasks should load this skill.
---
{SPDX}

# {name}

Run `vyd recipe run {recipe} "<question>"` in the folder of the work, and read the entries it returns. Write here whatever about {name} no entry holds.
"""


def register(register: str) -> str:
    header = HEADERS.get(register, DEFAULT_HEADER)
    return f"{SPDX}\n\n# {register.capitalize()} register\n\n**Unit type:** Register\n\n| {' | '.join(header)} |\n|{'---|' * len(header)}\n"


def in_repository(folder: Path) -> bool:
    return subprocess.run(["git", "-C", str(folder), "rev-parse", "--is-inside-work-tree"], capture_output=True).returncode == 0


def default_path(name: str) -> Path | None:
    """The knowledge base's ``domains/<name>``, or None where no knowledge base is configured."""
    try:
        kb = load().kb
    except ConfigError:
        return None
    return kb / "domains" / name if kb else None


def new(name: str, registers: str, path: Path | None, recipe: str | None = None) -> int:
    if not NAME_RE.match(name) or name == "general":
        print(f"vyd: '{name}' is not a domain name. Use lower-case letters, digits and dashes, starting with a letter, and not 'general'")
        return 2
    if registers not in types():
        print(f"vyd: '{registers}' is no register type. Choose one of {', '.join(sorted(types()))}")
        return 2
    recipe = recipe_name(name) if recipe is None else recipe
    if not NAME_RE.match(recipe):
        print(f"vyd: '{recipe}' is not a recipe name. Use lower-case letters, digits and dashes, starting with a letter")
        return 2
    folder = path or default_path(name)
    if folder is None:
        print("vyd: no knowledge base is configured, so there is no default folder. Give one with --path")
        return 2
    folder = folder.expanduser()
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        print(f"vyd: {folder} exists and is not empty, so nothing is written")
        return 2
    files = {"domain.toml": manifest(name, registers, recipe), "facets.md": FACETS, f"{plural(registers)}.md": register(registers), f"skills/{name}/SKILL.md": skill(name, recipe)}
    for relative, text in files.items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    if not in_repository(folder):
        subprocess.run(["git", "init", "-q", "-b", "main", str(folder)], check=True)
    print(f"wrote {folder}: {', '.join(files)}")
    if others := clashes(recipe, name):
        print(f"NOTE: the recipe '{recipe}' is also declared by {', '.join(others)}, and a recipe declared twice replaces the earlier. "
              f"Choose another name in domain.toml and {f'skills/{name}/SKILL.md'}, or run vyd domain new again with --recipe")
    print("Add this to your configuration, or have vyd add it with vyd domain add:\n")
    print(f'[[domains]]\nname = "{name}"' + ("" if folder == default_path(name) else f"\npath = {_rhs(str(folder.resolve()))}"))
    return 0
