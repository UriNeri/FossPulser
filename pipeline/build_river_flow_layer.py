"""Build daily river-flow frames from GloFAS on the HydroRIVERS network.

Every HydroRIVERS reach in ``curated/rivers.geojson`` is matched to a GloFAS
cell with riverpulse's ``match_cells`` and given a daily series with
``series_from_cells``. Each day is then drawn in the same style as the static
rivers layer (``build_rivers_layer.py``), but coloured and weighted by that
day's modelled discharge instead of the HydroRIVERS long-term average.

GloFAS is a model reanalysis, not gauge data; see pipeline/sources/river_flow.py.

Writes ``frames/river_flow/flow_NNN.png`` and ``frames/river_flow_stats.json``
(per day: date, path, total flow reaching the sea, largest reach flow), the
matching summary in ``frames/river_flow_match.json``, and the daily flow at each
outlet reach in ``curated/river_flow_outlets.npz`` (used by pipeline.storm_response).

Run: `pixi run python pipeline/build_river_flow_layer.py`
"""
from __future__ import annotations

import json

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from pipeline.build_rivers_layer import style_for
from pipeline.config import DATA_CURATED, DATA_FRAMES, DATA_RAW, MAP_HEIGHT, MAP_WIDTH, RIVERS_GEOJSON
from pipeline.projection import DEFAULT as proj

STATS_JSON = DATA_FRAMES / "river_flow_stats.json"
MATCH_JSON = DATA_FRAMES / "river_flow_match.json"


def load_glofas(paths) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[str]]:
    """Concatenate yearly GloFAS files (same grid) in date order."""
    from riverpulse.sources import read_glofas
    parts = [read_glofas(path) for path in sorted(paths)]
    lat, lon = parts[0][1], parts[0][2]
    for _, other_lat, other_lon, _ in parts[1:]:
        if other_lat.shape != lat.shape or other_lon.shape != lon.shape or not (
                np.allclose(other_lat, lat) and np.allclose(other_lon, lon)):
            raise ValueError("GloFAS years do not share one grid; delete raw/glofas_*.nc and fetch again")
    q = np.concatenate([part[0] for part in parts], axis=0)
    dates = [date for part in parts for date in part[3]]
    return q, lat, lon, dates


def reaches_frame(features: list[dict]):
    import geopandas as gpd
    from shapely.geometry import shape
    rows = [{"DIS_AV_CMS": f["properties"].get("dis_av_cms"),
             "UPLAND_SKM": f["properties"].get("upland_skm"),
             "NEXT_DOWN": f["properties"].get("next_down"),
             "ORD_FLOW": f["properties"].get("ord_flow"),
             "geometry": shape(f["geometry"])} for f in features]
    frame = gpd.GeoDataFrame(rows, geometry="geometry", crs=4326)
    if frame["UPLAND_SKM"].isna().any():
        raise ValueError("rivers.geojson lacks upland_skm: fetch the rivers source again with this version")
    frame["DIS_AV_CMS"] = frame["DIS_AV_CMS"].astype(float)
    frame["UPLAND_SKM"] = frame["UPLAND_SKM"].astype(float)
    return frame


def inside_grid(reaches, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """Reaches whose midpoint has a GloFAS cell. The river network is fetched with a wider margin than
    the GloFAS window, so reaches near the edge can fall outside it; they keep the static style."""
    import shapely
    points = shapely.line_interpolate_point(np.asarray(reaches.geometry.values, dtype=object), 0.5, normalized=True)
    mlon = np.asarray([p.x for p in points]); mlat = np.asarray([p.y for p in points])
    dlat, dlon = abs(float(lat[1] - lat[0])), abs(float(lon[1] - lon[0]))
    return ((mlat >= lat.min() - dlat / 2) & (mlat <= lat.max() + dlat / 2)
            & (mlon >= lon.min() - dlon / 2) & (mlon <= lon.max() + dlon / 2))


def draw_day(pixel_lines: list, ord_flow: np.ndarray, flow: np.ndarray) -> Image.Image:
    core = Image.new("RGBA", (MAP_WIDTH, MAP_HEIGHT), (0, 0, 0, 0))
    glow = Image.new("RGBA", (MAP_WIDTH, MAP_HEIGHT), (0, 0, 0, 0))
    core_draw, glow_draw = ImageDraw.Draw(core), ImageDraw.Draw(glow)
    for points, order, value in zip(pixel_lines, ord_flow, flow):
        width, bright, color = style_for(int(order) if order else None, max(float(value), 0.0) or None)
        core_rgb = tuple(int(v) for v in np.clip(color * 0.6 + 255 * 0.4, 0, 255))
        glow_rgb = tuple(int(v) for v in np.clip(color, 0, 255))
        alpha = int(255 * min(1.0, 0.35 + 0.65 * bright))
        for line in points:
            core_draw.line(line, fill=core_rgb + (alpha,), width=max(1, round(width)))
            glow_draw.line(line, fill=glow_rgb + (alpha,), width=max(2, round(width * 2.2)))
    return Image.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=3.0)), core)


