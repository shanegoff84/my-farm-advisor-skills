# Grower Intelligence Dashboard

A reusable grower-level workflow that turns the canonical runtime tree into one
self-contained Plotly HTML dashboard answering:

> **Which fields should this grower look at first?**

It joins field boundaries, SSURGO soil, crop-adjusted NDVI, within-field NDVI
variability and farm-grid NASA POWER weather into a scouting-priority ranking.
The ranking is designed to start a conversation, not replace a scouting walk.

**Skill name:** `eda-grower-intelligence-dashboard`

![Iowa grower intelligence dashboard](examples/assignment-4/output/ia-demo-grower-dashboard.png)

## Assignment 4 result

The portfolio example is the Iowa grower, and the same command covers the
Illinois and Nebraska demo growers as generalization checks.

| Grower | Farm | Fields | Acres | Avg soil health | Avg canopy vigor | 2025 rain | 2025 GDD | 2025 days ≥32 °C |
|---|---|---|---|---|---|---|---|---|
| **`ia-demo-grower`** | Iowa Demo Farm | 10 | 1,212.5 | **86.0** | **49.5** | **697.8 mm** | **1,634** | **6** |
| `il-demo-grower` | Illinois Demo Farm | 10 | 6,444.3 | 71.3 | 50.0 | 536.5 mm | 1,880 | 27 |
| `ne-demo-grower` | Nebraska Demo Farm | 10 | 5,019.8 | 67.6 | 50.1 | 565.4 mm | 2,020 | 40 |

Iowa's first three scouting priorities:

| Rank | Field | Priority | Why |
|---|---|---|---|
| 1 | `osm-1360316095` | **100** | Weakest canopy in the grower; poorly drained |
| 2 | `osm-1360337998` | 67 | Low canopy vigor; poorly drained |
| 3 | `osm-1360316039` | 58 | Below-average soil; well drained |

The Iowa farm is 10 fields and 1,212.5 acres in Kossuth County. Its 2025
growing season recorded 697.8 mm of April–September rainfall, 1,634 growing
degree days (base 10 °C) and 6 days at or above 32 °C. Two unique NASA POWER
grid points were averaged into the farm-level series.

## What the dashboard contains

| Section | Contents |
|---|---|
| KPI band | fields, total acres, average soil health, average canopy vigor, latest season rain, scout-first field count |
| 01 Field performance | soil/vigor/priority dot plot and a soil-vs-vigor scatter |
| 02 Field variability | within-field NDVI coefficient of variation by field |
| 03 Geospatial | field map with a soil / vigor / priority / CV toggle and the first three fields to walk |
| 04 Weather and climate | monthly rainfall heatmap, seasonal rainfall + GDD + hot days, cumulative GDD curves |
| 05 Soil health | stacked soil component scores per field |
| 06 Field intelligence | one-row-per-field table with crops, rotation, soil, NDVI and priority |
| 07 Methods | metric definitions, benchmark bands, sources, limitations |

See [SUPPLEMENTARY_DASHBOARD_INFO.md](SUPPLEMENTARY_DASHBOARD_INFO.md) for a
panel-by-panel reading guide.

## Output paths

Repository-relative example (committed):

```text
my-farm-advisor/eda/eda-grower-intelligence-dashboard/examples/assignment-4/output/
├── ia-demo-grower-dashboard.html
├── ia-demo-grower-dashboard.png
├── ia-demo-grower-field-intelligence.csv
└── ia-demo-grower-manifest.json
```

Runtime output (generated):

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
├── ne-demo-grower-manifest.json
└── sensitivity/
    ├── ia-demo-grower-sensitivity.json
    └── ia-demo-grower-sensitivity.png
```

## Dependencies

Add `plotly` to the pipeline virtualenv (it is now in
[`../../data-pipeline/requirements.txt`](../../data-pipeline/requirements.txt)):

```bash
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" -m pip install plotly
```

The loader also uses `pandas`, `numpy`, `geopandas`, `shapely`, `pyproj` and
`rasterio`, which are already part of the pipeline stack.

## Rerun

```bash
export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
cd my-farm-advisor/eda/eda-grower-intelligence-dashboard

# featured grower
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py --grower ia-demo-grower

# every discovered grower, with the cross-grower index
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py

