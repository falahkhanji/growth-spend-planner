# Weekly growth spend planner: full reference

The short guide is [README.md](README.md). This page documents every check, rule, label and setting.

For the Delivery growth marketing lead.

Each week you load the latest cohort file. For every market (ads budget) and every market and channel (discount tier), the tool gives two answers:
- **What the data says:** the evidence-based action, sized in EUR of 30-day contribution profit (CP) and activations per week, with its evidence, its assumptions (marked ASSUMPTION) and a label: **supported by evidence**, **scenario needing validation**, **emerging, not yet stable** or **withheld** (and **test protocol** while the experiment runs: the test measures the lever, so no observational advice is given).
- **What to do this week:** the instruction, with an EUR ads budget per market. It differs from what the data says when the experiment's protocol or a stale file overrides it. The row then says what holding costs.

The experiment is the **Paid ads switchback test** (ID INC-2027-Q1-PaidAds-Switchback-H1): ads capped at 65% of plan in 2 of 4 markets per 2-week block, crossed with every signup's discount tier randomised 15/30/45/60%.

It never hides a problem. If a check fails, the affected recommendation is withheld or downgraded, and the reason is shown, with what would bring the advice back.

## How to run it

### If someone has hosted it for you (recommended)
1. Open the link you were given.
2. In the left panel, upload this week's cohort file or files.
3. Check the run date. It defaults to today.
4. Read the page from the top:
   - **What to do this week:** the actions in priority order (a stale-file warning and stops first, then the ads budget per market, then tiers, then what is withheld and why). Below it, **What the data says:** each lever's evidence-based action, its label and its weekly size. Then the open inputs that would unlock more advice, and a note on how value after day 30 is estimated. All of it is built only from the recommendation rows and the settings.
   - **The validation line:** green (all checks passed), yellow (warnings, with how many recommendations they withhold) or red (a check failed: don't act on the affected rows).
   - **Trend per market:** interactive charts. Pick the metric (30-day CP per signup, 14-day activation, signups, paid ad spend), the markets and the channels. Hover for values, click a channel in the legend to highlight it, and drag or scroll to zoom the weeks (double-click resets).
   - **Recommendations:** the full tables with evidence, assumptions and the rule applied.
   - **Validation details** is the last section. It opens by itself when a check fails.
5. Click **Download recommendations (CSV)** to keep a copy.
6. Click **Record this as this week's run**. Next week's run then shows what changed since this one ("changed since last run"). Recording the same data again replaces that week's entry. Recording is not needed for "supported by evidence": stability is checked inside the file (see below).

**To see the weekly flow on the bundled sample,** set the run date to 8 Aug 2026 (the file ends 29 Jun 2026, so that is the week it would have been fresh). On today's date the tool correctly says the file is about 16 weeks old and the experiment's pre-period hold applies.

### Running it yourself (analyst set-up, once)
1. In a terminal, from the repository folder: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
2. Start it: `.venv/bin/streamlit run tool/app.py`
3. A browser tab opens. Then follow steps 2–6 above.

### Hosting and privacy
- This repository is a public demo. It runs on Streamlit Community Cloud with the take-home sample file (synthetic data) bundled in `inputs/`.
- Files uploaded to the demo are processed on Streamlit's servers. Don't upload real cohort data to it.
- For real use, a marketing lead shouldn't have to install Python: ask an analyst to host the app on an internal server, or on a company-approved Streamlit host with sign-in.
- The only thing the app saves is `tool/state/run_history.json` (the recommendations, not the data), which feeds the "changed since last run" column. On Community Cloud it resets whenever the app restarts. "Supported by evidence" doesn't depend on it: stability is checked inside the loaded file.
- Cohort data is commercially sensitive. Don't use a public hosting service without company approval.

## What file it expects

Use the same format as the weekly cohort file: one row per cohort week × market × channel × discount tier. The required columns are:
- **keys:** `cohort_week`, `market_id`, `acquisition_channel`, `discount_depth_pct`;
- **spend:** `perf_ad_spend`, `activation_spend`;
- **outcomes:** `signups`, `activated_users_14d`, `repeat_users_30d`, `gmv_30d`, `contribution_profit_30d`.

`cp_margin_30d_pct` is optional. If present, it is checked.

You can upload one full-history file, or a history file plus a file with the new week. Excel (`.xlsx`) and CSV both work.

Markets, channels and tiers are read from the file, so a new market or a new tier value just appears. The paid channel is recognised as the one with ad spend.

**If the format changes:**
- **A required column is missing:** nothing is computed, and the validation panel says which column.
- **Values aren't numbers:** the schema check fails and everything is blocked.
- **The same row appears twice with the same values:** the extra copy is dropped, with a note.
- **A row is restated** (same week, market, channel and tier, but different values): the tool stops, shows you exactly what changed, and asks which version to use.
- **A week is too recent:** its 30-day results (profit, repeat, GMV) aren't complete. It is left out of 30-day metrics, and its 14-day activation is shown as an early signal. A week counts as complete 30 days after it closes, plus 3 days for the data to land.

## The validation panel

A status line sits at the top of the page: green if every check passed, yellow listing each warning and how many recommendations it withholds, red if a check failed. The full table is in **Validation details**, the last section of the page, which opens by itself when a check fails. These checks run every time:

| Check | What it protects against | If it fails |
|---|---|---|
| Schema and types | missing or broken columns | everything is blocked |
| Keys, duplicates, restatements | double counting; silently changed history | duplicates dropped; restatements block until you choose |
| Funnel logic | more activated users than signups, and similar errors | that market and channel's tier recommendation is withheld |
| Channel logic | ad spend appearing on the organic channel | that market and channel is withheld |
| CP margin recompute | profit and GMV not matching the stored margin | that market and channel is withheld |
| CP is net of both spends | profit figures that already include or omit spend | that market's ads advice is downgraded |
| Ad spend split pro rata across tiers | the reason ad efficiency by tier is never shown | warning only |
| Cohort maturity | using incomplete 30-day results | recent weeks are excluded from 30-day metrics |
| Latest-week outliers | acting on one strange week | that market and channel is withheld this week |
| Tier integrity | a tier label serving a different offer, like Market_C's 45% tier in Feb–Apr 2026 | withheld if inside the current window; a historical warning otherwise |

## How each recommendation is made

**Value after day 30 (on repeaters).** The file stops at day 30, so the tool estimates what comes after, with one stated assumption:
- **From the file, every run:**
  - The margin on GMV before discounts and ads: (CP + discounts + ads) ÷ GMV, 33–39% by market.
  - A split of 30-day GMV between one-order users and repeaters (users with 2+ orders), by least squares. This works because tiers move the repeat rate from about 20% to 55%.
  - The monthly margin of an engaged customer, between EUR 18 (repeat orders only) and EUR 26 (all month-1 orders). The tool uses the midpoint, about EUR 22.
- **ASSUMPTION:** an engaged customer keeps ordering for **6.2 months after day 30** (`engaged_months_after_day30`; range 3.1–9.9, `engaged_months_range`). This comes from published retention data: Bloomberg Second Measure's DashPass cohort, still subscribed at 69% after 1 month, 36% after 6 and 28% after 12. The sources and arithmetic are in the take-home's `outputs/part4/v08`–`v09` (not in this repo).
- **The result:** value after day 30 ≈ EUR 140 per repeater, or about EUR 45 per paid and EUR 53 per organic activated user.
- **Why repeaters, not activations.** Deeper discounts add activated users who repeat *less*: organic repeaters per signup fall from 0.32 at 15% to 0.13 at 60%. Valuing every activation at the same V would reward deep discounts for users who don't stay.
- **Turning it off.** Set `engaged_months_after_day30: null` and the tool uses V per activation instead (as in the test's D(V)).

**What the data says, for a discount tier** (one per market and channel):
- **How the best tier is chosen.** Over the last 8 complete weeks, the tool compares, for each tier (pooled: sums ÷ sums): 30-day CP per signup plus repeaters per signup × value after day 30. The evidence shows the best tier at L = 0, 3.1, 6.2 and 9.9 engaged months. If the best tier changes inside 3.1–9.9 months, the row is a scenario, and it names the switch point. (With the repeater basis off: CP per signup, plus V × activation rate if V is set, and the best tier at V = 0, 25 and 50.)
- **When the data says "move signups toward the X% tier".** All of these hold:
  - there are at least 8 complete weeks;
  - the best tier stays the best in at least 80% of resampled versions of those weeks;
  - the CP gap to the runner-up is clearly above zero;
  - no validation check failed for that market and channel.
  Otherwise it is **withheld**, with the reason and what would bring the advice back.
- **Sized.** The change moves half (`tier_step_share`) of each other tier's weekly signups to the best tier, e.g. 15% goes from 25% to about 62% of signups. The sizing column gives the weekly change in 30-day CP, activations and repeaters, and the total including value after day 30 at L = 3.1, 6.2 and 9.9 months. ASSUMPTION: the moved signups behave like the tier's past signups.
- **Labelled.**
  - **Supported by evidence:** the conditions hold, the choice doesn't depend on an unknown V, tiers are confirmed as randomly assigned, and the same answer comes out with the latest complete week removed. That last test is a back-test inside the file: every rule is rerun on the shorter history, except the latest-week outlier gate, which would test a different week. So a first run on a full history can already be supported.
  - **Emerging, not yet stable:** the answer changed when the latest complete week was removed, or there are too few weeks to check. Wait for next week's data.
  - **Scenario needing validation:**
    - Any tier change, until ops confirm that tiers are assigned at random (`tier_assignment_random`). If they aren't, tier differences may only reflect who gets which tier. The switchback test randomises tiers, which settles this for paid.
    - Paid, when V would flip the choice at or below EUR 100 (`v_breakeven_cap`, ASSUMPTION). The evidence names the tier that would overtake and the break-even V (CP gap ÷ activation gap). For example, Market_C paid 15% beats 30% on 30-day CP, but 30% wins if an activated user is worth more than about EUR 13.
    - The proposed experiment column says how to settle it. Paid: the switchback test's tier arm, whose decision rule (E3) covers only paid 15% vs 30% (other paid contrasts are exploratory there). Organic: a randomised tier test once ops confirm how tiers are assigned; after the readout, the test's organic tier arm.

**What the data says, for the ads budget** (one per market; organic has no ad spend):
- **Planned budget.** From `planned_budget` in the settings. If a market isn't there, the plan is its average weekly paid ad spend over the 8-week window (ASSUMPTION, and the same baseline the test design sizes its cut from). A market whose latest week of spend differs from that average by more than 20% is flagged: check whether the plan changed.
- **The marginal effect of ads.** Pooled across markets and all complete weeks, with market fixed effects and trends (observational: ad spend was never randomised). The tool measures how one extra EUR of weekly ads changes total 30-day CP, paid activations and net activations (paid plus organic). On the full file it reproduces the test design's slopes: CP −1.00 per EUR, a paid activation for about EUR 65, and net activations whose interval includes zero.
- **Sized cuts (illustrative central estimates, not forecasts).** A 20% and a 35% cut (`ads_scenario_cuts`) of the market's plan give the weekly change in 30-day CP and in paid and net activations. Each row also gives:
  - the break-even V (a cut pays off if an activated user is worth less than this), both with and without organic win-back. The net-activation slope's interval includes zero on the full file, so the win-back break-even has no firm upper bound, and the row says so;
  - the net value at V = 25 and 50 (repeater basis off), or, with it on, the change in repeaters (net and with no win-back), the engaged life below which a cut pays off, and the total at L = 3.1, 6.2 and 9.9 months. On the full file a cut pays off unless engaged customers keep ordering for more than about 22 months (about 9 with no win-back).
  ASSUMPTION: linear up to a 35% cut, and the pooled slope applies to each market.
- **Labelled.**
  - If ads clearly lower 30-day CP, the data says "cut ads 20–35% of planned budget" as a **scenario needing validation**: observational data can size a cut but not prove it.
  - If V is set and the lost activations outweigh the CP gained, it says keep the budget.
  - If the effect is unclear, or the market fails a check, it is withheld.
  - Ads become **supported by evidence** only at the switchback test's readout.

**What to do this week:**
- **Before the test, outside its pre-period:**
  - Ads: "proposed experiment". Keep the planned budget (the EUR figure is in the row) and validate the cut with the switchback test.
  - Tiers: a supported change is "change discount tier", with the step to take. A scenario is "proposed experiment" (keep the current mix and run the test named). An emerging change waits a week. Withheld keeps the current mix.
- **In the switchback test's pre-period** (from 14 Sep 2026, `pretest_hold_from`, ASSUMPTION: the design says mid-Sep, to the last test week):
  - Ads say "keep planned budget" with the EUR figure, the test start and the owner.
  - Tier rows that would otherwise change say "hold for the Paid ads switchback test": keep the current 25% per tier split. The test randomises every signup's tier (both channels), and its pre-period is the baseline.
  - The confidence is "test protocol". What the data says stays visible, and the sizing column says what holding gives up and keeps a week (CP and activations, and the net at V = 25 and 50) if the data's leaning is right. Tiers are kept, or restored, at 25% each. A supported change made within 6 weeks of the hold says when to restore 25%.
  - If the schedule file can't be found, the hold stays on with no end date and a warning says so. `pretest_hold_from: null` switches the hold off.
- **Stale file:** if the newest cohort is more than 2 weeks (`max_data_age_weeks`) behind the newest cohort the run date allows (run date − 30 days − 3 days of lag − 6 days), the validation panel warns, the summary leads with "load the latest file", and no tier change is advised. What the file says is still shown.
- **While the test runs,** tiers follow the test (randomised 25% each), and markets follow the schedule ("week of …: cut ads to 65% of plan" or "planned budget"):
  - **Extension blocks** (5 Apr – 16 May 2027) cut ads only after `extension_triggered: yes` is set following the 31 Mar interim. Until then they run at planned budget, so no extension money is spent before the decision.
  - **A week with no schedule entry** (schedule missing, or a run date after the last test week) blocks every row with "no recommendation: check with the test owner". The tool never falls back to observational advice mid-test.
  - **Guardrails:** a metric beyond its threshold for 2 consecutive weeks (exactly a week apart; a missing week breaks the run), counted from the first test week, fires the stop rule. The market's row then says **"stop test in this market: revert to planned budget now"**, with the week it fired, even in a week the schedule has no entry for. The stop stays in force even if the metric recovers, until you set a resume date for the market in `guardrail_resumed`. A resume date lifts the stop for the weekly instruction only: the readout still counts the stop as having fired.
  - **Guardrails that can't be checked are never shown as ok.** If the thresholds file is missing, unreadable or malformed, every running row says the guardrails could not be checked. If it has no usable threshold for a market, that market's guardrails say "not checked". If the schedule is missing, the test weeks can't be dated, so no stop is computed (an old breach must never read as a test stop) and the schedule-gap message applies. In each case a warning gives the reason, and a readout Go is blocked until the guardrails can be checked.
  - **Alerts and one-week breaches** appear in "What to do this week" only while the test runs.
  - **If the first test week arrives while `experiment_status` is still `not_started`,** the ads rows and the summary tell you to set it to `running`.
- **After the readout,** enter the results and V in the settings. The tool then applies the test's rules (no back-test: these are test results, not weekly noise):
  - **Ads Go:** net value D(V) is clearly positive and no guardrail stop fired during the test (resumed stops count, and so do guardrails that could not be checked). Cut 20–35%, sized from the measured cost per lost activation (E1), and stage the rollout. If a stop fired, the Go is blocked: keep the budget and review the stop first.
  - **Ads Stop:** net value is clearly negative, or the CP gain (E2) isn't positive. Keep the budget.
  - **Ads Hold:** the result is unclear. Keep the budget, re-read the cohorts at 90 days, and consider a city-level test.
  - **Paid tier (E3, the tier result):** move paid 15% to 30% only if 30-day CP per signup is no worse than −EUR 0.50 (`e3_margin`) and the activation lift is above 0; otherwise keep paid at 15%. All three E3 fields are needed (`E3_cp_low`, `E3_cp_high`, `E3_act_low_pp`). Organic tiers keep the observational rule (with its back-test), and their proposed experiment points to the test's organic tier arm.
  - **While the test runs,** a row only gives EUR figures for the schedule ("cut ads to 65% of plan (EUR … of EUR …)") when `planned_budget` is set: the recent-average fallback would include cut weeks.
  - **Missing inputs:** if V or the D(V) interval isn't entered, the ads rows name the missing fields.

**Labels for this week's instruction (confidence column):** supported by evidence, scenario needing validation or emerging, not yet stable. A withheld row, or a change held back because the file is stale, shows "-" (its data label says why). Plus **test protocol** (the switchback test sets the action: budgets at plan and tiers held in its pre-period, the schedule and guardrail stops while it runs) and **test result: no wait** (stability column: a readout rule applied to entered test results). **30-day only** means V isn't set, so value after day 30 isn't counted.

**The "changed since last run" column** tells you what moved since last week.

## Settings (tool/config.yaml)

| Setting | What it changes |
|---|---|
| `experiment_name`, `experiment_id` | How the rows and the page name the experiment (Paid ads switchback test). |
| `experiment_status` | `not_started`, `running` or `read_out`. Switches the ads and tier rules above. An unknown value is treated as `not_started`, with a warning. |
| `experiment_schedule` | The switchback test's schedule, saying which markets are cut in which week. Also sets the dates of the pre-test tier hold. |
| `pretest_hold_from` | First week of the test's pre-period (default 2026-09-14, ASSUMPTION). Tiers are held at 25% each from here to the last test week. `null` switches the hold off. |
| `test_owner` | Name of the test owner, shown in the ads advice. |
| `extension_triggered` | `unknown`, `yes` or `no`. Set after the 31 Mar 2027 interim. Extension blocks cut ads only if `yes`. |
| `guardrail_resumed` | `market: YYYY-MM-DD`. Lifts a guardrail stop for that market's weekly instruction; only breaches after the date count. The readout still counts the earlier stop. |
| `experiment_results` | Enter the test's intervals after the readout: D(V), E1, E2, and E3 for the paid tier. |
| `e3_margin` | The E3 non-inferiority margin, −EUR 0.50 per signup (from the test design). |
| `v_breakeven_cap` | EUR 100. With V not set, a tier change whose choice flips at a V at or below this is only a scenario. |
| `V` | Value of an activated user after day 30, if known. Used only when `engaged_months_after_day30` is null, and by the test's readout D(V). |
| `engaged_months_after_day30` | 6.2 (ASSUMPTION, benchmarked): months an engaged customer keeps ordering after day 30. Turns on the repeater basis. |
| `engaged_months_range` | 3.1–9.9: a choice that flips inside this range is a scenario. |
| `V_scenarios` | Values of V every row is also sized at (25 and 50). |
| `planned_budget` | Each market's planned weekly ads budget in EUR. A market left out uses its recent average spend (ASSUMPTION). |
| `ads_scenario_cuts` | The cut sizes every ads row is sized at (20% and 35%). |
| `tier_step_share` | Share of each other tier's signups a tier change moves to the best tier (0.5). |
| `stability_runs` | 2: a change is supported only if the answer is the same with the latest complete week removed. |
| `max_data_age_weeks` | 2: older files get a warning and no tier change. |
| `tier_assignment_random` | `unknown`, `yes` or `no`. Organic tier advice is a scenario unless `yes`. |
| `as_of` | The run date. The app sets it from the date picker. |

Every threshold, and why it has its default, is listed in `outputs/part3/thresholds.md`.

## How to change a threshold
1. Open `tool/config.yaml` in a text editor.
2. Change the number. Each line has a comment saying what it does.
3. Save and rerun the app. The settings panel shows the values in use, and the CSV export records them.

Every rule itself is written out in `tool/logic.py`, with comments. A rule change needs an analyst.

## What it must not be used for
- **Setting long-term budgets on 30-day profit alone.** Value after day 30 isn't in the data. V is an assumption until 90-day data exists.
- **Claiming that ads and discounts interact causally** before the Paid ads switchback test reads out. Everything before then is observational: the ads sizing is a scenario, not a forecast.
- **Acting on a scenario as if it were supported.** A scenario names the assumption it rests on and the experiment that would test it.
- **Judging ad efficiency by discount tier.** Ad spend is split across tiers in proportion to signups, so it can't be measured.
- **Markets or channels that aren't in the data.**
- **Weeks that fail validation.**
- **Changing budgets or tiers in test markets while the experiment runs.** It would invalidate the test.
