from __future__ import annotations

import datetime as dt
import json

import netCDF4 as nc
import numpy as np
import pytest
from scipy import ndimage

from pipeline.bloom import analyze, local_cells, match_motion, project_patch, segment, track_patch
from pipeline.bloom_watch import evaluate_zones, extrapolate_cells, validate_zones


def moving_frames(dx=2, dy=-1):
    yy, xx = np.indices((90, 100))
    source = 0.05 + 2 * np.exp(-((xx - 40) ** 2 / 38 + (yy - 45) ** 2 / 65))
    source += 0.4 * np.exp(-((xx - 44) ** 2 + (yy - 40) ** 2) / 5)
    frames = [ndimage.shift(source, (i * dy, i * dx), order=0, cval=np.nan)
              for i in range(4)]
    dates = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(4)]
    return frames, dates


def test_segmentation_excludes_land_missing_and_small_components():
    values = np.zeros((20, 20))
    values[2:6, 2:6] = 2
    values[10:12, 10:12] = 2
    values[15:19, 2:6] = 3
    water = np.ones(values.shape, dtype=bool)
    water[15:19, 2:6] = False
    values[3, 3] = np.nan
    labels = segment(values, water, 1)
    assert np.count_nonzero(labels) == 15
    assert labels[3, 3] == labels[10, 10] == labels[16, 3] == 0
    with pytest.raises(ValueError, match="threshold"):
        segment(values, water, float("nan"))


@pytest.mark.parametrize("dx,dy", [(2, -1), (-2, 1), (0, 0)])
def test_tracking_recovers_known_motion_and_beats_persistence(dx, dy):
    frames, dates = moving_frames(dx, dy)
    patch = frames[-1] >= 0.5
    motion = track_patch(frames, dates, patch, 1, 1)
    assert motion["status"] == "estimated", motion
    assert motion["dx"] == dx
    assert motion["dy"] == dy
    assert motion["speed_km_day"] == pytest.approx(np.hypot(dx, dy))
    projection, _ = project_patch(patch, np.ones_like(patch), motion["dx"], motion["dy"])
    next_frame = ndimage.shift(frames[-1], (dy, dx), order=0, cval=np.nan)
    truth = next_frame >= 0.5
    assert np.array_equal(projection, truth)
    if dx or dy:
        assert np.count_nonzero(projection ^ truth) < np.count_nonzero(patch ^ truth)


def test_missing_dates_flat_patterns_and_clouds_do_not_invent_motion():
    frames, dates = moving_frames()
    patch = frames[-1] >= 0.5
    assert track_patch(frames[-2:], dates[-2:], patch, 1, 1)["status"] == "insufficient"
    dates[-2] -= dt.timedelta(days=1)
    assert track_patch(frames, dates, patch, 1, 1)["status"] == "insufficient"
    flat = np.ones((90, 100))
    assert "reason" in match_motion(flat, flat, patch, 10)
    cloudy = np.full_like(flat, np.nan)
    assert "reason" in match_motion(cloudy, frames[-1], patch, 10)


def test_repeated_patterns_and_inconsistent_recent_motion_are_rejected():
    repeated = np.tile(np.random.default_rng(42).uniform(0.1, 2, (6, 6)), (15, 17))
    patch = np.zeros_like(repeated, dtype=bool)
    patch[40:49, 40:49] = True
    assert "reason" in match_motion(repeated, repeated, patch, 15)
    frames, dates = moving_frames(0, 0)
    offsets = [-6, 0, -6, 0]
    frames = [ndimage.shift(frame, (0, offset), order=0, cval=np.nan)
              for frame, offset in zip(frames, offsets)]
    motion = track_patch(frames, dates, frames[-1] >= 0.5, 1, 1)
    assert motion["status"] == "insufficient"
    assert "disagree" in motion["reason"]


def test_projection_clips_at_land_and_map_edge_without_wrapping():
    patch = np.zeros((20, 20), dtype=bool)
    patch[5:8, 17:20] = True
    water = np.ones_like(patch)
    water[6, 19] = False
    projected, clipped = project_patch(patch, water, 2, 0)
    assert projected.sum() == 2
    assert clipped == 7
    assert not projected[:, :2].any()


