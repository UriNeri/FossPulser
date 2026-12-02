# Development and validation

## Architecture

The Rust app owns presentation, runtime bundle discovery, and worker lifecycle. The Python pipeline owns provider access, request-scoped processing, rendering, and manifest publication. They communicate through a newline-delimited JSON worker protocol.

A request contains bounds, dates, selected sources, map width, and an optional preset. A job writes into a staging bundle, validates the manifest and required basemap, then atomically activates the result. The previous active bundle is not replaced by a failed job.

## Useful commands

```bash
pixi install
pixi run python -m pipeline inspect --west -120 --south 20 --east -110 --north 30
pixi run python -m pipeline fetch --preset eastern-mediterranean --data-root /absolute/path/to/local/data
pixi run python -m pipeline migrate /path/to/original/data /path/to/external/data
pixi run python -m compileall -q pipeline
cargo fmt --manifest-path app/Cargo.toml -- --check
cargo check --manifest-path app/Cargo.toml
cargo test --manifest-path app/Cargo.toml
pixi run python -m pytest -q tests/test_bloom.py
```

Use synthetic fixtures for tests. Do not commit provider samples, generated frames, local credentials, or environment directories.

## Worker protocol

Start the worker with `python -m pipeline.worker` from the repository root. Send one JSON object on standard input:

```json
{
  "request": {
    "name": "example",
    "bbox": [-120, 20, -110, 30],
    "start_date": "2022-01-01",
    "end_date": "2024-01-02",
    "width": 1200,
    "sources": ["bathymetry", "boundaries"]
  },
  "data_root": "/absolute/local/data/root",
  "build": true
}
```

An optional `credentials.copernicus` object can contain `username` and `password`. It is read from standard input only and is never emitted in progress events. Output events include `request_id`, `stage`, `status`, `source`, optional counts/bytes, a message, and a final manifest path.

### Offline bloom worker

`python -m pipeline.bloom` accepts one JSON object on standard input:

```json
{
  "bundle": "/absolute/local/bundle",
  "date": "2026-08-02",
  "threshold": 0.1,
  "edge_floor": 0.02,
  "enhancement": 0.1,
  "cell_km": 8,
  "horizon": 1,
  "zones": [{
    "id": 1, "name": "Example", "threshold": 1, "horizon": 3,
    "polygon": [[34.5, 32], [34.6, 32], [34.6, 32.1], [34.5, 32.1]]
  }]
}
```

It reads only the displayed date and preceding three calendar days from the
primary chlorophyll input, and requires a matching manifest and land mask.
Success writes one JSON result to stdout containing dated patch statistics,
per-pair motion evidence, local cells and confidence labels, geographic watch
alerts, and absolute cached boundary/grid/supported/possible overlay paths. Failure exits
nonzero with a diagnostic on stderr. No acquisition or bundle activation occurs.
The native app drains both output streams, polls completion, and kills/reaps
the child on cancellation or result invalidation.

Omit/null `edge_floor` for absolute-threshold segmentation. Enhancement is a
fraction (the UI displays percent); cell size is 4-30 km, projection and watch
horizons are integer 1-3 days. Zones use simple non-self-intersecting WGS84
polygons. `pipeline/bloom_watch.py` checks trajectory passage and blocks land or
missing-data crossings. It never interprets lack of a modeled hit as safety.
`app/src/bloom_ui.rs` owns layers/controls/drawing; `app/src/watch.rs` validates
and persists zone geometry/settings. Use an isolated `XDG_CONFIG_HOME` for
native UI tests so tests cannot alter a user's saved zones.

The cache algorithm version must change when numerical behavior or the result
schema changes. Tests use synthetic NetCDF inputs to check movement direction,
stationary growth, adaptive tails, local differential motion, ambiguous matching,
zone confidence states and pass-through arrival, missing dates/coverage, land/edge clipping, cache separation,
and exclusion of future observations. Historical performance needs broader,
independent evaluation before treating extrapolation as a forecast.

## Recording the feature demo

The published [WebM](../bloom-demo.webm) and [GIF](../bloom-demo.gif) use
[`qa/interactive/fosspulser-bloom-demo.json`](../qa/interactive/fosspulser-bloom-demo.json).
The matching [ASS captions](../qa/interactive/fosspulser-bloom-demo.ass) contain
the chapter labels, experimental-use caveats, and persistent provider credit.
Copy that script outside the repository and replace its generic bundle-path
placeholder locally; never commit a developer-home path. The earlier
[`fosspulser-load-folder.json`](../qa/interactive/fosspulser-load-folder.json)
uses the same placeholder convention.

The demo gesture coordinates assume the bundled Eastern Mediterranean map and
the app's 1440x980 default window. Use fresh, isolated `XDG_CONFIG_HOME` and
`FOSSPULSER_DATA_DIR` directories so recording cannot expose or change personal
settings or saved zones. Native recording supports:

```bash
app/target/debug/fosspulser \
  --script /absolute/local/demo-script.json \
  --start 1.5 --duration 84.5 --fps 12 --scale 1 --realtime --pointer \
  --video /absolute/local/demo-raw.webm
```

Set the two environment variables before running. The initial local-folder
dialog and path-bearing panel are outside the recorded interval. Allow analyses
to finish before dependent scripted actions; warm the exact date/settings/zone
cache first on slower machines. Captions, experimental-use labels, and provider
credits must be retained when encoding or sharing the published demo.
With FFmpeg/libass installed, apply them below the 1440x980 raw capture using
`pad=1440:1080:0:0:color=0x0b0d13,subtitles=qa/interactive/fosspulser-bloom-demo.ass,scale=1280:960`.

## Validation expectations

Test both a valid local bundle and an empty data root. Test non-Mediterranean bounds, missing credentials, missing optional layers, exact-date gaps, cancellation, and partial source failures. Confirm that no job writes into the repository unless the repository is explicitly selected as the local data root.

The current verified build environment is Linux/Pixi. Windows cross-compilation instructions are retained in [`WINDOWS_CROSS_COMPILE.md`](../WINDOWS_CROSS_COMPILE.md), but runtime packaging must not include provider data.
