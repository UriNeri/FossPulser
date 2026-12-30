from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pipeline.config import Bbox, default_request, preset_request
from pipeline import presets

ROOT = Path(__file__).resolve().parents[1]


def test_regions_toml_presets_are_valid():
    loaded = presets.load_presets()
    assert {"eastern_mediterranean", "israel_coast"} <= set(loaded)
    for preset in loaded.values():
        Bbox.from_tuple(preset.bbox)  # raises on bad bounds


def test_default_request_is_unchanged_by_toml_loading():
    # Same bounds, dates, name and preset as the former hardcoded default, so existing bundle ids stay valid.
    request = default_request()
    assert request.bbox.as_tuple() == (29.0, 29.3, 36.0, 33.4)
    assert request.start_date == dt.date(2022, 1, 1)
    assert request.name == "eastern-mediterranean"
    assert request.preset == "eastern_mediterranean"


def test_preset_flags_replace_hardcoded_checks():
    assert presets.featured_rivers("eastern_mediterranean") == ("Yarkon", "Sorek")
    assert presets.taxonomy_demo("eastern_mediterranean")
    assert presets.israel_annotations("eastern_mediterranean")
    # The synthetic taxonomy demo stays limited to the research preset.
    assert not presets.taxonomy_demo("israel_coast")
    assert presets.israel_annotations("israel_coast")
    # Custom areas get no regional annotations.
    assert presets.featured_rivers(None) == ()
    assert not presets.taxonomy_demo(None)
    assert not presets.israel_annotations(None)


def test_hyphenated_names_and_unknown_presets():
    assert presets.get_preset("israel-coast").key == "israel_coast"
    assert "israel-coast" in presets.cli_names()
    with pytest.raises(ValueError):
        presets.get_preset("atlantis")


def test_preset_request_overrides():
    request = preset_request("israel-coast", start_date=dt.date(2020, 1, 1), end_date=dt.date(2020, 2, 1))
    assert request.preset == "israel_coast"
    assert request.name == "israel-coast"
    assert request.start_date == dt.date(2020, 1, 1)
    assert request.bbox.as_tuple() == (31.0, 30.5, 36.0, 34.7)


def test_missing_bound_is_reported(tmp_path):
    bad = tmp_path / "regions.toml"
    bad.write_text('[broken]\nwest = 1.0\nsouth = 1.0\neast = 2.0\n')
    presets.load_presets.cache_clear()
    try:
        with pytest.raises(ValueError, match="north"):
            presets.load_presets(bad)
    finally:
        presets.load_presets.cache_clear()


@pytest.mark.parametrize("preset, expected", [("eastern-mediterranean", "eastern_mediterranean"), ("israel-coast", "israel_coast")])
def test_cli_inspect_accepts_toml_presets(preset, expected):
    # inspect needs no network: it only reports source capabilities for the request.
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("FOSSPULSER_REQUEST_JSON", None)
    code = (
        "import sys, json; from pipeline.__main__ import request_from_args; import argparse;"
        f"a = argparse.Namespace(preset={preset!r}, start_date=None, end_date=None, width=1200, sources=None,"
        " west=0, south=0, east=1, north=1, name='custom-area');"
        "print(json.dumps(request_from_args(a).to_dict()))"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    assert json.loads(out.stdout)["preset"] == expected


@pytest.mark.parametrize("preset, expected", [("israel_coast", {"Yarkon", "Sorek", "Kishon"}), (None, set())])
def test_rivers_layer_draws_only_the_presets_featured_rivers(tmp_path, preset, expected):
    bundle = tmp_path / "bundle"
    (bundle / "curated").mkdir(parents=True)
    line = {"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[34.9, 32.0], [34.7, 32.1]]},
            "properties": {"dis_av_cms": 3.0, "ord_flow": 6}}
    (bundle / "curated" / "rivers.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [line]}))
    request = {"name": "t", "bbox": [34.0, 31.0, 35.5, 33.0], "start_date": "2024-01-01", "end_date": "2024-01-02",
               "width": 120, "sources": ["rivers"], "preset": preset}
    env = {**os.environ, "PYTHONPATH": str(ROOT), "FOSSPULSER_BUNDLE_DIR": str(bundle),
           "FOSSPULSER_REQUEST_JSON": json.dumps(request)}
    result = subprocess.run([sys.executable, "-m", "pipeline.build_rivers_layer"], cwd=ROOT, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-1500:]
    assert set(json.loads((bundle / "curated" / "featured_rivers.json").read_text())) == expected
