# SPDX-License-Identifier: MIT
"""Skills someone else wrote to the Agent Skills specification, copied into a project as they are, and the keys that place them:
a domain's skill_form and parents, a project's skip_skills, a reviewed clone at its commit and the cloud script's entries."""

from __future__ import annotations

import os
import subprocess
import tomllib
from pathlib import Path

import pytest

from vyvid import cloud, install, kb, skills
from vyvid.config import ConfigError, load

SKILL = """---
name: parse-dont-validate
description: Use when modelling input as types that cannot hold invalid values
compatibility: Needs dotnet 8 and the fsi command
---

# Parse, don't validate

Run `scripts/check.fsx`, and read [the notes](references/notes.md) or [the other skill](../result-types/SKILL.md).
"""
OTHER = "---\nname: result-types\ndescription: Use when an operation can fail\n---\n\nBody.\n"
MIT = "MIT License\n\nCopyright (c) someone else\n"
COMPOSED = "---\nname: {name}\ndescription: Use when working on .NET\n---\n\nBody of {name}.\n"


def sh(*args: str, cwd: Path) -> str:
    done = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture(autouse=True)
def quiet_git(monkeypatch):
    for key, value in {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "T",
                       "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}.items():
        monkeypatch.setenv(key, value)


def fork(root: Path, git: bool = True) -> Path:
    """A repository of skills by someone else: no domain.toml, a licence at its root, and an AGENTS.md that is not rules."""
    files = {"LICENSE": MIT, "AGENTS.md": "# Contributors\n\nNot for vyvid.\n", "skills/parse-dont-validate/SKILL.md": SKILL,
             "skills/parse-dont-validate/scripts/check.fsx": "printfn \"ok\"\n", "skills/parse-dont-validate/references/notes.md": "Notes.\n",
             "skills/result-types/SKILL.md": OTHER}
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    if git:
        sh("git", "init", "-q", "-b", "main", str(root), cwd=root)
        (root / "skills" / "parse-dont-validate" / "scratch.tmp").write_text("untracked\n", encoding="utf-8")
        sh("git", "add", "LICENSE", "AGENTS.md", "skills", ":!skills/parse-dont-validate/scratch.tmp", cwd=root)
        sh("git", "commit", "-q", "-m", "skills", cwd=root)
    return root


def world(tmp_path: Path, project: str = "", children: str = "", git: bool = True) -> tuple[object, Path]:
    """A dotnet domain of composed skills, an fsharp child of copied ones, and a project that names the child alone."""
    dotnet = tmp_path / "dotnet"
    (dotnet / "skills" / "build").mkdir(parents=True)
    (dotnet / "skills" / "build" / "SKILL.md").write_text(COMPOSED.format(name="build"), encoding="utf-8")
    (dotnet / "domain.toml").write_text('name = "dotnet"\nvisibility = "public"\n', encoding="utf-8")
    fsharp = fork(tmp_path / "fsharp-skills", git)
    code = tmp_path / "code"
    code.mkdir()
    path = tmp_path / "config.toml"
    path.write_text(f'[[domains]]\nname = "dotnet"\npath = "{dotnet.as_posix()}"\ntrust = "own"\n\n'
                    f'[[domains]]\nname = "fsharp"\npath = "{fsharp.as_posix()}"\ntrust = "own"\nvisibility = "public"\n'
                    f'parents = ["dotnet"]\nskill_form = "verbatim"\n{children}\n'
                    f'[[projects]]\nname = "proj"\ncode = "{code.as_posix()}"\ndomains = ["fsharp"]\n{project}', encoding="utf-8")
    return load(path), code


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_a_copied_skill_is_every_tracked_file_byte_for_byte_with_the_licence_and_the_marker(tmp_path, capsys):
    config, code = world(tmp_path)
    project = config.projects["proj"]
    assert skills.install_project(config, project, dry_run=False) == 0
    copied = code / ".claude" / "skills" / "parse-dont-validate"
    source = config.domains["fsharp"].path / "skills" / "parse-dont-validate"
    assert tree(copied) == {**{k: v for k, v in tree(source).items() if k != "scratch.tmp"}, "LICENSE": MIT.encode(),
                            skills.COPIED: tree(copied)[skills.COPIED]}
    assert (copied / "SKILL.md").read_text(encoding="utf-8") == SKILL, "SKILL.md is the author's, with no header and no mark"
    assert (code / ".claude" / "skills" / "result-types" / "SKILL.md").is_file()
    assert (code / ".claude" / "skills" / "dotnet-build" / "SKILL.md").is_file(), "the parent's composed skills come with the child"
    assert skills.check(config, project, [], None) == 0
    assert "1 composed, 2 copied, 0 problem(s)" in capsys.readouterr().out


def test_a_folder_outside_git_is_walked(tmp_path):
    config, _ = world(tmp_path, git=False)
    written, _ = skills.for_project(config, config.projects["proj"])
    copied = next(w for w in written if w.name == "parse-dont-validate")
    assert {"SKILL.md", "scripts/check.fsx", "references/notes.md", "LICENSE", skills.COPIED} == set(copied.wanted())


def test_check_finds_an_edited_file_an_extra_file_and_a_stale_folder_and_install_puts_them_right(tmp_path, capsys):
    config, code = world(tmp_path)
    project = config.projects["proj"]
    skills.install_project(config, project, dry_run=False)
    copied = code / ".claude" / "skills" / "parse-dont-validate"
    (copied / "scripts" / "check.fsx").write_text("edited\n", encoding="utf-8")
    (copied / "scripts" / "mine.fsx").write_text("added\n", encoding="utf-8")
    (copied / "LICENSE").unlink()
    gone = config.domains["fsharp"].path / "skills" / "result-types"
    for p in sorted(gone.rglob("*"), reverse=True):
        p.unlink()
    gone.rmdir()
    capsys.readouterr()
    assert skills.check(config, project, [], None) == 1
    out = capsys.readouterr().out
    assert "check.fsx differs from the domain's file" in out and "mine.fsx is in a folder vyvid copied" in out
    assert "LICENSE is missing" in out and "result-types was generated and no source makes it now" in out
    assert skills.install_project(config, project, dry_run=False) == 0
    assert not (copied / "scripts" / "mine.fsx").exists() and not (code / ".claude" / "skills" / "result-types").exists()
    assert skills.check(config, project, [], None) == 0


def test_a_skill_folder_with_its_own_licence_keeps_it(tmp_path):
    config, _ = world(tmp_path, git=False)
    own = config.domains["fsharp"].path / "skills" / "result-types" / "LICENSE.md"
    own.write_text("Apache\n", encoding="utf-8")
    written, _ = skills.for_project(config, config.projects["proj"])
    files = next(w for w in written if w.name == "result-types").wanted()
    assert files["LICENSE.md"] == b"Apache\n" and "LICENSE" not in files


def test_a_domain_with_no_licence_is_noted_and_still_copied(tmp_path):
    config, _ = world(tmp_path, git=False)
    (config.domains["fsharp"].path / "LICENSE").unlink()
    written, notes = skills.for_project(config, config.projects["proj"])
    assert any("carries no licence" in n for n in notes) and not any(w.problems for w in written)


@pytest.mark.parametrize("front, problem", [
    ("name: Parse_Dont\ndescription: x", "is not 1 to 64 lower-case letters"),
    ("name: other-name\ndescription: x", "differs from its folder's"),
    ("name: parse-dont-validate", "needs a description of 1 to 1024 characters"),
    ("name: parse-dont-validate\ndescription: " + "x" * 1025, "needs a description of 1 to 1024 characters"),
    ("name: parse-dont-validate\ndescription: x\ncompatibility: " + "x" * 501, "compatibility that is not 1 to 500"),
    ("name: parse-dont-validate\ndescription: x\nmetadata: [a]", "metadata that is not a mapping"),
    ("name: parse-dont-validate\ndescription: [unclosed", "not YAML"),
])
def test_front_matter_that_breaks_the_specification_is_a_problem_and_nothing_is_written(tmp_path, capsys, front, problem):
    config, code = world(tmp_path, git=False)
    (config.domains["fsharp"].path / "skills" / "parse-dont-validate" / "SKILL.md").write_text(f"---\n{front}\n---\nBody.\n", encoding="utf-8")
    assert skills.install_project(config, config.projects["proj"], dry_run=False) == 1
    assert problem in capsys.readouterr().out
    assert not (code / ".claude" / "skills" / "parse-dont-validate").exists()


@pytest.mark.skipif(os.name == "nt", reason="links need privileges on Windows")
def test_a_link_in_a_skill_folder_is_a_problem(tmp_path, capsys):
    config, _ = world(tmp_path, git=False)
    (config.domains["fsharp"].path / "skills" / "result-types" / "secret").symlink_to(tmp_path / "config.toml")
    written, _ = skills.for_project(config, config.projects["proj"])
    copied = next(w for w in written if w.name == "result-types")
    assert any("holds secret, a link" in p for p in copied.problems) and "secret" not in copied.wanted()


def test_a_copied_skill_keeps_its_name_whatever_the_project_prefix(tmp_path):
    config, _ = world(tmp_path, project='skill_prefix = "ob-"\n')
    names = {w.name for w in skills.for_project(config, config.projects["proj"])[0]}
    assert {"parse-dont-validate", "result-types", "ob-build"} == names


def test_a_clash_with_a_copied_skill_is_a_problem_and_skip_skills_leaves_both_out(tmp_path, capsys):
    config, code = world(tmp_path)
    clash = code / "skills" / "result-types"
    clash.mkdir(parents=True)
    (clash / "SKILL.md").write_text(COMPOSED.format(name="result-types"), encoding="utf-8")
    path = tmp_path / "config.toml"
    path.write_text(path.read_text(encoding="utf-8") + 'skills = "skills"\n', encoding="utf-8")
    config = load(path)
    assert skills.install_project(config, config.projects["proj"], dry_run=False) == 1
    assert "comes from domain fsharp and from project proj" in capsys.readouterr().out
    path.write_text(path.read_text(encoding="utf-8") + 'skip_skills = ["result-types"]\n', encoding="utf-8")
    config = load(path)
    assert skills.install_project(config, config.projects["proj"], dry_run=False) == 0
    assert not (code / ".claude" / "skills" / "result-types").exists()


def test_skip_skills_leaves_a_skill_out_and_removes_what_was_installed(tmp_path, capsys):
    config, code = world(tmp_path)
    skills.install_project(config, config.projects["proj"], dry_run=False)
    path = tmp_path / "config.toml"
    path.write_text(path.read_text(encoding="utf-8") + 'skip_skills = ["parse-dont-validate", "dotnet-build"]\n', encoding="utf-8")
    config = load(path)
    assert skills.install_project(config, config.projects["proj"], dry_run=False) == 0
    left = {p.name for p in (code / ".claude" / "skills").iterdir()}
    assert left == {"result-types"}
    assert skills.check(config, config.projects["proj"], [], None) == 0


def test_a_skip_name_no_source_makes_is_a_note_on_install_and_an_error_on_check(tmp_path, capsys):
    config, _ = world(tmp_path, project='skip_skills = ["no-such-skill"]\n')
    project = config.projects["proj"]
    assert skills.install_project(config, project, dry_run=False) == 0
    assert "NOTE: skip_skills names no-such-skill, which no source" in capsys.readouterr().out
    assert skills.check(config, project, [], None) == 1
    assert "ERROR: skip_skills names no-such-skill" in capsys.readouterr().out


def test_skip_skills_and_skill_form_are_checked_when_read(tmp_path):
    world(tmp_path)
    path = tmp_path / "config.toml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('skill_form = "verbatim"', 'skill_form = "copied"') + 'skip_skills = ["Not A Name"]\n', encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load(path)
    said = "\n".join(error.value.problems)
    assert "skill_form" in said and "skip_skills must be a list of skill names" in said


def test_an_addition_to_a_copied_skill_is_noted_and_not_applied(tmp_path):
    config, code = world(tmp_path)
    extra = code / ".vyvid" / "skills" / "fsharp" / "result-types.md"
    extra.parent.mkdir(parents=True)
    extra.write_text("## More\n\nMine.\n", encoding="utf-8")
    written, notes = skills.for_project(config, config.projects["proj"])
    assert next(w for w in written if w.name == "result-types").text == OTHER
    assert any("which is copied as its author wrote it, so nothing reads it" in n for n in notes)
    assert not any("adds to no skill" in n for n in notes)


def test_a_copied_folder_whose_skill_is_now_composed_keeps_only_its_skill_md(tmp_path):
    folder = tmp_path / "skill"
    (folder / "scripts").mkdir(parents=True)
    for name in ("SKILL.md", skills.COPIED, "LICENSE", "scripts/a.fsx"):
        (folder / name).write_text("x\n", encoding="utf-8")
    composed = skills.Written("skill", "---\nname: skill\n---\n")
    assert skills.unwanted(folder, composed) == {skills.COPIED, "LICENSE", "scripts/a.fsx"}
    skills.write(folder, composed, dry_run=False)
    assert set(tree(folder)) == {"SKILL.md"} and not (folder / "scripts").exists()


def test_a_domain_that_stops_being_copied_has_its_copied_folders_removed_whole(tmp_path):
    config, code = world(tmp_path)
    skills.install_project(config, config.projects["proj"], dry_run=False)
    path = tmp_path / "config.toml"
    path.write_text(path.read_text(encoding="utf-8").replace('skill_form = "verbatim"', 'skill_form = "composed"'), encoding="utf-8")
    config = load(path)
    assert skills.install_project(config, config.projects["proj"], dry_run=False) == 0
    folders = code / ".claude" / "skills"
    assert not (folders / "parse-dont-validate").exists()
    assert set(tree(folders / "fsharp-parse-dont-validate")) == {"SKILL.md"}


def test_two_children_of_one_parent_bring_it_once(tmp_path):
    csharp = tmp_path / "csharp"
    (csharp / "skills" / "nullable").mkdir(parents=True)
    (csharp / "skills" / "nullable" / "SKILL.md").write_text(COMPOSED.format(name="nullable"), encoding="utf-8")
    child = f'\n[[domains]]\nname = "csharp"\npath = "{csharp.as_posix()}"\ntrust = "own"\nvisibility = "public"\nparents = ["dotnet"]\n'
    config, _ = world(tmp_path, children=child)
    path = tmp_path / "config.toml"
    path.write_text(path.read_text(encoding="utf-8").replace('domains = ["fsharp"]', 'domains = ["fsharp", "csharp"]'), encoding="utf-8")
    config = load(path)
    assert config.domain_order(config.projects["proj"]) == ["dotnet", "fsharp", "csharp"]
    names = [w.name for w in skills.for_project(config, config.projects["proj"])[0]]
    assert names.count("dotnet-build") == 1 and {"parse-dont-validate", "csharp-nullable"} <= set(names)


def test_the_user_folder_takes_no_copied_skill_and_says_why(tmp_path, capsys):
    config, _ = world(tmp_path, git=False)
    path = tmp_path / "config.toml"
    path.write_text(path.read_text(encoding="utf-8").replace('skill_form = "verbatim"', 'skill_form = "verbatim"\nuser_skills = true'), encoding="utf-8")
    config = load(path)
    root = tmp_path / "home" / ".claude"
    assert not any("parse-dont-validate" in str(p) for p, _ in install.files(config, root))
    install.install(config, "claude-code", root, dry_run=True)
    assert "no skill of domain fsharp in the user's folder" in capsys.readouterr().out


def test_a_reviewed_domain_is_cloned_at_its_commit(tmp_path):
    seed = fork(tmp_path / "seed")
    reviewed = sh("git", "rev-parse", "HEAD", cwd=seed)
    (seed / "skills" / "result-types" / "SKILL.md").write_text(OTHER + "Changed later.\n", encoding="utf-8")
    sh("git", "commit", "-q", "-am", "later", cwd=seed)
    path = tmp_path / "config.toml"
    path.write_text(f'[framework]\nkb = "{(tmp_path / "kb").as_posix()}"\n\n[[domains]]\nname = "fsharp"\nremote = "{seed.as_posix()}"\n'
                    f'trust = "reviewed"\ncommit = "{reviewed}"\nskill_form = "verbatim"\n', encoding="utf-8")
    config = load(path)
    done = kb.clone(config, config.domains["fsharp"])
    assert done.ok and "at the reviewed commit" in done.text
    folder = config.domains["fsharp"].path
    assert sh("git", "rev-parse", "HEAD", cwd=folder) == reviewed and sh("git", "branch", "--show-current", cwd=folder) == "main"
    assert load(path).domains["fsharp"].trusted


def test_a_reviewed_commit_the_remote_lacks_fails_the_clone(tmp_path):
    seed = fork(tmp_path / "seed")
    path = tmp_path / "config.toml"
    path.write_text(f'[framework]\nkb = "{(tmp_path / "kb").as_posix()}"\n\n[[domains]]\nname = "fsharp"\nremote = "{seed.as_posix()}"\n'
                    f'trust = "reviewed"\ncommit = "{"0" * 40}"\n', encoding="utf-8")
    config = load(path)
    done = kb.clone(config, config.domains["fsharp"])
    assert not done.ok and "does not hold the reviewed commit" in done.text


def test_the_cloud_script_carries_a_domain_entry_and_leaves_out_paths_of_this_machine(tmp_path):
    config, _ = world(tmp_path)
    path = tmp_path / "config.toml"
    fsharp = config.domains["fsharp"].path
    sh("git", "remote", "add", "origin", "https://github.com/example/fsharp-skills.git", cwd=fsharp)
    dotnet = tmp_path / "dotnet"
    sh("git", "init", "-q", "-b", "main", str(dotnet), cwd=tmp_path)
    sh("git", "remote", "add", "origin", "https://github.com/example/dotnet.git", cwd=dotnet)
    text = path.read_text(encoding="utf-8").replace('skill_form = "verbatim"', f'skill_form = "verbatim"\ndescription = "F# skills"\nvocabulary = "{(tmp_path / "v.toml").as_posix()}"')
    path.write_text(text.replace('name = "dotnet"', 'name = "dotnet"\nvisibility = "public"'), encoding="utf-8")
    script, notes, _ = cloud.build(load(path), [], [])
    written = tomllib.loads(script.split("<<'VYD_CONFIG'", 1)[1].split("\n", 1)[1].split("\nVYD_CONFIG", 1)[0])
    entry = next(d for d in written["domains"] if d["name"] == "fsharp")
    assert entry["parents"] == ["dotnet"] and entry["skill_form"] == "verbatim" and entry["description"] == "F# skills"
    assert entry["remote"] == "https://github.com/example/fsharp-skills.git" and "vocabulary" not in entry
    assert any("domain fsharp: its vocabulary names a path of this machine" in n for n in notes)


def test_a_committed_skill_checked_out_with_crlf_still_matches(tmp_path):
    config, code = world(tmp_path)
    project = config.projects["proj"]
    skills.install_project(config, project, dry_run=False)
    for path in [code / ".claude" / "skills" / "dotnet-build" / "SKILL.md", code / ".claude" / "skills" / "result-types" / "SKILL.md"]:
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert skills.check(config, project, [], None) == 0


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps no execute bit")
def test_a_script_that_may_run_is_copied_so_it_may_run_and_check_sees_the_bit(tmp_path, capsys):
    config, code = world(tmp_path, git=False)
    script = config.domains["fsharp"].path / "skills" / "parse-dont-validate" / "scripts" / "check.fsx"
    script.chmod(0o755)
    project = config.projects["proj"]
    assert skills.install_project(config, project, dry_run=False) == 0
    copied = code / ".claude" / "skills" / "parse-dont-validate" / "scripts" / "check.fsx"
    assert copied.stat().st_mode & 0o111 and not (copied.parent.parent / "SKILL.md").stat().st_mode & 0o111
    copied.chmod(0o644)
    capsys.readouterr()
    assert skills.check(config, project, [], None) == 1 and "may not be run, as its source may" in capsys.readouterr().out
    skills.install_project(config, project, dry_run=False)
    assert copied.stat().st_mode & 0o111 and skills.check(config, project, [], None) == 0


def test_a_composed_skill_with_files_beside_it_says_they_are_left_out_and_names_verbatim(tmp_path):
    config, _ = world(tmp_path, git=False)
    path = tmp_path / "config.toml"
    path.write_text(path.read_text(encoding="utf-8").replace('skill_form = "verbatim"\n', ""), encoding="utf-8")
    _, notes = skills.for_project(load(path), load(path).projects["proj"])
    assert any("skill parse-dont-validate of domain fsharp has 2 file(s) beside its SKILL.md" in n and 'skill_form = "verbatim"' in n for n in notes)
    assert not any("skill result-types" in n for n in notes) and not any("skill build of domain dotnet" in n for n in notes)


@pytest.mark.parametrize("head, where", [("", "the top of the file, outside any table"), ('[framework]\nkb = "~/kb"\n', "[framework]")])
def test_a_domain_key_written_outside_its_entry_is_a_problem_naming_where_it_belongs(tmp_path, head, where):
    path = tmp_path / "config.toml"
    path.write_text(f'{head}skill_form = "verbatim"\n\n[[domains]]\nname = "d"\npath = "{(tmp_path / "d").as_posix()}"\n', encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load(path)
    assert error.value.problems == [f"{where}: unknown key 'skill_form', which only an entry of [[domains]] reads. "
                                    "Move it below the [[domains]] line of the entry it is for"]


def test_a_misspelt_framework_key_is_a_problem_with_the_nearest_key():
    with pytest.raises(ConfigError) as error:
        load(Path("config.toml"), '[framework]\nglu = "stop"\n')
    assert error.value.problems == ["[framework]: unknown key 'glu', did you mean 'glue'?"]
