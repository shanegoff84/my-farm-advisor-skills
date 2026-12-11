#!/usr/bin/env python3
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false
"""Grower-level Row Crop Intelligence dashboard.

Builds one self-contained Plotly HTML dashboard per grower from the canonical
runtime tree (``growers/<grower>/farms/<farm>/``).  Every input is discovered
from the runtime; nothing about a specific grower, farm or field is hardcoded.

What the dashboard answers
--------------------------
"Which fields should this grower look at first?"

It combines five signals that already exist in the runtime:

* field boundaries and recomputed acreage (EPSG:5070),
* SSURGO horizon tables, re-aggregated to a 0-30 cm topsoil layer and a
  0-100 cm plant-available water capacity,
* multi-year crop-adjusted NDVI summaries,
* within-field NDVI variability from the latest annual composite,
* farm-grid NASA POWER daily weather.

Public entry points::

    from grower_dashboard import build_grower_dashboard
    build_grower_dashboard("ia-demo-grower", out_dir="/tmp/dash")

The module writes:

* ``<grower>-dashboard.html`` -- the dashboard,
* ``<grower>-field-intelligence.csv`` -- the integrated field table,
* ``<grower>-monthly-weather.csv`` -- monthly growing-season rainfall,
* ``<grower>-seasonal-weather.csv`` -- seasonal rainfall / GDD / heat days,
* ``<grower>-manifest.json`` -- sources, metrics and QA notes.

Metric definitions live in ``METRIC_DEFINITIONS`` and are repeated in the
dashboard's Methods section and in the skill ``README.md``.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import geopandas as gpd
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs_version
from plotly.subplots import make_subplots

PLOTLY_JS_VERSION = get_plotlyjs_version()

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SOIL_WEIGHTS: dict[str, float] = {
    "organic_matter": 0.40,
    "available_water": 0.20,
    "ph": 0.15,
    "cec": 0.15,
    "drainage": 0.10,
}

DRAINAGE_SCORE: dict[str, float] = {
    "well drained": 100.0,
    "moderately well drained": 85.0,
    "somewhat poorly drained": 65.0,
    "poorly drained": 45.0,
    "very poorly drained": 25.0,
}

# Agronomic benchmark bands used to turn raw soil properties into 0-100
# component scores.  These are deliberately simple and are documented in the
# Methods section of the dashboard.
BENCHMARKS: dict[str, tuple[float, float]] = {
    "organic_matter_pct": (0.0, 5.0),
    "available_water_in": (3.0, 9.0),
    "cec": (5.0, 30.0),
}
PH_OPTIMUM = (6.0, 7.0)
PH_PENALTY_PER_UNIT = 25.0

GROWING_MONTHS = (4, 5, 6, 7, 8, 9)
MONTH_LABELS = {4: "Apr", 5: "May", 6: "Jun", 7: "Jul", 8: "Aug", 9: "Sep"}

METRIC_DEFINITIONS: dict[str, str] = {
    "soil_health": (
        "0-100 weighted index: 40 % organic matter, 20 % plant-available water "
        "(0-100 cm), 15 % pH suitability, 15 % cation-exchange capacity, "
        "10 % drainage condition."
    ),
    "canopy_vigor": (
        "Crop-adjusted canopy index: field mean NDVI is z-scored against other "
        "fields in the same grower growing the same crop, then mapped to "
        "50 + 15 z and clipped to 0-100."
    ),
    "scouting_priority": (
        "0-100 concern score: 50 % soil vulnerability (100 - soil health) and "
        "50 % canopy-vigor gap (100 - canopy vigor), then rescaled to the "
        "grower's observed range. 100 means look here first; the ordering and "
        "the 50/50 weights are unchanged by the rescaling."
    ),
    "ndvi_cv_pct": (
        "Coefficient of variation of valid NDVI pixels inside the field boundary "
        "in the latest annual composite. Higher means a more uneven canopy."
    ),
}

PALETTE = {
    "ink": "#0f172a",
    "muted": "#64748b",
    "line": "#e2e8f0",
    "paper": "#ffffff",
    "soft": "#f8fafc",
    "soil": "#2f855a",
    "vigor": "#2563eb",
    "priority": "#dc2626",
    "amber": "#d97706",
}

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _num(value: Any) -> float:
    """Return a finite float or NaN."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float("nan")
    return out if math.isfinite(out) else float("nan")


def _fmt(value: Any, digits: int = 1, dash: str = "—") -> str:
    out = _num(value)
    if not math.isfinite(out):
        return dash
    return f"{out:,.{digits}f}"


def _fmt_int(value: Any, dash: str = "—") -> str:
    out = _num(value)
    if not math.isfinite(out):
        return dash
    return f"{int(round(out)):,}"


def _scale(value: float, low: float, high: float) -> float:
    """Map a value linearly to 0-100 and clip."""
    if not math.isfinite(value) or high <= low:
        return float("nan")
    return float(np.clip((value - low) / (high - low) * 100.0, 0.0, 100.0))


def _ph_score(ph: float) -> float:
    if not math.isfinite(ph):
        return float("nan")
    low, high = PH_OPTIMUM
    outside = max(low - ph, ph - high, 0.0)
    return float(np.clip(100.0 - PH_PENALTY_PER_UNIT * outside, 0.0, 100.0))


def _padded_range(series: pd.Series, pad: float = 0.08) -> tuple[float, float]:
    values = pd.to_numeric(series, errors="coerce").dropna()
    if values.empty:
        return 0.0, 100.0
    low, high = float(values.min()), float(values.max())
    if math.isclose(low, high):
        return max(0.0, low - 5.0), high + 5.0
    span = high - low
    return low - span * pad, high + span * pad


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip()).strip("-")
    return cleaned or "grower"


# ---------------------------------------------------------------------------
# Runtime discovery
# ---------------------------------------------------------------------------


def resolve_data_pipeline_root(
    explicit: str | Path | None = None,
    *,
    data_root: str | Path | None = None,
) -> Path:
    """Resolve the ``data-pipeline`` directory.

    Resolution order:

    1. ``explicit`` argument (the ``data-pipeline`` directory itself),
    2. ``data_root`` argument (the runtime root that contains ``data-pipeline``),
    3. ``$DATA_PIPELINE_DATA_ROOT``,
    4. ``~/my-farm-advisor-runtime``.

    The runtime root may either be the folder that contains ``data-pipeline``
    or the ``data-pipeline`` folder itself; both are accepted.
    """
    if explicit is not None:
        path = Path(explicit).expanduser()
        return path if path.name == "data-pipeline" else path / "data-pipeline"

    import os

    root = Path(
        data_root or os.environ.get("DATA_PIPELINE_DATA_ROOT") or Path.home() / "my-farm-advisor-runtime"
    ).expanduser()
    return root if root.name == "data-pipeline" else root / "data-pipeline"


def discover_growers(pipeline_root: Path) -> list[str]:
    growers_dir = pipeline_root / "growers"
    if not growers_dir.is_dir():
        raise FileNotFoundError(f"No growers directory at {growers_dir}")
    return sorted(p.name for p in growers_dir.iterdir() if p.is_dir())


def _first_existing(paths: Iterable[Path]) -> Path | None:
    for path in paths:
        if path.is_file():
            return path
    return None


def _find_one(directory: Path, pattern: str) -> Path | None:
    if not directory.is_dir():
        return None
    matches = sorted(directory.glob(pattern))
    return matches[-1] if matches else None


def _read_csv(path: Path | None, **kwargs: Any) -> pd.DataFrame:
    if path is None or not path.is_file():
        return pd.DataFrame()
    try:
        return pd.read_csv(path, **kwargs)
    except Exception:
        return pd.DataFrame()


