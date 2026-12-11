---
name: eda-grower-intelligence-dashboard
description: Build a grower-level Row Crop Intelligence dashboard that ranks every field by scouting priority from SSURGO soil condition, crop-adjusted canopy vigor, within-field NDVI variability and farm-grid weather, and renders it as a single-file Plotly HTML page.
version: 1.0.0
tags: [eda, dashboard, grower, field-triage, soil, ndvi, weather, plotly, geospatial]
---

# Workflow: eda-grower-intelligence-dashboard

## What it does

For one grower (all farms, all fields) it:

1. discovers every farm under `growers/<grower>/farms/`;
2. loads field boundaries and recomputes acreage in EPSG:5070;
3. re-aggregates the SSURGO horizon table into a 0–30 cm topsoil layer and a
   0–100 cm plant-available water capacity;
4. loads multi-year CDL crop history and the crop-rotation table;
5. loads crop-adjusted NDVI summaries and computes within-field NDVI
   variability from the latest annual composite;
6. collapses duplicate NASA POWER field grids into one farm-level weather
   series;
7. scores soil health, canopy vigor and scouting priority;
8. renders one self-contained Plotly HTML dashboard plus a field CSV, two
   weather CSVs and a manifest.

It does **not** forecast yield, prescribe a treatment, or replace a scouting
walk. It is a triage aid.

## Discovery contract

| Input | Discovery |
|---|---|
| Growers | subdirectories of `growers/` |
| Farms | subdirectories of `growers/<grower>/farms/` |
| Boundaries | `<farm>/boundary/field_boundaries.geojson` |
| Soil | `<farm>/derived/tables/*fields_soil.csv` |
| Rotation | `<farm>/derived/tables/*crop_rotation.csv` |
| CDL | latest `<farm>/derived/tables/*_cdl.csv` |
| Weather | `<farm>/derived/weather/nasa_power_daily.csv` (fallback: a single `*weather*.csv` under the farm) |
| NDVI summaries | `<farm>/fields/*/derived/summaries/ndvi_card_summary.json` |
| NDVI composite | `<farm>/fields/<field>/derived/features/ndvi_year_<year>_composite.tif` |

Nothing about a specific grower, farm or field is hardcoded. A grower is one
row group; a farm is a label; a field is one row.

## Metrics

### Soil Health Score (0–100)

```
soil_health = 0.40 · organic_matter_score
            + 0.20 · available_water_score
            + 0.15 · ph_score
            + 0.15 · cec_score
            + 0.10 · drainage_score
```

Component scores use simple agronomic bands:

| Component | Source | Scoring |
|---|---|---|
| Organic matter | 0–30 cm thickness-weighted `om_pct` | linear 0 % → 0, 5 % → 100 |
| Available water | 0–100 cm profile AWC (inches) | linear 3 in → 0, 9 in → 100 |
| pH | 0–30 cm thickness-weighted pH | 100 inside 6.0–7.0, −25 per unit outside |
| CEC | 0–30 cm thickness-weighted CEC | linear 5 → 0, 30 → 100 |
| Drainage | dominant drainage class | well 100 … very poorly 25 |

The shipped `total_aws_inches` is **not** used: it sums raw AWC values rather
than integrating horizon thickness. The dashboard recomputes topsoil properties
and profile AWC from the horizon table.

### Canopy Vigor Index (0–100)

```
z = (field_mean_ndvi − mean_same_crop) / sd_same_crop
canopy_vigor = clip(50 + 15 · z, 0, 100)
```

Fields are only compared with other fields in the same grower growing the same
crop. Corn is never compared directly to soybean.

### Within-field NDVI variability

```
ndvi_cv_pct = 100 · sd(valid NDVI pixels) / mean(valid NDVI pixels)
```

Computed from the latest `ndvi_year_*_composite.tif` after masking to the field
boundary and dropping nodata and out-of-range values. It is a spatial statistic,
not a temporal one.

### Scouting Priority (0–100)

```
soil_vulnerability = 100 − soil_health
vigor_gap          = 100 − canopy_vigor
priority_raw       = 0.50 · soil_vulnerability + 0.50 · vigor_gap
scouting_priority  = (priority_raw − min) / (max − min) · 100
```

The raw 50/50 concern score is rescaled to the grower's observed range so
**100 = walk this field first** and **0 = lowest concern here**. The rescaling
does not change the ordering or the weights. `priority_raw` is retained in the
field CSV for auditability.

### Follow-up flags

