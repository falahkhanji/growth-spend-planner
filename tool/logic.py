"""Weekly growth spend planner: ads budget and first-order discounts: all calculations, checks and recommendation rules.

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

ADS_CAVEAT = ("Ads advice rests on 30-day CP and on week-to-week variation in each market's ad spend only. "
              "Ad efficiency by discount tier is not observable (ad spend is split pro rata across tiers).")
LOADED_COST_NOTE = ("Ad spend is split pro rata across tiers, so tier differences in fully loaded cost come only "
                    "from activation rates, not from ad efficiency.")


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
    })
    if V is not None:
        out["value_per_signup"] = out.cp_per_signup + V * out.activation_rate
    return out


def cell_metrics(win: pd.DataFrame, cfg) -> pd.DataFrame:
    V = cfg.get("V")
    rows = []
    for (m, c, t), g in win.groupby(["market_id", "acquisition_channel", "discount_depth_pct"]):
        r = pooled(g, V)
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
            "discount_cost_per_activated", "fully_loaded_cost_per_activated", "cp_per_signup"]
    if V is not None:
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

        def score(rows):
            s_cp, s_act, s_den = num_cp[rows].sum(0), num_act[rows].sum(0), den[rows].sum(0)
            v = s_cp / s_den
            if V is not None:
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
        out.append({"market_id": m, "acquisition_channel": c, "metric": "value_per_signup" if V is not None else "cp_per_signup",
                    "best_tier": tiers[best], "best_value": point[best], "runner_up_tier": tiers[runner],
                    "runner_up_value": point[runner], "gap": point[best] - point[runner], "gap_low": lo, "gap_high": hi,
                    "best_tier_flip_rate": flip, "weeks": len(weeks)})
    return pd.DataFrame(out)


def ads_evidence(df: pd.DataFrame, win: pd.DataFrame, cfg) -> tuple[pd.DataFrame, dict]:
    """Per market: average ad cost per paid activation in the window. Pooled across markets and the full
    mature history: marginal ad cost per paid activation from within-market variation (market fixed
    effects + market trends). OBSERVATIONAL: ad spend was never randomised."""
    paid = paid_channels(df)
    w = win[win.acquisition_channel.isin(paid)]
    per = w.groupby("market_id")[NUM].sum()
    avg = (per.perf_ad_spend / per.activated_users_14d).rename("avg_ad_cost_per_paid_activation").to_frame()
    avg["weekly_ad_spend"] = per.perf_ad_spend / w.groupby("market_id").cohort_week.nunique()
    avg["weeks"] = w.groupby("market_id").cohort_week.nunique()
    avg["window_to"] = w.groupby("market_id").cohort_week.max()
    pooled_est = {"available": False, "source": f"Part 1 pooled estimate (config): EUR {cfg['part1_marginal_cost_per_paid_activation']}"}
    h = df[df.mature30 & df.acquisition_channel.isin(paid)].groupby(["market_id", "cohort_week"])[NUM].sum().reset_index()
    if h.cohort_week.nunique() >= 20 and h.market_id.nunique() >= 2:
        try:
            import statsmodels.formula.api as smf
            h["t"] = h.groupby("market_id").cohort_week.rank()
            f = smf.ols("activated_users_14d ~ perf_ad_spend + C(market_id) + C(market_id):t", h).fit(cov_type="HC1")
            b, (lo, hi) = f.params["perf_ad_spend"], f.conf_int().loc["perf_ad_spend"]
            if b > 0 and lo > 0:
                pooled_est = {"available": True, "marginal_cost": 1 / b, "low": 1 / hi, "high": 1 / lo,
                              "weeks": int(h.cohort_week.nunique()),
                              "source": f"pooled across {h.market_id.nunique()} markets, {h.cohort_week.nunique()} mature weeks, "
                                        "market fixed effects and trends (observational)"}
        except Exception:
            pass
    return avg, pooled_est


# =============================================================================================
# Experiment schedule and guardrails
# =============================================================================================
def load_schedule(cfg) -> pd.DataFrame | None:
    """The Part 2 schedule (week x market -> arm, phase). None if the file is missing, unreadable, empty or lacks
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
    """Pre-test tier hold. Before the Part 2 test (experiment_status not_started), tiers are held at the current
    25%-per-tier split from `pretest_hold_from` (the first Part 2 pre-period week) to the last scheduled test week.
    Part 2 needs a clean pre-period, and paid 15% vs 30% is the test's own question, so moving tiers would bias it.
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
    """Compare each market's weekly series with the Part 2 guardrail thresholds (p16). A metric beyond its threshold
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
    """Read-out rule for the paid tier (Part 2 E3): non-inferiority of paid 30% vs 15% on 30-day CP per signup at
    margin e3_margin, plus an activation lift above 0. Single look, one-sided alpha 0.05."""
    lo, hi, act = er.get("E3_cp_low"), er.get("E3_cp_high"), er.get("E3_act_low_pp")
    margin = float(cfg.get("e3_margin", -0.5))
    common = {**base, "comparison": "paid 30% vs 15%, randomised tier arm (Part 2 E3)",
              "uncertainty": "single look, one-sided alpha 0.05", "assumptions": "-", "labels": v_label}
    if lo is None or hi is None:
        return {**common, "action": "no recommendation", "target": "keep paid at 15% until the E3 result is entered",
                "evidence": "-", "confidence": "-", "rule_applied": "c. readout needs the E3 interval in config (E3_cp_low, E3_cp_high)"}
    if act is None:
        return {**common, "action": "no recommendation", "target": "keep paid at 15% until the E3 activation lift is entered",
                "evidence": f"E3 30-day CP per signup, 30% minus 15%: EUR {lo:+.2f} to {hi:+.2f}; activation lift not entered",
                "confidence": "-", "rule_applied": "c. readout needs E3_act_low_pp (the activation lift's lower bound) in config"}
    ev = (f"E3 30-day CP per signup, 30% minus 15%: EUR {lo:+.2f} to {hi:+.2f} (margin {margin:+.2f})"
          + f"; activation lift lower bound {act:+.1f}pp")
    if lo > margin and act > 0:
        a, t, cf, rl = "change discount tier", "move paid signups from the 15% tier to 30%", "supported by evidence", "c. Tier Go: non-inferiority passed and activation lift > 0"
    elif hi < margin:
        a, t, cf, rl = "maintain", "keep paid at 15%", "supported by evidence", "c. Tier Stop: E3 upper bound below the margin"
    else:
        a, t, cf = "maintain", "keep paid at 15%; retest in the next tier test", "scenario needing validation"
        rl = ("c. Tier Hold: E3 interval spans the margin" if lo <= margin else
              "c. Tier Hold: non-inferiority passed but the activation lift is not shown above 0")
    return {**common, "action": a, "target": t, "evidence": ev, "confidence": cf, "rule_applied": rl}


