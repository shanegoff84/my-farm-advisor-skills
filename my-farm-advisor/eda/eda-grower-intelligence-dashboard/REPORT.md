# Assignment 4 — Grower-Level Row Crop Intelligence Dashboard

## Report

This report accompanies the `eda-grower-intelligence-dashboard` subskill. It
summarises the objective, data sources, methods, results, stability evidence,
limitations and reproducibility, and closes with a requirement checklist.

- **Deliverable:** a self-contained Plotly HTML dashboard per grower, built from
  every field in every farm, with a scouting-priority ranking.
- **Featured example:** Iowa (`ia-demo-grower`), 10 fields, 1,212.6 acres.
- **Also built:** Illinois (`il-demo-grower`) and Nebraska (`ne-demo-grower`),
  each 10 fields, plus a cross-grower `index.html`.
- **Committed example:** [`examples/assignment-4/output/`](examples/assignment-4/output/).

Open the committed page directly in a browser:

```text
examples/assignment-4/output/ia-demo-grower-dashboard.html
```

The data is inlined; only the Plotly.js library is loaded from a CDN, so the
first open needs network access.

## Objective

Give a grower or agronomist one page that answers: **which fields should I walk
first, and why?** The dashboard is a triage aid. It ranks concern from soil
condition, canopy vigor and within-field variability, and puts those numbers in
farm-level weather context. It does not diagnose a cause, forecast yield or
prescribe a treatment.

The build covers all three demo growers so the skill is demonstrably not tied to
one farm, while Iowa is written up as the portfolio example.

## Data sources

All inputs come from the existing runtime tree under
`${DATA_PIPELINE_DATA_ROOT}/data-pipeline/growers/<grower>/`; no farm data was
synthesized.

| Input | Source | Use |
|---|---|---|
| Field boundaries | `boundary/field_boundaries.geojson` | acreage, map geometry |
| SSURGO soil | `derived/tables/*_fields_soil.csv` | OM, pH, CEC, texture, drainage |
| SSURGO horizons | per-field horizon tables | recomputed topsoil and profile AWC |
| Crop rotation / CDL | `derived/tables/*_crop_rotation.csv`, `*_cdl.csv` | current crop, corn/soy history |
| NDVI summaries | `fields/<field_id>/derived/summaries/` | field mean NDVI and pixel variability |
| NASA POWER weather | `derived/weather/nasa_power_daily.csv` | rainfall, GDD, hot days |

Growers, farms, tables and weather files are discovered by pattern; no slug is
hardcoded. Every table joins on the inventory `field_id`, and the result is one
row per field.

## Methods

Full thresholds and code references are in [GUIDE.md](GUIDE.md).

- **Soil Health Score (0–100):** 40 % organic matter, 20 % plant-available water
  (0–100 cm), 15 % pH suitability, 15 % CEC, 10 % drainage.
- **Soil re-aggregation:** topsoil properties are thickness-weighted over 0–30 cm
  and weighted by component percentage; AWC is the thickness-weighted
  volumetric mean over 0–100 cm, converted to inches. The shipped
  `total_aws_inches` is **not** used because it sums raw AWC values rather than a
  physical depth of water.
- **Canopy Vigor Index (0–100):** field mean NDVI is z-scored against other
  fields in the same grower growing the same crop, mapped to `50 + 15·z` and
  clipped to 0–100. Corn is never compared directly to soybean.
- **NDVI CV %:** coefficient of variation of valid NDVI pixels inside the field
  boundary in the latest annual composite.
- **Scouting Priority (0–100):** `0.5 × soil vulnerability + 0.5 × vigor gap`,
  where each gap is `100 − score`, then rescaled to the grower's observed range so
  100 means "walk this field first" and 0 means "lowest concern here". The
  rescaling is monotonic; it changes labels, not ordering. `priority_raw` is kept
  in the CSV so the untransformed score is auditable.
- **Weather:** farm-level NASA POWER. Duplicate grids are collapsed by a series
  hash before averaging, so neighbouring fields are not given different weather.

The dashboard includes, in order: a KPI band, a field-performance dot plot and
soil-vs-vigor scatter, a within-field NDVI variability chart, a geospatial
choropleth with ranked markers, a weather/climate panel (monthly rainfall
heatmap, seasonal rainfall/GDD/hot-day bars, cumulative GDD curves), a soil-health
contribution chart, and a sortable field-intelligence table with methods.

## Results

### Iowa (featured)

