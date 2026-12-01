# Part 3: thresholds, settings and assumptions

Every value lives in `tool/config.yaml`; the rules that use them are in `tool/logic.py`. Defaults that come from the data cite their source.

## Data handling

| Setting | Default | Why |
|---|---|---|
| `maturity_days_30d` | 30 | CP, repeat and GMV are 30-day metrics. A cohort week is complete 30 days after it closes. |
| `maturity_days_14d` | 14 | Activation is a 14-day metric. Used for the early signal on recent weeks. |
| `data_lag_days` | 3 | ASSUMPTION: days from window close to data landing in the file. Replace with the real pipeline lag. |
| `as_of` | today | The run date. Maturity is measured from it. Tests set fixed dates. |
| `restatement_use` | null | Restated rows block the run until a person chooses `latest` or `earliest`. History never changes silently. |

## Validation

| Setting | Default | Why |
|---|---|---|
| `cp_margin_tolerance` | 0.1 pp | The stored margin is rounded to 2 decimals. A gap above 0.1pp means the columns disagree. |
| `gross_margin_sd_max` | 0.03 | (CP + discounts + ads) / GMV is a flat gross margin per market: weekly SD about 1pp, with A 36%, B 34%, C 33%, D 39% (CLAUDE.md). An SD above 3pp means CP may not be net of spend. |
| `prorata_tolerance` | 1% | Ad cost per signup is identical across tiers in every market-week in the file (CLAUDE.md). A 1% spread allows rounding. |
| `outlier_robust_z` (K) | 4 | Part 1 found 12 isolated weekly outliers at \|z\| > 4, with no pattern. This threshold flags weeks that unusual without firing on normal noise. |
| `outlier_trailing_weeks` | 8 | Same length as the metrics window. Compares the latest week with recent normal. |
| `tier_integrity_ratio` | 0.5 | Flags a tier only when both its discount cost per activated user and its repeat rate are less than half as far from an adjacent tier's same-week value as from the tier's own level. |
| `tier_integrity_weeks` | 2 | One odd week is noise; 2 in a row is a pattern. |
| `tier_integrity_baseline_min` | 4 | Needs 4 earlier clean weeks to know a tier's own level. |

**Calibration of the tier-integrity settings** (test (d)): on the raw file they flag exactly Market_C tier 0.45, in both channels, for 2026-02-16 to 2026-04-06 (the 8 weeks found in Part 1 validation). They flag nothing else across 4 markets × 2 channels × 4 tiers × 26 weeks.

## Metrics and recommendations

