# AGENTS.md

LoSeMe is a local semantic search engine: `server/` (FastAPI, Qdrant,
SQLite), `client/` (CLI, ingestion sources, legacy web UI),
`client/npm/web-next/` (Next.js client), `core/` (shared `loseme_core`
package). Overview and setup: `README.md`.

## Commands

- Python tests: `./run_tests.sh [unit|integration|coverage]` (from the repo root)
- Next.js client: `npm test`, `npm run lint` in `client/npm/web-next/`
- Spec checker: `develop/scripts/check`
- Secret check: `scripts/check_secrets.sh --staged`; enable the hook once per
  clone with `git config core.hooksPath .githooks`

## Spec-driven workflow

All work follows `develop/WORKFLOW.md` (skill: `/spec-driven`).

- No behavior change without a change spec in `develop/changes/`.
- `develop/specs/` is changed only by `sync`.
- Never mark a milestone `✅ DONE` without the user's confirmation.
- Never weaken, skip or delete a failing test to get green.
- Never rewrite archived change specs or accepted decisions.
- Run the checker after every edit in `develop/`.

## Guardrails

- Never commit `.env*` files or API keys; only `*.example` templates.
- Commit messages carry no `Co-Authored-By` trailer.
