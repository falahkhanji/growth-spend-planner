"""Weekly growth spend planner: ads budget and first-order discounts: Streamlit interface.

Run:  .venv/bin/streamlit run tool/app.py
All calculations and rules live in tool/logic.py; settings in tool/config.yaml.
"""
import sys
import tempfile
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import logic  # noqa: E402

CONFIG = HERE / "config.yaml"
STATE = HERE / "state"
SAMPLE = HERE.parent / "inputs" / "delivery_growth_cohorts_weekly_30d_v2.xlsx"
ICON = {"pass": "✅", "info": "ℹ️", "warn": "⚠️", "fail": "⛔"}
C_ORG, C_PAID, INK2 = "#257de0", "#f47230", "#666666"

st.set_page_config(page_title="Weekly growth spend planner", layout="wide")
st.title("Weekly growth spend planner: ads budget and first-order discounts")
st.caption("Load the latest cohort file in the sidebar. For each market and channel the tool says what the data supports "
           "(with its evidence, size and assumptions) and what to do this week, and says when it can't recommend anything. "
           "Every rule and threshold is in tool/config.yaml and tool/logic.py.")

# ---------------- inputs ----------------
with st.sidebar:
    st.header("1. Data")
    uploads = st.file_uploader("Cohort file(s): a full history, or a history plus an appended week (xlsx or csv)",
                               type=["xlsx", "csv"], accept_multiple_files=True)
    use_sample = st.checkbox("Use the bundled sample file instead", value=not uploads)
    st.header("2. Run date")
    as_of = st.date_input("Recommendations are for the week after this date", value=pd.Timestamp.today())
    st.caption("Maturity (which weeks count for 30-day metrics) is measured from this date.")

sources = [(u.name, u) for u in uploads] if uploads and not use_sample else [(SAMPLE.name, SAMPLE)]
cfg = logic.load_config(CONFIG, {"as_of": str(as_of)})

# restatements need a decision before anything else runs
probe, rep = logic.load_inputs(sources)
if len(rep.restatements):
    st.error(f"{len(rep.restatements)} rows were restated: the same key appears with different values. "
             "Nothing runs until you choose which version to use.")
    st.dataframe(rep.restatements, width="stretch")
    choice = st.radio("Use which version?", ["(choose)", "latest", "earliest"], horizontal=True)
    if choice == "(choose)":
        st.stop()
    cfg["restatement_use"] = choice
    for _, f in sources:
        if hasattr(f, "seek"):
            f.seek(0)

res = logic.run_pipeline(sources, cfg, STATE, save_history=False)

with st.sidebar:
    st.header("3. Settings in use (read-only)")
    st.write(f"**Experiment status:** {cfg['experiment_status']}")
    st.write(f"**V (after-day-30 value):** {cfg['V'] if cfg['V'] is not None else 'not set → 30-day only'}")
    st.write(f"**Tier assignment random:** {cfg['tier_assignment_random']}")
    with st.expander("All settings"):
        st.json({k: v for k, v in cfg.items() if not str(k).startswith("_")})
    st.caption("Edit tool/config.yaml to change these, then rerun.")

# ---------------- 1. what to do this week (top) ----------------
summ = logic.action_summary(res, cfg)
fails = [c for c in res.checks if c.status == "fail"]
warn_checks = [c.name for c in res.checks if c.status == "warn"]
with st.container(border=True):
    st.subheader("What to do this week")
    st.markdown("\n".join(f"{i}. {'**' + t + '**' if i == 1 else t}" for i, t in enumerate(summ["do"], 1)))
    if summ.get("says"):
        st.markdown("**What the data says** (labelled; sized per week)\n" + "\n".join(f"- {t}" for t in summ["says"]))
    if summ["ask"]:
        st.markdown("**Open inputs that unlock advice**\n" + "\n".join(f"- {t}" for t in summ["ask"]))
    if summ["data"]:
        st.caption(summ["data"] + " The full tables and their evidence are under Recommendations below.")

# validation status: one line (green / yellow / red); the full panel is at the bottom
n_withheld = int(res.recs.rule_applied.astype(str).str.contains("validation:|blocked").sum()) if "rule_applied" in res.recs else 0
withheld_txt = f" {n_withheld} recommendation(s) are withheld because of them." if n_withheld else ""
if fails:
    st.error(f"Validation: {len(fails)} check(s) failed ({', '.join(c.name for c in fails)})"
             + (f"; warnings: {', '.join(warn_checks)}" if warn_checks else "") + "." + withheld_txt
             + " Affected recommendations are withheld or downgraded below. Details: 'Validation details' at the bottom (opened).")
