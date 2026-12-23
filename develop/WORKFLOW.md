# Spec-Driven Development: design → refine → implement → sync

This project uses spec-driven development with AI coding agents. Every change
starts as a written spec, is implemented against that spec milestone by
milestone, and is finally merged into a set of *living specs* that always
describe how the system behaves today. Larger or contested choices are worked
out beforehand in a *design decision*.

The core idea: **separate the record of a change from the description of the
current system.**

- A **change spec** describes one change: why it is needed, what behavior it
  adds, modifies or removes, how it will be built (milestones with checkable
  acceptance criteria), and how implementation went. Once done, it is
  archived and never rewritten, like a commit message.
- A **living spec** describes one capability of the system (auth, billing,
  export, …) as it is *now*. It is updated with every change that affects it,
  so it never drifts from the code.
- A **design decision** records an exploration of competing options with
  their pros and cons, the criteria they were judged by, the chosen option
  and *why*. It can yield one or more change specs. Once accepted it is
  immutable; a later rethink creates a new decision that supersedes it, like
  an Architecture Decision Record (ADR).

Old change specs explain *how we got here*. Living specs tell you *where we
are*. Decisions explain *why we chose this path over others*.

The steps are run with the `spec-driven` Claude Code skill:
`/spec-driven design|refine|implement|sync …`.

---

## Project settings

The skill reads these values; adjust them to this repository.

| Setting | Value |
|---|---|
| Checker | `develop/scripts/check` |
| Default branch | `master` |
| Ticket pattern | always `NO-TICKET` (no issue tracker) |
| Branch name | `<TICKET>-<title>` |
| Merge strategy | merge commit via pull request on Gitea |
| Code index | none |

---

## The loop

```
[design]  →  refine  →  implement (once per milestone)  →  sync
```

`design` is optional. Use it when there are genuinely competing options, the
choice is hard to reverse, or it affects more than one change or capability.
A small change with an obvious approach goes straight to `refine`, and its
*Design* section is enough.

| Step | Reads | Writes | Result |
|------|-------|--------|--------|
| `design` | `develop/VISION.md`, `develop/ROADMAP.md`, `develop/specs/`, `develop/decisions/`, code, `ARCHITECTURE.md` | a file in `develop/decisions/` | An accepted decision with criteria, options (pros/cons), evaluation, decision log and rationale |
| `refine` | `develop/VISION.md`, `develop/ROADMAP.md`, `develop/specs/`, code, `AGENTS.md`, `ARCHITECTURE.md`, active `develop/changes/` | a file in `develop/changes/` | A reviewed change spec: a **Delta** stating exactly which requirements are added, modified or removed, and **milestones** with acceptance criteria |
| `implement` | the change spec, affected living specs, code | code, tests, the change spec (milestone status, checked criteria, implementation details, delta corrections, follow-ups), follow-ups also into *Later* of `develop/ROADMAP.md`, the VERSION files of the scope once the change is complete | One milestone `IMPLEMENTED`; `✅ DONE` after the user confirms |
| `sync` | the change spec, affected living specs, code | `develop/specs/`, `develop/archive/`, `develop/ROADMAP.md`, possibly `README.md` / `ARCHITECTURE.md` / `AGENTS.md` | Living specs reflect the change; change spec moved to `develop/archive/` |

