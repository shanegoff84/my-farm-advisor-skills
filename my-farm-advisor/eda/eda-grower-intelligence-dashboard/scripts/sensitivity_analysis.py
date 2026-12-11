#!/usr/bin/env python3
# pyright: reportMissingImports=false
"""Sensitivity and stability evidence for the grower scouting ranking.

The dashboard's scouting priority is a decision aid, so it is fair to ask how
much the ranking depends on the chosen weights and on a single field's NDVI
value.  This script answers that with four checks and writes a JSON summary and
a two-panel PNG:

1. soil-component weight scenarios (equal, organic-heavy, water-heavy, pH/CEC-heavy)
2. soil-vs-vigor priority weight scenarios (70/30, 30/70, soil-only, vigor-only)
3. Monte Carlo input perturbation (soil and vigor noise, 500 draws)
4. leave-one-field-out re-standardisation of the crop-adjusted NDVI vigor

It is deliberately separate from the dashboard build so the shipped HTML does
not change when the evidence is regenerated.

Examples
--------
    export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
    python scripts/sensitivity_analysis.py --grower ia-demo-grower
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.stats import spearmanr

_SCRIPTS = Path(__file__).resolve().parent
_SRC = _SCRIPTS.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from grower_dashboard import (  # noqa: E402
    SOIL_WEIGHTS,
    load_grower,
    resolve_data_pipeline_root,
)

COMPONENT_COLUMNS = {
    "organic_matter": "om_score",
    "available_water": "awc_score",
    "ph": "ph_score",
    "cec": "cec_score",
    "drainage": "drain_score",
}

SOIL_SCENARIOS: dict[str, dict[str, float]] = {
    "baseline": dict(SOIL_WEIGHTS),
    "equal": {
        "organic_matter": 0.20,
        "available_water": 0.20,
        "ph": 0.20,
        "cec": 0.20,
        "drainage": 0.20,
    },
    "organic_heavy": {
        "organic_matter": 0.60,
        "available_water": 0.15,
        "ph": 0.10,
        "cec": 0.10,
        "drainage": 0.05,
    },
    "water_heavy": {
        "organic_matter": 0.25,
        "available_water": 0.45,
        "ph": 0.10,
        "cec": 0.10,
        "drainage": 0.10,
    },
    "ph_cec_heavy": {
        "organic_matter": 0.25,
        "available_water": 0.15,
        "ph": 0.25,
        "cec": 0.25,
        "drainage": 0.10,
    },
}

PRIORITY_SCENARIOS: dict[str, tuple[float, float]] = {
    "baseline": (0.50, 0.50),
    "soil_heavy": (0.70, 0.30),
    "vigor_heavy": (0.30, 0.70),
    "soil_only": (1.00, 0.00),
    "vigor_only": (0.00, 1.00),
}

COLORS = {
    "soil": "#166534",
    "priority": "#b45309",
    "accent": "#b91c1c",
    "muted": "#64748b",
    "bar": "#94a3b8",
}


def _finite(value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float("nan")
    return out if math.isfinite(out) else float("nan")


def _soil_score(df: pd.DataFrame, weights: dict[str, float]) -> pd.Series:
    total = pd.Series(0.0, index=df.index)
    for key, weight in weights.items():
        column = COMPONENT_COLUMNS[key]
        total = total + weight * pd.to_numeric(df[column], errors="coerce")
    return total


def _priority(df: pd.DataFrame, soil: pd.Series, vigor: pd.Series, soil_w: float) -> pd.Series:
    vigor_w = 1.0 - soil_w
    raw = soil_w * (100.0 - soil) + vigor_w * (100.0 - vigor)
    low, high = float(raw.min()), float(raw.max())
    if not math.isfinite(high - low) or high == low:
        return pd.Series(50.0, index=df.index)
    return (raw - low) / (high - low) * 100.0


def _rank(scores: pd.Series) -> pd.Series:
    return scores.rank(ascending=False, method="min")


def _compare(
    df: pd.DataFrame, baseline: pd.Series, variant: pd.Series, top_n: int = 3
) -> dict[str, Any]:
    mask = baseline.notna() & variant.notna()
    base_scores = baseline[mask]
    var_scores = variant[mask]
    rho = (
        float(spearmanr(base_scores, var_scores).statistic)
        if mask.sum() > 1
        else float("nan")
    )
    base_rank = _rank(base_scores)
    var_rank = _rank(var_scores)
    shift = (var_rank - base_rank).abs()
    base_top = set(base_scores.nlargest(min(top_n, len(base_scores))).index)
    var_top = set(var_scores.nlargest(min(top_n, len(var_scores))).index)
    return {
        "spearman": round(rho, 4) if math.isfinite(rho) else None,
        "top3_overlap": len(base_top & var_top),
        "top3_retained": sorted(base_top & var_top),
        "max_rank_shift": int(shift.max()) if len(shift) else 0,
    }


def soil_weight_analysis(df: pd.DataFrame, baseline_priority: pd.Series, top_n: int) -> list[dict[str, Any]]:
    rows = []
    for name, weights in SOIL_SCENARIOS.items():
        soil = _soil_score(df, weights)
        priority = _priority(df, soil, df["canopy_vigor"], 0.50)
        record = {
            "scenario": name,
            "weights": weights,
            "priority": priority,
            **priority_compare(df, baseline_priority, priority, top_n),
        }
        rows.append(record)
    return rows


def priority_weight_analysis(
    df: pd.DataFrame, baseline_priority: pd.Series, top_n: int
) -> list[dict[str, Any]]:
    rows = []
    for name, (soil_w, vigor_w) in PRIORITY_SCENARIOS.items():
        priority = _priority(df, df["soil_health"], df["canopy_vigor"], soil_w)
        record = {
            "scenario": name,
            "soil_weight": soil_w,
            "vigor_weight": vigor_w,
            "priority": priority,
            **priority_compare(df, baseline_priority, priority, top_n),
        }
        rows.append(record)
    return rows


def priority_compare(
    df: pd.DataFrame, baseline_priority: pd.Series, priority: pd.Series, top_n: int
) -> dict[str, Any]:
    base = pd.Series(baseline_priority.to_numpy(), index=df.index)
    result = _compare(df, base, priority, top_n)
    result["top3_retained"] = [
        str(df.loc[idx, "field_id"]) for idx in result["top3_retained"]
    ]
    return result


def monte_carlo(
    df: pd.DataFrame,
    baseline_priority: pd.Series,
    draws: int = 500,
    seed: int = 42,
    top_n: int = 3,
) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    n = len(df)
    baseline_rank = _rank(baseline_priority)
    base_top = set(baseline_priority.nlargest(min(top_n, n)).index)
    counts = pd.Series(0, index=df.index, dtype=int)
    exact = 0
    rhos: list[float] = []
    shifts: list[int] = []

    soil = df["soil_health"].to_numpy(dtype=float)
    vigor = df["canopy_vigor"].to_numpy(dtype=float)
    for _ in range(draws):
        perturbed_soil = np.clip(soil + rng.normal(0.0, 2.0, n), 0.0, 100.0)
        perturbed_vigor = np.clip(vigor + rng.normal(0.0, 3.0, n), 0.0, 100.0)
        variant = _priority(df, pd.Series(perturbed_soil, index=df.index), pd.Series(perturbed_vigor, index=df.index), 0.50)
        rank = _rank(variant)
        top = set(variant.nlargest(min(top_n, n)).index)
        for idx in top:
            counts.loc[idx] += 1
        if top == base_top:
            exact += 1
        rho = spearmanr(baseline_priority, variant).statistic
        if math.isfinite(rho):
            rhos.append(float(rho))
        shifts.append(int((rank - baseline_rank).abs().max()))

    return {
        "draws": draws,
        "seed": seed,
        "soil_noise_sd": 2.0,
        "vigor_noise_sd": 3.0,
        "top3_exact_retention": round(exact / draws, 4),
        "top3_frequency": {
            str(df.loc[idx, "field_id"]): round(counts.loc[idx] / draws, 4)
            for idx in df.sort_values("field_id").index
        },
        "spearman_mean": round(float(np.mean(rhos)), 4) if rhos else None,
        "spearman_min": round(float(np.min(rhos)), 4) if rhos else None,
        "max_rank_shift_p95": int(np.percentile(shifts, 95)) if shifts else 0,
    }


def _canopy_from(df: pd.DataFrame) -> pd.Series:
    """Recompute the crop-adjusted canopy vigor on a field subset."""
    out = df.copy()
    out["canopy_z"] = np.nan
    for column in ("ndvi_corn", "ndvi_soybean"):
        if column not in out.columns:
            continue
        values = pd.to_numeric(out[column], errors="coerce")
        std = values.std(ddof=1)
        if not math.isfinite(std) or std == 0:
            continue
        out[f"{column}_z"] = (values - values.mean()) / std
    z_cols = [c for c in ("ndvi_corn_z", "ndvi_soybean_z") if c in out.columns]
    if z_cols:
        out["canopy_z"] = out[z_cols].mean(axis=1, skipna=True)
    return (50.0 + 15.0 * out["canopy_z"]).clip(0.0, 100.0)


def jackknife_vigor(
    df: pd.DataFrame, baseline_priority: pd.Series, top_n: int = 3
) -> dict[str, Any]:
    baseline_rank = _rank(baseline_priority)
    retained_counts = pd.Series(0, index=df.index, dtype=int)
    rhos: list[float] = []
    shifts: list[int] = []
    n = len(df)
    if n < 3:
        return {"draws": 0, "top3_union": [], "mean_spearman": None, "max_rank_shift": 0}
    base_top = set(baseline_priority.nlargest(min(top_n, n)).index)
    for drop_idx in df.index:
        subset = df.drop(index=drop_idx)
        vigor = _canopy_from(subset)
        priority = _priority(subset, subset["soil_health"], vigor, 0.50)
        rank = _rank(priority)
        base_rank_sub = baseline_rank.drop(index=drop_idx)
        variant_sub = priority.reindex(base_rank_sub.index)
        top = set(priority.nlargest(min(top_n, len(priority))).index)
        for idx in top & base_top:
            retained_counts.loc[idx] += 1
        rho = spearmanr(baseline_priority.reindex(priority.index), priority).statistic
        if math.isfinite(rho):
            rhos.append(float(rho))
        shifts.append(int((rank - base_rank_sub.reindex(rank.index)).abs().max()))
    union = set()
    for drop_idx in df.index:
        subset = df.drop(index=drop_idx)
        vigor = _canopy_from(subset)
        priority = _priority(subset, subset["soil_health"], vigor, 0.50)
        union |= set(priority.nlargest(min(top_n, len(priority))).index) & base_top
    return {
        "draws": n,
        "top3_union": [str(df.loc[idx, "field_id"]) for idx in sorted(union)],
        "top3_retention_mean": round(float(retained_counts[list(base_top)].mean() / n), 4)
        if base_top
        else None,
        "mean_spearman": round(float(np.mean(rhos)), 4) if rhos else None,
        "min_spearman": round(float(np.min(rhos)), 4) if rhos else None,
        "max_rank_shift": int(np.max(shifts)) if shifts else 0,
    }


def build_figure(
    df: pd.DataFrame,
    soil_rows: list[dict[str, Any]],
    priority_rows: list[dict[str, Any]],
    mc: dict[str, Any],
    out_png: Path,
) -> None:
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 10,
            "axes.edgecolor": "#cbd5e1",
            "axes.labelcolor": "#334155",
            "text.color": "#0f172a",
            "xtick.color": "#475569",
            "ytick.color": "#475569",
        }
    )
    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(13.2, 5.2), gridspec_kw={"width_ratios": [1.15, 1.0]}
    )
    fig.patch.set_facecolor("white")

    labels = []
    values = []
    colors = []
    overlaps = []
    for row in soil_rows:
        labels.append(f"soil · {row['scenario']}")
        values.append(row["spearman"] if row["spearman"] is not None else np.nan)
        colors.append(COLORS["soil"])
        overlaps.append(row["top3_overlap"])
    for row in priority_rows:
        labels.append(f"priority · {row['scenario']}")
        values.append(row["spearman"] if row["spearman"] is not None else np.nan)
        colors.append(COLORS["priority"])
        overlaps.append(row["top3_overlap"])

    y = np.arange(len(labels))[::-1]
    ax1.barh(y, values, color=colors, alpha=0.9, height=0.68)
    ax1.axvline(0.90, color=COLORS["muted"], linestyle="--", linewidth=1)
    ax1.text(0.905, y[0] + 0.55, "ρ = 0.90", color=COLORS["muted"], fontsize=9, va="bottom")
    ax1.set_yticks(y)
    ax1.set_yticklabels(labels, fontsize=9)
    ax1.set_xlim(0.0, 1.04)
    ax1.set_xlabel("Spearman rank correlation vs baseline")
    ax1.set_title("A · Ranking agreement under weight changes", loc="left", fontweight="bold")
    ax1.grid(axis="x", color="#eef2f7", linewidth=0.8)
    ax1.set_axisbelow(True)
    for yy, value, overlap in zip(y, values, overlaps):
        if math.isfinite(value):
            ax1.text(
                min(value + 0.012, 1.02),
                yy,
                f"{value:.2f} · top3 {overlap}/3",
                va="center",
                fontsize=8.5,
                color="#334155",
            )
    for spine in ("top", "right"):
        ax1.spines[spine].set_visible(False)

    freq = pd.Series(mc["top3_frequency"])
    freq = freq.sort_values(ascending=True)
    baseline_top = set(
        df.sort_values("scouting_priority", ascending=False)
        .head(3)["field_id"]
        .astype(str)
    )
    bar_colors = [COLORS["accent"] if fid in baseline_top else COLORS["bar"] for fid in freq.index]
    ax2.barh(np.arange(len(freq)), freq.values, color=bar_colors, height=0.66)
    ax2.set_yticks(np.arange(len(freq)))
    ax2.set_yticklabels(freq.index, fontsize=9)
    ax2.set_xlim(0.0, 1.0)
    ax2.set_xlabel("Share of 500 perturbed draws in the top 3")
    ax2.set_title("B · Top-three membership under input noise", loc="left", fontweight="bold")
    ax2.grid(axis="x", color="#eef2f7", linewidth=0.8)
    ax2.set_axisbelow(True)
    ax2.text(
        0.99,
        0.02,
        f"exact top-3 retained: {mc['top3_exact_retention'] * 100:.0f}% of draws",
        transform=ax2.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.5,
        color="#334155",
    )
    for spine in ("top", "right"):
        ax2.spines[spine].set_visible(False)

    fig.tight_layout(pad=1.4)
    fig.savefig(out_png, dpi=170, facecolor="white")
    plt.close(fig)


def run(grower: str, out_dir: Path, data_root: str | None) -> dict[str, Any]:
    pipeline_root = resolve_data_pipeline_root(data_root=data_root)
    data = load_grower(pipeline_root, grower, include_variability=False)
    df = data.table.copy().reset_index(drop=True)
    df["field_id"] = df["field_id"].astype(str)
    baseline_priority = pd.Series(
        pd.to_numeric(df["scouting_priority"], errors="coerce").to_numpy(),
        index=df.index,
    )
    top_n = min(3, len(df))

    soil_rows = soil_weight_analysis(df, baseline_priority, top_n)
    priority_rows = priority_weight_analysis(df, baseline_priority, top_n)
    mc = monte_carlo(df, baseline_priority)
    jack = jackknife_vigor(df, baseline_priority, top_n)

    baseline_top = df.sort_values("scouting_priority", ascending=False).head(top_n)
    payload = {
        "grower": grower,
        "n_fields": int(len(df)),
        "top_n": top_n,
        "baseline_top3": [
            {
                "field_id": str(row.field_id),
                "priority": round(float(row.scouting_priority), 2),
                "rank": int(row.priority_rank),
            }
            for row in baseline_top.itertuples(index=False)
        ],
        "soil_weight_scenarios": [
            {k: v for k, v in row.items() if k != "priority"} for row in soil_rows
        ],
        "priority_weight_scenarios": [
            {k: v for k, v in row.items() if k != "priority"} for row in priority_rows
        ],
        "monte_carlo": mc,
        "jackknife_vigor": jack,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    slug = data.slug
    json_path = out_dir / f"{slug}-sensitivity.json"
    png_path = out_dir / f"{slug}-sensitivity.png"
    json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    build_figure(df, soil_rows, priority_rows, mc, png_path)
    payload["_paths"] = {"json": str(json_path), "png": str(png_path)}
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grower", required=True, help="Grower slug to analyse.")
    parser.add_argument(
        "--out",
        default=None,
        help="Output directory (default: <pipeline_root>/eda/assignment-4/sensitivity).",
    )
    parser.add_argument("--data-root", default=None, help="Runtime root.")
    args = parser.parse_args(argv)

    pipeline_root = resolve_data_pipeline_root(data_root=args.data_root)
    out_dir = (
        Path(args.out).expanduser()
        if args.out
        else pipeline_root / "eda" / "assignment-4" / "sensitivity"
    )
    payload = run(args.grower, out_dir, args.data_root)
    print(f"grower       : {payload['grower']}")
    print(f"fields       : {payload['n_fields']}")
    print(
        "baseline top3: "
        + ", ".join(item["field_id"] for item in payload["baseline_top3"])
    )
    balanced_rhos = [
        row["spearman"]
        for row in payload["soil_weight_scenarios"] + payload["priority_weight_scenarios"]
        if row["spearman"] is not None
        and row["scenario"] not in {"soil_only", "vigor_only"}
    ]
    print(f"worst balanced rho: {min(balanced_rhos) if balanced_rhos else None}")
    print(
        "single-signal extremes: "
        + ", ".join(
            f"{row['scenario']}={row['spearman']}"
            for row in payload["priority_weight_scenarios"]
            if row["scenario"] in {"soil_only", "vigor_only"}
        )
    )
    print(f"MC top3 exact: {payload['monte_carlo']['top3_exact_retention']:.0%}")
    print(f"jackknife max rank shift: {payload['jackknife_vigor']['max_rank_shift']}")
    print(f"json         : {payload['_paths']['json']}")
    print(f"png          : {payload['_paths']['png']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
