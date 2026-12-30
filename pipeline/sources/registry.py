"""Source registry and capability metadata used by CLI and UI."""
from __future__ import annotations

from pipeline.config import Bbox, Request
from pipeline.sources.satellite import MEDITERRANEAN

SOURCES = {
    "bathymetry": {"label": "Terrain / bathymetry", "auth": "none", "coverage": "global"},
    "boundaries": {"label": "Countries, places, and lakes", "auth": "none", "coverage": "global"},
    "rivers": {"label": "River network", "auth": "none", "coverage": "continental archives"},
    "river_flow": {"label": "Daily river flow (GloFAS v4 via riverpulse)", "auth": "Copernicus EWDS",
                   "coverage": "global, 1979 onwards", "default": False},
    "facilities": {"label": "Wastewater facilities", "auth": "none", "coverage": "global"},
    "chlorophyll": {"label": "Chlorophyll-a", "auth": "optional Copernicus", "coverage": "NOAA global + Copernicus Mediterranean"},
    "chlorophyll_l3": {"label": "Cloud-masked chlorophyll (marks gap-filled cells)", "auth": "Copernicus",
                       "coverage": "Copernicus Mediterranean", "default": False},
    "turbidity": {"label": "Turbidity proxy (red reflectance, cloud-masked)", "auth": "Copernicus",
                  "coverage": "Copernicus Mediterranean", "default": False},
    "waves": {"label": "Wave height (for the storm analysis; no map layer)", "auth": "Copernicus",
              "coverage": "Copernicus Mediterranean, 1985 onwards", "default": False},
    "sst": {"label": "Sea-surface temperature", "auth": "optional Copernicus", "coverage": "NOAA global + Copernicus Mediterranean"},
    "precipitation": {"label": "Precipitation point samples", "auth": "none", "coverage": "global"},
}


def capabilities(request: Request) -> dict:
    result = {}
    for name, metadata in SOURCES.items():
        item = dict(metadata)
        item["selected"] = name in request.sources
        item["mediterranean_intersection"] = request.bbox.intersects(MEDITERRANEAN) if name in {"chlorophyll", "chlorophyll_l3", "turbidity", "waves", "sst"} else None
        result[name] = item
    return result
