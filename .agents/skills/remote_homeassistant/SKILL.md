---
name: remote_homeassistant
description: Working conventions for remote_homeassistant (Home Assistant
  custom integration linking instances over the websocket API). Load
  before any work on this repository: specification location, action
  log, TODO.md and PLAN.md discipline, git through the clone or the
  repository hosting API/connector, issues/work items, and sub-agent
  usage.
---

# Working conventions for remote_homeassistant

Load and follow this file before touching anything in this repository.

## Locations

- Specification (single source of truth): docs/SPECIFICATION.md.
  Never build a feature that is not in it; when the scope changes,
  update it in the same commit as the code, with the FR number in
  the commit message.
- Plan and phasing: PLAN.md, with a short "Done" paragraph appended
  under each item as it is delivered.
- Steps in progress only: TODO.md. Update after each completed step,
  not at the end of the session; purge once done: completed work
  lives in the git history and in the action log. Anything not yet
  actionable goes to the issue tracker, not TODO.
- File manifest: MANIFEST.md at the root, a Markdown table with one
  row per file (backticked path, short description), updated in the
  same commit as any file addition, deletion or move, and excluded
  from any Markdown formatter that reflows tables (the harness parses
  the rows).
- Local tooling: tools/remote_homeassistant_check/harness.py (structural
  checks, stdlib Python only, --selftest built in) and
  scripts/run-tests.sh (staged local mirror of the CI run;
  REQUIREMENTS selects the matrix leg, --struct-only runs the
  host-independent stage alone).
- CI: .github/workflows/ci.yaml (ruff, hassfest, HACS, structural
  harness, tests matrix), release.yaml (version check, notes from
  CHANGELOG.md, tag and publish), weekly.yaml (early warning on the
  newest Home Assistant), ai-analysis.yml (contract followup on
  issues and pull requests).

## Pinned references

- Home Assistant 2024.12.0 oldest (hacs.json), current per the CI
  matrix, newest tracked by the weekly run; Python 3.12 on the
  oldest leg, 3.14 on the current leg.
- ruff 0.17.4; pytest-homeassistant 2026.12.0 with
  requirements_test.txt, pytest-homeassistant-custom-component 0.13.192
  with requirements_test_min.txt.
- Coverage floor 90 percent (pyproject.toml, fail_under); raised as
  the xfail tests get fixed, never lowered.

## Commit discipline

- Factual commit messages. When work happens outside a developer
  clone (agent environment), record it through the repository hosting
  API or connector, and verify the pushed content byte for byte after
  every push (the blob SHA the host reports equals the locally
  computed git blob hash); binary or non-ASCII-heavy files go
  base64-encoded through the API with a post-push equality check.
- Never leave completed work uncommitted "because it is only
  documentation": specification, plan, TODO and code all land in
  commits.
- Build and push in the same turn: when a change involves a build
  (deliverable, pages, any generated artifact), run the build and
  push its output in the same turn as the change itself; never end
  a turn with a built deliverable left unpushed, never push a change
  that leaves the built artifacts stale.

## Repo hygiene (.gitignore)

- Test and cache artifacts are ignored: *.pyc, .venv/, .pytest_cache/,
  __pycache__/, .coverage, coverage.json. The check: the tree stays
  clean after a full local run through scripts/run-tests.sh; an
  untracked residue means the .gitignore entry is missing.

## Action log

- One entry per session (date, actor, goal, actions, files and objects
  touched, decisions, open questions, next step) on the project
  action-log page in the maintainer's private wiki, outside this
  repository. Append only: never rewrite or delete a past entry.
  Update the page at the end of each session, and when a session
  spans phases, after each phase.

## Issues / work items

- Any problem or task not tracked in TODO.md or PLAN.md becomes an
  issue with a short factual title and labels (bug, enhancement,
  home-assistant-latest, question). When picked up, mirror it in
  TODO.md and reference the issue number in commits. A security
  finding is an issue with the security label, never a code comment
  that silently documents a weakness.

## Sub-agents

- Bounded written objectives (files, sections, checks); each sub-agent
  follows these same conventions and the main agent consolidates,
  commits and writes the action log entry; the action log states
  which sub-agent produced what.

## Development constraints (quick reference)

- Integration code lives only under custom_components/remote_homeassistant;
  Home Assistant core is never modified.
- Every user-facing string goes through translations; en.json is the
  basis for the other languages.
- Tokens, addresses and instance IDs never reach logs, diagnostics or
  the tracker; the issue forms warn against pasting them.
- MANIFEST.md is edited in the same commit as any file addition,
  deletion or move; the harness fails the CI lint on drift.
- A version bump in manifest.json lands with its CHANGELOG.md section
  in the same change; the release workflow enforces the pairing at
  tag time.
- ruff rules E9 and F only: errors first, a style pass on old code
  hides them.
- Workflow uses are pinned to commit SHAs, the version in a trailing
  comment; permissions are minimal per workflow.
- New or changed behavior ships with a test that fails without it;
  the coverage floor is 90 and is never lowered.

## Definition of done

- Every rule above holds for this change: SPECIFICATION, PLAN and
  TODO exist and are committed; the pipeline is green end to end
  (ruff, hassfest, HACS, harness, tests at the coverage floor) on
  every run; the work is committed and pushed, TODO purged, the
  action log entry appended; the file manifest matches the tree
  (every added, deleted or moved file has its MANIFEST.md edit in
  the same commit, and the harness passes); and follow-up work is
  in TODO.md, in PLAN.md, or filed as an issue.
- Four verification passes ran with the task, each leaving evidence
  that is a fix or a tracked issue; "it works" alone is never enough:
  - Tests: the new or changed behavior is covered by a test that
    fails without it ("it is not tested"), the full local run
    through scripts/run-tests.sh passes, and the CI tests are green.
  - Failure analysis: the ways the change can go wrong are enumerated
    and examined (edge cases and invalid or hostile input, error and
    partial-failure paths, reconnect and repeated execution, a
    missing or slow remote), and each identified failure mode is
    fixed or tracked as an issue naming the failure it covers ("it
    does not fail safely").
  - Platform validation: the integration passes hassfest and the HACS
    validation, and the pytest suite runs against a real Home
    Assistant test instance, never mocked platform calls ("it does
    not run on the platform").
  - Security audit: what the delivered surface exposes, who may reach
    it, who must not (verified as a failing forbidden case), inputs
    validated, outputs escaped, tokens and addresses redacted
    ("it is not safe").
