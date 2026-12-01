# =============================================================================
# KESTREL Spacecraft Operations Dashboard
# app.py  —  100 % read-only  |  run with:  streamlit run app.py
# =============================================================================
#
# SECTION 0 — Imports & page config
# SECTION 1 — Data loaders  (@st.cache_data)
# SECTION 2 — Pass-planner logic  (pure functions)
# SECTION 3 — Telemetry logic    (pure functions)
# SECTION 4 — Tab renderers
# SECTION 5 — main()
#
# All file I/O is READ-ONLY.  No st.session_state writes for data.
# No subprocess, os.system, or disk writes anywhere in this file.
# =============================================================================

# ── SECTION 0 ─────────────────────────────────────────────────────────────────
import io
import textwrap
from datetime import datetime, timezone, timedelta
from pathlib import Path

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st
import yaml
from skyfield.api import EarthSatellite, load, wgs84

st.set_page_config(
    page_title="SATELLITE OPERATION DASHBOARD",
    page_icon="🛰️",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ── tuneable constants ─────────────────────────────────────────────────────────
DATA_DIR = Path(__file__).parent          # same folder as app.py

DEFAULT_REPLAY_UTC = datetime(2026, 9, 14, 0, 0, 0, tzinfo=timezone.utc)

TLE_WARN_H       = 24                     # hours before "stale" warning
TLE_CRIT_H       = 48                     # hours before "critical" banner

PASS_HORIZON_H     = 48                     # max prediction window
PASS_STEP_S        = 60                     # Skyfield search step (seconds)
TIGHT_TURNAROUND_S = 300                    # <5 min between LOS and next AOS
MAX_SIM_SATS       = 18                     # max virtual satellites for scaling sim

FROZEN_CHANNELS  = [                      # only continuous analog channels
    "batt_temp_c",
    "obc_temp_c",
    "pay_temp_c",
    "bus_voltage_v",
    "batt_voltage_v",
]
FROZEN_WINDOW    = 60                     # consecutive samples before "frozen"

TELEMETRY_CADENCE_S = 10                  # expected sample interval
GAP_THRESHOLD_S     = 20                  # Δt > 20 s counted as a gap

PERSISTENCE         = 3                   # limit samples for violation count
POWER_NEG_TOL_PCT   = -0.25               # orbit-over-orbit entry SoC noise tolerance


# ── SECTION 1 — Data loaders ──────────────────────────────────────────────────

@st.cache_data(show_spinner=False)
def load_tle_lines() -> list[tuple[str, str, str]]:
    """Read raw (name, line1, line2) 3-line TLE tuples from tle.txt."""
    text = (DATA_DIR / "tle.txt").read_text()
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    records = []
    i = 0
    while i + 2 < len(lines):
        name, tle1, tle2 = lines[i].strip(), lines[i + 1].strip(), lines[i + 2].strip()
        if tle1.startswith("1 ") and tle2.startswith("2 "):
            records.append((name, tle1, tle2))
            i += 3
        else:
            i += 1
    return records


@st.cache_resource(show_spinner="Loading TLEs …")
def load_tles() -> tuple[dict, dict]:
    """
    Returns (satellites: {sat_name: EarthSatellite}, epochs: {sat_name: datetime_utc})
    for every 3-line block in tle.txt.
    """
    ts = load.timescale(builtin=True)
    satellites, epochs = {}, {}
    for name, tle1, tle2 in load_tle_lines():
        sat = EarthSatellite(tle1, tle2, name, ts)
        satellites[name] = sat
        epochs[name] = sat.epoch.utc_datetime()
    return satellites, epochs


@st.cache_data(show_spinner="Loading ground stations …")
def load_stations() -> pd.DataFrame:
    df = pd.read_csv(DATA_DIR / "ground_stations.csv")
    df.columns = df.columns.str.strip()
    for c in df.select_dtypes("object").columns:
        df[c] = df[c].str.strip()
    return df


@st.cache_data(show_spinner="Loading telemetry (this may take a moment) …")
def load_telemetry() -> pd.DataFrame:
    df = pd.read_csv(DATA_DIR / "telemetry_48h.csv")
    df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], utc=True)
    return df


@st.cache_data(show_spinner="Loading TM limits …")
def load_limits() -> dict:
    with open(DATA_DIR / "tm_limits.yaml") as fh:
        return yaml.safe_load(fh)


@st.cache_data(show_spinner="Loading command dictionary …")
def load_commands() -> pd.DataFrame:
    df = pd.read_csv(DATA_DIR / "command_dictionary.csv")
    df.columns = df.columns.str.strip()
    for c in df.select_dtypes("object").columns:
        df[c] = df[c].str.strip()
    return df


# ── SECTION 2 — Pass-planner logic ───────────────────────────────────────────

def _now_utc() -> datetime:
    """Default mission replay clock (2026-09-14 00:00:00 UTC)."""
    return DEFAULT_REPLAY_UTC


def flag_stale_tles(epochs: dict, now_utc: datetime | None = None) -> pd.DataFrame:
    """
    Returns a DataFrame with columns:
      satellite, epoch_utc, age_h, status  (OK / WARNING / CRITICAL)
    """
    now = now_utc or _now_utc()
    rows = []
    for name, ep in epochs.items():
        age_h = (now - ep).total_seconds() / 3600
        if age_h > TLE_CRIT_H:
            status = "CRITICAL"
        elif age_h > TLE_WARN_H:
            status = "WARNING"
        else:
            status = "OK"
        rows.append(
            dict(satellite=name, epoch_utc=ep.strftime("%Y-%m-%d %H:%M UTC"),
                 age_h=round(age_h, 1), status=status)
        )
    return pd.DataFrame(rows)


