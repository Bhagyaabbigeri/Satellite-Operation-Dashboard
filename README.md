# 🛰️ SATELLITE OPERATION DASHBOARD

**Author:** Bhagyashree Reddy

A **100% read-only**, in-memory Python + Streamlit operations console for multi-satellite pass planning, ground-station bottleneck simulation, housekeeping telemetry quality auditing, limit-violation monitoring, read-only telecommand reference, and shift handover reporting.

Built in [app.py](app.py) around deterministic mission replay (`DEFAULT_REPLAY_UTC = 2026-09-14 00:00:00 UTC` with a `0–48 h` offset slider) and strict non-mutating I/O: all input datasets are loaded read-only, processed in memory via `@st.cache_data` / `@st.cache_resource`, and never modified on disk.

---

## Key Features & Engineering Highlights

- **Offline SGP4 Pass Prediction (`predict_passes`)**: Propagates 3-line TLEs from `tle.txt` across ground stations in `ground_stations.csv` using Skyfield (`EarthSatellite`, `wgs84.latlon`, `find_events`, and `load.timescale(builtin=True)` with no external network/IERS downloads), computing AOS/LOS/max-elevation UTC timestamps, azimuths, peak elevations, and durations.
- **TLE Staleness Auditing (`flag_stale_tles`)**: Evaluates each satellite's TLE epoch age relative to the active Mission Replay Clock, surfacing `OK` (`<= 24 h`), `WARNING` (`> 24 h`), and `CRITICAL` (`> 48 h`) status banners and tables.
- **Constellation Scaling Simulator & Bottleneck Analysis (`generate_virtual_satellites`, `detect_overlaps`, `analyze_station_conflicts`)**:
  - Dynamically generates up to `18` virtual satellites (`SIM-SAT-7` onward) in memory by cloning baseline TLEs, shifting RAAN (Line 2 cols `17–25`) and Mean Anomaly (Line 2 cols `43–51`), and recomputing valid NORAD modulo-10 checksums (`_tle_checksum`).
  - Tags every pass row per station as `⚠️ OVERLAP` (simultaneous pass), `🟡 Tight (<5m)` (next pass starts `< 300 s` after LOS), or `✅ Clear`.
  - Computes **Est. Dropped Passes** per station assuming 1 antenna per ground station via greedy earliest-LOS interval scheduling (`total_passes - max_servable`).
- **In-Memory Telemetry Data Quality Auditing (`clean_telemetry`)**:
  - **Duplicate detection**: Logs `raw_row_index`, `timestamp_utc`, `batt_soc_pct`, and `bus_voltage_v` before dropping duplicate timestamps.
  - **Out-of-order detection**: Captures rows with negative timestamp deltas prior to sorting (`raw_row_index`, `timestamp_utc`, `prev_timestamp_utc`, `time_jump_s`).
  - **Gap detection**: Flags intervals where `Δt > 20 s` (`GAP_THRESHOLD_S`) and computes `missing_samples` against the `10 s` nominal cadence (`TELEMETRY_CADENCE_S`).
  - **Frozen-sensor detection**: Monitors continuous analog channels (`batt_temp_c`, `obc_temp_c`, `pay_temp_c`, `bus_voltage_v`, `batt_voltage_v`) using `rolling(60).std() < 1e-6` (`FROZEN_WINDOW = 60`), recording `stuck_value`, `start_utc`, `end_utc`, and `duration_s` for each contiguous flatline.
- **3-Sample Persistence Limit Engine (`limit_violations`)**: Evaluates 16 numeric parameters in `tm_limits.yaml` for sustained `RED` and `YELLOW` threshold breaches (`persistence_samples: 3`), excluding `RED` samples from `YELLOW` masks to avoid double-counting.
- **Interactive Altair Time-Series Explorer**: Plots multi-parameter telemetry over a user-selectable UTC window slider with dashed `yellow_low`/`yellow_high` (`gold`) and `red_low`/`red_high` (`red`) limit rules rendered automatically when inspecting a single parameter.
- **Orbit-over-Orbit Eclipse Power Budget (`eclipse_soc`)**: Splits telemetry on `eclipse` transitions (`0 → 1` entry, `1 → 0` exit), computes per-eclipse discharge (`eclipse_draw_pct = exit_soc_pct - entry_soc_pct`) and mean `batt_current_a`, and classifies each orbit as `power-positive ✅` vs. `power-negative ⚠️` by comparing consecutive `entry_soc_pct` values (`orbit_delta_soc_pct < -0.25%` noise tolerance; first orbit labeled `baseline (1st orbit)`).
- **Read-Only Command Dictionary & Contingency SOP (`render_commands`)**: Searchable telecommand reference (`command_dictionary.csv`) with `0–3` hazard-level filtering, high-contrast color-coded hazard labels (`0 - Routine`, `1 - Low`, `2 - Hazardous`, `3 - Critical`), `🔐 YES` two-person concurrence badges, and a static Contingency Checklist (`Ground Checks`, `Abort Criteria`, `Escalation Triggers`).
- **Shift Handover Markdown Export (`generate_handover_md`, `render_handover`)**: Aggregates TLE health, upcoming 12-hour passes, DQ flags, active limit violations, last 5 eclipse intervals, and session-only operator notes into an in-memory `handover_YYYYMMDD_HHMM.md` download.

