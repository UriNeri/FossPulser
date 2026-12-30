"""Offline storm-response analysis: is a river flood followed by a coastal change?

Ported from the Israel River Pulse analysis (S. Lazar, scripts 03 and 07). For a
bundle that holds daily river flow (``river_flow`` source) and chlorophyll, it asks
whether sea cells near river mouths change more after high-flow events than an
offshore reference, and whether that holds on clear-sky (L3) days and for the
turbidity proxy when those optional layers exist.

Method
* River mouths: outlet reaches (``curated/river_flow_outlets.npz``) whose downstream
  end is within MOUTH_KM of the sea, with at least MIN_UPLAND km2 upstream and a peak
  of at least MIN_PEAK m3/s. Mouths closer than CLUSTER_KM are merged (larger kept).
  Mouths with the same GloFAS series are one mouth: zones joined, flow counted once.
* Coastal signal, per mouth and day: median of the field (log10) in sea cells within
  NEAR_KM of the mouth, minus the median in an offshore strip REF_KM from the coast at
  the same latitude (+- REF_LAT). This removes basin-wide change unrelated to rivers.
  A 45-day running median is then removed (the rest of the seasonal cycle).
* Flow events: up-crossings of a mouth's own 95th percentile (and >= 0.5 m3/s), at
  least SEP days apart. Events of all mouths within STORM_GAP days are one storm.
  Each event window is taken relative to days -10..-3; a storm's change is the mean
  over days 0..8, averaged over its mouths. The result averages over storms.
* Null: every event date of every mouth is shifted by the same random amount (whole
  years +- 15 days when there are 3+ years), so storms stay clustered and the season
  aligned. The p-value is the share of null runs at least as large as observed.

* Waves (when the bundle has the ``waves`` source): storms bring rain and rough seas
  together, and waves alone can stir up sediment. The wave driver is log10 of the mean
  significant wave height near the mouth over the day and the WAVE_DAYS - 1 days before,
  minus its own 45-day running median. Its effect on each layer is one slope, fitted over
  all mouths on quiet days only: no mouth above its flood threshold, and none within
  days -3..8 of a flood event. Slope x driver is then removed from every day and the same
  composite is rerun (``wave_adjusted``). Its interval covers the storms and the slope.
  This assumes waves act during floods as they do on quiet days; ``wave_effect`` warns
  when flood-day waves exceed anything in the quiet days. Unadjusted results are unchanged.

This is an association, not proof of cause. Flows are modelled (GloFAS); gap-filled
L4 chlorophyll is weakly constrained on cloudy storm days (compare the L3 result);
near river mouths, satellite chlorophyll can partly be sediment or CDOM (compare the
turbidity result). Nothing in the bundle is modified.

Run: ``pixi run python -m pipeline.storm_response --bundle /path/to/bundle [--out result.json]``
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np

MOUTH_KM, CLUSTER_KM, NEAR_KM = 4.0, 8.0, 12.0
REF_KM, REF_LAT = (40.0, 90.0), 0.2
MIN_UPLAND, MIN_PEAK = 50.0, 1.0
PRE, POST, SEP = 10, 20, 7
SMOOTH = 45
STORM_GAP = 3
RESPONSE = (0, 8)          # days averaged for a storm's change
MIN_SEEN = 0.25            # share of a zone's cells that must be observed on a day (L3 layers)
N_PERM = 1000
WAVE_DAYS = 3              # days averaged for the wave driver: the day itself and those before
QUIET_PRE = 3              # days before a flood event left out of the wave fit
MIN_QUIET_DAYS = 30
SLOPE_BLOCK = 10           # days per block when resampling the wave slope
WAVE_KM = 25.0             # a mouth with no wave cell this close gets no wave driver

LAYERS = {   # name -> (raw file, variable)
    "chlorophyll": ("chlorophyll.nc", "chlor_a"),
    "chlorophyll_l3": ("chlorophyll_l3.nc", "chlor_a"),
    "turbidity": ("turbidity.nc", "rrs670"),
}
CAVEAT = ("An association, not proof of cause. Modelled flows (GloFAS); gap-filled L4 chlorophyll is weakly "
          "constrained on cloudy storm days; near mouths, satellite chlorophyll can partly be sediment or CDOM.")


# ---------------------------------------------------------------- pure numpy parts

def km_grid(lat: np.ndarray, lon: np.ndarray) -> tuple[float, float]:
    mid = float(np.mean(lat))
    return abs(float(lat[1] - lat[0])) * 110.57, abs(float(lon[1] - lon[0])) * np.cos(np.radians(mid)) * 111.32


def running_median(values: np.ndarray, size: int = SMOOTH) -> np.ndarray:
    import pandas as pd
    return pd.Series(values).rolling(size, center=True, min_periods=max(5, size // 4)).median().to_numpy()


def anomaly(near: np.ndarray, ref: np.ndarray) -> np.ndarray:
    a = near - ref
    return a - running_median(a)


def same_flow(a: np.ndarray, b: np.ndarray) -> bool:
    return bool(np.allclose(a, b, rtol=0.02, atol=0.01))


def flow_groups(q: np.ndarray) -> np.ndarray:
    labels: list[int] = []
    for i in range(len(q)):
        labels.append(next((j for j in range(i) if labels[j] == j and same_flow(q[i], q[j])), i))
    return np.array(labels, int)


def find_events(q: np.ndarray) -> np.ndarray:
    T = len(q)
    threshold = flood_threshold(q)
    up = np.flatnonzero((q[1:] >= threshold) & (q[:-1] < threshold)) + 1
    keep, last = [], -10 ** 9
    for day in up:
        if day - last >= SEP and day >= PRE and day + POST < T:
            keep.append(int(day))
            last = day
    return np.array(keep, int)


def storms(events: list[np.ndarray], gap: int = STORM_GAP) -> list[list[int]]:
    days = sorted(int(d) for e in events for d in e)
    groups: list[list[int]] = []
    for day in days:
        if groups and day - groups[-1][-1] <= gap:
            groups[-1].append(day)
        else:
            groups.append([day])
    return groups


def _window(series: np.ndarray, day: int) -> np.ndarray:
    w = series[day - PRE:day + POST + 1]
    with np.errstate(all="ignore"):
        return w - np.nanmean(w[:PRE - 2])          # relative to days -10..-3


def storm_composite(anom: np.ndarray, events: list[np.ndarray], groups: list[list[int]]) -> np.ndarray:
    """(n_storms, PRE+POST+1): per storm, the mean window over the mouths that had an event in it."""
    index = {d: g for g, days in enumerate(groups) for d in days}
    acc: list[list[np.ndarray]] = [[] for _ in groups]
    for series, ev in zip(anom, events):
        for day in ev:
            acc[index[int(day)]].append(_window(series, int(day)))
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            return np.array([np.nanmean(w, 0) for w in acc])


def storm_change(composite: np.ndarray) -> np.ndarray:
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmean(composite[:, PRE + RESPONSE[0]:PRE + RESPONSE[1] + 1], axis=1)


def draw_shift(T: int, rng: np.random.Generator) -> int:
    years = T // 365
    if years >= 3:
        return int(rng.integers(1, years)) * 365 + int(rng.integers(-15, 16))
    return int(rng.integers(30, T - 30))


def null_changes(anom: np.ndarray, events: list[np.ndarray], rng: np.random.Generator, n: int) -> np.ndarray:
    T = anom.shape[1]
    out = []
    for _ in range(n):
        shift = draw_shift(T, rng)
        moved = [np.array([(int(d) + shift) % T for d in ev if PRE <= (int(d) + shift) % T < T - POST], int)
                 for ev in events]
        groups = storms(moved)
        if groups:
            change = storm_change(storm_composite(anom, moved, groups))
            if np.isfinite(change).any():
                out.append(float(np.nanmean(change)))
    return np.array(out)


def summarise(anom: np.ndarray, events: list[np.ndarray], rng: np.random.Generator, n_perm: int) -> dict:
    groups = storms(events)
    result: dict = {"n_events": int(sum(len(e) for e in events)), "n_storms": len(groups)}
    if len(groups) < 3:
        result["note"] = "fewer than 3 storms: no result"
        return result
    comp = storm_composite(anom, events, groups)
    change = storm_change(comp)
    usable = change[np.isfinite(change)]
    if len(usable) < 3:
        result["note"] = "fewer than 3 storms with data in the response window: no result"
        return result
    boot = rng.choice(usable, size=(2000, len(usable))).mean(1)
    null = null_changes(anom, events, rng, n_perm)
    mean = float(usable.mean())
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        curve = np.nanmean(comp, 0)
    result.update({
        "n_storms_with_data": int(len(usable)),
        "mean_change_log10": mean,
        "ci95_log10": [float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))],
        "share_of_storms_up": float((usable > 0).mean()),
        "p_value": float((1 + (null >= mean).sum()) / (1 + len(null))) if len(null) else None,
        "n_null": int(len(null)),
        "composite_days": list(range(-PRE, POST + 1)),
        "composite_mean_log10": [None if not np.isfinite(v) else float(v) for v in curve],
    })
    return result


# ---------------------------------------------------------------- waves

def flood_threshold(q: np.ndarray) -> float:
    return max(float(np.nanpercentile(q, 95)), 0.5)


def wave_driver(height: np.ndarray) -> np.ndarray:
    """(mouths, days) wave height in metres -> log10 of its trailing mean, minus the running median."""
    import pandas as pd
    trailing = pd.DataFrame(height.T).rolling(WAVE_DAYS, min_periods=1).mean().to_numpy().T
    with np.errstate(invalid="ignore", divide="ignore"):
        logged = np.where(trailing > 0, np.log10(trailing), np.nan)
    return np.stack([row - running_median(row) for row in logged])


def quiet_days(q: np.ndarray, events: list[np.ndarray]) -> np.ndarray:
    """Days with no mouth in flood and no flood response under way at any mouth."""
    quiet = ~np.any([row >= flood_threshold(row) for row in q], axis=0)
    for day in {int(d) for ev in events for d in ev}:
        quiet[max(0, day - QUIET_PRE):day + RESPONSE[1] + 1] = False
    return quiet


def fit_wave_effect(anom: np.ndarray, driver: np.ndarray, quiet: np.ndarray,
                    rng: np.random.Generator, n_boot: int = 2000) -> dict | None:
    """One slope over all mouths (each about its own mean), with block-resampled draws of it."""
    use = np.isfinite(anom) & np.isfinite(driver) & quiet
    days = np.flatnonzero(use.any(0))
    if len(days) < MIN_QUIET_DAYS:
        return None
    count = np.maximum(use.sum(1, keepdims=True), 1)
    x = np.where(use, driver, 0.0)
    y = np.where(use, anom, 0.0)
    x = np.where(use, x - x.sum(1, keepdims=True) / count, 0.0)
    y = np.where(use, y - y.sum(1, keepdims=True) / count, 0.0)
    xy, xx = (x * y).sum(0), (x * x).sum(0)
    if xx.sum() <= 0:
        return None
    starts = np.arange(0, anom.shape[1], SLOPE_BLOCK)
    block_xy, block_xx = np.add.reduceat(xy, starts), np.add.reduceat(xx, starts)
    filled = np.flatnonzero(block_xx > 0)
    picks = rng.choice(filled, size=(n_boot, len(filled)))
    norm = np.sqrt(xx.sum() * (y * y).sum())
    return {"slope": float(xy.sum() / xx.sum()), "draws": block_xy[picks].sum(1) / block_xx[picks].sum(1),
            "correlation": float(xy.sum() / norm) if norm > 0 else None, "n_days": int(len(days))}


def wave_adjusted(anom: np.ndarray, driver: np.ndarray, events: list[np.ndarray], quiet: np.ndarray,
                  n_perm: int, seed: int) -> dict:
    """Rerun the storm composite with the wave effect, learned on quiet days, removed."""
    rng = np.random.default_rng(seed)
    fit = fit_wave_effect(anom, driver, quiet, rng)
    if fit is None:
        return {"wave_effect": {"note": f"fewer than {MIN_QUIET_DAYS} usable quiet days: waves not removed"}}
    in_response = np.zeros(anom.shape, bool)
    for row, ev in zip(in_response, events):
        for day in ev:
            row[day + RESPONSE[0]:day + RESPONSE[1] + 1] = True
    usable = np.isfinite(anom) & np.isfinite(driver)
    flood_waves = driver[usable & in_response]
    beyond = float((flood_waves > driver[usable & quiet].max()).mean()) if flood_waves.size else 0.0
    effect = {"slope": fit["slope"], "slope_ci95": [float(v) for v in np.percentile(fit["draws"], [2.5, 97.5])],
              "correlation": fit["correlation"], "n_quiet_days": fit["n_days"],
              "share_of_flood_days_beyond_quiet_range": beyond}
    if beyond > 0:
        effect["warning"] = "some flood days had rougher seas than any quiet day: the adjustment extrapolates there"
    adjusted = summarise(anom - fit["slope"] * driver, events, rng, n_perm)
    if "ci95_log10" in adjusted:
        # The composite is linear, so each slope draw shifts a storm's change by slope x its wave change.
        groups = storms(events)
        raw = storm_change(storm_composite(np.where(usable, anom, np.nan), events, groups))
        rough = storm_change(storm_composite(np.where(usable, driver, np.nan), events, groups))
        finite = np.isfinite(raw) & np.isfinite(rough)
        raw, rough = raw[finite], rough[finite]
        picks = rng.integers(0, len(raw), size=(len(fit["draws"]), len(raw)))
        means = raw[picks].mean(1) - fit["draws"] * rough[picks].mean(1)
        adjusted["ci95_log10"] = [float(v) for v in np.percentile(means, [2.5, 97.5])]
    return {"wave_effect": effect, "wave_adjusted": adjusted}


# ---------------------------------------------------------------- bundle input

def _dates(dataset) -> list[str]:
    import netCDF4 as nc
    t = dataset.variables["time"]
    values = nc.num2date(t[:], units=t.units, calendar=getattr(t, "calendar", "standard"))
    return [dt.date(v.year, v.month, v.day).isoformat() for v in values]


def _slice(variable, index: int) -> np.ndarray:
    data = variable[index]
    data = data[0] if data.ndim == 3 else data
    return np.ma.filled(data, np.nan).astype(np.float32)


def sea_mask(variable, n_days: int) -> np.ndarray:
    """Cells that hold a value on almost every sampled day of the gap-free product."""
    sample = np.unique(np.linspace(0, n_days - 1, min(n_days, 60)).astype(int))
    seen = np.mean([np.isfinite(_slice(variable, i)) for i in sample], axis=0)
    return seen > 0.98


def find_mouths(outlets: dict, sea: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> list[dict]:
    from scipy.ndimage import distance_transform_edt
    ky, kx = km_grid(lat, lon)
    dsea = distance_transform_edt(~sea, sampling=(ky, kx))
    order = np.argsort(-outlets["upland"])
    chosen: list[int] = []

    def km(a, b):
        return np.hypot((outlets["lon"][a] - outlets["lon"][b]) * np.cos(np.radians(outlets["lat"][a])) * 111.32,
                        (outlets["lat"][a] - outlets["lat"][b]) * 110.57)

    dlat, dlon = float(lat[1] - lat[0]), float(lon[1] - lon[0])
    for k in order:
        iy = int(round((outlets["lat"][k] - lat[0]) / dlat))
        ix = int(round((outlets["lon"][k] - lon[0]) / dlon))
        if not (0 <= iy < len(lat) and 0 <= ix < len(lon)):
            continue
        if (dsea[iy, ix] <= MOUTH_KM and outlets["upland"][k] >= MIN_UPLAND
                and np.nanmax(outlets["flow"][k]) >= MIN_PEAK and all(km(k, m) > CLUSTER_KM for m in chosen)):
            chosen.append(int(k))
    return [{"index": k, "lon": float(outlets["lon"][k]), "lat": float(outlets["lat"][k]),
             "upland_km2": float(outlets["upland"][k])} for k in chosen]


def zone_masks(mouths: list[dict], sea: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> list[tuple]:
    from scipy.ndimage import distance_transform_edt
    ky, kx = km_grid(lat, lon)
    dcoast = distance_transform_edt(sea, sampling=(ky, kx))
    LON, LAT = np.meshgrid(lon, lat)
    out = []
    for m in mouths:
        dx = (LON - m["lon"]) * np.cos(np.radians(m["lat"])) * 111.32
        dy = (LAT - m["lat"]) * 110.57
        near = sea & (np.hypot(dx, dy) <= NEAR_KM)
        ref = sea & (dcoast >= REF_KM[0]) & (dcoast <= REF_KM[1]) & (np.abs(LAT - m["lat"]) <= REF_LAT)
        out.append((near, ref))
    return out


def zone_series(path: Path, variable_name: str, masks: list[tuple], dates: list[str],
                min_seen: float) -> np.ndarray:
    """(2, mouths, days) median log10 of the field in near and reference zones, on the flow's dates."""
    import netCDF4 as nc
    out = np.full((2, len(masks), len(dates)), np.nan)
    position = {d: i for i, d in enumerate(dates)}
    with nc.Dataset(path) as dataset:
        variable = dataset.variables[variable_name]
        for index, date in enumerate(_dates(dataset)):
            t = position.get(date)
            if t is None:
                continue
            frame = _slice(variable, index)
            with np.errstate(invalid="ignore", divide="ignore"):
                logged = np.where(frame > 0, np.log10(frame), np.nan)
            for m, (near, ref) in enumerate(masks):
                for z, mask in enumerate((near, ref)):
                    values = logged[mask]
                    finite = values[np.isfinite(values)]
                    if values.size and finite.size >= max(1, min_seen * values.size):
                        out[z, m, t] = np.median(finite)
    return out