def predict_passes(
    satellites: dict,
    stations_df: pd.DataFrame,
    sat_names: list,
    station_names: list,
    horizon_h: int,
    now_utc: datetime | None = None,
) -> pd.DataFrame:
    """
    Predict all passes for the selected satellites × stations over [now, now+horizon_h].
    Returns DataFrame with columns:
      satellite, station, aos_utc, los_utc, max_el_deg, max_el_utc,
      aos_az_deg, los_az_deg, duration_s
    """
    ts = load.timescale(builtin=True)
    ref_utc = now_utc or _now_utc()
    t0 = ts.from_datetime(ref_utc)
    t1 = ts.from_datetime(ref_utc + timedelta(hours=horizon_h))

    rows = []
    for _, gs_row in stations_df.iterrows():
        gs_name = gs_row["name"].strip()
        if gs_name not in station_names:
            continue
        gs = wgs84.latlon(
            float(gs_row["lat_deg"]),
            float(gs_row["lon_deg"]),
            elevation_m=float(gs_row["alt_m"]),
        )
        min_el = float(gs_row["min_elevation_deg"])

        for sat_name in sat_names:
            if sat_name not in satellites:
                continue
            sat = satellites[sat_name]
            try:
                times, events = sat.find_events(gs, t0, t1, altitude_degrees=min_el)
            except Exception:
                continue

            # events: 0=AOS, 1=max-el, 2=LOS  (repeating triplet)
            i = 0
            while i + 2 < len(times):
                if events[i] == 0 and events[i + 1] == 1 and events[i + 2] == 2:
                    t_aos = times[i]
                    t_max = times[i + 1]
                    t_los = times[i + 2]

                    diff_aos = (sat - gs).at(t_aos)
                    diff_max = (sat - gs).at(t_max)
                    diff_los = (sat - gs).at(t_los)

                    _, az_aos, _ = diff_aos.altaz()
                    el_max, _, _ = diff_max.altaz()
                    _, az_los, _ = diff_los.altaz()

                    aos_dt = t_aos.utc_datetime()
                    los_dt = t_los.utc_datetime()
                    max_dt = t_max.utc_datetime()

                    rows.append(dict(
                        satellite=sat_name,
                        station=gs_name,
                        aos_utc=aos_dt,
                        los_utc=los_dt,
                        max_el_deg=round(el_max.degrees, 1),
                        max_el_utc=max_dt,
                        aos_az_deg=round(az_aos.degrees, 1),
                        los_az_deg=round(az_los.degrees, 1),
                        duration_s=int((los_dt - aos_dt).total_seconds()),
                    ))
                    i += 3
                else:
                    i += 1

    if not rows:
        return pd.DataFrame(columns=[
            "satellite", "station", "aos_utc", "los_utc", "max_el_deg",
            "max_el_utc", "aos_az_deg", "los_az_deg", "duration_s",
        ])

    df = pd.DataFrame(rows)
    df["aos_utc"] = pd.to_datetime(df["aos_utc"], utc=True)
    df["los_utc"] = pd.to_datetime(df["los_utc"], utc=True)
    df["max_el_utc"] = pd.to_datetime(df["max_el_utc"], utc=True)
    df.sort_values("aos_utc", inplace=True)
    df.reset_index(drop=True, inplace=True)
    return df


def _tle_checksum(line68: str) -> int:
    """Compute standard NORAD TLE modulo-10 checksum over the first 68 characters."""
    total = 0
    for ch in line68[:68]:
        if ch.isdigit():
            total += int(ch)
        elif ch == "-":
            total += 1
    return total % 10


