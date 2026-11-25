# TASK-064: Fail closed on invalid valuation prices

## Objective

Prevent a zero, negative, missing, or non-finite price for a positive Spot/Earn balance from being treated as a valid portfolio valuation or from producing an order plan.

## Context

The 7-day performance report was `incomplete` with null deltas even though its boundary snapshots were labelled `complete`. Read-only inspection found a zero market price associated with a positive Earn balance: `performance_store.py` accepted zero (`>= 0`), and `portfolio.py` used it as a zero-value position. The report's comparison rejects a zero start price, so its null deltas are the correct protective behavior; the snapshot/weighting validation is inconsistent.

## Approved Safety Contract

- A non-quote price is valid only if finite and greater than zero.
- Treat missing, zero, negative, NaN, and infinite prices as unavailable for positive held Spot/Earn balances.
- Block the run before order, Earn redeem, or Earn subscribe planning when any such held balance is unpriced; apply equally to dry-run.
- Do not block on zero-balance assets or unused symbols. Validate target prices before any corresponding order could be planned.
- An `LD<asset>` Spot alias with no valid alias price is ignored for valuation only when a positive Simple Earn balance for `<asset>` exists; continue validating the underlying Earn asset price. Do not strip unmatched `LD` balances or alter the raw Spot balances used for execution/redeem.
- `_portfolio_weights_from_performance_snapshot(payload)` returns aggregated `dict[str, float] | None`: combine Spot and Earn `asset_values` for the same asset; return `None` for incomplete quality or missing-price coverage.
- Preserve `_init_available_balances(snapshot, full_snapshot, balances)` call compatibility; executable Spot availability is derived from `Balance.free`, not locked or total quantity.
- Persist affected snapshots as `incomplete`, even if the caller requested `complete`.
- If an after-operation refresh is invalid, preserve records of already completed operations and mark the after snapshot incomplete; do not imply reversal.
- Do not change strategy parameters, targets, schedule, historical logs, or existing SQLite data.

## Scope

- `performance_store.py`: price normalization and snapshot data quality.
- `portfolio.py`: reject invalid prices instead of silently omitting/zero-valuing held positions.
- `app.py`: fail closed and audit safely before planning; preserve incomplete after-snapshot handling.
- Focused regression tests for snapshot, portfolio, report, and app paths.
- Implementation plan: `docs/superpowers/plans/2026-11-25-integrate-valuation-guard.md`.

## TDD Contract

- Test author: clean-context `gpt-6.1-terra`/medium specialist writes tests before production changes.
- Test runner/implementer: `gpt-6-luna`/medium runs RED, implements minimal changes, then GREEN and regression.
- Independent reviewer: `gpt-6.1-terra`/medium with `superpowers:requesting-code-review`; reviewer must not be the test author or implementer.
- RED must prove zero can currently pass as complete/zero-valued and invalid held prices do not yet reliably block order planning.
- Cover both Spot and Earn, finite positive and quote-price success cases, missing/zero/negative/NaN/infinity, before/after snapshot quality, and no order/redeem/subscribe side effects in scheduled and dry-run paths.
- Tests must use fakes/mocks only; no live API calls.

## Verification

- Focused: specialist to select exact test paths before implementation; expected to include `tests/test_performance_store.py`, `tests/test_performance.py`, and app/integration tests.
- Full regression: `uv run pytest`.
- Read-only smoke: `uv run python app.py performance --days 30 --json`.
- `git diff --check`; inspect final diff, repository status, and SQLite/log file hashes for unintended changes.

## Risks

- Fail-closed behavior may skip scheduled runs while any positive holding is unpriceable; this is the approved trade-off to avoid distorted allocation decisions.
- Existing historical snapshots remain unchanged, so the 7-day horizon may remain incomplete until both selected endpoints have valid valuation data or fall outside that horizon.
- Do not infer realized profit/loss from shadow simulations or incomplete flow-adjusted reporting.

## Progress

- [x] Root cause investigated read-only; no project files or account data changed.
- [x] User approved fail-closed behavior, including dry-run.
- [x] Terra test contract/tests and RED evidence.
- [x] Luna implementation and regression results (including review-round refresh-failure tests; see evidence below).
- [x] Independent Terra review completed in three bounded cycles; final verdict Ready to merge, no Critical/Important/Minor findings.
- [x] Move to `05_done` and commit with evidence.

### Approved reconciliation Goal (2026-11-25)