def recommend(df, checks, met, boot, ads_avg, pooled_est, guard, cfg) -> pd.DataFrame:
    V = cfg.get("V")
    status = cfg.get("experiment_status", "not_started")
    sched = load_schedule(cfg)
    week = coming_week(cfg)
    hold = pretest_hold(cfg)
    paid = paid_channels(df)
    markets = sorted(df.market_id.unique())
    channels = sorted(df.acquisition_channel.unique())
    blocked_all = [c.name for c in checks if c.scope == "all" and c.status == "fail"]
    mature_weeks = df[df.mature30].groupby(["market_id", "acquisition_channel"]).cohort_week.nunique()
    v_label = "30-day only (V not set)" if V is None else f"includes V = EUR {V:g} per activated user after day 30"
    er = cfg.get("experiment_results") or {}
    cut_pct = int(round(100 * (1 - (er.get("tested_cut_share") or 0.35))))
    owner = cfg.get("test_owner") or "test owner not named yet"
    ext = str(cfg.get("extension_triggered", "unknown")).strip().lower()
    first_test = sched.week.min() if sched is not None else None
    stopped = sorted(guard[guard.status.str.startswith("STOP")].market_id.unique()) if len(guard) else []
    stopped_ever = (sorted(guard[guard.fired_during_test.notna()].market_id.unique())
                    if len(guard) and "fired_during_test" in guard else [])
    guard_note = guard.attrs.get("not_checked") if hasattr(guard, "attrs") else None
    unchecked = (sorted(guard[guard.status.str.startswith("not checked")].market_id.unique()) if len(guard) else [])
    if status in ("running", "read_out") and not len(guard):
        unchecked = markets
    guard_missing = status in ("running", "read_out") and bool(unchecked)
    rows = []

    def in_test(m):
        """This week's schedule row for market m while the test runs, or None (a schedule gap)."""
        if status != "running" or sched is None:
            return None
        r = sched[(sched.market == m) & (sched.week == week)]
        return None if r.empty else r.iloc[0]

    gap_target = (f"the test schedule has no entry for the week of {week.date()}"
                  + ("" if sched is not None else " (schedule file not found)")
                  + f": change nothing and check with the test owner ({owner})")

    # ---------------- ads: one recommendation per market ----------------
    for m in markets:
        base = {"level": "ads budget (market)", "market_id": m, "acquisition_channel": ", ".join(paid) or "-"}
        reasons = blocked_all + _cell_failures([c for c in checks if c.scope in ("market", "all")], m)
        g = guard[guard.market_id == m] if len(guard) else pd.DataFrame()
        if m in unchecked and not len(g):
            g_txt = f"guardrails could not be checked ({guard_note or 'threshold file missing or unreadable'})"
        else:
            g_txt = "; ".join(f"{r.metric}: {r.status}" for r in g.itertuples() if r.status != "ok") or "all guardrails ok"
        avg = ads_avg.loc[m, "avg_ad_cost_per_paid_activation"] if m in ads_avg.index else np.nan
        spend = ads_avg.loc[m, "weekly_ad_spend"] if m in ads_avg.index else np.nan
        pe = pooled_est
        marg = (f"marginal EUR {pe['marginal_cost']:.0f} (EUR {pe['low']:.0f}-{pe['high']:.0f}), {pe['source']}"
                if pe.get("available") else pe["source"])
        if blocked_all:
            rows.append({**base, "action": "no recommendation", "target": "-", "evidence": "-", "comparison": "-",
                         "uncertainty": "-", "assumptions": ADS_CAVEAT, "confidence": "-", "labels": "",
                         "rule_applied": "blocked: " + ", ".join(blocked_all)})
            continue
        if status == "running":
            t = in_test(m)
            if m in stopped:                      # a stop in force wins over everything, including a schedule gap
                fired = min(x for x in g.stop_fired_week if pd.notna(x))
                rows.append({**base, "action": "stop test in this market",
                             "target": f"revert to planned budget now (guardrail stop fired week of {fired}); tell the test owner "
                                       f"({owner}). Stays in force until guardrail_resumed is set for {m}",
                             "evidence": f"Guardrails: {g_txt}", "comparison": "test protocol", "uncertainty": "-",
                             "assumptions": ADS_CAVEAT, "confidence": "test protocol", "labels": "",
                             "rule_applied": "a. experiment running: guardrail stop rule (2 consecutive weeks beyond threshold)"})
                continue
            if t is None:
                rows.append({**base, "action": "no recommendation", "target": gap_target, "evidence": f"Guardrails: {g_txt}",
                             "comparison": "test protocol", "uncertainty": "-", "assumptions": ADS_CAVEAT, "confidence": "-",
                             "labels": "", "rule_applied": "a. experiment running: schedule gap (no observational advice mid-test)"})
                continue
            if t.arm == "cut" and str(t.get("phase", "")) == "extension" and ext != "yes":
                tgt = (f"week of {week.date()}: planned budget (extension block; "
                       + ("not triggered at the 31 Mar interim)" if ext == "no" else
                          "set extension_triggered after the 31 Mar interim; no extension money before that decision)"))
            else:
                tgt = f"week of {week.date()}: " + (f"cut ads to {cut_pct}% of plan" if t.arm == "cut" else "planned budget")
            rows.append({**base, "action": "follow the Part 2 experiment schedule", "target": tgt,
                         "evidence": f"Guardrails: {g_txt}", "comparison": "test protocol", "uncertainty": "-",
                         "assumptions": ADS_CAVEAT, "confidence": "test protocol", "labels": "",
                         "rule_applied": "a. experiment running: no budget changes outside the schedule"})
            continue
        evidence = f"avg ad cost per paid activation (window) EUR {avg:.1f}" if pd.notna(avg) else "no paid data in window"
        if status == "read_out":
            missing = [k for k, v in (("V", V), ("D_low", er.get("D_low")), ("D_high", er.get("D_high"))) if v is None]
            if missing:
                rows.append({**base, "action": "no recommendation",
                             "target": f"enter {', '.join(missing)} in tool/config.yaml to get the read-out decision", "evidence": evidence,
                             "comparison": "-", "uncertainty": "-", "assumptions": ADS_CAVEAT, "confidence": "-",
                             "labels": v_label, "rule_applied": "c. readout needs V and the D(V) interval in config"})
                continue
            e1 = f"E1 EUR {er.get('E1_low')}-{er.get('E1_high')} per lost paid activation"
            dtxt = f"D(V) EUR {er['D_low']:,.0f} to {er['D_high']:,.0f} per market-week at V = {V:g}"
            e2_ok = er.get("E2_estimate") is None or er["E2_estimate"] > 0
            if er["D_low"] > 0 and e2_ok and guard_missing:
                action, target, conf, rule = ("maintain", f"keep the budget until the guardrails can be checked for "
                                              f"{', '.join(unchecked)} ({guard_note or 'thresholds missing for these markets'})",
                                              "scenario needing validation",
                                              "c. Go blocked: guardrails could not be checked (Part 2 requires no stops)")
            elif er["D_low"] > 0 and e2_ok and stopped_ever:
                action, target, conf, rule = ("maintain", f"keep the budget: guardrail stop(s) fired during the test in {', '.join(stopped_ever)}; "
                                              "review them before any cut", "scenario needing validation",
                                              "c. Go blocked: a guardrail stop fired during the test (Part 2 requires none)")
            elif er["D_low"] > 0 and e2_ok:
                action, target, conf, rule = "change ads budget", "cut 20-35% of planned budget (size from E1); stage the rollout", "supported by evidence", "c. Go: D(V) lower bound > 0, no guardrail stops"
            elif er["D_high"] < 0 or not e2_ok:
                action, target, conf, rule = "maintain", "keep the planned budget", "supported by evidence", "c. Stop: D(V) upper bound < 0 or E2 <= 0"
            else:
                action, target, conf, rule = "maintain", "keep the budget; re-read cohorts at 90 days; propose a city-level test", "scenario needing validation", "c. Hold: D(V) interval spans 0"
            if reasons:
                conf, rule = "scenario needing validation", rule + f" (downgraded: {', '.join(reasons)})"
            rows.append({**base, "action": action, "target": target, "evidence": f"{dtxt}; {e1}" + (f"; Guardrails: {g_txt}" if len(g) else ""),
                         "comparison": evidence, "uncertainty": "test intervals at the look's alpha", "assumptions": ADS_CAVEAT,
                         "confidence": conf, "labels": v_label, "rule_applied": rule})
            continue
        # before the test: keep the plan. No per-market cut is sized before the readout.
        last_test = sched.week.max() if sched is not None else None
        if first_test is None:
            start_txt = "Part 2 test start not scheduled (schedule file not found)"
        elif week < first_test:
            start_txt = f"Part 2 test starts week of {first_test.date()}; cut only in scheduled test weeks"
        elif week <= last_test:
            start_txt = (f"the Part 2 test is scheduled to run this week (first test week {first_test.date()}): set experiment_status "
                         "to running in tool/config.yaml to get this week's schedule; until then keep planned budget")
        else:
            start_txt = (f"the scheduled test window ({first_test.date()} to {last_test.date()}) has passed: update "
                         "experiment_status or the schedule")
        win_txt = (f"{int(ads_avg.loc[m, 'weeks'])} mature weeks to {ads_avg.loc[m, 'window_to'].date()}"
                   if m in ads_avg.index and "weeks" in ads_avg else "trailing window")
        rows.append({**base, "action": "keep planned budget",
                     "target": f"no change for the week of {week.date()}; {start_txt} (owner: {owner})",
                     "evidence": (f"avg weekly paid ad spend EUR {spend / 1000:.1f}k and avg ad cost per paid activation EUR {avg:.1f} "
                                  f"({win_txt})" if pd.notna(avg) and pd.notna(spend) else "no paid data in window"),
                     "comparison": marg, "uncertainty": "observational: ad spend was never randomised",
                     "assumptions": ADS_CAVEAT + " No per-market cut is sized before the Part 2 readout.",
                     "confidence": "test protocol" if hold is not None else "scenario needing validation", "labels": v_label,
                     "rule_applied": "b. before the test: keep planned budget, no sized per-market cut"
                                     + ("; Part 2 pre-period: budgets stay at plan" if hold is not None else "")
                                     + (f" (warnings: {', '.join(reasons)})" if reasons else "")})

    # ---------------- tiers: one recommendation per market x channel ----------------
    for m in markets:
        for c in channels:
            base = {"level": "discount tier", "market_id": m, "acquisition_channel": c}
            if blocked_all:
                rows.append({**base, "action": "no recommendation", "target": "-", "evidence": "-", "comparison": "-",
                             "uncertainty": "-", "assumptions": "-", "confidence": "-", "labels": "",
                             "rule_applied": "blocked: " + ", ".join(blocked_all)})
                continue
            if status == "running":
                if in_test(m) is None:
                    rows.append({**base, "action": "no recommendation", "target": gap_target, "evidence": "-",
                                 "comparison": "test protocol", "uncertainty": "-", "assumptions": "-", "confidence": "-",
                                 "labels": "", "rule_applied": "a. experiment running: schedule gap (no observational advice mid-test)"})
                else:
                    rows.append({**base, "action": "follow the Part 2 experiment schedule", "target": "keep tiers randomised 25% each",
                                 "evidence": "tier arm of the running test", "comparison": "test protocol", "uncertainty": "-",
                                 "assumptions": "-", "confidence": "test protocol", "labels": "",
                                 "rule_applied": "a. experiment running: no tier changes"})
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
            if withhold:
                rows.append({**base, "action": "no recommendation", "target": "keep the current tier mix",
                             "evidence": (f"best {r.best_tier:g} ({r.metric} {r.best_value:.2f}) vs {r.runner_up_tier:g} ({r.runner_up_value:.2f})"
                                          if not b.empty else "-"),
                             "comparison": "best vs runner-up tier, trailing window", "uncertainty":
                             (f"gap {r.gap_low:+.2f} to {r.gap_high:+.2f}; flips {r.best_tier_flip_rate:.0%}" if not b.empty else "-"),
                             "assumptions": "-", "confidence": "-", "labels": v_label,
                             "rule_applied": "withheld: " + "; ".join(withhold)})
                continue
            be = v_breakeven(met, m, c, r.best_tier) if V is None and r.metric == "cp_per_signup" else None
            be_txt = (f"; activation {be['a_best']:.1%} vs {be['a_run']:.1%} at {be['tier']:.0%}: {be['tier']:.0%} is better if an "
                      f"activated user is worth more than EUR {be['v']:.0f} after day 30" if be else "")
            ev = f"{r.metric}: {r.best_tier:.0%} {r.best_value:.2f} vs {r.runner_up_tier:.0%} {r.runner_up_value:.2f} EUR{be_txt}"
            unc = f"gap {r.gap_low:+.2f} to {r.gap_high:+.2f} ({cfg['ci_level']:.0%}); best tier flips in {r.best_tier_flip_rate:.0%} of resamples"
            if hold is not None:
                rows.append({**base, "action": "hold for the Part 2 test",
                             "target": "keep the current 25% per tier split " + (f"(first test week {hold['first'].date()})"
                                       if hold["first"] is not None else "(test schedule not found: check with the test owner)"),
                             "evidence": "leaning, not acted on: " + ev,
                             "comparison": f"best vs runner-up tier, last {int(r.weeks)} mature weeks", "uncertainty": unc,
                             "assumptions": "Part 2 needs tiers unchanged through its pre-period; paid 15% vs 30% is the test's own question",
                             "confidence": "test protocol", "labels": v_label,
                             "rule_applied": f"a0. pre-test hold: tiers held from {hold['from'].date()} (start of the Part 2 pre-period) "
                                             + (f"to {hold['last'].date()}" if hold["last"] is not None else "with no end date (schedule not found)")})
                continue
            conf = "supported by evidence"
            notes = []
            if c not in paid and cfg.get("tier_assignment_random", "unknown") != "yes":
                conf = "scenario needing validation"
                notes.append("tier assignment not confirmed random: organic tier differences may come from how tiers are targeted")
            if be and be["v"] <= float(cfg.get("v_breakeven_cap", 100)):
                conf = "scenario needing validation"
                notes.append(f"depends on V (not set): the {be['tier']:.0%} tier wins if an activated user is worth more "
                             f"than EUR {be['v']:.0f} after day 30 (at or below the v_breakeven_cap of EUR {float(cfg.get('v_breakeven_cap', 100)):.0f})")
            rows.append({**base, "action": "change discount tier", "target": f"concentrate on the {r.best_tier:.0%} tier",
                         "evidence": ev, "comparison": f"best vs runner-up tier, last {int(r.weeks)} mature weeks", "uncertainty": unc,
                         "assumptions": "; ".join(notes + ["tier assigned after signup; 30-day horizon"]),
                         "confidence": conf, "labels": v_label, "rule_applied": "tier rule: stable winner with a clear gap"})
    return pd.DataFrame(rows)


