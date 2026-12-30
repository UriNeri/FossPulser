"""River channel widths in the chlorophyll water mask, on synthetic fixtures only."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _reach(lat: float, discharge: float | None) -> dict:
    return {"type": "Feature", "properties": {"hyriv_id": 1, "dis_av_cms": discharge, "ord_flow": 4},
            "geometry": {"type": "LineString", "coordinates": [[33.1, lat], [33.9, lat]]}}


def _channel_width(bundle: Path, discharge: float | None) -> int:
    """Rasterize one horizontal reach and return its thickness in pixels mid-channel."""
    curated = bundle / "curated"
    curated.mkdir(parents=True)
    (curated / "lakes.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": []}))
    (curated / "rivers.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": [_reach(31.5, discharge)]}))
    request = {"name": "synthetic", "bbox": [33.0, 31.0, 34.0, 32.0], "start_date": "2024-03-01",
               "end_date": "2024-03-02", "width": 64, "sources": ["chlorophyll"]}
    env = {**os.environ, "PYTHONPATH": str(ROOT), "FOSSPULSER_BUNDLE_DIR": str(bundle),
           "FOSSPULSER_REQUEST_JSON": json.dumps(request)}
    code = ("from pipeline.build_chlorophyll_layers import rasterize_inland_water as r\n"
            "mask = r(); print(int(mask[:, mask.shape[1] // 2].sum()))")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True,
                          capture_output=True, text=True)
    return int(done.stdout.split()[-1])


def test_large_rivers_are_wider_than_streams(tmp_path):
    stream = _channel_width(tmp_path / "stream", 1.0)
    river = _channel_width(tmp_path / "river", 1500.0)
    assert (stream, river) == (2, 3)


def test_missing_discharge_is_drawn_as_a_stream(tmp_path):
    assert _channel_width(tmp_path / "unknown", None) == 2
