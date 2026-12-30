"""Optional significant wave height from the Copernicus Mediterranean wave reanalysis.

Used by ``pipeline.storm_response`` to separate wave resuspension from river plumes;
it has no map layer. The product is hourly, so it is read a month at a time and only
the daily mean and maximum are kept (``raw/waves.nc``: ``hs_mean``, ``hs_max``, metres).
Model output, not buoy measurements.
"""
from __future__ import annotations

import datetime as dt

import xarray as xr

from pipeline.jobs import JobCancelled, JobContext
from pipeline.sources.common import copernicus_credentials
from pipeline.sources.satellite import MEDITERRANEAN, _dataset_last_day

WAVES_MY = "cmems_mod_med_wav_my_4.2km_PT1H-i"
WAVES_NRT = "cmems_mod_med_wav_anfc_4.2km_PT1H-i"      # analysis and forecast; forecast days are never requested
WAVES_VARIABLE = "VHM0"
MIN_HOURS = 20      # hours a day must have to count


def daily_waves(hourly: xr.DataArray) -> xr.Dataset:
    """Daily mean and maximum of hourly wave height. Days with too few hours are dropped."""
    days = hourly.resample(time="1D")
    complete = hourly["time"].resample(time="1D").count() >= MIN_HOURS
    daily = xr.Dataset({"hs_mean": days.mean(), "hs_max": days.max()}).isel(time=complete.values)
    for name, label in (("hs_mean", "daily mean"), ("hs_max", "daily maximum")):
        daily[name].attrs = {"units": "m", "long_name": f"{label} of hourly significant wave height"}
    return daily


def _months(start: dt.date, end: dt.date) -> list[tuple[dt.date, dt.date]]:
    spans = []
    while start <= end:
        next_month = (start.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        spans.append((start, min(end, next_month - dt.timedelta(days=1))))
        start = next_month
    return spans


def fetch_waves(context: JobContext) -> None:
    bbox = context.request.bbox
    coverage = None if bbox.crosses_dateline else bbox.intersection(MEDITERRANEAN)
    if coverage is None:
        context.status("waves", "unavailable", "Mediterranean Copernicus product does not cover this area")
        return
    try:
        import copernicusmarine as cm
        credentials = copernicus_credentials(context)
        start = context.request.start_date
        end = min(context.request.end_date, dt.date.today() - dt.timedelta(days=1))
        last = _dataset_last_day(cm, WAVES_MY)
        spans = [(WAVES_MY, *span) for span in _months(start, min(end, last))]
        spans += [(WAVES_NRT, *span) for span in _months(max(start, last + dt.timedelta(days=1)), end)]
        if not spans:
            raise RuntimeError("no wave data in the requested range")
        parts = []
        for index, (dataset_id, first, final) in enumerate(spans):
            context.report("download", "waves", f"requesting {first}..{final}", completed=index, total=len(spans))
            with cm.open_dataset(
                dataset_id=dataset_id, variables=[WAVES_VARIABLE],
                minimum_longitude=coverage.west, maximum_longitude=coverage.east,
                minimum_latitude=coverage.south, maximum_latitude=coverage.north,
                start_datetime=f"{first}T00:00:00", end_datetime=f"{final}T23:00:00",
                **credentials,
            ) as hourly:
                parts.append(daily_waves(hourly[WAVES_VARIABLE].load()))
        output = context.paths.raw / "waves.nc"
        temporary = output.with_suffix(".tmp.nc")
        # Both products share one grid; "override" ignores float noise in its coordinates.
        xr.concat(parts, dim="time", join="override").to_netcdf(temporary)
        temporary.replace(output)
        context.status("waves", "complete", "Mediterranean wave height downloaded (daily mean and maximum)",
                       product=WAVES_MY, coverage=list(coverage.as_tuple()))
    except JobCancelled:
        raise
    except Exception as error:
        context.status("waves", "unavailable",
                       f"Copernicus unavailable: {type(error).__name__}: {error}; no wave adjustment for this bundle")