| Setting | Default | Why |
|---|---|---|
| `window_weeks` | 8 | About two months of complete weeks. Recent enough for weekly decisions, with 8 resamplable weeks for the stability check. |
| `window_warn_below` | 12 | The Part 2 simulation showed estimates from fewer than 12 weeks are noticeably less stable (outputs/part2/p12). With 8 weeks, intervals and flip rates are crude, and the app says so. |
| `min_mature_weeks` (N) | 8 | No tier recommendation with less than one full window of complete weeks. |
| `best_tier_flip_max` (X) | 20% | Withhold if the best tier changes in more than 1 in 5 week-resamples. On the full file, this withholds Market_B Paid (flip rate 21%, gap −0.22 to +0.50) and passes the clear cases (flip rate 0%). |
| `bootstrap_resamples` / `bootstrap_seed` | 1000 / 20261201 | Enough for a stable 20% threshold. The fixed seed makes runs reproducible. |
| `ci_level` | 95% | Interval for the profit gap between the best and runner-up tier. Withhold if it spans zero. |
| `stability_runs` | 2 | A change is "supported by evidence" only after holding in 2 recorded runs on different data weeks (each run stores the latest cohort week it saw). Re-recording the same data replaces that week's entry, so re-running a file never promotes a change. Many cells are tested every week, so this guards against acting on one week's noise. |
| `pretest_hold_from` | 2026-09-14 | Before the Part 2 test, tier rows are held at the current 25% split from the first pre-period week to the last test week. Part 2 puts the pre-period at "mid-Sep to mid-Dec 2026" without an exact date, so the earliest Monday of mid-September is used (ASSUMPTION; errs toward holding). The test needs the pre-period clean, and paid 15% vs 30% is its own question. If the schedule is missing, the hold has no end date and a warning is shown. `null` switches it off. |
| `v_breakeven_cap` | EUR 100 | With V not set, a tier change whose ranking flips at a break-even V at or below this is capped at "scenario needing validation". 100 is the highest V the Part 2 power analysis considered (V = 25, 50, 65, 100). ASSUMPTION until finance gives V. The break-even is checked against every tier that activates more than the best one. On the full file: paid cells flip at EUR 1–36 (B 1, C 13, D 19, A 36: capped) and organic cells at EUR 104–178 (not capped). |
| `e3_margin` | −0.50 | EUR per signup. The Part 2 non-inferiority margin for paid 30% vs 15% (E3) at read-out. |
| `extension_triggered` | unknown | Extension blocks (5 Apr – 16 May 2027) cut ads only when this is `yes`, set after the 31 Mar interim. Part 2: no extension money before that decision. |
| `guardrail_resumed` | {} | A guardrail stop (2 breached test weeks exactly a week apart) stays in force until a market gets a resume date here. The resume lifts the weekly instruction only; the readout still counts the stop. Recomputed from the data each run, so it doesn't depend on recorded runs. |
| `test_owner` | null | Shown in the ads advice and in the schedule-gap message; naming owners is a Part 2 pre-launch prerequisite. |
| `part1_marginal_cost_per_paid_activation` | EUR 65 | Part 1 pooled estimate (t25). The tool re-estimates it from the loaded history when there are 20 or more weeks. On the full file it gets EUR 64.8 (95% interval 55–78). Observational. |

## Experiment and guardrails

| Setting | Default | Why |
|---|---|---|
| `experiment_status` | not_started | Switches the ads and tier rules: before, during and after the Part 2 test. |
| `experiment_schedule` | p19w_schedule_by_week.csv | The Part 2 schedule: seed 20270104, balance rules, pause, extension only if triggered. |
| `guardrail_thresholds` | p16_guardrail_calibration.csv | The Part 2 guardrails: the last-8-week mean ∓ 3 SD per market, 2 consecutive weeks; never fired on 26 historical weeks. Weekly signups use a single-week, 4 SD alert, which fired falsely in 1.4% of historical weeks, so it triggers a check rather than a stop. |
| `guardrail_tier` | 0.30 | The guardrails watch the paid 30% arm of the test. |
| `experiment_results.tested_cut_share` | 0.35 | The cut the test runs: 35% of the planned budget, so 65% of plan. |
| `experiment_results` (E1, D, E2) | blank | Entered after the readout. Until then, ads advice is limited to running or continuing the experiment. |

## Business inputs (ASSUMPTIONS until confirmed)

| Setting | Default | Why |
|---|---|---|
| `V` | blank | Value of an activated user after day 30. It isn't in the data, and finance must supply it. While blank, every recommendation is labelled "30-day only". |
| `tier_assignment_random` | unknown | Part 1 couldn't confirm that tiers are assigned at random (an even 25% split also fits quota targeting). While unknown, organic tier changes are "scenario needing validation". |

## Standing assumptions built into the logic

- CP is already net of discount and ad spend, so spend is never subtracted again (verified; CLAUDE.md).
- Ad spend is split pro rata across tiers, so ad efficiency by tier is not observable and is never shown (verified; checked on every run).
- Tier is assigned after signup. Discounts can change conversion and quality, but the data can't show them driving signup volume.
- All ads evidence before the experiment is observational: spend was never randomised.
- Effects are assumed linear up to a 35% cut (Part 2). A rollout is sized only from the test's E1, and staged.
- All ratios are pooled: sum of the numerator over sum of the denominator.
