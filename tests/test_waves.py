"""Wave-height source and its use in the storm analysis, on synthetic data only (no network)."""
from __future__ import annotations

import datetime as dt
import sys
from types import SimpleNamespace

import numpy as np
import pytest
import xarray as xr

from pipeline import storm_response as sr
from pipeline.config import Bbox, Request
from pipeline.sources import waves
from pipeline.sources.registry import SOURCES, capabilities

DAYS = 3 * 365
FLOODS = [60, 200, 350, 430, 560, 700, 790, 930, 1010]


# ---------------------------------------------------------------- source

def _hourly(start: str, hours: int) -> xr.DataArray:
    time = np.datetime64(start) + np.arange(hours).astype("timedelta64[h]")
    values = (np.arange(hours) % 24).astype(np.float32)[:, None, None] * np.ones((1, 2, 2), np.float32)
    return xr.DataArray(values, dims=("time", "latitude", "longitude"), name="VHM0",
                        coords={"time": time, "latitude": [32.0, 32.04], "longitude": [34.0, 34.04]})


def test_waves_are_optional():
    assert SOURCES["waves"]["default"] is False
    assert "waves" not in Request.__dataclass_fields__["sources"].default


def test_capabilities_report_wave_coverage():
    request = Request(Bbox(33.0, 31.0, 34.0, 32.0), dt.date(2024, 1, 1), dt.date(2024, 1, 2))
    assert capabilities(request)["waves"]["mediterranean_intersection"]


def test_daily_waves_keeps_mean_and_maximum():
    daily = waves.daily_waves(_hourly("2024-01-01", 48))
    assert daily["hs_mean"].values[:, 0, 0].tolist() == [11.5, 11.5]
    assert daily["hs_max"].values[:, 0, 0].tolist() == [23.0, 23.0]


def test_daily_waves_drops_incomplete_days():
    daily = waves.daily_waves(_hourly("2024-01-01", 30))      # 6 hours of the second day
    assert [str(t)[:10] for t in daily["time"].values] == ["2024-01-01"]


def _context(tmp_path, start, end, bbox=Bbox(33.0, 31.0, 34.5, 32.5)):
    statuses = {}
    return SimpleNamespace(
        request=SimpleNamespace(bbox=bbox, start_date=start, end_date=end),
        paths=SimpleNamespace(raw=tmp_path), credentials={}, statuses=statuses,
        check_cancelled=lambda: None, report=lambda *a, **k: None,
        status=lambda source, status, message="", **meta: statuses.update({source: (status, message)}))


def _fake_client(monkeypatch, last: dt.date):
    calls = []

    def open_dataset(dataset_id, start_datetime, end_datetime, **_):
        calls.append((dataset_id, start_datetime[:10], end_datetime[:10]))
        first, final = (dt.date.fromisoformat(v[:10]) for v in (start_datetime, end_datetime))
        return _hourly(first.isoformat(), 24 * ((final - first).days + 1)).to_dataset()

    monkeypatch.setitem(sys.modules, "copernicusmarine", SimpleNamespace(open_dataset=open_dataset))
    monkeypatch.setattr(waves, "_dataset_last_day", lambda cm, dataset_id: last)
    monkeypatch.setattr(waves, "copernicus_credentials", lambda context: {})
    return calls


def test_fetch_covers_every_day_once_across_both_products(tmp_path, monkeypatch):
    calls = _fake_client(monkeypatch, last=dt.date(2024, 2, 10))
    context = _context(tmp_path, dt.date(2024, 1, 20), dt.date(2024, 3, 5))
    waves.fetch_waves(context)
    assert context.statuses["waves"][0] == "complete"
    assert calls == [(waves.WAVES_MY, "2024-01-20", "2024-01-31"), (waves.WAVES_MY, "2024-02-01", "2024-02-10"),
                     (waves.WAVES_NRT, "2024-02-11", "2024-02-29"), (waves.WAVES_NRT, "2024-03-01", "2024-03-05")]
    with xr.open_dataset(tmp_path / "waves.nc") as saved:
        days = saved["time"].values.astype("datetime64[D]")
        assert days[0] == np.datetime64("2024-01-20") and days[-1] == np.datetime64("2024-03-05")
        assert (np.diff(days).astype(int) == 1).all()
        assert saved["hs_mean"].attrs["units"] == "m"


