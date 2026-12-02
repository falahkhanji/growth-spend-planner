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
| `window_warn_below` | 12 | The test design's simulation showed estimates from fewer than 12 weeks are noticeably less stable (outputs/part2/p12). With 8 weeks, intervals and flip rates are crude, and the app says so. |
| `min_mature_weeks` (N) | 8 | No tier recommendation with less than one full window of complete weeks. |
| `best_tier_flip_max` (X) | 20% | Withhold if the best tier changes in more than 1 in 5 week-resamples. On the full file, this withholds Market_B Paid (flip rate 21%, gap −0.22 to +0.50) and passes the clear cases (flip rate 0%). |
| `bootstrap_resamples` / `bootstrap_seed` | 1000 / 20261201 | Enough for a stable 20% threshold. The fixed seed makes runs reproducible. |
| `ci_level` | 95% | Interval for the profit gap between the best and runner-up tier. Withhold if it spans zero. |
| `stability_runs` | 2 | A change is "supported by evidence" only if the same answer comes out with the latest complete week removed (a back-test inside the file, rerunning every rule on the shorter history). Many cells are tested every week, so this guards against acting on one week's noise, without needing a run history: a first run on a full history can already be supported, and re-running a file can't promote anything. If the answer changed, the row is "emerging, not yet stable". |
| `tier_step_share` | 0.5 | A supported tier change moves half of each other tier's signups to the best tier (15% goes from 25% to about 62%). The rest stay as a comparison, so the next weekly runs can still see whether the change holds. Judgement: a staged step, not an all-in move. |
| `V_scenarios` | 25, 50 | Every row is also sized at these values of V. They bracket the test's Go range (it confirms a Go only if V is at or below about EUR 50). ASSUMPTION until finance gives V. |
| `max_data_age_weeks` | 2 | The newest cohort that can have complete 30-day results on the run date is the run date − 30 days − 3 days of lag − 6 days for the week to close. A file more than 2 weeks behind that gets a warning, and no tier change is advised from it. On the bundled file at a run date of 1 Dec 2026 it is 16 weeks behind. |
| `pretest_hold_from` | 2026-09-14 | Before the Paid ads switchback test, tier rows are held at the current 25% split from the first pre-period week to the last test week. The test design puts the pre-period at "mid-Sep to mid-Dec 2026" without an exact date, so the earliest Monday of mid-September is used (ASSUMPTION; errs toward holding). The test randomises every signup's tier (both channels), and its pre-period is the baseline, so tiers must not move. Held rows still show what the data says and what holding costs a week. If the schedule is missing, the hold has no end date and a warning is shown. `null` switches it off. |
| `v_breakeven_cap` | EUR 100 | With V not set, a tier change whose ranking flips at a break-even V at or below this is capped at "scenario needing validation". 100 is the highest V the test's power analysis considered (V = 25, 50, 65, 100). ASSUMPTION until finance gives V. The break-even is checked against every tier that activates more than the best one. On the full file: paid cells flip at EUR 1–36 (B 1, C 13, D 19, A 36: capped) and organic cells at EUR 104–178 (not capped). |
| `e3_margin` | −0.50 | EUR per signup. The switchback test's non-inferiority margin for paid 30% vs 15% (E3) at read-out. |
| `extension_triggered` | unknown | Extension blocks (5 Apr – 16 May 2027) cut ads only when this is `yes`, set after the 31 Mar interim. The test design: no extension money before that decision. |
| `guardrail_resumed` | {} | A guardrail stop (2 breached test weeks exactly a week apart) stays in force until a market gets a resume date here. The resume lifts the weekly instruction only; the readout still counts the stop. Recomputed from the data each run, so it doesn't depend on recorded runs. |
| `test_owner` | null | Shown in the ads advice and in the schedule-gap message; naming owners is a pre-launch prerequisite of the test. |
| `part1_marginal_cost_per_paid_activation` | EUR 65 | Part 1 pooled estimate (t25). The tool re-estimates it from the loaded history when there are 20 or more weeks. On the full file it gets EUR 64.8 (95% interval 55–78). Observational. |

