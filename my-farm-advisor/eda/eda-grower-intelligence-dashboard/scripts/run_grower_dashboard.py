#!/usr/bin/env python3
# pyright: reportMissingImports=false
"""Command-line entry point for the grower intelligence dashboard.

Examples
--------
Build every grower discovered in the runtime::

    export DATA_PIPELINE_DATA_ROOT=~/my-farm-advisor-runtime
    python scripts/run_grower_dashboard.py

Build the featured Iowa grower only::

    python scripts/run_grower_dashboard.py --grower ia-demo-grower

Write to a scratch directory and skip the NDVI raster pass::

    python scripts/run_grower_dashboard.py \
        --grower ia-demo-grower \
        --out /tmp/opencode/grower-dashboard \
        --no-variability
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
_SRC = _SCRIPTS.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from grower_dashboard import (  # noqa: E402
    build_grower_dashboard,
    discover_growers,
    load_grower,
    resolve_data_pipeline_root,
    write_index,
    write_outputs,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a Plotly row-crop intelligence dashboard for one or "
        "more growers in the runtime tree."
    )
    parser.add_argument(
        "--grower",
        action="append",
        default=None,
        help="Grower slug to build. Repeat for several. Default: every grower.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Build every grower discovered under growers/ (the default).",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Output directory (default: $DATA_PIPELINE_DATA_ROOT/data-pipeline/eda/assignment-4).",
    )
    parser.add_argument(
        "--data-root",
        default=None,
        help="Runtime root containing data-pipeline/ "
        "(default: $DATA_PIPELINE_DATA_ROOT or ~/my-farm-advisor-runtime).",
    )
    parser.add_argument(
        "--no-variability",
        action="store_true",
        help="Skip the NDVI raster pass; the variability chart and column stay empty.",
    )
    parser.add_argument(
        "--no-index",
        action="store_true",
        help="Do not write the cross-grower index.html landing page.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    pipeline_root = resolve_data_pipeline_root(data_root=args.data_root)

    if args.grower:
        growers = list(dict.fromkeys(args.grower))
    else:
        growers = discover_growers(pipeline_root)

    missing = [g for g in growers if not (pipeline_root / "growers" / g).is_dir()]
    if missing:
        print(f"Unknown grower(s): {', '.join(missing)}", file=sys.stderr)
        return 2

    out_dir = (
        Path(args.out).expanduser()
        if args.out
        else pipeline_root / "eda" / "assignment-4"
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    manifests: list[dict] = []
    failures: list[str] = []

    for slug in growers:
        print(f"\n=== {slug} ===")
        try:
            data = load_grower(
                pipeline_root, slug, include_variability=not args.no_variability
            )
            paths = write_outputs(data, out_dir)
            top = (
                data.table.dropna(subset=["scouting_priority"])
                .sort_values("scouting_priority", ascending=False)
                .head(3)
            )
            print(f"  fields            : {len(data.table)}")
            print(f"  acres             : {data.table['acres'].sum():,.0f}")
            print(f"  avg soil health   : {data.table['soil_health'].mean():.1f}/100")
            print(f"  avg canopy vigor  : {data.table['canopy_vigor'].mean():.1f}/100")
            if not top.empty:
                print("  first priorities  :")
                for row in top.itertuples():
                    print(
                        f"    {row.priority_rank:>2}. {row.field_id:<18} "
                        f"{row.scouting_priority:6.1f}  "
                        f"(soil {row.soil_health:.0f}, vigor {row.canopy_vigor:.0f})"
                    )
            print(f"  dashboard         : {paths['dashboard']}")
            manifests.append(json.loads(paths["manifest"].read_text(encoding="utf-8")))
        except Exception as exc:  # keep building the other growers
            failures.append(slug)
            print(f"  FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)

    if manifests and not args.no_index:
        index_path = write_index(manifests, out_dir)
        print(f"\nIndex: {index_path}")

    if failures:
        print(f"\nFailed growers: {', '.join(failures)}", file=sys.stderr)
        return 1
    print(f"\nDone: {len(manifests)} dashboard(s) in {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
