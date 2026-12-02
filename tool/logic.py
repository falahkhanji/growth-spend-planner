"""Weekly growth spend planner: ads budget and first-order discounts: all calculations, checks and recommendation rules.

Every market x channel row gives two answers: what the data says (labelled supported by evidence, scenario needing
validation, emerging or withheld, with its sizing and assumptions) and what to do this week (which the experiment's
protocol or a stale file can override; the row then says what holding costs).

The Streamlit app (tool/app.py) only calls run_pipeline() and displays what it returns, so every
rule a growth marketing lead might ask about is in this file or in tool/config.yaml.

Conventions (from CLAUDE.md):
- Ratios are pooled: sum of numerator / sum of denominator over the rows in a group.
- contribution_profit_30d (CP) is already net of activation_spend and perf_ad_spend. Never subtract again.
- Ad spend is allocated pro rata to signups across tiers, so ad efficiency by tier is NOT observable.
  The tool never shows or implies it.
- Markets, channels and tiers are read from the data, never hard-coded. The paid channel is the
  channel that carries ad spend.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

KEY = ["cohort_week", "market_id", "acquisition_channel", "discount_depth_pct"]
NUM = ["perf_ad_spend", "signups", "activation_spend", "activated_users_14d", "repeat_users_30d",
       "gmv_30d", "contribution_profit_30d"]
REQUIRED = KEY + NUM
CP_MARGIN_COL = "cp_margin_30d_pct"          # optional; checked if present

ADS_CAVEAT = ("Ads advice rests on 30-day CP and on week-to-week variation in each market's ad spend only (observational: "
              "ad spend was never randomised). Ad efficiency by discount tier is not observable (ad spend is split pro rata "
              "across tiers). Organic has no ad spend, so each market has one ads row.")
LOADED_COST_NOTE = ("Ad spend is split pro rata across tiers, so tier differences in fully loaded cost come only "
                    "from activation rates, not from ad efficiency.")

# Labels for what the data says (column data_label) and for this week's instruction (column confidence)
SUPPORTED, SCENARIO, WITHHELD, EMERGING = ("supported by evidence", "scenario needing validation", "withheld",
                                           "emerging, not yet stable")
PROTOCOL = "test protocol"


def exp_name(cfg) -> str:
    """The experiment's name as rows and the page show it (config: experiment_name)."""
    return str(cfg.get("experiment_name") or "experiment")


def hold_action(cfg) -> str:
    return f"hold for the {exp_name(cfg)}"


def schedule_action(cfg) -> str:
    return f"follow the {exp_name(cfg)} schedule"


def eur(x) -> str:
    """EUR amount for row text: 'EUR 11.6k' or 'EUR 950', with a sign when asked by the caller."""
    return f"EUR {x / 1000:,.1f}k" if abs(x) >= 1000 else f"EUR {x:,.0f}"


def seur(x) -> str:
    return ("+" if x >= 0 else "-") + eur(abs(x))


def pays_off(d_cp, d_act) -> str:
    """When a change with 30-day CP change d_cp and activation change d_act pays off, by the value V of an activated
    user after day 30 (net value = d_cp + V x d_act), worded from the signs so it is never a negative or empty threshold."""
    if d_cp > 0 and d_act < 0:
        return f"pays off if an activated user is worth less than EUR {d_cp / -d_act:,.0f} after day 30"
    if d_cp < 0 and d_act > 0:
        return f"pays off if an activated user is worth more than EUR {-d_cp / d_act:,.0f} after day 30"
    if d_cp >= 0 and d_act >= 0:
        return "pays off at any value of an activated user"
    return "does not pay off at any value of an activated user"


def hold_cost(d_cp, d_act, Vs, unit="activations", vals=None, net_of="activations") -> str:
    """What holding (not making a change worth d_cp of 30-day CP and d_act activations, or repeaters, a week) costs, in plain
    words. vals: (label, EUR per unit) pairs for the net; default V = v per activation for each v in Vs."""
    cp = f"gives up {eur(abs(d_cp))} of 30-day CP" if d_cp >= 0 else f"avoids losing {eur(abs(d_cp))} of 30-day CP"
    act = (f"keeps {abs(d_act):,.0f} {unit} the change would lose" if d_act < 0
           else f"gives up {abs(d_act):,.0f} {unit} the change would add")
    vals = vals if vals is not None else [(f"V = {v:g}", v) for v in Vs]
    net = "; ".join(f"at {lab} {'costs' if d_cp + v * d_act >= 0 else 'gains'} {eur(abs(d_cp + v * d_act))}" for lab, v in vals)
    return f" Holding {cp} a week and {act}, if this leaning is right" + (f"; net of {net_of}, holding {net} a week." if net else ".")


# =============================================================================================
# Config
# =============================================================================================
VALID_STATUS = ("not_started", "running", "read_out")


def load_config(path: str | Path, overrides: dict | None = None) -> dict:
    """Read config.yaml, resolve relative file paths against the config folder, apply overrides."""
    path = Path(path)
    cfg = yaml.safe_load(path.read_text())
    for k, v in (overrides or {}).items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k] = {**cfg[k], **v}
        else:
            cfg[k] = v
    for k in ("experiment_schedule", "guardrail_thresholds"):     # relative paths resolve against the config folder
        if cfg.get(k) and not Path(cfg[k]).is_absolute():
            cfg[k] = str((path.parent / cfg[k]).resolve())
    raw = cfg.get("experiment_status")
    st = str(raw or "not_started").strip().lower().replace(" ", "_").replace("-", "_")
    cfg["config_warnings"] = []
    if st not in VALID_STATUS:
        cfg["config_warnings"].append(f"experiment_status '{raw}' is not one of {', '.join(VALID_STATUS)}: treated as "
                                      "not_started (budgets at plan, tiers held in the pre-period).")
        st = "not_started"
    cfg["experiment_status"] = st
    for key in ("extension_triggered", "tier_assignment_random"):     # YAML reads bare yes/no as True/False
        v = cfg.get(key)
        v = "yes" if v is True else "no" if v is False else str(v if v is not None else "unknown").strip().lower()
        if v not in ("unknown", "yes", "no"):
            cfg["config_warnings"].append(f"{key} '{cfg.get(key)}' is not one of unknown, yes, no: treated as unknown.")
            v = "unknown"
        cfg[key] = v
    plan = cfg.get("planned_budget") or {}
    if not isinstance(plan, dict):
        cfg["config_warnings"].append(f"planned_budget '{plan}' is not a list of market: EUR per week; ignored (plan = recent average spend).")
        plan = {}
    clean = {}
    for m, v in plan.items():
        x = pd.to_numeric(str(v).replace(",", "").replace("_", "").strip(), errors="coerce") if v not in (None, "") else np.nan
        if pd.notna(x) and x > 0:
            clean[m] = float(x)
        elif v not in (None, ""):
            cfg["config_warnings"].append(f"planned_budget for {m} ('{v}') is not a positive number of EUR: ignored, so {m} uses "
                                          "its recent average spend as the plan.")
    cfg["planned_budget"] = clean
    return cfg


def as_of_date(cfg) -> pd.Timestamp:
    v = cfg.get("as_of", "today")
    return pd.Timestamp(dt.date.today()) if v in (None, "today") else pd.Timestamp(v)


# =============================================================================================
# Loading: one or more files (full history, or history + appended week)
# =============================================================================================
@dataclass
class LoadReport:
    missing_columns: list = field(default_factory=list)
    type_errors: list = field(default_factory=list)
    missing_keys: int = 0
    duplicates_identical: int = 0
    restatements: pd.DataFrame = field(default_factory=pd.DataFrame)
    restatement_resolution: str | None = None
    files: list = field(default_factory=list)


def read_table(src, name: str) -> pd.DataFrame:
    """Read xlsx or csv from a path or an uploaded file object."""
    suffix = Path(name).suffix.lower()
    if hasattr(src, "seek"):
        src.seek(0)
    if suffix in (".xlsx", ".xls"):
        return pd.read_excel(src)
    if suffix == ".csv":
        return pd.read_csv(src)
    raise ValueError(f"{name}: only .xlsx and .csv are accepted")


def load_inputs(sources, restatement_use: str | None = None) -> tuple[pd.DataFrame, LoadReport]:
    """sources: list of (name, path_or_file). Later files can append weeks to earlier ones.

    Duplicate keys with identical values are dropped. Duplicate keys with changed values are
    restatements: they are reported and the run is blocked unless restatement_use is
    'latest' (use the later file's row) or 'earliest'.
    """
    rep = LoadReport(files=[n for n, _ in sources])
    frames = []
    for order, (name, src) in enumerate(sources):
        d = read_table(src, name)
        d["_source"] = name
        d["_order"] = order
        frames.append(d)
    df = pd.concat(frames, ignore_index=True, sort=False)

    rep.missing_columns = [c for c in REQUIRED if c not in df.columns]
    if rep.missing_columns:
        return df, rep

    # types
    df["cohort_week"] = pd.to_datetime(df["cohort_week"], errors="coerce")
    for c in NUM + [CP_MARGIN_COL] if CP_MARGIN_COL in df.columns else NUM:
        coerced = pd.to_numeric(df[c], errors="coerce")
        bad = coerced.isna() & df[c].notna()
        if bad.any():
            rep.type_errors.append(f"{c}: {int(bad.sum())} non-numeric values")
        df[c] = coerced
    df["discount_depth_pct"] = pd.to_numeric(df["discount_depth_pct"], errors="coerce")
    miss = df[KEY].isna().any(axis=1)
    rep.missing_keys = int(miss.sum())
    df = df[~miss].copy()

    # duplicates and restatements
    dup = df.duplicated(KEY, keep=False)
    if dup.any():
        groups = df[dup].groupby(KEY)
        restated = []
        drop_idx = []
        for key, g in groups:
            vals = g[NUM].round(6)
            if (vals.nunique() <= 1).all():
                drop_idx += list(g.index[1:])
                rep.duplicates_identical += len(g) - 1
            else:
                changed = [c for c in NUM if g[c].round(6).nunique() > 1]
                restated.append({"cohort_week": key[0].date(), "market_id": key[1], "acquisition_channel": key[2],
                                 "discount_depth_pct": key[3], "changed_columns": ", ".join(changed),
                                 "versions": " | ".join(f"{r['_source']}: " + ", ".join(f"{c}={r[c]}" for c in changed)
                                                        for _, r in g.iterrows())})
                if restatement_use in ("latest", "earliest"):
                    keep = g["_order"].idxmax() if restatement_use == "latest" else g["_order"].idxmin()
                    drop_idx += [i for i in g.index if i != keep]
        df = df.drop(index=drop_idx)
        rep.restatements = pd.DataFrame(restated)
        rep.restatement_resolution = restatement_use if len(restated) else None
    return df.drop(columns=["_order"]).reset_index(drop=True), rep


# =============================================================================================
# Maturity
# =============================================================================================
def add_maturity(df: pd.DataFrame, cfg) -> pd.DataFrame:
    """A cohort week closes 6 days after its Monday. 30-day metrics are mature once the cohort is
    30 days past close plus the data lag; 14-day activation once 14 days past close plus the lag."""
    asof = as_of_date(cfg)
    close = df["cohort_week"] + pd.Timedelta(days=6)
    lag = cfg["data_lag_days"]
    df = df.copy()
    df["mature30"] = close + pd.Timedelta(days=cfg["maturity_days_30d"] + lag) <= asof
    df["mature14"] = close + pd.Timedelta(days=cfg["maturity_days_14d"] + lag) <= asof
    df["future"] = df["cohort_week"] > asof
    return df


def expected_newest_cohort(cfg) -> pd.Timestamp:
    """The newest Monday cohort that can have complete 30-day results on the run date (close + 30 days + data lag)."""
    d = as_of_date(cfg) - pd.Timedelta(days=6 + cfg["maturity_days_30d"] + cfg["data_lag_days"])
    return d - pd.Timedelta(days=d.weekday())