| Metric | Value |
|---|---|
| Fields / acres | 10 / 1,212.6 |
| Crop mix | 6 corn (663 ac), 4 soybean (550 ac) |
| Average soil health | 86.0 / 100 |
| Average canopy vigor | 49.5 / 100 |
| 2025 growing-season rain | 697.8 mm |
| 2025 GDD | 1,633.8 |
| 2025 days ≥ 32 °C | 6 |
| Unique NASA POWER grids | 2 |

Top scouting priorities:

| Rank | Field | Priority | Soil | Vigor |
|---|---|---|---|---|
| 1 | `osm-1360316095` | 100.0 | 87 | 29 |
| 2 | `osm-1360337998` | 67.1 | 86 | 40 |
| 3 | `osm-1360316039` | 57.5 | 83 | 47 |

The top field combines good soil with the weakest canopy in the grower, the
classic "something other than fertility is limiting this field" pattern that the
scatter is designed to surface.

### Illinois

| Metric | Value |
|---|---|
| Fields / acres | 10 / 6,444.3 |
| Crop mix | 8 corn (5,248 ac), 2 soybean (1,196 ac) |
| Average soil health | 71.3 / 100 |
| Average canopy vigor | 50.0 / 100 |
| Top three | `il-csb9` (100.0), `il-csb2` (93.1), `il-csb3` (89.0) |

### Nebraska

| Metric | Value |
|---|---|
| Fields / acres | 10 / 5,019.8 |
| Crop mix | 6 corn (2,972 ac), 4 soybean (2,048 ac) |
| Average soil health | 67.6 / 100 |
| Average canopy vigor | 50.1 / 100 |
| Top three | `ne-csb7` (100.0), `ne-csb2` (77.7), `ne-csb8` (62.8) |

## Stability and sensitivity evidence

`scripts/sensitivity_analysis.py` asks how much the ranking depends on the chosen
weights and on a single field's NDVI value. It is a check, **not a second
scorer**; the shipped dashboard still uses the documented 50/50 blend.

| Check | Iowa | Illinois | Nebraska |
|---|---|---|---|
| Soil-component weight variants (equal, organic-heavy, water-heavy, pH/CEC-heavy) — min Spearman ρ | 0.95 | 0.96 | 0.96 |
| Balanced priority weights (70/30, 30/70) — min ρ | 0.82 | 0.94 | 0.98 |
| Single-signal extremes (soil only / vigor only) — ρ | 0.00 / 0.93 | 0.32 / 0.84 | −0.18 / 0.99 |
| Monte Carlo input noise (±2 soil, ±3 vigor; 500 draws) — exact top-3 retention | 61 % | 68 % | 76 % |
| Leave-one-field-out NDVI re-standardisation — max rank shift | 2 | 2 | 2 |

Reading:

- Soil-component weighting barely moves the ranking; the top three are unchanged
  under every soil scenario for Iowa.
- Balanced priority reweighting stays correlated, but the top-three set can
  change by one field, so the ordering should not be over-interpreted.
- The single-signal extremes matter: soil-only and vigor-only disagree with the
  blend, which is exactly why both signals are kept rather than picking one.
- Under input noise the first field is in the top three in every Iowa draw and
  the exact top-three set is retained in 61 %; membership is stable even when the
  ordering is not. The jackknife moves no field more than two ranks.

The two-panel PNG is committed at
`examples/assignment-4/output/ia-demo-grower-sensitivity.png`; the full JSON is
alongside it, and the script writes per-grower copies to
`${DATA_PIPELINE_DATA_ROOT}/data-pipeline/eda/assignment-4/sensitivity/`.

## Limitations

- **Weather is a grid cell, not a gauge.** Fields sharing a NASA POWER cell get
  the same weather; the dashboard reports the unique-grid count rather than
  implying per-field weather.
- **NDVI CV is spatial, not temporal.** A uniform canopy in one composite says
  nothing about year-to-year stability.
- **Crop-adjusted vigor is relative.** It ranks fields against the same grower's
  same-crop fields, so the average sits near 50 by construction and is not an
  absolute yield signal.
- **Soil scores are benchmark-based.** Organic-matter, AWC and CEC bands are
  generic Midwest ranges; local targets may differ.
- **Priority is triage, not diagnosis.** A high score says where to look, not
  what is wrong or what to apply.
- **Demo data.** The three growers are demonstration datasets, not commercial
  operations.

## Reproducibility

