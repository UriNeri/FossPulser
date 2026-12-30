"""Daily river flow from GloFAS (via riverpulse), on synthetic fixtures only. No network."""
from __future__ import annotations

import builtins
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from pipeline.config import Bbox, Request
from pipeline.sources.river_flow import fetch_river_flow, years_and_months

ROOT = Path(__file__).resolve().parents[1]


def test_one_request_per_year_with_partial_edges():
    assert years_and_months(dt.date(2023, 11, 5), dt.date(2025, 2, 1)) == [
        (2023, [11, 12]), (2024, None), (2025, [1, 2])]
    assert years_and_months(dt.date(2024, 1, 1), dt.date(2024, 12, 31)) == [(2024, None)]


def test_river_flow_is_optional():
    assert "river_flow" not in Request.__dataclass_fields__["sources"].default


class _Context:
    def __init__(self, tmp_path):
        self.request = Request(Bbox(34.0, 31.0, 35.0, 32.0), dt.date(2024, 1, 1), dt.date(2024, 1, 31), name="t")
        self.credentials = {}
        self.statuses = {}

    def status(self, source, status, message, **metadata):
        self.statuses[source] = (status, message)


def test_missing_riverpulse_is_reported_not_raised(tmp_path, monkeypatch):
    real_import = builtins.__import__

    def no_riverpulse(name, *args, **kwargs):
        if name.startswith("riverpulse"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_riverpulse)
    context = _Context(tmp_path)
    fetch_river_flow(context)
    status, message = context.statuses["river_flow"]
    assert status == "unavailable" and "pip install riverpulse" in message


def _write_glofas(path: Path, year: int, peak_day: int) -> None:
    import xarray as xr
    days = 31
    lat = np.round(np.arange(32.05, 30.95, -0.05), 3)
    lon = np.round(np.arange(33.95, 35.05, 0.05), 3)
    q = np.full((days, lat.size, lon.size), 0.01, np.float32)
    # one west-flowing channel along 31.5 N, with a flood on `peak_day`
    row = int(np.argmin(np.abs(lat - 31.5)))
    base = np.linspace(2.0, 8.0, lon.size)[::-1]
    for day in range(days):
        q[day, row, :] = base * (10.0 if day == peak_day else 1.0)
    times = np.datetime64(f"{year}-01-02") + np.arange(days).astype("timedelta64[D]")  # GloFAS stamps the day after
    xr.Dataset({"dis24": (("valid_time", "latitude", "longitude"), q)},
               coords={"valid_time": times, "latitude": lat, "longitude": lon}).to_netcdf(path)


def _reach(coords, dis, upland, next_down, order):
    return {"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords},
            "properties": {"dis_av_cms": dis, "upland_skm": upland, "next_down": next_down, "ord_flow": order}}


def test_layer_build_draws_daily_flow(tmp_path):
    pytest.importorskip("riverpulse")
    pytest.importorskip("geopandas")
    bundle = tmp_path / "bundle"
    for part in ("raw", "curated", "frames"):
        (bundle / part).mkdir(parents=True)
    _write_glofas(bundle / "raw" / "glofas_2024.nc", 2024, peak_day=10)
    rivers = [
        _reach([[34.9, 31.5], [34.6, 31.5]], 3.0, 900.0, 2, 6),
        _reach([[34.6, 31.5], [34.3, 31.5]], 4.5, 1500.0, 3, 5),
        _reach([[34.3, 31.5], [34.05, 31.5]], 6.0, 2200.0, 0, 5),     # reaches the sea
        _reach([[33.2, 31.5], [33.0, 31.5]], 1.0, 300.0, 0, 7),       # outside the GloFAS grid: skipped
    ]
    (bundle / "curated" / "rivers.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": rivers}))
    request = {"name": "synthetic", "bbox": [34.0, 31.0, 35.0, 32.0], "start_date": "2024-01-01",
               "end_date": "2024-01-31", "width": 96, "sources": ["rivers", "river_flow"]}
    env = {**os.environ, "PYTHONPATH": str(ROOT), "FOSSPULSER_BUNDLE_DIR": str(bundle),
           "FOSSPULSER_REQUEST_JSON": json.dumps(request)}
    result = subprocess.run([sys.executable, "-m", "pipeline.build_river_flow_layer"], cwd=ROOT, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]
    stats = json.loads((bundle / "frames" / "river_flow_stats.json").read_text())
    assert len(stats) == 31 and stats[0]["date"] == "2024-01-01"
    flows = [frame["outlet_flow_m3s"] for frame in stats]
    assert int(np.argmax(flows)) == 10 and flows[10] > 5 * flows[0]   # the flood shows on its own day
    assert (bundle / "frames" / stats[10]["path"]).exists()
    match = json.loads((bundle / "frames" / "river_flow_match.json").read_text())
    assert "reaches matched" in match["summary"] and match["n_outside_grid"] == 1
    with np.load(bundle / "curated" / "river_flow_outlets.npz") as outlets:   # input of pipeline.storm_response
        assert outlets["flow"].shape == (1, 31)
        assert outlets["lon"][0] == pytest.approx(34.05) and outlets["upland"][0] == 2200.0