@st.cache_resource(show_spinner=False)
def generate_virtual_satellites(extra_count: int) -> tuple[dict, dict]:
    """
    Generate `extra_count` virtual satellites (SIM-SAT-7, SIM-SAT-8, ...) in memory
    by cloning baseline TLEs and shifting RAAN (cols 17-25) and Mean Anomaly (cols 43-51)
    with valid TLE modulo-10 checksums.
    """
    if extra_count <= 0:
        return {}, {}

    base_tles = load_tle_lines()
    if not base_tles:
        return {}, {}

    ts = load.timescale(builtin=True)
    sim_sats, sim_epochs = {}, {}
    n_base = len(base_tles)

    for idx in range(extra_count):
        sim_name = f"SIM-SAT-{n_base + 1 + idx}"
        _, tle1, tle2 = base_tles[idx % n_base]

        plane_idx = (idx // n_base) + 1
        slot_idx = idx % n_base

        base_raan = float(tle2[17:25])
        base_ma = float(tle2[43:51])
        new_raan = round((base_raan + plane_idx * 45.0) % 360.0, 4) % 360.0
        new_ma = round((base_ma + slot_idx * 60.0 + plane_idx * 25.0) % 360.0, 4) % 360.0

        body68 = f"{tle2[:17]}{new_raan:8.4f}{tle2[25:43]}{new_ma:8.4f}{tle2[51:68]}"
        new_tle2 = f"{body68}{_tle_checksum(body68)}"

        sat = EarthSatellite(tle1, new_tle2, sim_name, ts)
        sim_sats[sim_name] = sat
        sim_epochs[sim_name] = sat.epoch.utc_datetime()

    return sim_sats, sim_epochs


def detect_overlaps(passes_df: pd.DataFrame) -> pd.DataFrame:
    """
    Per station, find passes whose AOS–LOS intervals overlap.
    Returns DataFrame with columns: station, sat_a, sat_b, aos_a, los_a, aos_b, los_b
    """
    if passes_df.empty:
        return pd.DataFrame()

    overlaps = []
    for station, grp in passes_df.groupby("station"):
        grp = grp.sort_values("aos_utc").reset_index(drop=True)
        for i in range(len(grp)):
            for j in range(i + 1, len(grp)):
                a_aos = grp.loc[i, "aos_utc"]
                a_los = grp.loc[i, "los_utc"]
                b_aos = grp.loc[j, "aos_utc"]
                b_los = grp.loc[j, "los_utc"]
                # check interval overlap
                if b_aos < a_los and a_aos < b_los:
                    overlaps.append(dict(
                        station=station,
                        sat_a=grp.loc[i, "satellite"],
                        sat_b=grp.loc[j, "satellite"],
                        aos_a=a_aos,
                        los_a=a_los,
                        aos_b=b_aos,
                        los_b=b_los,
                    ))
    return pd.DataFrame(overlaps)


def analyze_station_conflicts(passes_df: pd.DataFrame) -> tuple[pd.Series, pd.DataFrame, dict]:
    """
    Analyze per-pass conflicts and single-antenna station bottlenecks.
    Returns:
      labels: Series indexed like passes_df with '⚠️ OVERLAP', '🟡 Tight (<5m)', or '✅ Clear'
      breakdown_df: per-station counts (hard_overlaps, tight_turnarounds, est_dropped_passes, servable_pct)
      totals: dict summarizing hard_overlaps, tight_turnarounds, est_dropped_passes
    """
    labels = pd.Series("✅ Clear", index=passes_df.index, dtype="object")
    if passes_df.empty:
        empty_bd = pd.DataFrame(columns=[
            "station", "total_passes", "hard_overlaps",
            "tight_turnarounds", "est_dropped_passes", "servable_pct",
        ])
        return labels, empty_bd, {"hard_overlaps": 0, "tight_turnarounds": 0, "est_dropped_passes": 0}

    breakdown_rows = []
    for station, grp in passes_df.groupby("station"):
        grp_sorted = grp.sort_values("aos_utc")
        idxs = grp_sorted.index.tolist()
        aos_list = grp_sorted["aos_utc"].tolist()
        los_list = grp_sorted["los_utc"].tolist()
        n = len(idxs)

        overlapping = set()
        hard_overlap_pairs = 0
        tight_turnarounds = 0

        for i in range(n):
            has_tight_next = False
            for j in range(i + 1, n):
                if aos_list[j] < los_list[i]:
                    overlapping.add(idxs[i])
                    overlapping.add(idxs[j])
                    hard_overlap_pairs += 1
                else:
                    gap_s = (aos_list[j] - los_list[i]).total_seconds()
                    if gap_s < TIGHT_TURNAROUND_S:
                        has_tight_next = True
                        tight_turnarounds += 1
                    break  # sorted by AOS; later passes have even larger gaps

            if idxs[i] in overlapping:
                labels.loc[idxs[i]] = "⚠️ OVERLAP"
            elif has_tight_next:
                labels.loc[idxs[i]] = "🟡 Tight (<5m)"

        # Greedy earliest-LOS interval scheduling gives the maximum servable passes on 1 antenna
        by_los = grp.sort_values("los_utc")
        served = 0
        last_los = None
        for _, row in by_los.iterrows():
            if last_los is None or row["aos_utc"] >= last_los:
                served += 1
                last_los = row["los_utc"]
        dropped = n - served

        breakdown_rows.append(dict(
            station=station,
            total_passes=n,
            hard_overlaps=hard_overlap_pairs,
            tight_turnarounds=tight_turnarounds,
            est_dropped_passes=dropped,
            servable_pct=round((served / n) * 100.0, 1) if n else 100.0,
        ))

    breakdown_df = pd.DataFrame(breakdown_rows).sort_values("station").reset_index(drop=True)
    totals = {
        "hard_overlaps": int(breakdown_df["hard_overlaps"].sum()),
        "tight_turnarounds": int(breakdown_df["tight_turnarounds"].sum()),
        "est_dropped_passes": int(breakdown_df["est_dropped_passes"].sum()),
    }
    return labels, breakdown_df, totals


# ── SECTION 3 — Telemetry logic ───────────────────────────────────────────────

def clean_telemetry(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """
    Returns (cleaned_df, dq_report).
    cleaned_df: de-duplicated and sorted copy (never touches disk).
    dq_report:  dict with duplicate_count, duplicates, ooo_count, ooo_rows,
                gap_count, gaps, frozen_count, frozen.
    """
    report = {}

    # 1. Duplicates
    dup_mask = df.duplicated(subset=["timestamp_utc"], keep="first")
    duplicates = []
    for idx in df.index[dup_mask]:
        duplicates.append(dict(
            raw_row_index=int(idx),
            timestamp_utc=df.loc[idx, "timestamp_utc"].isoformat(),
            batt_soc_pct=(
                round(float(df.loc[idx, "batt_soc_pct"]), 2)
                if "batt_soc_pct" in df.columns else None
            ),
            bus_voltage_v=(
                round(float(df.loc[idx, "bus_voltage_v"]), 2)
                if "bus_voltage_v" in df.columns else None
            ),
        ))
    report["duplicates"] = duplicates
    report["duplicate_count"] = len(duplicates)

    df_clean = df[~dup_mask].copy()

    # 2. Out-of-order (captured before sorting)
    dt_raw = df_clean["timestamp_utc"].diff().dt.total_seconds()
    ooo_rows = []
    for idx in df_clean.index[dt_raw < 0]:
        pos = df_clean.index.get_loc(idx)
        prev_idx = df_clean.index[pos - 1]
        ooo_rows.append(dict(
            raw_row_index=int(idx),
            timestamp_utc=df_clean.loc[idx, "timestamp_utc"].isoformat(),
            prev_timestamp_utc=df_clean.loc[prev_idx, "timestamp_utc"].isoformat(),
            time_jump_s=round(float(dt_raw.loc[idx]), 1),
        ))
    report["ooo_rows"] = ooo_rows
    report["ooo_count"] = len(ooo_rows)

    df_clean = df_clean.sort_values("timestamp_utc").reset_index(drop=True)

    # 3. Gaps
    dt_s = df_clean["timestamp_utc"].diff().dt.total_seconds()
    gap_mask = dt_s > GAP_THRESHOLD_S
    gaps = []
    for idx in df_clean.index[gap_mask]:
        dur_s = round(float(dt_s.loc[idx]), 1)
        gaps.append(dict(
            start=df_clean.loc[idx - 1, "timestamp_utc"].isoformat() if idx > 0 else "?",
            end=df_clean.loc[idx, "timestamp_utc"].isoformat(),
            duration_s=dur_s,
            missing_samples=int(round(dur_s / TELEMETRY_CADENCE_S)) - 1,
        ))
    report["gaps"] = gaps
    report["gap_count"] = len(gaps)

    # 4. Frozen sensors (continuous analog channels only)
    frozen = []
    for col in FROZEN_CHANNELS:
        if col not in df_clean.columns:
            continue
        series = df_clean[col].astype(float)
        rolling_std = series.rolling(FROZEN_WINDOW, min_periods=FROZEN_WINDOW).std()
        frozen_mask = rolling_std < 1e-6
        if frozen_mask.any():
            run_starts = df_clean.index[frozen_mask & ~frozen_mask.shift(1, fill_value=False)].tolist()
            run_ends = df_clean.index[frozen_mask & ~frozen_mask.shift(-1, fill_value=False)].tolist()
            for s_idx, e_idx in zip(run_starts, run_ends):
                win_start_idx = max(0, int(s_idx) - (FROZEN_WINDOW - 1))
                start_ts = df_clean.loc[win_start_idx, "timestamp_utc"]
                end_ts = df_clean.loc[e_idx, "timestamp_utc"]
                frozen.append(dict(
                    channel=col,
                    stuck_value=round(float(series.loc[e_idx]), 3),
                    start_utc=start_ts.isoformat(),
                    end_utc=end_ts.isoformat(),
                    duration_s=int((end_ts - start_ts).total_seconds()),
                ))
    report["frozen"] = frozen
    report["frozen_count"] = len(frozen)

    return df_clean, report


def eclipse_soc(df_clean: pd.DataFrame) -> pd.DataFrame:
    """
    Per eclipse interval compute SoC entry/exit, eclipse discharge, mean batt_current_a,
    and orbit-over-orbit recovery (current entry_soc_pct vs. previous orbit's entry_soc_pct).
    Labels each interval power-positive vs. power-negative based on orbit-over-orbit recovery.
    """
    if "eclipse" not in df_clean.columns:
        return pd.DataFrame()

    rows = []
    df_clean = df_clean.copy()
    df_clean["eclipse"] = pd.to_numeric(df_clean["eclipse"], errors="coerce").fillna(0).astype(int)

    # detect transitions
    transitions = df_clean["eclipse"].diff().fillna(0)
    entry_idxs = df_clean.index[transitions == 1].tolist()
    exit_idxs  = df_clean.index[transitions == -1].tolist()

    prev_entry_soc = None

    # pair up entries with the next exit
    for entry_i in entry_idxs:
        # find the next exit after entry_i
        later_exits = [e for e in exit_idxs if e > entry_i]
        if not later_exits:
            continue
        exit_i = later_exits[0]

        interval = df_clean.loc[entry_i:exit_i]
        entry_val = float(df_clean.loc[entry_i, "batt_soc_pct"]) if "batt_soc_pct" in df_clean else np.nan
        exit_val  = float(df_clean.loc[exit_i,  "batt_soc_pct"]) if "batt_soc_pct" in df_clean else np.nan
        has_soc = not (np.isnan(entry_val) or np.isnan(exit_val))

        eclipse_draw = round(exit_val - entry_val, 2) if has_soc else None
        orbit_delta = (
            round(entry_val - prev_entry_soc, 2)
            if (not np.isnan(entry_val) and prev_entry_soc is not None)
            else None
        )
        if not np.isnan(entry_val):
            prev_entry_soc = entry_val

        if orbit_delta is None:
            power_budget = "baseline (1st orbit)"
        elif orbit_delta < POWER_NEG_TOL_PCT:
            power_budget = "power-negative ⚠️"
        else:
            power_budget = "power-positive ✅"

        mean_i   = round(interval["batt_current_a"].mean(), 3) if "batt_current_a" in interval else np.nan
        duration = int((df_clean.loc[exit_i, "timestamp_utc"] - df_clean.loc[entry_i, "timestamp_utc"]).total_seconds())

        rows.append(dict(
            entry_utc=df_clean.loc[entry_i, "timestamp_utc"],
            exit_utc=df_clean.loc[exit_i,  "timestamp_utc"],
            duration_s=duration,
            entry_soc_pct=round(entry_val, 1) if not np.isnan(entry_val) else None,
            exit_soc_pct=round(exit_val,  1) if not np.isnan(exit_val)  else None,
            eclipse_draw_pct=eclipse_draw,
            orbit_delta_soc_pct=orbit_delta,
            mean_batt_current_a=mean_i,
            power_budget=power_budget,
        ))

    return pd.DataFrame(rows)


def limit_violations(df_clean: pd.DataFrame, limits: dict) -> pd.DataFrame:
    """
    Apply 3-sample persistence limit checking per tm_limits.yaml.
    Returns a DataFrame of sustained violations:
      parameter, severity, start_utc, end_utc, duration_s, peak_value
    """
    params = limits.get("parameters", {})
    persistence = limits.get("persistence_samples", PERSISTENCE)
    rows = []

    for param, cfg in params.items():
        if param not in df_clean.columns:
            continue

        series = pd.to_numeric(df_clean[param], errors="coerce")
        timestamps = df_clean["timestamp_utc"]

        def _check_band(mask_series, severity_label):
            """Find sustained violations using rolling sum."""
            sustained = mask_series.rolling(persistence, min_periods=persistence).sum() >= persistence
            # identify run-starts of sustained violations
            started = sustained & ~sustained.shift(1, fill_value=False)
            ended   = ~sustained & sustained.shift(1, fill_value=False)

            start_idxs = df_clean.index[started].tolist()
            end_idxs   = df_clean.index[ended].tolist()

            for s_i in start_idxs:
                later_ends = [e for e in end_idxs if e > s_i]
                e_i = later_ends[0] if later_ends else df_clean.index[-1]

                seg = series.loc[s_i:e_i]
                duration = int((timestamps.loc[e_i] - timestamps.loc[s_i]).total_seconds())
                peak = seg.max() if seg.mean() > 0 else seg.min()

                rows.append(dict(
                    parameter=param,
                    severity=severity_label,
                    start_utc=timestamps.loc[s_i],
                    end_utc=timestamps.loc[e_i],
                    duration_s=duration,
                    peak_value=round(float(peak), 4),
                ))

        # RED violations
        red_mask = pd.Series(False, index=df_clean.index)
        if "red_low" in cfg:
            red_mask |= series < cfg["red_low"]
        if "red_high" in cfg:
            red_mask |= series > cfg["red_high"]
        if red_mask.any():
            _check_band(red_mask, "RED")

        # YELLOW violations (exclude already-RED samples)
        yellow_mask = pd.Series(False, index=df_clean.index)
        if "yellow_low" in cfg:
            yellow_mask |= series < cfg["yellow_low"]
        if "yellow_high" in cfg:
            yellow_mask |= series > cfg["yellow_high"]
        yellow_mask &= ~red_mask   # don't double-count RED as YELLOW
        if yellow_mask.any():
            _check_band(yellow_mask, "YELLOW")

    if not rows:
        return pd.DataFrame(columns=[
            "parameter", "severity", "start_utc", "end_utc", "duration_s", "peak_value"
        ])

    vdf = pd.DataFrame(rows)
    sev_order = {"RED": 0, "YELLOW": 1}
    vdf["_sev_order"] = vdf["severity"].map(sev_order)
    vdf.sort_values(["_sev_order", "start_utc"], inplace=True)
    vdf.drop(columns=["_sev_order"], inplace=True)
    vdf.reset_index(drop=True, inplace=True)
    return vdf


# ── SECTION 4 — Tab renderers ─────────────────────────────────────────────────

# ── helpers ──────────────────────────────────────────────────────────────────

def _severity_color(val):
    """Return CSS background colour string for a severity value."""
    return {
        "CRITICAL": "background-color: #ff4b4b; color: white",
        "WARNING":  "background-color: #ffa500; color: black",
        "OK":       "background-color: #21c354; color: white",
        "RED":      "background-color: #ff4b4b; color: white",
        "YELLOW":   "background-color: #ffd700; color: black",
    }.get(val, "")


def _style_col(df: pd.DataFrame, col: str, fmt: dict | None = None):
    """Apply _severity_color row-wise on a single column, with optional number formatting."""
    styler = df.style.map(_severity_color, subset=[col])
    if fmt:
        styler = styler.format(fmt)
    return styler


def _render_input_sources(body_html: str) -> None:
    """Render a compact, theme-aware Verified Input Sources callout beneath a tab header."""
    st.markdown(
        f"""
        <div style="
            padding: 0.45rem 0.75rem;
            margin-bottom: 0.75rem;
            border-radius: 0.4rem;
            border: 1px solid rgba(128, 128, 128, 0.25);
            border-left: 3px solid #4a90e2;
            background-color: rgba(74, 144, 226, 0.08);
            font-size: 0.86rem;
            line-height: 1.4;
        ">
            📂 <strong>Verified Input Sources:</strong> {body_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


# ── Tab 1 ─────────────────────────────────────────────────────────────────────

def render_pass_planner(satellites, epochs, stations_df, now_utc: datetime):
    st.header("🛰️ Pass Planner")
    _render_input_sources(
        "<code>tle.txt</code> (SGP4 orbital elements &amp; epoch timestamps) &middot; "
        "<code>ground_stations.csv</code> (station coordinates &amp; 5.0&deg; elevation masks)"
    )

    # ── TLE age banners ──────────────────────────────────────────────────────
    tle_df = flag_stale_tles(epochs, now_utc=now_utc)
    crit = tle_df[tle_df["status"] == "CRITICAL"]
    warn = tle_df[tle_df["status"] == "WARNING"]

    if not crit.empty:
        st.error(
            "🔴 **CRITICAL — TLEs older than 48 h:** "
            + ", ".join(f"{r.satellite} ({r.age_h:.1f} h)" for _, r in crit.iterrows())
        )
    if not warn.empty:
        st.warning(
            "🟡 **WARNING — TLEs older than 24 h:** "
            + ", ".join(f"{r.satellite} ({r.age_h:.1f} h)" for _, r in warn.iterrows())
        )
    if crit.empty and warn.empty:
        st.success("✅ All TLE epochs are fresh (< 24 h old)")

    with st.expander("TLE age details", expanded=False):
        st.dataframe(
            _style_col(tle_df, "status", fmt={"age_h": "{:.1f}"}),
            use_container_width=True, hide_index=True,
        )

    st.divider()

    # ── constellation scaling & controls ─────────────────────────────────────
    extra_sats = st.slider(
        "Simulate Additional Satellites (Constellation Scaling)",
        min_value=0, max_value=MAX_SIM_SATS, value=0, step=1,
        help="Clones baseline TLEs in memory with shifted RAAN and Mean Anomaly to stress-test ground station capacity.",
    )

    sim_sats, _ = generate_virtual_satellites(extra_sats)
    all_satellites = {**satellites, **sim_sats}

    col_a, col_b, col_c = st.columns([2, 2, 1])
    with col_a:
        sat_names = st.multiselect(
            "Satellites", options=list(all_satellites.keys()),
            default=list(all_satellites.keys()),
            key=f"sat_select_{extra_sats}",
        )
    with col_b:
        all_stations = stations_df["name"].str.strip().tolist()
        station_names = st.multiselect(
            "Ground stations", options=all_stations, default=all_stations,
        )
    with col_c:
        horizon_h = st.slider(
            "Horizon (h)", min_value=6, max_value=PASS_HORIZON_H,
            value=PASS_HORIZON_H, step=6,
        )

    if not sat_names or not station_names:
        st.info("Select at least one satellite and one station.")
        return

    # ── predict ──────────────────────────────────────────────────────────────
    with st.spinner("Computing passes …"):
        predicted = predict_passes(
            all_satellites, stations_df, sat_names, station_names, horizon_h, now_utc=now_utc
        )

    if predicted.empty:
        st.info("No passes predicted in the selected window.")
        return

    # ── overlap & bottleneck analysis ────────────────────────────────────────
    overlaps = detect_overlaps(predicted)
    overlap_labels, breakdown_df, totals = analyze_station_conflicts(predicted)

    # ── summary metrics ──────────────────────────────────────────────────────
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Active satellites", len(sat_names))
    m2.metric("Passes predicted", len(predicted))
    m3.metric("Hard overlaps", totals["hard_overlaps"])
    m4.metric("Pass horizon", f"{horizon_h} h")

    # ── ground station bottleneck impact ─────────────────────────────────────
    st.subheader("Ground Station Bottleneck Impact")
    b1, b2, b3 = st.columns(3)
    b1.metric("Hard Overlaps", totals["hard_overlaps"])
    b2.metric("Tight Turnarounds (<5m)", totals["tight_turnarounds"])
    b3.metric("Est. Dropped Passes (1 antenna/station)", totals["est_dropped_passes"])

    st.dataframe(
        breakdown_df,
        use_container_width=True,
        hide_index=True,
        column_config={
            "station": "Station",
            "total_passes": "Total Passes",
            "hard_overlaps": "Hard Overlaps",
            "tight_turnarounds": "Tight (<5m)",
            "est_dropped_passes": "Est. Dropped",
            "servable_pct": st.column_config.NumberColumn("Servable (%)", format="%.1f%%"),
        },
    )

    st.divider()

    # ── predicted pass table ─────────────────────────────────────────────────
    st.subheader("Predicted passes")

    display = predicted.copy()
    for col in ["aos_utc", "los_utc", "max_el_utc"]:
        display[col] = display[col].dt.strftime("%Y-%m-%d %H:%M:%S")
    display["overlap"] = overlap_labels.values

    st.dataframe(display, use_container_width=True, hide_index=True,
                 column_config={"max_el_utc": st.column_config.TextColumn("max_el_utc")})

    # ── overlap detail ───────────────────────────────────────────────────────
    if not overlaps.empty:
        with st.expander(f"⚠️ Overlap details ({len(overlaps)} conflict(s))", expanded=False):
            ov_disp = overlaps.copy()
            for col in ["aos_a", "los_a", "aos_b", "los_b"]:
                ov_disp[col] = ov_disp[col].dt.strftime("%H:%M:%S")
            st.dataframe(ov_disp, use_container_width=True, hide_index=True)


# ── Tab 2 ─────────────────────────────────────────────────────────────────────

def render_telemetry(raw_df: pd.DataFrame, limits: dict):
    st.header("📡 Telemetry & Anomalies")
    _render_input_sources(
        "<code>telemetry_48h.csv</code> (48 h housekeeping telemetry at 10 s cadence) &middot; "
        "<code>tm_limits.yaml</code> (Yellow/Red thresholds &amp; 3-sample persistence rules)"
    )

    # ── clean once per session ───────────────────────────────────────────────
    @st.cache_data(show_spinner="Cleaning telemetry …")
    def _clean(df, cache_ver: int = 2):
        return clean_telemetry(df)

    df_clean, dq = _clean(raw_df, cache_ver=2)

    # ── DQ summary ───────────────────────────────────────────────────────────
    dup_count = dq.get("duplicate_count", 0)
    ooo_count = dq.get("ooo_count", 0)
    gap_count = dq.get("gap_count", 0)
    frozen_count = dq.get("frozen_count", 0)

    st.subheader("Data Quality")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Duplicate rows",    dup_count,
              delta=None if dup_count == 0 else "⚠️", delta_color="off")
    c2.metric("Out-of-order rows", ooo_count,
              delta=None if ooo_count == 0 else "⚠️", delta_color="off")
    c3.metric("Telemetry gaps",    gap_count,
              delta=None if gap_count == 0 else "⚠️", delta_color="off")
    c4.metric("Frozen channels",   frozen_count,
              delta=None if frozen_count == 0 else "⚠️", delta_color="off")

    has_dq_issues = any([dup_count, ooo_count, gap_count, frozen_count])
    with st.expander("DQ detail log", expanded=has_dq_issues):
        if dq.get("duplicates"):
            st.markdown("**Duplicate rows:**")
            st.dataframe(pd.DataFrame(dq.get("duplicates")), use_container_width=True, hide_index=True)
        if dq.get("ooo_rows"):
            st.markdown("**Out-of-order rows:**")
            st.dataframe(pd.DataFrame(dq.get("ooo_rows")), use_container_width=True, hide_index=True)
        if dq.get("gaps"):
            st.markdown("**Telemetry gaps (>20 s):**")
            st.dataframe(pd.DataFrame(dq.get("gaps")), use_container_width=True, hide_index=True)
        if dq.get("frozen"):
            st.markdown("**Frozen channels:**")
            st.dataframe(pd.DataFrame(dq.get("frozen")), use_container_width=True, hide_index=True)
        if not has_dq_issues:
            st.success("No DQ issues found.")

    st.divider()

    # ── Limit violations ─────────────────────────────────────────────────────
    st.subheader("Limit Violations (3-sample persistence)")

    @st.cache_data(show_spinner="Computing limit violations …")
    def _violations(df, lim):
        return limit_violations(df, lim)

    viol_df = _violations(df_clean, limits)

    if viol_df.empty:
        st.success("✅ No sustained limit violations in the 48 h window.")
    else:
        red_count    = int((viol_df["severity"] == "RED").sum())
        yellow_count = int((viol_df["severity"] == "YELLOW").sum())
        va, vb = st.columns(2)
        va.metric("🔴 RED violations",    red_count)
        vb.metric("🟡 YELLOW violations", yellow_count)

        viol_disp = viol_df.copy()
        for col in ["start_utc", "end_utc"]:
            viol_disp[col] = viol_disp[col].dt.strftime("%Y-%m-%d %H:%M:%S")

        st.dataframe(
            _style_col(viol_disp, "severity"),
            use_container_width=True, hide_index=True,
        )

    st.divider()

    # ── Time-series viewer ───────────────────────────────────────────────────
    st.subheader("Parameter time-series")

    monitored_params = list(limits.get("parameters", {}).keys())
    available = [p for p in monitored_params if p in df_clean.columns]
    selected = st.multiselect(
        "Select parameters to chart", options=available,
        default=available[:3] if len(available) >= 3 else available,
    )

    if selected:
        # time window slider
        t_min = df_clean["timestamp_utc"].min().to_pydatetime()
        t_max = df_clean["timestamp_utc"].max().to_pydatetime()
        t_range = st.slider(
            "Time window",
            min_value=t_min, max_value=t_max,
            value=(t_min, t_max),
            format="MM/DD/YY HH:mm",
        )
        mask = (df_clean["timestamp_utc"] >= t_range[0]) & (df_clean["timestamp_utc"] <= t_range[1])
        plot_df = df_clean.loc[mask, ["timestamp_utc"] + selected].copy()
        plot_df = plot_df.melt(id_vars="timestamp_utc", value_vars=selected,
                               var_name="parameter", value_name="value")
        plot_df["value"] = pd.to_numeric(plot_df["value"], errors="coerce")

        # build chart with limit lines
        base = alt.Chart(plot_df).mark_line(opacity=0.8).encode(
            x=alt.X("timestamp_utc:T", title="UTC"),
            y=alt.Y("value:Q", title="Value"),
            color=alt.Color("parameter:N"),
            tooltip=["timestamp_utc:T", "parameter:N",
                     alt.Tooltip("value:Q", format=".4f")],
        )

        # add horizontal rules for selected single parameter
        rule_layers = [base]
        if len(selected) == 1:
            param = selected[0]
            cfg = limits.get("parameters", {}).get(param, {})
            for key, colour in [
                ("red_high", "red"), ("red_low", "red"),
                ("yellow_high", "gold"), ("yellow_low", "gold"),
            ]:
                if key in cfg:
                    rule_layers.append(
                        alt.Chart(pd.DataFrame([{"v": cfg[key]}]))
                        .mark_rule(strokeDash=[4, 4], color=colour)
                        .encode(y="v:Q")
                    )

        st.altair_chart(
            alt.layer(*rule_layers).properties(height=320).interactive(),
            use_container_width=True,
        )

    st.divider()

    # ── Eclipse SoC ──────────────────────────────────────────────────────────
    st.subheader("Eclipse Power Budget")

    @st.cache_data(show_spinner="Analysing eclipse intervals …")
    def _eclipse(df):
        return eclipse_soc(df)

    ec_df = _eclipse(df_clean)
    if ec_df.empty:
        st.info("No eclipse transitions found in telemetry.")
    else:
        ec_disp = ec_df.copy()
        for col in ["entry_utc", "exit_utc"]:
            ec_disp[col] = ec_disp[col].dt.strftime("%Y-%m-%d %H:%M:%S")
        st.dataframe(ec_disp, use_container_width=True, hide_index=True)

        neg = ec_df[ec_df["power_budget"].str.contains("negative")]
        if not neg.empty:
            st.warning(
                f"⚠️ {len(neg)} eclipse interval(s) are **power-negative** "
                "(orbit-over-orbit entry SoC failed to recover — check solar array and heater draw)."
            )
        else:
            st.success("✅ All eclipse intervals are power-positive.")


# ── Tab 3 ─────────────────────────────────────────────────────────────────────

CONTINGENCY_MD = """
### Ground Checks (perform *before* any uplink session)
- [ ] Verify TLE age < 24 h for the scheduled satellite
- [ ] Confirm station AOS ≥ 2 min before first commanded word
- [ ] Battery SoC ≥ 70 % and bus voltage in GREEN (27.5 – 28.5 V)
- [ ] No active RED violations on power or attitude parameters
- [ ] Two-person concurrence obtained for all hazard-level ≥ 2 commands

---

### Abort Criteria
- [ ] **RED** on `batt_voltage_v` or `bus_voltage_v` → halt uplink immediately
- [ ] `obc_boot_count` increments during pass → switch to SAFE-mode commands only
- [ ] `att_err_deg` RED (> 2.0°) → abort payload commanding, notify ADCS
- [ ] Any **two or more simultaneous RED violations** → suspend pass

---

### Escalation Triggers
- [ ] Two or more RED violations simultaneously → page **Flight Director** within 5 min
- [ ] Frozen telemetry > 60 s → declare comms anomaly, follow *Comms Failure Runbook*
- [ ] Eclipse exit with **power-negative** ΔSoC → alert power subsystem engineer
- [ ] `obc_boot_count` ≥ 3 resets in 24 h → escalate to spacecraft systems lead
- [ ] `att_err_deg` sustained RED > 5 min → declare attitude anomaly
"""

HAZARD_COLORS = {0: "#e0e0e0", 1: "#fff3cd", 2: "#ffe0b2", 3: "#ffcdd2"}
HAZARD_LABELS = {
    0: "0 - Routine",
    1: "1 - Low",
    2: "2 - Hazardous",
    3: "3 - Critical",
}
HAZARD_COLORS_BY_LABEL = {HAZARD_LABELS[k]: v for k, v in HAZARD_COLORS.items()}


def render_commands(cmd_df: pd.DataFrame):
    st.header("📋 Command & Contingency Reference")
    _render_input_sources(
        "<code>command_dictionary.csv</code> (read-only telecommand catalog, hazard levels &amp; 2-person flags) &middot; "
        "Built-in Ops Contingency SOP"
    )
    st.caption("🔒 Read-only reference — no commands can be issued from this dashboard.")

    # ── search & filters ─────────────────────────────────────────────────────
    col_s, col_h, col_2p = st.columns([3, 1, 1])
    with col_s:
        search = st.text_input("🔍 Search commands", placeholder="name, subsystem, or description …")
    with col_h:
        haz_filter = st.multiselect(
            "Hazard level", options=[0, 1, 2, 3], default=[0, 1, 2, 3]
        )
    with col_2p:
        only_2p = st.checkbox("2-person only", value=False)

    filtered = cmd_df.copy()
    if search:
        q = search.lower()
        filtered = filtered[
            filtered.apply(lambda r: q in str(r.get("name", "")).lower()
                                     or q in str(r.get("subsystem", "")).lower()
                                     or q in str(r.get("description", "")).lower(), axis=1)
        ]
    if haz_filter is not None:
        filtered = filtered[filtered["hazard_level"].isin(haz_filter)]
    if only_2p:
        filtered = filtered[filtered["requires_two_person"].astype(str).str.lower() == "true"]

    # ── render table ─────────────────────────────────────────────────────────
    display = filtered.copy()
    # badge for 2-person requirement
    display["2-person"] = display["requires_two_person"].apply(
        lambda v: "🔐 YES" if str(v).lower() == "true" else ""
    )
    display["hazard_level"] = (
        display["hazard_level"].astype(int).map(lambda v: HAZARD_LABELS.get(v, str(v)))
    )

    def _color_hazard(val):
        bg = HAZARD_COLORS_BY_LABEL.get(val, HAZARD_COLORS.get(val, "#ffffff"))
        return f"background-color: {bg}; color: #111111; font-weight: 600;"

    st.markdown(f"**{len(display)} command(s) matched**")
    st.dataframe(
        display.style.map(_color_hazard, subset=["hazard_level"]),
        use_container_width=True, hide_index=True,
        column_config={
            "2-person": st.column_config.TextColumn("2-Person 🔐"),
            "hazard_level": st.column_config.TextColumn("Hazard ⚠️"),
        },
    )

    st.divider()

    # ── static contingency checklist ─────────────────────────────────────────
    st.subheader("Static Contingency Checklist")
    st.markdown(CONTINGENCY_MD)


# ── Tab 4 ─────────────────────────────────────────────────────────────────────

def generate_handover_md(
    tle_df: pd.DataFrame,
    upcoming: pd.DataFrame,
    dq: dict,
    viol_df: pd.DataFrame,
    ec_df: pd.DataFrame,
    operator_notes: str,
    now_utc: datetime | None = None,
) -> str:
    ref_utc = now_utc or _now_utc()
    now_str = ref_utc.strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Satellite Operation Shift Handover",
        f"_Mission Replay Clock: {now_str}_",
        "",
        "---",
        "",
        "## 1. TLE Health",
    ]

    for _, r in tle_df.iterrows():
        icon = {"OK": "✅", "WARNING": "🟡", "CRITICAL": "🔴"}.get(r["status"], "")
        lines.append(f"- {icon} **{r['satellite']}** — epoch {r['epoch_utc']}, age {r['age_h']} h → {r['status']}")

    lines += ["", "---", "", "## 2. Upcoming Passes (next 12 h)"]
    if upcoming.empty:
        lines.append("_No passes in the next 12 h._")
    else:
        lines.append("| Satellite | Station | AOS (UTC) | LOS (UTC) | Max El (°) | Duration (s) |")
        lines.append("|-----------|---------|-----------|-----------|------------|-------------|")
        for _, r in upcoming.iterrows():
            lines.append(
                f"| {r['satellite']} | {r['station']} "
                f"| {r['aos_utc'].strftime('%H:%M:%S')} "
                f"| {r['los_utc'].strftime('%H:%M:%S')} "
                f"| {r['max_el_deg']} | {r['duration_s']} |"
            )

    lines += ["", "---", "", "## 3. Active DQ Flags"]
    lines.append(f"- Duplicates: **{dq.get('duplicate_count', 0)}**")
    if dq.get("duplicates"):
        for d in dq["duplicates"][:5]:
            lines.append(f"  - Row {d['raw_row_index']}: {d['timestamp_utc']} (SoC={d['batt_soc_pct']}%, Bus={d['bus_voltage_v']}V)")
        if len(dq["duplicates"]) > 5:
            lines.append(f"  - … and {len(dq['duplicates']) - 5} more duplicates")
    lines.append(f"- Out-of-order rows: **{dq.get('ooo_count', 0)}**")
    if dq.get("ooo_rows"):
        for o in dq["ooo_rows"][:5]:
            lines.append(f"  - Row {o['raw_row_index']}: {o['timestamp_utc']} after {o['prev_timestamp_utc']} ({o['time_jump_s']:+.1f} s)")
    lines.append(f"- Telemetry gaps: **{dq.get('gap_count', 0)}**")
    if dq.get("gaps"):
        for g in dq["gaps"][:5]:
            lines.append(f"  - Gap: {g['start']} → {g['end']} ({g['duration_s']} s, {g['missing_samples']} missing samples)")
        if len(dq["gaps"]) > 5:
            lines.append(f"  - … and {len(dq['gaps']) - 5} more gaps")
    lines.append(f"- Frozen channels: **{dq.get('frozen_count', 0)}**")
    if dq.get("frozen"):
        for f in dq["frozen"]:
            lines.append(
                f"  - `{f['channel']}` stuck at {f['stuck_value']} "
                f"({f['start_utc']} → {f['end_utc']}, {f['duration_s']} s)"
            )

    lines += ["", "---", "", "## 4. Active Anomalies (Limit Violations)"]
    if viol_df is None or viol_df.empty:
        lines.append("_No sustained limit violations._")
    else:
        red_rows    = viol_df[viol_df["severity"] == "RED"]
        yellow_rows = viol_df[viol_df["severity"] == "YELLOW"]
        lines.append(f"🔴 RED: {len(red_rows)} | 🟡 YELLOW: {len(yellow_rows)}")
        lines.append("")
        lines.append("| Parameter | Severity | Start (UTC) | Duration (s) | Peak |")
        lines.append("|-----------|----------|-------------|-------------|------|")
        for _, v in viol_df.iterrows():
            icon = "🔴" if v["severity"] == "RED" else "🟡"
            lines.append(
                f"| `{v['parameter']}` | {icon} {v['severity']} "
                f"| {v['start_utc'].strftime('%Y-%m-%d %H:%M:%S')} "
                f"| {v['duration_s']} | {v['peak_value']} |"
            )

    lines += ["", "---", "", "## 5. Eclipse Power Budget (last 5 intervals)"]
    if ec_df is None or ec_df.empty:
        lines.append("_No eclipse intervals found._")
    else:
        for _, e in ec_df.tail(5).iterrows():
            orb_d = e.get("orbit_delta_soc_pct")
            orb_str = "N/A" if pd.isna(orb_d) else f"{float(orb_d):+.2f}%"
            draw_d = e.get("eclipse_draw_pct")
            draw_str = "N/A" if pd.isna(draw_d) else f"{float(draw_d):+.2f}%"
            lines.append(
                f"- {e['entry_utc'].strftime('%H:%M')} → {e['exit_utc'].strftime('%H:%M')} "
                f"orbit ΔSoC={orb_str} (eclipse draw {draw_str}) · {e['power_budget']}"
            )

    lines += ["", "---", "", "## 6. Operator Notes"]
    if operator_notes.strip():
        for ln in operator_notes.strip().splitlines():
            lines.append(ln)
    else:
        lines.append("_None recorded._")

    return "\n".join(lines)


def render_handover(
    tle_df: pd.DataFrame,
    predicted: pd.DataFrame,
    dq: dict,
    viol_df: pd.DataFrame,
    ec_df: pd.DataFrame,
    now_utc: datetime | None = None,
):
    st.header("📝 Shift Handover")
    _render_input_sources(
        "<code>tle.txt</code> &middot; <code>ground_stations.csv</code> &middot; "
        "<code>telemetry_48h.csv</code> &middot; <code>tm_limits.yaml</code> "
        "(aggregated in-memory + session-only operator notes)"
    )
    st.caption("Generate and download a Markdown handover summary. Nothing is written to disk.")

    operator_notes = st.text_area(
        "Operator notes (session-only, not persisted)",
        height=120,
        placeholder="Describe any open items, decisions made this shift, or actions for the next crew …",
    )

    # upcoming 12 h
    ref_utc = now_utc or _now_utc()
    cutoff = ref_utc + timedelta(hours=12)
    upcoming = pd.DataFrame()
    if predicted is not None and not predicted.empty:
        upcoming = predicted[
            (predicted["aos_utc"] >= pd.Timestamp(ref_utc)) &
            (predicted["aos_utc"] <= pd.Timestamp(cutoff))
        ].copy()

    # preview
    st.subheader("Preview")

    with st.expander("TLE Health"):
        st.dataframe(
            _style_col(tle_df, "status", fmt={"age_h": "{:.1f}"}),
            use_container_width=True, hide_index=True,
        )

    with st.expander(f"Upcoming passes (next 12 h) — {len(upcoming)} pass(es)"):
        if upcoming.empty:
            st.info("No passes in the next 12 h.")
        else:
            disp = upcoming.copy()
            for c in ["aos_utc", "los_utc", "max_el_utc"]:
                disp[c] = disp[c].dt.strftime("%Y-%m-%d %H:%M:%S")
            st.dataframe(disp, use_container_width=True, hide_index=True)

    with st.expander("DQ Summary"):
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Duplicates",    dq.get("duplicate_count", 0))
        m2.metric("OOO rows",      dq.get("ooo_count", 0))
        m3.metric("Gaps",          dq.get("gap_count", 0))
        m4.metric("Frozen ch.",    dq.get("frozen_count", 0))

    with st.expander("Active violations"):
        if viol_df is None or viol_df.empty:
            st.success("No active violations.")
        else:
            vd = viol_df.copy()
            for c in ["start_utc", "end_utc"]:
                vd[c] = vd[c].dt.strftime("%Y-%m-%d %H:%M:%S")
            st.dataframe(_style_col(vd, "severity"), use_container_width=True, hide_index=True)

    st.divider()

    # ── download button ───────────────────────────────────────────────────────
    md_content = generate_handover_md(
        tle_df=tle_df,
        upcoming=upcoming,
        dq=dq,
        viol_df=viol_df,
        ec_df=ec_df,
        operator_notes=operator_notes,
        now_utc=ref_utc,
    )
    fname = "handover_" + ref_utc.strftime("%Y%m%d_%H%M") + ".md"
    st.download_button(
        label="⬇️ Download handover Markdown",
        data=md_content.encode("utf-8"),
        file_name=fname,
        mime="text/markdown",
    )


# ── SECTION 5 — main ──────────────────────────────────────────────────────────

def main():
    st.title("🛰️ SATELLITE OPERATION DASHBOARD")
    st.caption("100 % read-only · all processing in-memory · no data written to disk")

    c_clk, c_off = st.columns([2, 2])
    with c_off:
        replay_offset_h = st.slider(
            "Mission Replay Offset (hours from 2026-09-14 00:00 UTC)",
            min_value=0, max_value=48, value=0, step=1,
        )
    mission_now = DEFAULT_REPLAY_UTC + timedelta(hours=replay_offset_h)
    with c_clk:
        st.info(f"🕒 **Mission Replay Clock:** `{mission_now.strftime('%Y-%m-%d %H:%M:%S UTC')}`")

    # ── load all data ─────────────────────────────────────────────────────────
    try:
        satellites, epochs = load_tles()
    except Exception as e:
        st.error(f"Failed to load TLEs: {e}")
        st.stop()

    try:
        stations_df = load_stations()
    except Exception as e:
        st.error(f"Failed to load ground stations: {e}")
        st.stop()

    try:
        raw_telemetry = load_telemetry()
    except Exception as e:
        st.error(f"Failed to load telemetry: {e}")
        st.stop()

    try:
        limits = load_limits()
    except Exception as e:
        st.error(f"Failed to load TM limits: {e}")
        st.stop()

    try:
        cmd_df = load_commands()
    except Exception as e:
        st.error(f"Failed to load command dictionary: {e}")
        st.stop()

    # ── pre-compute shared results for Handover tab ───────────────────────────
    # These are cheap (cached) so computing up-front is fine
    tle_df = flag_stale_tles(epochs, now_utc=mission_now)

    @st.cache_data(show_spinner=False)
    def _shared_clean(df, cache_ver: int = 2):
        return clean_telemetry(df)

    df_clean_shared, dq_shared = _shared_clean(raw_telemetry, cache_ver=2)

    @st.cache_data(show_spinner=False)
    def _shared_violations(df, lim):
        return limit_violations(df, lim)

    viol_shared = _shared_violations(df_clean_shared, limits)

    @st.cache_data(show_spinner=False)
    def _shared_eclipse(df):
        return eclipse_soc(df)

    ec_shared = _shared_eclipse(df_clean_shared)

    # Pre-compute default predicted passes (all sats, all stations, 48 h)
    # for Handover — Tab 1 may refine with its own controls
    @st.cache_data(show_spinner=False)
    def _shared_passes(sats_keys, _satellites, _stations_df, now_utc):
        return predict_passes(
            _satellites, _stations_df,
            list(_satellites.keys()),
            _stations_df["name"].str.strip().tolist(),
            PASS_HORIZON_H,
            now_utc=now_utc,
        )

    predicted_shared = _shared_passes(
        list(satellites.keys()), satellites, stations_df, mission_now
    )

    # ── tabs ──────────────────────────────────────────────────────────────────
    tab1, tab2, tab3, tab4 = st.tabs([
        "🛰️ Pass Planner",
        "📡 Telemetry & Anomalies",
        "📋 Commands & Contingency",
        "📝 Shift Handover",
    ])

    with tab1:
        render_pass_planner(satellites, epochs, stations_df, now_utc=mission_now)

    with tab2:
        render_telemetry(raw_telemetry, limits)

    with tab3:
        render_commands(cmd_df)

    with tab4:
        render_handover(
            tle_df=tle_df,
            predicted=predicted_shared,
            dq=dq_shared,
            viol_df=viol_shared,
            ec_df=ec_shared,
            now_utc=mission_now,
        )


if __name__ == "__main__":
    main()
