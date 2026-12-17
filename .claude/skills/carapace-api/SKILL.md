---
name: carapace-api
description: Inspect and drive a Carapace instance over its REST API from this repo (sessions, history, pending approvals, automations, settings), e.g. to debug what a session did. Defaults to Thies's live instance from the main checkout's .env; also works against a local dev stack.
---

# Carapace API

This is the bundled `carapace-api` skill's `carapace` command, run from this checkout instead of a sandbox. Read
`src/carapace/assets/skills/carapace-api/SKILL.md` and use it as described there, with
`.claude/skills/carapace-api/carapace-api` (from the repository root) in place of `carapace`:

```bash
.claude/skills/carapace-api/carapace-api --help
.claude/skills/carapace-api/carapace-api list-sessions --limit 10
```

Its `## For the sentinel` section does not apply here.

## Which instance

The script reads `CARAPACE_REMOTE_URL` and `CARAPACE_REMOTE_API_KEY` from the main checkout's
`.env` (from a worktree too) and never prints the key. `CARAPACE_URL` and `CARAPACE_API_KEY` in the
environment win over them, e.g. for dev stack N: `http://127.0.0.1:<7501 + 10·N>` and a key from
`POST /api/keys` with that stack's `admin` login (docs/development.md).

The remote is Thies's live instance. Use it only when the request is about it, and ask before any
call that changes something there (sends, creates, updates, deletes, runs). The commands come from
the instance's own OpenAPI schema at `/api/openapi.json`, so an instance older than this skill has
none.
