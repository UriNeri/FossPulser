"""Optional daily river discharge from GloFAS v4, through the riverpulse package.

GloFAS (Copernicus Emergency Management Service) is a modelled reanalysis of
daily river discharge on a ~5 km grid, 1979 onwards. It is not a gauge record:
dams, abstractions and diversions are represented only as far as the model
represents them. riverpulse (https://github.com/sofia2027/riverpulse, MIT)
handles the Early Warning Data Store request, its queue, and the cache.

Credentials: a personal access token from the Early Warning Data Store, with the
CEMS-FLOODS licence accepted. Either ``~/.cdsapirc`` points at
``https://ewds.climate.copernicus.eu/api``, or the worker envelope carries
``credentials.ewds.key`` (kept in memory for the job only), or the environment
holds ``FOSSPULSER_EWDS_KEY``. Values are never logged or written.
"""
from __future__ import annotations

import datetime as dt
import os
import shutil

from pipeline.jobs import JobContext

INSTALL_HINT = "install the optional riverpulse package (pip install riverpulse)"


def years_and_months(start: dt.date, end: dt.date) -> list[tuple[int, list[int] | None]]:
    """One GloFAS request per calendar year; None means the whole year."""
    out = []
    for year in range(start.year, end.year + 1):
        first = start.month if year == start.year else 1
        last = end.month if year == end.year else 12
        out.append((year, None if (first, last) == (1, 12) else list(range(first, last + 1))))
    return out


def _area(context: JobContext):
    from shapely.geometry import box
    from riverpulse.area import Area
    west, south, east, north = context.request.bbox.as_tuple()
    # continent_code only selects a HydroRIVERS archive inside riverpulse; FossPulser fetches rivers itself.
    return Area(name=context.request.name, geometry=box(west, south, east, north), continent_code="eu")


def _authenticate(context: JobContext) -> None:
    import riverpulse
    key = context.credentials.get("ewds", {}).get("key") or os.environ.get("FOSSPULSER_EWDS_KEY")
    riverpulse.auth(key=key) if key else riverpulse.auth()


def fetch_river_flow(context: JobContext) -> None:
    request = context.request
    if request.bbox.crosses_dateline:
        context.status("river_flow", "unavailable", "dateline-crossing areas are not supported for GloFAS yet")
        return
    try:
        import riverpulse  # noqa: F401
        from riverpulse import sources
    except ImportError:
        context.status("river_flow", "unavailable", f"no daily river flow: {INSTALL_HINT}")
        return
    try:
        _authenticate(context)
    except Exception as error:
        context.status("river_flow", "unavailable", f"GloFAS credentials missing or refused: {type(error).__name__}")
        return
    start = max(request.start_date, dt.date(sources.FIRST_YEAR, 1, 1))
    area = _area(context)
    fetched, failed = [], []
    for year, months in years_and_months(start, request.end_date):
        context.check_cancelled()
        context.report("download", "river_flow",
                       f"requesting GloFAS {year}" + (f" months {months[0]}-{months[-1]}" if months else "")
                       + " (Copernicus queues requests; this can take minutes to hours)")
        try:
            cached = sources.glofas(area, year, months=months)
            target = context.paths.raw / f"glofas_{year}.nc"
            shutil.copyfile(cached, target)
            fetched.append(year)
        except Exception as error:
            # Typically the latest months are not in the consolidated product yet.
            failed.append(f"{year}: {type(error).__name__}")
    if not fetched:
        context.status("river_flow", "unavailable", "no GloFAS year could be fetched: " + "; ".join(failed))
    elif failed:
        context.status("river_flow", "partial", f"GloFAS years {fetched}; missing " + "; ".join(failed),
                       product="GloFAS v4 consolidated reanalysis")
    else:
        context.status("river_flow", "complete", f"GloFAS years {fetched}", product="GloFAS v4 consolidated reanalysis")