def test_stationary_growth_does_not_become_centroid_drift():
    frames, dates = moving_frames(0, 0)
    frames = [frame * (1 + index * 0.15) for index, frame in enumerate(frames)]
    motion = track_patch(frames, dates, frames[-1] >= 0.5, 1, 1)
    assert motion["status"] == "estimated", motion
    assert motion["speed_km_day"] == 0


def make_bundle(tmp_path):
    bundle = tmp_path / "bundle"
    for directory in ("raw", "curated", "frames"):
        (bundle / directory).mkdir(parents=True)
    frames, dates = moving_frames()
    manifest = {"map_bbox": [30, 30, 31, 30.9], "map_width": 100, "map_height": 90}
    (bundle / "frames/manifest.json").write_text(json.dumps(manifest))
    np.savez(bundle / "curated/basemap_fields.npz", land_mask=np.zeros((90, 100), dtype=bool))
    with nc.Dataset(bundle / "raw/chlorophyll.nc", "w") as ds:
        for name, size in (("time", 4), ("altitude", 1), ("latitude", 90), ("longitude", 100)):
            ds.createDimension(name, size)
        time = ds.createVariable("time", "f8", ("time",))
        time.units = "days since 2026-01-01"
        time[:] = np.arange(4)
        ds.createVariable("latitude", "f8", ("latitude",))[:] = np.linspace(30.9, 30.01, 90)
        ds.createVariable("longitude", "f8", ("longitude",))[:] = np.linspace(30, 30.99, 100)
        values = ds.createVariable("chlor_a", "f4", ("time", "altitude", "latitude", "longitude"))
        values.units = "mg m-3"
        values[:, 0] = frames
    return bundle, dates


def test_bundle_analysis_cache_and_trailing_window_do_not_use_future_data(tmp_path):
    bundle, dates = make_bundle(tmp_path)
    original = (bundle / "raw/chlorophyll.nc").read_bytes()
    result = analyze(bundle, dates[2], 0.5, tmp_path / "cache")
    assert result["date"] == "2026-01-03"
    assert result["projection_date"] == "2026-01-04"
    assert result["window_dates"] == ["2026-01-01", "2026-01-02", "2026-01-03"]
    patch = result["patches"][0]
    assert patch["motion"]["status"] == "estimated"
    assert patch["motion"]["dx"] == 2
    assert patch["motion"]["dy"] == -1
    assert patch["motion"]["map_dx"] == pytest.approx(2)
    assert patch["motion"]["map_dy"] == pytest.approx(-1)
    assert patch["motion"]["samples"][0]["to_date"] == "2026-01-03"
    assert patch["area_km2"] > 0
    assert analyze(bundle, dates[2], 0.5, tmp_path / "cache") == result
    changed = analyze(bundle, dates[2], 1, tmp_path / "cache")
    assert changed["observed_path"] != result["observed_path"]
    assert (bundle / "raw/chlorophyll.nc").read_bytes() == original
    assert sorted(p.name for p in bundle.iterdir()) == ["curated", "frames", "raw"]
    with nc.Dataset(bundle / "raw/chlorophyll.nc", "a") as ds:
        ds["chlor_a"][3, 0] = 100
    without_future = analyze(bundle, dates[2], 0.5, tmp_path / "cache")
    assert without_future["patches"][0]["motion"] == patch["motion"]
    assert without_future["patches"][0]["area_km2"] == patch["area_km2"]
    with pytest.raises(ValueError, match="No primary"):
        analyze(bundle, dt.date(2026, 1, 8), 0.5, tmp_path / "cache")


def test_missing_inputs_and_wrong_units_fail_explicitly(tmp_path):
    with pytest.raises(ValueError, match="requires local input"):
        analyze(tmp_path / "missing", dt.date(2026, 1, 1), 0.5, tmp_path / "cache")
    bundle, dates = make_bundle(tmp_path)
    with nc.Dataset(bundle / "raw/chlorophyll.nc", "a") as ds:
        ds["chlor_a"].units = "kg m-3"
    with pytest.raises(ValueError, match="Expected chlorophyll in mg/m"):
        analyze(bundle, dates[-1], 0.5, tmp_path / "cache")