| Flag | Trigger |
|---|---|
| Low canopy vigor | `canopy_vigor < 40` |
| Below-average soil | `soil_health < grower 25th percentile` |
| Uneven canopy | `ndvi_cv_pct ≥ grower 75th percentile` |
| Drainage | drainage class contains "poor" |
| Routine monitoring | no flags |

Flags are descriptive prompts, not recommendations.

### Weather (farm level)

```
gdd       = max(0, (Tmax + Tmin) / 2 − 10)        # base 10 °C
season    = April–September
rain      = sum(PRECTOTCORR)
hot32/35  = count(Tmax ≥ 32 / 35 °C)
```

NASA POWER is requested per field centroid, but neighbouring fields often
resolve to the same grid cell. The loader hashes the rounded daily series per
field and keeps one row per grid per date before averaging, so a crowded corner
of the farm cannot dominate the farm mean. The unique-grid count is reported in
the manifest and the dashboard note.

## Figures

| # | Figure | Purpose |
|---|---|---|
| 01 | Field profile (dot plot) | soil health, canopy vigor and priority on one 0–100 axis |
| 01 | Soil vs vigor scatter | whether strong soils carry strong canopies; bubble size = acres |
| 02 | Within-field NDVI CV bars | which fields are spatially uneven |
| 03 | Field map with metric toggle | soil, vigor, priority or CV as a choropleth |
| 04 | Monthly rainfall heatmap | April–September rainfall by year |
| 04 | Seasonal rainfall / GDD / hot days | climate context for the latest season |
| 04 | Cumulative GDD curves | how each season accumulated heat |
| 05 | Soil component stack | what drives each field's soil health score |

The map is a Plotly choropleth over the pipeline's own GeoJSON. It needs no tile
server or API key and uses an explicit mercator viewport around the field
bounds so the numbered top-three markers stay inside the frame.

## Quick start

```bash
export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
cd my-farm-advisor/eda/eda-grower-intelligence-dashboard

# featured grower
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py --grower ia-demo-grower

# every discovered grower + cross-grower index
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py

# scratch build without the NDVI raster pass
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py --grower ia-demo-grower \
  --out /tmp/opencode/grower-dashboard --no-variability
```

## Sensitivity and stability

`scripts/sensitivity_analysis.py` produces a JSON summary and a two-panel PNG
that test whether the ranking survives reasonable changes:

- **Soil-component weights:** baseline, equal, organic-heavy, water-heavy and
  pH/CEC-heavy.
- **Soil-vs-vigor priority weights:** baseline (50/50), soil-heavy (70/30),
  vigor-heavy (30/70), soil-only and vigor-only.
- **Monte Carlo input noise:** 500 draws with ±2 points of soil noise and ±3
  points of vigor noise; reports exact top-three retention and per-field
  membership frequency.
- **Leave-one-field-out NDVI re-standardisation:** re-derives the crop-adjusted
  vigor with each field removed and measures rank movement.

For each scenario it reports Spearman ρ against the baseline ranking, the
top-three overlap and the maximum rank shift. The script writes:

```text
${DATA_PIPELINE_DATA_ROOT}/data-pipeline/eda/assignment-4/sensitivity/
├── <grower>-sensitivity.json
└── <grower>-sensitivity.png
```

The shipped dashboard is unchanged; this is evidence, not a second scorer.

## Outputs 

```text
${DATA_PIPELINE_DATA_ROOT}/data-pipeline/eda/assignment-4/
├── index.html
├── ia-demo-grower-dashboard.html
├── ia-demo-grower-field-intelligence.csv
├── ia-demo-grower-monthly-weather.csv
├── ia-demo-grower-seasonal-weather.csv
├── ia-demo-grower-manifest.json
├── il-demo-grower-dashboard.html
├── ...
└── ne-demo-grower-manifest.json
```

The HTML references `plotly.js` from `cdn.plot.ly` at the version reported by
the installed Plotly Python package (`plotly.offline.get_plotlyjs_version()`),
so the file is small but needs network access on first open. All data is inlined;
no other asset is fetched.

## Caveats

- Priority is **grower-relative**, not an absolute agronomic risk score. A 100 on
  a strong grower may be a lower absolute concern than a 60 on a weak grower.
- Inherent soil health and drainage can disagree. A very poorly drained organic
  soil can score high on organic matter and AWC while still flagging drainage;
  the follow-up flag captures that.
- NDVI variability is a single latest-composite snapshot, not a multi-year
  stability measure.
- CDL supplies the annual crop class only; it has no planting date, hybrid or
  management.
- NASA POWER is gridded weather, not an on-farm gauge.
- The rotation table may be absent for some farms; the dashboard falls back to
  NDVI year counts for the corn/soy year columns.