def _read_json(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Soil re-aggregation
# ---------------------------------------------------------------------------


def recompute_soil_metrics(horizons: pd.DataFrame) -> pd.DataFrame:
    """Aggregate SSURGO horizon rows into one row per field.

    Two aggregations are computed from the horizon table rather than reused
    from the pipeline's ``*_ssurgo_summary.csv``:

    * topsoil properties (organic matter, pH, CEC, texture) weighted by
      horizon thickness inside 0-30 cm and by component percentage;
    * plant-available water capacity for 0-100 cm, weighted by horizon
      thickness and component percentage.  The existing pipeline summary's
      ``total_aws_inches`` sums raw AWC values across horizons, which is not a
      physically meaningful depth of water, so it is intentionally not used.

    If a field has no usable horizons the row is still returned with NaN
    values, so callers can keep the field visible in the dashboard.
    """
    columns = [
        "field_id",
        "om_pct",
        "ph",
        "cec",
        "clay_pct",
        "sand_pct",
        "silt_pct",
        "awc_in",
        "drainage_class",
        "drainage_score",
        "dominant_soil",
        "soil_horizons",
    ]
    if horizons.empty or "field_id" not in horizons.columns:
        return pd.DataFrame(columns=columns)

    df = horizons.copy()
    df["field_id"] = df["field_id"].astype(str)
    for col in (
        "comppct_r",
        "hzdept_r",
        "hzdepb_r",
        "om_r",
        "ph1to1h2o_r",
        "awc_r",
        "cec7_r",
        "claytotal_r",
        "sandtotal_r",
        "silttotal_r",
    ):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        else:
            df[col] = np.nan

    df = df.dropna(subset=["hzdept_r", "hzdepb_r"]).copy()
    if df.empty:
        return pd.DataFrame(columns=columns)

    df["thickness"] = (df["hzdepb_r"] - df["hzdept_r"]).clip(lower=0.0)
    df["top_thickness"] = (
        df["hzdepb_r"].clip(upper=30.0) - df["hzdept_r"].clip(upper=30.0)
    ).clip(lower=0.0)
    df["profile_thickness"] = (
        df["hzdepb_r"].clip(upper=100.0) - df["hzdept_r"].clip(upper=100.0)
    ).clip(lower=0.0)
    df["component"] = df["comppct_r"].fillna(100.0).clip(lower=0.0) / 100.0
    df["top_weight"] = df["top_thickness"] * df["component"]
    df["profile_weight"] = df["profile_thickness"] * df["component"]

    def weighted_mean(group: pd.DataFrame, col: str, weight_col: str) -> float:
        mask = group[col].notna() & (group[weight_col] > 0)
        if not mask.any():
            return float("nan")
        weights = group.loc[mask, weight_col].to_numpy(dtype=float)
        values = group.loc[mask, col].to_numpy(dtype=float)
        return float(np.average(values, weights=weights))

    rows: list[dict[str, Any]] = []
    for field_id, group in df.groupby("field_id", sort=True):
        top = {
            "field_id": field_id,
            "om_pct": weighted_mean(group, "om_r", "top_weight"),
            "ph": weighted_mean(group, "ph1to1h2o_r", "top_weight"),
            "cec": weighted_mean(group, "cec7_r", "top_weight"),
            "clay_pct": weighted_mean(group, "claytotal_r", "top_weight"),
            "sand_pct": weighted_mean(group, "sandtotal_r", "top_weight"),
            "silt_pct": weighted_mean(group, "silttotal_r", "top_weight"),
        }

        # AWC: weighted mean volumetric AWC over 0-100 cm, converted to inches.
        awc_mean = weighted_mean(group, "awc_r", "profile_weight")
        top["awc_in"] = awc_mean * 100.0 / 2.54 if math.isfinite(awc_mean) else float("nan")

        # Drainage: use the thickness-weighted mean of the class scores, and
        # report the class with the largest weighted share.
        drainage_class = (
            group["drainagecl"].astype(str).str.strip().str.lower()
            if "drainagecl" in group.columns
            else pd.Series("", index=group.index)
        )
        scores = drainage_class.map(DRAINAGE_SCORE)
        valid = scores.notna() & (group["top_weight"] > 0)
        top["drainage_score"] = (
            float(np.average(scores[valid], weights=group.loc[valid, "top_weight"]))
            if valid.any()
            else float("nan")
        )
        if "drainagecl" in group.columns and scores.notna().any():
            class_weights = (
                group.loc[scores.notna(), ["drainagecl", "top_weight"]]
                .groupby("drainagecl")["top_weight"]
                .sum()
                .sort_values(ascending=False)
            )
            top["drainage_class"] = (
                str(class_weights.index[0]).strip() if len(class_weights) else ""
            )
        else:
            top["drainage_class"] = ""

        if "compname" in group.columns:
            soil_weights = (
                group.dropna(subset=["compname", "top_weight"])
                .groupby("compname")["top_weight"]
                .sum()
                .sort_values(ascending=False)
            )
            top["dominant_soil"] = (
                str(soil_weights.index[0]) if len(soil_weights) else ""
            )
        else:
            top["dominant_soil"] = ""
        top["soil_horizons"] = int(len(group))
        rows.append(top)

    out = pd.DataFrame(rows)
    for col in columns:
        if col not in out.columns:
            out[col] = np.nan
    return out[columns]


def score_soil(df: pd.DataFrame) -> pd.DataFrame:
    """Add component scores and the weighted Soil Health Score."""
    out = df.copy()
    out["om_score"] = out["om_pct"].apply(
        lambda v: _scale(v, *BENCHMARKS["organic_matter_pct"])
    )
    out["awc_score"] = out["awc_in"].apply(
        lambda v: _scale(v, *BENCHMARKS["available_water_in"])
    )
    out["ph_score"] = out["ph"].apply(_ph_score)
    out["cec_score"] = out["cec"].apply(lambda v: _scale(v, *BENCHMARKS["cec"]))
    out["drain_score"] = out["drainage_score"].clip(lower=0.0, upper=100.0)

    out["soil_health"] = (
        SOIL_WEIGHTS["organic_matter"] * out["om_score"]
        + SOIL_WEIGHTS["available_water"] * out["awc_score"]
        + SOIL_WEIGHTS["ph"] * out["ph_score"]
        + SOIL_WEIGHTS["cec"] * out["cec_score"]
        + SOIL_WEIGHTS["drainage"] * out["drain_score"]
    )
    return out


# ---------------------------------------------------------------------------
# NDVI
# ---------------------------------------------------------------------------


def load_ndvi_summaries(fields_dir: Path) -> pd.DataFrame:
    """Load per-field NDVI crop cards and flatten the useful values."""
    rows: list[dict[str, Any]] = []
    if not fields_dir.is_dir():
        return pd.DataFrame()
    for summary_path in sorted(fields_dir.glob("*/derived/summaries/ndvi_card_summary.json")):
        payload = _read_json(summary_path)
        if not payload:
            continue
        cards = payload.get("cards", {}) or {}
        field_id = str(payload.get("field_id") or summary_path.parents[2].name)
        row: dict[str, Any] = {"field_id": field_id}
        for card_key, prefix in (
            ("corn", "corn"),
            ("soybean", "soybean"),
            ("corn_peak_95", "corn_peak"),
            ("soybean_peak_95", "soybean_peak"),
        ):
            card = cards.get(card_key, {}) or {}
            row[f"ndvi_{prefix}"] = _num(card.get("mean_ndvi"))
            if prefix in {"corn", "soybean"}:
                years = card.get("years") or []
                # Namespaced so the rotation table's corn_years/soybean_years
                # stay authoritative; these are only a fallback count of NDVI
                # years observed.
                row[f"ndvi_{prefix}_years"] = (
                    int(len(years)) if isinstance(years, list) else 0
                )
        rows.append(row)
    return pd.DataFrame(rows)


def _latest_composite(field_dir: Path) -> Path | None:
    candidates: list[tuple[int, Path]] = []
    for path in field_dir.glob("derived/features/ndvi_year_*_composite.tif"):
        match = re.search(r"ndvi_year_(\d{4})_composite\.tif$", path.name)
        if match:
            candidates.append((int(match.group(1)), path))
    return max(candidates)[1] if candidates else None


def ndvi_variability(boundary_row: Any, field_dir: Path) -> dict[str, Any]:
    """Compute within-field NDVI variability from the latest annual composite.

    Uses rasterio + the field boundary.  Any missing raster, CRS problem or
    empty mask is reported as NaN rather than failing the whole dashboard.
    """
    result = {"ndvi_cv_pct": float("nan"), "ndvi_pixel_mean": float("nan"), "ndvi_pixels": 0}
    raster_path = _latest_composite(field_dir)
    if raster_path is None or boundary_row is None:
        return result
    try:
        import rasterio
        from rasterio.mask import mask

        with rasterio.open(raster_path) as src:
            geom = gpd.GeoSeries([boundary_row], crs="EPSG:4326").to_crs(src.crs)
            array, _ = mask(src, list(geom), crop=True, all_touched=False)
            band = array[0].astype("float32")
            if src.nodata is not None:
                band[band == src.nodata] = np.nan
            band[~np.isfinite(band)] = np.nan
            band[(band < -1.0) | (band > 1.0)] = np.nan
            valid = band[np.isfinite(band)]
            if valid.size == 0:
                return result
            mean = float(np.mean(valid))
            result = {
                "ndvi_cv_pct": float(np.std(valid) / mean * 100.0) if mean > 0 else float("nan"),
                "ndvi_pixel_mean": mean,
                "ndvi_pixels": int(valid.size),
            }
    except Exception:
        return result
    return result


def score_canopy(df: pd.DataFrame) -> pd.DataFrame:
    """Crop-adjusted NDVI z-score and 0-100 canopy vigor index."""
    out = df.copy()
    out["canopy_z"] = np.nan
    for column in ("ndvi_corn", "ndvi_soybean"):
        if column not in out.columns:
            continue
        values = pd.to_numeric(out[column], errors="coerce")
        mean = values.mean()
        std = values.std(ddof=1)
        if not math.isfinite(std) or std == 0:
            continue
        out[f"{column}_z"] = (values - mean) / std
    z_columns = [c for c in ("ndvi_corn_z", "ndvi_soybean_z") if c in out.columns]
    if z_columns:
        out["canopy_z"] = out[z_columns].mean(axis=1, skipna=True)
    out["canopy_vigor"] = (50.0 + 15.0 * out["canopy_z"]).clip(0.0, 100.0)
    out["ndvi_mean"] = out[["ndvi_corn", "ndvi_soybean"]].mean(axis=1, skipna=True)
    return out


def score_priority(df: pd.DataFrame, soil_weight: float = 0.5) -> pd.DataFrame:
    """Add soil vulnerability, vigor gap, raw and rescaled priority.

    ``priority_raw`` blends the two gaps with ``soil_weight`` and
    ``1 - soil_weight``.  It is then rescaled to the grower's observed range so
    100 means "walk this field first" and 0 means "lowest concern here".  The
    rescaling is monotonic, so it changes the labels but not the ordering.
    """
    out = df.copy()
    vigor_weight = 1.0 - soil_weight
    out["soil_vulnerability"] = 100.0 - out["soil_health"]
    out["vigor_gap"] = 100.0 - out["canopy_vigor"]
    out["priority_raw"] = (
        soil_weight * out["soil_vulnerability"] + vigor_weight * out["vigor_gap"]
    )
    raw = out["priority_raw"]
    span = raw.max() - raw.min()
    if math.isfinite(span) and span > 0:
        out["scouting_priority"] = (raw - raw.min()) / span * 100.0
    else:
        out["scouting_priority"] = 50.0
    out["priority_rank"] = (
        out["scouting_priority"].rank(ascending=False, method="min").astype("Int64")
    )
    return out


# ---------------------------------------------------------------------------
# Weather
# ---------------------------------------------------------------------------


def load_weather(weather_path: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Load a weather CSV and hand it to :func:`load_weather_from_frame`."""
    raw = _read_csv(weather_path, parse_dates=["date"])
    return load_weather_from_frame(raw)


def cumulative_gdd_curves(daily: pd.DataFrame) -> pd.DataFrame:
    """Farm-average cumulative GDD by date for each growing season."""
    if daily.empty:
        return pd.DataFrame(columns=["year", "date", "cum_gdd"])
    season = daily[daily["month"].isin(GROWING_MONTHS)].copy()
    if season.empty:
        return pd.DataFrame(columns=["year", "date", "cum_gdd"])
    per_grid = (
        season.groupby(["grid_id", "year", "date"])["gdd"]
        .sum()
        .reset_index()
        .sort_values(["grid_id", "year", "date"])
    )
    per_grid["cum_gdd"] = per_grid.groupby(["grid_id", "year"])["gdd"].cumsum()
    curves = (
        per_grid.groupby(["year", "date"])["cum_gdd"]
        .mean()
        .reset_index()
        .sort_values(["year", "date"])
    )
    return curves


# ---------------------------------------------------------------------------
# Grower assembly
# ---------------------------------------------------------------------------


@dataclass
class GrowerData:
    slug: str
    display_name: str
    farms: list[dict[str, Any]]
    fields: gpd.GeoDataFrame
    table: pd.DataFrame
    daily_weather: pd.DataFrame
    monthly_weather: pd.DataFrame
    seasonal_weather: pd.DataFrame
    gdd_curves: pd.DataFrame
    warnings: list[str]
    sources: dict[str, list[str]]


def _load_boundaries(farm_dir: Path) -> gpd.GeoDataFrame:
    path = farm_dir / "boundary" / "field_boundaries.geojson"
    if not path.is_file():
        return gpd.GeoDataFrame()
    gdf = gpd.read_file(path)
    if gdf.empty:
        return gdf
    if gdf.crs is None:
        gdf = gdf.set_crs("EPSG:4326")
    elif gdf.crs.to_epsg() != 4326:
        gdf = gdf.to_crs("EPSG:4326")
    gdf["field_id"] = gdf["field_id"].astype(str)
    return gdf


def _latest_cdl(farm_dir: Path) -> tuple[pd.DataFrame, int | None]:
    tables = farm_dir / "derived" / "tables"
    if not tables.is_dir():
        return pd.DataFrame(), None
    candidates: list[tuple[int, Path]] = []
    for path in tables.glob("*_cdl.csv"):
        match = re.search(r"_(\d{4})_cdl\.csv$", path.name)
        if match and "composition" not in path.name:
            candidates.append((int(match.group(1)), path))
    if not candidates:
        return pd.DataFrame(), None
    year, path = max(candidates)
    return _read_csv(path), year


def _latest_crop_table(cdl: pd.DataFrame) -> pd.DataFrame:
    if cdl.empty or "field_id" not in cdl.columns:
        return pd.DataFrame(columns=["field_id", "current_crop", "current_crop_pct"])
    df = cdl.copy()
    df["field_id"] = df["field_id"].astype(str)
    for col in ("pct", "pixel_count"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        else:
            df[col] = np.nan
    df = df.sort_values(["field_id", "pct", "pixel_count"], ascending=[True, False, False])
    top = df.groupby("field_id", as_index=False).first()
    return top[["field_id", "crop_name", "pct"]].rename(
        columns={"crop_name": "current_crop", "pct": "current_crop_pct"}
    )


def load_grower(
    pipeline_root: Path,
    grower_slug: str,
    *,
    include_variability: bool = True,
) -> GrowerData:
    """Read the runtime tree for one grower and assemble the field table."""
    grower_dir = pipeline_root / "growers" / grower_slug
    if not grower_dir.is_dir():
        raise FileNotFoundError(f"Grower not found: {grower_dir}")

    grower_json = _read_json(grower_dir / "grower.json")
    display_name = str(grower_json.get("display_name") or grower_slug)

    warnings: list[str] = []
    sources: dict[str, list[str]] = {
        "boundaries": [],
        "soil": [],
        "weather": [],
        "cdl": [],
        "rotation": [],
        "ndvi": [],
    }

    farm_dirs = sorted(p for p in (grower_dir / "farms").iterdir() if p.is_dir())
    farms: list[dict[str, Any]] = []
    boundary_frames: list[gpd.GeoDataFrame] = []
    soil_frames: list[pd.DataFrame] = []
    weather_frames: list[pd.DataFrame] = []
    cdl_frames: list[pd.DataFrame] = []
    rotation_frames: list[pd.DataFrame] = []
    ndvi_frames: list[pd.DataFrame] = []

    for farm_dir in farm_dirs:
        farm_slug = farm_dir.name
        farm_json = _read_json(farm_dir / "farm.json")
        display = str(farm_json.get("display_name") or farm_slug)
        farms.append({"farm_slug": farm_slug, "display_name": display})

        boundaries = _load_boundaries(farm_dir)
        if boundaries.empty:
            warnings.append(f"{farm_slug}: no field boundaries found")
        else:
            boundaries["farm_slug"] = farm_slug
            boundary_frames.append(boundaries)
            sources["boundaries"].append(
                _rel(farm_dir / "boundary" / "field_boundaries.geojson", pipeline_root)
            )

        tables = farm_dir / "derived" / "tables"
        soil_path = _find_one(tables, "*fields_soil.csv")
        if soil_path is None:
            warnings.append(f"{farm_slug}: no SSURGO horizon table found")
        else:
            soil = _read_csv(soil_path)
            if not soil.empty:
                soil["farm_slug"] = farm_slug
                soil_frames.append(soil)
                sources["soil"].append(_rel(soil_path, pipeline_root))

        weather_path = _find_one(tables, "*weather*.csv")
        if weather_path is None:
            warnings.append(f"{farm_slug}: no weather table found")
        else:
            weather = _read_csv(weather_path)
            if not weather.empty:
                weather["farm_slug"] = farm_slug
                weather_frames.append(weather)
                sources["weather"].append(_rel(weather_path, pipeline_root))

        cdl, cdl_year = _latest_cdl(farm_dir)
        if cdl.empty:
            warnings.append(f"{farm_slug}: no CDL crop table found")
        else:
            cdl["farm_slug"] = farm_slug
            cdl_frames.append(cdl)
            sources["cdl"].append(
                _rel(tables / f"*{cdl_year}_cdl.csv", pipeline_root)
            )

        rotation_path = _find_one(tables, "*crop_rotation.csv")
        if rotation_path is not None:
            rotation = _read_csv(rotation_path)
            if not rotation.empty:
                rotation["farm_slug"] = farm_slug
                rotation_frames.append(rotation)
                sources["rotation"].append(_rel(rotation_path, pipeline_root))

        ndvi = load_ndvi_summaries(farm_dir / "fields")
        if ndvi.empty:
            warnings.append(f"{farm_slug}: no NDVI card summaries found")
        else:
            ndvi["farm_slug"] = farm_slug
            ndvi_frames.append(ndvi)
            sources["ndvi"].append(
                _rel(
                    farm_dir
                    / "fields"
                    / "*"
                    / "derived"
                    / "summaries"
                    / "ndvi_card_summary.json",
                    pipeline_root,
                )
            )

    if not boundary_frames:
        raise ValueError(f"{grower_slug}: no boundaries available; cannot build the dashboard")

    boundaries = pd.concat(boundary_frames, ignore_index=True)
    fields = gpd.GeoDataFrame(boundaries, geometry="geometry", crs="EPSG:4326")
    fields["field_id"] = fields["field_id"].astype(str)
    projected = fields.to_crs("EPSG:5070")
    fields["acres"] = (projected.area / 4046.8564224).round(2)
    centroids = fields.to_crs("EPSG:5070").centroid.to_crs("EPSG:4326")
    fields["lon"] = centroids.x
    fields["lat"] = centroids.y

    table = pd.DataFrame(
        {
            "field_id": fields["field_id"].to_numpy(),
            "farm_slug": fields.get("farm_slug", pd.Series("", index=fields.index)).to_numpy(),
            "acres": fields["acres"].to_numpy(),
            "lon": fields["lon"].to_numpy(),
            "lat": fields["lat"].to_numpy(),
        }
    )

    # Soil
    soil_horizons = (
        pd.concat(soil_frames, ignore_index=True) if soil_frames else pd.DataFrame()
    )
    soil_metrics = score_soil(recompute_soil_metrics(soil_horizons))
    table = table.merge(soil_metrics, on="field_id", how="left")

    # CDL and rotation
    cdl_all = pd.concat(cdl_frames, ignore_index=True) if cdl_frames else pd.DataFrame()
    crops = _latest_crop_table(cdl_all)
    table = table.merge(crops, on="field_id", how="left")
    rotation_all = (
        pd.concat(rotation_frames, ignore_index=True) if rotation_frames else pd.DataFrame()
    )
    if not rotation_all.empty:
        rot_cols = [
            c
            for c in (
                "field_id",
                "rotation_sequence",
                "corn_years",
                "soybean_years",
                "crop_diversity",
                "predicted_next_crop",
                "rotation_outlook",
            )
            if c in rotation_all.columns
        ]
        table = table.merge(
            rotation_all[rot_cols].drop_duplicates("field_id"), on="field_id", how="left"
        )
    else:
        table["corn_years"] = np.nan
        table["soybean_years"] = np.nan

    # NDVI
    ndvi_all = pd.concat(ndvi_frames, ignore_index=True) if ndvi_frames else pd.DataFrame()
    if not ndvi_all.empty:
        ndvi_cols = [
            c
            for c in (
                "field_id",
                "ndvi_corn",
                "ndvi_soybean",
                "ndvi_corn_peak",
                "ndvi_soybean_peak",
                "ndvi_corn_years",
                "ndvi_soybean_years",
            )
            if c in ndvi_all.columns
        ]
        table = table.merge(
            ndvi_all[ndvi_cols].drop_duplicates("field_id"), on="field_id", how="left"
        )
        # Rotation history is preferred; fall back to the count of NDVI years
        # only where the rotation table had no value.
        for crop in ("corn", "soybean"):
            target = f"{crop}_years"
            fallback = f"ndvi_{crop}_years"
            if target not in table.columns:
                table[target] = np.nan
            if fallback in table.columns:
                table[target] = table[target].fillna(table[fallback])

    # Within-field variability (raster read; optional)
    variability_rows: list[dict[str, Any]] = []
    if include_variability:
        for row in fields.itertuples(index=False):
            field_id = str(getattr(row, "field_id"))
            farm_slug = str(getattr(row, "farm_slug", ""))
            field_dir = grower_dir / "farms" / farm_slug / "fields" / field_id
            metrics = ndvi_variability(getattr(row, "geometry"), field_dir)
            metrics["field_id"] = field_id
            variability_rows.append(metrics)
    if variability_rows:
        variability = pd.DataFrame(variability_rows)
        table = table.merge(variability, on="field_id", how="left")
    else:
        table["ndvi_cv_pct"] = np.nan
        table["ndvi_pixel_mean"] = np.nan
        table["ndvi_pixels"] = 0

    table = score_canopy(table)
    # Raw concern combines the two gaps, then rescales to the grower's observed
    # range so 100 means "walk this field first" and 0 means "lowest concern
    # here".  The weights and the ordering are unchanged by the rescaling.
    table = score_priority(table)

    # Follow-up flags: descriptive, not prescriptive.
    soil_q25 = table["soil_health"].quantile(0.25)
    cv_q75 = table["ndvi_cv_pct"].quantile(0.75)

    def follow_up(row: pd.Series) -> str:
        flags: list[str] = []
        if _num(row.get("canopy_vigor")) < 40:
            flags.append("low canopy vigor")
        if _num(row.get("soil_health")) < soil_q25:
            flags.append("below-average soil")
        if _num(row.get("ndvi_cv_pct")) >= cv_q75:
            flags.append("uneven canopy")
        drainage = str(row.get("drainage_class") or "")
        if "poor" in drainage.lower():
            flags.append("drainage")
        if not flags:
            return "Routine monitoring"
        return "; ".join(flags).capitalize()

    table["follow_up"] = table.apply(follow_up, axis=1)

    # Weather (farm-level)
    weather_raw = (
        pd.concat(weather_frames, ignore_index=True) if weather_frames else pd.DataFrame()
    )
    daily, monthly, seasonal = load_weather_from_frame(weather_raw)
    curves = cumulative_gdd_curves(daily)

    if seasonal.empty:
        warnings.append("Weather data unavailable; climate section will be empty")
    else:
        latest = seasonal["year"].max()
        latest_row = seasonal[seasonal["year"] == latest].iloc[0]
        if latest_row["n_grids"] > 1:
            warnings.append(
                f"{int(latest_row['n_grids'])} unique NASA POWER grid points were "
                "averaged for farm-level weather"
            )

    table = table.sort_values("field_id").reset_index(drop=True)

    return GrowerData(
        slug=grower_slug,
        display_name=display_name,
        farms=farms,
        fields=fields,
        table=table,
        daily_weather=daily,
        monthly_weather=monthly,
        seasonal_weather=seasonal,
        gdd_curves=curves,
        warnings=warnings,
        sources=sources,
    )


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def load_weather_from_frame(raw: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Same as :func:`load_weather` but accepts an already-loaded frame."""
    if raw.empty or "date" not in raw.columns:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    tmp = raw.copy()
    tmp["date"] = pd.to_datetime(tmp["date"], errors="coerce")
    tmp = tmp.dropna(subset=["date"])
    if tmp.empty:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    # Reuse load_weather via a tiny in-memory handoff: write is avoided, so the
    # logic is duplicated only at the "collapse grids" step.
    for col in ("lat", "lon", "T2M", "T2M_MAX", "T2M_MIN", "PRECTOTCORR"):
        if col in tmp.columns:
            tmp[col] = pd.to_numeric(tmp[col], errors="coerce")
    tmp["field_id"] = tmp["field_id"].astype(str) if "field_id" in tmp else ""
    # NASA POWER is requested per field centroid, but neighbouring fields often
    # resolve to the same grid cell.  Identify shared series by hashing the
    # rounded daily values rather than by lat/lon, then keep one row per grid
    # and date so a crowded corner of the farm cannot dominate the farm mean.
    key_cols = [c for c in ("PRECTOTCORR", "T2M_MAX", "T2M_MIN") if c in tmp.columns]
    tmp["grid_id"] = ""
    if "field_id" in tmp.columns and key_cols:
        for field_id, group in tmp.groupby("field_id", sort=False):
            ordered = group.sort_values("date")
            digest = hashlib.sha1(
                np.round(ordered[key_cols].to_numpy(dtype=float), 4).tobytes()
            ).hexdigest()[:12]
            tmp.loc[group.index, "grid_id"] = digest
    if not tmp["grid_id"].astype(str).str.len().gt(0).any():
        if {"lat", "lon"}.issubset(tmp.columns):
            tmp["grid_id"] = (
                tmp["lat"].round(6).astype(str) + "," + tmp["lon"].round(6).astype(str)
            )
        else:
            tmp["grid_id"] = tmp.get("field_id", "grid")
    tmp = (
        tmp.sort_values(["grid_id", "date"])
        .drop_duplicates(["grid_id", "date"], keep="first")
        .reset_index(drop=True)
    )
    tmp["year"] = tmp["date"].dt.year
    tmp["month"] = tmp["date"].dt.month
    tmp["doy"] = tmp["date"].dt.dayofyear
    tmp["gdd"] = ((tmp["T2M_MAX"] + tmp["T2M_MIN"]) / 2.0 - 10.0).clip(lower=0.0)
    season = tmp[tmp["month"].isin(GROWING_MONTHS)].copy()
    if season.empty:
        return tmp, pd.DataFrame(), pd.DataFrame()
    per_grid_year = (
        season.groupby(["grid_id", "year"])
        .agg(
            precip_mm=("PRECTOTCORR", "sum"),
            gdd=("gdd", "sum"),
            hot32=("T2M_MAX", lambda s: int((s >= 32).sum())),
            hot35=("T2M_MAX", lambda s: int((s >= 35).sum())),
            tmean_c=("T2M", "mean"),
        )
        .reset_index()
    )
    seasonal = (
        per_grid_year.groupby("year")
        .agg(
            precip_mm_mean=("precip_mm", "mean"),
            precip_mm_min=("precip_mm", "min"),
            precip_mm_max=("precip_mm", "max"),
            gdd_mean=("gdd", "mean"),
            hot32_mean=("hot32", "mean"),
            hot35_mean=("hot35", "mean"),
            tmean_c=("tmean_c", "mean"),
            n_grids=("grid_id", "nunique"),
        )
        .reset_index()
        .sort_values("year")
    )
    monthly = (
        season.groupby(["grid_id", "year", "month"])["PRECTOTCORR"]
        .sum()
        .groupby(["year", "month"])
        .mean()
        .reset_index()
        .rename(columns={"PRECTOTCORR": "precip_mm"})
        .sort_values(["year", "month"])
    )
    return tmp, monthly, seasonal


# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------


def _base_layout(height: int = 420, **kwargs: Any) -> dict[str, Any]:
    layout = dict(
        height=height,
        margin=dict(l=72, r=24, t=28, b=56),
        paper_bgcolor=PALETTE["paper"],
        plot_bgcolor=PALETTE["paper"],
        font=dict(family="system-ui, -apple-system, Segoe UI, sans-serif", size=12.5, color=PALETTE["ink"]),
        hoverlabel=dict(bgcolor="#ffffff", bordercolor=PALETTE["line"], font_size=12),
    )
    layout.update(kwargs)
    return layout


def _axis(title: str | None = None, **kwargs: Any) -> dict[str, Any]:
    axis = dict(
        title=title,
        showgrid=True,
        gridcolor="#eef2f7",
        zeroline=False,
        linecolor=PALETTE["line"],
        ticks="outside",
        tickcolor=PALETTE["line"],
    )
    axis.update(kwargs)
    return axis


def fig_field_profile(df: pd.DataFrame) -> go.Figure:
    """Dot plot of soil health, canopy vigor and scouting priority by field."""
    ordered = df.sort_values("scouting_priority", ascending=True).copy()
    fig = go.Figure()
    series = [
        ("soil_health", "Soil health", PALETTE["soil"], "circle"),
        ("canopy_vigor", "Canopy vigor", PALETTE["vigor"], "diamond"),
        ("scouting_priority", "Scouting priority", PALETTE["priority"], "x"),
    ]
    for column, label, color, symbol in series:
        fig.add_trace(
            go.Scatter(
                x=ordered[column],
                y=ordered["field_id"],
                mode="markers",
                name=label,
                marker=dict(color=color, size=11, symbol=symbol, line=dict(width=0)),
                hovertemplate=(
                    f"<b>%{{y}}</b><br>{label}: %{{x:.1f}}/100<extra></extra>"
                ),
            )
        )
    # Connect soil and vigor with a faint line to show the gap.
    for _, row in ordered.iterrows():
        fig.add_shape(
            type="line",
            x0=row["soil_health"],
            x1=row["canopy_vigor"],
            y0=row["field_id"],
            y1=row["field_id"],
            line=dict(color="#cbd5e1", width=1.2),
            layer="below",
        )
    fig.update_layout(
        **_base_layout(
            430,
            margin=dict(l=140, r=28, t=36, b=52),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
            xaxis=_axis("Score (0–100)", range=[0, 100]),
            yaxis=_axis(None, showgrid=False),
        )
    )
    return fig


def fig_soil_vs_vigor(df: pd.DataFrame) -> go.Figure:
    """Exploratory scatter: soil health vs canopy vigor, sized by acres."""
    data = df.dropna(subset=["soil_health", "canopy_vigor"]).copy()
    if data.empty:
        return go.Figure()
    sizes = data["acres"].fillna(data["acres"].median())
    max_size = float(sizes.max()) if len(sizes) else 1.0
    marker_sizes = 12 + 38 * (sizes / max_size if max_size else 0)
    labels = [
        str(row.field_id) if _num(getattr(row, "priority_rank", np.nan)) <= 3 else ""
        for row in data.itertuples(index=False)
    ]
    fig = go.Figure(
        go.Scatter(
            x=data["soil_health"],
            y=data["canopy_vigor"],
            mode="markers+text",
            text=labels,
            textposition="top center",
            textfont=dict(size=9.5, color=PALETTE["muted"]),
            marker=dict(
                size=marker_sizes,
                color=data["scouting_priority"],
                colorscale="OrRd",
                reversescale=False,
                cmin=float(data["scouting_priority"].min()),
                cmax=float(data["scouting_priority"].max()),
                line=dict(color="#ffffff", width=1.2),
                colorbar=dict(title="Scouting<br>priority", thickness=12, len=0.75),
            ),
            customdata=np.stack(
                [
                    data["field_id"],
                    data["acres"].fillna(0),
                    data["current_crop"].fillna("Unknown"),
                    data["scouting_priority"],
                    data["priority_rank"].astype("float"),
                ],
                axis=-1,
            ),
            hovertemplate=(
                "<b>%{customdata[0]}</b><br>"
                "Soil health: %{x:.1f}<br>"
                "Canopy vigor: %{y:.1f}<br>"
                "Scouting priority: %{customdata[3]:.1f} (rank %{customdata[4]:.0f})<br>"
                "%{customdata[2]} · %{customdata[1]:,.0f} ac<extra></extra>"
            ),
        )
    )
    soil_mean = float(data["soil_health"].mean())
    vigor_mean = float(data["canopy_vigor"].mean())
    fig.add_vline(x=soil_mean, line_dash="dot", line_color="#94a3b8", line_width=1)
    fig.add_hline(y=vigor_mean, line_dash="dot", line_color="#94a3b8", line_width=1)
    fig.add_annotation(
        x=soil_mean,
        y=1.0,
        yref="paper",
        text=f"grower mean soil {soil_mean:.0f}",
        showarrow=False,
        font=dict(size=10, color=PALETTE["muted"]),
        yshift=4,
    )
    fig.add_annotation(
        x=1.0,
        xref="paper",
        y=vigor_mean,
        text=f"mean vigor {vigor_mean:.0f}",
        showarrow=False,
        font=dict(size=10, color=PALETTE["muted"]),
        xshift=-4,
        xanchor="right",
    )
    fig.update_layout(
        **_base_layout(
            470,
            margin=dict(l=64, r=28, t=36, b=56),
            xaxis=_axis(
                "Soil health score (0–100)",
                range=list(_padded_range(data["soil_health"], pad=0.10)),
            ),
            yaxis=_axis(
                "Canopy vigor index (0–100)",
                range=[
                    float(data["canopy_vigor"].min()) - 4.0,
                    float(data["canopy_vigor"].max()) + 9.0,
                ],
            ),
            showlegend=False,
        )
    )
    return fig


def fig_variability(df: pd.DataFrame) -> go.Figure:
    """Within-field NDVI coefficient of variation, ranked."""
    data = df.dropna(subset=["ndvi_cv_pct"]).sort_values("ndvi_cv_pct", ascending=True)
    if data.empty:
        return go.Figure()
    fig = go.Figure(
        go.Bar(
            x=data["ndvi_cv_pct"],
            y=data["field_id"],
            orientation="h",
            marker=dict(
                color=data["ndvi_cv_pct"],
                colorscale="Oranges",
                line=dict(color="#ffffff", width=0.5),
            ),
            text=[f"{v:.1f}%" for v in data["ndvi_cv_pct"]],
            textposition="outside",
            cliponaxis=False,
            customdata=np.stack(
                [
                    data["acres"].fillna(0),
                    data["ndvi_pixel_mean"].fillna(np.nan),
                    data["ndvi_pixels"].fillna(0),
                ],
                axis=-1,
            ),
            hovertemplate=(
                "<b>%{y}</b><br>NDVI CV: %{x:.2f}%<br>"
                "Mean NDVI: %{customdata[1]:.3f}<br>"
                "Valid pixels: %{customdata[2]:,.0f}<br>"
                "%{customdata[0]:,.0f} ac<extra></extra>"
            ),
        )
    )
    mean_cv = float(data["ndvi_cv_pct"].mean())
    fig.add_vline(x=mean_cv, line_dash="dash", line_color=PALETTE["muted"], line_width=1)
    fig.add_annotation(
        x=mean_cv,
        y=1.0,
        yref="paper",
        text=f"mean {mean_cv:.1f}%",
        showarrow=False,
        font=dict(size=10, color=PALETTE["muted"]),
        xshift=4,
        xanchor="left",
    )
    fig.update_layout(
        **_base_layout(
            390,
            margin=dict(l=140, r=56, t=28, b=52),
            xaxis=_axis("Coefficient of variation (%)"),
            yaxis=_axis(None, showgrid=False),
            showlegend=False,
        )
    )
    return fig


def _round_coords(obj: Any, ndigits: int = 5) -> Any:
    if isinstance(obj, (list, tuple)):
        return [_round_coords(item, ndigits) for item in obj]
    if isinstance(obj, float):
        return round(obj, ndigits)
    return obj


def build_geojson(gdf: gpd.GeoDataFrame) -> dict[str, Any]:
    features = []
    for row in gdf.to_crs("EPSG:4326").itertuples(index=False):
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        features.append(
            {
                "type": "Feature",
                "properties": {"field_id": str(row.field_id)},
                "geometry": {
                    "type": geom.geom_type,
                    "coordinates": _round_coords(geom.__geo_interface__["coordinates"]),
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


MAP_METRICS: list[tuple[str, str, str]] = [
    ("soil_health", "Soil health", "YlGn"),
    ("canopy_vigor", "Canopy vigor", "YlGnBu"),
    ("scouting_priority", "Scouting priority", "OrRd"),
    ("ndvi_cv_pct", "NDVI variability (CV %)", "Oranges"),
]


def fig_field_map(gdf: gpd.GeoDataFrame, df: pd.DataFrame) -> go.Figure:
    """Choropleth of field boundaries with a metric toggle."""
    geojson = build_geojson(gdf)
    ordered = df.set_index("field_id").reindex([str(f) for f in gdf["field_id"]]).reset_index()
    ordered = ordered.rename(columns={"index": "field_id"})

    hover = []
    for row in ordered.itertuples(index=False):
        crop = getattr(row, "current_crop", None)
        crop_pct = _num(getattr(row, "current_crop_pct", np.nan))
        crop_text = f"{crop} ({crop_pct:.0f}%)" if crop and math.isfinite(crop_pct) else (crop or "Unknown")
        hover.append(
            "<b>{fid}</b><br>"
            "{acres:,.0f} ac · {crop}<br>"
            "Soil health {soil:.0f} · Canopy vigor {vigor:.0f}<br>"
            "Scouting priority {priority:.0f} (rank {rank})<br>"
            "NDVI CV {cv:.1f}%<br>"
            "{soil_name} · {drainage}".format(
                fid=getattr(row, "field_id"),
                acres=_num(getattr(row, "acres", np.nan)),
                crop=crop_text,
                soil=_num(getattr(row, "soil_health", np.nan)),
                vigor=_num(getattr(row, "canopy_vigor", np.nan)),
                priority=_num(getattr(row, "scouting_priority", np.nan)),
                rank=_fmt_int(getattr(row, "priority_rank", np.nan)),
                cv=_num(getattr(row, "ndvi_cv_pct", np.nan)),
                soil_name=getattr(row, "dominant_soil", "—") or "—",
                drainage=getattr(row, "drainage_class", "—") or "—",
            )
        )

    first_metric, first_title, first_scale = MAP_METRICS[0]
    zmin, zmax = _padded_range(ordered[first_metric])
    fig = go.Figure(
        go.Choropleth(
            geojson=geojson,
            locations=ordered["field_id"].astype(str),
            z=pd.to_numeric(ordered[first_metric], errors="coerce"),
            featureidkey="properties.field_id",
            colorscale=first_scale,
            zmin=zmin,
            zmax=zmax,
            marker=dict(line=dict(color="#ffffff", width=1.1)),
            colorbar=dict(
                title=dict(text=first_title, side="top", font=dict(size=10.5)),
                thickness=13,
                len=0.62,
                tickfont=dict(size=10),
            ),
            hovertext=hover,
            hoverinfo="text",
        )
    )

    top_map = (
        ordered.dropna(subset=["lon", "lat", "scouting_priority"])
        .sort_values("scouting_priority", ascending=False)
        .head(3)
        .reset_index(drop=True)
    )
    if not top_map.empty:
        # Numbered markers instead of long field-id labels: compact, legible
        # over any fill colour, and directly matched to the ranked side panel.
        fig.add_trace(
            go.Scattergeo(
                lon=top_map["lon"].astype(float),
                lat=top_map["lat"].astype(float),
                mode="markers+text",
                text=[str(i + 1) for i in range(len(top_map))],
                textposition="middle center",
                textfont=dict(size=9, color="#ffffff", family="system-ui, sans-serif"),
                marker=dict(
                    size=15,
                    color="#111827",
                    symbol="circle",
                    opacity=0.9,
                    line=dict(width=1.4, color="#ffffff"),
                ),
                hoverinfo="skip",
                showlegend=False,
            )
        )

    buttons = []
    for metric, title, scale in MAP_METRICS:
        low, high = _padded_range(ordered[metric])
        buttons.append(
            dict(
                label=title,
                method="restyle",
                args=[
                    {
                        "z": [pd.to_numeric(ordered[metric], errors="coerce")],
                        "zmin": low,
                        "zmax": high,
                        "colorscale": scale,
                        "colorbar.title.text": title,
                    }
                ],
            )
        )

    bounds = gdf.to_crs("EPSG:4326").total_bounds
    xmin, ymin, xmax, ymax = (float(v) for v in bounds)
    pad_x = (xmax - xmin) * 0.12 + 0.002
    pad_y = (ymax - ymin) * 0.12 + 0.002

    fig.update_layout(
        height=620,
        margin=dict(l=0, r=0, t=54, b=0),
        paper_bgcolor=PALETTE["paper"],
        font=dict(family="system-ui, -apple-system, Segoe UI, sans-serif", size=12),
        geo=dict(
            projection_type="mercator",
            showland=True,
            landcolor="#f8fafc",
            showlakes=True,
            lakecolor="#eef2f7",
            showcountries=True,
            countrycolor="#cbd5e1",
            countrywidth=0.6,
            showcoastlines=False,
            lonaxis=dict(
                range=[xmin - pad_x, xmax + pad_x],
                showgrid=True,
                gridcolor="#eef2f7",
                gridwidth=0.6,
            ),
            lataxis=dict(
                range=[ymin - pad_y, ymax + pad_y],
                showgrid=True,
                gridcolor="#eef2f7",
                gridwidth=0.6,
            ),
            bgcolor="#ffffff",
        ),
        updatemenus=[
            dict(
                type="buttons",
                direction="right",
                x=0.01,
                y=1.02,
                xanchor="left",
                yanchor="bottom",
                pad=dict(l=0, r=0, t=0, b=0),
                bgcolor="#ffffff",
                bordercolor="#cbd5e1",
                font=dict(size=11),
                buttons=buttons,
            )
        ],
    )
    return fig


def fig_soil_components(df: pd.DataFrame) -> go.Figure:
    """Stacked bar showing how each soil component contributes to the score."""
    data = df.dropna(subset=["soil_health"]).sort_values("soil_health", ascending=True).copy()
    if data.empty:
        return go.Figure()
    components = [
        ("om_score", SOIL_WEIGHTS["organic_matter"], "Organic matter (40%)", "#2f855a"),
        ("awc_score", SOIL_WEIGHTS["available_water"], "Water capacity (20%)", "#3b82f6"),
        ("ph_score", SOIL_WEIGHTS["ph"], "pH (15%)", "#8b5cf6"),
        ("cec_score", SOIL_WEIGHTS["cec"], "CEC (15%)", "#d97706"),
        ("drain_score", SOIL_WEIGHTS["drainage"], "Drainage (10%)", "#64748b"),
    ]
    fig = go.Figure()
    for column, weight, label, color in components:
        values = data[column] * weight
        fig.add_trace(
            go.Bar(
                x=values,
                y=data["field_id"],
                orientation="h",
                name=label,
                marker=dict(color=color, line=dict(width=0)),
                hovertemplate=(
                    f"<b>%{{y}}</b><br>{label}: %{{x:.1f}} points<extra></extra>"
                ),
            )
        )
    fig.update_layout(
        **_base_layout(
            430,
            barmode="stack",
            margin=dict(l=140, r=48, t=56, b=52),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(size=10.5)),
            xaxis=_axis("Soil health points (stack totals to the score)", range=[0, 100]),
            yaxis=_axis(None, showgrid=False),
        )
    )
    # Total labels
    for _, row in data.iterrows():
        fig.add_annotation(
            x=row["soil_health"],
            y=row["field_id"],
            text=f" {row['soil_health']:.0f}",
            showarrow=False,
            xanchor="left",
            font=dict(size=10.5, color=PALETTE["ink"]),
        )
    return fig


def fig_weather_monthly(monthly: pd.DataFrame) -> go.Figure:
    if monthly.empty:
        return go.Figure()
    years = sorted(monthly["year"].unique())
    pivot = (
        monthly.pivot_table(index="year", columns="month", values="precip_mm", aggfunc="mean")
        .reindex(index=years, columns=list(GROWING_MONTHS))
    )
    z = pivot.to_numpy(dtype=float)
    text = [
        [f"{v:.0f}" if math.isfinite(v) else "" for v in row] for row in np.nan_to_num(z, nan=np.nan)
    ]
    fig = go.Figure(
        go.Heatmap(
            z=z,
            x=[MONTH_LABELS[m] for m in GROWING_MONTHS],
            y=[str(y) for y in years],
            colorscale="Blues",
            text=text,
            texttemplate="%{text}",
            textfont=dict(size=11),
            colorbar=dict(title="mm", thickness=12, len=0.7),
            hovertemplate="<b>%{y} %{x}</b><br>%{z:.0f} mm<extra></extra>",
            xgap=2,
            ygap=2,
        )
    )
    fig.update_layout(
        **_base_layout(
            400,
            margin=dict(l=52, r=24, t=28, b=48),
            xaxis=_axis(None, showgrid=False, side="top"),
            yaxis=_axis(None, showgrid=False, autorange="reversed"),
        )
    )
    return fig


def fig_weather_seasonal(seasonal: pd.DataFrame) -> go.Figure:
    if seasonal.empty:
        return go.Figure()
    years = seasonal["year"].astype(int).astype(str)
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        row_heights=[0.68, 0.32],
        vertical_spacing=0.09,
        specs=[[{"secondary_y": True}], [{}]],
    )
    fig.add_trace(
        go.Bar(
            x=years,
            y=seasonal["precip_mm_mean"],
            name="Rainfall (mm)",
            marker=dict(color="#2563eb", opacity=0.85),
            customdata=np.stack(
                [
                    seasonal["precip_mm_min"],
                    seasonal["precip_mm_max"],
                    seasonal["hot32_mean"],
                    seasonal["hot35_mean"],
                ],
                axis=-1,
            ),
            hovertemplate=(
                "<b>%{x}</b><br>Rainfall: %{y:.0f} mm<br>"
                "Grid range: %{customdata[0]:.0f}–%{customdata[1]:.0f} mm<br>"
                "Days ≥32 °C: %{customdata[2]:.0f}<br>"
                "Days ≥35 °C: %{customdata[3]:.0f}<extra></extra>"
            ),
        ),
        row=1,
        col=1,
        secondary_y=False,
    )
    fig.add_trace(
        go.Scatter(
            x=years,
            y=seasonal["gdd_mean"],
            name="GDD (base 10 °C)",
            mode="lines+markers",
            line=dict(color="#d97706", width=2.6),
            marker=dict(size=7),
            hovertemplate="<b>%{x}</b><br>GDD: %{y:,.0f}<extra></extra>",
        ),
        row=1,
        col=1,
        secondary_y=True,
    )
    fig.add_trace(
        go.Bar(
            x=years,
            y=seasonal["hot32_mean"],
            name="Days ≥32 °C",
            marker=dict(color="#dc2626", opacity=0.55),
            hovertemplate="<b>%{x}</b><br>Days ≥32 °C: %{y:.0f}<extra></extra>",
        ),
        row=2,
        col=1,
    )
    fig.update_layout(
        height=430,
        margin=dict(l=64, r=64, t=58, b=44),
        paper_bgcolor=PALETTE["paper"],
        plot_bgcolor=PALETTE["paper"],
        font=dict(family="system-ui, -apple-system, Segoe UI, sans-serif", size=12.5, color=PALETTE["ink"]),
        hoverlabel=dict(bgcolor="#ffffff", bordercolor=PALETTE["line"], font_size=12),
        barmode="group",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.03,
            xanchor="left",
            x=0,
            font=dict(size=10.5),
        ),
    )
    fig.update_xaxes(showgrid=False, linecolor=PALETTE["line"], ticks="outside", tickcolor=PALETTE["line"])
    fig.update_yaxes(
        title_text="Rainfall (mm)",
        row=1,
        col=1,
        secondary_y=False,
        showgrid=True,
        gridcolor="#eef2f7",
        rangemode="tozero",
    )
    fig.update_yaxes(
        title_text="GDD",
        row=1,
        col=1,
        secondary_y=True,
        showgrid=False,
        rangemode="tozero",
        tickfont=dict(color="#d97706"),
    )
    fig.update_yaxes(
        title_text="Hot days",
        row=2,
        col=1,
        showgrid=True,
        gridcolor="#eef2f7",
        rangemode="tozero",
        tickfont=dict(color="#dc2626"),
    )
    return fig


def fig_gdd_curves(curves: pd.DataFrame) -> go.Figure:
    if curves.empty:
        return go.Figure()
    years = sorted(curves["year"].unique())
    latest = max(years)
    fig = go.Figure()
    for year in years:
        sub = curves[curves["year"] == year]
        is_latest = year == latest
        fig.add_trace(
            go.Scatter(
                x=sub["date"],
                y=sub["cum_gdd"],
                mode="lines",
                name=str(year),
                line=dict(
                    color=PALETTE["amber"] if is_latest else "#94a3b8",
                    width=3.2 if is_latest else 1.4,
                ),
                opacity=1.0 if is_latest else 0.75,
                hovertemplate=f"<b>{year}</b><br>%{{x|%d %b}}<br>Cumulative GDD: %{{y:,.0f}}<extra></extra>",
            )
        )
    fig.update_layout(
        **_base_layout(
            360,
            margin=dict(l=64, r=24, t=56, b=48),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(size=10.5)),
            xaxis=_axis(None, showgrid=False, tickformat="%d %b"),
            yaxis=_axis("Cumulative GDD (base 10 °C)"),
        )
    )
    return fig


# ---------------------------------------------------------------------------
# Decision narrative
# ---------------------------------------------------------------------------


def _priority_reason(row: pd.Series) -> str:
    reasons: list[str] = []
    if _num(row.get("canopy_vigor")) < 40:
        reasons.append("the weakest canopy signal in the grower")
    if _num(row.get("soil_health")) < 65:
        reasons.append("below-average soil condition")
    if _num(row.get("ndvi_cv_pct")) >= 8:
        reasons.append("high within-field NDVI variability")
    drainage = str(row.get("drainage_class") or "").lower()
    if "poor" in drainage:
        reasons.append(f"{drainage} soils")
    if not reasons:
        reasons.append("a combination of moderate soil and canopy scores")
    return ", ".join(reasons[:3])


def decision_summary(data: GrowerData) -> str:
    table = data.table.dropna(subset=["scouting_priority"]).sort_values(
        "scouting_priority", ascending=False
    )
    if table.empty:
        return "No scored fields were available for this grower."

    top = table.head(3)
    top_names = ", ".join(
        f"{row.field_id} ({row.scouting_priority:.0f})" for row in top.itertuples()
    )
    lead = top.iloc[0]
    soil_mean = data.table["soil_health"].mean()
    vigor_mean = data.table["canopy_vigor"].mean()
    acres = data.table["acres"].sum()

    weather = ""
    if not data.seasonal_weather.empty:
        seasonal = data.seasonal_weather.sort_values("year")
        latest = seasonal.iloc[-1]
        mean_precip = seasonal["precip_mm_mean"].mean()
        direction = "above" if latest["precip_mm_mean"] >= mean_precip else "below"
        weather = (
            f" The {int(latest['year'])} growing season recorded "
            f"{latest['precip_mm_mean']:,.0f} mm of rainfall "
            f"({direction} the {int(seasonal['year'].min())}–{int(seasonal['year'].max())} "
            f"mean of {mean_precip:,.0f} mm), {latest['gdd_mean']:,.0f} growing-degree days, "
            f"and {latest['hot32_mean']:.0f} days at or above 32 °C."
        )

    return (
        f"{len(data.table)} fields covering {acres:,.0f} acres were scored. "
        f"The first scouting priorities are {top_names}. "
        f"{lead.field_id} ranks first because of {_priority_reason(lead)}. "
        f"Across the grower, soil health averages {soil_mean:.0f}/100 and canopy vigor "
        f"averages {vigor_mean:.0f}/100.{weather} "
        "The ranking is a triage aid, not a yield forecast: it points to where a "
        "walk or a zone-level sample is most likely to pay off first."
    )


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

_CSS = """
:root {
  --ink:#0f172a; --muted:#64748b; --line:#e2e8f0; --soft:#f8fafc;
  --green:#166534; --green-soft:#dcfce7; --blue:#1d4ed8; --amber:#b45309;
  --red:#b91c1c; --paper:#ffffff;
}
* { box-sizing:border-box; }
html { scroll-behavior:smooth; }
body {
  margin:0; background:#f1f5f9; color:var(--ink);
  font:15px/1.65 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
}
.wrap { max-width:1220px; margin:0 auto; padding:34px 24px 64px; }
.hero {
  background:linear-gradient(135deg,#0f2e1d 0%,#14532d 55%,#166534 100%);
  color:#f0fdf4; border-radius:22px; padding:34px 36px 30px;
  box-shadow:0 18px 40px rgba(15,23,42,.16);
}
.eyebrow { font-size:11.5px; letter-spacing:.16em; text-transform:uppercase; color:#86efac; margin:0 0 10px; font-weight:700; }
.hero h1 { font-size:34px; line-height:1.12; letter-spacing:-.025em; margin:0 0 8px; font-weight:750; }
.hero p.lede { margin:0; color:#bbf7d0; max-width:78ch; font-size:15.5px; }
.pills { display:flex; gap:9px; flex-wrap:wrap; margin-top:20px; }
.pill { border:1px solid rgba(187,247,208,.28); background:rgba(255,255,255,.08); color:#dcfce7; border-radius:999px; padding:5px 12px; font-size:12px; }
.pill b { color:#fff; font-weight:650; }
.kpis { display:grid; grid-template-columns:repeat(6,1fr); gap:13px; margin:20px 0 8px; }
.kpi { background:var(--paper); border:1px solid var(--line); border-radius:16px; padding:16px 16px 13px; box-shadow:0 1px 2px rgba(15,23,42,.04); }
.kpi .label { font-size:10.5px; letter-spacing:.09em; text-transform:uppercase; color:var(--muted); font-weight:700; }
.kpi .value { font-size:26px; line-height:1.15; font-weight:750; letter-spacing:-.02em; margin-top:7px; }
.kpi .sub { font-size:11.5px; color:var(--muted); margin-top:3px; }
.kpi.accent { border-color:#bbf7d0; background:#f0fdf4; }
.kpi.accent .value { color:var(--green); }
.kpi.warn { border-color:#fecaca; background:#fef2f2; }
.kpi.warn .value { color:var(--red); }
.card { background:var(--paper); border:1px solid var(--line); border-radius:18px; padding:24px 24px 18px; margin-top:18px; box-shadow:0 1px 2px rgba(15,23,42,.04); }
.card h2 { font-size:20px; letter-spacing:-.015em; margin:0 0 4px; }
.card .section-kicker { font-size:10.5px; letter-spacing:.13em; text-transform:uppercase; color:var(--green); font-weight:750; margin:0 0 7px; }
.card p.section-lede { color:#475569; margin:0 0 10px; max-width:95ch; }
.grid2 { display:grid; grid-template-columns:1fr 1fr; gap:22px; align-items:start; }
.grid2 > div { min-width:0; }
.map-grid { display:grid; grid-template-columns:minmax(0,1.65fr) minmax(280px,.75fr); gap:22px; align-items:start; }
.map-side { background:var(--soft); border:1px solid var(--line); border-radius:14px; padding:16px 18px; }
.map-side h3 { font-size:12px; letter-spacing:.1em; text-transform:uppercase; color:var(--muted); margin:0 0 8px; }
.map-side .big { font-size:14px; font-weight:700; color:var(--ink); }
.priority-list { list-style:none; padding:0; margin:6px 0 0; }
.priority-list li { border-top:1px solid var(--line); padding:10px 0 8px; }
.priority-list li:first-child { border-top:0; padding-top:0; }
.priority-list .row { display:flex; justify-content:space-between; gap:10px; align-items:baseline; }
.priority-list .score { font-weight:750; color:var(--red); }
.priority-list .num { display:inline-flex; align-items:center; justify-content:center; width:18px; height:18px; margin-right:7px; border-radius:50%; background:#111827; color:#fff; font-size:10px; font-weight:700; vertical-align:1px; }
.priority-list .why { color:var(--muted); font-size:11.5px; margin-top:3px; }
.map-side .hint { font-size:12px; color:var(--muted); margin:12px 0 0; }
.map-side .guide-title { margin-top:16px; }
.score-guide { list-style:none; padding:0; margin:8px 0 0; }
.score-guide li { display:flex; justify-content:space-between; gap:10px; padding:6px 0; border-top:1px solid var(--line); font-size:12px; }
.score-guide li:first-child { border-top:0; }
.score-guide span { font-weight:650; color:var(--ink); }
.score-guide em { font-style:normal; color:var(--muted); text-align:right; }
.plot { width:100%; }
.callout { border-left:4px solid var(--green); background:#f0fdf4; padding:14px 18px; border-radius:0 12px 12px 0; margin:16px 0 0; color:#14532d; }
.callout b { color:#052e16; }
.note { font-size:12.5px; color:var(--muted); margin:8px 0 0; }
.tag { display:inline-block; border-radius:999px; padding:2px 9px; font-size:11px; font-weight:650; white-space:nowrap; }
.tag.high { background:#fee2e2; color:#991b1b; }
.tag.moderate { background:#fef3c7; color:#92400e; }
.tag.low { background:#dcfce7; color:#166534; }
.tag.info { background:#e0e7ff; color:#3730a3; }
.table-wrap { overflow-x:auto; border:1px solid var(--line); border-radius:12px; margin-top:12px; }
table { border-collapse:collapse; width:100%; min-width:0; font-size:11.5px; }
th,td { padding:7px 5px; text-align:right; border-bottom:1px solid var(--line); white-space:nowrap; }
th { background:#f8fafc; color:#475569; font-size:10.5px; letter-spacing:.05em; text-transform:uppercase; position:sticky; top:0; }
td:first-child, th:first-child, td.left, th.left { text-align:left; }
td:last-child, th:last-child { white-space:normal; min-width:150px; max-width:190px; text-align:left; }
tbody tr:hover { background:#f8fafc; }
tfoot td { font-weight:650; background:#f8fafc; }
details { border:1px solid var(--line); border-radius:12px; padding:12px 16px; margin-top:10px; background:#fcfdff; }
details summary { cursor:pointer; font-weight:650; color:#334155; }
details p, details li { color:#475569; font-size:13.5px; }
.formula { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12.5px; background:#f1f5f9; padding:8px 10px; border-radius:8px; color:#334155; display:block; }
.footer { color:var(--muted); font-size:12px; margin-top:26px; text-align:center; }
.legend-note { display:flex; gap:14px; flex-wrap:wrap; font-size:11.5px; color:var(--muted); margin-top:6px; }
.dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:5px; }
@media (max-width:1080px) { .kpis { grid-template-columns:repeat(3,1fr); } .grid2 { grid-template-columns:1fr; } .map-grid { grid-template-columns:1fr; } }
@media (max-width:640px) { .kpis { grid-template-columns:repeat(2,1fr); } .hero h1 { font-size:27px; } .wrap { padding:18px 12px 40px; } .card { padding:18px 14px 12px; } }
@media print { body { background:#fff; } .card, .kpi, .hero { box-shadow:none; } }
"""


def _plot(fig: go.Figure) -> str:
    return fig.to_html(
        full_html=False,
        include_plotlyjs=False,
        config={"displayModeBar": False, "responsive": True},
        default_height="100%",
    )


def _kpi(label: str, value: str, sub: str, css: str = "") -> str:
    return (
        f'<div class="kpi {css}"><div class="label">{html.escape(label)}</div>'
        f'<div class="value">{html.escape(value)}</div>'
        f'<div class="sub">{html.escape(sub)}</div></div>'
    )


def _priority_tag(rank: int, total: int) -> tuple[str, str]:
    if total <= 0:
        return "info", "—"
    share = rank / total
    if share <= 0.3:
        return "high", "Scout first"
    if share <= 0.7:
        return "moderate", "Monitor"
    return "low", "Stable"


def _map_location(fields: gpd.GeoDataFrame) -> str:
    """Human-readable county/state label for the map panel."""
    state_names = {"19": "Iowa", "17": "Illinois", "31": "Nebraska"}
    county = ""
    for col in ("county_name", "county"):
        if col in fields.columns:
            values = fields[col].dropna().astype(str)
            values = values[values.str.strip().ne("")]
            if not values.empty:
                county = values.iloc[0].strip()
                break
    state = ""
    if "state" in fields.columns:
        values = fields["state"].dropna().astype(str)
        values = values[values.str.strip().ne("")]
        if not values.empty:
            state = values.iloc[0].strip()
    if not state and "state_fips" in fields.columns:
        values = fields["state_fips"].dropna().astype(str)
        if not values.empty:
            state = state_names.get(values.iloc[0].zfill(2), "")
    # Normalise two-letter abbreviations so every grower reads the same way.
    abbreviations = {
        "IA": "Iowa",
        "IL": "Illinois",
        "NE": "Nebraska",
        "MN": "Minnesota",
        "MO": "Missouri",
        "KS": "Kansas",
        "SD": "South Dakota",
        "WI": "Wisconsin",
    }
    state = abbreviations.get(state.upper(), state)
    parts = []
    if county:
        label = county if re.search(r"\b(county|parish|borough)\b", county, re.I) else f"{county} County"
        parts.append(label)
    if state:
        parts.append(state)
    return ", ".join(parts) if parts else "Grower extent"


def _table_html(df: pd.DataFrame) -> str:
    total = len(df)
    rows = []
    for row in df.sort_values("scouting_priority", ascending=False).itertuples(index=False):
        rank = int(row.priority_rank) if math.isfinite(_num(row.priority_rank)) else 0
        css, label = _priority_tag(rank, total)
        rows.append(
            "<tr>"
            f"<td>{rank}</td>"
            f'<td class="left"><b>{html.escape(str(row.field_id))}</b></td>'
            f"<td>{_fmt(row.acres, 0)}</td>"
            f'<td class="left">{html.escape(str(getattr(row, "current_crop", "—") or "—"))}</td>'
            f"<td>{_fmt(getattr(row, 'corn_years', np.nan), 0)} / {_fmt(getattr(row, 'soybean_years', np.nan), 0)}</td>"
            f'<td class="left">{html.escape(str(getattr(row, "drainage_class", "—") or "—"))}</td>'
            f"<td>{_fmt(getattr(row, 'om_pct', np.nan), 1)}</td>"
            f"<td>{_fmt(getattr(row, 'awc_in', np.nan), 1)}</td>"
            f"<td>{_fmt(getattr(row, 'ph', np.nan), 1)}</td>"
            f"<td>{_fmt(getattr(row, 'cec', np.nan), 0)}</td>"
            f"<td><b>{_fmt(getattr(row, 'soil_health', np.nan), 0)}</b></td>"
            f"<td><b>{_fmt(getattr(row, 'canopy_vigor', np.nan), 0)}</b></td>"
            f"<td>{_fmt(getattr(row, 'ndvi_cv_pct', np.nan), 1)}</td>"
            f"<td><b>{_fmt(getattr(row, 'scouting_priority', np.nan), 0)}</b></td>"
            f'<td class="left"><span class="tag {css}">{label}</span> {html.escape(str(getattr(row, "follow_up", "")))}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        "<th>Rank</th><th class='left'>Field</th><th>Acres</th><th class='left'>2025 crop</th>"
        "<th>Corn / soy yrs</th><th class='left'>Drainage</th>"
        "<th>OM %</th><th>AWC in</th><th>pH</th><th>CEC</th>"
        "<th>Soil health</th><th>Canopy vigor</th><th>NDVI CV %</th><th>Priority</th>"
        "<th class='left'>Follow-up</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
    )


def render_dashboard(data: GrowerData, generated_at: str | None = None) -> str:
    """Render the complete single-file dashboard HTML."""
    generated_at = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    table = data.table.copy()
    scored = table.dropna(subset=["soil_health", "canopy_vigor"])

    total_acres = table["acres"].sum()
    avg_soil = scored["soil_health"].mean()
    avg_vigor = scored["canopy_vigor"].mean()
    latest_weather = (
        data.seasonal_weather.sort_values("year").iloc[-1]
        if not data.seasonal_weather.empty
        else None
    )
    high_priority = 0
    if not scored.empty:
        cutoff = max(1, int(round(len(scored) * 0.3)))
        high_priority = int(cutoff)

    farm_names = ", ".join(f["display_name"] for f in data.farms)
    warnings_html = ""
    if data.warnings:
        items = "".join(f"<li>{html.escape(w)}</li>" for w in data.warnings)
        warnings_html = f'<details><summary>Data notes ({len(data.warnings)})</summary><ul>{items}</ul></details>'

    kpis = "".join(
        [
            _kpi("Fields", f"{len(table):,}", f"across {len(data.farms)} farm{'s' if len(data.farms) != 1 else ''}"),
            _kpi("Total acres", f"{total_acres:,.0f}", "recomputed in EPSG:5070"),
            _kpi("Avg soil health", f"{_fmt(avg_soil, 0)}/100", "SSURGO 0–30 cm + 0–100 cm AWC", "accent"),
            _kpi("Avg canopy vigor", f"{_fmt(avg_vigor, 0)}/100", "crop-adjusted multi-year NDVI"),
            _kpi(
                f"{int(latest_weather['year']) if latest_weather is not None else 'Latest'} season rain",
                f"{_fmt(latest_weather['precip_mm_mean'], 0) if latest_weather is not None else '—'} mm",
                "Apr–Sep NASA POWER grid",
            ),
            _kpi("Scout-first fields", str(high_priority), "top 30% by priority", "warn" if high_priority else ""),
        ]
    )

    map_fig = fig_field_map(data.fields, table)
    profile_fig = fig_field_profile(table)
    scatter_fig = fig_soil_vs_vigor(table)
    variable_fig = fig_variability(table)
    soil_fig = fig_soil_components(table)
    monthly_fig = fig_weather_monthly(data.monthly_weather)
    seasonal_fig = fig_weather_seasonal(data.seasonal_weather)
    gdd_fig = fig_gdd_curves(data.gdd_curves)

    map_top = (
        table.dropna(subset=["scouting_priority"])
        .sort_values("scouting_priority", ascending=False)
        .head(3)
    )
    map_side_items = "".join(
        f'<li><div class="row"><span class="big"><span class="num">{int(row.priority_rank)}</span>'
        f'{html.escape(str(row.field_id))}</span>'
        f'<span class="score">{_fmt(row.scouting_priority, 0)}/100</span></div>'
        f'<div class="why">{html.escape(str(row.follow_up))}</div></li>'
        for row in map_top.itertuples(index=False)
    )
    map_location = _map_location(data.fields)

    sources_rows = "".join(
        f"<li><b>{html.escape(key)}</b>: "
        + (", ".join(f"<code>{html.escape(v)}</code>" for v in values) if values else "—")
        + "</li>"
        for key, values in data.sources.items()
    )

    latest_year = int(latest_weather["year"]) if latest_weather is not None else None
    weather_note = (
        f"NASA POWER is a gridded product, not an on-farm rain gauge. "
        f"{int(latest_weather['n_grids'])} unique grid point(s) were averaged to a farm-level series "
        f"for {latest_year}." if latest_weather is not None else "Weather data were not available."
    )

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(data.display_name)} — Row Crop Intelligence</title>
<script src="https://cdn.plot.ly/plotly-{PLOTLY_JS_VERSION}.min.js" charset="utf-8"></script>
<style>{_CSS}</style>
</head>
<body>
<div class="wrap">

  <header class="hero">
    <p class="eyebrow">Row Crop Intelligence · Grower dashboard</p>
    <h1>{html.escape(data.display_name)}: which fields need attention first?</h1>
    <p class="lede">A field-level decision aid that combines SSURGO soil condition, crop-adjusted
    canopy vigor, within-field NDVI variability and farm-grid climate context. The ranking is
    designed to start a conversation, not to replace a scouting walk.</p>
    <div class="pills">
      <span class="pill"><b>{len(table)}</b> fields</span>
      <span class="pill"><b>{total_acres:,.0f}</b> acres</span>
      <span class="pill"><b>{html.escape(farm_names)}</b></span>
      <span class="pill">Window <b>2021–2025</b></span>
      <span class="pill">Generated <b>{html.escape(generated_at)}</b></span>
    </div>
  </header>

  <section class="kpis">{kpis}</section>

  <div class="callout"><b>What the ranking says.</b> {html.escape(decision_summary(data))}</div>

  <section class="card">
    <p class="section-kicker">01 · Field performance</p>
    <h2>Soil condition and canopy vigor do not always move together</h2>
    <p class="section-lede">Each dot is a field. The ranking chart shows soil health, canopy vigor and
    the resulting scouting priority on the same 0–100 axis; the scatter shows whether strong soils
    are actually carrying strong canopies. Bubble size is acreage.</p>
    <div class="grid2">
      <div class="plot">{_plot(profile_fig)}</div>
      <div class="plot">{_plot(scatter_fig)}</div>
    </div>
  </section>

  <section class="card">
    <p class="section-kicker">02 · Field variability</p>
    <h2>Within-field NDVI variability</h2>
    <p class="section-lede">A field can look average and still be uneven. This chart ranks the
    coefficient of variation of valid NDVI pixels inside each boundary in the latest annual
    composite. Taller bars mean more spatial variation and a stronger case for zone-level scouting.</p>
    <div class="plot">{_plot(variable_fig)}</div>
    <p class="note">CV is computed from the latest <code>ndvi_year_*_composite.tif</code> after
    masking to the field boundary and dropping nodata and out-of-range values. It is a spatial
    statistic, not a temporal one.</p>
  </section>

  <section class="card">
    <p class="section-kicker">03 · Geospatial analysis</p>
    <h2>Field map with metric toggle</h2>
    <p class="section-lede">Use the buttons above the map to recolour the same field boundaries by
    soil health, canopy vigor, scouting priority or NDVI variability. Hover any field for acreage,
    crop, soil series, drainage and all four scores. The colour scale spans the observed range for
    the selected metric so small differences remain visible.</p>
    <div class="map-grid">
      <div class="plot">{_plot(map_fig)}</div>
      <aside class="map-side">
        <h3>First three to walk</h3>
        <ol class="priority-list">{map_side_items}</ol>
        <h3 class="guide-title">Reading the scores</h3>
        <ul class="score-guide">
          <li><span>Soil health</span><em>higher is better · 0–100</em></li>
          <li><span>Canopy vigor</span><em>higher is better · crop-adjusted</em></li>
          <li><span>NDVI CV</span><em>lower is more uniform</em></li>
          <li><span>Scouting priority</span><em>higher = walk first · 0–100</em></li>
        </ul>
        <p class="hint"><b>{html.escape(map_location)}</b> · boundaries in EPSG:4326, acreage in
        EPSG:5070. Hover any field for crop, soil series, drainage and all four scores.</p>
      </aside>
    </div>
    <p class="note">Boundaries are the pipeline's own field polygons in EPSG:4326; acreage is
    recomputed in EPSG:5070. The map is drawn by Plotly from that GeoJSON, so it needs no tile
    server or API key and works offline once the page has loaded.</p>
  </section>

  <section class="card">
    <p class="section-kicker">04 · Weather and climate</p>
    <h2>{latest_year if latest_year else 'Growing-season'} context: water, heat and growing degree days</h2>
    <p class="section-lede">Weather is a farm-level signal, not a per-field one. The monthly heatmap
    shows April–September rainfall; the seasonal panel compares rainfall with growing degree days
    and hot days; the curves show how each season accumulated GDD.</p>
    <div class="grid2">
      <div class="plot">{_plot(monthly_fig)}</div>
      <div class="plot">{_plot(seasonal_fig)}</div>
    </div>
    <div class="plot">{_plot(gdd_fig)}</div>
    <p class="note">{html.escape(weather_note)} GDD uses base 10 °C and the
    average of daily maximum and minimum temperature.</p>
  </section>

  <section class="card">
    <p class="section-kicker">05 · Soil health and sustainability</p>
    <h2>How the Soil Health Score is built</h2>
    <p class="section-lede">The score is a transparent weighted index, not a lab test. Organic matter
    carries the most weight because it drives structure, biology and water holding; available water,
    pH, CEC and drainage complete the picture. The stacked bars show the points each component adds.</p>
    <div class="plot">{_plot(soil_fig)}</div>
    <div class="legend-note">
      <span><span class="dot" style="background:#2f855a"></span>Organic matter 40%</span>
      <span><span class="dot" style="background:#3b82f6"></span>Water capacity 20%</span>
      <span><span class="dot" style="background:#8b5cf6"></span>pH 15%</span>
      <span><span class="dot" style="background:#d97706"></span>CEC 15%</span>
      <span><span class="dot" style="background:#64748b"></span>Drainage 10%</span>
    </div>
    <p class="note">Topsoil properties are weighted by horizon thickness inside 0–30 cm and by
    component percentage. AWC is the component-weighted volumetric water capacity over 0–100 cm,
    converted to inches. The pipeline's legacy <code>total_aws_inches</code> sums raw AWC values and
    is intentionally not used here.</p>
  </section>

  <section class="card">
    <p class="section-kicker">06 · Field intelligence table</p>
    <h2>One row per field, sorted by scouting priority</h2>
    <p class="section-lede">The table keeps the raw soil properties next to the derived scores so the
    ranking can be audited. “Corn / soy yrs” is the count of each crop in the 2021–2025 CDL history.
    Follow-up labels are descriptive prompts, not recommendations.</p>
    {_table_html(table)}
  </section>

  <section class="card">
    <p class="section-kicker">07 · Methods, sources and caveats</p>
    <h2>What the numbers mean and where they come from</h2>
    <details open>
      <summary>Metric definitions</summary>
      <ul>
        <li><b>Soil Health Score.</b> {html.escape(METRIC_DEFINITIONS['soil_health'])}</li>
        <li><b>Canopy Vigor Index.</b> {html.escape(METRIC_DEFINITIONS['canopy_vigor'])}</li>
        <li><b>Scouting Priority.</b> {html.escape(METRIC_DEFINITIONS['scouting_priority'])}</li>
        <li><b>NDVI variability.</b> {html.escape(METRIC_DEFINITIONS['ndvi_cv_pct'])}</li>
      </ul>
      <p class="formula">soil_health = 0.40·OM + 0.20·AWC + 0.15·pH + 0.15·CEC + 0.10·drainage</p>
      <p class="formula">canopy_vigor = clip(50 + 15·z_crop_NDVI, 0, 100)</p>
      <p class="formula">scouting_priority = rescale_to_grower(0.5·(100 − soil_health) + 0.5·(100 − canopy_vigor))</p>
    </details>
    <details>
      <summary>Benchmarks used for component scores</summary>
      <ul>
        <li>Organic matter: 0 % → 0, 5 % → 100 (capped above 5 %).</li>
        <li>Available water (0–100 cm): 3 in → 0, 9 in → 100.</li>
        <li>pH: full score between 6.0 and 7.0, then 25 points lost per pH unit outside the band.</li>
        <li>CEC: 5 → 0, 30 meq/100 g → 100.</li>
        <li>Drainage: well 100, moderately well 85, somewhat poorly 65, poorly 45, very poorly 25;
        mixed map units use the thickness-weighted mean.</li>
      </ul>
    </details>
    <details>
      <summary>Sources read from the runtime</summary>
      <ul>{sources_rows}</ul>
    </details>
    <details>
      <summary>Limits and honest caveats</summary>
      <ul>
        <li>Ten fields per grower is a small sample; the ranking is descriptive, not causal or predictive.</li>
        <li>SSURGO is a soil survey, not a laboratory sample. Map-unit composition varies within a field.</li>
        <li>NDVI card summaries are multi-year crop averages, not yield. Cloud gaps and scene timing affect them.</li>
        <li>NASA POWER is a coarse grid product; it cannot represent a single field's microclimate.</li>
        <li>Soil health and canopy vigor are only weakly correlated in these demo data. The priority
        score is a scouting trigger, not a diagnosis.</li>
        <li>Component benchmarks are agronomic rules of thumb chosen for transparency; changing them
        changes the absolute scores, though usually not the within-grower ranking.</li>
      </ul>
    </details>
    {warnings_html}
  </section>

  <p class="footer">Generated by <code>eda-grower-intelligence-dashboard</code> from
  <code>$DATA_PIPELINE_DATA_ROOT/data-pipeline/growers/{html.escape(data.slug)}</code>.
  Plotly renders from a CDN; open the file with an internet connection for the charts.</p>
