# FossPulser

An interactive research visualization for river networks, coastal satellite observations (chl + SST), precipitation point samples, wastewater facilities and desalination plants. It combines a native Rust/Rune desktop application with a Python acquisition and rendering pipeline.

The application is designed for local, user-initiated data acquisition. **Raw third-party datasets, generated data bundles, credentials, and tokens are not included in this repository or in source releases.** The demo animations are intentionally published rendered examples, not input datasets. Public availability does not by itself grant permission to redistribute every dataset; review each provider's terms before sharing any local output.

This app was built in large part using Large Language Models (LLMs) for research and development purposes.  

## Motivation for the app:
1. Demonstrate agentic app dev via Rune + Forge3D.
2. Counter paid data monopolies by enabling local, user-driven research.  

I saw several public facing researchers make infographics/animations for river networks/coastal observations, and mostly my request for sharing the underlying code were ignored. As far as I can see, the underlying data is PUBLIC and FREE, and some of it requires proper attribution and licensing compliance (including not redistributing, especially for commercial purposes).  
Secondly, without access to the code, reproducibility and verification of the results are impossible, which undermines scientific integrity and transparency. In that public facing (x + linkedin post) animation that led to this, some of the visuals look off, inconsistent, or misleading to me, but without the underlying code and data, I cannot confirm or correct these issues.  
Manipulation of visualisations is a dangerous practice and having the fallacy of looking polished, authoritative or scientific creates a false sense of credibility. 
For example, imagine the bounding box in the demo (webm) below did not include the Egypt's nile delta or waste water outflows - the source of algal blooms could not appear as starting from a location that is out of frame.  
Similarly, imagine including historical (e.g. previous year, or weekly cumulative values) river flow data without clearly indicating the time frame; or even worse - as some who lives next to some of these rivers - the percipitation data does not account for the watershed region and outflow when the waste water plants pipe out directly to the rivers/basins. In fact, many of the large rivers are diverted and any measured flow recorded could very likely not reach the sea at all, baring extreme events like floods.  
Other potential issues include selective data omission, exaggerated visual effects, or misleading color scales, all of which can distort the interpretation of the underlying scientific phenomena. E.g. the mg/ml3 values can be set to a scale that accounts for `[min,max]` of measured data used rather than currently displayed (bounded) values...  

And the data itself may be inadequate: is cloud coverage accounted for in the satellite observations? is the river chl/flow/layout calibrated and accounted for human interventions such as dams?...  

Note - this isn't an attack on any specific researcher or visualisation, just a personal rant. I'm also not at all an expert in this field but an observer, I really don't assume any misconduct or intentional misrepresentation on anyone's part.

## demo

![FossPulser Demo](demo.gif)

The original walkthrough has been privacy-sanitized: its opening local-folder
dialog was removed and the loaded-folder path is masked.

### Bloom tracking and watch-zone walkthrough

[Watch the captioned WebM](bloom-demo.webm) for playback/scrubbing, layer toggles,
adaptive faint-tail boundaries, local motion vectors, uncertain projections,
freehand watch zones, plant circles, and date-driven warning updates.

![Bloom tracking and experimental watch-zone demo](bloom-demo.gif)

The Nile Delta watch zone uses a manually chosen demonstration threshold, not
a real intake or toxicity criterion. Projections and warning states are
experimental, **not operational safety forecasts**.

Generated using E.U. Copernicus Marine Service Information. Other displayed
sources include NOAA CoastWatch, GMRT, HydroRIVERS/HydroWASTE, Natural Earth,
and Open-Meteo/ERA5. See [source credits and provider terms](docs/DATA_SOURCES.md);
the code's MIT license does not relicense third-party observations or imagery.


## Features