- User approved integrating the matched-LD fail-closed correction in the scheduled checkout. No scheduler invocation/configuration change or live exchange operation is authorized or performed.
- Pre-change rollback point: `.git/task064-pre-goal-20261125-1906`; SHA-256 verified before edits. Preserve until integration verification.
- The approved contract now explicitly requires matched `LD<asset>` aliases to be excluded only from valuation when positive Earn for the underlying asset exists; raw Spot remains intact and executable balances use only `Balance.free`.
- Terra test specialist updated the planning-path fake client with synthetic `TESTUSDQ` symbol filters. No tests were run by the test author.
- Luna RED before implementation: 14 failed, 80 passed, exposing missing aggregated-weight helper, incorrect availability source, matched alias guard, and incomplete after-snapshot handling.
- Luna GREEN after reconciliation: `uv run pytest tests/test_invalid_valuation_guard.py tests/test_invalid_valuation_review.py tests/test_invalid_valuation_after_ld.py -q` -> 94 passed, with no deselected tests.
- Full regression: `uv run pytest` -> 484 passed, 1 failed in 45.05s. Sole failure remains `tests/test_app_adaptive.py::test_rebalance_fails_closed_when_required_macro_source_is_untrusted[overflow]`: the existing 10,000-digit integer fixture exceeds Python's 4,300-digit JSON conversion limit during prompt construction, before valuation code. This is the same unrelated baseline failure documented above.
- Read-only `uv run python app.py performance --days 30 --json`: exit 0; 24h/7d `no_data`; 30d `ok` with flow coverage `insufficient` and no Modified Dietz. `state/performance.db` SHA-256 and last-write time were unchanged.
- `git diff --check` and independent Terra review remain gates before completion/commit.

### Review Round 1 Fix and Verification (2026-11-25)

- Terra reviewer finding: in `run_rebalance`, the final Spot refresh was assigned to `latest_balances` only after price fetching and valuation succeeded. A dry-run with a newly observed positive but unpriced balance could therefore persist stale pre-refresh balances as a `simulation` after snapshot.
- Coordinator verified the finding in the current code and added a rollback point at `.git/task064-review-round1-20261125` (SHA-256 verified copies of `app.py` and `tests/test_invalid_valuation_after_ld.py`).
- Terra test specialist added `test_dry_run_after_snapshot_uses_refreshed_spot_when_new_price_is_missing`; RED confirmed the old path persisted `simulation` instead of `incomplete` and omitted the refreshed balance. No fixture error.
- Luna moved `latest_balances = final_balances` immediately after successful Spot fetch, before subsequent price/weight validation.
- GREEN: new regression test **1 passed**; focused TASK-064 suite **95 passed**; full `uv run pytest` **485 passed, 1 failed**. Sole failure is the unchanged, unrelated macro-overflow JSON conversion case (10,000-digit fixture exceeds the 4,300-digit limit before valuation). `git diff --check` passed.
- Round 2 independent Terra review found refresh failures still needed to propagate to after-snapshot quality; see follow-up below.

### Review Round 2 Follow-up

- Terra reviewer found the after snapshot also remained `simulation` when final Spot or price refresh raised and stale inputs remained in memory.
- Terra specialist added parameterized full-flow RED coverage: `missing_price`, `spot_fetch`, and `price_fetch`. Luna RED: **1 passed, 2 failed**; the two refresh-exception cases persisted `simulation`, with no fixture errors.
- Preserve the intentional dry-run empty-portfolio behavior (`final_balances=skipped`, run completed); only actual refresh/valuation errors should force after quality to `incomplete`.
- Luna implemented explicit refresh-quality propagation while preserving updated balances. The three-case parameterized test now passes; see round 3 review below.

### Review Round 3 and Final Verification (2026-11-25)

