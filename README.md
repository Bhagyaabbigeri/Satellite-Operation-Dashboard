# 🛰️ Satellite Operation Dashboard

<div align="center">

**A read-only spacecraft operations console for pass planning, telemetry analysis, and shift handover.**

[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.35+-FF4B4B?logo=streamlit&logoColor=white)](https://streamlit.io/)
[![Skyfield](https://img.shields.io/badge/Skyfield-1.48+-4B0082)](https://rhodesmill.org/skyfield/)
[![Offline](https://img.shields.io/badge/100%25-Offline-2ea44f)](#-safety-and-operational-design)

**Author: [Bhagyashree Reddy](https://github.com/Bhagyaabbigeri)**

[Features](#-features) • [Dashboard](#-dashboard-tour) • [Quick Start](#-quick-start) • [How It Works](#-how-it-works) • [Data](#-data-and-repository-layout) • [Safety](#-safety-and-operational-design)

</div>

---

## 🚀 Overview

The **Satellite Operation Dashboard** is a 100% read-only, in-memory Streamlit application for a 48-hour spacecraft operations scenario. It combines deterministic orbit replay, SGP4 pass prediction, telemetry quality auditing, limit monitoring, command reference, and handover reporting in one operational workspace.

The active mission replay clock begins at **2026-09-14 00:00 UTC** and can be moved forward by **0–48 hours**.

> No uplink, command execution, file mutation, or external IERS/telemetry access is implemented.

---

## ✨ Features

| Area | What you can do |
|---|---|
| **Pass planning** | Predict SGP4 passes across three ground stations over a configurable horizon |
| **Constellation simulation** | Generate up to 18 virtual satellites and identify station conflicts |
| **TLE health** | Flag orbital elements as OK, WARNING, or CRITICAL based on their age |
| **Telemetry quality** | Detect duplicate timestamps, out-of-order samples, gaps, and frozen sensors |
| **Anomaly monitoring** | Apply 3-sample persistence logic to Yellow and Red telemetry limits |
| **Power analysis** | Calculate eclipse energy draw and orbit-to-orbit battery power trends |
| **Command reference** | Search and filter a read-only command dictionary with hazard classifications |
| **Shift handover** | Preview an operations summary and export it as a Markdown report |

---

## 🖥️ Dashboard Tour

### 1. Pass Planner

Plan contacts, inspect TLE health, and simulate constellation density.

- Skyfield/SGP4 pass prediction
- 6–48 hour prediction horizon
- Satellite and ground-station filters
- Overlap, tight-turnaround, and dropped-pass estimates
- Bottleneck metrics for each antenna

[![Open Pass Planner PDF](https://img.shields.io/badge/View-Tab_1_PDF-2ea44f?logo=adobeacrobatreader&logoColor=white)](docs/tabs/tab1_pass_planner.pdf)

### 2. Telemetry & Anomalies

Audit housekeeping data and investigate parameter trends.

- Duplicate, gap, ordering, and frozen-channel reports
- 3-sample Yellow/Red limit persistence
- Interactive UTC time-window controls
- Automatic threshold overlays
- Eclipse SoC and battery power budget

[![Open Telemetry PDF](https://img.shields.io/badge/View-Tab_2_PDF-2ea44f?logo=adobeacrobatreader&logoColor=white)](docs/tabs/tab2_telemetry_anomalies.pdf)

### 3. Commands & Contingency

Use a searchable, strictly informational telecommand reference.

- 31 command entries
- Hazard levels 0–3
- Two-person concurrence flags
- Contingency ground checks and escalation triggers

[![Open Commands PDF](https://img.shields.io/badge/View-Tab_3_PDF-2ea44f?logo=adobeacrobatreader&logoColor=white)](docs/tabs/tab3_commands_contingency.pdf)

### 4. Shift Handover

Compile the operational picture for the next shift.

- TLE health summary
- Next 12 hours of predicted passes
- Data-quality flags
- Active limit violations
- Eclipse power summary
- Session-only operator notes
- Markdown download

[![Open Handover PDF](https://img.shields.io/badge/View-Tab_4_PDF-2ea44f?logo=adobeacrobatreader&logoColor=white)](docs/tabs/tab4_shift_handover.pdf)

---

## ⚡ Quick Start

### 1. Clone the repository

```powershell
git clone https://github.com/Bhagyaabbigeri/Satellite-Operation-Dashboard.git
cd Satellite-Operation-Dashboard
```

### 2. Create a virtual environment

**Windows**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install and run

```powershell
pip install -r requirements.txt
streamlit run app.py
```

Open the local URL printed by Streamlit, normally:

```text
http://localhost:8501
```

---

## 🧠 How It Works

```text
TLE / Ground Stations / Telemetry / Limits / Command Dictionary
                              │
                              ▼
                 Read-only data loaders
                              │
           ┌──────────────────┼──────────────────┐
           ▼                  ▼                  ▼
     Skyfield SGP4       Data-quality        Limit and
     pass propagation    auditing            eclipse logic
           │                  │                  │
           └──────────────────┼──────────────────┘
                              ▼
                    Streamlit operations UI
                              │
                              ▼
                    Browser or Markdown export
```

### Monitoring Real-Time Operations Using Input Files

#### Deterministic Mission Replay Concept

The Mission Replay Clock starts at **2026-09-14 00:00 UTC** and advances deterministically across the 48-hour mission window using the **0–48 h** replay-offset slider. It provides an offline operational replay of real-time flight-controller monitoring workflows, allowing an operator to practice pass monitoring, anomaly triage, and shift handovers without a live ground-antenna downlink.

#### Input-File-to-Live-Feed Mapping

| Input File | Live Ground-Segment Equivalent | How Operations Are Monitored |
|---|---|---|
| `tle.txt` | Live ephemeris / NORAD TLE feed | Tracks TLE epoch staleness (`> 24 h` warning, `> 48 h` critical), propagates SGP4 orbits, and clones elements to stress-test constellation scaling. |
| `ground_stations.csv` | Ground-antenna network configuration | Computes AOS/LOS and maximum-elevation windows with station elevation masks, while flagging hard overlaps, `< 5 min` turnarounds, and estimated dropped passes. |
| `telemetry_48h.csv` | Live 10 s spacecraft housekeeping downlink | Replays 48 hours of spacecraft health data in memory to detect duplicate packets, out-of-order timestamps, `> 20 s` gaps, frozen analog channels, and eclipse battery recovery. |
| `tm_limits.yaml` | Flight rules & limit-monitoring database | Applies Yellow/Red thresholds with 3-sample persistence to distinguish sustained subsystem anomalies from single-sample noise and overlays limit lines on charts. |
| `command_dictionary.csv` + built-in SOP | Mission command catalog & contingency runbook | Provides read-only pre-pass command-parameter verification, hazard tiers (`0–3`), two-person concurrence flags, and abort/escalation checks. |

#### Shift Monitoring Workflow

1. Verify orbital freshness (`tle.txt`) and upcoming station contacts and bottlenecks (`ground_stations.csv`).
2. Audit housekeeping quality (`telemetry_48h.csv`), triage sustained Yellow/Red alarms (`tm_limits.yaml`), and check eclipse power balance.
3. Cross-check relevant telecommand constraints, hazard tiers, and abort/escalation criteria (`command_dictionary.csv` + Contingency SOP).
4. Aggregate replay status and session-only notes into a Shift Handover Markdown report for the incoming crew.

### Analysis rules

| Feature | Implementation |
|---|---|
| Pass prediction | Skyfield `EarthSatellite`, `wgs84.latlon`, and `find_events` |
| TLE thresholds | WARNING above 24 h; CRITICAL above 48 h |
| Telemetry cadence | 10-second nominal sample interval |
| Gap threshold | `Δt > 20 s` |
| Limit persistence | 3 consecutive samples |
| Tight turnaround | Less than 300 seconds between LOS and next AOS |
| Power tolerance | Orbit entry SoC change below `-0.25%` is considered negative |

---

## 📦 Data and Repository Layout

```text
Satellite-Operation-Dashboard/
├── app.py                    # Streamlit application
├── requirements.txt          # Python dependencies
├── tle.txt                   # KESTREL 3-line TLE data
├── ground_stations.csv       # Station coordinates and masks
├── telemetry_48h.csv         # 48-hour housekeeping telemetry
├── tm_limits.yaml            # Yellow/Red limits and persistence
├── command_dictionary.csv    # Read-only telecommand catalog
├── passes_48h.csv            # Legacy reference pass schedule
├── docs/tabs/                # Exported dashboard walkthrough PDFs
└── README.md                 # Project documentation
```

| Input | Main use |
|---|---|
| `tle.txt` | SGP4 propagation and TLE-age monitoring |
| `ground_stations.csv` | Observer coordinates and elevation masks |
| `telemetry_48h.csv` | Telemetry cleaning, charts, limits, and eclipse analysis |
| `tm_limits.yaml` | Numeric Yellow/Red thresholds and persistence settings |
| `command_dictionary.csv` | Searchable command reference |
| `passes_48h.csv` | Legacy reference only; not used by `app.py` |

---

## 🛠️ Technology

| Package | Role |
|---|---|
| [Streamlit](https://streamlit.io/) | Interactive dashboard and exports |
| [Skyfield](https://rhodesmill.org/skyfield/) | Offline SGP4 orbit propagation |
| [Pandas](https://pandas.pydata.org/) | Data cleaning and tabular analysis |
| [NumPy](https://numpy.org/) | Numerical calculations |
| [PyYAML](https://pyyaml.org/) | Telemetry limit configuration |
| [Altair](https://altair-viz.github.io/) | Interactive telemetry charts |

---

## 🔒 Safety and Operational Design

- **Read-only data access:** application inputs are loaded without mutation
- **No telemetry uplink:** the command dictionary has no execution capability
- **No external orbit downloads:** Skyfield uses bundled ephemeris data
- **In-memory processing:** replay, cleaning, and analysis run inside the app process
- **Session-only notes:** operator notes are not persisted to disk
- **Explicit export:** Markdown handover content is generated only when downloaded
- **No database or system commands:** the app does not modify infrastructure or spacecraft state

---

<div align="center">

**Built for deterministic offline operations analysis and shift visibility.**

</div>