elif warn_checks or res.warnings:
    st.warning("Validation: no blocking failure, but read these before acting: "
               + "; ".join(w.rstrip(".") for w in warn_checks + res.warnings) + "." + withheld_txt
               + " Details: 'Validation details' at the bottom of the page.")
else:
    st.success("Validation: all checks passed. Details: 'Validation details' at the bottom of the page.")

# ---------------- 2. trend per market (interactive) ----------------
st.header("Trend per market")
if res.report.missing_columns:
    st.info("No trend: the file is missing required columns (see Validation details below).")
else:
    td = logic.trend_data(res.data, cfg)
    paid = logic.paid_channels(res.data)
    METRICS = {"30-day CP per signup (EUR)": "cp_per_signup", "14-day activation rate": "activation_rate_14d",
               "Signups": "signups", "Paid ad spend (EUR)": "perf_ad_spend"}
    k1, k2, k3 = st.columns([2, 3, 2])
    metric_label = k1.selectbox("Metric", list(METRICS), index=0)
    all_m = sorted(td.market_id.unique())
    pick_m = k2.multiselect("Markets", all_m, default=all_m)
    pick_c = k3.multiselect("Channels", sorted(td.acquisition_channel.unique()), default=sorted(td.acquisition_channel.unique()))
    col = METRICS[metric_label]
    d = td[td.market_id.isin(pick_m) & td.acquisition_channel.isin(pick_c)].copy()
    if col == "perf_ad_spend":
        d = d[d.acquisition_channel.isin(paid)]
    d["value"] = d[col].astype(float)
    d["week_end"] = d.cohort_week + pd.Timedelta(days=7)
    d["cut_week"] = d["cut_week"].fillna(False).astype(bool) if "cut_week" in d else False   # set in logic.trend_data
    if d.empty:
        st.info("Pick at least one market and channel.")
    else:
        fmt = ".1%" if col == "activation_rate_14d" else ",.2f" if col == "cp_per_signup" else ",.0f"
        legend_pick = alt.selection_point(fields=["acquisition_channel"], bind="legend")
        zoom = alt.selection_interval(bind="scales", encodings=["x"])
        base = alt.Chart(d)
        line = base.mark_line(point=alt.OverlayMarkDef(size=18), strokeWidth=1.8).encode(
            x=alt.X("cohort_week:T", title="Cohort week (starting Monday)",
                    scale=alt.Scale(nice="month"),                          # whole months, so the first month is labelled
                    axis=alt.Axis(format="%b %Y", tickCount="month", labelOverlap=True, labelFlush=False)),
            y=alt.Y("value:Q", title=metric_label, axis=alt.Axis(format=fmt)),
            color=alt.Color("acquisition_channel:N", title="Channel",
                            scale=alt.Scale(domain=[c for c in sorted(td.acquisition_channel.unique())],
                                            range=[C_PAID if c in paid else C_ORG for c in sorted(td.acquisition_channel.unique())])),
            opacity=alt.condition(legend_pick, alt.value(1), alt.value(0.15)),
            tooltip=[alt.Tooltip("market_id:N", title="Market"), alt.Tooltip("acquisition_channel:N", title="Channel"),
                     alt.Tooltip("cohort_week:T", title="Week"), alt.Tooltip("value:Q", title=metric_label, format=fmt),
                     alt.Tooltip("signups:Q", title="Signups", format=",.0f")],
        ).add_params(legend_pick, zoom)
        layers = [line]
        if d.cut_week.any():
            layers.insert(0, base.transform_filter(alt.datum.cut_week).mark_rect(color=C_PAID, opacity=0.12)
                          .encode(x="cohort_week:T", x2="week_end:T"))
        chart = (alt.layer(*layers).properties(width=460, height=240)          # two markets per row
                 .facet(facet=alt.Facet("market_id:N", title=None, header=alt.Header(labelFontSize=13, labelFontWeight="bold")),
                        columns=2)
                 .resolve_scale(x="shared", y="shared")
                 .resolve_axis(x="independent"))                            # draw the date axis under every chart, not only the bottom row
        st.altair_chart(chart)
        st.caption("Hover for values; click a channel in the legend to highlight it; drag or scroll to zoom the weeks "
                   "(double-click resets). 30-day CP is drawn only for weeks with complete 30-day results; recent weeks show "
                   "14-day activation as an early signal. Shaded weeks are experiment cut weeks when the data overlaps the test.")

