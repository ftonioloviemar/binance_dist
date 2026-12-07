# TASK-069: Reconcile Simple Earn after snapshot

## Objective and safety

Detect unconfirmed or inconsistent Simple Earn positions in the existing post-operation snapshot. Mark only the after snapshot incomplete; preserve observed balances and all existing trade, redemption and subscription decisions, sequence and calls. Never make live API calls to validate this card.

## Approved contract

- Compare each affected product/asset using Decimal: before minus accepted redeem requests plus accepted subscriptions against observed after, with absolute tolerance 0.00000001 asset units. Accepted does not mean settled.
- Validate response success strictly; exceptions, false/missing success, malformed or truncated position responses, ambiguous quantities and mismatches must not prove reconciliation. Distinguish explicit rejection from uncertain outcome.
- Reuse existing calls; no retries, new API calls, balance corrections or changes to before, dry-run, LD aliases, scheduling or historical data. Sanitize audit to reason and count only.
- An incomplete after snapshot must suppress affected performance deltas. Do not imply previous operations were reversed.

## TDD and acceptance

- Terra/medium test specialist writes tests and contract before implementation; Luna/medium runs RED, GREEN and offline regressions.
- Cover equal, partial, mismatch, redeem plus subscription, multiple products, precision boundary, rejection, ambiguity, invalid/truncated data, absent positions, dry-run, call order/count, and persistent incomplete performance.
- RED should fail due to absent reconciliation, not fixtures; focused and full pytest, with no credentials or network; independent Terra review using requesting-code-review, at most three rounds.
- Preserve production checkout and data. Commit completed card and changes together after review.

## Progress

- Approved plan; isolated worktree at base `fd08a97` is rollback point. No production execution authorized.
- RED: baseline focused tests 22 failed, 5 passed; round 1 and 2 follow-up REDs reproduced 2 failures each. Tests used synthetic data and socket/DNS guard.
- GREEN offline with synthetic credentials and socket/DNS guard: TASK-069 30 passed; focused valuation/performance 130 passed; full suite 517 passed, 1 failed in anti-churn. The identical anti-churn failure was reproduced independently on baseline `fd08a97` with synthetic credentials and blocked sockets/DNS.
- Review round 1 identified rejected responses and Decimal context precision; corrected with RED/GREEN tests. Round 2 identified conflicting amount fields and invalid redeemableAmount; corrected with integration tests.
- Review round 3/3 found an unresolved important issue: the new Decimal metadata can validate an observed quantity that is rounded by the existing float parser before snapshot valuation, e.g. 9007199254740993. This can incorrectly mark an inaccurate after snapshot complete. Add a regression and mark the snapshot incomplete when float conversion loses material precision without changing the operational parser or trading behavior. Independent review of any future correction requires a new separately authorized effort; do not mark this card done or deploy.
- New separately authorized effort: integration RED reproduced float precision loss (3 failed, 1 passed), followed by another RED for already-rounded JSON floats and aggregate float precision (3 failed, 1 passed). The metadata now marks those cases incomplete without changing operational positions or calls.
- Final offline GREEN, Luna/medium with socket/DNS blocked, UV_OFFLINE and synthetic credentials: TASK-069 38 passed; focused valuation/performance 130 passed; full suite 525 passed, 1 failed. The sole anti-churn failure was independently reproduced on `fd08a97` before this effort.
- Independent Terra/medium review round 2/3 in the new effort found no critical or important findings after the round 1 fixes. The review was static; no live API calls or scheduler changes occurred. No automatic deployment is authorized.
