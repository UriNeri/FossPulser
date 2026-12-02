"""Offline, exploratory chlorophyll segmentation and pattern extrapolation.

Run as a one-shot JSON worker: python -m pipeline.bloom. No acquisition or
modification of the input bundle is performed.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import sys
import tempfile
from pathlib import Path

import netCDF4 as nc
import numpy as np
from PIL import Image
from scipy import ndimage, signal
from scipy.interpolate import RegularGridInterpolator

from pipeline.bloom_watch import evaluate_zones, extrapolate_cells, validate_zones

ALGORITHM_VERSION = 5
WINDOW_DAYS = 4
MIN_PIXELS = 9
MAX_SPEED_KM_DAY = 25.0
MIN_CORRELATION = 0.7
MIN_PEAK_MARGIN = 0.04


def segment(values: np.ndarray, water: np.ndarray, threshold: float, *,
            edge_floor: float | None = None, enhancement: float = 0.1) -> np.ndarray:
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("Chlorophyll threshold must be finite and greater than zero.")
    valid = water & np.isfinite(values) & (values > 0)
    seeds = valid & (values >= threshold)
    selected = seeds
    if edge_floor is not None:
        if not math.isfinite(edge_floor) or not 0 < edge_floor <= threshold:
            raise ValueError("Tail floor must be positive and no greater than the seed threshold.")
        if not math.isfinite(enhancement) or not 0 <= enhancement <= 2:
            raise ValueError("Local enhancement must be between 0 and 2 (0-200%).")
        log_values = np.where(valid, np.log10(np.maximum(values, 1e-6)), 0.0)
        weight = ndimage.gaussian_filter(valid.astype(float), 12, mode="constant")
        background = (ndimage.gaussian_filter(log_values, 12, mode="constant")
                      / np.maximum(weight, 1e-10))
        weak = valid & (values >= edge_floor) & (
            (log_values - background >= math.log10(1 + enhancement)) | seeds)
        selected = ndimage.binary_propagation(seeds, mask=weak, structure=np.ones((3, 3)))
    labels, _ = ndimage.label(selected, np.ones((3, 3)))
    counts = np.bincount(labels.ravel())
    keep = counts >= MIN_PIXELS
    keep[0] = False
    return np.where(keep[labels], labels, 0)


def match_motion(previous: np.ndarray, current: np.ndarray, patch: np.ndarray,
                 radius: int, *, allow_ambiguous: bool = False, context: int = 3) -> dict:
    """Masked normalized correlation; displacement is previous -> current."""
    yy, xx = np.where(patch)
    if not len(yy):
        return {"reason": "No patch to track."}
    y0, y1 = max(0, yy.min() - context), min(current.shape[0], yy.max() + context + 1)
    x0, x1 = max(0, xx.min() - context), min(current.shape[1], xx.max() + context + 1)
    support = ndimage.binary_dilation(patch[y0:y1, x0:x1], iterations=context)
    template = current[y0:y1, x0:x1]
    valid_a = np.isfinite(template) & support
    if valid_a.sum() < 16:
        return {"reason": "Too few valid cells for pattern matching."}
    search = np.full((y1 - y0 + 2 * radius, x1 - x0 + 2 * radius), np.nan)
    sy0, sy1 = max(0, y0 - radius), min(previous.shape[0], y1 + radius)
    sx0, sx1 = max(0, x0 - radius), min(previous.shape[1], x1 + radius)
    search[sy0 - y0 + radius:sy1 - y0 + radius,
           sx0 - x0 + radius:sx1 - x0 + radius] = previous[sy0:sy1, sx0:sx1]
    valid_b = np.isfinite(search)
    a = np.where(valid_a, np.log10(np.maximum(template, 1e-6)), 0.0)
    b = np.where(valid_b, np.log10(np.maximum(search, 1e-6)), 0.0)
    am, bm = valid_a.astype(float), valid_b.astype(float)
    if np.std(a[valid_a]) < 0.01:
        return {"reason": "Too little local texture to resolve a direction."}

    def corr(left, right):
        return signal.correlate(left, right, mode="valid", method="fft")

    n = np.maximum(corr(bm, am), 1.0)
    sa, sb = corr(bm, a), corr(b, am)
    va = np.maximum(corr(bm, a * a) - sa * sa / n, 0.0)
    vb = np.maximum(corr(b * b, am) - sb * sb / n, 0.0)
    denominator = np.sqrt(va * vb)
    usable = (n >= 0.8 * valid_a.sum()) & (denominator > 1e-8)
    scores = np.full(n.shape, -np.inf)
    scores[usable] = (corr(b, a) - sa * sb / n)[usable] / denominator[usable]
    by, bx = np.unravel_index(np.argmax(scores), scores.shape)
    best = float(scores[by, bx])
    if not math.isfinite(best) or best < (0.55 if allow_ambiguous else MIN_CORRELATION):
        return {"reason": "Insufficient coverage or weak pattern agreement."}
    if by in (0, 2 * radius) or bx in (0, 2 * radius):
        return {"reason": "Best match reaches the motion search limit."}
    gy, gx = np.indices(scores.shape)
    alternatives = scores[(gy - by) ** 2 + (gx - bx) ** 2 > 9]
    runner_up = max(-1.0, float(alternatives.max())) if alternatives.size else -1.0
    margin = best - runner_up
    if margin < MIN_PEAK_MARGIN and not allow_ambiguous:
        return {"reason": "Ambiguous pattern: several displacements match."}
    result = {"dx": int(radius - bx), "dy": int(radius - by),
              "correlation": min(best, 1.0), "peak_margin": margin}
    if allow_ambiguous:
        reasons = []
        if margin < MIN_PEAK_MARGIN:
            reasons.append("Several displacements match.")
        if best < MIN_CORRELATION:
            reasons.append("Weak pattern correlation.")
        result["ambiguity"] = " ".join(reasons)
        remaining = scores.copy()
        candidates = []
        for _ in range(3):
            cy, cx = np.unravel_index(np.argmax(remaining), remaining.shape)
            score = float(remaining[cy, cx])
            if not math.isfinite(score) or score < max(0.55, best - MIN_PEAK_MARGIN):
                break
            if cy not in (0, 2 * radius) and cx not in (0, 2 * radius):
                candidates.append({"dx": int(radius - cx), "dy": int(radius - cy)})
            remaining[(gy - cy) ** 2 + (gx - cx) ** 2 <= 9] = -np.inf
        result["candidates"] = candidates
    return result


def track_patch(frames: list[np.ndarray], dates: list[dt.date], patch: np.ndarray,
                km_x: float, km_y: float, *, allow_ambiguous: bool = False,
                context: int = 3) -> dict:
    radius = max(4, math.ceil(MAX_SPEED_KM_DAY / min(km_x, km_y)))
    samples = []
    tracked = patch.copy()
    reason = "At least three consecutive dated observations are required."
    for index in range(len(frames) - 1, 0, -1):
        if (dates[index] - dates[index - 1]).days != 1:
            reason = "A date gap interrupts the trailing motion window."
            break
        match = match_motion(frames[index - 1], frames[index], tracked, radius,
                             allow_ambiguous=allow_ambiguous, context=context)
        if "reason" in match:
            reason = match["reason"]
            break
        if math.hypot(match["dx"] * km_x, match["dy"] * km_y) > MAX_SPEED_KM_DAY:
            reason = "Apparent movement exceeds the 25 km/day search limit."
            break
        samples.append({**match, "from_date": dates[index - 1].isoformat(),
                        "to_date": dates[index].isoformat()})
        tracked = ndimage.shift(tracked, (-match["dy"], -match["dx"]),
                                order=0, mode="constant", cval=0)
    if len(samples) < (1 if allow_ambiguous else 2):
        return {"status": "insufficient", "reason": reason, "samples": samples}
    vectors = np.array([[s["dx"], s["dy"]] for s in samples], dtype=float)
    dx, dy = np.median(vectors, axis=0)
    deviations = (vectors - [dx, dy]) * [km_x, km_y]
    spread = float(np.sqrt(np.mean(np.sum(deviations ** 2, axis=1))))
    speed = math.hypot(dx * km_x, dy * km_y)
    inconsistent = spread > max(2 * max(km_x, km_y), 0.5 * speed)
    if inconsistent and not allow_ambiguous:
        return {"status": "insufficient", "reason": "Recent motion estimates disagree.",
                "samples": samples}
    ambiguities = [s["ambiguity"] for s in samples if s.get("ambiguity")]
    if len(samples) < 2:
        ambiguities.append("Only one daily pair supports this candidate.")
    if inconsistent:
        ambiguities.append("Recent motion estimates disagree.")
    result = {
        "status": "ambiguous" if ambiguities else "estimated",
        "reason": " ".join(dict.fromkeys(ambiguities)) if ambiguities else
                  "Apparent chlorophyll-pattern motion, not measured currents.",
        "dx": float(dx), "dy": float(dy), "speed_km_day": speed,
        "bearing_deg": math.degrees(math.atan2(dx * km_x, -dy * km_y)) % 360 if speed else None,
        "spread_km": spread + 0.5 * math.hypot(km_x, km_y),
        "correlation": min(s["correlation"] for s in samples), "samples": samples,
    }
    if allow_ambiguous:
        candidates = [{"dx": float(dx), "dy": float(dy)}]
        for candidate in samples[0].get("candidates", []) + samples:
            vector = {"dx": candidate["dx"], "dy": candidate["dy"]}
            if vector not in candidates and math.hypot(
                    vector["dx"] * km_x, vector["dy"] * km_y) <= MAX_SPEED_KM_DAY:
                candidates.append(vector)
        result["candidates"] = candidates[:6]
    return result


def local_cells(frames, dates, labels, label, patch_id, lats, lons, manifest, cell_km):
    """Partition a bloom into sampled cells, each with its own local match window."""
    km_y = 6371.0088 * math.radians(abs(float(np.median(np.diff(lats)))))
    km_lon = 6371.0088 * math.radians(abs(float(np.median(np.diff(lons)))))
    km_x = km_lon * math.cos(math.radians(float(np.mean(lats))))
    rows, cols = max(2, round(cell_km / km_y)), max(2, round(cell_km / km_x))
    west, south, east, north = manifest["map_bbox"]
    px_x = abs(float(np.median(np.diff(lons)))) * manifest["map_width"] / (east - west)
    px_y = abs(float(np.median(np.diff(lats)))) * manifest["map_height"] / (north - south)
    cells = []
    for y0 in range(0, labels.shape[0], rows):
        y1 = min(y0 + rows, labels.shape[0])
        for x0 in range(0, labels.shape[1], cols):
            x1 = min(x0 + cols, labels.shape[1])
            fragment = labels[y0:y1, x0:x1] == label
            if not fragment.any():
                continue
            patch = np.zeros_like(labels, dtype=bool)
            patch[y0:y1, x0:x1] = fragment
            yy, xx = np.where(patch)
            lat, lon = float(lats[yy].mean()), float(lons[xx].mean())
            anchor = np.argmin((lats[yy] - lat) ** 2 + (lons[xx] - lon) ** 2)
            motion = track_patch(frames, dates, patch,
                                 km_lon * math.cos(math.radians(lat)), km_y,
                                 allow_ambiguous=True, context=7)
            if motion["status"] != "insufficient":
                motion["map_dx"], motion["map_dy"] = motion["dx"] * px_x, motion["dy"] * px_y
            cells.append({
                "patch_id": patch_id, "source_label": int(label),
                "bounds": [y0, y1, x0, x1],
                "x": (float(lons[xx[anchor]]) - west) * manifest["map_width"] / (east - west),
                "y": (north - float(lats[yy[anchor]])) * manifest["map_height"] / (north - south),
                "width": (x1 - x0) * px_x, "height": (y1 - y0) * px_y,
                "mean": float(frames[-1][patch].mean()), "max": float(frames[-1][patch].max()),
                "motion": motion,
            })
    return cells


def project_patch(patch: np.ndarray, water: np.ndarray, dx: float, dy: float):
    projected = ndimage.shift(patch, (dy, dx), order=0, mode="constant", cval=0)
    clipped = int(patch.sum() - (projected & water).sum())
    return projected & water, clipped


def read_window(bundle: Path, date: dt.date, manifest: dict):
    """Read only the trailing dates, on the primary product's native grid."""
    with nc.Dataset(bundle / "raw/chlorophyll.nc") as dataset:
        time = dataset["time"]
        all_dates = [dt.date(d.year, d.month, d.day) for d in nc.num2date(
            time[:], time.units, calendar=getattr(time, "calendar", "standard"))]
        if date not in all_dates:
            raise ValueError(f"No primary chlorophyll observation for {date}.")
        selected = sorted((d, i) for i, d in enumerate(all_dates)
                          if 0 <= (date - d).days < WINDOW_DAYS)
        lats = np.asarray(dataset["latitude"][:], dtype=float)
        lons = np.asarray(dataset["longitude"][:], dtype=float)
        lat_order, lon_order = np.argsort(lats)[::-1], np.argsort(lons)
        lats, lons = lats[lat_order], lons[lon_order]
        for axis in (lats, lons):
            steps = np.diff(axis)
            if len(steps) < 1 or not np.all(np.isfinite(axis)) or not np.allclose(
                    steps, np.median(steps), rtol=0.01, atol=1e-6) or np.median(steps) == 0:
                raise ValueError("Tracking requires a regular latitude/longitude grid.")
        values = dataset["chlor_a"]
        units = getattr(values, "units", "").replace(" ", "").lower()
        if units not in {"mgm-3", "mgm^-3", "mg/m3", "mg/m^3"}:
            raise ValueError(f"Expected chlorophyll in mg/m^3, found units {units!r}.")
        if values.dimensions != ("time", "altitude", "latitude", "longitude"):
            # Some locally acquired products use depth rather than altitude.
            if values.dimensions != ("time", "depth", "latitude", "longitude"):
                raise ValueError(f"Unsupported chlorophyll dimensions: {values.dimensions}")
        frames = [np.ma.filled(values[i, 0], np.nan).astype(float)[lat_order][:, lon_order]
                  for _, i in selected]

    west, south, east, north = manifest["map_bbox"]
    if east <= west:
        raise ValueError("Bloom tracking does not yet support dateline-crossing maps.")
    height, width = int(manifest["map_height"]), int(manifest["map_width"])
    with np.load(bundle / "curated/basemap_fields.npz") as fields:
        land = fields["land_mask"]
    if land.shape != (height, width):
        raise ValueError("Land mask dimensions do not match the displayed map.")
    gx, gy = np.meshgrid((lons - west) * width / (east - west),
                         (north - lats) * height / (north - south))
    in_bounds = (gx >= 0) & (gx < width) & (gy >= 0) & (gy < height)
    water = in_bounds & ~land[np.clip(gy.astype(int), 0, height - 1),
                              np.clip(gx.astype(int), 0, width - 1)]
    frames = [np.where(water & (frame > 0), frame, np.nan) for frame in frames]
    return frames, [d for d, _ in selected], lats, lons, water