# ---------------- 3. recommendations ----------------
st.header("Recommendations")
recs = res.recs
st.caption("Each row gives two answers. **What the data says** (data_says, data_label) is the evidence-based action and how "
           "sure it is: *supported by evidence* (the rule's conditions hold and the answer is the same with the latest complete "
           "week removed), *emerging, not yet stable* (the answer changed when that week was removed: wait a week), *scenario "
           "needing validation* (it rests on an untested assumption, named in the assumptions column; the proposed experiment "
           "column says how to test it), *withheld* (the data can't support a recommendation; the rule column says why), or, "
           "while the test runs, *test protocol* (the test measures this lever, so no observational advice is given). "
           "Ads sizes are illustrative central estimates from observational data, not forecasts. "
           "**This week** (action, target, confidence) is what to do now; it differs when the experiment's protocol or a stale "
           "file overrides the data, and the sizing column then says what holding costs. Anything not from the file is marked "
           "ASSUMPTION.")
cols = ["market_id", "acquisition_channel", "data_says", "data_label", "action", "target", "confidence", "sizing",
        "evidence", "assumptions", "proposed_experiment", "uncertainty", "comparison", "stability", "changed_since_last_run",
        "labels", "rule_applied"]
st.subheader("Ads budget (one per market)")
st.caption(logic.ADS_CAVEAT)
st.dataframe(recs[recs.level.str.startswith("ads")][[c for c in cols if c in recs]], width="stretch", hide_index=True)
st.subheader("Discount tier (one per market and channel)")
st.dataframe(recs[recs.level == "discount tier"][[c for c in cols if c in recs]], width="stretch", hide_index=True)

c1, c2 = st.columns(2)
with c1:
    st.download_button("Download recommendations (CSV)", logic.export_table(res, cfg).to_csv(index=False),
                       file_name=f"recommendations_{as_of}.csv", mime="text/csv")
with c2:
    cw = pd.to_datetime(res.data["cohort_week"], errors="coerce") if "cohort_week" in res.data else pd.Series(dtype="datetime64[ns]")
    data_week = str(cw.max().date()) if cw.notna().any() else None
    if data_week is not None and data_week in logic.recorded_weeks(STATE):
        st.caption(f"Data up to {data_week} is already recorded. Recording again replaces that entry; "
                   "it does not count as another week.")
    if st.button("Record this as this week's run", disabled=data_week is None or bool(res.report.missing_columns),
                 help="Disabled when the file is blocked by missing columns: nothing would be recorded."):
        logic.run_pipeline(sources, cfg, STATE, save_history=True, run_label=f"app {as_of}")
        st.success(f"Recorded for data up to {data_week}. Next week's run will show what changed since this one.")

if len(res.guardrails):
    st.header("Experiment guardrails")
    st.caption("A stop fires when a metric is beyond its threshold for 2 weeks in a row, counted from the first test week. "
               "It stays in force until guardrail_resumed in tool/config.yaml gives the market a resume date.")
    st.dataframe(res.guardrails, width="stretch", hide_index=True)

# ---------------- 4. metrics ----------------
with st.expander("Metrics behind the recommendations (trailing window of mature weeks)"):
    st.caption(logic.LOADED_COST_NOTE)
    st.dataframe(res.metrics.drop(columns=["fully_loaded_cost_note"], errors="ignore").round(3), width="stretch", hide_index=True)
    st.dataframe(res.bootstrap.round(3), width="stretch", hide_index=True)
    if res.pooled_ads:
        st.write("Ads evidence:", res.pooled_ads.get("source"),
                 f"marginal EUR {res.pooled_ads['marginal_cost']:.0f} per paid activation" if res.pooled_ads.get("available") else "")
        if res.pooled_ads.get("slopes"):
            st.dataframe(pd.DataFrame([{"outcome per extra EUR 1 of weekly ads": k, "estimate": v[0], "low (95%)": v[1], "high (95%)": v[2]}
                                       for k, v in res.pooled_ads["slopes"].items()]).round(4), width="stretch", hide_index=True)
    st.dataframe(res.ads_avg.round(1), width="stretch")

# ---------------- 5. validation details (last; opens by itself when a check fails) ----------------
with st.expander("Validation details" + (f": {len(fails)} failed" if fails else ""), expanded=bool(fails)):
    st.dataframe(pd.DataFrame([{"": ICON[c.status], "check": c.name, "status": c.status, "detail": c.detail} for c in res.checks]),
                 width="stretch", hide_index=True)
    for w in res.warnings:
        st.warning(w)
    if "tier_integrity" in res.artefacts and len(res.artefacts["tier_integrity"]):
        st.caption("Tier integrity details")
        st.dataframe(res.artefacts["tier_integrity"], width="stretch")

st.caption(f"Experiment: {logic.exp_name(cfg)} (ID {cfg.get('experiment_id') or '-'}), status {cfg['experiment_status']}.")