def test_adaptive_edges_recover_connected_faint_tail_without_background_or_gap_filling():
    values = np.full((90, 100), 0.02)
    values[35:45, 20:30] = 0.3
    values[39:42, 30:65] = 0.07
    values[65:69, 40:60] = 0.07
    water = np.ones_like(values, dtype=bool)
    hard = segment(values, water, 0.1)
    adaptive = segment(values, water, 0.1, edge_floor=0.03, enhancement=0.1)
    assert hard[40, 50] == 0 and adaptive[40, 50] > 0
    assert adaptive[10, 10] == adaptive[67, 45] == 0
    for missing in (True, False):
        broken, mask = values.copy(), water.copy()
        if missing:
            broken[:, 45] = np.nan
        else:
            mask[:, 45] = False
        result = segment(broken, mask, 0.1, edge_floor=0.03)
        assert result[40, 40] > 0 and result[40, 50] == 0
    with pytest.raises(ValueError, match="floor"):
        segment(values, water, 0.1, edge_floor=0.2)
    with pytest.raises(ValueError, match="enhancement"):
        segment(values, water, 0.1, edge_floor=0.02, enhancement=-0.1)


def test_exploratory_matching_retains_ambiguity_but_never_promotes_flat_patterns():
    frames, dates = moving_frames()
    patch = frames[-1] >= 0.5
    one_pair = track_patch(frames[-2:], dates[-2:], patch, 1, 1, allow_ambiguous=True)
    assert one_pair["status"] == "ambiguous"
    assert one_pair["dx"] == 2 and one_pair["dy"] == -1
    repeated = np.tile(np.random.default_rng(42).uniform(0.1, 2, (6, 6)), (15, 17))
    patch = np.zeros_like(repeated, dtype=bool)
    patch[40:49, 40:49] = True
    result = match_motion(repeated, repeated, patch, 15, allow_ambiguous=True)
    assert result["ambiguity"] and len(result["candidates"]) > 1
    assert "reason" in match_motion(np.ones_like(repeated), np.ones_like(repeated),
                                    patch, 15, allow_ambiguous=True)


def test_local_cells_resolve_different_directions_in_the_same_scene():
    yy, xx = np.indices((90, 180))
    left = 2 * np.exp(-((xx - 40) ** 2 / 38 + (yy - 45) ** 2 / 65))
    left += 0.4 * np.exp(-((xx - 44) ** 2 + (yy - 40) ** 2) / 5)
    right = np.roll(left, 90, axis=1)
    frames = [0.05 + ndimage.shift(left, (-i, 2 * i), order=0)
              + ndimage.shift(right, (i, -2 * i), order=0) for i in range(4)]
    dates = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(4)]
    labels = segment(frames[-1], np.ones_like(left, dtype=bool), 0.5)
    manifest = {"map_bbox": [30, 30, 31.8, 30.9], "map_width": 180, "map_height": 90}
    cells = []
    for label in np.unique(labels[labels > 0]):
        cells.extend(local_cells(frames, dates, labels, label, int(label),
                                 np.linspace(30.9, 30.01, 90), np.linspace(30, 31.79, 180),
                                 manifest, 8))
    supported = [cell for cell in cells if cell["motion"]["status"] == "estimated"]
    assert any(v["x"] < 90 and v["motion"]["dx"] == 2 and v["motion"]["dy"] == -1 for v in supported)
    assert any(v["x"] > 90 and v["motion"]["dx"] == -2 and v["motion"]["dy"] == 1 for v in supported)
    for cell in supported:
        assert cell["motion"]["map_dx"] == pytest.approx(cell["motion"]["dx"])
        assert cell["motion"]["map_dy"] == pytest.approx(cell["motion"]["dy"])


def watch_scene(status="estimated", dx=10, candidates=None):
    lats, lons = 31.19 - np.arange(20) * 0.01, 34 + np.arange(30) * 0.01
    labels = np.zeros((20, 30), dtype=int)
    labels[10, 5] = 1
    values = np.full(labels.shape, 0.03)
    values[10, 5] = 2
    cell = {"source_label": 1, "bounds": [10, 11, 5, 6],
            "motion": {"status": status, "dx": dx, "dy": 0, "candidates": candidates or []}}
    zone = {"id": 1, "name": "Intake watch", "threshold": 1.0, "horizon": 3,
            "polygon": [[lons[10] - 0.003, lats[10] - 0.003],
                        [lons[10] + 0.003, lats[10] - 0.003],
                        [lons[10] + 0.003, lats[10] + 0.003],
                        [lons[10] - 0.003, lats[10] + 0.003]]}
    return zone, [cell], labels, values, np.ones_like(labels, dtype=bool), lats, lons