def map_mask(mask: np.ndarray, lats: np.ndarray, lons: np.ndarray,
             manifest: dict, land: np.ndarray) -> np.ndarray:
    west, south, east, north = manifest["map_bbox"]
    width, height = int(manifest["map_width"]), int(manifest["map_height"])
    lon, lat = np.meshgrid(west + np.arange(width) * (east - west) / width,
                          north - np.arange(height) * (north - south) / height)
    sample = RegularGridInterpolator((lats[::-1], lons), mask[::-1].astype(float),
                                     method="nearest", bounds_error=False, fill_value=0)
    return (sample((lat, lon)) > 0) & ~land


def save_overlay(mask: np.ndarray, path: Path, *, projected: bool = False,
                 uncertain: bool = False) -> None:
    edge = mask & ~ndimage.binary_erosion(mask)
    rgba = np.zeros(mask.shape + (4,), dtype=np.uint8)
    if projected:
        rgba[mask] = (195, 115, 255, 35) if uncertain else (255, 180, 70, 40)
        yy, xx = np.indices(mask.shape)
        edge &= (xx + yy) % 10 < 6
    rgba[edge] = ((195, 115, 255, 180) if uncertain else (255, 180, 70, 230)) if projected else (90, 245, 255, 235)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".png", delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        Image.fromarray(rgba).save(temporary_path)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def analyze(bundle: Path, date: dt.date, threshold: float, cache_root: Path, *,
            edge_floor: float | None = None, enhancement: float = 0.1,
            cell_km: float = 8.0, horizon: int = 1, zones: list | None = None) -> dict:
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("Chlorophyll threshold must be finite and greater than zero.")
    if not math.isfinite(cell_km) or not 4 <= cell_km <= 30:
        raise ValueError("Motion cell size must be between 4 and 30 km.")
    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon not in (1, 2, 3):
        raise ValueError("Projection horizon must be 1, 2, or 3 days.")
    zones = validate_zones([] if zones is None else zones)
    bundle = bundle.resolve()
    inputs = [bundle / p for p in ("raw/chlorophyll.nc", "frames/manifest.json",
                                   "curated/basemap_fields.npz")]
    for path in inputs:
        if not path.is_file():
            raise ValueError(f"Bloom analysis requires local input: {path.name}")
    identity = [(str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in inputs]
    key = hashlib.sha256(json.dumps([ALGORITHM_VERSION, identity, date.isoformat(),
                                    threshold, edge_floor, enhancement, cell_km,
                                    horizon, zones]).encode()).hexdigest()[:24]
    output = cache_root.resolve() / key
    result_path = output / "result.json"
    if result_path.exists():
        cached = json.loads(result_path.read_text())
        images = [cached["observed_path"], cached["grid_path"]] + [
            p["projection_path"] for p in cached["patches"] if p["projection_path"]]
        images += [p["possible_projection_path"] for p in cached["patches"]
                   if p["possible_projection_path"]]
        if all(Path(path).is_file() for path in images):
            return cached
    manifest = json.loads(inputs[1].read_text())
    frames, dates, lats, lons, water = read_window(bundle, date, manifest)
    current = frames[-1]
    labels = segment(current, water, threshold, edge_floor=edge_floor, enhancement=enhancement)
    with np.load(inputs[2]) as fields:
        land = fields["land_mask"]
    lat_step = abs(float(np.median(np.diff(lats))))
    lon_step = abs(float(np.median(np.diff(lons))))
    km_y = 6371.0088 * math.radians(lat_step)
    km_lon = 6371.0088 * math.radians(lon_step)
    cell_areas = (6371.0088 ** 2 * math.radians(lon_step)
                  * np.abs(np.sin(np.deg2rad(lats + lat_step / 2))
                           - np.sin(np.deg2rad(lats - lat_step / 2))))
    output.mkdir(parents=True, exist_ok=True)
    save_overlay(map_mask(labels > 0, lats, lons, manifest, land), output / "observed.png")
    west, south, east, north = manifest["map_bbox"]
    patches = []
    cells = []
    counts = np.bincount(labels.ravel())
    ids = sorted(np.flatnonzero(counts[1:]) + 1, key=lambda i: -counts[i])
    for number, label in enumerate(ids, 1):
        patch = labels == label
        yy, xx = np.where(patch)
        latitude, longitude = float(np.mean(lats[yy])), float(np.mean(lons[xx]))
        representative = np.argmin((lats[yy] - latitude) ** 2 + (lons[xx] - longitude) ** 2)
        marker_lat, marker_lon = float(lats[yy[representative]]), float(lons[xx[representative]])
        km_x = km_lon * math.cos(math.radians(latitude))
        motion = track_patch(frames, dates, patch, km_x, km_y, allow_ambiguous=True)
        projection_path, possible_path, clipped = None, None, 0
        if motion["status"] != "insufficient":
            motion["map_dx"] = (motion["dx"] * lon_step
                                * manifest["map_width"] / (east - west))
            motion["map_dy"] = (motion["dy"] * lat_step
                                * manifest["map_height"] / (north - south))
        patch_cells = local_cells(frames, dates, labels, label, number, lats, lons, manifest, cell_km)
        cells.extend(patch_cells)
        supported, possible, clipped = extrapolate_cells(
            patch_cells, labels, water & np.isfinite(current), horizon)
        if supported.any():
            path = output / f"projection_{number}.png"
            save_overlay(map_mask(supported, lats, lons, manifest, land), path, projected=True)
            projection_path = str(path)
        if possible.any():
            path = output / f"possible_{number}.png"
            save_overlay(map_mask(possible, lats, lons, manifest, land), path,
                         projected=True, uncertain=True)
            possible_path = str(path)
        patches.append({
            "id": number, "area_km2": float(cell_areas[yy].sum()),
            "mean": float(current[patch].mean()), "max": float(current[patch].max()),
            "x": (marker_lon - west) * manifest["map_width"] / (east - west),
            "y": (north - marker_lat) * manifest["map_height"] / (north - south),
            "motion": motion, "projection_path": projection_path, "clipped_cells": clipped,
            "possible_projection_path": possible_path,
        })
    grid = np.zeros_like(water)
    for cell in cells:
        y0, y1, x0, x1 = cell["bounds"]
        fragment = labels[y0:y1, x0:x1] == cell["source_label"]
        grid[y0:y1, x0:x1] |= fragment & ~ndimage.binary_erosion(fragment)
    save_overlay(map_mask(grid, lats, lons, manifest, land), output / "cells.png")
    result = {
        "date": date.isoformat(), "projection_date": (date + dt.timedelta(days=horizon)).isoformat(),
        "horizon": horizon, "edge_floor": edge_floor, "enhancement": enhancement,
        "cell_km": cell_km, "cells": cells, "grid_path": str(output / "cells.png"),
        "alerts": evaluate_zones(zones, cells, labels, current, water, lats, lons,
                                date, MAX_SPEED_KM_DAY),
        "threshold": threshold,
        "source": "Primary chlorophyll product (may be provider-interpolated); native-grid marine cells only",
        "window_dates": [d.isoformat() for d in dates], "min_pixels": MIN_PIXELS,
        "coverage": float(np.isfinite(current).sum() / water.sum()) if water.any() else 0.0,
        "observed_path": str(output / "observed.png"), "patches": patches,
    }
    serialized = json.dumps(result, allow_nan=False)
    with tempfile.NamedTemporaryFile(mode="w", dir=output, suffix=".json", delete=False) as temporary:
        temporary_path = Path(temporary.name)
        temporary.write(serialized)
    try:
        temporary_path.replace(result_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return result


def main() -> int:
    try:
        request = json.loads(sys.stdin.readline())
        cache_root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "fosspulser/bloom"
        result = analyze(Path(request["bundle"]), dt.date.fromisoformat(request["date"]),
                         float(request["threshold"]), cache_root,
                         edge_floor=request.get("edge_floor"),
                         enhancement=request.get("enhancement", 0.1),
                         cell_km=request.get("cell_km", 8.0), horizon=request.get("horizon", 1),
                         zones=request.get("zones"))
        print(json.dumps(result, allow_nan=False))
        return 0
    except (ValueError, KeyError, OSError, RuntimeError) as error:
        print(f"Bloom analysis failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
