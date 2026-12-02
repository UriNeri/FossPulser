"""Geographic watch zones and conservative, straight-line pattern scenarios."""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
from scipy import ndimage


def validate_zones(zones: list) -> list:
    if not isinstance(zones, list):
        raise ValueError("Watch zones must be a list.")
    ids = set()
    for zone in zones:
        if not isinstance(zone, dict):
            raise ValueError("Each watch zone must be an object.")
        ident = zone.get("id")
        if not isinstance(ident, int) or isinstance(ident, bool) or ident < 1 or ident in ids:
            raise ValueError("Watch zone IDs must be unique positive integers.")
        ids.add(ident)
        if not isinstance(zone.get("name"), str) or not zone["name"].strip():
            raise ValueError("Each watch zone needs a name.")
        threshold = zone.get("threshold")
        if (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                or not math.isfinite(threshold) or threshold <= 0):
            raise ValueError("Watch zone intensity must be finite and positive in mg/m^3.")
        horizon = zone.get("horizon")
        if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon not in (1, 2, 3):
            raise ValueError("Watch zone horizons must be 1-3 days.")
        polygon = np.asarray(zone.get("polygon"), dtype=float)
        if polygon.ndim != 2 or polygon.shape[1] != 2 or not 3 <= len(polygon) <= 512:
            raise ValueError("Watch zone polygons need 3-512 longitude/latitude points.")
        if not np.isfinite(polygon).all() or (np.abs(polygon[:, 0]) > 180).any() or (
                np.abs(polygon[:, 1]) > 90).any():
            raise ValueError("Watch zone coordinates must be finite WGS84 longitude/latitude.")
        area = abs(np.sum(polygon[:, 0] * np.roll(polygon[:, 1], 1)
                          - polygon[:, 1] * np.roll(polygon[:, 0], 1)))
        if area < 1e-10:
            raise ValueError("Watch zone polygons must enclose an area.")
        for i in range(len(polygon)):
            for j in range(i + 1, len(polygon)):
                if j == i + 1 or (i == 0 and j == len(polygon) - 1):
                    continue
                a, b = polygon[i], polygon[(i + 1) % len(polygon)]
                c, d = polygon[j], polygon[(j + 1) % len(polygon)]
                if (np.maximum(np.minimum(a, b), np.minimum(c, d))
                        > np.minimum(np.maximum(a, b), np.maximum(c, d))).any():
                    continue
                def cross(p, q, r):
                    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
                if cross(a, b, c) * cross(a, b, d) <= 0 and cross(c, d, a) * cross(c, d, b) <= 0:
                    raise ValueError("Watch zone boundary crosses itself; use a simple polygon.")
    return zones