---

## Dashboard Tab Views

| Tab | Focus | Exported View |
| :--- | :--- | :--- |
| **Tab 1 — Pass Planner** | SGP4 pass prediction, TLE staleness, constellation scaling & ground-station bottlenecks | [View Tab 1 — Pass Planner](docs/tabs/tab1_pass_planner.pdf) |
| **Tab 2 — Telemetry & Anomalies** | DQ audit tables, 3-sample persistence violations, Altair charts & eclipse SoC recovery | [View Tab 2 — Telemetry & Anomalies](docs/tabs/tab2_telemetry_anomalies.pdf) |
| **Tab 3 — Commands & Contingency** | Searchable read-only telecommand dictionary & static contingency SOP | [View Tab 3 — Commands & Contingency](docs/tabs/tab3_commands_contingency.pdf) |
| **Tab 4 — Shift Handover** | Aggregated shift summary previews, session-only notes & Markdown download | [View Tab 4 — Shift Handover](docs/tabs/tab4_shift_handover.pdf) |

---

## Dashboard Walkthrough (All 4 Tabs)

At the top of the page, a **Mission Replay Offset** slider (`0–48 h`, default `0`) sets the active UTC replay clock starting from `2026-09-14 00:00:00 UTC`.

### Tab 1 — `🛰️ Pass Planner`
**View Tab:** [Open PDF](docs/tabs/tab1_pass_planner.pdf)

- **Verified Input Sources Banner**: `tle.txt` (SGP4 orbital elements & epoch timestamps) · `ground_stations.csv` (station coordinates & 5.0° elevation masks)
- **Controls**:
  - `Simulate Additional Satellites (Constellation Scaling)` slider (`0` to `18`, default `0`)
  - `Satellites` multiselect (all active satellites selected by default)
  - `Ground stations` multiselect (`Bengaluru`, `Svalbard`, `Punta Arenas`)
  - `Horizon (h)` slider (`6` to `48 h`, step `6`, default `48 h`)
- **Computed Metrics & Outputs**:
  - TLE staleness alert banners (`WARNING > 24 h`, `CRITICAL > 48 h`) + expandable `TLE age details` table (`age_h` formatted to 1 decimal place).
  - Top metrics: `Active satellites`, `Passes predicted`, `Hard overlaps`, `Pass horizon`.
  - **Ground Station Bottleneck Impact** panel: `Hard Overlaps`, `Tight Turnarounds (<5m)`, `Est. Dropped Passes (1 antenna/station)`, and per-station breakdown table (`Station`, `Total Passes`, `Hard Overlaps`, `Tight (<5m)`, `Est. Dropped`, `Servable (%)`).
  - **Predicted passes** table (`satellite`, `station`, `aos_utc`, `los_utc`, `max_el_deg`, `max_el_utc`, `aos_az_deg`, `los_az_deg`, `duration_s`, `overlap`) plus an expandable `Overlap details` conflict-pair log.

### Tab 2 — `📡 Telemetry & Anomalies`
**View Tab:** [Open PDF](docs/tabs/tab2_telemetry_anomalies.pdf)

- **Verified Input Sources Banner**: `telemetry_48h.csv` (48 h housekeeping telemetry at 10 s cadence) · `tm_limits.yaml` (Yellow/Red thresholds & 3-sample persistence rules)
- **Controls**:
  - `Select parameters to chart` multiselect (defaults to first 3 monitored parameters)
  - `Time window` UTC range slider