def action_summary(res, cfg) -> dict:
    """Plain-language summary for the top of the page, built only from the recommendation rows, the checks and
    the settings: 'do' = this week's actions in priority order, 'ask' = open inputs that unlock advice,
    'data' = which data the advice rests on. Never adds numbers the rows don't already contain."""
    recs = res.recs
    do, ask = [], []
    blocked = [c.name for c in res.checks if c.scope == "all" and c.status == "fail"]
    if blocked:
        return {"do": [f"Don't act on this file: {', '.join(blocked)} failed. Fix the file and load it again. "
                       "Until then, change nothing (budgets at plan, tiers as they are)."], "ask": [], "data": ""}
    ads = recs[recs.level.str.startswith("ads")]
    tiers = recs[recs.level == "discount tier"]
    names = lambda ms: ", ".join(str(m).replace("Market_", "") for m in ms)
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
    # 2. ads, grouped by instruction
    rest = ads[ads.action != "stop test in this market"]
    for (a, t), g in rest.groupby(["action", "target"], sort=False):
        who = "all markets" if len(g) == len(ads) else f"markets {names(g.market_id)}"
        lead = {"keep planned budget": "keep planned budget", "follow the Part 2 experiment schedule": "follow the test schedule",
                "change ads budget": "change the ads budget", "maintain": "keep the budget"}.get(a, a)
        do.append(f"Ads, {who}: {lead}. {t[0].upper() + t[1:]}." if a != "no recommendation" else f"Ads, {who}: no recommendation. {t}.")
    # 3. tiers, grouped by what to do with them
    cells = lambda g: ", ".join(short_cell(m, c) for m, c in zip(g.market_id, g.acquisition_channel))
    act_now = tiers[(tiers.action == "change discount tier") & (tiers.confidence == "supported by evidence")]
    for r in act_now.itertuples():
        do.append(f"Tiers, {short_cell(r.market_id, r.acquisition_channel)}: {r.target} (supported by evidence).")
    held = tiers[tiers.action == "hold for the Part 2 test"]
    if len(held):
        do.append(f"Tiers, {cells(held)}: keep the current 25% per tier split (Part 2 pre-period hold). "
                  "The leanings shown are not to act on.")
    sched_rows = tiers[tiers.action == "follow the Part 2 experiment schedule"]
    if len(sched_rows):
        do.append(f"Tiers, {cells(sched_rows)}: keep tiers randomised 25% each (test running).")
    keep = tiers[tiers.action == "maintain"]
    for (t), g in keep.groupby("target", sort=False):
        do.append(f"Tiers, {cells(g)}: {t}.")
    wait = tiers[(tiers.action == "change discount tier") & (tiers.confidence == "emerging, not yet stable")]
    if len(wait):
        do.append(f"Wait for next week's data before changing tiers in {cells(wait)}: the change has held for only one data week.")
    scen = tiers[(tiers.action == "change discount tier") & (tiers.confidence == "scenario needing validation")]
    if len(scen):
        do.append(f"Don't act yet on {cells(scen)}: each depends on an untested assumption (see the assumptions column).")
    wh = tiers[tiers.action == "no recommendation"]
    if len(wh):
        why = lambda r: ("data problem in the latest week" if "validation" in r else "too close to call" if ("flips" in r or "spans zero" in r)
                         else "test schedule gap" if "schedule" in r else "too little data" if "mature weeks" in r else r.replace("withheld: ", ""))
        do.append("No tier change, recommendation withheld: " + "; ".join(
            f"{short_cell(r.market_id, r.acquisition_channel)} ({why(str(r.rule_applied))})" for r in wh.itertuples()) + ".")
    # open inputs that unlock advice (from the settings, not the data)
    sch = load_schedule(cfg)
    sched_first, sched_last = (sch.week.min(), sch.week.max()) if sch is not None else (None, None)
    if cfg.get("V") is None:
        ask.append("Ask finance for V, the value of an activated user after day 30. Paid tier choices and the ads readout depend on it.")
    if cfg.get("tier_assignment_random", "unknown") != "yes" and cfg.get("experiment_status") != "running":
        ask.append("Ask ops how discount tiers are assigned. Organic tier advice stays a scenario until it is confirmed random.")
    if cfg.get("experiment_status") == "not_started" and not cfg.get("test_owner"):
        ask.append("Name the Part 2 test owner (test_owner in tool/config.yaml) before the test starts.")
    if status == "not_started" and sched_first is not None and coming_week(cfg) >= sched_first and (sched_last is None or coming_week(cfg) <= sched_last):
        ask.append("The Part 2 test is scheduled to be running: set experiment_status to running in tool/config.yaml.")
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
        data = (f"Advice is for the week of {coming_week(cfg).date()}. Latest cohort in the file: {d.cohort_week.max().date()}; "
                f"latest with complete 30-day results: {m30.date() if m30 is not None else 'none'}.")
    return {"do": do, "ask": ask, "data": data}


