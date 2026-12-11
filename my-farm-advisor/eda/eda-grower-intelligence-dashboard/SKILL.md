---
name: eda-grower-intelligence-dashboard
description: >
  Grower-level Row Crop Intelligence dashboard for My Farm Advisor. Use when a
  request asks which fields a grower should scout first, how soil condition and
  canopy vigor combine into a triage ranking, or how to build a single-file
  Plotly HTML dashboard across every field and farm for one grower.
license: Apache-2.0
metadata:
  author: Clayton Young / Superior Byte Works, LLC (@borealBytes)
  version: "0.1.0"
  skill-author: Clayton Young / Superior Byte Works, LLC (@borealBytes)
  skill-version: "0.1.0"
---

# Grower Intelligence Dashboard

Build one self-contained Plotly HTML dashboard per grower that answers:
**"Which fields should this grower look at first?"** It joins boundaries, SSURGO
soil, crop-adjusted NDVI, within-field NDVI variability and farm-grid weather
into a scouting-priority ranking.

## Start Here

- Read [README.md](README.md) for the assignment-4 result, output paths, rerun
  commands, dependencies and known limitations.
- Read [REPORT.md](REPORT.md) for the assignment write-up and requirement
  checklist.
- Read [GUIDE.md](GUIDE.md) for the metric formulas, thresholds, discovery
  contract and figure inventory.
- Read [SUPPLEMENTARY_DASHBOARD_INFO.md](SUPPLEMENTARY_DASHBOARD_INFO.md) for a
  panel-by-panel reading guide.
- Read [AGENTS.md](AGENTS.md) before editing loaders or scoring.
- Open [`src/grower_dashboard.py`](src/grower_dashboard.py) for loaders, metrics,
  figures and HTML.
- Run [`scripts/run_grower_dashboard.py`](scripts/run_grower_dashboard.py) to
  build one, several or every grower.

## Routing Notes

- Invoke when the request mentions a grower dashboard, field triage, scouting
  priority, soil health scoring, canopy vigor, within-field NDVI variability, or
  a multi-field Plotly report.
- Use it at **grower level**: every field in every farm under
  `growers/<grower>/farms/` is discovered and scored. Do not pass a single
  field id.
- For a single field-year NDVI/weather storyline use
  [`../eda-field-season-dashboard/`](../eda-field-season-dashboard/GUIDE.md).
- For cross-grower statistical comparison use
  [`../eda-field-comparison/`](../eda-field-comparison/GUIDE.md).

## Quick Start

```bash
export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
cd my-farm-advisor/eda/eda-grower-intelligence-dashboard
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py --grower ia-demo-grower
```

Default output is
`$DATA_PIPELINE_DATA_ROOT/data-pipeline/eda/assignment-4/`. The default without
`--grower` builds every discovered grower and writes `index.html`.
