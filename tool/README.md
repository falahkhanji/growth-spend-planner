# Weekly growth spend planner: ads budget and first-order discounts

A weekly decision tool for the delivery growth marketing lead. Load the latest cohort file and it tells you:
- what to do with each market's paid ads budget;
- which first-order discount tier to use in each market and channel.

It checks the data first, and says plainly when a recommendation can't be trusted.

## What you get

Every row (ads budget per market; discount tier per market and channel) gives two answers:
- **What the data says:** the evidence-based action. It is sized in EUR of 30-day contribution profit (CP), activations and repeat customers per week, with its evidence and its assumptions (marked ASSUMPTION).
- **What to do this week:** the instruction, including an EUR ads budget per market. It can differ from what the data says, when the Paid ads switchback test's protocol or a stale file overrides it. The row then says what holding costs.

Each answer carries a label:

| Label | Meaning |
|---|---|
| **Supported by evidence** | The rule's conditions hold, and the answer is the same with the latest week removed. You can act on it. |
| **Scenario needing validation** | Sized, but it rests on a stated assumption (observational ad effects, or tiers not confirmed as randomly assigned). It names the experiment that would settle it. |
| **Emerging, not yet stable** | The answer changed with one week less data. Wait for next week. |
| **Withheld** | A check failed or the evidence is too weak. The row says why, and what would bring the advice back. |
| **Test protocol** | The experiment sets the action: budgets at plan, tiers held, the test schedule, guardrail stops. |

## Run it

**Hosted (recommended for the marketing lead):**
1. Open the app link from whoever hosts it (an analyst, or the team's approved host). No deployed URL is published here yet.
2. Upload this week's cohort file in the left panel.
3. Check the run date.

**Locally (analyst, once):**
```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run tool/app.py
```

**Try the bundled sample:** set the run date to 8 Aug 2026, when the sample file would have been current. On today's date the tool correctly warns that the file is about 16 weeks old.

## Read the page, top to bottom

1. **What to do this week:** actions in priority order. Stale-file warnings and stops come first, then the ads budget per market, then tiers, then what is withheld and why.
2. **Validation line:**
   - green: every check passed;
   - yellow: warnings, with how many rows they withhold;
   - red: a check failed, so don't act on the affected rows.
3. **Trend per market:** interactive charts of CP per signup, activation, signups and ad spend.
4. **Recommendations:** the full tables, with evidence, assumptions and the rule applied.
5. **Validation details:** every check. This section opens by itself when a check fails.

**Download recommendations (CSV)** keeps a copy. **Record this as this week's run** lets next week show what changed.

## Input file

One row per cohort week × market × channel × discount tier, as `.xlsx` or CSV. Upload either one full-history file, or a history file plus the new week.

Required columns:
- `cohort_week`, `market_id`, `acquisition_channel`, `discount_depth_pct`;
- `perf_ad_spend`, `activation_spend`;
- `signups`, `activated_users_14d`, `repeat_users_30d`, `gmv_30d`, `contribution_profit_30d`.

`cp_margin_30d_pct` is optional; if present, it is checked. New markets, channels or tiers appear automatically.

## How recommendations are made

- **Discount tier (per market and channel):**
  - Over the last 8 complete weeks, each tier is scored on pooled 30-day CP per signup, plus repeat customers per signup × their value after day 30.
  - The best tier is recommended only if all of these hold: it wins in at least 80% of week-resampled versions; it beats the runner-up by a clear margin; and no check failed for that market and channel.
  - The recommended step moves half of the other tiers' signups to the best tier.
- **Ads budget (per market):**
  - The tool estimates how one extra euro of weekly ads changes 30-day CP and paid and net activations. It pools markets, with market fixed effects and trends.
  - A 20% and a 35% cut are sized from that estimate, together with the value of an activated user above which a cut stops paying off.
- **This week's instruction** follows the Paid ads switchback test:
  - in its pre-period, budgets stay at plan and tiers are held at 25% each;
  - while it runs, its schedule and guardrail stops apply;
  - after the readout, its decision rules apply.

## When it won't advise

Every run checks:
- schema;
- duplicates and restated rows;
- funnel logic;
- ad spend on the organic channel;
- the stored CP margin;
- CP net of both spends;
- whether 30-day results are complete;
- latest-week outliers;
- tier labels that serve a different offer, such as Market_C's 45% tier in Feb–Apr 2026.

A failure withholds or downgrades only the affected rows, and says why. A file more than 2 weeks out of date gets "load the latest file", and no tier change is advised.

## Assumptions behind the numbers

- **Value after day 30:** an engaged customer keeps ordering for 6.2 months (range 3.1–9.9). This is an ASSUMPTION benchmarked on published delivery-platform retention. It gives about EUR 45 per paid and EUR 53 per organic activated user, valued on repeat customers. Advice that flips inside the range is labelled a scenario.
- **Ads effects:** estimated from observational market-week variation, pooled across markets, and assumed linear up to a 35% cut. They become evidence only at the Paid ads switchback test's readout.
- **Tier advice:** a scenario until ops confirm tiers are assigned at random (`tier_assignment_random`).
- **Planned budget:** the 8-week average spend, unless set in `planned_budget`.

## Settings

All settings are in `tool/config.yaml`, and every line has a comment. The most used:
- `experiment_status`
- `planned_budget`
- `tier_assignment_random`
- `extension_triggered`
- `experiment_results`, after the readout
- `engaged_months_after_day30`

Every threshold and the reason for its default: `outputs/part3/thresholds.md`.

## Don't use it for

- **Long-term budgets on 30-day profit alone.** Value after day 30 is an assumption until 90-day data exists.
- **Claiming that ads and discounts interact causally** before the test reads out.
- **Acting on a scenario as if it were supported.**
- **Judging ad efficiency by discount tier.** Ad spend is split across tiers in proportion to signups, so it can't be measured.
- **Changing budgets or tiers in test markets while the test runs.** It would invalidate the test.

## Privacy and this demo

This repository is a public demo. It bundles the take-home's synthetic sample file in `inputs/`, so don't upload real cohort data to it: files uploaded to the hosted demo are processed on Streamlit's servers. For real use, host the tool internally, or on a company-approved host with sign-in. The app saves only `tool/state/run_history.json` (the recommendations, not the data); on Streamlit Community Cloud it resets when the app restarts.

---

Every check, rule, label and setting is documented in [REFERENCE.md](REFERENCE.md).
