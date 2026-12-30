"""Build daily turbidity overlays on the detailed map's pixel grid.

Input is the optional cloud-masked Copernicus L3 red remote-sensing reflectance
at 670 nm (``raw/turbidity.nc``, variable ``rrs670``, sr-1). Red reflectance
rises with suspended sediment, so it is a turbidity proxy, not a calibrated
turbidity or suspended-matter concentration.

Each frame uses only that date's observations. Cloudy or unobserved cells
stay transparent: there is no spatial or temporal filling. Clear water is
almost transparent, so river plumes stand out over the other layers.

Writes ``frames/turb/turb_NNN.png`` and ``frames/turbidity_stats.json``.

Run: `pixi run python pipeline/build_turbidity_layers.py`
"""
from __future__ import annotations

import datetime as dt
import json

import netCDF4 as nc
import numpy as np
from PIL import Image
from scipy.interpolate import RegularGridInterpolator

from pipeline.config import DATA_CURATED, DATA_FRAMES, MAP_HEIGHT, MAP_WIDTH, TURBIDITY_NC
from pipeline.projection import DEFAULT as proj

STATS_JSON = DATA_FRAMES / "turbidity_stats.json"
FIELDS_NPZ = DATA_CURATED / "basemap_fields.npz"

# log10 Rrs(670) in sr-1: about -3.7 is clear offshore water, -2 a very turbid plume.
RAMP = [
    (-3.7, np.array([31, 18, 54])),
    (-3.1, np.array([96, 62, 44])),
    (-2.6, np.array([196, 136, 62])),
    (-2.0, np.array([252, 230, 170])),
]
ALPHA_FROM, ALPHA_TO = -3.5, -2.3   # transparent below ALPHA_FROM, near-opaque from ALPHA_TO


def colormap(log_val: np.ndarray) -> np.ndarray:
    log_val = np.clip(log_val, RAMP[0][0], RAMP[-1][0])
    out = np.zeros(log_val.shape + (3,), dtype=np.float64)
    for (t0, c0), (t1, c1) in zip(RAMP, RAMP[1:]):
        mask = (log_val >= t0) & (log_val <= t1)
        frac = (log_val[mask] - t0) / (t1 - t0)
        out[mask] = c0[None, :] * (1 - frac[:, None]) + c1[None, :] * frac[:, None]
    return out


def alpha_for(log_val: np.ndarray, valid: np.ndarray) -> np.ndarray:
    ramp = np.clip((log_val - ALPHA_FROM) / (ALPHA_TO - ALPHA_FROM), 0.0, 1.0)
    return np.where(valid, 0.9 * ramp, 0.0)


def read_dataset(path) -> dict:
    dataset = nc.Dataset(path)
    time_var = dataset.variables["time"]
    raw_dates = nc.num2date(time_var[:], units=time_var.units, calendar=getattr(time_var, "calendar", "standard"))
    values = np.ma.filled(dataset.variables["rrs670"][:], np.nan).astype(np.float32)
    if values.ndim == 4:      # a provider altitude/depth axis of length 1
        values = values[:, 0]
    return {
        "dates": [dt.date(value.year, value.month, value.day) for value in raw_dates],
        "lats": np.asarray(dataset.variables["latitude"][:], dtype=np.float64),
        "lons": np.asarray(dataset.variables["longitude"][:], dtype=np.float64),
        "values": values,
    }


def sample_frame(source: dict, index: int, out_lat: np.ndarray, out_lon: np.ndarray) -> np.ndarray:
    """Nearest source cell, no filling: a cloudy source cell stays NaN."""
    order = np.argsort(source["lats"])
    frame = source["values"][index][order]
    return RegularGridInterpolator((source["lats"][order], source["lons"]), frame, method="nearest",
                                   bounds_error=False, fill_value=np.nan)((out_lat, out_lon))


def main() -> None:
    source = read_dataset(TURBIDITY_NC)
    ocean = ~np.load(FIELDS_NPZ)["land_mask"]
    gx, gy = np.meshgrid(np.arange(MAP_WIDTH), np.arange(MAP_HEIGHT))
    out_lon, out_lat = proj.px_to_lonlat(gx, gy)
    (DATA_FRAMES / "turb").mkdir(parents=True, exist_ok=True)
    stats = []
    for index, date in enumerate(source["dates"]):
        sampled = sample_frame(source, index, out_lat, out_lon)
        valid = np.isfinite(sampled) & (sampled > 0) & ocean
        with np.errstate(invalid="ignore", divide="ignore"):
            log_val = np.where(valid, np.log10(np.where(sampled > 0, sampled, 1.0)), np.nan)
        rgba = np.concatenate([colormap(np.nan_to_num(log_val, nan=RAMP[0][0])),
                               (alpha_for(log_val, valid) * 255)[..., None]], axis=-1).astype(np.uint8)
        filename = DATA_FRAMES / "turb" / f"turb_{index:03d}.png"
        Image.fromarray(rgba, "RGBA").save(filename)
        values = sampled[valid]
        sea = int(ocean.sum())
        stats.append({
            "index": index,
            "date": date.isoformat(),
            "mean": float(np.mean(values)) if values.size else None,
            "min": float(np.min(values)) if values.size else None,
            "max": float(np.max(values)) if values.size else None,
            "path": str(filename.relative_to(DATA_FRAMES)),
            "units": "sr-1 (Rrs 670 nm, turbidity proxy)",
            "observed_pixels": int(values.size),
            "observed_fraction": values.size / sea if sea else None,
        })
        print(f"[turbidity-layer] {date}: {values.size} observed sea pixels")
    STATS_JSON.write_text(json.dumps(stats, indent=2))
    print(f"[turbidity-layer] wrote {len(stats)} frames + {STATS_JSON}")


if __name__ == "__main__":
    main()
