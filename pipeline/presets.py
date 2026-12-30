"""Named geographic presets loaded from ``config/regions.toml``.

A preset is project-authored metadata only: bounds, a default start date and
optional regional annotations. Downloaded data and credentials never belong
in the TOML file.

Table names use underscores (``eastern_mediterranean``); the CLI accepts the
same name with hyphens (``eastern-mediterranean``).
"""
from __future__ import annotations

import datetime as dt
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

REGIONS_TOML = Path(__file__).resolve().parents[1] / "config" / "regions.toml"
DEFAULT_PRESET = "eastern_mediterranean"


@dataclass(frozen=True)
class Preset:
    key: str
    name: str
    bbox: tuple[float, float, float, float]
    start_date: dt.date
    featured_rivers: tuple[str, ...] = ()
    taxonomy_demo: bool = False
    israel_annotations: bool = False

    @property
    def cli_name(self) -> str:
        return self.key.replace("_", "-")


def normalize_key(name: str) -> str:
    return name.strip().lower().replace("-", "_")


def _parse(key: str, table: dict) -> Preset:
    try:
        bbox = tuple(float(table[side]) for side in ("west", "south", "east", "north"))
    except KeyError as error:
        raise ValueError(f"preset {key!r} is missing {error.args[0]!r}") from None
    start = table.get("start_date", "2022-01-01")
    start = start if isinstance(start, dt.date) else dt.date.fromisoformat(str(start))
    return Preset(
        key=key,
        name=str(table.get("name", key)),
        bbox=bbox,  # type: ignore[arg-type]
        start_date=start,
        featured_rivers=tuple(str(river) for river in table.get("featured_rivers", ())),
        taxonomy_demo=bool(table.get("taxonomy_demo", False)),
        israel_annotations=bool(table.get("israel_annotations", False)),
    )


@lru_cache(maxsize=None)
def load_presets(path: Path = REGIONS_TOML) -> dict[str, Preset]:
    with open(path, "rb") as handle:
        data = tomllib.load(handle)
    return {key: _parse(key, table) for key, table in data.items() if isinstance(table, dict)}


def get_preset(name: str | None) -> Preset | None:
    """The named preset, or None for a custom area. An unknown name is an error."""
    if not name:
        return None
    presets = load_presets()
    key = normalize_key(name)
    if key not in presets:
        raise ValueError(f"unknown preset {name!r}; available: {', '.join(sorted(presets))}")
    return presets[key]


def cli_names() -> list[str]:
    return sorted(preset.cli_name for preset in load_presets().values())


def featured_rivers(name: str | None) -> tuple[str, ...]:
    preset = get_preset(name)
    return preset.featured_rivers if preset else ()


def taxonomy_demo(name: str | None) -> bool:
    preset = get_preset(name)
    return bool(preset and preset.taxonomy_demo)


def israel_annotations(name: str | None) -> bool:
    """Israel mask, hand-added Israeli place labels and desalination plant metadata."""
    preset = get_preset(name)
    return bool(preset and preset.israel_annotations)
