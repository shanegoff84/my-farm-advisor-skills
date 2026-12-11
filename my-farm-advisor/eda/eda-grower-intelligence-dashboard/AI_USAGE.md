# AI Usage

This document records how AI was used to build the Grower Intelligence
Dashboard. It is written so a reviewer can separate generated code from data,
and so the same work can be audited or repeated.

## Tooling

- **Agent:** OpenCode, running a code-mode assistant with shell, file-edit and
  headless-browser tools.
- **Models:** the assistant's configured chat model for reasoning, code
  generation and documentation. No model was trained or fine-tuned on farm data.
- **Rendering checks:** headless Chromium (Puppeteer) was used to screenshot the
  generated HTML and inspect chart, map and table layout.
- **Data:** all agronomic inputs come from the existing runtime tree under
  `${DATA_PIPELINE_DATA_ROOT}/data-pipeline/growers/`. No farm data was
  synthesized for the dashboard metrics.

## What the AI produced

- The dashboard module (`src/grower_dashboard.py`): discoverers, loaders, soil
  re-aggregation, scoring, Plotly figures and the custom HTML shell.
- The CLI runner (`scripts/run_grower_dashboard.py`).
- The subskill documentation (`SKILL.md`, `README.md`, `GUIDE.md`,
  `SUPPLEMENTARY_DASHBOARD_INFO.md`, `AGENTS.md`, this file).
- The example output under `examples/assignment-4/output/`.

## Human direction and decisions

The human set the objective and the constraints that shaped the build:

- cover all three demo growers, with Iowa as the featured portfolio example;
- use Plotly as a single-file HTML dashboard;
- work at grower level across every field, not a single field;
- include KPIs, exploratory charts, a geospatial map, a weather/climate chart and
  a soil/sustainability metric;
- recompute soil from SSURGO horizons rather than trusting the shipped
  `total_aws_inches`;
- keep generated outputs out of git and stop for approval before any push or PR.

The soil weights (40 % organic matter, 20 % AWC, 15 % pH, 15 % CEC, 10 %
drainage), the crop-adjusted vigor z-score, the 50/50 priority blend and the
grower-relative rescale were chosen during the build and are documented in
`GUIDE.md` and in the dashboard's Methods section.

## How the AI verified the work

- Built the Iowa dashboard and confirmed 10 fields, 1,212.5 acres, average soil
  health 86.0 and average canopy vigor 49.5.
- Confirmed the unique-grid collapse: Iowa has two NASA POWER series; the
  latest season (2025) is 697.8 mm of rainfall, 1,633.8 GDD and 6 days ≥32 °C.
- Enumerated Plotly layout variants in a headless browser to find the crash
  caused by combining `scope="usa"` with a mercator projection, then moved to an
  explicit mercator viewport.
- Screenshotted full pages and crops at 1440 px to check that labels, the map,
  the table and the methods section render without clipping.
- Built all three growers and checked the Illinois and Nebraska dashboards for
  the same layout and ranking behavior.
- Ran the repository validator and a scratch smoke build before reporting.

## What the AI did not do

- It did not invent field boundaries, weather, soil or crop data.
- It did not make a yield forecast or an agronomic recommendation; the priority
  score is a triage ranking with explicit caveats.
- It did not push, open a pull request, or commit without human approval.

## Reproducibility

The dashboard is deterministic for a fixed runtime tree, apart from the
`generated_at` timestamp. Re-running the documented command regenerates the same
tables and figures from the same inputs.