- Zoomable map with global Natural Earth context and detailed local bundles.
- Daily chlorophyll and sea-surface-temperature overlays where source coverage exists.
- Static long-term-average HydroRIVERS discharge styling, not live river-flow measurements.
- Coarse Open-Meteo/ERA5-derived precipitation point samples.
- HydroWASTE wastewater facilities and preset-owned desalination metadata.
- Numeric WGS84 bounds and a “fetch displayed area” action.
- Background downloads and rendering with per-source progress, warnings, cancellation, and partial-layer status.
- Local prefetched bundles loaded by default when available.
- Experimental offline bloom explorer: adaptive faint-tail outlines, local motion vectors, opt-in 1-3-day scenarios, and persistent watch zones.
- Optional Copernicus Marine credentials supplied through the environment, the official user credential store, or session-only GUI fields.
- Synthetic taxonomy demonstrations only for the Eastern Mediterranean research preset or an explicit user-supplied configuration.

## Requirements

- Linux for the currently verified development environment.
- [Pixi](https://pixi.sh/) for the Python environment and native build libraries.
- A Rust toolchain matching [`rust-toolchain.toml`](rust-toolchain.toml).
- Network access for data acquisition. Copernicus Marine layers additionally require a free account; global NOAA layers do not use that account.

Install the environment and build the app:

```bash
pixi install
pixi run app-build
```

Run the app:

```bash
pixi run app-run
```

> **Build with the pixi tasks, not a raw `pixi run cargo build`.** The pixi
> environment includes a MinGW cross toolchain for the Windows build, and its
> activation exports `CC`/`CXX`/`AR` pointing at the MinGW compilers. The
> `app-build`/`app-run` tasks override those back to the conda Linux
> toolchain; a raw `pixi run cargo build --manifest-path ./app/Cargo.toml`
> compiles native C build scripts (e.g. blake3) into Windows COFF objects and
> fails to link on Linux. Building outside pixi (`cargo build`) works as usual.

The app discovers the Pixi Python worker automatically. Set `FOSSPULSER_WORKER` to a Python executable if the worker is elsewhere. The Python environment must contain the dependencies declared in [`pixi.toml`](pixi.toml).

## Experimental bloom explorer

With the local Eastern Mediterranean bundle loaded, use **Bloom explorer** at the
top of the right sidebar. The **Edges**, **Motion**, and **Zones** tabs expose
independent controls. Press **Update analysis / warnings** after changing analysis
settings; playback pauses while a cancellable background worker runs.

**Edges:** strong seeds use the concentration threshold (default 0.5 mg/m^3).
Adaptive edges grow through connected, locally enhanced cells down to a separate
tail floor (default 0.02 mg/m^3 and 10% enhancement over a weighted local
log-concentration background). **Faint-tail preset** uses 0.1 / 0.02 / 10%.
This captures the weak offshore tail on **2026-08-02** without lowering the strong
seed threshold across the whole sea. Lower enhancement can include more background;
disable adaptive edges to recover absolute-threshold detection.
Select a numbered map marker or a patch in the sidebar for its statistics.
Patch numbers are local to that analysis, not persistent identities across dates.
Boundaries, cell vectors, and projections can be hidden independently.

Analysis uses the primary `raw/chlorophyll.nc` product on its native
regular grid and the bundle's land mask; it does not analyze display colors,
supplementary NOAA coverage, rivers, or lakes. A patch must contain at least nine
source cells. The default 0.5 mg/m^3 threshold is an exploratory setting, not a
biological bloom definition. Finite-value coverage describes only the native
marine footprint, not cloud-free observations: the provider may already have
interpolated its product. This analysis adds no spatial or temporal filling.

**Motion:** blooms are partitioned into approximately 8 km cells (adjustable
4-30 km), each matched independently using up to four trailing calendar days.
Cyan arrows require at least two consecutive, consistent daily matches with
adequate correlation and a distinct correlation peak. Amber arrows, hidden until
**Low-confidence scenarios** is enabled, retain weak, tied, one-pair, or inconsistent
candidates. They are exploratory alternatives, not reliable predictions or
calibrated probabilities. Flat patterns, missing support, and search-limit matches
remain unknown (gray crosses). Stationary matches are dots, not fabricated arrows.
Arrow lengths are magnified and capped for readability; enable speed labels
(km/day), hover/click a cell, or use **Find next moving cell** for numerical
speed, north-referenced bearing, supporting dates, and quality details.
Motion spread plus a grid floor is **not** a calibrated confidence interval.
The speed search limit is 25 km/day.

The **Example: 2026-08-02** button appears when that date exists and selects the
faint-tail preset and 8 km cells. In the bundled data it exposes both nonzero
supported and ambiguous movement, unlike earlier whole-patch-only matching.
**Experimental +N day layer** enables an optional 1-3-day projection for the
selected patch: orange/dashed for supported cell scenarios and purple for
alternative scenarios when enabled. Trajectories stop at land, missing data, or
map boundaries, including barriers between source and destination.
This is straight-line chlorophyll-pattern extrapolation, not measured currents
or a validated forecast. It does not model growth, decay, species, or toxicity.
Synthetic translation recovery is not evidence of real forecast skill;
the earlier five-date whole-patch check showed no improvement over persistence.

**Zones:** enter a name, user-defined intensity threshold in mg/m^3, and a 1-3-day
watch horizon, then **Draw a red zone** and drag a simple loop on the map.
Panning/zooming is disabled while drawing; release to validate and save, or cancel
from the tab. Select a saved zone to apply new settings or remove it individually.
Alternatively add adjustable 1-50 km circles at Israeli desalination facility
pins. These are **not verified seawater intake coordinates**.

Zones are geographic and persist across restarts in
`$XDG_CONFIG_HOME/fosspulser/bloom-zones.json` (otherwise
`~/.config/fosspulser/bloom-zones.json`). An unreadable/invalid file is reported
and never silently overwritten. Zone edits rerun analysis. Date/bundle changes
clear stale results immediately and recheck saved zones after playback/scrubbing
pauses. Invalid settings or failed analysis leave warnings **unknown**, never safe.
The zone's warning horizon is independent of the displayed projection horizon.

- **OBSERVED (red):** the configured intensity is already present in the zone.
- **WARNING (red):** a supported local pattern scenario enters within the horizon.
- **POSSIBLE (amber):** only an ambiguous/alternative scenario enters.
- **UNKNOWN:** missing coverage, untracked abnormal cells, or an out-of-footprint zone.
- **NO_HIT:** no modeled arrival; explicitly **not an all-clear**.

Warnings evaluate passage along the whole trajectory, not just its endpoint,
carrying source intensity unchanged. Arrival is rounded to whole days. A map
badge remains visible when the sidebar is scrolled. Watch thresholds are manual
exploratory settings, not biological abnormality criteria. This is **not an
operational safety, toxicity, or desalination-intake alarm system**.

Analysis is offline and leaves source bundles unchanged. Cached results and
overlays are stored in `$XDG_CACHE_HOME/fosspulser/bloom`, or
`~/.cache/fosspulser/bloom` when unset, keyed by input paths, file sizes/mtimes,
date, all analysis/watch settings, and algorithm version. Deleting that cache forces recomputation;
it contains locally derived provider data and must not be included in releases.

## Local data and prefetched bundles

Data is resolved at runtime in this order:

1. `FOSSPULSER_DATA_DIR`, when set.
2. A `data/` directory beside the running executable, when present.
3. The repository `data/` directory as a development fallback.

A local data root contains an `active.json` pointer and versioned directories under `bundles/`. Each bundle has its own raw inputs, curated layers, frames, manifest, and non-secret metadata. New work is built in staging and activated only after validation. Existing bundles remain usable if a job fails or is cancelled.

To use an existing research bundle without copying it into the repository:

```bash
export FOSSPULSER_DATA_DIR=/absolute/path/to/local/fosspulser-data
pixi run app-run
```

To migrate an original FossPulser `data/` tree non-destructively:

```bash
pixi run python -m pipeline migrate /path/to/original/data /path/to/external/fosspulser-data
```

The source directory is never modified. Verify the migrated bundle before deleting any original copy.

## Fetch data from the GUI

1. Open **Fetch data**.
2. Enter west, south, east, and north in WGS84 degrees, or navigate the map and choose **Fetch displayed area**.
3. Set the start date and optionally an end date. A blank end date means the latest available observation. New requests default to `2022-01-01`.
4. Optionally enter Copernicus Marine credentials. These values are sent to the worker in memory for the current job only and are never saved by FossPulser.
5. Start the job and monitor source progress and warnings. Independent sources may complete even when another source is unavailable.

Large areas and long daily time ranges can require substantial bandwidth, memory, and disk space. Reduce the area or date range when necessary. A partial bundle is labeled explicitly; missing observations are not invented.

## Fetch data from the CLI

Inspect source capabilities without downloading:

```bash
pixi run python -m pipeline inspect \
  --west -120 --south 20 --east -110 --north 30 \
  --start-date 2022-01-01 --end-date 2024-01-02
```

Fetch and build a custom area:

```bash
pixi run python -m pipeline fetch \
  --west -120 --south 20 --east -110 --north 30 \
  --name pacific-example \
  --start-date 2022-01-01 --end-date 2024-01-02 \
  --data-root /absolute/path/to/local/fosspulser-data
```

Use the Eastern Mediterranean preset:

```bash
pixi run python -m pipeline fetch --preset eastern-mediterranean \
  --data-root /absolute/path/to/local/fosspulser-data
```

To also mark where the Mediterranean gap-free chlorophyll was interpolated by the provider, add the optional cloud-masked L3 source (Copernicus account required; roughly doubles the chlorophyll download):

```bash
pixi run python -m pipeline fetch --preset eastern-mediterranean \
  --sources bathymetry,boundaries,rivers,facilities,chlorophyll,chlorophyll_l3,turbidity,sst,precipitation \
  --data-root /absolute/path/to/local/fosspulser-data
```

Each chlorophyll frame then carries `observed_fraction`, `gap_filled_pixels` and a hatched `gap_fill_path` overlay in the manifest. These are `null` on dates without L3 data, which means unknown, not fully observed. The optional `turbidity` source adds `turbidity_frames`: daily cloud-masked red reflectance Rrs(670), a sediment proxy, drawn tan to cream where water is turbid and left transparent where clouds hid the sea. Near river mouths, satellite chlorophyll can partly be sediment, so comparing the two layers helps tell a plume from a bloom.

For daily river flow instead of the static HydroRIVERS average, add the optional `river_flow` source. It uses GloFAS v4 (Copernicus) through the [riverpulse](https://github.com/sofia2027/riverpulse) package, which `pixi install` includes. It needs a free Early Warning Data Store token with the CEMS-FLOODS licence accepted (see [`docs/DATA_SOURCES.md`](docs/DATA_SOURCES.md)). Each day then gets a river frame (`river_flow_frames` in the manifest) drawn in the rivers layer's style but coloured by that day's modelled flow. GloFAS is a model, not gauge measurements, and Copernicus queues requests, so a year can take from minutes to hours to arrive.

## Storm-response analysis

With daily river flow and chlorophyll in a bundle, an offline analysis asks whether sea cells near river mouths change more after high-flow events than an offshore reference strip. It reruns the same composite on cloud-masked chlorophyll and on the turbidity proxy when the bundle has them: the first tells whether the signal survives without the provider's gap filling, the second whether it may be sediment rather than algae.

```bash
pixi run python -m pipeline.storm_response --bundle /path/to/fosspulser-data/bundles/<id> --out storm_response.json
```

The result lists the river mouths used, the number of storms, the mean change over days 0-8 (log10, with a 95% interval over storms), the share of storms with a rise, and a p-value against a null that shifts all flood dates together. Storms bring rough seas as well as rain, and waves alone can stir up sediment. If the bundle also has the optional `waves` source, each layer gets a second result, `wave_adjusted`: the effect of waves is learned on days without floods, removed from every day, and the same composite is rerun. `wave_effect` reports that effect and warns when flood days had rougher seas than any quiet day; `waves` reports how much rougher seas are during floods. The unadjusted results do not change. Intervals from few storms are too narrow: in simulations with nine storms, the 95% interval held the true value about 85% of the time.

It is an association, not proof of cause, and it does not modify the bundle. The method is described at the top of [`pipeline/storm_response.py`](pipeline/storm_response.py).

The worker protocol is newline-delimited JSON. It accepts a request envelope on standard input and emits progress events on standard output. Credentials must be supplied in that input envelope, never as command-line arguments.

## Credentials

The Copernicus client supports its normal user-level login flow and environment variables:

Set `COPERNICUSMARINE_SERVICE_USERNAME` and `COPERNICUSMARINE_SERVICE_PASSWORD` in your shell or local credential manager. Keep real values out of source files and command history where possible.

See [Copernicus Marine registration](https://data.marine.copernicus.eu/register) and the [Copernicus Marine Python client](https://github.com/mercator-ocean/copernicus-marine-toolbox). Do not commit a populated `.env`, credential store, token, or password. [` .env.example`](.env.example) contains variable names only.

## Source data and terms

See [`docs/DATA_SOURCES.md`](docs/DATA_SOURCES.md) for exact product IDs, official links, citations, coverage, authentication, and limitations. The main providers are:

- [Copernicus Marine Service](https://marine.copernicus.eu/) — Mediterranean chlorophyll and SST products.
- [NOAA CoastWatch ERDDAP](https://coastwatch.noaa.gov/erddap) — global daily VIIRS chlorophyll and blended GHRSST.
- [HydroRIVERS / HydroSHEDS](https://www.hydrosheds.org/products/hydrorivers) — static river network and long-term-average discharge.
- [HydroWASTE](https://doi.org/10.5194/essd-14-559-2022) — wastewater facility records; [Figshare archive](https://doi.org/10.6084/m9.figshare.14847786.v1).
- [Natural Earth](https://www.naturalearthdata.com/) — countries, populated places, and lakes.
- [GMRT](https://www.gmrt.org/) — terrain and bathymetry through its GridServer API.
- [Open-Meteo Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api) — ERA5-derived precipitation point queries.

## Libraries

- [Rune](https://github.com/anomalyco/rune) — native UI and animation.
- [Forge3D](https://github.com/milos-agathon/forge3d) — optional terrain rendering.
- [Pixi](https://pixi.sh/) — environment and task management.
- [Rust](https://www.rust-lang.org/) and [Serde](https://serde.rs/) — application and manifest/worker serialization.
- [Requests](https://requests.readthedocs.io/) — HTTP acquisition.
- [Xarray](https://docs.xarray.dev/) and [NetCDF4](https://unidata.github.io/netcdf4-python/) — scientific data handling.
- [Rasterio](https://rasterio.readthedocs.io/) — GeoTIFF input.
- [NumPy](https://numpy.org/) and [SciPy](https://scipy.org/) — numerical processing and interpolation.
- [Matplotlib](https://matplotlib.org/) and [Pillow](https://python-pillow.org/) — raster rendering.
- [PyShp](https://github.com/GeospatialPython/pyshp) — shapefile reading.
- [Copernicus Marine Toolbox](https://github.com/mercator-ocean/copernicus-marine-toolbox) — authenticated marine product access.

## Reuse and extension

See [`docs/EXTENDING.md`](docs/EXTENDING.md) for adding a geographic preset, source adapter, layer, or taxonomy configuration. See [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) for architecture and validation commands.

The code is released under the MIT license in [`LICENSE`](LICENSE). Provider data remains subject to its own licenses, terms, citations, and redistribution restrictions. The MIT license does not relicense third-party data.

## Publication safety

The source tree contains code and documentation only. Before publishing, review the source snapshot, release assets, and local configuration for credentials or generated data. Release guidance is provided in [`docs/PUBLICATION.md`](docs/PUBLICATION.md).
