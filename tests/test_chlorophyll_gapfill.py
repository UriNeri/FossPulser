"""Gap-fill marking from cloud-masked (L3) chlorophyll, on synthetic fixtures only."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from pipeline.build_chlorophyll_layers import gap_fill_overlay, gap_fill_stats, observed_mask

ROOT = Path(__file__).resolve().parents[1]
DAY = dt.date(2024, 3, 1)


def _source(values: np.ndarray, lats, lons, date=DAY) -> dict:
    return {"dates": [date], "date_indices": {date: 0}, "lats": np.asarray(lats, float),
            "lons": np.asarray(lons, float), "values": values[None].astype(np.float32)}


def test_observed_mask_marks_only_same_day_views():
    lats, lons = [30.0, 31.0], [33.0, 34.0]
    frame = np.array([[0.2, np.nan], [np.nan, 0.4]])  # two cloudy cells
    out_lon, out_lat = np.meshgrid([33.0, 34.0], [30.0, 31.0])
    seen = observed_mask(_source(frame, lats, lons), DAY, out_lat, out_lon)
    assert seen.tolist() == [[True, False], [False, True]]
    # A date the L3 file does not hold is unknown, not "nothing seen".
    assert observed_mask(_source(frame, lats, lons), DAY + dt.timedelta(days=1), out_lat, out_lon) is None


def test_observed_mask_handles_descending_latitudes():
    frame = np.array([[np.nan, 0.3], [0.1, np.nan]])  # north row first
    out_lon, out_lat = np.meshgrid([33.0, 34.0], [30.0, 31.0])
    seen = observed_mask(_source(frame, [31.0, 30.0], [33.0, 34.0]), DAY, out_lat, out_lon)
    assert seen.tolist() == [[True, False], [False, True]]


def test_gap_fill_stats_and_unknown_dates():
    valid = np.array([[True, True], [True, False]])
    seen = np.array([[True, False], [False, False]])
    assert gap_fill_stats(valid, seen) == {"observed_pixels": 1, "gap_filled_pixels": 2, "observed_fraction": 1 / 3}
    assert gap_fill_stats(valid, None) == {"observed_pixels": None, "gap_filled_pixels": None, "observed_fraction": None}
    assert gap_fill_stats(np.zeros((2, 2), bool), seen)["observed_fraction"] is None


def test_overlay_is_transparent_outside_gaps():
    gap = np.zeros((12, 12), bool)
    gap[:, 6:] = True
    alpha = np.asarray(gap_fill_overlay(gap))[..., 3]
    assert alpha[:, :6].max() == 0
    assert 0 < (alpha[:, 6:] > 0).mean() < 1  # hatched, not a solid block


def _write_chl(path: Path, values: np.ndarray, lats, lons) -> None:
    xr.Dataset(
        {"chlor_a": (("time", "altitude", "latitude", "longitude"), values[:, None].astype(np.float32))},
        coords={"time": [np.datetime64(DAY.isoformat()) + np.timedelta64(i, "D") for i in range(len(values))],
                "altitude": [0.0], "latitude": lats, "longitude": lons},
    ).to_netcdf(path)


@pytest.mark.parametrize("with_l3", [True, False])
def test_layer_build_writes_gap_fill_frames(tmp_path, with_l3):
    bundle = tmp_path / "bundle"
    for part in ("raw", "curated", "frames"):
        (bundle / part).mkdir(parents=True)
    request = {"name": "synthetic", "bbox": [33.0, 31.0, 34.0, 32.0], "start_date": DAY.isoformat(),
               "end_date": (DAY + dt.timedelta(days=1)).isoformat(), "width": 64, "sources": ["chlorophyll"]}
    lats, lons = np.linspace(30.9, 32.1, 13), np.linspace(32.9, 34.1, 13)
    l4 = np.full((2, 13, 13), 0.3)
    _write_chl(bundle / "raw" / "chlorophyll.nc", l4, lats, lons)
    if with_l3:
        l3 = l4[:1].copy()
        l3[0, :, 7:] = np.nan  # eastern half cloudy on day 1; day 2 absent from L3
        _write_chl(bundle / "raw" / "chlorophyll_l3.nc", l3, lats, lons)
    np.savez_compressed(bundle / "curated" / "basemap_fields.npz", land_mask=np.zeros((64, 64), bool))
    empty = json.dumps({"type": "FeatureCollection", "features": []})
    (bundle / "curated" / "lakes.geojson").write_text(empty)
    (bundle / "curated" / "rivers.geojson").write_text(empty)
    env = {**os.environ, "PYTHONPATH": str(ROOT), "FOSSPULSER_BUNDLE_DIR": str(bundle),
           "FOSSPULSER_REQUEST_JSON": json.dumps(request)}
    subprocess.run([sys.executable, "-m", "pipeline.build_chlorophyll_layers"], cwd=ROOT, env=env,
                   check=True, capture_output=True, text=True)
    stats = json.loads((bundle / "frames" / "chlorophyll_stats.json").read_text())
    assert len(stats) == 2
    if not with_l3:
        assert all(frame["gap_fill_path"] is None and frame["observed_fraction"] is None for frame in stats)
        return
    first, second = stats
    assert first["l3_date"] == DAY.isoformat()
    assert 0.3 < first["observed_fraction"] < 0.7
    assert first["gap_filled_pixels"] > 0
    assert (bundle / "frames" / first["gap_fill_path"]).exists()
    assert second["gap_fill_path"] is None and second["observed_fraction"] is None