# scratch build into a temp folder, skipping the NDVI raster pass
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py \
  --grower ia-demo-grower --out /tmp/opencode/grower-dashboard --no-variability
```

`--grower` can be repeated. Without it the runner builds every grower found
under `growers/` and writes `index.html`.

## Tests

The `tests/` suite covers scoring, SSURGO horizon re-aggregation, discovery and
map labels, plus runtime integration checks that are skipped when the runtime
tree is absent. Install the test-only dependency into the runtime virtualenv,
then run pytest from this folder:

```bash
export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
cd my-farm-advisor/eda/eda-grower-intelligence-dashboard

"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  -m pip install -r tests/requirements.txt
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" -m pytest tests -q
```

The integration test compares `scouting_priority` and `priority_raw` against the
committed Iowa example CSV, so it fails if a scoring refactor silently changes
the ranking.

## Metrics

- **Soil Health Score (0–100):** 40 % organic matter, 20 % plant-available water
  (0–100 cm), 15 % pH suitability, 15 % CEC, 10 % drainage.
- **Canopy Vigor Index (0–100):** field mean NDVI z-scored against other fields
  growing the same crop, mapped to `50 + 15·z` and clipped.
- **NDVI CV %:** spatial coefficient of variation inside the field boundary in
  the latest annual composite.
- **Scouting Priority (0–100):** 50 % soil vulnerability + 50 % canopy-vigor gap,
  rescaled to the grower's observed range so 100 means walk first.

Full formulas and thresholds are in [GUIDE.md](GUIDE.md).

## Sensitivity and stability

`scripts/sensitivity_analysis.py` asks how much the ranking depends on the
chosen weights and on one field's NDVI value. For the Iowa grower:

| Check | Result |
|---|---|
| Soil-component weights (equal, organic-heavy, water-heavy, pH/CEC-heavy) | Spearman ρ 0.95–0.99 vs baseline; top three unchanged |
| Balanced priority weights (70/30 and 30/70) | ρ 0.82–0.93; top-three overlaps 2–3 of 3 |
| Single-signal extremes (soil only, vigor only) | ρ 0.00 and 0.93 — both signals matter, so neither alone is used |
| Monte Carlo input noise (±2 soil, ±3 vigor points; 500 draws) | top field in the top three in 100 % of draws; exact top-three set retained in 61 % |
| Leave-one-field-out NDVI re-standardisation | ρ 0.97–0.99; top-three union unchanged; max rank shift 2 |

The same script runs for Illinois and Nebraska; their balanced scenarios are
ρ 0.94 and 0.96, with the same max rank shift of 2. The evidence is a
**sensitivity check, not a second scorer**: the shipped ranking still uses the
documented 50/50 blend.

![Sensitivity and stability evidence](examples/assignment-4/output/ia-demo-grower-sensitivity.png)

## Known data limitations

- NASA POWER is a gridded product, not an on-farm rain gauge.
- Priority is grower-relative. A 100 on a strong grower is not the same absolute
  risk as a 60 on a weak grower.
- Inherent soil health and drainage can disagree. `osm-1360330526` is a very
  poorly drained organic soil: high organic matter and AWC push its soil score
  up, while the follow-up flag still calls out drainage.
- NDVI variability is a single latest-composite snapshot, not a multi-year
  stability measure.
- CDL gives the annual crop class only; no planting date, hybrid, population or
  management.
- The dashboard depends on the CDN `plotly.js`; all data is inlined but first
  open needs network access.
- If a farm has no rotation table, corn/soy year counts fall back to NDVI year
  counts.

## Files

| Path | Purpose |
|---|---|
| `SKILL.md` | routing entrypoint |
| `README.md` | this overview |
| `GUIDE.md` | formulas, thresholds, figure inventory |
| `SUPPLEMENTARY_DASHBOARD_INFO.md` | panel-by-panel reading guide |
| `AI_USAGE.md` | how AI was used |
| `REPORT.md` | assignment report and requirement checklist |
| `AGENTS.md` | local edit and validation rules |
| `src/grower_dashboard.py` | loaders, metrics, figures, HTML |
| `scripts/run_grower_dashboard.py` | CLI runner |
| `scripts/sensitivity_analysis.py` | weight, noise and jackknife stability checks |
| `tests/` | pytest suite (scoring, soil, discovery, runtime integration) |
| `examples/assignment-4/output/` | committed Iowa example |