def wave_series(path: Path, groups: list[list[dict]], dates: list[str]) -> np.ndarray:
    """(flow groups, days) daily mean wave height near each group's mouths, on the flow's dates.

    The wave grid is about 4 km, so a mouth with no sea cell within NEAR_KM takes its
    nearest one, up to WAVE_KM away.
    """
    import netCDF4 as nc
    out = np.full((len(groups), len(dates)), np.nan)
    position = {d: i for i, d in enumerate(dates)}
    with nc.Dataset(path) as dataset:
        height = np.ma.filled(dataset.variables["hs_mean"][:], np.nan).astype(float)
        LON, LAT = np.meshgrid(np.asarray(dataset.variables["longitude"][:], float),
                               np.asarray(dataset.variables["latitude"][:], float))
        days = _dates(dataset)
    sea = np.isfinite(height).any(0)
    if not sea.any():
        return out
    rows = [(i, position[d]) for i, d in enumerate(days) if d in position]
    source, target = [r[0] for r in rows], [r[1] for r in rows]
    for g, mouths in enumerate(groups):
        cells = np.zeros(sea.shape, bool)
        for m in mouths:
            km = np.where(sea, np.hypot((LON - m["lon"]) * np.cos(np.radians(m["lat"])) * 111.32,
                                        (LAT - m["lat"]) * 110.57), np.inf)
            if km.min() <= WAVE_KM:
                cells |= km <= max(NEAR_KM, km.min())
        if cells.any():
            out[g, target] = np.nanmean(height[:, cells], axis=1)[source]
    return out


