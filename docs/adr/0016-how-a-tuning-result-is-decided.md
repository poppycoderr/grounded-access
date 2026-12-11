# ADR-0016: How a tuning result is decided

- Status: Accepted
- Date: 2026-11-13

## Context

`ga-eval run` compares every pair of strategies on three metrics, each with a paired bootstrap interval. With five strategies that makes 10 pairs × 3 metrics = 30 intervals at 95%, with no correction for multiple comparisons. Even when nothing differs, one or two of the 30 are expected to exclude zero by chance. The v1 finding "BM25 beats FTS", later withdrawn, was one such case (review 2026-11-10, P1-5).

Step 3 of the v0.2 plan tunes the candidate counts, the RRF constant, the rerank depth and the heading context. Each change is reported on `test`. Every look at `test` that leads to keeping or dropping a change uses up some of the split's independence. Heading context was chosen on `dev` and kept after `test` showed no harm, so `test` has already taken part in one decision.

Dataset v5 adds 198 `test` cases that no decision has used. The review of 2026-11-10 ran them once, on a local machine, and printed aggregate numbers and a list of misses. This ADR records that look and fixes the rules before the data is used for anything else.

## Decision

- **One primary comparison per change, declared before the run.** A pull request that changes ranking, chunking or filtering names one strategy and one metric in its description before the evaluation is run. For example: "`hybrid-rrf-rerank`, MRR@10, `test` split, before against after". `ga-eval compare --primary STRATEGY METRIC` marks that comparison. Its verdict is whether its unadjusted 95% paired interval excludes zero. Only the primary comparison can support "improvement" or "regression".
- **The primary strategy is the current default.** For step 3 that is `hybrid-rrf-rerank`: a change is adopted for what it does to the configuration that ships, not for what it does to some channel. Use MRR@10 for a change in ranking order and Recall@10 for a change in the candidate set.
- **Everything else is exploratory, with Holm-adjusted verdicts.** Every other row and metric of `ga-eval compare`, and the whole strategy-pair table of `ga-eval run`, gets a two-sided bootstrap p-value from the same resamples as its interval. The p-values are Holm-adjusted across the table. A difference counts as a finding only if its adjusted p-value is below 0.05. Intervals are still printed unadjusted, and the report says so.
- **Tuning reads `dev` only.** A configuration is fixed on `dev`. `test` is read once per decision, after the configuration is fixed, and the comparison is the declared one.
- **A holdout split that v0.2 does not read.** A fifth of the `test` cases that v5 added was moved to a new `holdout` split. The draw is stratified by principal, must-abstain and authorization negative, uses seed 20261113, and leaves 39 cases (34 answerable). No published number uses any of them. `ga-eval run` reads `dev` and `test` unless `--split holdout` is given. The holdout is read once, at the v0.2 release, to confirm the final configuration. Its cases are reviewed under ADR-0015 before that read.
- **The review's look is recorded, not undone.** The local run of 2026-11-10 counts as one look at v5 `test`. No configuration was chosen on it, and none of its numbers is published.

## Why a fifth and not a quarter

v0.2 plan step 1b requires at least 200 answerable `test` cases. A quarter of the new `test` cases would leave 197. A fifth leaves 206 and puts 34 answerable cases in the holdout. That is enough to see a large regression and too few to measure a small gain. The holdout is a check that the result transfers, not a second benchmark.

## Consequences

- Published comparison tables can show fewer "better" and "worse" verdicts than before, because 30 tests at 0.05 each are now one family at 0.05.
- `ga-eval compare` without `--primary` decides nothing. Its output says that no primary comparison was declared.
- `run.json` records `p` and `p_holm` for each strategy pair and metric. `comparison.json` gains a `tests` list with each verdict's role. Earlier reports keep the verdicts they were published with, and `ga-eval compare` reproduces their rows unchanged.
- Dataset v5 has three splits: 80 `dev`, 253 `test`, 39 `holdout`. A reviewed holdout case does not enter a published number until the release reads the holdout.

## Amendment 2026-12-11: changes to one channel, and changes that claim no harm

**Context.** Two kinds of step 3 change do not fit "primary on the default, interval against zero":

- **A change to one channel**, such as the keyword channel. It reaches `hybrid-rrf-rerank` only through the 20 candidates that fusion hands to the reranker. On the 70 reviewed cases of the [v5 baseline](../../benchmarks/reports/v0.2-baseline/README.md), the default misses the top 10 in 3 cases and ranks the evidence below first in 16. A channel change therefore has little room to show on the default. But `hybrid-rrf` is what a request gets when reranking is busy or unavailable: one rerank call runs at a time, and overlapping requests fall back to the fused order (threat model, V3).
- **A change adopted for its cost**, such as a smaller rerank depth. It claims only to do no harm. "No detectable difference" is not evidence of that, because at n = 70 a loss of up to about 0.08 goes undetected.

**Decision.**

- **A change to one channel may declare `hybrid-rrf` as its primary strategy.** It must then declare the default as a guard: `ga-eval compare --primary hybrid-rrf METRIC --guard hybrid-rrf-rerank METRIC 0.03`. It is adopted only if the primary interval excludes zero in its favour and the guard's interval stays above −0.03.
- **A change that claims no harm declares a margin**: `ga-eval compare --primary hybrid-rrf-rerank METRIC --margin 0.03`. It is adopted for its stated reason only if the primary interval stays above −0.03. Otherwise the report says "non-inferiority not shown", and the change is not adopted on that ground.
- **The margin is 0.03 on the declared metric.** That is about two cases in 70, and about one case in 150. A pull request may declare a smaller margin, never a larger one.
- **Declared comparisons are left out of the Holm family.** They keep their unadjusted 95% interval, as the primary comparison already does.

**Consequence.** With 70 reviewed cases, a non-inferiority claim at 0.03 is rarely met, because the interval is about ±0.06 wide. Such changes in practice wait for the first review batch (ADR-0015, amendment of 2026-12-11).
