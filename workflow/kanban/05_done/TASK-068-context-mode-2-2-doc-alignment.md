# TASK-068: Align project guidance with current Context Mode MCP

## Objective

Replace obsolete Context Mode tool names and document safe routing for the current MCP tools.

## Context

Project guidance referred to `ctx_execute_file` and `ctx_batch_execute`. The installed Context Mode Engine exposes `ctx_execute` with an optional `file` field and `ctx_batch`.

## Scope

- Update `AGENTS.md`, `docs/project-continuity.md`, `docs/STATE.md`, `SKILLS.md`, and `workflow/kanban/README.md`.
- Preserve the distinction between read-only retrieval and mutating `ctx_upgrade`/`ctx_purge` operations.
- Do not upgrade the local installation or delete context data.

## Verification

- Compare names and roles with the active MCP tool definitions and [official tool reference](https://contextmode.ai/docs/engine/tools).
- Search canonical project docs for obsolete MCP method names.
- Run `git diff --check` and inspect the exact documentation diff.

## Evidence

- Context Mode Engine `2.2.1` was verified by `ctx_doctor` on 2026-11-21; current hook round-trip, MCP, project, database, and index checks passed. Legacy data/temp artifacts and a prior hook error remain; no cleanup or upgrade was performed.
- Updated canonical guidance to use `ctx_execute`/`file`, `ctx_batch`, `ctx_index`, `ctx_search`, `ctx_resume`, `ctx_stats`, `ctx_doctor`, `ctx_upgrade`, and `ctx_purge`.
- This documentation alignment mirrors the already reviewed and pushed commit `ed02695`.