# =============================================================================================
# Stability across runs
# =============================================================================================
def recorded_weeks(state_dir: str | Path) -> list:
    """Data weeks (latest cohort_week of the loaded data) already in the run history."""
    p = Path(state_dir) / "run_history.json"
    return [h.get("data_week") for h in json.loads(p.read_text())] if p.exists() else []


def apply_stability(recs: pd.DataFrame, state_dir: str | Path, cfg, save=True, run_label=None,
                    data_week=None) -> pd.DataFrame:
    """A change counts as held over N runs only if those runs were on N different data weeks.
    Each recorded run stores the latest cohort week of its data (`data_week`). Earlier runs count toward the
    streak only if their data ends before the current data; re-recording the same data week replaces that
    entry instead of adding one. Re-running or re-recording the same file therefore never promotes a change."""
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
    need = cfg["stability_runs"]
    recs = recs.copy()
    recs["signature"] = recs.action + " | " + recs.target
    keys = recs.level + " | " + recs.market_id + " | " + recs.acquisition_channel
    stab, changed = [], []
    for k, sig, act, conf, rule in zip(keys, recs.signature, recs.action, recs.confidence, recs.rule_applied):
        prev = [h["recs"].get(k) for h in prior]
        run = 1
        for p in reversed(prev):
            if p == sig:
                run += 1
            else:
                break
        last = prev[-1] if prev else None
        changed.append("first run" if last is None else ("no" if last == sig else f"yes (was: {last})"))
        if act in CHANGE_ACTIONS and str(rule).startswith("c."):
            stab.append("test result: no wait")
        elif act in CHANGE_ACTIONS and run < need:
            stab.append(f"emerging, not yet stable ({run} of {need} runs)")
        else:
            stab.append("stable" if act in CHANGE_ACTIONS else "-")
    recs["stability"] = stab
    recs["changed_since_last_run"] = changed
    emerging = recs.stability.str.startswith("emerging") & (recs.confidence == "supported by evidence")
    recs.loc[emerging, "confidence"] = "emerging, not yet stable"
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
    win = window_rows(df, cfg)
    n_w = win.groupby(["market_id", "acquisition_channel"]).cohort_week.nunique().min() if len(win) else 0
    if n_w < cfg["window_warn_below"]:
        warnings.append(f"Trailing window has {n_w} mature weeks (< {cfg['window_warn_below']}): intervals and flip rates are crude.")
    hold = pretest_hold(cfg)
    if hold is not None and not hold["schedule_found"]:
        warnings.append(f"Experiment schedule not found or unreadable ({cfg.get('experiment_schedule')}): tiers are held for the Part 2 test "
                        f"from {hold['from'].date()} with no end date. Fix experiment_schedule in tool/config.yaml.")
    met = cell_metrics(win, cfg)
    boot = tier_bootstrap(win, cfg)
    ads_avg, pooled_est = ads_evidence(df, win, cfg)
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
    recs = recommend(df, checks, met, boot, ads_avg, pooled_est, guard, cfg)
    recs = apply_stability(recs, state_dir, cfg, save=save_history, run_label=run_label,
                           data_week=df.cohort_week.max() if len(df) else None)
    return Result(df, rep, checks, art, met, boot, ads_avg, pooled_est, guard, recs, warnings)


def export_table(res: Result, cfg) -> pd.DataFrame:
    out = res.recs.copy()
    out["run_as_of"] = str(as_of_date(cfg).date())
    out["config_V"] = cfg.get("V")
    out["config_experiment_status"] = cfg.get("experiment_status")
    out["config_tier_assignment_random"] = cfg.get("tier_assignment_random")
    out["config_window_weeks"] = cfg.get("window_weeks")
    return out