- Luna implementation: final Spot/price/valuation refresh exceptions propagate `initial_data_quality="incomplete"` to after-snapshot construction. Refreshed balances are retained before validation. The existing empty-portfolio dry-run case remains skipped/completed.
- RED: parameterized after-refresh test **1 passed, 2 failed** before the quality propagation; the failures were Spot and price refresh exceptions.
- GREEN: parameterized refresh test **3 passed**.
- Focused: `uv run pytest tests/test_invalid_valuation_guard.py tests/test_invalid_valuation_review.py tests/test_invalid_valuation_after_ld.py tests/test_app_adaptive.py -q` -> **127 passed, 1 failed**.
- Full: `uv run pytest` -> **487 passed, 1 failed**. The only failure is `tests/test_app_adaptive.py::test_rebalance_fails_closed_when_required_macro_source_is_untrusted[overflow]`: the 10,000-digit synthetic macro integer exceeds Python's 4,300-digit JSON conversion limit during prompt construction, before valuation. This is the same unrelated baseline failure documented above.
- Independent Terra/medium round 3 review: **Ready to merge**, no Critical/Important/Minor findings. Reviewer confirmed the refreshed-balance and incomplete-quality paths, no rollback implication, and preservation of the empty-portfolio dry-run skip.
- Final read-only smoke `uv run python app.py performance --days 30 --json`: exit 0; 24h/7d no data, 30d flow coverage insufficient and no Modified Dietz. `state/performance.db` hash and last-write time unchanged.
- `git diff --check` passed. No Scheduler invocation, live exchange request, order, redeem, subscribe, or database mutation occurred.

### Execution evidence (2026-11-05)

- Test-author subagent supplied `tests/test_invalid_valuation_guard.py`; the execution environment did not expose the selected model/reasoning metadata, so Terra attribution is not independently verifiable here.
- RED command `uv run pytest tests/test_invalid_valuation_guard.py -q`: 31 failed, 39 passed. Failures exposed zero/non-finite valuation acceptance, missing-price weight omissions, and lack of an early run guard.
- Implemented finite-positive price handling in snapshot construction, portfolio weighting, target-order construction, and rebalance pre-planning. Invalid held-price runs now persist an incomplete `before` snapshot and emit a sanitized `valuation_guard` failure; after-refresh invalid prices keep the `after` snapshot incomplete and explicitly preserve completed-operation semantics.
- Focused regression command `uv run pytest tests/test_invalid_valuation_guard.py tests/test_portfolio.py tests/test_performance_store.py tests/test_performance_integration.py -q`: 100 passed.
- Full `uv run pytest`: 460 passed, 1 failed. The sole failure is `tests/test_app_adaptive.py::test_rebalance_fails_closed_when_required_macro_source_is_untrusted[overflow]`, reproduced independently; it fails while JSON-serializing the fixture's 10,000-digit macro integer, before the valuation guard. It is unrelated to this patch and remains unresolved.
- Read-only `uv run python app.py performance --days 30 --json`: 7d is `incomplete` with null observed/hold deltas; 24h and 30d report `flow_coverage_status=insufficient`, so no flow-adjusted result is available.
- `git diff --check` passed. No live exchange calls, trades, Earn operations, historical log edits, or SQLite writes were performed. The pre-existing untracked `=` file was left untouched.
- The current tool session cannot select or verify `gpt-6-luna`/medium, nor dispatch the independent `gpt-6.1-terra`/medium reviewer. Keep the card in `03_doing`; obtain that review before moving it or committing.

### Independent review follow-up (2026-11-05)

- Terra review identified that the first guard ran before `auditor.start_run`, that a second price fetch could invalidate a holding before snapshot persistence, and that matched LD Spot aliases remain in strategy balances even though the performance snapshot reconciles them with Earn.
- Terra test specialist added `tests/test_invalid_valuation_review.py`. RED: `uv run pytest tests/test_invalid_valuation_review.py -q` produced 3 failures and 1 pass, reproducing audit-ID overwrite and missing incomplete snapshots after later Spot/Earn price invalidation.
- Moved the first valuation guard after adaptive resolution and `start_run`, preserving the effective-profile/config audit. Added a second guard immediately after the later price fetch and before weight/order planning. The guard validates original Spot/Earn balances, including matched LD aliases, without normalizing strategy balances; incomplete snapshots include invalid raw valuation keys while retaining TASK-035's deduplicated asset values.
- GREEN: `uv run pytest tests/test_invalid_valuation_review.py -q` passed 4 tests. Focused regression (`test_invalid_valuation_guard.py`, `test_invalid_valuation_review.py`, `test_portfolio.py`, `test_performance_store.py`, `test_performance_integration.py`) passed 104 tests.
- Full `uv run pytest`: 464 passed, 1 failed, same unrelated `test_rebalance_fails_closed_when_required_macro_source_is_untrusted[overflow]` JSON integer digit-limit failure.
- Read-only performance smoke: 7d remains `incomplete` with null deltas; 24h/30d flow coverage remains insufficient and Modified Dietz is absent. `git diff --check` passed. No live API calls, commits, or Kanban move.