## Experiment and guardrails

| Setting | Default | Why |
|---|---|---|
| `experiment_status` | not_started | Switches the ads and tier rules: before, during and after the Paid ads switchback test. |
| `experiment_schedule` | p19w_schedule_by_week.csv | The switchback test's schedule: seed 20270104, balance rules, pause, extension only if triggered. |
| `guardrail_thresholds` | p16_guardrail_calibration.csv | The switchback test's guardrails: the last-8-week mean ∓ 3 SD per market, 2 consecutive weeks; never fired on 26 historical weeks. Weekly signups use a single-week, 4 SD alert, which fired falsely in 1.4% of historical weeks, so it triggers a check rather than a stop. |
| `guardrail_tier` | 0.30 | The guardrails watch the paid 30% arm of the test. |
| `experiment_results.tested_cut_share` | 0.35 | The cut the test runs: 35% of the planned budget, so 65% of plan. |
| `experiment_results` (E1, D, E2) | blank | Entered after the readout. Until then, ads cuts are sized from observational data and labelled scenarios; the weekly instruction keeps the planned budget and proposes the test. |

## Business inputs (ASSUMPTIONS until confirmed)

| Setting | Default | Why |
|---|---|---|
| `V` | blank | Value of an activated user after day 30. It isn't in the data, and finance must supply it. While blank, every recommendation is labelled "30-day only". |
| `engaged_months_after_day30` | 6.2 | Months an engaged customer (2+ orders in the first 30 days) keeps ordering after day 30. ASSUMPTION, benchmarked: Bloomberg Second Measure (15 Apr 2024) DashPass cohort still subscribed at 69% / 36% / 28% after 1 / 6 / 12 months. Conditional on month 1, that is monthly survival of 0.878 to month 6 and 0.959 after, or 6.2 engaged months over months 2–12. Holding month-1 spend flat is conservative: Deliveroo reports order frequency rising in every annual cohort (FY2024 results). See `outputs/part4/v08`–`v09`. |
| `engaged_months_range` | 3.1–9.9 | Low: half the central case, because engaged customers who don't subscribe churn faster than subscribers (judgement). High: the same curve over 24 months. A tier or ads choice that flips inside the range is a scenario. |
| `planned_budget` | each market's 8-week average spend | The data has no budget plan. Until the real plan is entered, the plan is the average weekly paid ad spend over the window: the same baseline the test design sizes its cut from (Market_A EUR 58.0k, so a 35% cut is EUR 20.3k). ASSUMPTION. |
| `ads_scenario_cuts` | 0.20, 0.35 | The rollout range in the test design; 0.35 is the cut the test runs. Sizing assumes a linear effect up to the largest cut. |
| `spend_drift_flag` | 0.20 | Flags a market whose latest week of ad spend is more than 20% from its window average (B and D fell 26–37% in the last two weeks of the file), so the lead checks whether the plan changed. |
| `tier_assignment_random` | unknown | Part 1 couldn't confirm that tiers are assigned at random (an even 25% split also fits quota targeting). While unknown, organic tier changes are "scenario needing validation". |

## Standing assumptions built into the logic

- CP is already net of discount and ad spend, so spend is never subtracted again (verified; CLAUDE.md).
- Ad spend is split pro rata across tiers, so ad efficiency by tier is not observable and is never shown (verified; checked on every run).
- Tier is assigned after signup. Discounts can change conversion and quality, but the data can't show them driving signup volume.
- All ads evidence before the experiment is observational: spend was never randomised.
- Effects are assumed linear up to a 35% cut. The ads sizing before the test is a scenario; a rollout is sized only from the test's E1, and staged.
- All ratios are pooled: sum of the numerator over sum of the denominator.