Every step ends with the checker, which validates the format of all specs,
change specs and decisions and their cross-references (see
[Format rules](#format-rules)).

Human review happens at these points:

1. **During `design`:** the session is an interview; the user decides.
2. **After `refine`:** review the Delta and the milestones. "Requirement X
   changes from A to B" is much easier to judge than a full feature
   description.
3. **After each `implement`:** check the milestone (code review, manual
   criteria) and confirm it, which marks it `✅ DONE`.
4. **After `sync`:** review the diff of `develop/specs/`. It should read like
   the Delta you already approved.

`sync` is a separate step on purpose: it runs after code review, abandoned
changes are simply never synced, and when two changes run in parallel, the
second one to sync resolves conflicts against already-updated living specs
(similar to a git rebase).

---

## Directory structure

```
README.md              Humans: what this project is and how to use it
AGENTS.md              Agents: how to work here (short; points to the rest)
CLAUDE.md              Imports AGENTS.md for Claude Code (@AGENTS.md)
ARCHITECTURE.md        Map of modules, how they relate, key invariants

develop/
  WORKFLOW.md          This document
  VISION.md            Problem, goals, non-goals, users, constraints (not a spec; maintained by hand)
  ROADMAP.md           Milestones reached, now, next, later (open work; updated by implement, sync, by hand)
  scripts/check        Format checker

  decisions/           DESIGN DECISIONS: explorations and their outcomes
    PROJ-120.auth-strategy.md
  specs/               LIVING SPECS: current behavior, one file per capability
    auth.md
  changes/             ACTIVE CHANGE SPECS: work in progress
    PROJ-123.mfa.md
    NO-TICKET.csv-export-encoding.md
  archive/             COMPLETED CHANGE SPECS: immutable history
    PROJ-101.refresh-tokens.md
    legacy/            specs from before this workflow (see "Migration")
```

### Names and ids

Change specs and decisions are named **`<TICKET>.<title>.md`**:

- `<TICKET>` is the issue key (pattern in Project settings) or `NO-TICKET`.
  The skill asks for it when creating a new file.
- `<title>` is a short kebab-case title (2–4 words) derived from the goal.
- The file name without `.md` is the document's **id** (`PROJ-123.mfa`), used
  in all references (`decision`, `yields`, `supersedes`, `superseded_by`,
  History entries).
- There is no version suffix. A second round on the same ticket gets a
  distinguishing title, e.g. `PROJ-123.mfa-recovery-codes.md`.
- A decision and the change created from it may share ticket and title; they
  live in different directories.

All paths inside documents (frontmatter `affects`, Delta headings) are
**relative to the repository root**, e.g. `develop/specs/auth.md`.

### `develop/specs/`: living specs

- Organized by **capability**, not by change.
- Focus on the **what**: behavior, rules, contracts that are true right now.
- Contain a little durable **why**: a one-line rationale where a rule would
  otherwise look arbitrary or invite "simplification".
- Contain almost no **how**: no file names, class structures, task lists or
  milestones. Exception: contracts other parts depend on (API shapes, event
  formats, data invariants).
- Have **no frontmatter and no status**. Everything in `develop/specs/` is true
  now. Planned behavior lives only in `develop/changes/` until it is synced.
- Are written **only by `sync`** (or by a human deliberately).

Test for whether something belongs here: *would it still be true and relevant
if the feature were reimplemented from scratch tomorrow?*

### `develop/changes/`: active change specs

- One file per change, with the full story: motivation, scope, delta, design,
  milestones with acceptance criteria, and per milestone the implementation
  details.
- Living documents *while the change is active*: `implement` updates the
  milestone status, checks off criteria, adds implementation details, and
  corrects the Delta if the implementation deviates in behavior.

### `develop/archive/`: completed change specs

- Immutable history. The body is never edited after archiving.
- The frontmatter records when the change was archived (`archived: <date>`).
- The only allowed later edit is the frontmatter field `superseded_by`.
- **Not loaded by default.** Agents consult the archive deliberately: when
  asking *why* something is the way it is, or before reversing an earlier
  decision. Stale specs in an agent's context actively mislead it.

### `develop/decisions/`: design decisions

- One file per decision: context, MoSCoW criteria, the options considered
  with pros and cons (including rejected ones), an evaluation, a dated
  decision log, the decision with its reasoning, and consequences.
- Working documents while `exploring`; the raw conversation is not stored,
  it is condensed into the document.
- **Immutable** once `accepted` or `rejected`. Only frontmatter metadata may
  change afterwards (`yields`, `superseded_by`, `status: superseded`).
- **Not archived** after implementation: an accepted decision stays relevant
  as long as the system follows it.
- Link both ways: a decision lists the change specs it `yields`; each change
  spec names its `decision`. Living specs may point to a decision in a
  rationale line (`**Rationale:** see PROJ-120.auth-strategy`).
- **Not loaded by default.** Read one when it is referenced, or before
  proposing something that might contradict it.

A rejected decision (all options turned down, or the problem dropped) is kept
too: it documents that the question was considered.

### `README.md`, `AGENTS.md`, `ARCHITECTURE.md`, `VISION.md`, `ROADMAP.md`

| File | Audience | Content | Not this |
|------|----------|---------|----------|
| `README.md` | Humans | What the project is, install, run, use, how to develop | Detailed behavior rules |
| `AGENTS.md` | Agents, every session | Commands, conventions, guardrails, pointers to `develop/specs/` and `ARCHITECTURE.md` | Architecture or behavior details (loaded every time, keep it short) |
| `ARCHITECTURE.md` | Humans and agents | Map of modules, how they relate, key invariants | Feature behavior, change history |
| `develop/VISION.md` | Humans and agents, during `design` and `refine` | Problem, idea, goals, non-goals, users, constraints | Roadmap, current behavior |
| `develop/ROADMAP.md` | Humans and agents; updated by `implement` and `sync` | Milestones reached, now, next, later (one entry per open item with its source) | Product context, current behavior |
| `develop/specs/*.md` | Humans and agents, per task | Current behavior per capability | Implementation details |

`sync` checks whether a change affects any of these and proposes minimal
updates.

---

## File formats

Common conventions:
- Headings with an id read `<ID>: <Title>`: `### AUTH-001: Password login`,
  `### A: Session cookies`, `### M1: Enrollment (Status: PENDING)`.
- Labels are bold with the colon inside the markers, alone on their line or
  starting it: `**Scenarios:**`, `**Rationale:** …`, `**Before:**`,
  `**After:**`, `**Reason:** …`, `**Acceptance Criteria:**`,
  `**Implementation Details:**`, `**Pros:**`, `**Cons:**`,
  `**Rejected:** …`, `**Chosen:** …`.

### Living spec (`develop/specs/<capability>.md`)

```markdown
# Authentication

## Purpose
How users prove their identity and how sessions are maintained.

## Requirements

### AUTH-001: Password login
A user can log in with email and password. After 5 failed attempts within
15 minutes, further attempts for that account are rejected for 15 minutes.
**Rationale:** limits online password guessing without permanent lockout.

**Scenarios:**
- Given 5 failed attempts in the last 15 minutes
  When the user submits correct credentials
  Then the login is rejected with "temporarily locked"

## History
- PROJ-101.refresh-tokens: Refresh tokens (AUTH-002)
```

Conventions:
- Requirement IDs (`AUTH-001`) are stable and never reused, even after removal.
- Requirements are statements of current truth, not goals ("A user can…",
  not "Users should be able to…").
- Scenarios are concrete and testable; they are what `implement` tests against.
- `History` lists which archived changes shaped the spec.

### Change spec (`develop/changes/<TICKET>.<title>.md`)

```markdown
---
ticket: PROJ-123         # issue key or NO-TICKET; equals the file name's ticket
title: Multi-factor authentication
status: draft            # draft | approved | in-progress | implemented | abandoned
scope: app               # one of the scopes in "Scope, tests and versioning"
decision: PROJ-120.auth-strategy   # optional: the decision this change implements
affects: [develop/specs/auth.md]
supersedes: []           # archived change ids whose decisions this replaces
created: 2026-11-14
---

# Multi-factor authentication

## Motivation
Why this change, why now.

## Scope
In scope: …
Out of scope: …

## Delta

### develop/specs/auth.md

#### ADDED

##### AUTH-003: TOTP second factor
Users can enable a TOTP second factor. When enabled, login requires a valid
code after the password step.

**Scenarios:**
- Given MFA is enabled
  When the user submits a correct password but no code
  Then no session is created

#### MODIFIED

##### AUTH-001: Password login
**Before:**
<exact current text of AUTH-001 from develop/specs/auth.md, scenarios included>

**After:**
<full new text, scenarios included>

#### REMOVED

##### AUTH-002: Session tokens
**Reason:** …

## Design
Approach, components touched, trade-offs considered. If a decision exists:
"Follows PROJ-120.auth-strategy", a short "Alternatives considered" paragraph
(rejected options, one line each), plus only what is specific to this change.

## Milestones

### M1: Enrollment (Status: PENDING)
Optional description of the step.

**Acceptance Criteria:**
- [ ] AUTH-003: enabling MFA stores a TOTP secret; covered by a test that fails without the change
- [ ] Enrollment screen shows the QR code (manual)

## Follow-ups
Things discovered that are out of scope (each also an entry of *Later* in
`develop/ROADMAP.md`).

## Open questions
```

The **Delta** is the only section `sync` merges into living specs. If a
capability has no living spec yet, the Delta uses a
`### develop/specs/<capability>.md (NEW SPEC)` section with `#### Purpose` and
`#### ADDED`. A pure refactor has no Delta: write exactly
`None — no behavior change.` as the Delta's text, and `affects: []`.

#### Milestones

A milestone is one independently verifiable step that ends in a testable
state and is reviewed on its own. `implement` handles **one milestone per
run**.

- Heading: `### M<id>: <Title> (Status: <STATE>)`. IDs are `M1`, `M2`, …,
  optionally with a suffix when a milestone is split into parts that land
  separately (`M2a`, `M2b`, `M2-tooltips`). Don't invent splits nobody asked
  for. Outside the change spec, write `PROJ-123.mfa M2`.
- Optional description, then `**Acceptance Criteria:**` with checkbox lines
  only (`- [ ] …`, indented continuation lines allowed).
- `**Implementation Details:**` is added by `implement` after the criteria,
  never during refinement: deviations, notable choices, tests added or
  updated, test totals.
- No further headings inside a milestone.

Acceptance criteria are verifiable by the agent: preferably by an automated
test that fails without the change, otherwise by something it can run or
inspect. Criteria only a human can judge end with `(manual)`. Criteria
reference the Delta's requirement IDs they cover; every ADDED/MODIFIED/REMOVED
requirement is traceable to at least one criterion. Passing the tests of the
change's scope is implied for every milestone and needs no criterion.

Milestone states:

```
PENDING → IMPLEMENTING → IMPLEMENTED → ✅ DONE
                       ↘ PARTIALLY_DONE
off the path: SKIPPED (decided against), POSTPONED (deferred)
```

- `IMPLEMENTING`: work started, not finished (a killed session leaves a record).
- `IMPLEMENTED`: code done, criteria verified, Implementation Details
  written, not yet confirmed by the user.
- `✅ DONE`: reviewed and confirmed by the user. Only the user's explicit
  confirmation moves a milestone here.
- `PARTIALLY_DONE`: some but not all criteria met.

Checkboxes agree with the state: `IMPLEMENTED` and `✅ DONE` have all boxes
`[x]`; `PARTIALLY_DONE` may mix; all other states have all boxes `[ ]`.

The change status follows its milestones: `draft`/`approved` → all
milestones `PENDING`; `implement` sets `in-progress` when it starts the first
milestone, and `implemented` once every milestone is `✅ DONE` or `SKIPPED`.

### Design decision (`develop/decisions/<TICKET>.<title>.md`)

```markdown
---
ticket: PROJ-120
title: Authentication strategy for mobile clients
status: exploring    # exploring | accepted | rejected | superseded
supersedes: []       # earlier decision ids this replaces
superseded_by:
yields: []           # change ids created from this decision
created: 2026-11-14
decided:
---

# Authentication strategy for mobile clients

## Context
The problem, its scope, and the facts that limit the options, each with its
source when it came from a person: "Configs may be tracked in this repo (user, 2026-11-14)."

## Criteria
- MUST: works without a network connection for 24 hours
- SHOULD: low implementation effort
- COULD: reuses the existing session store
- WON'T: single sign-on with third parties

## Options

### A: Session cookies
Sketch.

**Pros:**
- simple, no new dependencies

**Cons:**
- fails the offline MUST

**Rejected:** fails "works offline".

### B: JWT access tokens + rotating refresh tokens
Sketch.

**Pros:**
- works offline within the token lifetime

**Cons:**
- more effort: rotation and reuse detection

## Evaluation
MUSTs as pass/fail, SHOULD/COULD compared (a table when there are 3+ options
or criteria).

## Open questions

## Decision log
- 2026-11-14: User: offline use for 24 hours is mandatory → A fails a MUST.

## Decision
**Chosen:** B. Why, referring to the criteria, and why the strongest
alternative lost.

## Consequences
What follows: positive, negative, accepted risks, follow-up work.

## Resulting changes
- PROJ-123.mfa: Refresh tokens for mobile login
```

### Status lifecycles

Change specs:
```
draft → approved → in-progress → implemented → archived
   \________________________________________→ abandoned (archived without merge)
```

Design decisions:
```
exploring → accepted → (later) superseded
         \→ rejected
```

---

## Scope, tests and versioning

Every change spec names its `scope` in the frontmatter. The checker accepts
exactly the scopes listed in the first column of this table.

| `scope` | Changes | Tests implied for every milestone | VERSION bump when complete |
|---|---|---|---|
| `python` | `server/`, `client/` (CLI, ingestion, legacy web UI), `core/` | `./run_tests.sh` | `VERSION` |
| `web` | the Next.js client in `client/npm/web-next/` | `npm test` and `npm run lint` in `client/npm/web-next/` | `VERSION` |
| `all` | both of the above | all of the above | `VERSION` |
| `none` | no code (e.g. `develop/`, CI, docs) | the checker | none |

`VERSION` holds `MAJOR.MINOR`; `implement` bumps MINOR once per completed
change, in a commit of its own (`bumped version to 0.2 (<change id>)`).
MAJOR is raised by hand only.

`refine` derives the scope from what the milestones touch and asks if that
is unclear.

---

## Git workflow

- One branch per change (name in Project settings), created from an
  up-to-date default branch. Never commit on the default branch directly.
- A design session gets a branch of its own when it is not followed directly
  by the refinement of a change.
- `design` and `refine` commit only after the user agrees with the document.
  `implement` commits when a milestone is implemented and verified; `sync`
  commits the archive move and the living spec updates.
- Commit messages are short, lowercase, prefixed with the ticket unless it
  is `NO-TICKET`; mention the milestone where there is one:
  `PROJ-123: refined spec`, `PROJ-123: added totp enrollment (M1)`,
  `PROJ-123: synced specs (AUTH-001, AUTH-003)`.
- Push the branch and open a pull request when a milestone is ready for
  review. `sync` runs on the same branch **before** the merge, so the merge
  carries code, living specs and archive together.
- After the merge: switch to the default branch, `git pull --ff-only`, delete
  the merged branch.

---

## Format rules

The checker (`develop/scripts/check [--strict]`) enforces the following.
Errors fail the check; warnings are reported but pass (`--strict` makes them
fail too).

### General

- Only `.md` files in `develop/{specs,changes,archive,decisions}/`; the only
  allowed subdirectory is `develop/archive/legacy/`. `.gitkeep` is ignored.
- Exactly one `# ` title heading, as the first line after the frontmatter.
  In change specs and decisions it equals the frontmatter `title`.
- The `## ` sections are exactly the ones listed below, in that order, even
  when empty. Fenced code blocks are ignored when looking for headings.
- Frontmatter is a flat subset of YAML: `key: value`, `key: [a, b]` (inline
  lists only), empty values, and `# comments` after whitespace. Unknown keys
  are warnings.
- Dates are `YYYY-MM-DD`. HTML comments are ignored when checking whether a
  section is empty.

### Living specs

- File name `<capability>.md`, kebab-case. **No frontmatter.**
- Sections: `Purpose`, `Requirements`, `History`. `Purpose` is not empty.
- `Requirements` contains only `### PREFIX-NNN: Title` headings (`PREFIX` in
  capitals, `NNN` three digits). All requirements in a spec share one prefix;
  a prefix belongs to exactly one spec. IDs are unique.
- Each requirement has text and should end with a `**Scenarios:**` block
  (warning if missing) containing only `- Given …` items with indented
  `When …` and `Then …` lines (`And …` allowed).
- `History` entries read `- <change-id>: <title> (<IDs>)`; the change id must
  exist in `develop/archive/`.
- A requirement ID removed by an archived change must not appear again.

### Change specs

- File name `<TICKET>.<title>.md`; frontmatter `ticket` equals `<TICKET>`.
  Ids are unique across `changes/`, `archive/` and `archive/legacy/`.
- Frontmatter keys: `ticket`, `title`, `status`, `scope`, `affects` (list),
  `supersedes` (list), `created`; optional `decision`; in `archive/`
  additionally `archived` (required) and `superseded_by`.
- `status` in `changes/`: `draft | approved | in-progress | implemented |
  abandoned`; in `archive/`: `archived | abandoned`.
- Sections: `Motivation`, `Scope`, `Delta`, `Design`, `Milestones`,
  `Follow-ups`, `Open questions`. `Motivation` and `Scope` are not empty.
- `Delta` is either the line `None — no behavior change.` or a list of
  `### develop/specs/<capability>.md` sections (optionally ` (NEW SPEC)`),
  containing in this order and at most once each: `#### ADDED`,
  `#### MODIFIED`, `#### REMOVED` (NEW SPEC: `#### Purpose`, `#### ADDED`).
  Entries are `##### PREFIX-NNN: Title`: ADDED with text (ideally
  scenarios), MODIFIED with non-empty `**Before:**` then `**After:**`,
  REMOVED with a `**Reason:** …` line.
- `affects` lists exactly the spec files of the Delta (`[]` if none).
- `Milestones` holds only `### M<id>: Title (Status: <STATE>)`, at least one,
  IDs unique; each with `**Acceptance Criteria:**` (checkbox lines only) and
  an optional `**Implementation Details:**`, required for `IMPLEMENTED`,
  `✅ DONE` and `PARTIALLY_DONE`. Checkboxes agree with the state.
- Change status vs. milestones as described under Milestones.
- `decision` must exist and list this change in `yields`; `supersedes`
  entries must exist in the archive and, once archived, point back via
  `superseded_by`.
- Against the current living specs: MODIFIED/REMOVED IDs exist; ADDED IDs are
  free, not retired, not added by another active change, and use the spec's
  prefix. Warnings: a `**Before:**` that differs from the current requirement
  text, and a Delta requirement ID that no acceptance criterion mentions.
- `archive/legacy/` files may have any name and only need frontmatter
  `title` and `status` (`implemented | partially-superseded | superseded`).

### Design decisions

- File name `<TICKET>.<title>.md`; frontmatter keys (all required, may be
  empty where noted): `ticket`, `title`, `status`, `supersedes` (list),
  `superseded_by`, `yields` (list), `created`, `decided`.
- `decided` is empty while `exploring`; `superseded_by` is set iff
  `status: superseded`.
- Sections: `Context`, `Criteria`, `Options`, `Evaluation`, `Open questions`,
  `Decision log`, `Decision`, `Consequences`, `Resulting changes`.
- `Criteria`: only `- MUST|SHOULD|COULD|WON'T: …` lines, at least one MUST or
  SHOULD. `Options`: only `### A: Title`, each with `**Pros:**` and
  `**Cons:**`. `Decision log`: only `- YYYY-MM-DD: …`.
- `accepted`: at least two options, exactly one `**Chosen:** <letter>`,
  every other option `**Rejected:** …`; `Evaluation`, `Consequences`,
  `Resulting changes` not empty. `rejected`: no `**Chosen:**`, every option
  rejected.
- Links are symmetric: `supersedes` ↔ `superseded_by`, `yields` ↔ the
  change's `decision`. Only accepted (or superseded) decisions yield changes.

---

## Rules of thumb

- **Specs describe the what. Code is the how. Change specs hold the story.
  Decisions hold the why-this-and-not-that.**
- Don't relitigate accepted decisions inside a change spec; run `design` to
  supersede one.
- `develop/specs/` is written only by `sync`. `develop/archive/` bodies are
  never rewritten.
- If implementation deviates in *behavior*, update the Delta before finishing.
- A milestone is `✅ DONE` only after the user says so.
- Never weaken, skip or delete a failing test to get green.
- Keep living specs lean; living specs that absorb implementation details
  drift.
- Never skip `sync`. An unsynced change means the living specs are already
  wrong.
- Run the checker after every edit in `develop/`.

---

## Migration of legacy specs

1. **Archive them.** Move existing specs/plans to `develop/archive/legacy/`
   and add frontmatter with `title`, `status: implemented |
   partially-superseded | superseded` and, where known, `ticket`.
2. **Derive living specs per capability** from the *current code*; use old
   specs only for intent and rationale. Where code and old specs disagree,
   the code is the truth unless you decide it's a bug.
3. **Sort `AGENTS.md`.** Behavior → `develop/specs/`, structure →
   `ARCHITECTURE.md`, working instructions stay in `AGENTS.md`.

You don't have to migrate everything up front: when `refine` finds no living
spec for a capability, it proposes one as a `NEW SPEC` in the Delta, derived
from the current code.

---

## In this repo

- `server`, `client` and `core` share one pytest suite in `tests/`
  (`./run_tests.sh unit|integration|all`, run from the repo root; it sets
  `PYTHONPATH=server:client:core`). New tests go there, named
  `tests/test_<area>.py`.
- `core/loseme_core` is the contract between server and client (IDs, models,
  scopes, path translation). A change to it is scope `python`; if the
  Next.js client consumes the changed API shape too, use `all`.
- The server HTTP API is the contract between the server and both clients.
  Requirements about it name the route and the request/response shape.
- Verifiable criteria: prefer a pytest that fails without the change; for UI
  behavior a vitest in `client/npm/web-next`, or a manual step marked
  `(manual)`.
- Secrets never go into the repo: `scripts/check_secrets.sh` runs as a
  pre-commit hook (`git config core.hooksPath .githooks`) and in CI.
