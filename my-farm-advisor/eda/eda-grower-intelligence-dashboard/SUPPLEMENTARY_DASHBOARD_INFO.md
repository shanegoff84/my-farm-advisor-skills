# Supplementary Dashboard Information

This note explains how to read the Grower Intelligence Dashboard top to bottom.
It is a companion to [README.md](README.md) and [GUIDE.md](GUIDE.md).

## Audience and intent

The dashboard is written for a grower or agronomist deciding where to spend
scouting time first. It is a **triage aid**: it ranks concern, it does not
diagnose a cause, forecast yield, or prescribe a treatment.

## Reading the page

### Hero and pills

The hero states the grower and the question. The pills give the field count,
total acres, farm name, weather window and generation timestamp. These are the
context you need before trusting any number below.

### KPI band

| KPI | What it means | How to read it |
|---|---|---|
| Fields | number of fields discovered under the grower | a grower-level count, all farms included |
| Total acres | acreage recomputed in EPSG:5070 | not the source `area_acres`; projection-correct |
| Avg soil health | mean 0–100 soil score | green card; higher is better |
| Avg canopy vigor | mean 0–100 crop-adjusted NDVI score | centred near 50 by construction |
| Latest season rain | April–September rainfall for the newest weather year | farm-level, not per field |
| Scout-first fields | top 30 % of fields by priority | the size of the first scouting pass |

### "What the ranking says" callout

A generated paragraph naming the top three fields and their scores, the
grower's average soil and vigor, and the latest season's rainfall, GDD and hot
days. It is written from the same arrays as the figures, so the numbers match.

### 01 · Field performance

- **Dot plot:** every field appears once, with soil health, canopy vigor and
  scouting priority plotted on the same 0–100 axis. Long gaps between a field's
  soil and vigor dots mean the two signals disagree.
- **Scatter:** soil health on x, canopy vigor on y. The dashed lines mark the
  grower mean for each. Bubble size is acreage. Top-three fields are labelled.
  Points in the lower-left are the classic "weak soil, weak canopy" candidates;
  points in the lower-right have good soil but a weak canopy, which points at
  water, pest, compaction or timing rather than inherent fertility.
- **Colour:** the scatter fill is scouting priority, so the darkest bubbles are
  the walk-first fields.

### 02 · Within-field NDVI variability

Bars are the coefficient of variation of valid NDVI pixels inside each field in
the latest annual composite. A short bar means a uniform canopy; a long bar
means parts of the field are lagging. The grower's 75th percentile is the
"uneven canopy" flag threshold.

This is a spatial statistic. It says nothing about year-to-year stability.

### 03 · Geospatial analysis

- **Buttons** switch the choropleth fill between soil health, canopy vigor,
  scouting priority and NDVI variability. The colour scale always spans the
  observed range for that metric, so small differences stay visible.
- **Numbered markers** 1, 2, 3 are the first three fields to walk. They match
  the ranked side panel.
- **Hover** any field for acreage, crop, soil series, drainage, all four scores
  and the priority rank.
- **Side panel** lists the first three fields with score and follow-up flags,
  then a compact guide to what each score means.

The map is drawn from the pipeline's own GeoJSON with an explicit mercator
viewport; it needs no tile server or API key.

### 04 · Weather and climate

- **Monthly rainfall heatmap:** April–September rainfall by year. Darker cells
  are wetter months; read down a column to compare the same month across years.
- **Seasonal panel:** bars are growing-season rainfall, the line is GDD, and the
  lower bars are days at or above 32 °C. The latest year is the rightmost.
- **Cumulative GDD curves:** how each season accumulated heat. A curve that
  pulls ahead early had a warm spring; a flat stretch is a cool spell.

Weather is deliberately farm-level. Neighbouring fields share a NASA POWER grid
cell, so the dashboard does not pretend they experienced different weather.

### 05 · Soil health and sustainability

A stacked bar per field showing the weighted contribution of organic matter,
available water, pH, CEC and drainage. The total length is the soil health
score. This is the "why" behind the soil number: two fields can score the same
for different reasons.

### 06 · Field intelligence table

One row per field, sorted by scouting priority. Columns:

| Column | Meaning |
|---|---|
| Rank | priority rank, 1 = walk first |
| Field | pipeline `field_id` |
| Acres | recomputed acreage |
| 2025 crop | latest CDL crop |
| Corn / soy yrs | rotation history counts (or NDVI year counts as a fallback) |
| Drainage | dominant drainage class |
| OM %, AWC in, pH, CEC | 0–30 cm topsoil properties and 0–100 cm AWC |
| Soil health | 0–100 score |
| Canopy vigor | 0–100 crop-adjusted score |
| NDVI CV % | within-field variability |
| Priority | rescaled 0–100 concern score |
| Follow-up | generated flags: low canopy vigor, below-average soil, uneven canopy, drainage, or routine monitoring |

### 07 · Methods, sources and caveats

The collapsible sections repeat the metric definitions, benchmark bands, source
paths, limitations and harvested rows. Read them before quoting a score in a
recommendation.

## Colour and direction conventions

| Metric | Direction | Palette |
|---|---|---|
| Soil health | higher is better | green |
| Canopy vigor | higher is better | blue-green |
| Scouting priority | higher = walk first | red-orange |
| NDVI CV % | higher = more uneven | orange |

## Interactions and accessibility

- Charts are responsive and use hover tooltips instead of crowding labels.
- The map toggle is keyboard-focusable through the Plotly modebar controls.
- Text is sized for a 1440 px desktop view; the layout collapses to one column
  below 1080 px.
- The table scrolls horizontally on narrow screens rather than clipping values.

## Regenerating the example

```bash
export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
cd my-farm-advisor/eda/eda-grower-intelligence-dashboard
"$DATA_PIPELINE_DATA_ROOT/data-pipeline/.venv/bin/python" \
  scripts/run_grower_dashboard.py --grower ia-demo-grower \
  --out examples/assignment-4/output
```

Only the HTML, screenshot, field CSV and manifest belong in git. The monthly and
seasonal weather CSVs are runtime sidecars.
