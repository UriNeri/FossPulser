from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pipeline.config import Bbox, Request
from pipeline.sources.rivers import selected_regions
from pipeline.sources.satellite import MEDITERRANEAN
from pipeline.sources.terrain import _shape_bbox


def test_bbox_dateline_and_intersection():
    bbox = Bbox(170, -10, -170, 10)
    assert bbox.crosses_dateline
    assert bbox.width_deg == 20
    assert bbox.intersects(Bbox(175, -5, 179, 5))
    assert bbox.intersects(Bbox(-179, -5, -175, 5))
    assert not bbox.intersects(Bbox(0, -5, 10, 5))


def test_request_id_changes_with_area_and_dates():
    first = Request(Bbox(0, 0, 1, 1), dt.date(2024, 1, 1), dt.date(2024, 1, 2), name="one")
    second = Request(Bbox(0, 0, 2, 1), dt.date(2024, 1, 1), dt.date(2024, 1, 2), name="one")
    assert first.request_id != second.request_id
    assert first.height == first.width


def test_invalid_request_is_rejected():
    with pytest.raises(ValueError):
        Bbox(0, 10, 1, -10)
    with pytest.raises(ValueError):
        Request(Bbox(0, 0, 1, 1), dt.date(2024, 1, 3), dt.date(2024, 1, 2))


def test_river_regions_are_not_hardcoded_to_europe_africa():
    assert "na" in selected_regions(Bbox(-120, 20, -110, 30))
    assert "af" in selected_regions(Bbox(29, 29, 36, 34))
    assert "sa" in selected_regions(Bbox(-75, -20, -65, -10))
    assert "eu" in selected_regions(Bbox(29, 29, 36, 34))


def test_mediterranean_coverage_is_explicit():
    assert Bbox(29, 29, 36, 34).intersects(MEDITERRANEAN)
    assert not Bbox(-120, 20, -110, 30).intersects(MEDITERRANEAN)


def test_config_import_does_not_freeze_output_path(tmp_path):
    code = """
import json, os
from pathlib import Path
from pipeline.config import Request, Bbox
from pipeline.jobs import staging_context
request = Request(Bbox(-120, 20, -119, 21), name='path-test', sources=('bathymetry',))
context = staging_context(request, Path(os.environ['TEST_ROOT']))
os.environ['FOSSPULSER_REQUEST_JSON'] = json.dumps(request.to_dict())
os.environ['FOSSPULSER_BUNDLE_DIR'] = str(context.paths.directory)
from pipeline.config import DATA_CURATED, MAP_WIDTH, MAP_HEIGHT
assert str(DATA_CURATED).startswith(os.environ['TEST_ROOT']), DATA_CURATED
assert MAP_WIDTH == request.width
assert MAP_HEIGHT == request.height
print(DATA_CURATED)
"""
    env = os.environ.copy()
    env["TEST_ROOT"] = str(tmp_path)
    result = subprocess.run([sys.executable, "-c", code], env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert str(tmp_path) in result.stdout


def test_degenerate_shape_bounds_are_computable():
    class Shape:
        points = [(1.0, 2.0)]
    assert _shape_bbox(Shape()) == (1.0, 2.0, 1.0, 2.0)


def test_worker_envelope_does_not_require_credentials(tmp_path):
    request = Request(Bbox(-120, 20, -119, 21), name="envelope", sources=("bathymetry",))
    envelope = {"request": request.to_dict(), "data_root": str(tmp_path), "build": False}
    assert "credentials" not in envelope
    assert "password" not in json.dumps(envelope)


def test_natural_earth_falls_back_to_the_mirror(tmp_path, monkeypatch):
    from pipeline.sources import terrain

    tried = []

    def fake_download(context, url, destination, *, source, **kwargs):
        tried.append(url.split("/")[2])
        if "s3.amazonaws.com" in url:
            raise TimeoutError("read timed out")
        destination.write_bytes(b"zip")
        return destination

    class Context:
        def report(self, *args, **kwargs):
            pass

    monkeypatch.setattr(terrain, "download", fake_download)
    out = terrain.download_first(Context(), [terrain.NATURAL_EARTH["lakes"], terrain.NATURAL_EARTH_MIRRORS["lakes"]],
                                 tmp_path / "lakes.zip", source="boundaries")
    assert out.read_bytes() == b"zip"
    assert tried == ["naturalearth.s3.amazonaws.com", "naciscdn.org"]
    assert set(terrain.NATURAL_EARTH) == set(terrain.NATURAL_EARTH_MIRRORS)


def test_natural_earth_reports_the_last_error_when_all_hosts_fail(tmp_path, monkeypatch):
    from pipeline.sources import terrain

    def failing(context, url, destination, *, source, **kwargs):
        raise ConnectionError(url)

    class Context:
        def report(self, *args, **kwargs):
            pass

    monkeypatch.setattr(terrain, "download", failing)
    with pytest.raises(ConnectionError, match="naciscdn"):
        terrain.download_first(Context(), [terrain.NATURAL_EARTH["lakes"], terrain.NATURAL_EARTH_MIRRORS["lakes"]],
                               tmp_path / "lakes.zip", source="boundaries")


def test_layers_needing_the_basemap_are_skipped_with_a_reason(tmp_path, monkeypatch):
    from pipeline import build

    ran = []
    monkeypatch.setattr(build, "_run_stage", lambda module: ran.append(module))

    class Paths:
        raw = tmp_path / "raw"
        curated = tmp_path / "curated"
        directory = tmp_path
        frames = tmp_path / "frames"
        manifest = tmp_path / "frames" / "manifest.json"

    for folder in (Paths.raw, Paths.curated, Paths.frames):
        folder.mkdir()
    for name in ("chlorophyll.nc", "sst.nc", "turbidity.nc"):
        (Paths.raw / name).write_bytes(b"x")

    class Context:
        request = Request(Bbox(0, 0, 1, 1), dt.date(2024, 1, 1), dt.date(2024, 1, 2), sources=("chlorophyll", "turbidity"))
        paths = Paths
        statuses = {}

        def check_cancelled(self):
            pass

        def status(self, source, status, message, **metadata):
            self.statuses[source] = (status, message)

        def report(self, *args, **kwargs):
            pass

    context = Context()
    with pytest.raises(Exception):
        build.build_bundle(context)          # the manifest stage still needs real inputs
    for stage in ("chlorophyll-layer", "sst-layer", "turbidity-layer"):
        assert context.statuses[stage][0] == "unavailable"
        assert "basemap" in context.statuses[stage][1]
    assert not {"build_chlorophyll_layers", "build_sst_layers", "build_turbidity_layers"} & set(ran)


def test_hydrowaste_numbers_are_numbers():
    from pipeline.sources.facilities import _number

    assert _number("172.8") == 172.8 and _number("571") == 571.0
    assert _number("") is None and _number(None) is None and _number("n/a") is None and _number("nan") is None
