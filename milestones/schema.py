"""Pure-Python schema and YAML/JSON loader for milestone benchmark specifications."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sparring.engine.loader import parse_simple_yaml

CONFIGS_DIR = Path(__file__).resolve().parent / "configs"
_VALID_RACES = frozenset({"protoss", "terran", "zerg"})


def _norm_upper_dict(raw: dict[str, Any] | None) -> dict[str, int]:
    if not raw:
        return {}
    return {str(k).strip().upper(): int(v) for k, v in raw.items()}


def _norm_upper_list(raw: list[Any] | None) -> list[str]:
    if not raw:
        return []
    return [str(x).strip().upper() for x in raw]


def _norm_tracked_structures(raw: list[Any] | None) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for item in raw or []:
        if isinstance(item, dict):
            name = str(item.get("structure") or item.get("name") or "").strip().upper()
            count = int(item.get("count", 1))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            name = str(item[0]).strip().upper()
            count = int(item[1])
        else:
            name = str(item).strip().upper()
            count = 1
        if name:
            out.append((name, max(1, count)))
    return out


@dataclass
class MilestoneRequirement:
    """Declarative target state representing a strategy milestone (e.g. M0 or M1)."""

    name: str
    min_bases: int = 0
    min_ready_bases: int = 0
    min_workers: int = 0
    structures: dict[str, int] = field(default_factory=dict)
    structures_started: dict[str, int] = field(default_factory=dict)
    units: dict[str, int] = field(default_factory=dict)
    min_army_supply: float = 0.0
    upgrades: list[str] = field(default_factory=list)
    staging_progress: float = 0.72
    require_staging: bool = True

    def __post_init__(self) -> None:
        self.name = str(self.name).strip()
        self.structures = _norm_upper_dict(self.structures)
        self.structures_started = _norm_upper_dict(self.structures_started)
        self.units = _norm_upper_dict(self.units)
        self.upgrades = _norm_upper_list(self.upgrades)
        self.min_bases = int(self.min_bases)
        self.min_ready_bases = int(self.min_ready_bases)
        self.min_workers = int(self.min_workers)
        self.min_army_supply = float(self.min_army_supply)
        self.staging_progress = float(self.staging_progress)
        self.require_staging = bool(self.require_staging)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MilestoneRequirement":
        return cls(
            name=data["name"],
            min_bases=data.get("min_bases", 0),
            min_ready_bases=data.get("min_ready_bases", 0),
            min_workers=data.get("min_workers", 0),
            structures=data.get("structures") or {},
            structures_started=data.get("structures_started") or {},
            units=data.get("units") or {},
            min_army_supply=data.get("min_army_supply", 0.0),
            upgrades=data.get("upgrades") or [],
            staging_progress=data.get("staging_progress", 0.72),
            require_staging=data.get("require_staging", True),
        )


@dataclass
class MilestoneBenchmarkSpec:
    """Configuration for a solitaire timing benchmark against a milestone chain."""

    name: str
    race: str
    default_strategy: str
    m1: MilestoneRequirement
    description: str = ""
    default_overrides: list[str] = field(default_factory=list)
    map_name: str = "PylonAIE_v4"
    max_duration_s: float = 360.0
    sustain_window_s: float = 60.0
    m0: MilestoneRequirement | None = None
    tracked_structures: list[tuple[str, int]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.name = str(self.name).strip()
        self.race = str(self.race).strip().lower()
        if self.race not in _VALID_RACES:
            raise ValueError(f"Unsupported race {self.race!r}; expected one of {sorted(_VALID_RACES)}")
        self.default_strategy = str(self.default_strategy).strip()
        self.default_overrides = [str(x) for x in (self.default_overrides or [])]
        self.max_duration_s = float(self.max_duration_s)
        self.sustain_window_s = float(self.sustain_window_s)
        self.tracked_structures = _norm_tracked_structures(self.tracked_structures)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["tracked_structures"] = [[s, c] for s, c in self.tracked_structures]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MilestoneBenchmarkSpec":
        m0_raw = data.get("m0")
        m0 = MilestoneRequirement.from_dict(m0_raw) if isinstance(m0_raw, dict) else None
        m1_raw = data.get("m1")
        if not isinstance(m1_raw, dict):
            raise ValueError("MilestoneBenchmarkSpec requires an 'm1' mapping")
        return cls(
            name=data["name"],
            race=data["race"],
            default_strategy=data["default_strategy"],
            description=data.get("description", ""),
            default_overrides=data.get("default_overrides") or [],
            map_name=data.get("map_name", "PylonAIE_v4"),
            max_duration_s=data.get("max_duration_s", 360.0),
            sustain_window_s=data.get("sustain_window_s", 60.0),
            m0=m0,
            m1=MilestoneRequirement.from_dict(m1_raw),
            tracked_structures=_norm_tracked_structures(data.get("tracked_structures")),
        )


def list_milestone_specs() -> list[str]:
    """Return sorted stems of built-in milestone YAML specs in ``milestones/configs/``."""
    if not CONFIGS_DIR.exists():
        return []
    return sorted(p.stem for p in CONFIGS_DIR.glob("*.yml"))


def _parse_yaml_text(text: str) -> dict[str, Any]:
    try:
        import yaml  # type: ignore[import-untyped]

        loaded = yaml.safe_load(text)
    except ImportError:
        loaded = parse_simple_yaml(text)
    if not isinstance(loaded, dict):
        raise ValueError("Milestone YAML must decode to a top-level mapping")
    return loaded


def load_milestone_spec(source: str | Path | dict[str, Any]) -> MilestoneBenchmarkSpec:
    """Load a ``MilestoneBenchmarkSpec`` from a preset name, YAML/JSON path, or dict."""
    if isinstance(source, dict):
        return MilestoneBenchmarkSpec.from_dict(source)
    if isinstance(source, MilestoneBenchmarkSpec):
        return source
    p = Path(source)
    if not p.exists() and not p.is_absolute():
        candidate = CONFIGS_DIR / f"{source}.yml"
        if candidate.exists():
            p = candidate
        else:
            candidate_yaml = CONFIGS_DIR / f"{source}.yaml"
            if candidate_yaml.exists():
                p = candidate_yaml
    if not p.exists():
        raise FileNotFoundError(f"Milestone spec not found: {source!r}")
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        raw = json.loads(text)
    else:
        raw = _parse_yaml_text(text)
    return MilestoneBenchmarkSpec.from_dict(raw)


__all__ = [
    "CONFIGS_DIR",
    "MilestoneBenchmarkSpec",
    "MilestoneRequirement",
    "list_milestone_specs",
    "load_milestone_spec",
]
