"""Unit tests for the scoring helpers."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from grower_dashboard import (
    SOIL_WEIGHTS,
    _ph_score,
    _padded_range,
    _scale,
    _slugify,
    score_canopy,
    score_priority,
    score_soil,
)


def test_scale_maps_and_clips() -> None:
    assert _scale(0.0, 0.0, 10.0) == pytest.approx(0.0)
    assert _scale(5.0, 0.0, 10.0) == pytest.approx(50.0)
    assert _scale(10.0, 0.0, 10.0) == pytest.approx(100.0)
    assert _scale(-3.0, 0.0, 10.0) == pytest.approx(0.0)
    assert _scale(30.0, 0.0, 10.0) == pytest.approx(100.0)
    assert math.isnan(_scale(float("nan"), 0.0, 10.0))
    assert math.isnan(_scale(5.0, 10.0, 10.0))


def test_ph_score_optimum_and_penalty() -> None:
    assert _ph_score(6.5) == pytest.approx(100.0)
    assert _ph_score(6.0) == pytest.approx(100.0)
    assert _ph_score(7.0) == pytest.approx(100.0)
    assert _ph_score(5.5) == pytest.approx(87.5)
    assert _ph_score(8.0) == pytest.approx(75.0)
    assert _ph_score(4.0) == pytest.approx(50.0)
    assert _ph_score(2.0) == pytest.approx(0.0)
    assert math.isnan(_ph_score(float("nan")))


def test_padded_range_expands_and_handles_constant() -> None:
    low, high = _padded_range(pd.Series([10.0, 20.0]), pad=0.10)
    assert low == pytest.approx(9.0)
    assert high == pytest.approx(21.0)
    low, high = _padded_range(pd.Series([50.0, 50.0]))
    assert low == pytest.approx(45.0)
    assert high == pytest.approx(55.0)
    assert _padded_range(pd.Series([], dtype=float)) == (0.0, 100.0)


def test_slugify() -> None:
    assert _slugify("ia-demo-grower") == "ia-demo-grower"
    assert _slugify("  Iowa Demo / 2025  ") == "Iowa-Demo-2025"
    assert _slugify("***") == "grower"


def test_score_soil_full_marks() -> None:
    df = pd.DataFrame(
        {
            "om_pct": [5.0],
            "awc_in": [9.0],
            "ph": [6.5],
            "cec": [30.0],
            "drainage_score": [100.0],
        }
    )
    out = score_soil(df)
    assert out.loc[0, "om_score"] == pytest.approx(100.0)
    assert out.loc[0, "awc_score"] == pytest.approx(100.0)
    assert out.loc[0, "ph_score"] == pytest.approx(100.0)
    assert out.loc[0, "cec_score"] == pytest.approx(100.0)
    assert out.loc[0, "drain_score"] == pytest.approx(100.0)
    assert out.loc[0, "soil_health"] == pytest.approx(100.0)


def test_score_soil_weighted_low_case() -> None:
    df = pd.DataFrame(
        {
            "om_pct": [0.0],
            "awc_in": [3.0],
            "ph": [8.5],
            "cec": [5.0],
            "drainage_score": [25.0],
        }
    )
    out = score_soil(df)
    expected = (
        SOIL_WEIGHTS["organic_matter"] * 0.0
        + SOIL_WEIGHTS["available_water"] * 0.0
        + SOIL_WEIGHTS["ph"] * 62.5
        + SOIL_WEIGHTS["cec"] * 0.0
        + SOIL_WEIGHTS["drainage"] * 25.0
    )
    assert out.loc[0, "soil_health"] == pytest.approx(expected)


def test_score_canopy_is_centred_and_clipped() -> None:
    df = pd.DataFrame(
        {
            "field_id": ["a", "b", "c", "d"],
            "ndvi_corn": [0.4, 0.5, 0.6, 0.7],
            "ndvi_soybean": [np.nan, np.nan, np.nan, np.nan],
        }
    )
    out = score_canopy(df)
    assert out["canopy_z"].mean() == pytest.approx(0.0, abs=1e-9)
    assert out["canopy_vigor"].mean() == pytest.approx(50.0, abs=1e-9)
    assert out["canopy_vigor"].between(0.0, 100.0).all()
    # Highest NDVI must get the highest vigour.
    assert out.loc[3, "canopy_vigor"] > out.loc[0, "canopy_vigor"]


def test_score_canopy_clips_extremes() -> None:
    low = pd.DataFrame(
        {
            "field_id": [f"f{i}" for i in range(20)],
            "ndvi_corn": [0.0] + [1.0] * 19,
            "ndvi_soybean": [np.nan] * 20,
        }
    )
    out_low = score_canopy(low)
    assert out_low["canopy_vigor"].min() == pytest.approx(0.0)

    high = pd.DataFrame(
        {
            "field_id": [f"f{i}" for i in range(20)],
            "ndvi_corn": [1.0] + [0.0] * 19,
            "ndvi_soybean": [np.nan] * 20,
        }
    )
    out_high = score_canopy(high)
    assert out_high["canopy_vigor"].max() == pytest.approx(100.0)


def test_score_priority_blend_and_rescale() -> None:
    df = pd.DataFrame(
        {
            "field_id": ["a", "b", "c"],
            "soil_health": [100.0, 80.0, 60.0],
            "canopy_vigor": [100.0, 50.0, 0.0],
        }
    )
    out = score_priority(df)
    assert out["priority_raw"].tolist() == pytest.approx([0.0, 35.0, 70.0])
    assert out["scouting_priority"].tolist() == pytest.approx([0.0, 50.0, 100.0])
    assert out["priority_rank"].tolist() == [3, 2, 1]
    # The field with the lowest soil and lowest vigour is the top concern.
    assert out.loc[2, "priority_rank"] == 1


def test_score_priority_weight_changes_order() -> None:
    df = pd.DataFrame(
        {
            "field_id": ["a", "b", "c"],
            "soil_health": [100.0, 80.0, 60.0],
            "canopy_vigor": [0.0, 50.0, 100.0],
        }
    )
    soil_only = score_priority(df, soil_weight=1.0)
    assert soil_only["scouting_priority"].tolist() == pytest.approx([0.0, 50.0, 100.0])
    assert soil_only.loc[2, "priority_rank"] == 1
    assert soil_only.loc[0, "priority_rank"] == 3


def test_score_priority_constant_scores_are_neutral() -> None:
    df = pd.DataFrame(
        {
            "field_id": ["a", "b"],
            "soil_health": [80.0, 80.0],
            "canopy_vigor": [40.0, 40.0],
        }
    )
    out = score_priority(df)
    assert out["scouting_priority"].tolist() == pytest.approx([50.0, 50.0])
    assert out["priority_rank"].tolist() == [1, 1]