</div>
</body>
</html>"""
    return html_doc


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def write_outputs(
    data: GrowerData,
    out_dir: Path,
    *,
    generated_at: str | None = None,
) -> dict[str, Path]:
    """Write dashboard HTML, CSVs and manifest. Returns the artifact paths."""
    out_dir = Path(out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = _slugify(data.slug)
    generated_at = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    html_path = out_dir / f"{slug}-dashboard.html"
    fields_path = out_dir / f"{slug}-field-intelligence.csv"
    monthly_path = out_dir / f"{slug}-monthly-weather.csv"
    seasonal_path = out_dir / f"{slug}-seasonal-weather.csv"
    manifest_path = out_dir / f"{slug}-manifest.json"

    html_path.write_text(render_dashboard(data, generated_at=generated_at), encoding="utf-8")

    field_cols = [
        c
        for c in (
            "field_id",
            "farm_slug",
            "acres",
            "lon",
            "lat",
            "current_crop",
            "current_crop_pct",
            "rotation_sequence",
            "corn_years",
            "soybean_years",
            "dominant_soil",
            "drainage_class",
            "om_pct",
            "awc_in",
            "ph",
            "cec",
            "clay_pct",
            "sand_pct",
            "silt_pct",
            "om_score",
            "awc_score",
            "ph_score",
            "cec_score",
            "drain_score",
            "soil_health",
            "soil_vulnerability",
            "ndvi_corn",
            "ndvi_soybean",
            "ndvi_mean",
            "canopy_z",
            "canopy_vigor",
            "vigor_gap",
            "ndvi_cv_pct",
            "ndvi_pixel_mean",
            "ndvi_pixels",
            "scouting_priority",
            "priority_raw",
            "priority_rank",
            "follow_up",
        )
        if c in data.table.columns
    ]
    data.table[field_cols].to_csv(fields_path, index=False)
    data.monthly_weather.to_csv(monthly_path, index=False)
    data.seasonal_weather.to_csv(seasonal_path, index=False)

    manifest = {
        "generated_at": generated_at,
        "grower": data.slug,
        "display_name": data.display_name,
        "farms": data.farms,
        "n_fields": int(len(data.table)),
        "total_acres": round(float(data.table["acres"].sum()), 2),
        "metrics": METRIC_DEFINITIONS,
        "soil_weights": SOIL_WEIGHTS,
        "benchmarks": {k: list(v) for k, v in BENCHMARKS.items()},
        "ph_optimum": list(PH_OPTIMUM),
        "sources": data.sources,
        "warnings": data.warnings,
        "outputs": {
            "dashboard": html_path.name,
            "field_intelligence": fields_path.name,
            "monthly_weather": monthly_path.name,
            "seasonal_weather": seasonal_path.name,
        },
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    return {
        "dashboard": html_path,
        "field_intelligence": fields_path,
        "monthly_weather": monthly_path,
        "seasonal_weather": seasonal_path,
        "manifest": manifest_path,
    }


def build_grower_dashboard(
    grower_slug: str,
    *,
    pipeline_root: str | Path | None = None,
    data_root: str | Path | None = None,
    out_dir: str | Path | None = None,
    include_variability: bool = True,
) -> dict[str, Path]:
    """Convenience one-call entry point used by the CLI and other skills."""
    root = resolve_data_pipeline_root(pipeline_root, data_root=data_root)
    output = Path(out_dir).expanduser() if out_dir else root / "eda" / "assignment-4"
    data = load_grower(root, grower_slug, include_variability=include_variability)
    return write_outputs(data, output)


# ---------------------------------------------------------------------------
# Cross-grower index
# ---------------------------------------------------------------------------


def render_index(manifests: Sequence[dict[str, Any]], generated_at: str | None = None) -> str:
    """Small landing page linking the per-grower dashboards."""
    generated_at = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    cards = []
    for manifest in manifests:
        slug = manifest["grower"]
        featured = slug.startswith("ia-")
        badge = '<span class="tag info">Featured example</span>' if featured else ""
        cards.append(
            f'<a class="card-link" href="{html.escape(manifest["outputs"]["dashboard"])}">'
            f'<div class="mini {("featured" if featured else "")}">'
            f'<div class="mini-top"><span class="slug">{html.escape(slug)}</span>{badge}</div>'
            f'<h2>{html.escape(manifest["display_name"])}</h2>'
            f'<div class="mini-kpis">'
            f'<span><b>{manifest["n_fields"]}</b> fields</span>'
            f'<span><b>{manifest["total_acres"]:,.0f}</b> acres</span>'
            f'<span><b>{html.escape(manifest["farms"][0]["display_name"])}</b></span>'
            f'</div>'
            f'<p>Open the grower dashboard →</p>'
            f'</div></a>'
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Row Crop Intelligence — Grower dashboards</title>
<style>
body {{ margin:0; background:#f1f5f9; color:#0f172a; font:15px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif; }}
.wrap {{ max-width:1080px; margin:0 auto; padding:48px 24px 64px; }}
.eyebrow {{ font-size:11.5px; letter-spacing:.16em; text-transform:uppercase; color:#166534; font-weight:750; }}
h1 {{ font-size:34px; letter-spacing:-.025em; margin:8px 0 8px; }}
.lede {{ color:#475569; max-width:75ch; margin:0 0 28px; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:16px; }}
.card-link {{ text-decoration:none; color:inherit; }}
.mini {{ background:#fff; border:1px solid #e2e8f0; border-radius:18px; padding:20px; height:100%; transition:transform .15s ease, box-shadow .15s ease; }}
.mini:hover {{ transform:translateY(-2px); box-shadow:0 12px 26px rgba(15,23,42,.09); }}
.mini.featured {{ border-color:#86efac; background:linear-gradient(180deg,#f0fdf4,#fff); }}
.mini-top {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
.slug {{ font-size:11px; letter-spacing:.08em; text-transform:uppercase; color:#64748b; font-weight:700; }}
.mini h2 {{ font-size:19px; margin:10px 0 12px; letter-spacing:-.01em; }}
.mini-kpis {{ display:flex; gap:12px; flex-wrap:wrap; font-size:12px; color:#64748b; }}
.mini-kpis b {{ color:#0f172a; }}
.mini p {{ margin:16px 0 0; color:#166534; font-weight:650; font-size:13px; }}
.tag {{ display:inline-block; border-radius:999px; padding:2px 9px; font-size:10.5px; font-weight:650; }}
.tag.info {{ background:#e0e7ff; color:#3730a3; }}
.footer {{ margin-top:30px; color:#64748b; font-size:12px; }}
</style></head><body><div class="wrap">
<p class="eyebrow">Row Crop Intelligence · Assignment 4</p>
<h1>Grower field intelligence dashboards</h1>
<p class="lede">One dashboard per demo grower. Every dashboard covers all fields for that grower,
combines SSURGO soil condition, crop-adjusted NDVI, within-field variability and farm-grid climate,
and ranks fields by scouting priority.</p>
<div class="grid">{''.join(cards)}</div>
<p class="footer">Generated {html.escape(generated_at)}. Iowa is the featured portfolio example;
Illinois and Nebraska are included to show the skill generalises across growers.</p>
</div></body></html>"""


def write_index(manifests: Sequence[dict[str, Any]], out_dir: Path) -> Path:
    out_dir = Path(out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "index.html"
    path.write_text(render_index(manifests), encoding="utf-8")
    return path