def analyse_bundle(bundle: Path, n_perm: int = N_PERM, seed: int = 0) -> dict:
    import netCDF4 as nc
    bundle = Path(bundle)
    outlets_path = bundle / "curated" / "river_flow_outlets.npz"
    primary = bundle / "raw" / LAYERS["chlorophyll"][0]
    if not outlets_path.exists():
        raise SystemExit("no curated/river_flow_outlets.npz: build the bundle with the river_flow source")
    if not primary.exists():
        raise SystemExit("no raw/chlorophyll.nc in this bundle")
    with np.load(outlets_path) as data:
        outlets = {key: data[key] for key in data.files}
    dates = [str(d) for d in outlets["dates"]]
    with nc.Dataset(primary) as dataset:
        lat = np.asarray(dataset.variables["latitude"][:], float)
        lon = np.asarray(dataset.variables["longitude"][:], float)
        sea = sea_mask(dataset.variables["chlor_a"], len(dataset.variables["time"]))
    mouths = find_mouths(outlets, sea, lat, lon)
    masks = zone_masks(mouths, sea, lat, lon)
    keep = [i for i, (near, ref) in enumerate(masks) if near.sum() >= 8 and ref.sum() >= 30]
    mouths, masks = [mouths[i] for i in keep], [masks[i] for i in keep]
    if not mouths:
        return {"mouths": [], "note": "no usable river mouths in this bundle", "caveat": CAVEAT}
    q = np.stack([outlets["flow"][m["index"]] for m in mouths])
    labels = flow_groups(q)
    leaders = [i for i in range(len(mouths)) if labels[i] == i]
    for i, m in enumerate(mouths):
        m["flow_group"] = int(leaders.index(labels[i]))
        m["peak_flow_m3s"] = float(np.nanmax(q[i]))
    grouped_masks = [(np.logical_or.reduce([masks[i][0] for i in range(len(mouths)) if labels[i] == g]),
                      np.logical_or.reduce([masks[i][1] for i in range(len(mouths)) if labels[i] == g]))
                     for g in leaders]
    events = [find_events(q[g]) for g in leaders]
    rng = np.random.default_rng(seed)
    waves_path = bundle / "raw" / "waves.nc"
    driver = None
    if waves_path.exists():
        driver = wave_driver(wave_series(
            waves_path, [[m for i, m in enumerate(mouths) if labels[i] == g] for g in leaders], dates))
        quiet = quiet_days(q[leaders], events)
    layers = {}
    for name, (filename, variable) in LAYERS.items():
        path = bundle / "raw" / filename
        if not path.exists():
            continue
        series = zone_series(path, variable, grouped_masks, dates, 0.0 if name == "chlorophyll" else MIN_SEEN)
        anom = np.stack([anomaly(series[0, g], series[1, g]) for g in range(len(leaders))])
        layers[name] = summarise(anom, events, rng, n_perm)
        layers[name]["observed_share_of_days"] = float(np.isfinite(anom).mean())
        if driver is not None:
            layers[name].update(wave_adjusted(anom, driver, events, quiet, n_perm, seed))
    extra = {}
    if driver is not None:
        # The same composite of the waves themselves: are seas rougher during floods?
        rough = summarise(driver, events, np.random.default_rng(seed), n_perm)
        if "mean_change_log10" in rough:
            rough["height_ratio"] = float(10 ** rough["mean_change_log10"])
        extra["waves"] = rough
    return {
        "method": "storm composite of coastal minus offshore log10 change, days 0..8 vs -10..-3 (S. Lazar, Israel River Pulse)",
        "dates": [dates[0], dates[-1]] if dates else None,
        "mouths": mouths,
        "n_flow_groups": len(leaders),
        "layers": layers,
        **extra,
        "caveat": CAVEAT,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pipeline.storm_response", description=__doc__.split("\n")[0])
    parser.add_argument("--bundle", type=Path, required=True, help="a bundle directory (bundles/<id>)")
    parser.add_argument("--out", type=Path, help="write the JSON result here instead of standard output")
    parser.add_argument("--n-perm", type=int, default=N_PERM)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    result = analyse_bundle(args.bundle, n_perm=args.n_perm, seed=args.seed)
    text = json.dumps(result, indent=2)
    if args.out:
        args.out.write_text(text)
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