def test_fetch_never_asks_for_forecast_days(tmp_path, monkeypatch):
    calls = _fake_client(monkeypatch, last=dt.date.today() - dt.timedelta(days=5))
    today = dt.date.today()
    waves.fetch_waves(_context(tmp_path, today - dt.timedelta(days=3), today + dt.timedelta(days=5)))
    assert max(end for _, _, end in calls) == (today - dt.timedelta(days=1)).isoformat()


def test_fetch_outside_the_mediterranean_is_unavailable(tmp_path):
    context = _context(tmp_path, dt.date(2024, 1, 1), dt.date(2024, 1, 2), Bbox(-60.0, -40.0, -58.0, -38.0))
    waves.fetch_waves(context)
    assert context.statuses["waves"][0] == "unavailable"
    assert not (tmp_path / "waves.nc").exists()


# ---------------------------------------------------------------- storm analysis

def _wave_height(rng) -> np.ndarray:
    """Weekly-scale rough spells all year, plus a rough spell with every flood."""
    logged = np.convolve(rng.normal(0, 0.35, DAYS + 4), np.ones(5) / np.sqrt(5), "valid")
    for day in FLOODS:
        logged[day:day + 4] = 0.6
    return 10 ** logged


def _case(wave_slope: float, river: float):
    rng = np.random.default_rng(3)
    driver = sr.wave_driver(_wave_height(rng)[None])
    anom = wave_slope * driver + rng.normal(0, 0.05, (1, DAYS))
    for day in FLOODS:
        anom[0, day:day + 9] += river
    events = [np.array(FLOODS)]
    q = np.full((1, DAYS), 0.4)
    for day in FLOODS:
        q[0, day:day + 3] = 40.0
    return anom, driver, events, sr.quiet_days(q, events)


def test_quiet_days_exclude_floods_and_their_response():
    q = np.full((2, 100), 0.4)
    q[1, 40:43] = 50.0
    quiet = sr.quiet_days(q, [np.array([], int), np.array([40])])
    assert not quiet[37:49].any()          # -3..+8 around a flood of any mouth
    assert quiet[36] and quiet[49]


def test_wave_effect_is_learned_from_quiet_days():
    anom, driver, _, quiet = _case(wave_slope=0.4, river=0.5)
    assert sr.fit_wave_effect(anom, driver, quiet, np.random.default_rng(0))["slope"] == pytest.approx(0.4, abs=0.03)


def test_wave_effect_needs_enough_quiet_days():
    anom, driver, _, quiet = _case(wave_slope=0.4, river=0.0)
    quiet[20:] = False
    assert sr.fit_wave_effect(anom, driver, quiet, np.random.default_rng(0)) is None


def test_signal_caused_only_by_waves_disappears():
    anom, driver, events, quiet = _case(wave_slope=0.4, river=0.0)
    raw = sr.summarise(anom, events, np.random.default_rng(0), 100)
    adjusted = sr.wave_adjusted(anom, driver, events, quiet, 100, seed=0)["wave_adjusted"]
    assert raw["mean_change_log10"] > 0.08 and raw["ci95_log10"][0] > 0
    assert abs(adjusted["mean_change_log10"]) < 0.03
    # Closeness, not "the interval covers 0": with nine storms a 95% bootstrap interval covers about 85%.
    assert max(abs(v) for v in adjusted["ci95_log10"]) < 0.05


def test_river_signal_survives_when_waves_rise_too():
    anom, driver, events, quiet = _case(wave_slope=0.0, river=0.3)
    adjusted = sr.wave_adjusted(anom, driver, events, quiet, 100, seed=0)["wave_adjusted"]
    assert adjusted["mean_change_log10"] == pytest.approx(0.3, abs=0.04)
    assert adjusted["ci95_log10"][0] > 0.2


def test_flood_waves_beyond_quiet_range_are_flagged():
    anom, driver, events, quiet = _case(wave_slope=0.4, river=0.0)
    assert "warning" not in sr.wave_adjusted(anom, driver, events, quiet, 20, seed=0)["wave_effect"]
    rough = driver.copy()
    for day in FLOODS:
        rough[0, day:day + 3] = 5.0
    effect = sr.wave_adjusted(anom, rough, events, quiet, 20, seed=0)["wave_effect"]
    assert effect["share_of_flood_days_beyond_quiet_range"] == pytest.approx(3 / 9)
    assert "extrapolat" in effect["warning"]
