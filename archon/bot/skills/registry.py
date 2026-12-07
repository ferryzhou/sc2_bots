"""Registry mapping UnitTypeId and skill names to isolated UnitSkill instances."""

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.skills.adept import AdeptSkill
from bot.skills.archon import ArchonSkill
from bot.skills.base import UnitSkill
from bot.skills.carrier import CarrierSkill
from bot.skills.colossus import ColossusSkill
from bot.skills.dark_templar import DarkTemplarSkill
from bot.skills.disruptor import DisruptorSkill
from bot.skills.high_templar import HighTemplarSkill
from bot.skills.immortal import ImmortalSkill
from bot.skills.mothership import MothershipSkill
from bot.skills.observer import ObserverSkill
from bot.skills.oracle import OracleSkill
from bot.skills.phoenix import PhoenixSkill
from bot.skills.probe import ProbeSkill
from bot.skills.sentry import SentrySkill
from bot.skills.stalker import StalkerSkill
from bot.skills.tempest import TempestSkill
from bot.skills.void_ray import VoidRaySkill
from bot.skills.warp_prism import WarpPrismSkill
from bot.skills.zealot import ZealotSkill

ALL_SKILL_CLASSES: tuple[type[UnitSkill], ...] = (
    AdeptSkill,
    ArchonSkill,
    CarrierSkill,
    DarkTemplarSkill,
    DisruptorSkill,
    HighTemplarSkill,
    MothershipSkill,
    OracleSkill,
    SentrySkill,
    StalkerSkill,
    TempestSkill,
    WarpPrismSkill,
    ZealotSkill,
    ColossusSkill,
    ImmortalSkill,
    PhoenixSkill,
    VoidRaySkill,
    ObserverSkill,
    ProbeSkill,
)


def build_skill_registry() -> tuple[dict[UnitID, UnitSkill], dict[str, UnitSkill]]:
    by_unit: dict[UnitID, UnitSkill] = {}
    by_name: dict[str, UnitSkill] = {}
    for cls in ALL_SKILL_CLASSES:
        inst = cls()
        by_name[inst.name] = inst
        for ut in inst.unit_types:
            by_unit[ut] = inst
    return by_unit, by_name
