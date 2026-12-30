"""Storm-response analysis on synthetic bundles only (no network, no provider data)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from pipeline import storm_response as sr

ROOT = Path(__file__).resolve().parents[1]
DAYS = 3 * 365
FLOODS = [60, 200, 350, 430, 560, 700, 790, 930, 1010]
MOUTH = (34.70, 31.50)


def test_events_and_storms():
    q = np.linspace(0.1, 1.0, 200)          # varying baseline below the floods
    q[[30, 31, 32, 100]] = 50.0
    events = sr.find_events(q)
    assert events.tolist() == [30, 100]
    assert sr.storms([np.array([30, 100]), np.array([32])]) == [[30, 32], [100]]


def test_same_flow_series_are_one_mouth():
    a = np.linspace(1, 5, 50)
    assert sr.flow_groups(np.stack([a, a * 1.001, a * 3])).tolist() == [0, 0, 2]


def _bundle(tmp_path: Path, response: float, clouds: bool = False) -> Path:
    """A coast along 34.75 E (land to the east), one river mouth, floods on FLOODS days."""
    bundle = tmp_path / "bundle"
    for part in ("raw", "curated"):
        (bundle / part).mkdir(parents=True)
    rng = np.random.default_rng(1)
    lat = np.round(np.arange(30.6, 32.4, 0.02), 4)
    lon = np.round(np.arange(33.6, 34.9, 0.02), 4)
    LON, LAT = np.meshgrid(lon, lat)
    land = LON > 34.75
    season = 0.3 * np.sin(np.arange(DAYS) / 365 * 2 * np.pi)
    field = np.log10(0.1) + season[:, None, None] + rng.normal(0, 0.05, (DAYS, lat.size, lon.size))
    near = np.hypot((LON - MOUTH[0]) * 95, (LAT - MOUTH[1]) * 111) <= 12
    for day in FLOODS:
        field[day:day + 7][:, near] += response
    chl = np.where(land, np.nan, 10 ** field).astype(np.float32)
    times = np.datetime64("2020-01-01") + np.arange(DAYS).astype("timedelta64[D]")

    def write(name, values, variable):
        xr.Dataset({variable: (("time", "altitude", "latitude", "longitude"), values[:, None])},
                   coords={"time": times, "altitude": [0.0], "latitude": lat, "longitude": lon}
                   ).to_netcdf(bundle / "raw" / name)

    write("chlorophyll.nc", chl, "chlor_a")
    if clouds:
        l3 = chl.copy()
        l3[rng.random(l3.shape) < 0.4] = np.nan
        write("chlorophyll_l3.nc", l3, "chlor_a")
    flow = np.full(DAYS, 0.4, np.float32) + rng.random(DAYS).astype(np.float32) * 0.1
    for day in FLOODS:
        flow[day:day + 3] = 40.0
    dates = [str(d) for d in times.astype("datetime64[D]")]
    np.savez_compressed(bundle / "curated" / "river_flow_outlets.npz", dates=np.asarray(dates),
                        flow=flow[None], lon=np.array([MOUTH[0]]), lat=np.array([MOUTH[1]]), upland=np.array([800.0]))
    return bundle


def test_detects_a_real_response(tmp_path):
    result = sr.analyse_bundle(_bundle(tmp_path, response=0.3, clouds=True), n_perm=200)
    assert len(result["mouths"]) == 1
    chl = result["layers"]["chlorophyll"]
    assert chl["n_storms"] == len(FLOODS)
    assert chl["mean_change_log10"] > 0.15
    assert chl["ci95_log10"][0] > 0
    assert chl["p_value"] < 0.05
    l3 = result["layers"]["chlorophyll_l3"]          # cloudy days dropped, signal still there
    assert l3["mean_change_log10"] > 0.1


def test_no_response_gives_no_signal(tmp_path):
    chl = sr.analyse_bundle(_bundle(tmp_path, response=0.0), n_perm=200)["layers"]["chlorophyll"]
    assert abs(chl["mean_change_log10"]) < 0.05
    assert chl["ci95_log10"][0] < 0 < chl["ci95_log10"][1]
    assert chl["p_value"] > 0.05


def test_cli_writes_json_and_leaves_bundle_unchanged(tmp_path):
    bundle = _bundle(tmp_path, response=0.3)
    before = sorted(p.relative_to(bundle) for p in bundle.rglob("*"))
    out = tmp_path / "result.json"
    subprocess.run([sys.executable, "-m", "pipeline.storm_response", "--bundle", str(bundle), "--out", str(out),
                    "--n-perm", "50"], cwd=ROOT, check=True, capture_output=True, text=True)
    assert json.loads(out.read_text())["layers"]["chlorophyll"]["n_storms"] == len(FLOODS)
    assert sorted(p.relative_to(bundle) for p in bundle.rglob("*")) == before


def test_missing_flow_is_a_clear_error(tmp_path):
    (tmp_path / "raw").mkdir()
    with pytest.raises(SystemExit, match="river_flow"):
        sr.analyse_bundle(tmp_path)


def _add_waves(bundle: Path) -> None:
    """Waves on a ~4 km grid with land cells empty; rough seas come with every flood."""
    rng = np.random.default_rng(5)
    lat, lon = np.arange(30.6, 32.4, 0.0417), np.arange(33.6, 34.9, 0.0417)
    logged = np.convolve(rng.normal(-0.1, 0.2, DAYS + 4), np.ones(5) / np.sqrt(5), "valid")
    for day in FLOODS:
        logged[day:day + 3] = 0.3
    hs = (10 ** logged)[:, None, None] * np.ones((1, lat.size, lon.size))
    hs[:, :, lon > 34.70] = np.nan
    times = np.datetime64("2020-01-01") + np.arange(DAYS).astype("timedelta64[D]")
    xr.Dataset({"hs_mean": (("time", "latitude", "longitude"), hs.astype(np.float32))},
               coords={"time": times, "latitude": lat, "longitude": lon}).to_netcdf(bundle / "raw" / "waves.nc")


def test_waves_add_results_without_changing_the_original_ones(tmp_path):
    bundle = _bundle(tmp_path, response=0.3)
    before = sr.analyse_bundle(bundle, n_perm=50)
    assert "waves" not in before and "wave_adjusted" not in before["layers"]["chlorophyll"]
    _add_waves(bundle)
    after = sr.analyse_bundle(bundle, n_perm=50)
    chl = dict(after["layers"]["chlorophyll"])
    adjusted, effect = chl.pop("wave_adjusted"), chl.pop("wave_effect")
    assert chl == before["layers"]["chlorophyll"]
    assert adjusted["mean_change_log10"] > 0.15        # the river signal does not come from waves
    assert abs(effect["slope"]) < 0.05
    assert after["waves"]["mean_change_log10"] > 0.1   # seas are rougher during floods
    assert after["waves"]["height_ratio"] > 1.2