- **Computed Metrics & Outputs**:
  - **Data Quality** metrics (`Duplicate rows`, `Out-of-order rows`, `Telemetry gaps`, `Frozen channels`) with an auto-expanded `DQ detail log` containing separate tables for `Duplicate rows`, `Out-of-order rows`, `Telemetry gaps (>20 s)`, and `Frozen channels`.
  - **Limit Violations (3-sample persistence)** summary (`RED violations`, `YELLOW violations`) and color-coded table (`parameter`, `severity`, `start_utc`, `end_utc`, `duration_s`, `peak_value`).
  - **Parameter time-series** interactive Altair line chart (with dashed Yellow/Red threshold lines in single-parameter view).
  - **Eclipse Power Budget** table (`entry_utc`, `exit_utc`, `duration_s`, `entry_soc_pct`, `exit_soc_pct`, `eclipse_draw_pct`, `orbit_delta_soc_pct`, `mean_batt_current_a`, `power_budget`) plus power-negative orbit alert banner.

### Tab 3 — `📋 Commands & Contingency`
**View Tab:** [Open PDF](docs/tabs/tab3_commands_contingency.pdf)

- **Verified Input Sources Banner**: `command_dictionary.csv` (read-only telecommand catalog, hazard levels & 2-person flags) · Built-in Ops Contingency SOP
- **Controls**:
  - `🔍 Search commands` text input (filters across `name`, `subsystem`, `description`)
  - `Hazard level` multiselect (`[0, 1, 2, 3]`)
  - `2-person only` checkbox
- **Outputs**:
  - Match count and read-only command table displaying high-contrast color-coded `Hazard ⚠️` labels (`0 - Routine`, `1 - Low`, `2 - Hazardous`, `3 - Critical`) and `2-Person 🔐` (`🔐 YES`) flags.
  - **Static Contingency Checklist** (`Ground Checks`, `Abort Criteria`, `Escalation Triggers`).

### Tab 4 — `📝 Shift Handover`
**View Tab:** [Open PDF](docs/tabs/tab4_shift_handover.pdf)

- **Verified Input Sources Banner**: `tle.txt` · `ground_stations.csv` · `telemetry_48h.csv` · `tm_limits.yaml` (aggregated in-memory + session-only operator notes)
- **Controls**:
  - `Operator notes (session-only, not persisted)` text area
  - `⬇️ Download handover Markdown` button (`handover_YYYYMMDD_HHMM.md`)
- **Outputs**:
  - Expandable previews for `TLE Health`, `Upcoming passes (next 12 h)`, `DQ Summary`, and `Active violations`.
  - Downloadable Markdown report containing sections `1. TLE Health`, `2. Upcoming Passes (next 12 h)`, `3. Active DQ Flags`, `4. Active Anomalies (Limit Violations)`, `5. Eclipse Power Budget (last 5 intervals)`, and `6. Operator Notes`.

---

## Input Data & Repository Structure

```text
Spacecraft-Operations/
├── app.py                    # Single-file Streamlit dashboard (Sections 0–5)
├── requirements.txt          # Python package dependencies
├── README.md                 # Project documentation
├── .gitignore                # Git ignore rules (keeps docs/tabs/*.pdf tracked)
├── docs/
│   └── tabs/
│       ├── tab1_pass_planner.pdf
│       ├── tab2_telemetry_anomalies.pdf
│       ├── tab3_commands_contingency.pdf
│       └── tab4_shift_handover.pdf
├── tle.txt                   # 3-line TLE blocks for KESTREL-1 .. KESTREL-6
├── ground_stations.csv       # Ground station coordinates & elevation masks
├── telemetry_48h.csv         # 48 h housekeeping telemetry (17,134 rows, 22 cols)
├── tm_limits.yaml            # Analog Yellow/Red limits, persistence & discrete states
├── command_dictionary.csv    # Read-only telecommand catalog (31 commands)
└── passes_48h.csv            # Legacy reference pass schedule in workspace (unused by app.py)
```

