# Integrate TASK-064 Valuation Guard Plan

> **For agentic workers:** Execute this plan task-by-task, using the project TDD roles and Kanban rules.

**Goal:** Reconcile and validate the approved matched-LD valuation correction in the scheduled checkout without weakening fail-closed handling or disturbing existing local changes.

**Architecture:** Use portfolio snapshot values as the single valuation representation, aggregating Spot and Earn amounts by underlying asset. Exclude an `LD<asset>` alias only from valuation when positive Earn for `<asset>` exists; retain raw Spot balances for operations and derive executable availability from `Balance.free`. Keep all other positive unpriced holdings fail-closed. Align the stale Context Mode documentation in a separate docs-only card.

**Tech Stack:** Python, `uv`, pytest, SQLite read-only inspection, Windows PowerShell, Git/Kanban.

**Spec:** Approved contract and evidence in `workflow/kanban/03_doing/TASK-064-fail-closed-on-invalid-valuation-prices.md` and prior user decisions recalled in this session.

## Global Constraints

- Preserve all pre-existing changes in `C:\python\binance_dist`; do not edit or remove the untracked root file `=`.
- A positive Spot/Earn balance without a finite, positive price blocks before order/redeem/subscribe planning, including dry-run.
- A matched `LD<asset>` alias is valuation-only normalization and only applies when the underlying Earn balance is positive; unmatched aliases remain subject to the guard.
- `_portfolio_weights_from_performance_snapshot(payload) -> dict[str, float] | None` aggregates Spot and Earn values by asset and returns `None` for incomplete or missing-price snapshots.
- Keep `_init_available_balances(snapshot, full_snapshot, balances)` compatible; executable Spot availability uses only `Balance.free`, never locked/total.
- No live exchange calls, trades, redeem/subscribe, manual scheduled run, Task Scheduler change, or database/log mutation.
- The next natural scheduled run can use code integrated into this checkout; do not claim that its runtime result is verified until a later ordinary audit.

## Review Focus

- Matched alias with positive Earn base and no alias market price: value the base once and do not block.
- Same alias without positive Earn base: keep it as a held Spot asset and fail closed if it is unpriced.
- Positive Earn base without valid underlying price: fail closed even when a matching LD alias exists.
- Invalid quote/target data and zero balances: do not block or permit unsafe planning incorrectly.
- Spot/Earn duplicate assets and locked Spot quantity: aggregate valuation without duplicating holdings; never count locked quantity as executable.
- After-operation refresh failure: persist incomplete after snapshot without implying completed operations were reversed.
- A dry-run final Spot refresh that succeeds but observes a newly held unpriced asset must still feed those refreshed balances to the after-snapshot builder; the resulting snapshot is incomplete and cannot silently reuse the pre-refresh portfolio.

---

### Task 1: Align Context Mode Documentation

**Files:**
- Modify: `AGENTS.md`, `docs/project-continuity.md`, `docs/STATE.md`, `SKILLS.md`, `workflow/kanban/README.md`
- Create/move: `workflow/kanban/05_done/TASK-068-context-mode-2-2-doc-alignment.md`

- [x] Replace obsolete `ctx_execute_file` / `ctx_batch_execute` references with `ctx_execute` (optional `file`) and `ctx_batch`.
- [x] Document current Context Mode tools and distinguish read-only retrieval from mutating `ctx_upgrade` / `ctx_purge`; neither was run.
- [x] Verify searches leave obsolete tool names only in explicit warnings, run `git diff --check`, review exact docs diff, and commit this docs card independently (`ba71d2c`).

### Task 2: Reconcile TASK-064 Under TDD

**Files:**
- Modify: `app.py`, `portfolio.py`, `performance_store.py`, `workflow/kanban/03_doing/TASK-064-fail-closed-on-invalid-valuation-prices.md`
- Tests: existing `tests/test_invalid_valuation_*.py`, `tests/test_performance_integration.py`, and a focused helper test if not already covered.

- [x] Terra/medium test specialist defines/writes tests before production edits, including aggregated weights and fail-closed behavior.
- [x] Integration tests prove matched alias valuation-only behavior, unmatched alias and invalid Earn guards, raw Spot preservation, and free-only executable availability.
- [x] `_init_available_balances` compatibility and free Spot behavior are tested; locked/total amounts are excluded.
- [x] Luna/medium runner completed RED, GREEN and focused regressions; full suite results are recorded in TASK-064.
- [x] Luna/medium implementer reconciled commit `d33a97e` with local changes without overwrite/reset.
- [x] Read-only performance CLI smoke completed; SQLite hash and timestamp remained unchanged; no live calls.
- [x] Independent Terra/medium reviewers completed three bounded review cycles; all Critical/Important findings resolved, final verdict Ready to merge.
- [x] TASK-064 evidence recorded and card committed separately. Backups under `.git/task064-*` retained.

### Review Round 1 Follow-up

- Terra independent review found that `run_rebalance` only updated `latest_balances` after `compute_current_weights` succeeded. A dry-run could therefore discard a successfully observed final Spot refresh when valuation failed and persist stale balances as a simulation snapshot.
- Terra test specialist added `test_dry_run_after_snapshot_uses_refreshed_spot_when_new_price_is_missing`.
- Luna RED: the test fails as intended because after quality is `simulation`, not `incomplete`; fixture executes without error.
- The first fix captured the refreshed balance before validation; round 2 then found failures also needed to propagate to snapshot quality.

### Review Round 2 Follow-up

- Terra review found that exceptions from the final Spot or price refresh were logged but did not alter the after snapshot's initial quality; in dry-run, stale inputs could remain labelled `simulation`.
- Terra added parameterized full-flow cases for a missing final price, final Spot-fetch exception, and final price-fetch exception. RED: **1 passed, 2 failed**; the refresh-exception cases retained `simulation`, not `incomplete`.
- The empty-portfolio dry-run path must remain `final_balances=skipped` and completed.
- Luna now propagates refresh failure as `initial_data_quality="incomplete"`, preserving updated Spot balances. GREEN: parameterized refresh test **3 passed**; focused set including `tests/test_app_adaptive.py` **127 passed, 1 failed**; full suite **487 passed, 1 failed**. Both test commands' only failure was the same pre-existing adaptive overflow fixture exceeding Python's JSON integer digit limit before valuation. `git diff --check` passed.
- Round 3 final independent Terra review: no Critical, Important, or Minor issues; verdict **Ready to merge**. Reviewer statically confirmed updated-balance preservation, explicit incomplete quality on refresh failures, unchanged empty-portfolio dry-run skip, and no claim that completed operations were reversed.

## Integration Boundary

This goal authorizes editing and committing the approved correction in the scheduled checkout after tests and review. It does not authorize manually invoking the trading task, changing its schedule, placing orders, or performing Simple Earn operations. Confirm filesystem/Git state after integration; the next scheduled cycle remains the first runtime observation.
