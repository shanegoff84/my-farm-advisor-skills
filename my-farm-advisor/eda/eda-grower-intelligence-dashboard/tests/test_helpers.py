"""Tests for discovery, table selection and map labels."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point

from grower_dashboard import (
    _latest_cdl,
    _latest_crop_table,
    _map_location,
    discover_growers,
)


def test_discover_growers_returns_sorted_directories(tmp_path: Path) -> None:
    growers = tmp_path / "growers"
    (growers / "ne-demo-grower").mkdir(parents=True)
    (growers / "ia-demo-grower").mkdir()
    (growers / "notes.txt").write_text("not a grower", encoding="utf-8")
    assert discover_growers(tmp_path) == ["ia-demo-grower", "ne-demo-grower"]


def test_discover_growers_missing_root_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        discover_growers(tmp_path)


def test_latest_cdl_ignores_composition_and_old_years(tmp_path: Path) -> None:
    tables = tmp_path / "derived" / "tables"
    tables.mkdir(parents=True)
    (tables / "farm_2023_cdl.csv").write_text("field_id,crop_name,pct\nf1,Corn,90\n", encoding="utf-8")
    (tables / "farm_2025_cdl.csv").write_text("field_id,crop_name,pct\nf1,Soybeans,80\n", encoding="utf-8")
    (tables / "farm_2025_cdl_composition.csv").write_text("ignored\n", encoding="utf-8")
    frame, year = _latest_cdl(tmp_path)
    assert year == 2025
    assert frame.iloc[0]["crop_name"] == "Soybeans"


def test_latest_cdl_empty_returns_none(tmp_path: Path) -> None:
    frame, year = _latest_cdl(tmp_path)
    assert frame.empty
    assert year is None


def test_latest_crop_table_picks_dominant_crop() -> None:
    cdl = pd.DataFrame(
        {
            "field_id": ["f1", "f1", "f2"],
            "crop_name": ["Corn", "Soybeans", "Corn"],
            "pct": [40.0, 60.0, 100.0],
            "pixel_count": [100, 150, 10],
        }
    )
    out = _latest_crop_table(cdl).set_index("field_id")
    assert out.loc["f1", "current_crop"] == "Soybeans"
    assert out.loc["f1", "current_crop_pct"] == pytest.approx(60.0)
    assert out.loc["f2", "current_crop"] == "Corn"


def test_map_location_adds_county_suffix_and_normalises_state() -> None:
    fields = gpd.GeoDataFrame(
        {
            "county_name": ["Kossuth"],
            "state_fips": ["19"],
            "state": [None],
        },
        geometry=[Point(-94.2, 43.3)],
        crs="EPSG:4326",
    )
    assert _map_location(fields) == "Kossuth County, Iowa"


def test_map_location_accepts_existing_suffix_and_abbreviation() -> None:
    fields = gpd.GeoDataFrame(
        {
            "county_name": ["York County"],
            "state_fips": ["31"],
            "state": ["NE"],
        },
        geometry=[Point(-97.6, 40.8)],
        crs="EPSG:4326",
    )
    assert _map_location(fields) == "York County, Nebraska"


def test_map_location_falls_back_when_empty() -> None:
    fields = gpd.GeoDataFrame(
        {"county_name": [None], "state": [None]},
        geometry=[Point(0.0, 0.0)],
        crs="EPSG:4326",
    )
    assert _map_location(fields) == "Grower extent"
