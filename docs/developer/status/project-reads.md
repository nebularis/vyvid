<!-- SPDX-License-Identifier: MIT -->

# Status: project-reads

**Status:** built 2026-11-08, released as 0.2.20 awaiting the maintainer's tag
**Plan:** [project-reads](../plans/project-reads.md)

## Board

| Slice | Deliverable | State | Blocked on |
|---|---|---|---|
| RD-1 | the `reads` configuration and the visibility guard | built 2026-11-08 | |
| RD-2 | the snapshot of a pinned commit | built 2026-11-08 | |
| RD-3 | the read scope in the stack and the index | built 2026-11-08 | |
| RD-4 | `vyd reads status`, `pin` and `review` | built 2026-11-08 | |
| RD-5 | the guide, the sketch note and the release | built 2026-11-08 | |

## History

- 2026-11-08: the unit created on `reads-between-projects`, from `main` at `59bf573`, at the maintainer's request and with the work authorised in this checkout until the patch is done. The branch is for a private project to read LATTICE. RD-Q1 to RD-Q5 answered the same day. RD-1 marked building before any edit.
- 2026-11-08: the plan revised at the maintainer's word. Skills and recipes come by name under review at the pin (RD-P1, RD-Q5), the code that runs over a read is the reader's own (RD-P6, RD-Q2), BL-6 taken into the unit and BL-5 superseded by an extension domain for derived knowledge such as quanta. The maintainer authorised the unit through RD-5 on this branch, with a push, and a branch in the downstream project.
- 2026-11-08: RD-1 built. `reads` with allow-lists, the user's `reviewed_reads`, the guard in loading and in `--scope`, and the display in `vyd context`, with 9 tests in `tests/test_reads.py` and the whole suite passing. RD-2 marked building.
- 2026-11-08: RD-2 and RD-3 built together, since the snapshot is only tested through the stack. `reads.py` extracts the pinned commit with `git archive` into the base store by name and commit, with a record of its tree, and cuts the snapshot's `vyvid.toml` to knowledge. The read sits between the domains and the project, `built-for` names `name@commit`, a reviewed read brings the recipes and skills it is told to, a skill is composed under the read's own prefix, `(drop)` removes a section, and a read names which of the reader's domains run their extractors over it. 21 tests in `tests/test_reads.py`, the whole suite passing. RD-4 marked building.
- 2026-11-08: RD-4 and RD-5 built. `vyd reads status`, `pin` and `review`, with 26 tests in `tests/test_reads.py` and the whole suite passing. The guide section, CAP-30, SEC-38, the sketch note and the version 0.2.20. The tag `v0.2.20` and the push to `main` are the maintainer's.
- 2026-12-03: `vyd cloud script --project NAME=REMOTE[=~/PATH]` declares a project that another project reads, so a cloud session resolves `[project.reads.<name>]` with nobody at a terminal. The script clones the https remote in full, and the cloud configuration gains a `[[projects]]` entry of a name and a code folder, with no trust. Checked first with a real `vyd`: such an entry coexists with a reader trusted only through `trusted_repositories`, and the read project's own untrusted `vyvid.toml` stays knowledge alone when it is also a configured project, since its glue recipe and command extractor ran nowhere. A pin the clone lacks is now fetched from the clone's `origin` by hash, once, with a note, or refused with the reason (SEC-40). `--reviewed` was not built, since it records a person's review and is for the person to write by hand.
- 2026-12-04: `vyd cloud script --reviewed READER:NAME=COMMIT` records a review of a read for the reader the cloud session checks out, since a record of a review lives in the user's own configuration and needs a code folder that the script finds when it runs. It needs a person at a terminal, the output says the person generating the script is the reviewer, and a pin that moves lapses it (SEC-41). Checked in a clean home with the real obrys and LATTICE: the read stood as reviewed at its pin.
- 2026-12-04: the maintainer did not accept the fetch of a missing pin as released in 0.2.38, and three changes follow. The fetch moved to `src/vyvid/fetch.py` and remembers failure across commands, per clone, in the state folder: the limit of an attempt halves from 60 s to 1 s, the wait doubles from 60 s to an hour, nothing is tried inside the wait, and a success, a moved pin or a moved origin clears it. `vyd reads fetch <name>` forces one attempt and `vyd reads status` shows the count and the next attempt. A read fetches by itself only where `[framework] fetch_reads = true`, which is off by default and which `vyd cloud script --project` writes on for the cloud (SEC-42). An unknown key in a `[[projects]]` entry of the user's configuration is refused with the entry, the key and the nearest known key, since a misspelt `code` or `domains` read as a project that is not configured.