def _pixel_lines(geometry: dict) -> list:
    lines = geometry["coordinates"] if geometry["type"] == "MultiLineString" else [geometry["coordinates"]]
    out = []
    for line in lines:
        points = [proj.lonlat_to_px(lon, lat) for lon, lat in line]
        if len(points) >= 2:
            out.append(points)
    return out


OUTLETS_NPZ = DATA_CURATED / "river_flow_outlets.npz"


def save_outlets(features, reaches, flow, dates, to_sea) -> None:
    """Daily flow at each outlet reach (NEXT_DOWN == 0), for pipeline.storm_response. HydroRIVERS lines run downstream."""
    index = np.flatnonzero(to_sea)
    ends = []
    for i in index:
        geometry = features[i]["geometry"]
        line = geometry["coordinates"][-1] if geometry["type"] == "MultiLineString" else geometry["coordinates"]
        ends.append(line[-1])
    ends = np.asarray(ends, float).reshape(-1, 2)
    np.savez_compressed(OUTLETS_NPZ, dates=np.asarray(dates), flow=flow[:, index].T.astype(np.float32),
                        lon=ends[:, 0], lat=ends[:, 1], upland=reaches["UPLAND_SKM"].to_numpy()[index])


def main() -> None:
    from riverpulse.prepare import match_cells, series_from_cells
    features = json.loads(RIVERS_GEOJSON.read_text())["features"]
    paths = list(DATA_RAW.glob("glofas_*.nc"))
    if not features or not paths:
        raise RuntimeError("river flow needs both rivers.geojson and raw/glofas_*.nc")
    q, lat, lon, dates = load_glofas(paths)
    reaches = reaches_frame(features)
    keep = inside_grid(reaches, lat, lon)
    if not keep.any():
        raise RuntimeError("no river reach lies inside the GloFAS grid")
    outside = int((~keep).sum())
    features = [f for f, k in zip(features, keep) if k]
    reaches = reaches[keep].reset_index(drop=True)
    cells, report = match_cells(reaches, q, lat, lon)
    flow = np.asarray(series_from_cells(reaches, q, cells, report), dtype=np.float32)   # m3/s
    if flow.shape == (len(reaches), len(dates)):        # riverpulse returns (reaches, days)
        flow = flow.T
    if flow.shape != (len(dates), len(reaches)):
        raise ValueError(f"unexpected flow series shape {flow.shape}")
    MATCH_JSON.write_text(json.dumps({"summary": report.summary(), "n_reaches": report.n_reaches,
                                      "n_rescaled": report.n_rescaled, "n_dead": report.n_dead,
                                      "n_outside_grid": outside}, indent=2))
    to_sea = np.asarray([not down for down in reaches["NEXT_DOWN"].fillna(0)], bool)
    save_outlets(features, reaches, flow, dates, to_sea)
    pixel_lines = [_pixel_lines(f["geometry"]) for f in features]
    order = reaches["ORD_FLOW"].to_numpy()
    (DATA_FRAMES / "river_flow").mkdir(parents=True, exist_ok=True)
    stats = []
    for index, date in enumerate(dates):
        filename = DATA_FRAMES / "river_flow" / f"flow_{index:04d}.png"
        draw_day(pixel_lines, order, flow[index]).save(filename)
        stats.append({"index": index, "date": date, "path": str(filename.relative_to(DATA_FRAMES)),
                      "outlet_flow_m3s": float(flow[index][to_sea].sum()),
                      "max_reach_flow_m3s": float(flow[index].max()) if flow.shape[1] else None})
    STATS_JSON.write_text(json.dumps(stats, indent=2))
    print(f"[river-flow-layer] {report.summary().splitlines()[0]}; wrote {len(stats)} frames")


if __name__ == "__main__":
    main()