def data_age_weeks(df, cfg) -> int | None:
    """How many weeks the newest cohort in the file lags the newest cohort the run date allows (0 = up to date)."""
    if not len(df) or df.cohort_week.isna().all():
        return None
    return max(0, int((expected_newest_cohort(cfg) - df.cohort_week.max()).days // 7))


def paid_channels(df) -> list:
    s = df.groupby("acquisition_channel")["perf_ad_spend"].sum()
    return sorted(s[s > 0].index.tolist())


# =============================================================================================
# Validation
# =============================================================================================
@dataclass
class Check:
    name: str
    status: str            # pass | info | warn | fail
    detail: str
    scope: str = "none"    # all | market | cell | none: what a failure blocks or downgrades
    cells: list = field(default_factory=list)   # (market, channel) or (market, channel, tier) or (market,)


def _weekly(df, by):
    g = df.groupby(by)[NUM].sum()
    return g


def tier_integrity(df, cfg) -> pd.DataFrame:
    """Catch the Market_C pattern: a tier whose discount cost per activated user AND repeat rate both sit
    much closer to an adjacent tier's same-week value than to the tier's own level, for at least
    tier_integrity_weeks consecutive weeks. Own level = median of the tier's earlier, unflagged weeks."""
    ratio, need, base_min = cfg["tier_integrity_ratio"], cfg["tier_integrity_weeks"], cfg["tier_integrity_baseline_min"]
    d = df[df.mature30].copy()
    d["disc_per_act"] = d.activation_spend / d.activated_users_14d.replace(0, np.nan)
    d["repeat_rate"] = d.repeat_users_30d / d.activated_users_14d.replace(0, np.nan)
    out = []
    for (m, c), g in d.groupby(["market_id", "acquisition_channel"]):
        tiers = sorted(g.discount_depth_pct.unique())
        piv = {mt: g.pivot_table(index="cohort_week", columns="discount_depth_pct", values=mt) for mt in ("disc_per_act", "repeat_rate")}
        weeks = sorted(g.cohort_week.unique())
        for i, t in enumerate(tiers):
            adj = [tiers[j] for j in (i - 1, i + 1) if 0 <= j < len(tiers)]
            clean = {mt: [] for mt in piv}
            flags = []
            for w in weeks:
                vals = {mt: piv[mt].at[w, t] if (w in piv[mt].index and t in piv[mt].columns) else np.nan for mt in piv}
                flagged = False
                if all(len(clean[mt]) >= base_min for mt in piv):
                    base = {mt: np.median(clean[mt]) for mt in piv}
                    for a in adj:
                        close_to_adj = True
                        for mt in piv:
                            av = piv[mt].at[w, a] if a in piv[mt].columns else np.nan
                            if np.isnan(vals[mt]) or np.isnan(av):
                                close_to_adj = False
                                break
                            if not abs(vals[mt] - av) < ratio * abs(vals[mt] - base[mt]):
                                close_to_adj = False
                                break
                        if close_to_adj:
                            flagged = True
                            break
                flags.append(flagged)
                if not flagged:
                    for mt in piv:
                        if not np.isnan(vals[mt]):
                            clean[mt].append(vals[mt])
            # consecutive runs
            run, best_run, start, best_span = 0, 0, None, None
            for w, f in zip(weeks, flags):
                if f:
                    run += 1
                    start = w if run == 1 else start
                    if run > best_run:
                        best_run, best_span = run, (start, w)
                else:
                    run = 0
            if best_run >= need:
                out.append({"market_id": m, "acquisition_channel": c, "tier": t, "weeks_flagged": int(sum(flags)),
                            "longest_run": best_run, "from": pd.Timestamp(best_span[0]).date(),
                            "to": pd.Timestamp(best_span[1]).date()})
    return pd.DataFrame(out)


def robust_outliers(df, cfg) -> pd.DataFrame:
    """Latest mature week of each market x channel x tier vs its trailing weeks (median, MAD)."""
    K, W = cfg["outlier_robust_z"], cfg["outlier_trailing_weeks"]
    d = df[df.mature30].copy()
    d["cp_per_signup"] = d.contribution_profit_30d / d.signups
    d["act_rate"] = d.activated_users_14d / d.signups
    out = []
    for key, g in d.sort_values("cohort_week").groupby(["market_id", "acquisition_channel", "discount_depth_pct"]):
        if len(g) < W + 1:
            continue
        last, trail = g.iloc[-1], g.iloc[-(W + 1):-1]
        for mt in ("cp_per_signup", "act_rate"):
            med = trail[mt].median()
            mad = 1.4826 * (trail[mt] - med).abs().median()
            if mad == 0 or np.isnan(mad):
                continue
            z = (last[mt] - med) / mad
            if abs(z) > K:
                out.append({"market_id": key[0], "acquisition_channel": key[1], "tier": key[2],
                            "week": last.cohort_week.date(), "metric": mt, "robust_z": round(float(z), 1)})
    return pd.DataFrame(out)


def validate(df: pd.DataFrame, rep: LoadReport, cfg) -> tuple[list, dict]:
    """Return the list of checks and a dict of artefacts (tables behind the checks)."""
    checks, art = [], {}
    if rep.missing_columns:
        checks.append(Check("Schema", "fail", f"Missing columns: {', '.join(rep.missing_columns)}. Nothing can be computed.", "all"))
        return checks, art
    checks.append(Check("Schema and types", "fail" if rep.type_errors else "pass",
                        "; ".join(rep.type_errors) or f"All {len(REQUIRED)} required columns present with valid types.",
                        "all" if rep.type_errors else "none"))

    # keys
    key_detail = []
    status = "pass"
    if rep.missing_keys:
        key_detail.append(f"{rep.missing_keys} rows with a missing key were dropped")
        status = "warn"
    if rep.duplicates_identical:
        key_detail.append(f"{rep.duplicates_identical} exact duplicate rows dropped")
        status = "info" if status == "pass" else status
    if len(rep.restatements):
        if rep.restatement_resolution:
            key_detail.append(f"{len(rep.restatements)} restated rows resolved by keeping the {rep.restatement_resolution} version")
            status = "warn"
        else:
            key_detail.append(f"{len(rep.restatements)} restated rows (same key, changed values). Choose which version to use.")
            status = "fail"
    checks.append(Check("Keys, duplicates, restatements", status, "; ".join(key_detail) or "No missing or duplicate keys.",
                        "all" if status == "fail" else "none"))
    art["restatements"] = rep.restatements

    # funnel
    bad = df[(df.activated_users_14d > df.signups) | (df.repeat_users_30d > df.activated_users_14d)
             | (df[NUM].drop(columns=["contribution_profit_30d"]) < 0).any(axis=1)]
    cells = sorted({(r.market_id, r.acquisition_channel) for r in bad.itertuples()})
    checks.append(Check("Funnel logic", "fail" if len(bad) else "pass",
                        f"{len(bad)} rows break signups >= activated >= repeaters or have negative values: "
                        + ", ".join(f"{m}/{c}" for m, c in cells) if len(bad) else "repeat <= activated <= signups in every row.",
                        "cell", cells))
    art["funnel_rows"] = bad[KEY + ["signups", "activated_users_14d", "repeat_users_30d"]]

    # channel logic
    paid = paid_channels(df)
    org_bad = df[~df.acquisition_channel.isin(paid) & (df.perf_ad_spend > 0)]
    paid_bad = df[df.acquisition_channel.isin(paid) & (df.perf_ad_spend <= 0)]
    cells = sorted({(r.market_id, r.acquisition_channel) for r in pd.concat([org_bad, paid_bad]).itertuples()})
    checks.append(Check("Channel logic", "fail" if cells else "pass",
                        (f"Ad spend inconsistent with channel in {len(org_bad) + len(paid_bad)} rows" if cells
                         else f"Ad spend only in the paid channel ({', '.join(paid)})."), "cell", cells))

    # CP margin recompute
    if CP_MARGIN_COL in df.columns:
        rec = 100 * df.contribution_profit_30d / df.gmv_30d
        off = df[(rec - df[CP_MARGIN_COL]).abs() > cfg["cp_margin_tolerance"]]
        cells = sorted({(r.market_id, r.acquisition_channel) for r in off.itertuples()})
        checks.append(Check("CP margin recompute", "fail" if len(off) else "pass",
                            f"{len(off)} rows where CP / GMV differs from {CP_MARGIN_COL}" if len(off)
                            else "CP / GMV matches the stored margin in every row.", "cell", cells))
    else:
        checks.append(Check("CP margin recompute", "info", f"Column {CP_MARGIN_COL} not present; skipped."))

    # CP is net of spend: (CP + discounts + ads) / GMV should be a stable gross margin per market
    mw = df.groupby(["market_id", "cohort_week"])[NUM].sum()
    gm = (mw.contribution_profit_30d + mw.activation_spend + mw.perf_ad_spend) / mw.gmv_30d
    sd = gm.groupby(level=0).std()
    mean = gm.groupby(level=0).mean()
    bad_m = sd[sd > cfg["gross_margin_sd_max"]].index.tolist()
    checks.append(Check("CP is net of both spends", "warn" if bad_m else "pass",
                        ("Gross margin before spend is unstable in " + ", ".join(bad_m) + "; CP may not be net of spend there."
                         if bad_m else "Gross margin before spend is stable per market ("
                         + ", ".join(f"{m} {mean[m]:.0%}" for m in mean.index) + "), so CP is net of both spends."),
                        "market", [(m,) for m in bad_m]))

    # pro-rata ad allocation
    p = df[df.acquisition_channel.isin(paid)].copy()
    p["ad_per_signup"] = p.perf_ad_spend / p.signups
    spread = p.groupby(["market_id", "acquisition_channel", "cohort_week"]).ad_per_signup.agg(lambda s: s.max() / s.min() - 1)
    n_bad = int((spread > cfg["prorata_tolerance"]).sum())
    checks.append(Check("Ad spend split pro rata across tiers", "warn" if n_bad else "pass",
                        (f"{n_bad} market-weeks where ad cost per signup differs across tiers. Treat tier-level ad figures with care."
                         if n_bad else "Ad cost per signup is identical across tiers in every market-week. "
                         "Tier-level ad efficiency is therefore not observable and is never shown.")))

    # maturity
    imm30 = sorted(df.loc[~df.mature30 & ~df.future, "cohort_week"].dt.date.unique())
    imm14 = sorted(df.loc[~df.mature14 & ~df.future, "cohort_week"].dt.date.unique())
    last30 = df.loc[df.mature30, "cohort_week"].max()
    checks.append(Check("Cohort maturity", "info",
                        f"As of {as_of_date(cfg).date()}: {len(imm30)} week(s) not yet mature for 30-day metrics "
                        f"({', '.join(map(str, imm30)) or 'none'}), {len(imm14)} for 14-day activation. "
                        f"Latest mature week: {last30.date() if pd.notna(last30) else 'none'}. Immature weeks are excluded "
                        "from 30-day metrics and shown only as 14-day signals."))
    art["immature_30d_weeks"], art["immature_14d_weeks"] = imm30, imm14

    # data freshness: is the newest cohort as recent as the run date allows?
    age = data_age_weeks(df, cfg)
    if age is not None:
        exp_w = expected_newest_cohort(cfg).date()
        stale = age > cfg.get("max_data_age_weeks", 2)
        checks.append(Check("Data freshness", "warn" if stale else "pass",
                            f"Newest cohort in the file: {df.cohort_week.max().date()}. On {as_of_date(cfg).date()}, cohorts up to "
                            f"{exp_w} could already have complete 30-day results, so the file is {age} week(s) behind"
                            + (f" (more than {cfg.get('max_data_age_weeks', 2)}). What the data says is still shown, but no tier "
                               "change is advised until the latest file is loaded." if stale else "."), "none"))
        art["data_age_weeks"] = age

    # robust outliers in the latest mature week
    out = robust_outliers(df, cfg)
    cells = sorted({(r.market_id, r.acquisition_channel) for r in out.itertuples()}) if len(out) else []
    checks.append(Check(f"Latest-week outliers (|robust z| > {cfg['outlier_robust_z']:g})", "warn" if len(out) else "pass",
                        (f"{len(out)} cell-metrics in the latest mature week are outliers: "
                         + "; ".join(f"{r.market_id}/{r.acquisition_channel}/{r.tier:g} {r.metric} z={r.robust_z}" for r in out.itertuples())
                         if len(out) else "No cell's latest mature week is an outlier against its trailing weeks."),
                        "cell", cells))
    art["outliers"] = out

    # tier integrity: blocks a market x channel only if flagged weeks fall inside its current window;
    # older episodes are reported as history (they no longer affect the metrics used)
    ti = tier_integrity(df, cfg)
    win = window_rows(df, cfg)
    if len(ti):
        w0 = win.groupby(["market_id", "acquisition_channel"]).cohort_week.min()
        ti["in_window"] = [pd.Timestamp(r.to) >= w0.get((r.market_id, r.acquisition_channel), pd.Timestamp.max)
                           for r in ti.itertuples()]
    cells = sorted({(r.market_id, r.acquisition_channel) for r in ti.itertuples() if r.in_window}) if len(ti) else []
    status = "fail" if cells else ("warn" if len(ti) else "pass")
    checks.append(Check("Tier integrity (a tier behaving like its neighbour)", status,
                        ("; ".join(f"{r.market_id}/{r.acquisition_channel} tier {r.tier:g} looks like an adjacent tier for "
                                   f"{r.longest_run} weeks ({r['from']} to {r['to']})"
                                   + (" - inside the current window, recommendations for this cell are withheld" if r.in_window
                                      else " - before the current window, so current metrics are unaffected")
                                   for _, r in ti.iterrows())
                         if len(ti) else "Every tier's discount cost and repeat rate track their own level."),
                        "cell", cells))
    art["tier_integrity"] = ti
    return checks, art


# =============================================================================================
# Metrics over the trailing window of mature weeks
# =============================================================================================
def window_rows(df, cfg) -> pd.DataFrame:
    """Rows in the trailing window: the last window_weeks mature (30-day) weeks per market x channel."""
    W = cfg["window_weeks"]
    d = df[df.mature30]
    keep = []
    for _, g in d.groupby(["market_id", "acquisition_channel"]):
        weeks = sorted(g.cohort_week.unique())[-W:]
        keep.append(g[g.cohort_week.isin(weeks)])
    return pd.concat(keep) if keep else d.iloc[0:0]


def pooled(g: pd.DataFrame, V=None) -> pd.Series:
    s = g[NUM].sum()
    out = pd.Series({
        "signups": s.signups,
        "activation_rate": s.activated_users_14d / s.signups,
        "repeat_rate": s.repeat_users_30d / s.activated_users_14d,
        "discount_cost_per_activated": s.activation_spend / s.activated_users_14d,
        "fully_loaded_cost_per_activated": (s.activation_spend + s.perf_ad_spend) / s.activated_users_14d,
        "cp_per_signup": s.contribution_profit_30d / s.signups,
        "discount_per_signup": s.activation_spend / s.signups,
        "repeaters_per_signup": s.repeat_users_30d / s.signups,
    })
    if V is not None:
        out["value_per_signup"] = out.cp_per_signup + V * out.activation_rate
    return out


def value_model(df: pd.DataFrame, cfg) -> pd.DataFrame | None:
    """Value after day 30, on repeaters (users with 2+ orders in their first 30 days), per market x channel.
    From the file (all complete weeks): split 30-day GMV into a one-order user's (a) and a repeater's (b) by least squares,
    gmv_30d = a x one-order users + b x repeaters (rows differ in their mix because tiers move the repeat rate); the margin
    rate before growth spend, (CP + discounts + ads) / GMV; so the monthly margin of an engaged customer is between
    m_low = (b - a) x rate (repeat orders only) and m_high = b x rate (all month-1 orders), central m_mid.
    ASSUMPTION: L = engaged_months_after_day30, the months an engaged customer keeps ordering at that pace after day 30
    (benchmarked on published retention, see outputs/part4/v08-v09). W = m_mid x L is the value after day 30 of one
    repeater; V_est = repeat rate x W is the same per activated user. None when L isn't set (the tool then uses V)."""
    L = cfg.get("engaged_months_after_day30")
    if L in (None, "", False) or not len(df):
        return None
    L = float(L)
    rng = [float(x) for x in (cfg.get("engaged_months_range") or [L, L])]
    d = df[df.mature30]
    rows = []
    for (m, c), g in d.groupby(["market_id", "acquisition_channel"]):
        X = np.column_stack([(g.activated_users_14d - g.repeat_users_30d).to_numpy(float), g.repeat_users_30d.to_numpy(float)])
        if len(g) < 8 or np.linalg.matrix_rank(X) < 2:
            continue
        a, b = np.linalg.lstsq(X, g.gmv_30d.to_numpy(float), rcond=None)[0]
        mm = d[d.market_id == m]
        rate = (mm.contribution_profit_30d + mm.activation_spend + mm.perf_ad_spend).sum() / mm.gmv_30d.sum()
        m_low, m_high = (b - a) * rate, b * rate
        if not (m_low > 0 and a > 0):
            continue
        m_mid = (m_low + m_high) / 2
        rows.append({"market_id": m, "acquisition_channel": c, "gmv_one_order_user": a, "gmv_repeater": b, "margin_rate": rate,
                     "m_low": m_low, "m_high": m_high, "m_mid": m_mid,
                     "repeat_rate": g.repeat_users_30d.sum() / g.activated_users_14d.sum(),
                     "L": L, "L_low": rng[0], "L_high": rng[-1], "W": m_mid * L, "W_low": m_mid * rng[0], "W_high": m_mid * rng[-1]})
    if not rows:
        return None
    v = pd.DataFrame(rows).set_index(["market_id", "acquisition_channel"])
    v["V_est"] = v.repeat_rate * v.W
    return v


def _W(cfg, m, c, col="W"):
    """Value after day 30 per repeater for market x channel from the run's value model (cfg['_value']), or None."""
    v = cfg.get("_value")
    return float(v.loc[(m, c), col]) if v is not None and (m, c) in v.index else None


def cell_metrics(win: pd.DataFrame, cfg) -> pd.DataFrame:
    V = cfg.get("V")
    rows = []
    for (m, c, t), g in win.groupby(["market_id", "acquisition_channel", "discount_depth_pct"]):
        r = pooled(g, V)
        w_ = _W(cfg, m, c)
        if w_ is not None:                  # value after day 30 on repeaters overrides V x activations
            r["value_per_signup"] = r.cp_per_signup + w_ * r.repeaters_per_signup
        r["market_id"], r["acquisition_channel"], r["tier"] = m, c, t
        r["weeks_used"] = g.cohort_week.nunique()
        rows.append(r)
    met = pd.DataFrame(rows)
    if met.empty:
        return met
    # adjacent-tier marginals within market x channel
    met = met.sort_values(["market_id", "acquisition_channel", "tier"]).reset_index(drop=True)
    met["marginal_cost_per_incremental_activation"] = np.nan
    met["marginal_cp_per_extra_eur_discount"] = np.nan
    for _, g in met.groupby(["market_id", "acquisition_channel"]):
        idx = g.index.tolist()
        for a, b in zip(idx[:-1], idx[1:]):
            d_act = met.at[b, "activation_rate"] - met.at[a, "activation_rate"]
            d_disc = met.at[b, "discount_per_signup"] - met.at[a, "discount_per_signup"]
            d_cp = met.at[b, "cp_per_signup"] - met.at[a, "cp_per_signup"]
            met.at[b, "marginal_cost_per_incremental_activation"] = d_disc / d_act if d_act > 0 else np.nan
            met.at[b, "marginal_cp_per_extra_eur_discount"] = d_cp / d_disc if d_disc > 0 else np.nan
    met["fully_loaded_cost_note"] = LOADED_COST_NOTE
    cols = ["market_id", "acquisition_channel", "tier", "weeks_used", "signups", "activation_rate", "repeat_rate",
            "repeaters_per_signup", "discount_cost_per_activated", "fully_loaded_cost_per_activated", "cp_per_signup"]
    if "value_per_signup" in met:
        cols.append("value_per_signup")
    cols += ["marginal_cost_per_incremental_activation", "marginal_cp_per_extra_eur_discount", "fully_loaded_cost_note"]
    return met[cols]


def tier_bootstrap(win: pd.DataFrame, cfg) -> pd.DataFrame:
    """Per market x channel: best tier on the decision metric, how often it changes when the window's
    weeks are resampled, and the interval for the gap to the runner-up. Resampling only 8 weeks is crude;
    treat the flip rate as a stability signal, not an exact probability."""
    V = cfg.get("V")
    rng = np.random.default_rng(cfg["bootstrap_seed"])
    B, lvl = cfg["bootstrap_resamples"], cfg["ci_level"]
    out = []
    for (m, c), g in win.groupby(["market_id", "acquisition_channel"]):
        weeks = sorted(g.cohort_week.unique())
        tiers = sorted(g.discount_depth_pct.unique())
        if len(tiers) < 2 or len(weeks) < 2:
            continue
        num_cp = g.pivot_table(index="cohort_week", columns="discount_depth_pct", values="contribution_profit_30d", aggfunc="sum").reindex(weeks)[tiers].fillna(0).to_numpy()
        num_act = g.pivot_table(index="cohort_week", columns="discount_depth_pct", values="activated_users_14d", aggfunc="sum").reindex(weeks)[tiers].fillna(0).to_numpy()
        den = g.pivot_table(index="cohort_week", columns="discount_depth_pct", values="signups", aggfunc="sum").reindex(weeks)[tiers].fillna(0).to_numpy()
        num_rep = g.pivot_table(index="cohort_week", columns="discount_depth_pct", values="repeat_users_30d", aggfunc="sum").reindex(weeks)[tiers].fillna(0).to_numpy()
        w_ = _W(cfg, m, c)

        def score(rows):
            s_cp, s_act, s_den = num_cp[rows].sum(0), num_act[rows].sum(0), den[rows].sum(0)
            v = s_cp / s_den
            if w_ is not None:
                v = v + w_ * num_rep[rows].sum(0) / s_den
            elif V is not None:
                v = v + V * s_act / s_den
            return v
        point = score(np.arange(len(weeks)))
        best = int(np.argmax(point))
        runner = int(np.argsort(point)[-2])
        idx = rng.integers(0, len(weeks), size=(B, len(weeks)))
        sc = np.array([score(r) for r in idx])
        flip = float((sc.argmax(1) != best).mean())
        gap = sc[:, best] - sc[:, runner]
        lo, hi = np.quantile(gap, [(1 - lvl) / 2, 1 - (1 - lvl) / 2])
        out.append({"market_id": m, "acquisition_channel": c,
                    "metric": "value_per_signup" if (V is not None or w_ is not None) else "cp_per_signup",
                    "best_tier": tiers[best], "best_value": point[best], "runner_up_tier": tiers[runner],
                    "runner_up_value": point[runner], "gap": point[best] - point[runner], "gap_low": lo, "gap_high": hi,
                    "best_tier_flip_rate": flip, "weeks": len(weeks)})
    return pd.DataFrame(out)


def ads_evidence(df: pd.DataFrame, win: pd.DataFrame, cfg) -> tuple[pd.DataFrame, dict]:
    """Per market: average weekly ad spend and ad cost per paid activation in the window, the latest week's spend, and
    the planned budget (config planned_budget, else the window average: ASSUMPTION, the baseline the test design sizes
    its cut from). Pooled across markets and the full mature history: the change per EUR 1 of weekly paid ad spend in
    total 30-day CP, paid activations and net activations (paid + organic), from within-market variation (market fixed
    effects + market trends, HC1). The same regression as the test design's slopes table. OBSERVATIONAL."""
    paid = paid_channels(df)
    w = win[win.acquisition_channel.isin(paid)]
    per = w.groupby("market_id")[NUM].sum()
    avg = (per.perf_ad_spend / per.activated_users_14d).rename("avg_ad_cost_per_paid_activation").to_frame()
    avg["weekly_ad_spend"] = per.perf_ad_spend / w.groupby("market_id").cohort_week.nunique()
    avg["weeks"] = w.groupby("market_id").cohort_week.nunique()
    avg["window_to"] = w.groupby("market_id").cohort_week.max()
    spend = df[df.acquisition_channel.isin(paid)].groupby(["market_id", "cohort_week"]).perf_ad_spend.sum().sort_index()
    if len(spend):
        last = spend.groupby(level=0).tail(1).reset_index(level=1)
        avg["latest_week"] = last.cohort_week.reindex(avg.index)
        avg["latest_week_spend"] = last.perf_ad_spend.reindex(avg.index)
    plan = cfg.get("planned_budget") or {}
    avg["planned_budget"] = [float(plan[m]) if plan.get(m) not in (None, "") else avg.at[m, "weekly_ad_spend"] for m in avg.index]
    avg["plan_from_config"] = [plan.get(m) not in (None, "") for m in avg.index]

    pooled_est = {"available": False, "slopes": {},
                  "source": f"Part 1 pooled estimate (config): EUR {cfg['part1_marginal_cost_per_paid_activation']}"}
    d = df[df.mature30]
    if len(d):
        g = d.groupby(["market_id", "cohort_week"])
        mw = pd.DataFrame({"total_cp": g.contribution_profit_30d.sum(), "total_act": g.activated_users_14d.sum(),
                           "total_rep": g.repeat_users_30d.sum(), "ad": g.perf_ad_spend.sum()})
        pg = d[d.acquisition_channel.isin(paid)].groupby(["market_id", "cohort_week"])
        mw["paid_act"], mw["paid_rep"] = pg.activated_users_14d.sum(), pg.repeat_users_30d.sum()
        mw = mw.fillna({"paid_act": 0, "paid_rep": 0}).reset_index()
        if mw.cohort_week.nunique() >= 20 and mw.market_id.nunique() >= 2:
            try:
                import statsmodels.formula.api as smf
                mw["t"] = mw.groupby("market_id").cohort_week.rank()
                for y in ("total_cp", "paid_act", "total_act", "paid_rep", "total_rep"):
                    f = smf.ols(f"{y} ~ ad + C(market_id) + C(market_id):t", mw).fit(cov_type="HC1")
                    lo, hi = f.conf_int().loc["ad"]
                    pooled_est["slopes"][y] = (float(f.params["ad"]), float(lo), float(hi))
                b, lo, hi = pooled_est["slopes"]["paid_act"]
                pooled_est["weeks"] = int(mw.cohort_week.nunique())
                pooled_est["source"] = (f"pooled across {mw.market_id.nunique()} markets, {mw.cohort_week.nunique()} mature weeks, "
                                        "market fixed effects and trends (observational)")
                if b > 0 and lo > 0:
                    pooled_est.update({"available": True, "marginal_cost": 1 / b, "low": 1 / hi, "high": 1 / lo})
            except Exception:
                pooled_est["slopes"] = {}
    return avg, pooled_est


def ads_sizing(P: float, pe: dict, cfg) -> list:
    """Sized cut scenarios for one market: for each cut share s, cutting s x planned budget P changes total 30-day CP,
    paid activations and net activations (paid + organic) by minus the pooled slope x the cut. ASSUMPTION: linear up to
    the largest cut, and the pooled slope applies to every market. 'No organic win-back' counts the paid loss only."""
    sl = pe.get("slopes") or {}
    if not {"total_cp", "paid_act", "total_act"} <= set(sl) or not pd.notna(P):
        return []
    out = []
    for s in cfg.get("ads_scenario_cuts") or [0.20, 0.35]:
        cut = float(s) * P
        out.append({"share": float(s), "cut": cut, "d_cp": -sl["total_cp"][0] * cut,
                    "d_paid": -sl["paid_act"][0] * cut, "d_net": -sl["total_act"][0] * cut,
                    "d_rep_paid": -sl["paid_rep"][0] * cut if "paid_rep" in sl else np.nan,
                    "d_rep_net": -sl["total_rep"][0] * cut if "total_rep" in sl else np.nan})
    return out


# =============================================================================================
# Experiment schedule and guardrails
# =============================================================================================
def load_schedule(cfg) -> pd.DataFrame | None:
    """The experiment schedule (week x market -> arm, phase). None if the file is missing, unreadable, empty or lacks
    the week, market and arm columns; callers treat None as 'schedule not found' and say so."""
    p = cfg.get("experiment_schedule")
    if not p or not Path(p).exists():
        return None
    try:
        s = pd.read_csv(p)
    except Exception:
        return None
    if not {"week", "market", "arm"} <= set(s.columns):
        return None
    s["week"] = pd.to_datetime(s.week, errors="coerce")
    s = s.dropna(subset=["week"])
    if "phase" not in s:
        s["phase"] = ""
    return s if len(s) else None


def coming_week(cfg) -> pd.Timestamp:
    """The Monday on or after the run date: the week the recommendations are for."""
    d = as_of_date(cfg)
    return d + pd.Timedelta(days=(7 - d.weekday()) % 7)


def pretest_hold(cfg) -> dict | None:
    """Pre-test tier hold. Before the experiment (experiment_status not_started), tiers are held at the current
    25%-per-tier split from `pretest_hold_from` (the first pre-period week of the experiment) to the last scheduled test
    week. The experiment randomises every signup's tier (both channels) and its pre-period is the baseline, so moving
    tiers now would bias it.
    Fails closed: if the schedule file is missing, the hold has no end date and a warning is raised.
    `pretest_hold_from: null` switches the hold off. Returns None when no hold applies to the coming week."""
    start = cfg.get("pretest_hold_from")
    if cfg.get("experiment_status", "not_started") != "not_started" or start is None or start is False or str(start).strip() in ("", "0"):
        return None
    try:
        start = pd.Timestamp(start)
    except Exception:
        raise ValueError(f"pretest_hold_from '{start}' in tool/config.yaml is not a date (YYYY-MM-DD) or null")
    week = coming_week(cfg)
    sched = load_schedule(cfg)
    found = sched is not None and len(sched) > 0
    first, last = (sched.week.min(), sched.week.max()) if found else (None, None)
    if week < start or (found and week > last):
        return None
    return {"from": start, "first": first, "last": last, "schedule_found": found}


def guardrail_status(df: pd.DataFrame, cfg, test_start=None) -> pd.DataFrame:
    """Compare each market's weekly series with the experiment's guardrail thresholds (p16). A metric beyond its threshold
    for 2 consecutive weeks triggers the stop rule (revert the market to planned budget). A stop stays in force once
    fired: any 2-week breach from the first test week on counts, even if the metric has recovered since, until
    guardrail_resumed gives the market a resume date (only breaches after that date count again).
    Weekly signups use a single-week alert, not a stop."""
    resumed = cfg.get("guardrail_resumed") or {}
    p = cfg.get("guardrail_thresholds")
    if not p or not Path(p).exists():
        return pd.DataFrame()
    try:
        th = pd.read_csv(p)
        if not {"metric", "market", "threshold"} <= set(th.columns):
            return pd.DataFrame()
        th = th[~th.market.astype(str).str.startswith("historical")].copy()
        th["threshold"] = pd.to_numeric(th.threshold, errors="coerce")
    except Exception:
        return pd.DataFrame()
    paid = paid_channels(df)
    tier = cfg.get("guardrail_tier", 0.30)
    direction = {"paid30_disc_per_act": +1, "paid30_gmv_per_act": -1, "paid30_repeat_rate": -1,
                 "total_act": -1, "cp_margin": -1, "total_signups": -1}
    rows = []
    for m in sorted(df.market_id.unique()):
        res_from = pd.Timestamp(resumed[m]) if resumed.get(m) else None
        d = df[df.market_id == m]
        pc = d[d.acquisition_channel.isin(paid) & (d.discount_depth_pct.round(4) == round(tier, 4))]
        series = {
            "paid30_disc_per_act": (pc[pc.mature14].groupby("cohort_week").apply(lambda g: g.activation_spend.sum() / g.activated_users_14d.sum())),
            "paid30_gmv_per_act": (pc[pc.mature30].groupby("cohort_week").apply(lambda g: g.gmv_30d.sum() / g.activated_users_14d.sum())),
            "paid30_repeat_rate": (pc[pc.mature30].groupby("cohort_week").apply(lambda g: g.repeat_users_30d.sum() / g.activated_users_14d.sum())),
            "total_act": d[d.mature14].groupby("cohort_week").activated_users_14d.sum(),
            "cp_margin": d[d.mature30].groupby("cohort_week").apply(lambda g: g.contribution_profit_30d.sum() / g.gmv_30d.sum()),
            "total_signups": d[~d.future].groupby("cohort_week").signups.sum(),
        }
        for mt, s in series.items():
            t = th[(th.metric == mt) & (th.market == m)]
            if t.empty or pd.isna(t.threshold.iloc[0]):          # no usable threshold: say so, never "ok"
                rows.append({"market_id": m, "metric": mt, "latest_week": None, "latest_value": np.nan, "threshold": np.nan,
                             "status": "not checked: no threshold for this market", "stop_fired_week": None,
                             "fired_during_test": None})
                continue
            if len(s) == 0:                                       # no mature weeks yet: nothing to compare
                continue
            thr = float(t.threshold.iloc[0])
            s = s.sort_index()
            breach = (direction[mt] * (s - thr) > 0)
            weeks = pd.Series(s.index, index=s.index)
            consecutive = (weeks - weeks.shift(1)) == pd.Timedelta(days=7)        # a missing week breaks the run
            two = breach & breach.shift(1, fill_value=False) & consecutive         # flagged on the second breached week
            if test_start is not None:
                two = two[two.index >= pd.Timestamp(test_start) + pd.Timedelta(days=7)]   # both weeks inside the test
            ever = two[two].index.min() if two.any() else None                    # for the read-out: ignores resume dates
            live = two if res_from is None else two[two.index > res_from + pd.Timedelta(days=7)]
            fired = live[live].index.min() if live.any() else None                # in force now
            last_two = len(breach) >= 2 and bool(breach.iloc[-1] and breach.iloc[-2] and consecutive.iloc[-1])
            if mt == "total_signups":
                status, fired, ever = ("ALERT: check within 48h" if breach.iloc[-1] else "ok"), None, None
            elif fired is not None:
                status = "STOP: revert market to planned budget" + ("" if last_two else " (fired earlier; still in force)")
            else:
                status = "breach (1 week)" if breach.iloc[-1] else "ok"
                if ever is not None:
                    status += f" (a stop fired week of {ever.date()} is lifted by guardrail_resumed {res_from.date()})"
            rows.append({"market_id": m, "metric": mt, "latest_week": s.index[-1].date(), "latest_value": float(s.iloc[-1]),
                         "threshold": thr, "status": status, "stop_fired_week": fired.date() if fired is not None else None,
                         "fired_during_test": ever.date() if ever is not None else None})
    return pd.DataFrame(rows)


# =============================================================================================
# Recommendations
# =============================================================================================
CHANGE_ACTIONS = {"change discount tier", "change ads budget"}


def _cell_failures(checks, market, channel=None):
    reasons = []
    for ch in checks:
        if ch.status not in ("fail", "warn"):
            continue
        if ch.scope == "all" and ch.status == "fail":
            reasons.append(ch.name)
        elif ch.scope == "market" and (market,) in ch.cells:
            reasons.append(ch.name)
        elif ch.scope == "cell" and channel is not None and (market, channel) in ch.cells:
            reasons.append(ch.name)
    return reasons


def short_cell(m, c) -> str:
    """'Market_A', 'Paid Ads' -> 'A Paid' (labels in the action summary)."""
    return f"{str(m).replace('Market_', '')} {str(c).replace(' Ads', '')}"


def v_breakeven(met, m, c, best):
    """When V is not set, the best tier wins on 30-day CP alone. Any other tier that activates more users (and earns
    less 30-day CP per signup) overtakes it once an activated user is worth more than
    V* = (CP per signup gap) / (activation rate gap) after day 30. Returns the lowest such V* and its tier, using only
    file figures, or None when no tier activates more than the best one (then no V can reverse the ranking)."""
    if met is None or met.empty:
        return None
    g = met[(met.market_id == m) & (met.acquisition_channel == c)].copy()
    g["t"] = g.tier.round(4)
    g = g.set_index("t")
    b = round(float(best), 4)
    if b not in g.index:
        return None
    a_b, cp_b = g.at[b, "activation_rate"], g.at[b, "cp_per_signup"]
    cands = []
    for t, row in g.drop(index=b).iterrows():
        if row.activation_rate > a_b and row.cp_per_signup < cp_b:
            cands.append(((cp_b - row.cp_per_signup) / (row.activation_rate - a_b), t, row.activation_rate))
    if not cands:
        return None
    v, t, a_t = min(cands)
    return {"v": v, "tier": t, "a_best": a_b, "a_run": a_t}


def _e3_row(base, er, cfg, v_label) -> dict:
    """Read-out rule for the paid tier (the test's E3 result): non-inferiority of paid 30% vs 15% on 30-day CP per signup
    at margin e3_margin, plus an activation lift above 0. Single look, one-sided alpha 0.05."""
    lo, hi, act = er.get("E3_cp_low"), er.get("E3_cp_high"), er.get("E3_act_low_pp")
    margin = float(cfg.get("e3_margin", -0.5))
    common = {**base, "comparison": f"paid 30% vs 15%, randomised tier arm of the {exp_name(cfg)} (E3)",
              "uncertainty": "single look, one-sided alpha 0.05", "assumptions": "-", "labels": v_label,
              "stability": "test result: no wait"}
    if lo is None or hi is None:
        return {**common, "action": "no recommendation", "target": "keep the current paid tier mix until the E3 result is entered",
                "evidence": "-", "confidence": "-", "data_says": "no recommendation", "data_label": WITHHELD,
                "rule_applied": "test readout: needs the E3 interval in config (E3_cp_low, E3_cp_high)"}
    if act is None:
        return {**common, "action": "no recommendation", "target": "keep the current paid tier mix until the E3 activation lift is entered",
                "evidence": f"E3 30-day CP per signup, 30% minus 15%: EUR {lo:+.2f} to {hi:+.2f}; activation lift not entered",
                "confidence": "-", "data_says": "no recommendation", "data_label": WITHHELD,
                "rule_applied": "test readout: needs E3_act_low_pp (the activation lift's lower bound) in config"}
    ev = (f"E3 30-day CP per signup, 30% minus 15%: EUR {lo:+.2f} to {hi:+.2f} (margin {margin:+.2f})"
          + f"; activation lift lower bound {act:+.1f}pp")
    if lo > margin and act > 0:
        a, t, cf, rl = "change discount tier", "move paid signups from the 15% tier to 30%", SUPPORTED, "test readout: Tier Go: non-inferiority passed and activation lift > 0"
    elif hi < margin:
        a, t, cf, rl = "maintain", "keep paid at 15%", SUPPORTED, "test readout: Tier Stop: E3 upper bound below the margin"
    else:
        a, t, cf = "maintain", "keep paid at 15%; retest in the next tier test", SCENARIO
        rl = ("test readout: Tier Hold: E3 interval spans the margin" if lo <= margin else
              "test readout: Tier Hold: non-inferiority passed but the activation lift is not shown above 0")
    return {**common, "action": a, "target": t, "evidence": ev, "confidence": cf, "data_says": t, "data_label": cf,
            "rule_applied": rl}


def tier_step(met, m, c, best, cfg) -> dict | None:
    """Size a tier change for one market x channel: move tier_step_share of each other tier's weekly signups to the best
    tier. Change per week = sum over the other tiers of (best minus that tier) x signups moved, for 30-day CP per signup
    and activation rate (pooled window figures). ASSUMPTION: the moved signups behave like the tier's past signups."""
    if met is None or met.empty:
        return None
    g = met[(met.market_id == m) & (met.acquisition_channel == c)]
    isb = g.tier.round(4) == round(float(best), 4)
    if g.empty or not isb.any():
        return None
    step = float(cfg.get("tier_step_share", 0.5))
    weeks = float(g.weeks_used.max())
    b, o = g[isb].iloc[0], g[~isb]
    moved = o.signups / weeks * step
    cur = b.signups / g.signups.sum()
    return {"step": step, "cur_share": cur, "new_share": cur + step * (1 - cur), "moved": float(moved.sum()),
            "d_cp": float(((b.cp_per_signup - o.cp_per_signup) * moved).sum()),
            "d_act": float(((b.activation_rate - o.activation_rate) * moved).sum()),
            "d_rep": float(((b.repeaters_per_signup - o.repeaters_per_signup) * moved).sum()) if "repeaters_per_signup" in g else np.nan}


def best_by_v(met, m, c, Vs) -> list:
    """The best tier at each value of V: highest 30-day CP per signup + V x activation rate (pooled window figures)."""
    g = met[(met.market_id == m) & (met.acquisition_channel == c)] if met is not None and len(met) else pd.DataFrame()
    if g.empty:
        return []
    return [(v, float(g.tier.iloc[int(np.argmax((g.cp_per_signup + v * g.activation_rate).to_numpy()))])) for v in Vs]


def best_by_L(met, m, c, m_month, Ls) -> list:
    """The best tier at each engaged life L (months after day 30): highest 30-day CP per signup + m x L x repeaters per signup."""
    g = met[(met.market_id == m) & (met.acquisition_channel == c)] if met is not None and len(met) else pd.DataFrame()
    if g.empty or "repeaters_per_signup" not in g:
        return []
    return [(L, float(g.tier.iloc[int(np.argmax((g.cp_per_signup + m_month * L * g.repeaters_per_signup).to_numpy()))])) for L in Ls]


def _returns_when(reasons) -> str:
    """What brings a withheld recommendation back, in plain words, from its withholding reasons."""
    out = []
    for r in reasons:
        r = str(r)
        if "outlier" in r:
            t = "the flagged figure is checked with the data owner and no longer stands out (re-tested every week)"
        elif "Tier integrity" in r:
            t = "how this tier was served in the flagged weeks is checked, and the weeks leave the window"
        elif "flips" in r or "spans zero" in r:
            t = "more weeks separate the tiers clearly, or a randomised tier test decides"
        elif "mature weeks" in r:
            t = f"there are enough complete weeks"
        elif r.startswith("validation:"):
            t = "the rows named in Validation details are fixed"
        else:
            t = r
        if t not in out:
            out.append(t)
    return "; ".join(out)


def _say_key(s) -> str:
    """The stable part of a 'what the data says' text (amounts dropped), for the back-test comparison."""
    return str(s).split(" (")[0]


def recommend(df, checks, met, boot, ads_avg, pooled_est, guard, cfg, backtest=None, age=None) -> pd.DataFrame:
    """One row per market (ads budget) and per market x channel (discount tier). Each row carries two answers:
    - what the data says (data_says, data_label: supported by evidence / scenario needing validation / withheld /
      emerging), with the evidence, the sizing and the assumptions behind it;
    - what to do this week (action, target, confidence), which can differ because of the test protocol (pre-test hold,
      schedule, guardrails, readout) or a stale file. When it differs, the row says what holding costs.
    backtest: list of {(level, market, channel): data_says} from the same rules with the latest complete week(s)
    removed; a change is 'supported' only if every back-test gives the same answer. None = don't check."""
    V = cfg.get("V")
    name = exp_name(cfg)
    status = cfg.get("experiment_status", "not_started")
    sched = load_schedule(cfg)
    week = coming_week(cfg)
    hold = pretest_hold(cfg)
    paid = paid_channels(df)
    markets = sorted(df.market_id.unique())
    channels = sorted(df.acquisition_channel.unique())
    blocked_all = [c.name for c in checks if c.scope == "all" and c.status == "fail"]
    mature_weeks = df[df.mature30].groupby(["market_id", "acquisition_channel"]).cohort_week.nunique()
    val = cfg.get("_value")
    v_label = "30-day only (V not set)" if V is None else f"includes V = EUR {V:g} per activated user after day 30"
    if val is not None:
        L0, Llo, Lhi = float(val.L.iloc[0]), float(val.L_low.iloc[0]), float(val.L_high.iloc[0])
        v_label = (f"includes value after day 30 on repeaters: monthly margin from this file x {L0:g} engaged months "
                   f"(ASSUMPTION, benchmarked; range {Llo:g}-{Lhi:g})")
    _vs = [float(v) for v in (cfg.get("V_scenarios") or []) if float(v) > 0]
    if _vs and val is None:
        v_label += (f"; V = {' and '.join(f'{v:g}' for v in _vs)} in the sizing are scenario values (ASSUMPTION"
                    + (" until finance gives V)" if V is None else ")"))
    Vs = sorted({0.0, *[float(v) for v in (cfg.get("V_scenarios") or [])]} | ({float(V)} if V is not None else set()))
    Vs_pos = [v for v in Vs if v > 0] if val is None else []
    stale = age is not None and age > cfg.get("max_data_age_weeks", 2)
    cap = float(cfg.get("v_breakeven_cap", 100))
    er = cfg.get("experiment_results") or {}
    cut_pct = int(round(100 * (1 - (er.get("tested_cut_share") or 0.35))))
    owner = cfg.get("test_owner") or "test owner not named yet"
    ext = str(cfg.get("extension_triggered", "unknown")).strip().lower()
    first_test = sched.week.min() if sched is not None else None
    last_test = sched.week.max() if sched is not None else None
    stopped = sorted(guard[guard.status.str.startswith("STOP")].market_id.unique()) if len(guard) else []
    stopped_ever = (sorted(guard[guard.fired_during_test.notna()].market_id.unique())
                    if len(guard) and "fired_during_test" in guard else [])
    guard_note = guard.attrs.get("not_checked") if hasattr(guard, "attrs") else None
    unchecked = (sorted(guard[guard.status.str.startswith("not checked")].market_id.unique()) if len(guard) else [])
    if status in ("running", "read_out") and not len(guard):
        unchecked = markets
    guard_missing = status in ("running", "read_out") and bool(unchecked)
    blank = {"data_says": "-", "data_label": "-", "sizing": "-", "proposed_experiment": "-", "stability": "-",
             "size_cp_low": np.nan, "size_cp_high": np.nan, "size_net_act_low": np.nan, "size_net_act_high": np.nan,
             "size_act": np.nan, "size_rep": np.nan, "plan_eur": np.nan}
    try:
        hold_start = pd.Timestamp(cfg["pretest_hold_from"]) if cfg.get("pretest_hold_from") not in (None, False, "") else None
    except Exception:
        hold_start = None
    rows = []

    def in_test(m):
        """This week's schedule row for market m while the test runs, or None (a schedule gap)."""
        if status != "running" or sched is None:
            return None
        r = sched[(sched.market == m) & (sched.week == week)]
        return None if r.empty else r.iloc[0]

    def stability(key, says):
        """Back-test verdict for one row: (text, agrees). Agrees only if every back-test gives the same answer."""
        if backtest is None:
            return "-", True
        k = len(backtest)
        prev = [b.get(key) for b in backtest]
        if not k or any(p is None for p in prev):
            return "not enough earlier weeks to back-test", False
        diff = [j for j, p in enumerate(prev) if _say_key(p) != _say_key(says)]
        if not diff:
            return f"same answer with the latest {k} complete week(s) removed", True
        return f"changed: with the latest {diff[0] + 1} complete week(s) removed the data said '{prev[diff[0]]}'", False

    gap_target = (f"the {name} schedule has no entry for the week of {week.date()}"
                  + ("" if sched is not None else " (schedule file not found)")
                  + f": change nothing and check with the test owner ({owner})")
    if first_test is None:
        start_txt = f"{name} start not scheduled (schedule file not found)"
    elif week < first_test:
        start_txt = f"the {name} starts the week of {first_test.date()}; cut only in its scheduled weeks"
    elif week <= last_test:
        start_txt = (f"the {name} is scheduled to run this week (first test week {first_test.date()}): set experiment_status "
                     "to running in tool/config.yaml to get this week's schedule; until then keep planned budget")
    else:
        start_txt = (f"the {name} window ({first_test.date()} to {last_test.date()}) has passed: update "
                     "experiment_status or the schedule")
    ads_test = (f"{name}: ads capped at {cut_pct}% of plan in 2 of 4 markets per 2-week block"
                + (f", from the week of {first_test.date()}" if first_test is not None else "") + f" (ID {cfg.get('experiment_id') or '-'})")

    # ---------------- ads: one recommendation per market ----------------
    for m in markets:
        base = {"level": "ads budget (market)", "market_id": m, "acquisition_channel": ", ".join(paid) or "-", **blank}
        reasons = blocked_all + _cell_failures([c for c in checks if c.scope in ("market", "all")], m)
        g = guard[guard.market_id == m] if len(guard) else pd.DataFrame()
        if m in unchecked and not len(g):
            g_txt = f"guardrails could not be checked ({guard_note or 'threshold file missing or unreadable'})"
        else:
            g_txt = "; ".join(f"{r.metric}: {r.status}" for r in g.itertuples() if r.status != "ok") or "all guardrails ok"
        avg = ads_avg.loc[m, "avg_ad_cost_per_paid_activation"] if m in ads_avg.index else np.nan
        spend = ads_avg.loc[m, "weekly_ad_spend"] if m in ads_avg.index else np.nan
        P = ads_avg.loc[m, "planned_budget"] if m in ads_avg.index and "planned_budget" in ads_avg else np.nan
        from_cfg = bool(ads_avg.loc[m, "plan_from_config"]) if m in ads_avg.index and "plan_from_config" in ads_avg else False
        base["plan_eur"] = P
        if blocked_all:
            rows.append({**base, "action": "no recommendation", "target": "-", "evidence": "-", "comparison": "-",
                         "uncertainty": "-", "assumptions": ADS_CAVEAT, "confidence": "-", "labels": "",
                         "data_says": "no recommendation", "data_label": WITHHELD,
                         "rule_applied": "blocked: " + ", ".join(blocked_all)})
            continue
        running_says = {"data_says": f"measured by the running {name}: no observational advice mid-test", "data_label": PROTOCOL,
                        "proposed_experiment": ads_test}
        if status == "running":
            t = in_test(m)
            if m in stopped:                      # a stop in force wins over everything, including a schedule gap
                fired = min(x for x in g.stop_fired_week if pd.notna(x))
                rows.append({**base, **running_says, "action": "stop test in this market",
                             "target": f"revert to planned budget now (guardrail stop fired week of {fired}); tell the test owner "
                                       f"({owner}). Stays in force until guardrail_resumed is set for {m}",
                             "evidence": f"Guardrails: {g_txt}", "comparison": PROTOCOL, "uncertainty": "-",
                             "assumptions": ADS_CAVEAT, "confidence": PROTOCOL, "labels": "",
                             "rule_applied": "test running: guardrail stop rule (2 consecutive weeks beyond threshold)"})
                continue
            if t is None:
                rows.append({**base, **running_says, "action": "no recommendation", "target": gap_target, "evidence": f"Guardrails: {g_txt}",
                             "comparison": PROTOCOL, "uncertainty": "-", "assumptions": ADS_CAVEAT, "confidence": "-",
                             "labels": "", "rule_applied": "test running: schedule gap (no observational advice mid-test)"})
                continue
            if t.arm == "cut" and str(t.get("phase", "")) == "extension" and ext != "yes":
                tgt = (f"week of {week.date()}: planned budget (extension block; "
                       + ("not triggered at the 31 Mar interim)" if ext == "no" else
                          "set extension_triggered after the 31 Mar interim; no extension money before that decision)"))
            else:
                eur_txt = ((f" ({eur(P * cut_pct / 100)} of {eur(P)})" if t.arm == "cut" else f" ({eur(P)})")
                           if from_cfg and pd.notna(P) else "")
                tgt = f"week of {week.date()}: " + (f"cut ads to {cut_pct}% of plan" if t.arm == "cut" else "planned budget") + eur_txt
            rows.append({**base, **running_says, "action": schedule_action(cfg), "target": tgt,
                         "evidence": f"Guardrails: {g_txt}", "comparison": PROTOCOL, "uncertainty": "-",
                         "assumptions": ADS_CAVEAT, "confidence": PROTOCOL, "labels": "",
                         "rule_applied": "test running: no budget changes outside the schedule"})
            continue
        evidence = f"avg ad cost per paid activation (window) EUR {avg:.1f}" if pd.notna(avg) else "no paid data in window"
        if status == "read_out":
            missing = [k for k, v in (("V", V), ("D_low", er.get("D_low")), ("D_high", er.get("D_high"))) if v is None]
            if missing:
                rows.append({**base, "action": "no recommendation",
                             "target": f"enter {', '.join(missing)} in tool/config.yaml to get the read-out decision", "evidence": evidence,
                             "comparison": "-", "uncertainty": "-", "assumptions": ADS_CAVEAT, "confidence": "-",
                             "data_says": "no recommendation", "data_label": WITHHELD,
                             "labels": v_label, "rule_applied": "test readout: needs V and the net value D(V) interval in config"})
                continue
            e1 = f"E1 (ad spend removed per lost paid activation) EUR {er.get('E1_low')}-{er.get('E1_high')}"
            dtxt = f"net value D(V) EUR {er['D_low']:,.0f} to {er['D_high']:,.0f} per market-week at V = {V:g}"
            e2_ok = er.get("E2_estimate") is None or er["E2_estimate"] > 0
            if er["D_low"] > 0 and e2_ok and guard_missing:
                action, target, conf, rule = ("maintain", f"keep the budget until the guardrails can be checked for "
                                              f"{', '.join(unchecked)} ({guard_note or 'thresholds missing for these markets'})",
                                              SCENARIO, "test readout: Go blocked: guardrails could not be checked (the test requires no stops)")
            elif er["D_low"] > 0 and e2_ok and stopped_ever:
                action, target, conf, rule = ("maintain", f"keep the budget: guardrail stop(s) fired during the test in {', '.join(stopped_ever)}; "
                                              "review them before any cut", SCENARIO,
                                              "test readout: Go blocked: a guardrail stop fired during the test (the test requires none)")
            elif er["D_low"] > 0 and e2_ok:
                action, target, conf, rule = ("change ads budget", "cut 20-35% of planned budget (size from E1); stage the rollout",
                                              SUPPORTED, "test readout: Go: D(V) lower bound > 0, no guardrail stops")
            elif er["D_high"] < 0 or not e2_ok:
                action, target, conf, rule = "maintain", "keep the planned budget", SUPPORTED, "test readout: Stop: D(V) upper bound < 0 or E2 <= 0"
            else:
                action, target, conf, rule = ("maintain", "keep the budget; re-read cohorts at 90 days; propose a city-level test",
                                              SCENARIO, "test readout: Hold: D(V) interval spans 0")
            if reasons:
                conf, rule = SCENARIO, rule + f" (downgraded: {', '.join(reasons)})"
            rows.append({**base, "action": action, "target": target, "evidence": f"{dtxt}; {e1}" + (f"; Guardrails: {g_txt}" if len(g) else ""),
                         "comparison": evidence, "uncertainty": "test intervals at the look's alpha", "assumptions": ADS_CAVEAT,
                         "confidence": conf, "labels": v_label, "rule_applied": rule, "data_says": target, "data_label": conf,
                         "stability": "test result: no wait"})
            continue

        # ---- before the test: what the data says (sized), then this week's instruction ----
        win_txt = (f"{int(ads_avg.loc[m, 'weeks'])} mature weeks to {ads_avg.loc[m, 'window_to'].date()}"
                   if m in ads_avg.index and "weeks" in ads_avg else "trailing window")
        sz = ads_sizing(P, pooled_est, cfg)
        sl = pooled_est.get("slopes") or {}
        why = ""
        # repeater basis: the market's monthly margin of an engaged customer, weighted by repeaters across channels
        vm = val.xs(m, level=0) if val is not None and m in val.index.get_level_values(0) else None
        if vm is not None:
            reps_ = df[df.mature30 & (df.market_id == m)].groupby("acquisition_channel").repeat_users_30d.sum().reindex(vm.index).fillna(0)
            m_mkt = float((vm.m_mid * reps_).sum() / reps_.sum()) if reps_.sum() else float(vm.m_mid.mean())
            Ls = (float(vm.L_low.iloc[0]), float(vm.L.iloc[0]), float(vm.L_high.iloc[0]))
            rep_ok = bool(sz) and pd.notna(sz[0].get("d_rep_net"))
        else:
            m_mkt, Ls, rep_ok = None, None, False
        if reasons:
            says, lab, why = "no ads change indicated", WITHHELD, "validation: " + ", ".join(reasons)
        elif m not in ads_avg.index or pd.isna(P):
            says, lab, why = ("no ads change indicated", WITHHELD,
                              "no paid ad spend in the window for this market" if paid else "no paid channel in the file")
        elif not sz:
            says, lab, why = ("no ads change indicated", WITHHELD,
                              "the effect of ads can't be estimated (needs 20+ complete weeks in 2+ markets)")
        else:
            b, lo, hi = sl["total_cp"]
            s0, s1 = sz[0], sz[-1]
            if hi < 0 and rep_ok and s0["d_cp"] + m_mkt * Ls[1] * s0["d_rep_net"] <= 0:
                says, lab = (f"keep planned budget: at {Ls[1]:g} engaged months the repeaters lost outweigh the 30-day CP gained",
                             SCENARIO)
            elif hi < 0 and not rep_ok and V is not None and s0["d_cp"] + V * s0["d_net"] <= 0:
                says, lab = f"keep planned budget: at V = EUR {V:g} the activations lost outweigh the 30-day CP gained", SCENARIO
            elif hi < 0:
                says = (f"cut ads {s0['share']:.0%}-{s1['share']:.0%} of planned budget "
                        f"({eur(s0['cut'])}-{eur(s1['cut'])} a week)")
                lab = SCENARIO
            elif lo > 0:
                says, lab = "keep planned budget: extra ad spend has raised 30-day CP", SCENARIO
            else:
                says, lab, why = ("no ads change indicated", WITHHELD,
                                  "the effect of ad spend on 30-day CP is unclear (interval includes zero)")
        stab_txt, agrees = stability(("ads budget (market)", m, base["acquisition_channel"]), says)
        ev = []
        if pd.notna(avg) and pd.notna(spend):
            ev.append(f"{m}: average weekly paid ad spend {eur(spend)}, ad cost per paid activation EUR {avg:.1f} ({win_txt})")
        if m in ads_avg.index and "latest_week_spend" in ads_avg and pd.notna(ads_avg.loc[m, "latest_week_spend"]) and spend:
            lws, lw = ads_avg.loc[m, "latest_week_spend"], ads_avg.loc[m, "latest_week"]
            drift = lws / spend - 1
            if abs(drift) > cfg.get("spend_drift_flag", 0.2):
                ev.append(f"latest week ({pd.Timestamp(lw).date()}) spend {eur(lws)}, {drift:+.0%} vs the window average: "
                          "check whether the plan changed")
        if sl:
            b, lo, hi = sl["total_cp"]
            bp, lop, hip = sl["paid_act"]
            bn, lon, hin = sl["total_act"]
            ev.append(f"per extra EUR 1 of weekly ads ({pooled_est.get('source', '')}): total 30-day CP {b:+.2f} "
                      f"({lo:+.2f} to {hi:+.2f}); paid activations {bp:+.4f}" + (f" (EUR {1 / bp:.0f} each)" if bp > 0 else "")
                      + f"; net activations incl. organic {bn:+.4f} ({lon:+.4f} to {hin:+.4f}"
                      + (", includes zero" if lon <= 0 <= hin else "") + ")")
        sizing = "-"
        if sz:
            s0 = sz[0]
            parts = [f"cut {s['share']:.0%} ({eur(s['cut'])}): {seur(s['d_cp'])} 30-day CP, {s['d_paid']:+,.0f} paid and "
                     f"{s['d_net']:+,.0f} net activations a week" for s in sz]
            net_unclear = sl["total_act"][1] <= 0 <= sl["total_act"][2]
            sizing = ("Illustrative sizing from observational slopes (central estimates), not a forecast: " + "; ".join(parts)
                      + f". At the central estimates a cut {pays_off(s0['d_cp'], s0['d_net'])} "
                      + f"({pays_off(s0['d_cp'], s0['d_paid']).replace('pays off', 'it pays off')} with no organic win-back)."
                      + (" The net-activation effect's sign is not established (its interval includes zero), so the win-back "
                         "break-even has no firm upper bound." if net_unclear else "")
                      + (f" Net value of the {s0['share']:.0%} cut " + "; ".join(
                          f"at V = {v:g}: {seur(s0['d_cp'] + v * s0['d_net'])} ({seur(s0['d_cp'] + v * s0['d_paid'])} with no win-back)"
                          for v in Vs_pos) + "." if Vs_pos else ""))
            if rep_ok:
                def _months(d_cp, d_rep):
                    if d_cp > 0 and d_rep < 0:
                        return f"less than {d_cp / (-d_rep * m_mkt):.1f} months"
                    return "any engaged life" if d_cp >= 0 and d_rep >= 0 else "no engaged life"
                sizing += (f" On repeaters (value after day 30): the {s0['share']:.0%} cut changes repeaters by {s0['d_rep_net']:+,.0f} "
                           f"net ({s0['d_rep_paid']:+,.0f} with no organic win-back) a week, so it pays off if engaged customers "
                           f"keep ordering for {_months(s0['d_cp'], s0['d_rep_net'])} after day 30 "
                           f"({_months(s0['d_cp'], s0['d_rep_paid'])} with no win-back); net value "
                           + "; ".join(f"at L = {L_:g} months: {seur(s0['d_cp'] + m_mkt * L_ * s0['d_rep_net'])} "
                                       f"({seur(s0['d_cp'] + m_mkt * L_ * s0['d_rep_paid'])} with no win-back)" for L_ in Ls) + "."
                           + (" The net-repeater effect's sign is not established (its interval includes zero)."
                              if "total_rep" in sl and sl["total_rep"][1] <= 0 <= sl["total_rep"][2] else ""))
        assumptions = "; ".join(x for x in [
            None if from_cfg else f"ASSUMPTION: planned budget = average weekly paid ad spend over {win_txt} "
                                  "(enter the real plan as planned_budget in tool/config.yaml)",
            (f"ASSUMPTION: effects are linear up to a {sz[-1]['share']:.0%} cut, and the slope pooled across markets applies to {m}"
             if sz else None),
            ("ASSUMPTION: net activations include organic signups won back when ads are cut (observational); "
             "the no-win-back case counts paid losses only" if sz else None),
            (f"ASSUMPTION: value after day 30 = repeaters x monthly margin EUR {m_mkt:.1f} (measured in this file) x engaged months "
             f"{Ls[0]:g} / {Ls[1]:g} / {Ls[2]:g} (benchmarked on published retention)" if rep_ok else None),
            ADS_CAVEAT] if x)
        plan_txt = (f"{eur(P)} for the week of {week.date()}" + ("" if from_cfg else " (assumed plan: see assumptions)")
                    if pd.notna(P) else f"planned budget for the week of {week.date()}")
        is_cut = says.startswith("cut")
        if hold is not None:
            action, conf = "keep planned budget", PROTOCOL
            target = f"{plan_txt}; {start_txt} (owner: {owner})"
            rule = f"pre-test hold: the {name}'s pre-period needs budgets at plan"
            if is_cut and sz:
                s0, s1 = sz[0], sz[-1]
                sizing += (f" Waiting for the test gives up {eur(s0['d_cp'])}-{eur(s1['d_cp'])} of 30-day CP a week and keeps "
                           f"{-s0['d_paid']:,.0f}-{-s1['d_paid']:,.0f} paid ({-s0['d_net']:,.0f}-{-s1['d_net']:,.0f} net) activations, "
                           "if this leaning is right" + ("; net of activations, waiting costs " + "; ".join(
                               f"{seur(s0['d_cp'] + v * s0['d_net'])} to {seur(s1['d_cp'] + v * s1['d_net'])} at V = {v:g} "
                               f"({seur(s0['d_cp'] + v * s0['d_paid'])} to {seur(s1['d_cp'] + v * s1['d_paid'])} with no win-back)"
                               for v in Vs_pos) if Vs_pos else "")
                           + ("; net of value after day 30, waiting costs " + "; ".join(
                               f"{seur(s0['d_cp'] + m_mkt * L_ * s0['d_rep_net'])} to {seur(s1['d_cp'] + m_mkt * L_ * s1['d_rep_net'])} "
                               f"at L = {L_:g} months ({seur(s0['d_cp'] + m_mkt * L_ * s0['d_rep_paid'])} to "
                               f"{seur(s1['d_cp'] + m_mkt * L_ * s1['d_rep_paid'])} with no win-back)" for L_ in Ls) if rep_ok else "")
                           + " a week.")
        elif is_cut:
            action, conf = "proposed experiment", SCENARIO
            target = f"keep {plan_txt}; validate the cut with the {name} ({start_txt})"
            rule = "before the test: a cut sized from observational data is a scenario; the test validates it"
        else:
            action, conf = "keep planned budget", (lab if lab != WITHHELD else "-")
            target = f"{plan_txt}; {start_txt}"
            rule = "before the test: " + (f"withheld: {why}" if lab == WITHHELD else "the data does not point to a cut")
        rows.append({**base, "action": action, "target": target, "evidence": "; ".join(ev) or "no paid data in window",
                     "comparison": "cut vs planned budget, pooled marginal effect x this market's plan",
                     "uncertainty": "observational: ad spend was never randomised", "assumptions": assumptions,
                     "confidence": conf, "labels": v_label, "rule_applied": rule, "data_says": says, "data_label": lab,
                     "sizing": sizing, "proposed_experiment": ads_test, "stability": stab_txt,
                     "size_cp_low": sz[0]["d_cp"] if is_cut and sz else np.nan,
                     "size_cp_high": sz[-1]["d_cp"] if is_cut and sz else np.nan,
                     "size_net_act_low": sz[0]["d_net"] if is_cut and sz else np.nan,
                     "size_net_act_high": sz[-1]["d_net"] if is_cut and sz else np.nan})

    # ---------------- tiers: one recommendation per market x channel ----------------
    tier_test = (f"{name} tier arm: every signup randomised 15/30/45/60% (25% each, both channels)"
                 + (f" from the week of {first_test.date()}" if first_test is not None else "") + "; paid 15% vs 30% decides the paid tier (E3)")
    for m in markets:
        for c in channels:
            base = {"level": "discount tier", "market_id": m, "acquisition_channel": c, **blank}
            if blocked_all:
                rows.append({**base, "action": "no recommendation", "target": "-", "evidence": "-", "comparison": "-",
                             "uncertainty": "-", "assumptions": "-", "confidence": "-", "labels": "",
                             "data_says": "no recommendation", "data_label": WITHHELD,
                             "rule_applied": "blocked: " + ", ".join(blocked_all)})
                continue
            if status == "running":
                rs = {"data_says": f"measured by the running {name}: no observational advice mid-test", "data_label": PROTOCOL,
                      "proposed_experiment": tier_test}
                if in_test(m) is None:
                    rows.append({**base, **rs, "action": "no recommendation", "target": gap_target, "evidence": "-",
                                 "comparison": PROTOCOL, "uncertainty": "-", "assumptions": "-", "confidence": "-",
                                 "labels": "", "rule_applied": "test running: schedule gap (no observational advice mid-test)"})
                else:
                    rows.append({**base, **rs, "action": schedule_action(cfg), "target": "keep tiers randomised 25% each",
                                 "evidence": f"tier arm of the running {name}", "comparison": PROTOCOL, "uncertainty": "-",
                                 "assumptions": "-", "confidence": PROTOCOL, "labels": "",
                                 "rule_applied": "test running: no tier changes"})
                continue
            if status == "read_out" and c in paid:
                rows.append(_e3_row(base, er, cfg, v_label))
                continue
            b = boot[(boot.market_id == m) & (boot.acquisition_channel == c)] if len(boot) else pd.DataFrame()
            withhold = []
            n_mature = int(mature_weeks.get((m, c), 0))
            if n_mature < cfg["min_mature_weeks"]:
                withhold.append(f"only {n_mature} mature weeks (< {cfg['min_mature_weeks']})")
            fails = _cell_failures(checks, m, c)
            withhold += [f"validation: {f}" for f in fails]
            if b.empty:
                withhold.append("not enough tiers or weeks to compare")
            else:
                r = b.iloc[0]
                if r.best_tier_flip_rate > cfg["best_tier_flip_max"]:
                    withhold.append(f"best tier flips in {r.best_tier_flip_rate:.0%} of resamples (> {cfg['best_tier_flip_max']:.0%})")
                if r.gap_low <= 0 <= r.gap_high:
                    withhold.append(f"gap to runner-up spans zero ({r.gap_low:+.2f} to {r.gap_high:+.2f})")
            ranking = best_by_v(met, m, c, Vs)
            rank_txt = ("best tier by the value of an activated user after day 30 (V): "
                        + ", ".join(f"V = {v:g}: {t:.0%}" for v, t in ranking)) if ranking else ""
            if withhold:
                rw = _returns_when(withhold)
                rows.append({**base, "action": "no recommendation",
                             "target": "keep the current tier mix" + (f"; advice returns when {rw}" if rw else ""),
                             "evidence": ((f"best {r.best_tier:.0%} ({r.metric} {r.best_value:.2f}) vs {r.runner_up_tier:.0%} "
                                           f"({r.runner_up_value:.2f})" if not b.empty else "-") + (f"; {rank_txt}" if rank_txt else "")),
                             "comparison": "best vs runner-up tier, trailing window", "uncertainty":
                             (f"gap {r.gap_low:+.2f} to {r.gap_high:+.2f}; flips {r.best_tier_flip_rate:.0%}" if not b.empty else "-"),
                             "assumptions": "-", "confidence": "-", "labels": v_label,
                             "data_says": "no recommendation", "data_label": WITHHELD,
                             "proposed_experiment": tier_test if c in paid else "-",
                             "rule_applied": "withheld: " + "; ".join(withhold)})
                continue
            best = float(r.best_tier)
            vrow = val.loc[(m, c)] if val is not None and (m, c) in val.index else None
            be = v_breakeven(met, m, c, best) if V is None and r.metric == "cp_per_signup" else None
            lsw = None
            if vrow is not None:                       # repeater basis: rank by engaged life L instead of V
                byL = best_by_L(met, m, c, vrow.m_mid, [0.0, vrow.L_low, vrow.L, vrow.L_high])
                rank_txt = ("best tier by engaged months after day 30 (L): "
                            + ", ".join(f"L = {L_:g}: {t_:.0%}" for L_, t_ in byL)) if byL else rank_txt
                alt = [t_ for L_, t_ in byL[1:] if round(t_, 4) != round(best, 4)]
                if alt:
                    g_ = met[(met.market_id == m) & (met.acquisition_channel == c)].set_index(met.tier.round(4))
                    bt, at = g_.loc[round(best, 4)], g_.loc[round(alt[0], 4)]
                    dr = at.repeaters_per_signup - bt.repeaters_per_signup
                    lsw = {"tier": alt[0], "L": (bt.cp_per_signup - at.cp_per_signup) / (vrow.m_mid * dr) if dr else np.nan,
                           "more": dr > 0}
            be_txt = (f"; activation {be['a_best']:.1%} vs {be['a_run']:.1%} at {be['tier']:.0%}: {be['tier']:.0%} is better if an "
                      f"activated user is worth more than EUR {be['v']:.0f} after day 30" if be else "")
            ev = (f"{r.metric}: {best:.0%} {r.best_value:.2f} vs {r.runner_up_tier:.0%} {r.runner_up_value:.2f} EUR{be_txt}"
                  + (f"; {rank_txt}" if rank_txt else ""))
            unc = f"gap {r.gap_low:+.2f} to {r.gap_high:+.2f} ({cfg['ci_level']:.0%}); best tier flips in {r.best_tier_flip_rate:.0%} of resamples"
            # what the data says, and how sure
            lab, notes = SUPPORTED, []
            if cfg.get("tier_assignment_random", "unknown") != "yes":
                lab = SCENARIO
                notes.append(f"ASSUMPTION (unconfirmed): tiers are assigned at random. If not, {c.lower()} tier differences may come "
                             "from how tiers are targeted. Ask ops" + (f" (the {name} randomises tiers, which removes this doubt)"
                                                                     if c in paid else ""))
            if vrow is not None:
                be = None
                notes.append(f"ASSUMPTION: value after day 30 = repeaters x EUR {vrow.W:,.0f} (monthly margin EUR {vrow.m_mid:.1f} "
                             f"of an engaged customer, measured in this file, x {vrow.L:g} engaged months, benchmarked on "
                             f"published retention; range {vrow.L_low:g}-{vrow.L_high:g} months)")
                if lsw is not None:
                    lab = SCENARIO
                    notes.append(f"depends on engaged life: the {lsw['tier']:.0%} tier wins if engaged customers keep ordering "
                                 f"for {'more' if lsw['more'] else 'less'} than {lsw['L']:.1f} months after day 30 (inside the "
                                 f"{vrow.L_low:g}-{vrow.L_high:g} month range)")
            if be and be["v"] <= cap:
                lab = SCENARIO
                notes.append(f"depends on V (not set): the {be['tier']:.0%} tier wins if an activated user is worth more "
                             f"than EUR {be['v']:.0f} after day 30 (at or below the v_breakeven_cap of EUR {cap:.0f}, ASSUMPTION)")
            if V is not None:
                notes.append(f"ASSUMPTION: V = EUR {V:g} per activated user after day 30 (from finance)")
            notes.append("ASSUMPTION: signups moved to the tier behave like its past signups (tier assigned after signup); "
                         + ("30-day CP plus value on repeaters" if vrow is not None else "30-day horizon" if V is None
                            else "30-day CP plus V"))
            says = f"move signups toward the {best:.0%} tier"
            stab_txt, agrees = stability(("discount tier", m, c), says)
            if not agrees and lab == SUPPORTED:
                lab = EMERGING
            stp = tier_step(met, m, c, best, cfg)
            sizing = "-"
            if stp:
                sizing = (f"Moving {stp['step']:.0%} of each other tier's signups to {best:.0%} ({stp['moved']:,.0f} signups a week; "
                          f"{best:.0%} goes from {stp['cur_share']:.0%} to {stp['new_share']:.0%} of signups): {seur(stp['d_cp'])} "
                          f"30-day CP, {stp['d_act']:+,.0f} activations and {stp['d_rep']:+,.0f} repeaters a week"
                          + ("; net value " + "; ".join(f"at V = {v:g}: {seur(stp['d_cp'] + v * stp['d_act'])}" for v in Vs_pos)
                             if Vs_pos else "")
                          + ("; with value after day 30 " + "; ".join(
                              f"at L = {L_:g} months: {seur(stp['d_cp'] + vrow.m_mid * L_ * stp['d_rep'])}"
                              for L_ in (vrow.L_low, vrow.L, vrow.L_high)) if vrow is not None else "") + ".")
            change_target = ((f"raise the {best:.0%} tier to {stp['new_share']:.0%} of signups by moving {stp['step']:.0%} of each "
                              "other tier's signups to it" if stp else f"move signups toward the {best:.0%} tier")
                             + "; keep the rest as a comparison; re-check in each weekly run and revert if the tool stops supporting it")
            contenders = ({round(best, 2)} | ({round(float(be["tier"]), 2)} if be else set())
                          | ({round(float(lsw["tier"]), 2)} if lsw else set()))
            if status == "read_out" and c not in paid:
                proposed = (f"read the {name}'s organic tier arm (organic signups randomised 25% per tier"
                            + (f", {first_test.date()} to {last_test.date()}" if first_test is not None else "")
                            + ") before changing organic tiers")
            elif c in paid:
                proposed = tier_test + ("" if contenders <= {0.15, 0.30} else
                                        f"; {', '.join(f'{t:.0%}' for t in sorted(contenders))} is exploratory there (E3 decides only "
                                        "paid 15% vs 30%) or needs a follow-up tier test")
            else:
                proposed = (f"organic tier test after ops confirm how tiers are assigned: randomise organic signups between {best:.0%} "
                            f"and the current mix (the {name} tier arm also randomises organic signups)")
            if stp and hold is None and hold_start is not None and status == "not_started" and \
                    pd.Timedelta(0) < hold_start - week <= pd.Timedelta(weeks=6):
                change_target += f"; the {name} pre-period hold starts the week of {hold_start.date()}: restore 25% per tier then"
            row = {**base, "evidence": ev, "comparison": f"best vs runner-up tier, last {int(r.weeks)} mature weeks",
                   "uncertainty": unc, "labels": v_label, "data_says": says, "data_label": lab, "sizing": sizing,
                   "proposed_experiment": proposed, "stability": stab_txt,
                   "size_cp_low": stp["d_cp"] if stp else np.nan, "size_act": stp["d_act"] if stp else np.nan,
                   "size_rep": stp["d_rep"] if stp else np.nan}
            if hold is not None:
                if stp:
                    row["sizing"] += (hold_cost(stp["d_cp"], stp["d_rep"], [], unit="repeaters",
                                                vals=[(f"L = {L_:g} months", vrow.m_mid * L_) for L_ in (vrow.L_low, vrow.L, vrow.L_high)],
                                                net_of="value after day 30")
                                      if vrow is not None else hold_cost(stp["d_cp"], stp["d_act"], Vs_pos))
                rows.append({**row, "action": hold_action(cfg),
                             "target": "keep (or restore) the 25% per tier split " + (f"until the {name} ends (test weeks {hold['first'].date()} "
                                       f"to {hold['last'].date()})" if hold["last"] is not None
                                       else "(test schedule not found: check with the test owner)"),
                             "assumptions": "; ".join([f"the {name} randomises every signup's tier (25% each, both channels)"
                                                       + (f" from {hold['first'].date()}" if hold["first"] is not None else "")
                                                       + f", and its pre-period (from {hold['from'].date()}, ASSUMPTION: the design says "
                                                       "mid-Sep 2026) needs tiers unchanged"] + notes),
                             "confidence": PROTOCOL,
                             "rule_applied": f"pre-test hold: tiers held from {hold['from'].date()} (start of the {name}'s pre-period) "
                                             + (f"to {hold['last'].date()}" if hold["last"] is not None else "with no end date (schedule not found)")
                                             + ("" if agrees else "; what the data says is not yet stable in the back-test")})
                continue
            if lab == SUPPORTED and stale:
                rows.append({**row, "action": "keep the current tier mix",
                             "target": f"the file is {age} weeks old: load the latest file before changing tiers "
                                       "(the change in 'data says' is what this file shows)",
                             "assumptions": "; ".join(notes), "confidence": "-",
                             "rule_applied": "data freshness: no change on a stale file"})
            elif lab == SUPPORTED:
                rows.append({**row, "action": "change discount tier", "target": change_target, "assumptions": "; ".join(notes),
                             "confidence": SUPPORTED, "rule_applied": "tier rule: stable winner with a clear gap, same answer a week earlier"})
            elif lab == EMERGING:
                rows.append({**row, "action": "keep the current tier mix",
                             "target": f"wait for next week's data ({stab_txt})",
                             "assumptions": "; ".join(notes), "confidence": EMERGING,
                             "rule_applied": "tier rule: winner not yet stable (back-test)"})
            else:
                if status == "read_out" and c not in paid:
                    tgt = f"keep the current tier mix; {proposed}"
                elif c in paid and contenders <= {0.15, 0.30}:
                    tgt = (f"keep the current tier mix; the {name}'s E3 result (paid 15% vs 30%, all markets pooled) tests this; "
                           "this market's own answer from the test is exploratory")
                elif c in paid:
                    tgt = (f"keep the current tier mix; the {name}'s tier arm randomises all four tiers, but its decision rule "
                           "covers only paid 15% vs 30%: read this market's contrast from it as exploratory, or run a follow-up tier test")
                else:
                    tgt = f"keep the current tier mix; ask ops whether tiers are assigned at random; if yes, test organic {best:.0%} in a randomised tier test"
                why_s = [w for w, ok in (("tier assignment is confirmed random", cfg.get("tier_assignment_random") != "yes"),
                                         ("V is known", bool(be and be["v"] <= cap)),
                                         ("engaged life is known", lsw is not None)) if ok]
                rows.append({**row, "action": "proposed experiment", "target": tgt, "assumptions": "; ".join(notes),
                             "confidence": SCENARIO, "rule_applied": "tier rule: clear winner, but a scenario until "
                             + " and ".join(why_s or ["validated"]) + ("" if agrees else "; not yet stable in the back-test")})
    return pd.DataFrame(rows)


def status_ro(cfg) -> bool:
    return cfg.get("experiment_status") == "read_out"


def action_summary(res, cfg) -> dict:
    """Plain-language summary for the top of the page, built only from the recommendation rows, the checks and
    the settings: 'do' = this week's actions in priority order, 'says' = what the data says per lever with its label and
    size, 'ask' = open inputs that unlock advice, 'data' = which data the advice rests on. Never adds numbers the rows
    don't already contain (totals are sums of row figures)."""
    recs = res.recs
    name = exp_name(cfg)
    do, says, ask = [], [], []
    blocked = [c.name for c in res.checks if c.scope == "all" and c.status == "fail"]
    if blocked:
        return {"do": [f"Don't act on this file: {', '.join(blocked)} failed. Fix the file and load it again. "
                       "Until then, change nothing (budgets at plan, tiers as they are)."], "says": [], "ask": [], "data": ""}
    ads = recs[recs.level.str.startswith("ads")]
    tiers = recs[recs.level == "discount tier"]
    names = lambda ms: ", ".join(str(m).replace("Market_", "") for m in ms)
    cells = lambda g: ", ".join(short_cell(m, c) for m, c in zip(g.market_id, g.acquisition_channel))
    age = res.artefacts.get("data_age_weeks") if res.artefacts else None
    if age is not None and age > cfg.get("max_data_age_weeks", 2):
        do.append(f"Load the latest cohort file: this one is {age} weeks behind the run date. No tier change is advised from its "
                  "observational data; what it says is shown for reference"
                  + ("; the test's results below still apply." if status_ro(cfg) else "."))
    # 1. stops first, then guardrail alerts and one-week breaches (they sit in a table lower down)
    for r in ads[ads.action == "stop test in this market"].itertuples():
        do.append(f"STOP the test in {r.market_id}: {r.target}.")
    g = res.guardrails if res.guardrails is not None else pd.DataFrame()
    status = cfg.get("experiment_status")
    if status in ("running", "read_out"):
        nc = (sorted(g[g.status.str.startswith("not checked")].market_id.unique()) if len(g) else [])
        if not len(g) or nc:
            why = g.attrs.get("not_checked") if hasattr(g, "attrs") else None
            do.append(f"Guardrails not checked for {'any market' if not len(g) else ', '.join(nc)}: "
                      f"{why or 'threshold file missing or unreadable'}. Fix tool/config.yaml before relying on this week's "
                      "test instructions.")
    if len(g) and status == "running":
        label = {"paid30_disc_per_act": "paid 30% discount per activated user", "paid30_gmv_per_act": "paid 30% GMV per activated user",
                 "paid30_repeat_rate": "paid 30% repeat rate", "total_act": "total 14-day activations", "cp_margin": "CP margin",
                 "total_signups": "weekly signups"}
        for r in g[g.status.str.startswith("ALERT")].itertuples():
            do.append(f"Check within 48h: {r.market_id} {label.get(r.metric, r.metric)} {r.latest_value:,.0f} in the week of "
                      f"{r.latest_week}, past the alert line ({r.threshold:,.0f}). An alert, not a stop.")
        for r in g[g.status.str.startswith("breach (1 week)")].itertuples():
            do.append(f"Watch {r.market_id}: {label.get(r.metric, r.metric)} breached its guardrail in the week of {r.latest_week}. "
                      "A second breached week in a row stops the test in this market.")
    # 2. ads: planned budgets listed per market; other instructions grouped
    rest = ads[ads.action != "stop test in this market"]
    keep = rest[rest.action.isin(["keep planned budget", "proposed experiment"]) & rest.get("plan_eur", pd.Series(dtype=float)).notna()]
    if len(keep):
        budgets = ", ".join(f"{str(r.market_id).replace('Market_', '')} {eur(r.plan_eur)}" for r in keep.itertuples())
        why = ("the test's pre-period needs budgets at plan" if (keep.confidence == PROTOCOL).all()
               else f"a cut is a scenario until the {name} validates it" if (keep.action == "proposed experiment").any()
               else "the data does not support a change")
        assumed = "plan_from_config" not in res.ads_avg or not res.ads_avg.plan_from_config.all()
        do.append(f"Ads: keep planned budgets for the week of {coming_week(cfg).date()}: {budgets} a week "
                  + ("(assumed plan = recent average spend; enter the real plan in tool/config.yaml) " if assumed else "")
                  + f"({why}).")
    for (a, t), gg in rest.drop(index=keep.index).groupby(["action", "target"], sort=False):
        who = "all markets" if len(gg) == len(ads) else f"markets {names(gg.market_id)}"
        lead = {schedule_action(cfg): "follow the test schedule", "change ads budget": "change the ads budget",
                "maintain": "keep the budget"}.get(a, a)
        do.append(f"Ads, {who}: {lead}. {t[0].upper() + t[1:]}." if a != "no recommendation" else f"Ads, {who}: no recommendation. {t}.")
    # 3. tiers, grouped by what to do with them
    for r in tiers[(tiers.action == "change discount tier") & (tiers.confidence == SUPPORTED)].itertuples():
        do.append(f"Tiers, {short_cell(r.market_id, r.acquisition_channel)}: {r.target} (supported by evidence).")
    held = tiers[tiers.action == hold_action(cfg)]
    if len(held):
        do.append(f"Tiers, {cells(held)}: keep the current 25% per tier split ({name} pre-period hold). "
                  "What the data says, and what holding costs, is listed below.")
    sched_rows = tiers[tiers.action == schedule_action(cfg)]
    if len(sched_rows):
        do.append(f"Tiers, {cells(sched_rows)}: keep tiers randomised 25% each (test running).")
    for t, gg in tiers[tiers.action.isin(["maintain", "keep the current tier mix", "proposed experiment"])].groupby("target", sort=False):
        do.append(f"Tiers, {cells(gg)}: {t}.")
    wh = tiers[tiers.action == "no recommendation"]
    if len(wh):
        def why(r):
            r = str(r)
            out = [w for k, w in (("validation", "data problem in the latest week"), ("flips", "too close to call"),
                                  ("spans zero", "too close to call"), ("schedule", "test schedule gap"),
                                  ("mature weeks", "too little data")) if k in r]
            return ", ".join(dict.fromkeys(out)) or r.replace("withheld: ", "")
        do.append("No tier change, recommendation withheld: " + "; ".join(
            f"{short_cell(r.market_id, r.acquisition_channel)} ({why(r.rule_applied)})" for r in wh.itertuples()) + ".")
    # what the data says, per lever (independent of the protocol)
    if "data_says" in recs:
        sized = ads["size_cp_high"].notna() if "size_cp_high" in ads else pd.Series(False, index=ads.index)
        a_cut = ads[ads.data_says.astype(str).str.startswith("cut") & sized]
        if len(a_cut):
            lo, hi = a_cut.size_cp_low.sum(), a_cut.size_cp_high.sum()
            nlo, nhi = a_cut.size_net_act_low.sum(), a_cut.size_net_act_high.sum()
            sh = [f"{float(x):.0%}" for x in (cfg.get("ads_scenario_cuts") or [0.20, 0.35])]
            says.append(f"Ads, {'all markets' if len(a_cut) == len(ads) else 'markets ' + names(a_cut.market_id)}: "
                        f"{_say_key(a_cut.data_says.iloc[0])} ({a_cut.data_label.iloc[0]}). Illustrative size across these markets "
                        f"(observational central estimates, not a forecast): a {sh[0]} cut {seur(lo)} 30-day CP and {nlo:+,.0f} net "
                        f"activations a week; a {sh[-1]} cut {seur(hi)} and {nhi:+,.0f}. Per-market sizes, the break-even "
                        + ("engaged life" if cfg.get("_value") is not None else "V")
                        + " and the no-win-back case are in the ads table.")
        for (s, lab), gg in ads[~ads.index.isin(a_cut.index)].groupby(["data_says", "data_label"], sort=False):
            if s != "-":
                says.append(f"Ads, {'all markets' if len(gg) == len(ads) else 'markets ' + names(gg.market_id)}: {s} ({lab}).")
        for lab in (SUPPORTED, EMERGING, SCENARIO):
            gg = tiers[(tiers.data_label == lab) & tiers.data_says.astype(str).str.startswith("move")]
            if len(gg):
                says.append(f"Tiers, {lab}: " + "; ".join(
                    f"{short_cell(r.market_id, r.acquisition_channel)} → {r.data_says.replace('move signups toward the ', '')}"
                    + ((f" ({seur(r.size_cp_low)} 30-day CP, {r.size_rep:+,.0f} repeaters a week)"
                        if cfg.get("_value") is not None and pd.notna(getattr(r, "size_rep", np.nan)) else
                        f" ({seur(r.size_cp_low)} 30-day CP, {r.size_act:+,.0f} activations a week)")
                       if pd.notna(getattr(r, "size_cp_low", np.nan)) else "")
                    + (", not yet stable" if str(getattr(r, "stability", "")).startswith(("changed", "not enough")) else "")
                    for r in gg.itertuples()) + ".")
        gw = tiers[tiers.data_label == WITHHELD]
        if len(gw):
            says.append(f"Tiers, withheld: {cells(gw)} (reasons in the table).")
    # open inputs that unlock advice (from the settings, not the data)
    sch = load_schedule(cfg)
    sched_first, sched_last = (sch.week.min(), sch.week.max()) if sch is not None else (None, None)
    vv = cfg.get("_value")
    if cfg.get("V") is None and vv is not None:
        ve = vv.groupby(level=1).apply(lambda g: (g.V_est * g.repeat_rate).sum() / g.repeat_rate.sum())
        ask.append(f"Value after day 30 is estimated, not measured: monthly margin of an engaged customer from this file x "
                   f"{float(vv.L.iloc[0]):g} engaged months (ASSUMPTION, benchmarked on published retention; range "
                   f"{float(vv.L_low.iloc[0]):g}-{float(vv.L_high.iloc[0]):g}). That is about "
                   + ", ".join(f"EUR {v:,.0f} per {c.lower()} activated user" for c, v in ve.items())
                   + ". Replace engaged_months_after_day30 with your own retention data when you have it; rows that flip "
                   "inside the range are labelled scenarios.")
    elif cfg.get("V") is None:
        ask.append("Ask finance for V, the value of an activated user after day 30, before the readout: the test's go/no-go "
                   "measure D(V) depends on it." if cfg.get("experiment_status") == "running" else
                   "Ask finance for V, the value of an activated user after day 30. Paid tier choices and whether an ads cut "
                   "pays off depend on it (the ads and tier rows show the break-even V where the data gives one).")
    if cfg.get("tier_assignment_random", "unknown") != "yes" and cfg.get("experiment_status") != "running":
        ask.append("Ask ops how discount tiers are assigned. Tier advice from this file stays a scenario until it is confirmed random.")
    if cfg.get("experiment_status") == "not_started" and not cfg.get("test_owner"):
        ask.append(f"Name the {name} owner (test_owner in tool/config.yaml) before the test starts.")
    if (cfg.get("experiment_status") == "not_started" and len(res.ads_avg) and "plan_from_config" in res.ads_avg
            and not res.ads_avg.plan_from_config.all()):
        ask.append("Enter each market's planned weekly ads budget (planned_budget in tool/config.yaml). Until then the plan is "
                   "assumed to be the market's recent average spend.")
    if status == "not_started" and sched_first is not None and coming_week(cfg) >= sched_first and (sched_last is None or coming_week(cfg) <= sched_last):
        ask.append(f"The {name} is scheduled to be running: set experiment_status to running in tool/config.yaml.")
    if status == "read_out":
        er = cfg.get("experiment_results") or {}
        need = [k for k in ("D_low", "D_high", "E3_cp_low", "E3_cp_high", "E3_act_low_pp") if er.get(k) is None]
        if need:
            ask.append(f"Enter the test results in tool/config.yaml (experiment_results): {', '.join(need)}.")
    if cfg.get("experiment_status") == "running" and str(cfg.get("extension_triggered", "unknown")).lower() == "unknown":
        ask.append("After the 31 Mar interim, set extension_triggered (yes or no). Until then extension blocks run at planned budget.")
    d = res.data
    data = ""
    if len(d) and "cohort_week" in d:
        m30 = d[d.mature30].cohort_week.max() if "mature30" in d and d.mature30.any() else None
        n_w = int(res.metrics.weeks_used.min()) if len(res.metrics) and "weeks_used" in res.metrics else 0
        data = (f"Advice is for the week of {coming_week(cfg).date()}. Latest cohort in the file: {d.cohort_week.max().date()}; "
                f"latest with complete 30-day results: {m30.date() if m30 is not None else 'none'}"
                + (f" ({age} weeks behind the run date)" if age else "") + f". Tier comparisons use the last {n_w} complete weeks"
                + (f" (fewer than {cfg['window_warn_below']}, so intervals and flip rates are crude)" if n_w < cfg["window_warn_below"] else "")
                + ".")
    return {"do": do, "says": says, "ask": ask, "data": data}


# =============================================================================================
# Stability across runs
# =============================================================================================
def recorded_weeks(state_dir: str | Path) -> list:
    """Data weeks (latest cohort_week of the loaded data) already in the run history."""
    p = Path(state_dir) / "run_history.json"
    return [h.get("data_week") for h in json.loads(p.read_text())] if p.exists() else []


def apply_stability(recs: pd.DataFrame, state_dir: str | Path, cfg, save=True, run_label=None,
                    data_week=None) -> pd.DataFrame:
    """Run history: says what changed since the last recorded run on earlier data ('changed_since_last_run') and, when
    asked, records this run. It no longer decides 'supported by evidence': that comes from the back-test inside the file
    (recommend(), column 'stability'), so a first run on a full history can already be supported.
    Each recorded run stores the latest cohort week of its data (`data_week`). Earlier runs count only if their data
    ends before the current data; re-recording the same data week replaces that entry instead of adding one."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    hist_path = state_dir / "run_history.json"
    hist = json.loads(hist_path.read_text()) if hist_path.exists() else []
    cur = str(pd.Timestamp(data_week).date()) if data_week is not None else None
    by_week = {}
    for h in hist:                      # entries without a data week (or with the same/newer data) never count
        w = h.get("data_week")
        if cur is not None and w is not None and w < cur:
            by_week[w] = h              # later records of the same data week replace earlier ones
    prior = [by_week[w] for w in sorted(by_week)]
    recs = recs.copy()
    says = recs["data_says"] if "data_says" in recs else pd.Series("-", index=recs.index)
    # amounts and dates change every week, so compare the instruction and the stable part of what the data says
    recs["signature"] = recs.action + " | " + says.map(_say_key)
    keys = recs.level + " | " + recs.market_id + " | " + recs.acquisition_channel
    changed = []
    for k, sig in zip(keys, recs.signature):
        last = prior[-1]["recs"].get(k) if prior else None
        changed.append("first run" if last is None else ("no" if last == sig else f"yes (was: {last})"))
    recs["changed_since_last_run"] = changed
    if "stability" not in recs:
        recs["stability"] = "-"
    if save and cur is not None:
        hist = [h for h in hist if h.get("data_week") != cur]
        hist.append({"run": run_label or dt.datetime.now().isoformat(timespec="seconds"), "as_of": str(as_of_date(cfg).date()),
                     "data_week": cur, "recs": dict(zip(keys, recs.signature))})
        hist_path.write_text(json.dumps(hist, indent=1))
    return recs.drop(columns=["signature"])


# =============================================================================================
# Trend data for charts
# =============================================================================================
def trend_data(df: pd.DataFrame, cfg) -> pd.DataFrame:
    g = df[~df.future].groupby(["market_id", "acquisition_channel", "cohort_week"])[NUM + ["mature30", "mature14"]].agg(
        {**{c: "sum" for c in NUM}, "mature30": "all", "mature14": "all"}).reset_index()
    g["cp_per_signup"] = np.where(g.mature30, g.contribution_profit_30d / g.signups, np.nan)
    g["activation_rate_14d"] = np.where(g.mature14, g.activated_users_14d / g.signups, np.nan)
    sched = load_schedule(cfg)
    if sched is not None:
        g = g.merge(sched[["week", "market", "arm", "phase"]].rename(columns={"week": "cohort_week", "market": "market_id"}),
                    on=["cohort_week", "market_id"], how="left")
        ext = str(cfg.get("extension_triggered", "unknown")).lower()
        g["cut_week"] = (g.arm == "cut") & ((g.phase != "extension") | (ext == "yes"))   # extension cuts only if triggered
    else:
        g["cut_week"] = False
    return g


# =============================================================================================
# One call for the app and the tests
# =============================================================================================
@dataclass
class Result:
    data: pd.DataFrame
    report: LoadReport
    checks: list
    artefacts: dict
    metrics: pd.DataFrame
    bootstrap: pd.DataFrame
    ads_avg: pd.DataFrame
    pooled_ads: dict
    guardrails: pd.DataFrame
    recs: pd.DataFrame
    warnings: list


def backtest_says(df: pd.DataFrame, rep: LoadReport, cfg) -> list | None:
    """Rerun the same rules on the file with its latest k complete (30-day) weeks removed, for k = 1 .. stability_runs - 1,
    and return what the data said each time: [{(level, market, channel): data_says}]. A change is 'supported' only if
    every back-test gives the same answer, so stability comes from the file itself, not from how often the tool was run.
    Returns [] when there are too few complete weeks to back-test, None when stability_runs <= 1."""
    n = int(cfg.get("stability_runs", 2)) - 1
    if n < 1:
        return None
    mw = sorted(df.loc[df.mature30, "cohort_week"].unique())
    out = []
    for k in range(1, n + 1):
        if len(mw) <= k:
            return []
        d = df[df.cohort_week < mw[-k]]
        # the outlier gate only tests the latest complete week; rerun on a shorter file it would test a different week,
        # so a data flag would read as 'the answer changed'. The back-test compares decisions, so that gate is left out.
        ch = [c for c in validate(d, rep, cfg)[0] if not c.name.startswith("Latest-week outliers")]
        w = window_rows(d, cfg)
        avg, pe = ads_evidence(d, w, cfg)
        r = recommend(d, ch, cell_metrics(w, cfg), tier_bootstrap(w, cfg), avg, pe, pd.DataFrame(), cfg)
        out.append({(x.level, x.market_id, x.acquisition_channel): x.data_says for x in r.itertuples()})
    return out


def run_pipeline(sources, cfg, state_dir, save_history=True, run_label=None) -> Result:
    df, rep = load_inputs(sources, cfg.get("restatement_use"))
    warnings = list(cfg.get("config_warnings", []))
    if rep.missing_columns:
        checks, art = validate(df, rep, cfg)
        empty = pd.DataFrame()
        recs = pd.DataFrame([{"level": "all", "market_id": "-", "acquisition_channel": "-", "action": "no recommendation",
                              "target": "-", "confidence": "-", "rule_applied": "blocked: schema"}])
        return Result(df, rep, checks, art, empty, empty, empty, {}, empty, recs, ["Input is missing required columns."])
    df = add_maturity(df, cfg)
    if df.future.any():
        warnings.append(f"{int(df.future.sum())} rows are dated after the run date and are ignored.")
        df = df[~df.future]
    checks, art = validate(df, rep, cfg)
    win = window_rows(df, cfg)                 # the window size is stated in the summary line, not as a warning
    hold = pretest_hold(cfg)
    if hold is not None and not hold["schedule_found"]:
        warnings.append(f"Experiment schedule not found or unreadable ({cfg.get('experiment_schedule')}): tiers are held for the "
                        f"{exp_name(cfg)} from {hold['from'].date()} with no end date. Fix experiment_schedule in tool/config.yaml.")
    cfg["_value"] = value_model(df, cfg)       # value after day 30 on repeaters (None when engaged life isn't set)
    met = cell_metrics(win, cfg)
    boot = tier_bootstrap(win, cfg)
    ads_avg, pooled_est = ads_evidence(df, win, cfg)
    backtest = backtest_says(df, rep, cfg) if cfg.get("experiment_status") in ("not_started", "read_out") else None
    unknown_plan = sorted(set(cfg.get("planned_budget") or {}) - set(df.market_id.unique()))
    if unknown_plan:
        warnings.append(f"planned_budget names market(s) not in the file: {', '.join(map(str, unknown_plan))}. Check the spelling.")
    sched = load_schedule(cfg)
    if cfg.get("experiment_status") in ("running", "read_out"):
        if sched is None:                    # test weeks can't be dated: a pre-test breach must never read as a test stop
            guard = pd.DataFrame()
            guard.attrs["not_checked"] = "schedule missing, so the test weeks can't be dated"
        else:
            guard = guardrail_status(df, cfg, sched.week.min())
            if not len(guard):
                guard.attrs["not_checked"] = "threshold file missing or unreadable"
                warnings.append(f"Guardrail thresholds not found or unreadable ({cfg.get('guardrail_thresholds')}): stops cannot be "
                                "checked. Fix guardrail_thresholds in tool/config.yaml.")
            else:
                nc = sorted(guard[guard.status.str.startswith("not checked")].market_id.unique())
                if nc:
                    guard.attrs["not_checked"] = "no thresholds for these markets in the threshold file"
                    warnings.append(f"Guardrail thresholds missing for {', '.join(nc)}: those markets' guardrails are not checked, "
                                    "and a read-out Go is blocked until they are.")
        if sched is None:
            warnings.append(f"Experiment is {cfg['experiment_status']} but the schedule file was not found or is unreadable "
                            f"({cfg.get('experiment_schedule')}): ads and tier rows are blocked while running. Fix experiment_schedule.")
    else:
        guard = pd.DataFrame()
    recs = recommend(df, checks, met, boot, ads_avg, pooled_est, guard, cfg, backtest=backtest, age=art.get("data_age_weeks"))
    recs = apply_stability(recs, state_dir, cfg, save=save_history, run_label=run_label,
                           data_week=df.cohort_week.max() if len(df) else None)
    art["value_model"] = cfg.get("_value")
    return Result(df, rep, checks, art, met, boot, ads_avg, pooled_est, guard, recs, warnings)


def export_table(res: Result, cfg) -> pd.DataFrame:
    out = res.recs.copy()
    out["run_as_of"] = str(as_of_date(cfg).date())
    out["config_V"] = cfg.get("V")
    out["config_experiment_status"] = cfg.get("experiment_status")
    out["config_tier_assignment_random"] = cfg.get("tier_assignment_random")
    out["config_window_weeks"] = cfg.get("window_weeks")
    out["config_experiment"] = f"{exp_name(cfg)} ({cfg.get('experiment_id') or '-'})"
    first = ["level", "market_id", "acquisition_channel", "data_says", "data_label", "action", "target", "confidence", "sizing",
             "evidence", "comparison", "uncertainty", "assumptions", "proposed_experiment", "labels", "rule_applied", "stability",
             "changed_since_last_run", "plan_eur", "size_cp_low", "size_cp_high", "size_net_act_low", "size_net_act_high", "size_act",
             "size_rep"]
    out = out.reindex(columns=first + [c for c in out.columns if c not in first])
    return out
