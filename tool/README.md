# Weekly growth spend planner: ads budget and first-order discounts

For the Delivery growth marketing lead.

Each week you load the latest cohort file. The tool:
- checks the file;
- recommends a discount tier for each market and channel;
- recommends an ads budget action for each market;
- tells you how confident it is in each recommendation.

It never hides a problem. If a check fails, the affected recommendation is withheld or downgraded, and the reason is shown.

## How to run it

### If someone has hosted it for you (recommended)
1. Open the link you were given.
2. In the left panel, upload this week's cohort file or files.
3. Check the run date. It defaults to today.
4. Read the page from the top:
   - **What to do this week:** the actions in priority order (stops first, then ads, then tiers, then what is withheld and why), and the open inputs that would unlock more advice. It is built only from the recommendation rows and the settings.
   - **The validation line:** green (all checks passed), yellow (warnings, with how many recommendations they withhold) or red (a check failed: don't act on the affected rows).
   - **Trend per market:** interactive charts. Pick the metric (30-day CP per signup, 14-day activation, signups, paid ad spend), the markets and the channels. Hover for values, click a channel in the legend to highlight it, and drag or scroll to zoom the weeks (double-click resets).
   - **Recommendations:** the full tables with evidence, assumptions and the rule applied.
   - **Validation details** is the last section. It opens by itself when a check fails.
5. Click **Download recommendations (CSV)** to keep a copy.
6. Click **Record this as this week's run**. The tool only calls a change "supported by evidence" once it has held in 2 recorded runs on different data weeks. Record once per new week of data. Recording the same data again replaces that week's entry; it doesn't count twice.

### Running it yourself (analyst set-up, once)
1. In a terminal, from the repository folder: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
2. Start it: `.venv/bin/streamlit run tool/app.py`
3. A browser tab opens. Then follow steps 2–6 above.

### Hosting and privacy
- This repository is a public demo. It runs on Streamlit Community Cloud with the take-home sample file (synthetic data) bundled in `inputs/`.
- Files uploaded to the demo are processed on Streamlit's servers. Don't upload real cohort data to it.
- For real use, a marketing lead shouldn't have to install Python: ask an analyst to host the app on an internal server, or on a company-approved Streamlit host with sign-in.
- The only thing the app saves is `tool/state/run_history.json` (the recommendations, not the data). On Community Cloud it resets whenever the app restarts, so "supported by evidence" needs a host with persistent storage.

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

**Discount tier** (one per market and channel):
- **How the best tier is chosen.** Over the last 8 complete weeks, the tool compares 30-day profit per signup for each tier. If V is set (see Settings), it compares profit per signup plus V × activation rate instead.
- **When it recommends a change.** It recommends concentrating on the best tier only if all of these hold:
  - there are at least 8 complete weeks;
  - the best tier stays the best in at least 80% of resampled versions of those weeks;
  - the profit gap to the runner-up is clearly above zero;
  - no validation check failed for that market and channel.
- **Otherwise it withholds the recommendation, with the reason.**
- **Before the Part 2 test, tiers are held.** From the start of the Part 2 pre-period (14 Sep 2026, setting `pretest_hold_from`) until the last test week, every tier row that would otherwise change says **"hold for the Part 2 test"**: keep the current 25% per tier split. The test needs a clean pre-period, and paid 15% vs 30% is the test's own question, so moving tiers now would bias it. The observational leaning is still shown in the evidence column, marked "leaning, not acted on". Rows withheld for a data problem stay withheld. If the schedule file can't be found, the hold stays on with no end date and a warning says so. `pretest_hold_from: null` switches the hold off.
- **Organic is labelled a "scenario needing validation"** until someone confirms that tiers are assigned at random. If they aren't, organic tier differences may only reflect who gets which tier.
- **When V isn't set, the tool shows where V would flip the choice.** If another tier activates more users than the best tier on 30-day profit, the evidence names the tier that would overtake first and at what value of an activated user after day 30 (break-even V = profit gap ÷ activation gap, checked against every tier, from file figures only). If that break-even is at or below `v_breakeven_cap` (EUR 100, the highest V the Part 2 analysis considered; an ASSUMPTION until finance gives V), the change is only a "scenario needing validation". Examples on the full file: Market_C paid 15% beats 30% on 30-day profit, but 30% wins if an activated user is worth more than about EUR 13; Market_A paid 30% is overtaken by 45% above about EUR 36.
- **While the test runs,** tiers follow the test: randomised 25% each.
- **After the readout,** paid tiers follow the test's E3 result (enter `E3_cp_low`, `E3_cp_high` and `E3_act_low_pp`): move paid 15% to 30% only if 30-day profit per signup is no worse than −EUR 0.50 (`e3_margin`) and the activation lift is above 0; otherwise keep paid at 15%. Organic tiers keep the observational rule (organic is tested separately, H2).

**Ads budget** (one per market):
- **Before the test,** every market says **"keep planned budget"** for the coming week, with the test's start date and owner (`test_owner`). Evidence shows the market's average weekly paid ad spend and ad cost per paid activation over the trailing window (with its dates), and the pooled marginal cost (about EUR 65, observational). During the Part 2 pre-period this is "test protocol": budgets must stay at plan. It never gives a per-market cut size, because a few weeks of one market's spend changes can't support one.
- **While the experiment runs,** markets follow the schedule ("week of …: cut ads to 65% of plan" or "planned budget"), and tiers stay randomised.
  - **Extension blocks** (5 Apr – 16 May 2027) cut ads only after `extension_triggered: yes` is set following the 31 Mar interim. Until then they run at planned budget, so no extension money is spent before the decision.
  - **A week with no schedule entry** (schedule missing, or a run date after the last test week) blocks every row with "no recommendation: check with the test owner". The tool never falls back to observational advice mid-test.
  - **Guardrails:** a metric beyond its threshold for 2 consecutive weeks (exactly a week apart; a missing week breaks the run), counted from the first test week, fires the stop rule. The market's row then says **"stop test in this market: revert to planned budget now"**, with the week it fired, even in a week the schedule has no entry for. The stop stays in force even if the metric recovers, until you set a resume date for the market in `guardrail_resumed`. A resume date lifts the stop for the weekly instruction only: the readout still counts the stop as having fired.
  - **Guardrails that can't be checked are never shown as ok.** If the thresholds file is missing, unreadable or malformed, every running row says the guardrails could not be checked. If it has no usable threshold for a market, that market's guardrails say "not checked". If the schedule is missing, the test weeks can't be dated, so no stop is computed (an old breach must never read as a test stop) and the schedule-gap message applies. In each case a warning gives the reason, and a readout Go is blocked until the guardrails can be checked.
  - **Alerts and one-week breaches** appear in "What to do this week" only while the test runs.
  - **If the first test week arrives while `experiment_status` is still `not_started`,** the ads rows and the summary tell you to set it to `running`.
- **After the readout,** enter the results and V in the settings. The tool then applies the test's rules (no extra week of waiting: these are test results, not weekly noise):
  - **Go:** net value is clearly positive and no guardrail stop fired during the test (resumed stops count, and so do guardrails that could not be checked). Cut 20–35%, sized from the measured cost per lost activation, and stage the rollout. If a stop fired, the Go is blocked: keep the budget and review the stop first.
  - **Stop:** net value is clearly negative, or the profit gain isn't positive. Keep the budget.
  - **Missing inputs:** if V or the D(V) interval isn't entered, the ads rows name the missing fields. For the paid tier, all three E3 fields are needed (`E3_cp_low`, `E3_cp_high`, `E3_act_low_pp`); a missing activation lift gives "no recommendation", not a failed lift.
  - **Hold:** the result is unclear. Keep the budget, re-read the cohorts at 90 days, and consider a city-level test.

**Confidence labels:**
- **Supported by evidence:** the rule's conditions are met, and the recommendation has held in 2 recorded runs on different data weeks. Re-running or re-recording the same file never counts as a second run.
- **Emerging, not yet stable:** the conditions are met, but this is the first data week with this result. Wait for next week's data.
- **Test protocol:** the Part 2 test sets the action (budgets at plan and tiers held before the test, the schedule and guardrail stops while it runs). Follow it.
- **Test result: no wait** (stability column): a read-out rule applied to entered test results, so it doesn't wait for a second data week.
- **Scenario needing validation:** it depends on an assumption that hasn't been tested yet.
- **30-day only:** V isn't set, so value after day 30 isn't counted.

**The "changed since last run" column** tells you what moved since last week.

## Settings (tool/config.yaml)

| Setting | What it changes |
|---|---|
| `experiment_status` | `not_started`, `running` or `read_out`. Switches the ads and tier rules above. An unknown value is treated as `not_started`, with a warning. |
| `experiment_schedule` | The Part 2 schedule, saying which markets are cut in which week. Also sets the dates of the pre-test tier hold. |
| `pretest_hold_from` | First week of the Part 2 pre-period (default 2026-09-14). Tiers are held at 25% each from here to the last test week. `null` switches the hold off. |
| `test_owner` | Name of the Part 2 test owner, shown in the ads advice. |
| `extension_triggered` | `unknown`, `yes` or `no`. Set after the 31 Mar 2027 interim. Extension blocks cut ads only if `yes`. |
| `guardrail_resumed` | `market: YYYY-MM-DD`. Lifts a guardrail stop for that market's weekly instruction; only breaches after the date count. The readout still counts the earlier stop. |
| `experiment_results` | Enter the test's intervals after the readout: D(V), E1, E2, and E3 for the paid tier. |
| `e3_margin` | The E3 non-inferiority margin, −EUR 0.50 per signup (Part 2). |
| `v_breakeven_cap` | EUR 100. With V not set, a tier change whose choice flips at a V at or below this is only a scenario. |
| `V` | Finance's value of an activated user after day 30. Blank means 30-day only. |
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
- **Claiming that ads and discounts interact causally** before the Part 2 experiment reads out. Everything before then is observational.
- **Judging ad efficiency by discount tier.** Ad spend is split across tiers in proportion to signups, so it can't be measured.
- **Markets or channels that aren't in the data.**
- **Weeks that fail validation.**
- **Changing budgets or tiers in test markets while the experiment runs.** It would invalidate the test.
