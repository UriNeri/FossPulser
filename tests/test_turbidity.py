"""Turbidity proxy layer (red reflectance), on synthetic fixtures only."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import xarray as xr

from pipeline.build_turbidity_layers import alpha_for, colormap, sample_frame
from pipeline.sources.registry import SOURCES

ROOT = Path(__file__).resolve().parents[1]
DAY = dt.date(2024, 3, 1)


def test_clear_water_is_transparent_and_plumes_are_not():
    log_val = np.array([-3.9, -3.5, -2.9, -2.2])
    alpha = alpha_for(log_val, np.ones(4, bool))
    assert alpha[0] == 0 and alpha[1] == 0
    assert 0 < alpha[2] < alpha[3] <= 0.9
    assert alpha_for(log_val, np.zeros(4, bool)).max() == 0  # unobserved cells never drawn


def test_colormap_runs_dark_to_cream():
    rgb = colormap(np.array([-3.7, -2.0]))
    assert rgb[0].sum() < rgb[1].sum()


def test_sample_frame_keeps_clouds_empty():
    source = {"lats": np.array([31.0, 30.0]), "lons": np.array([33.0, 34.0]),
              "values": np.array([[[np.nan, 0.004], [0.001, np.nan]]], np.float32)}
    out_lon, out_lat = np.meshgrid([33.0, 34.0], [30.0, 31.0])
    frame = sample_frame(source, 0, out_lat, out_lon)
    assert np.isnan(frame[0, 1]) and np.isnan(frame[1, 0])
    assert frame[0, 0] == np.float32(0.001) and frame[1, 1] == np.float32(0.004)


def test_turbidity_is_optional():
    from pipeline.config import Request
    assert "turbidity" in SOURCES
    assert "turbidity" not in Request.__dataclass_fields__["sources"].default


def test_layer_build_writes_frames(tmp_path):
    bundle = tmp_path / "bundle"
    for part in ("raw", "curated", "frames"):
        (bundle / part).mkdir(parents=True)
    lats, lons = np.linspace(30.9, 32.1, 13), np.linspace(32.9, 34.1, 13)
    values = np.full((2, 13, 13), 0.0003, np.float32)   # clear water
    values[0, 5:8, 5:8] = 0.006                          # a turbid plume on day 1
    values[1, :, :6] = np.nan                            # clouds over the west on day 2
    xr.Dataset({"rrs670": (("time", "latitude", "longitude"), values)},
               coords={"time": [np.datetime64(DAY.isoformat()) + np.timedelta64(i, "D") for i in range(2)],
                       "latitude": lats, "longitude": lons}).to_netcdf(bundle / "raw" / "turbidity.nc")
    np.savez_compressed(bundle / "curated" / "basemap_fields.npz", land_mask=np.zeros((64, 64), bool))
    request = {"name": "synthetic", "bbox": [33.0, 31.0, 34.0, 32.0], "start_date": DAY.isoformat(),
               "end_date": (DAY + dt.timedelta(days=1)).isoformat(), "width": 64, "sources": ["turbidity"]}
    env = {**os.environ, "PYTHONPATH": str(ROOT), "FOSSPULSER_BUNDLE_DIR": str(bundle),
           "FOSSPULSER_REQUEST_JSON": json.dumps(request)}
    subprocess.run([sys.executable, "-m", "pipeline.build_turbidity_layers"], cwd=ROOT, env=env,
                   check=True, capture_output=True, text=True)
    stats = json.loads((bundle / "frames" / "turbidity_stats.json").read_text())
    assert [frame["date"] for frame in stats] == [DAY.isoformat(), (DAY + dt.timedelta(days=1)).isoformat()]
    first = np.asarray(Image_open(bundle / "frames" / stats[0]["path"]))
    assert first[..., 3].max() > 150             # the plume is drawn
    assert (first[..., 3] == 0).mean() > 0.8     # clear water mostly transparent
    assert stats[0]["observed_fraction"] == 1.0
    assert 0.3 < stats[1]["observed_fraction"] < 0.7


def Image_open(path):
    from PIL import Image
    with Image.open(path) as image:
        return image.copy()