```bash
export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
cd my-farm-advisor/eda/eda-grower-intelligence-dashboard

# one grower
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py --grower ia-demo-grower

# every discovered grower, plus the cross-grower index
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py

# stability evidence for one grower
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/sensitivity_analysis.py --grower ia-demo-grower

# tests
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  -m pip install -r tests/requirements.txt
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" -m pytest tests -q
```

Runtime output defaults to
`${DATA_PIPELINE_DATA_ROOT}/data-pipeline/eda/assignment-4/`. Per grower it
writes the HTML, a field-intelligence CSV, monthly and seasonal weather CSVs and
a manifest; the cross-grower run also writes `index.html`. Only the HTML,
screenshot, field CSV, manifest and Iowa sensitivity artifacts are committed
under `examples/assignment-4/output/`; raw rasters and weather sidecars stay in
the runtime tree.

Dependencies: the pipeline virtualenv (`pandas`, `numpy`, `geopandas`, `shapely`,
`pyproj`, `rasterio`, `plotly`, `matplotlib`, `scipy`); `pytest` is test-only and
listed in `tests/requirements.txt`. `plotly>=6.0` is in
`../../data-pipeline/requirements.txt`.

## AI usage

The build is documented in [AI_USAGE.md](AI_USAGE.md). In short: an AI coding
agent generated the module, runner, sensitivity script, tests and docs; the human
set the objective, scope and constraints, chose the scoring design, and required
a stop for approval before any push or PR. No farm data was synthesized, and the
dashboard makes no agronomic recommendation beyond scouting triage.

## Requirement checklist

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 1 | Cover all three demo growers | Done | Iowa, Illinois, Nebraska dashboards + `index.html` |
| 2 | Iowa as featured portfolio example | Done | Committed `examples/assignment-4/output/` |
| 3 | Plotly single-file HTML | Done | Self-contained HTML with inlined data; CDN Plotly.js only |
| 4 | Grower-level across all fields | Done | 10 fields per grower; one row per field |
| 5 | KPI band | Done | Fields, acres, avg soil, avg vigor, season rain, scout-first count |
| 6 | ≥ 2 exploratory charts | Done | Dot plot, soil-vs-vigor scatter, NDVI CV chart, soil contribution chart |
| 7 | Geospatial map | Done | Plotly choropleth from pipeline GeoJSON with ranked markers |
| 8 | Weather/climate chart | Done | Monthly heatmap, seasonal bars, cumulative GDD |
| 9 | Soil/sustainability metric | Done | Soil Health Score + stacked contribution chart |
| 10 | Recompute soil from SSURGO horizons | Done | `recompute_soil_metrics`; `total_aws_inches` not used; tests cover it |
| 11 | README run instructions | Done | [README.md](README.md) Rerun and Tests sections |
| 12 | Runtime output location documented | Done | README, GUIDE and this report |
| 13 | Dependencies documented | Done | README, AGENTS, `tests/requirements.txt`, pipeline requirements |
| 14 | Supplementary dashboard markdown | Done | [SUPPLEMENTARY_DASHBOARD_INFO.md](SUPPLEMENTARY_DASHBOARD_INFO.md) |
| 15 | AI usage documented | Done | [AI_USAGE.md](AI_USAGE.md) |
| 16 | No raw datasets committed | Done | Only example HTML/PNG/CSV/manifest/sensitivity artifacts in git |
| 17 | Build and test locally before push/PR | Done | Build, pytest (26 passed), `./scripts/validate.sh` |
| 18 | Stop before push/PR | Done | Nothing pushed; awaiting approval |
| 19 | Sensitivity/stability evidence (enhancement) | Done | `scripts/sensitivity_analysis.py` + committed Iowa PNG/JSON |
| 20 | pytest coverage (enhancement) | Done | `tests/` — 26 passed |
| 21 | Report + rubric checklist (enhancement) | Done | This file |

## Files

| Path | Purpose |
|---|---|
| `SKILL.md` | routing entrypoint |
| `README.md` | overview, results, rerun and tests |
| `GUIDE.md` | formulas, thresholds, figure inventory |
| `SUPPLEMENTARY_DASHBOARD_INFO.md` | panel-by-panel reading guide |
| `AI_USAGE.md` | how AI was used |
| `REPORT.md` | this report and checklist |
| `AGENTS.md` | local edit and validation rules |
| `src/grower_dashboard.py` | loaders, metrics, figures, HTML |
| `scripts/run_grower_dashboard.py` | CLI runner |
| `scripts/sensitivity_analysis.py` | weight, noise and jackknife checks |
| `tests/` | pytest suite |
| `examples/assignment-4/output/` | committed Iowa example |