| File | Schema / Keys | Observed Dataset Details | How `app.py` Uses It |
| :--- | :--- | :--- | :--- |
| `tle.txt` | 3-line NORAD TLE blocks (name, Line 1, Line 2) | 6 satellites (`KESTREL-1` through `KESTREL-6`), epochs `2026-09-12` to `2026-09-13` | Parsed by `load_tle_lines()` / `load_tles()` for Skyfield SGP4 propagation, TLE staleness flagging, and virtual constellation cloning. |
| `ground_stations.csv` | `name`, `lat_deg`, `lon_deg`, `alt_m`, `min_elevation_deg`, `bands`, `max_uplink_power_dbw` | 3 stations (`Bengaluru`, `Svalbard`, `Punta Arenas`; `5.0°` min elevation) | Loaded by `load_stations()` to build `wgs84.latlon` observers and elevation masks in `predict_passes()`. |
| `telemetry_48h.csv` | `timestamp_utc`, `mode`, `eclipse`, `batt_voltage_v`, `batt_current_a`, `batt_soc_pct`, `batt_temp_c`, `sa_current_a`, `bus_voltage_v`, `obc_temp_c`, `obc_boot_count`, `mem_used_pct`, `pay_temp_c`, `pay_state`, `heater_a`, `gyro_x_dps`, `gyro_y_dps`, `gyro_z_dps`, `att_err_deg`, `rw_speed_rpm`, `rx_lock`, `tx_state` | `17,134` rows, `22` columns, `2026-09-14T00:00:00Z` to `2026-09-15T23:59:50Z` (`10 s` nominal cadence) | Loaded by `load_telemetry()`, cleaned in memory by `clean_telemetry()`, checked against `tm_limits.yaml`, charted via Altair, and analyzed in `eclipse_soc()`. |
| `tm_limits.yaml` | `persistence_samples`, `parameters` (`units`, `description`, `yellow_low`, `yellow_high`, `red_low`, `red_high`), `states` | `persistence_samples: 3`, `16` monitored parameters, `5` discrete state channels | Loaded by `load_limits()` to drive `limit_violations()` and single-parameter Altair threshold overlays. |
| `command_dictionary.csv` | `name`, `subsystem`, `args`, `description`, `hazard_level`, `requires_two_person` | `31` commands (`hazard_level`: 13× `0`, 14× `1`, 4× `2`; `4` require two-person concurrence) | Loaded by `load_commands()` for searchable, filterable read-only reference in Tab 3. |

---

## Tech Stack & Dependencies

Verified from `app.py` imports and `requirements.txt`:

| Package | Version Pin (`requirements.txt`) | Role in `app.py` |
| :--- | :--- | :--- |
| `streamlit` | `>=1.35` | UI layout, tabs, `@st.cache_data` / `@st.cache_resource`, download button |
| `skyfield` | `>=1.48` | `EarthSatellite`, `wgs84.latlon`, offline `load.timescale(builtin=True)`, SGP4 pass event finding |
| `pandas` | `>=2.2` | CSV loading, timestamp cleaning, rolling windows, table styling |
| `numpy` | `>=1.26` | Numeric `NaN` handling in eclipse SoC calculations |
| `pyyaml` | `>=6.0` | Parsing `tm_limits.yaml` via `yaml.safe_load` |
| `altair` | `>=5.3` | Multi-series telemetry line charts and dashed threshold overlays |

Standard library modules used in `app.py`: `datetime` (`datetime`, `timezone`, `timedelta`), `pathlib.Path`, `io`, `textwrap`.

---

## Local Setup & Usage

1. **Create and activate a virtual environment** (from the repository root):

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

   *(On macOS/Linux: `python3 -m venv .venv && source .venv/bin/activate`)*

2. **Install dependencies**:

   ```powershell
   pip install -r requirements.txt
   ```

3. **Launch the dashboard**:

   ```powershell
   streamlit run app.py
   ```

   Or explicitly via Python module invocation:

   ```powershell
   python -m streamlit run app.py
   ```

   Streamlit serves the app locally at `http://localhost:8501`.

---

## Safety & Operational Guardrails

- **Strictly Read-Only File I/O**: `app.py` reads input files solely via `Path.read_text()`, `pd.read_csv()`, and `open(...)` with `yaml.safe_load()`. There are no file writes, database connections, `subprocess` calls, or `os.system` calls anywhere in the application.
- **In-Memory Processing & Caching**: Telemetry deduplication, sorting, limit-violation detection, pass propagation, and virtual TLE generation execute strictly in memory under `@st.cache_data` and `@st.cache_resource`.
- **Zero Command Uplink Capability**: Tab 3 (`Command & Contingency Reference`) is purely informational; no uplink socket, serial/TC interface, or command execution path exists.
- **Session-Only Operator Notes & Explicit Export**: Handover notes entered in `st.text_area` live only in browser session state and are never persisted to disk; Markdown export (`st.download_button`) streams UTF-8 bytes directly to the user's browser download.
- **Offline Ephemeris Determinism**: `load.timescale(builtin=True)` prevents outbound IERS network fetches during SGP4 propagation.