def polygon_mask(polygon, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    lon, lat = np.meshgrid(lons, lats)
    inside = np.zeros(lon.shape, dtype=bool)
    boundary = np.zeros(lon.shape, dtype=bool)
    for index, (x0, y0) in enumerate(polygon):
        x1, y1 = polygon[(index + 1) % len(polygon)]
        if y1 != y0:
            inside ^= ((y0 > lat) != (y1 > lat)) & (
                lon < (x1 - x0) * (lat - y0) / (y1 - y0) + x0)
        cross = (lon - x0) * (y1 - y0) - (lat - y0) * (x1 - x0)
        boundary |= (np.abs(cross) < 1e-10) & (
            (lon >= min(x0, x1)) & (lon <= max(x0, x1))
            & (lat >= min(y0, y1)) & (lat <= max(y0, y1)))
    return inside | boundary


def cell_points(cell: dict, labels: np.ndarray):
    y0, y1, x0, x1 = cell["bounds"]
    yy, xx = np.where(labels[y0:y1, x0:x1] == cell["source_label"])
    return yy + y0, xx + x0


def trace_points(yy, xx, water: np.ndarray, dx: float, dy: float, horizon: int):
    """Check at half-cell steps so a trajectory cannot jump across land."""
    alive = np.arange(len(yy))
    steps = max(1, math.ceil(max(abs(dx), abs(dy)) * horizon * 2))
    for step in range(steps + 1):
        time = horizon * step / steps
        y = np.rint(yy[alive] + dy * time).astype(int)
        x = np.rint(xx[alive] + dx * time).astype(int)
        valid = (y >= 0) & (y < water.shape[0]) & (x >= 0) & (x < water.shape[1])
        alive, y, x = alive[valid], y[valid], x[valid]
        valid = water[y, x]
        alive, y, x = alive[valid], y[valid], x[valid]
        yield time, y, x, alive
        if not len(alive):
            break


def scenarios(motion: dict):
    if motion["status"] == "insufficient":
        return []
    primary = {"dx": motion["dx"], "dy": motion["dy"]}
    candidates = [primary] + [v for v in motion.get("candidates", []) if v != primary]
    return [(v, motion["status"] != "estimated" or index > 0)
            for index, v in enumerate(candidates)]


def extrapolate_cells(cells: list, labels: np.ndarray, water: np.ndarray, horizon: int):
    supported = np.zeros_like(water)
    possible = np.zeros_like(water)
    clipped = 0
    for cell in cells:
        yy, xx = cell_points(cell, labels)
        for index, (vector, uncertain) in enumerate(scenarios(cell["motion"])):
            final_y, final_x = np.array([], dtype=int), np.array([], dtype=int)
            for _, final_y, final_x, _ in trace_points(
                    yy, xx, water, vector["dx"], vector["dy"], horizon):
                pass
            (possible if uncertain else supported)[final_y, final_x] = True
            if index == 0:
                clipped += len(yy) - len(final_y)
    return supported, possible & ~supported, clipped


def evaluate_zones(zones: list, cells: list, labels: np.ndarray, values: np.ndarray,
                   water: np.ndarray, lats: np.ndarray, lons: np.ndarray,
                   date: dt.date, max_speed: float) -> list:
    alerts = []
    valid = np.isfinite(values) & water
    km_y = 6371.0088 * math.radians(abs(float(np.median(np.diff(lats)))))
    km_x = (6371.0088 * math.radians(abs(float(np.median(np.diff(lons)))))
            * math.cos(math.radians(float(np.max(np.abs(lats))))))
    for zone in zones:
        target = polygon_mask(zone["polygon"], lats, lons) & water
        base = {"zone_id": zone["id"], "name": zone["name"], "threshold": zone["threshold"],
                "horizon": zone["horizon"], "arrival_day": None, "arrival_date": None}
        if not target.any():
            alerts.append({**base, "status": "unknown",
                           "reason": "Zone has no marine cells in this dataset footprint."})
            continue
        abnormal = valid & (values >= zone["threshold"])
        if (target & abnormal).any():
            alerts.append({**base, "status": "observed", "arrival_day": 0,
                           "arrival_date": date.isoformat(),
                           "reason": "Configured intensity is already present in the zone."})
            continue
        reach = ndimage.distance_transform_edt(~target, sampling=(km_y, km_x)) <= max_speed * zone["horizon"]
        supported_cells = np.zeros_like(water)
        first_supported, first_possible = None, None
        missing_path = False
        missing_nearby = (reach & water & ~valid).any()
        for cell in cells:
            yy, xx = cell_points(cell, labels)
            if cell["motion"]["status"] == "estimated":
                supported_cells[yy, xx] = True
            take = abnormal[yy, xx] & reach[yy, xx]
            yy, xx = yy[take], xx[take]
            if not len(yy):
                continue
            for vector, uncertain in scenarios(cell["motion"]):
                if missing_nearby:
                    missing_path |= any((~valid[y, x]).any() for _, y, x, _ in trace_points(
                        yy, xx, water, vector["dx"], vector["dy"], zone["horizon"]))
                for time, y, x, _ in trace_points(
                        yy, xx, valid, vector["dx"], vector["dy"], zone["horizon"]):
                    if target[y, x].any():
                        day = max(1, math.ceil(time))
                        if uncertain:
                            first_possible = min(first_possible or day, day)
                        else:
                            first_supported = min(first_supported or day, day)
                        break
        day = first_supported or first_possible
        if first_supported is not None:
            status, reason = "warning", "Supported local-pattern scenario enters this zone."
        elif first_possible is not None:
            status, reason = "possible", "A low-confidence or alternative scenario enters this zone."
        elif missing_path or (target & ~valid).any() or (abnormal & reach & ~supported_cells).any() or (
                (reach & water & ~valid).sum() > 0.2 * (reach & water).sum()):
            status, reason = "unknown", "Untracked abnormal cells or missing coverage prevent an all-clear."
        else:
            status, reason = "no_hit", "No modeled arrival; this is not an all-clear or an operational forecast."
        alerts.append({**base, "status": status, "reason": reason, "arrival_day": day,
                       "arrival_date": (date + dt.timedelta(days=day)).isoformat() if day else None})
    return alerts
