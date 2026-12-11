"""Integration checks against the live runtime, skipped when it is absent."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from grower_dashboard import load_grower, resolve_data_pipeline_root

RUNTIME = resolve_data_pipeline_root()
IA_GROWER = RUNTIME / "growers" / "ia-demo-grower"
EXAMPLE_CSV = (
    Path(__file__).resolve().parents[1]
    / "examples"
    / "assignment-4"
    / "output"
    / "ia-demo-grower-field-intelligence.csv"
)


@pytest.mark.skipif(not IA_GROWER.is_dir(), reason="Iowa runtime grower is not available")
def test_iowa_grower_invariants() -> None:
    data = load_grower(RUNTIME, "ia-demo-grower", include_variability=False)
    table = data.table

    assert len(table) == 10
    assert table["field_id"].is_unique
    assert table["acres"].sum() == pytest.approx(1212.55, rel=1e-3)

    # Priority is a 0-100 score that spans the grower's observed range.
    assert table["scouting_priority"].between(0.0, 100.0).all()
    assert table["scouting_priority"].max() == pytest.approx(100.0)
    assert table["scouting_priority"].min() == pytest.approx(0.0)

    # Rank 1 is the maximum priority.
    top = table.sort_values("scouting_priority", ascending=False).iloc[0]
    assert int(top["priority_rank"]) == 1
    assert table["follow_up"].notna().all()

    # Weather is farm-level: one row per year, at least one grid.
    seasonal = data.seasonal_weather
    assert not seasonal.empty
    assert seasonal["year"].is_unique
    assert seasonal["n_grids"].min() >= 1


@pytest.mark.skipif(
    not IA_GROWER.is_dir() or not EXAMPLE_CSV.is_file(),
    reason="Iowa example output is not available",
)
def test_priority_matches_committed_example() -> None:
    """Guard against silent scoring drift after a refactor."""
    data = load_grower(RUNTIME, "ia-demo-grower", include_variability=False)
    example = pd.read_csv(EXAMPLE_CSV)
    merged = data.table.merge(
        example[["field_id", "scouting_priority", "priority_raw"]],
        on="field_id",
        suffixes=("", "_example"),
    )
    assert len(merged) == len(example)
    assert merged["scouting_priority"].to_numpy() == pytest.approx(
        merged["scouting_priority_example"].to_numpy(), abs=1e-6
    )
    assert merged["priority_raw"].to_numpy() == pytest.approx(
        merged["priority_raw_example"].to_numpy(), abs=1e-6
    )
