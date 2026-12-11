"""Tests for the SSURGO horizon re-aggregation."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from grower_dashboard import recompute_soil_metrics


def _horizon_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "field_id": ["f1", "f1", "f1"],
            "comppct_r": [100.0, 100.0, 100.0],
            "hzdept_r": [0.0, 15.0, 45.0],
            "hzdepb_r": [15.0, 45.0, 100.0],
            "om_r": [4.0, 1.0, 0.5],
            "ph1to1h2o_r": [6.5, 6.0, 6.0],
            "awc_r": [0.20, 0.15, 0.10],
            "cec7_r": [20.0, 10.0, 8.0],
            "claytotal_r": [30.0, 35.0, 40.0],
            "sandtotal_r": [40.0, 35.0, 30.0],
            "silttotal_r": [30.0, 30.0, 30.0],
            "drainagecl": ["Well drained", "Well drained", "Well drained"],
            "compname": ["Test Series"] * 3,
        }
    )


def test_topsoil_is_thickness_weighted() -> None:
    out = recompute_soil_metrics(_horizon_frame())
    row = out.iloc[0]
    # 0-30 cm uses 15 cm of the 0-15 horizon and 15 cm of the 15-45 horizon.
    assert row["om_pct"] == pytest.approx((4.0 * 15 + 1.0 * 15) / 30)
    assert row["ph"] == pytest.approx((6.5 * 15 + 6.0 * 15) / 30)
    assert row["cec"] == pytest.approx((20.0 * 15 + 10.0 * 15) / 30)
    assert row["drainage_class"] == "Well drained"
    assert row["drainage_score"] == pytest.approx(100.0)
    assert row["dominant_soil"] == "Test Series"
    assert row["soil_horizons"] == 3


def test_profile_awc_integrates_zero_to_one_hundred_cm() -> None:
    out = recompute_soil_metrics(_horizon_frame())
    # Volumetric weighted mean = (0.20*15 + 0.15*30 + 0.10*55) / 100.
    expected_inches = ((0.20 * 15 + 0.15 * 30 + 0.10 * 55) / 100) * 100 / 2.54
    assert out.iloc[0]["awc_in"] == pytest.approx(expected_inches)


def test_component_percentage_scales_the_weights() -> None:
    frame = _horizon_frame()
    frame["comppct_r"] = [50.0, 50.0, 50.0]
    out = recompute_soil_metrics(frame)
    # A uniform component percentage cancels out of the weighted means.
    assert out.iloc[0]["om_pct"] == pytest.approx((4.0 * 15 + 1.0 * 15) / 30)
    assert out.iloc[0]["awc_in"] == pytest.approx(
        ((0.20 * 15 + 0.15 * 30 + 0.10 * 55) / 100) * 100 / 2.54
    )


def test_empty_input_returns_expected_columns() -> None:
    out = recompute_soil_metrics(pd.DataFrame())
    assert out.empty
    for column in ("field_id", "om_pct", "awc_in", "drainage_class", "soil_horizons"):
        assert column in out.columns


def test_missing_horizons_are_tolerated() -> None:
    frame = pd.DataFrame(
        {
            "field_id": ["f1"],
            "hzdept_r": [0.0],
            "hzdepb_r": [30.0],
            "comppct_r": [100.0],
        }
    )
    out = recompute_soil_metrics(frame)
    assert len(out) == 1
    assert math.isnan(out.iloc[0]["awc_in"])