@pytest.mark.parametrize("status,dx,candidates,expected", [
    ("estimated", 10, None, "warning"),
    ("ambiguous", 10, None, "possible"),
    ("estimated", 0, [{"dx": 10, "dy": 0}], "possible"),
    ("insufficient", 0, None, "unknown"),
    ("estimated", 0, None, "no_hit"),
])
def test_zone_arrival_checks_entire_trajectory_and_separates_confidence(status, dx, candidates, expected):
    zone, cells, labels, values, water, lats, lons = watch_scene(status, dx, candidates)
    alert = evaluate_zones([zone], cells, labels, values, water, lats, lons, dt.date(2026, 1, 4), 25)[0]
    assert alert["status"] == expected
    if expected in ("warning", "possible"):
        assert alert["arrival_day"] == 1 and alert["arrival_date"] == "2026-01-05"
    if expected == "no_hit":
        assert "not an all-clear" in alert["reason"]


def test_zone_observed_missing_and_outside_coverage_are_not_silently_safe():
    zone, cells, labels, values, water, lats, lons = watch_scene()
    date = dt.date(2026, 1, 4)
    values[10, 10] = 2
    alert = evaluate_zones([zone], cells, labels, values, water, lats, lons, date, 25)[0]
    assert alert["status"] == "observed" and alert["arrival_day"] == 0
    values[10, 10] = np.nan
    assert evaluate_zones([zone], cells, labels, values, water, lats, lons, date, 25)[0]["status"] == "unknown"
    zone["polygon"] = [[0, 0], [1, 0], [1, 1]]
    assert evaluate_zones([zone], cells, labels, values, water, lats, lons, date, 25)[0]["status"] == "unknown"


def test_trajectories_cannot_jump_land_or_missing_data():
    zone, cells, labels, values, water, lats, lons = watch_scene()
    water[:, 8] = False
    supported, possible, clipped = extrapolate_cells(cells, labels, water, 1)
    assert not supported.any() and not possible.any() and clipped == 1
    assert evaluate_zones([zone], cells, labels, values, water, lats, lons,
                          dt.date(2026, 1, 4), 25)[0]["status"] == "no_hit"
    water[:, 8] = True
    values[:, 8] = np.nan
    assert evaluate_zones([zone], cells, labels, values, water, lats, lons,
                          dt.date(2026, 1, 4), 25)[0]["status"] == "unknown"


@pytest.mark.parametrize("edit", [
    {"horizon": 4}, {"horizon": True}, {"horizon": 1.0}, {"threshold": float("nan")},
    {"threshold": True}, {"polygon": [[0, 0], [1, 1]]},
    {"polygon": [[0, 0], [3, 3], [0, 3], [2, 0]]},
])
def test_invalid_watch_settings_are_rejected(edit):
    zone, *_ = watch_scene()
    with pytest.raises(ValueError):
        validate_zones([{**zone, **edit}])


def test_extended_analysis_settings_and_watch_zones_separate_cache_entries(tmp_path):
    bundle, dates = make_bundle(tmp_path)
    cache = tmp_path / "cache"
    result = analyze(bundle, dates[-1], 0.5, cache, edge_floor=0.1, horizon=3)
    assert result["projection_date"] == "2026-01-07"
    assert result["cells"] and result["grid_path"]
    assert analyze(bundle, dates[-1], 0.5, cache, edge_floor=0.1, horizon=3) == result
    changed = analyze(bundle, dates[-1], 0.5, cache, edge_floor=0.1, horizon=2)
    assert changed["observed_path"] != result["observed_path"]
    zone = {"id": 1, "name": "Observed", "threshold": 0.1, "horizon": 1,
            "polygon": [[30, 30], [31, 30], [31, 30.9], [30, 30.9]]}
    watched = analyze(bundle, dates[-1], 0.5, cache, edge_floor=0.1, horizon=3, zones=[zone])
    assert watched["observed_path"] != result["observed_path"]
    assert watched["alerts"][0]["status"] == "observed"
    for options in ({"horizon": 4}, {"horizon": 1.0}, {"cell_km": 0}, {"zones": {}}):
        with pytest.raises(ValueError):
            analyze(bundle, dates[-1], 0.5, cache, **options)
