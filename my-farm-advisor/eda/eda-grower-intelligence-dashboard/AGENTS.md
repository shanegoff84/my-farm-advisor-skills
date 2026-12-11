# Local Instructions

## Purpose

This folder owns the **grower-level Row Crop Intelligence dashboard**: one
Plotly HTML page per grower built from every field in every farm, with a
scouting-priority ranking that combines soil condition, crop-adjusted canopy
vigor and within-field variability, plus farm-grid weather context.

## Safe edit scope

Edits stay in this folder and its children unless the user explicitly asks for a
broader change. Do not modify `../INDEX.md` beyond the single routing bullet, do
not touch sibling `eda-*` guides, and do not change the root `SKILL.md` from a
subskill task. Keep the generic loaders grower-agnostic.

## Invariants

- **Never hardcode a grower, farm or field slug.** Discover growers from
  `growers/`, farms from each grower's `farms/`, and join every table on the
  inventory `field_id`.
- **One row per field.** Weather is farm-level and must not fan out into
  per-field comparisons; collapse duplicate NASA POWER series before averaging.
- **Soil is recomputed from horizons.** The shipped `total_aws_inches` sums raw
  AWC values; do not use it. Use the 0–30 cm thickness-weighted topsoil
  properties and the 0–100 cm profile AWC from the horizon table.
- **Vigor is crop-relative.** z-score field mean NDVI against other fields in the
  same grower growing the same crop. Never compare corn directly to soybean.
- **Priority ordering is stable.** `scouting_priority` is
  `rescale_to_grower(0.5 × soil gap + 0.5 × vigor gap)`. The rescale changes the
  0–100 labels only; keep `priority_raw` in the CSV so the untransformed score is
  auditable. Do not change the 50/50 weights without updating the docs and
  Methods section.
- **Weather is a grid cell, not a gauge.** Keep the farm-level caveat and the
  unique-grid count in the dashboard and manifest.
- **The map is data, not tiles.** The choropleth is drawn from the pipeline
  GeoJSON. Do not add a tile server or API key requirement.
- **A figure's headline must be checked against its own data.** Re-render and
  open the PNG (or a headless screenshot) after a layout change; do not commit a
  dashboard with a clipped table, empty panel or overlapping labels.
- **No raw data in git.** Commit the example HTML, screenshot, field CSV and
  manifest under `examples/assignment-4/output/`; leave rasters and sidecar
  weather CSVs in the runtime tree.

## Read nearby docs first

Read `GUIDE.md`, then check live inputs before changing a loader:

```bash
B="$DATA_PIPELINE_DATA_ROOT/data-pipeline/growers/ia-demo-grower/farms/iowa-demo-farm"
head -2 "$B/derived/tables/iowa_fields_soil.csv"
head -2 "$B/derived/tables/iowa_crop_rotation.csv"
head -2 "$B/derived/tables/iowa_2025_cdl.csv"
head -2 "$B/derived/weather/nasa_power_daily.csv"
ls "$B/fields/osm-1360316095/derived/summaries"
```

Use the discovery helpers in `src/grower_dashboard.py` rather than assuming a
filename: the soil, CDL and weather tables are matched by pattern.

## Local validation

```bash
export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
cd my-farm-advisor/eda/eda-grower-intelligence-dashboard
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py \
  --grower ia-demo-grower --out /tmp/opencode/grower-dashboard-smoke
```

A clean run writes one HTML dashboard, one field CSV, two weather CSVs and a
manifest, and exits 0. The full check builds every grower:

```bash
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py
```

Then run the repository validator from the repo root:

```bash
./scripts/validate.sh
```

The pytest suite covers scoring, SSURGO re-aggregation, discovery and runtime
integration. Install the test-only dependency into the runtime virtualenv once,
then run it from this folder:

```bash
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  -m pip install -r tests/requirements.txt
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" -m pytest tests -q
```

## Dependencies

The runtime virtualenv must include `pandas`, `numpy`, `geopandas`, `shapely`,
`pyproj`, `rasterio` and `plotly`. `plotly` is listed in
`../../data-pipeline/requirements.txt`. `pytest` is test-only and listed in
`tests/requirements.txt`.
