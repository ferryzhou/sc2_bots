"""Intel & feature extraction layer for OvermindBot (Zerg).

Tracks fog-of-war enemy memory units with decay, estimates enemy economy and
rush probability, and constructs normalized MacroSnapshot and CombatSnapshot
objects for runtime policy inference and offline-RL logging.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .rl_schema import CombatSnapshot, MacroSnapshot

# Approximate mineral + 1.5*vespene value for common SC2 units
UNIT_VALUES: dict[str, float] = {
    # Zerg
    "ZERGLING": 25.0,
    "BANELING": 87.5,
    "ROACH": 112.5,
    "RAVAGER": 225.0,
    "HYDRALISK": 175.0,
    "LURKERMP": 300.0,
    "MUTALISK": 250.0,
    "CORRUPTOR": 300.0,
    "QUEEN": 150.0,
    "ULTRALISK": 600.0,
    "BROODLORD": 475.0,
    # Terran
    "MARINE": 50.0,
    "MARAUDER": 137.5,
    "REAPER": 125.0,
    "HELLION": 100.0,
    "SIEGETANK": 337.5,
    "SIEGETANKSIEGED": 337.5,
    "THOR": 600.0,
    "MEDIVAC": 250.0,
    "VIKINGFIGHTER": 262.5,
    "LIBERATOR": 375.0,
    "BANSHEE": 300.0,
    "BATTLECRUISER": 850.0,
    "CYCLONE": 275.0,
    "WIDOWMINE": 112.5,
    # Protoss
    "ZEALOT": 100.0,
    "STALKER": 200.0,
    "ADEPT": 137.5,
    "SENTRY": 200.0,
    "IMMORTAL": 425.0,
    "COLOSSUS": 600.0,
    "DISRUPTOR": 375.0,
    "ARCHON": 450.0,
    "HIGHTEMPLAR": 275.0,
    "DARKTEMPLAR": 312.5,
    "PHOENIX": 300.0,
    "VOIDRAY": 475.0,
    "ORACLE": 375.0,
    "CARRIER": 725.0,
    "TEMPEST": 512.5,
}

SPLASH_UNITS = {
    "BANELING",
    "LURKERMP",
    "SIEGETANK",
    "SIEGETANKSIEGED",
    "WIDOWMINE",
    "COLOSSUS",
    "DISRUPTOR",
    "HIGHTEMPLAR",
    "ARCHON",
    "LIBERATOR",
}


AIR_OR_CLOAK_THREATS = frozenset({
    "BANSHEE",
    "ORACLE",
    "VOIDRAY",
    "PHOENIX",
    "MUTALISK",
    "LIBERATOR",
    "LIBERATORAG",
    "BATTLECRUISER",
    "CARRIER",
    "TEMPEST",
    "DARKTEMPLAR",
    "WIDOWMINE",
    "WIDOWMINEBURROWED",
    "LURKERMP",
    "LURKERMPBURROWED",
    "STARPORT",
    "STARGATE",
    "DARKSHRINE",
    "SPIRE",
    "GREATERSPIRE",
})


def unit_value(unit: Any) -> float:
    name = getattr(getattr(unit, "type_id", None), "name", "").upper()
    return UNIT_VALUES.get(name, 100.0)


@dataclass
class MemoryUnit:
    tag: int
    name: str
    position: Any
    value: float
    is_flying: bool
    is_light: bool
    is_armored: bool
    last_seen: float


class ZergIntel:
    """Maintains enemy fog-of-war memory and extracts RL state snapshots."""

    MEMORY_TTL_SEC = 45.0

    def __init__(self) -> None:
        self.enemy_memory: dict[int, MemoryUnit] = {}
        self.supply_blocked_sec: float = 0.0
        self.enemy_air_or_cloak_seen: bool = False
        self._last_time: float = 0.0

    def update(self, bot: Any) -> None:
        now = float(bot.time)
        dt = max(0.0, now - self._last_time)
        self._last_time = now

        if bot.supply_left <= 0 and bot.supply_cap < 200:
            self.supply_blocked_sec += dt

        # Refresh enemy unit memory
        for enemy in bot.enemy_units:
            if getattr(enemy, "is_structure", False):
                continue
            name = getattr(getattr(enemy, "type_id", None), "name", "").upper()
            if name in AIR_OR_CLOAK_THREATS or bool(getattr(enemy, "is_cloaked", False)):
                self.enemy_air_or_cloak_seen = True
            if name in ("SCV", "PROBE", "DRONE", "OVERLORD", "LARVA", "EGG"):
                continue
            self.enemy_memory[enemy.tag] = MemoryUnit(
                tag=enemy.tag,
                name=name,
                position=enemy.position,
                value=unit_value(enemy),
                is_flying=bool(getattr(enemy, "is_flying", False)),
                is_light=bool(getattr(enemy, "is_light", False)),
                is_armored=bool(getattr(enemy, "is_armored", False)),
                last_seen=now,
            )

        if not self.enemy_air_or_cloak_seen:
            for st in getattr(bot, "enemy_structures", ()):
                sname = getattr(getattr(st, "type_id", None), "name", "").upper()
                if sname in AIR_OR_CLOAK_THREATS:
                    self.enemy_air_or_cloak_seen = True
                    break

        # Prune expired memory units
        expired = [
            tag for tag, mu in self.enemy_memory.items()
            if now - mu.last_seen > self.MEMORY_TTL_SEC
        ]
        for tag in expired:
            del self.enemy_memory[tag]

    def build_macro_snapshot(self, bot: Any) -> MacroSnapshot:
        from sc2.ids.unit_typeid import UnitTypeId

        now = float(bot.time)
        enemy_race = getattr(bot.enemy_race, "name", "Random").lower()
        bases = bot.townhalls.amount
        workers = bot.workers.amount
        ideal_workers = max(16, bases * 16 + bot.gas_buildings.amount * 3)

        # Own army breakdown
        own_army = bot.units.filter(
            lambda u: u.type_id not in {
                UnitTypeId.DRONE,
                UnitTypeId.OVERLORD,
                UnitTypeId.OVERSEER,
                UnitTypeId.LARVA,
                UnitTypeId.EGG,
            }
        )
        own_val = 0.0
        ling_val = roach_val = hydra_val = air_val = 0.0
        for u in own_army:
            v = unit_value(u)
            own_val += v
            if u.type_id in (UnitTypeId.ZERGLING, UnitTypeId.BANELING):
                ling_val += v
            elif u.type_id in (UnitTypeId.ROACH, UnitTypeId.RAVAGER):
                roach_val += v
            elif u.type_id in (UnitTypeId.HYDRALISK, UnitTypeId.LURKERMP, UnitTypeId.LURKERMPBURROWED):
                hydra_val += v
            elif u.is_flying:
                air_val += v

        # Enemy memory summary
        home_anchor = bot.townhalls.first.position if bot.townhalls else bot.start_location
        enemy_val = enemy_air = enemy_light = enemy_armored = threat_home = 0.0
        for mu in self.enemy_memory.values():
            enemy_val += mu.value
            if mu.is_flying:
                enemy_air += mu.value
            if mu.is_light:
                enemy_light += mu.value
            if mu.is_armored:
                enemy_armored += mu.value
            if mu.position.distance_to(home_anchor) <= 32.0:
                threat_home += mu.value

        enemy_bases_est = max(
            1,
            bot.enemy_structures.filter(
                lambda s: s.type_id in {
                    UnitTypeId.COMMANDCENTER,
                    UnitTypeId.ORBITALCOMMAND,
                    UnitTypeId.PLANETARYFORTRESS,
                    UnitTypeId.NEXUS,
                    UnitTypeId.HATCHERY,
                    UnitTypeId.LAIR,
                    UnitTypeId.HIVE,
                }
            ).amount,
        )

        # Rush signal: early enemy presence near home or high early army vs 1-base
        rush_sig = 0.0
        if now < 300.0:
            if threat_home >= 200.0:
                rush_sig = min(1.0, threat_home / 600.0)
            elif enemy_val >= 500.0 and enemy_bases_est <= 1:
                rush_sig = 0.75

        static_def = (
            bot.structures(UnitTypeId.SPINECRAWLER).amount
            + bot.structures(UnitTypeId.SPORECRAWLER).amount
        )

        return MacroSnapshot(
            game_time=now,
            enemy_race=enemy_race,
            workers=workers,
            bases=bases,
            minerals=int(bot.minerals),
            vespene=int(bot.vespene),
            supply_used=int(bot.supply_used),
            supply_cap=int(bot.supply_cap),
            larva=bot.larva.amount,
            queens=bot.units(UnitTypeId.QUEEN).amount,
            ideal_workers=ideal_workers,
            has_pool=bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists,
            has_lair=bot.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).ready.exists,
            has_hive=bot.structures(UnitTypeId.HIVE).ready.exists,
            has_roach_warren=bot.structures(UnitTypeId.ROACHWARREN).ready.exists,
            has_bane_nest=bot.structures(UnitTypeId.BANELINGNEST).ready.exists,
            has_hydra_den=bot.structures(UnitTypeId.HYDRALISKDEN).ready.exists,
            has_spire=bot.structures({UnitTypeId.SPIRE, UnitTypeId.GREATERSPIRE}).ready.exists,
            has_lurker_den=bot.structures(UnitTypeId.LURKERDENMP).ready.exists,
            static_defense=static_def,
            own_army_value=own_val,
            own_ling_ratio=ling_val / (own_val + 400.0),
            own_roach_ravager_ratio=roach_val / (own_val + 400.0),
            own_hydra_ratio=hydra_val / (own_val + 400.0),
            own_air_ratio=air_val / (own_val + 400.0),
            own_upgrade_count=len(getattr(bot.state, "upgrades", ())),
            enemy_bases_est=enemy_bases_est,
            enemy_army_value=enemy_val,
            enemy_air_ratio=enemy_air / (enemy_val + 400.0),
            enemy_light_ratio=enemy_light / (enemy_val + 400.0),
            enemy_armored_ratio=enemy_armored / (enemy_val + 400.0),
            enemy_threat_at_home=threat_home,
            enemy_rush_signal=rush_sig,
            supply_blocked_sec=self.supply_blocked_sec,
        )

    def build_combat_snapshot(self, bot: Any, own_squad: Any, enemy_squad: Any) -> CombatSnapshot:
        own_val = sum(unit_value(u) for u in own_squad)
        enemy_val = sum(unit_value(u) for u in enemy_squad)

        own_hp = sum(u.health + u.shield for u in own_squad)
        own_hp_max = sum(max(1.0, u.health_max + u.shield_max) for u in own_squad)
        enemy_hp = sum(u.health + u.shield for u in enemy_squad)
        enemy_hp_max = sum(max(1.0, u.health_max + u.shield_max) for u in enemy_squad)

        own_dps = sum(max(u.ground_dps, u.air_dps) for u in own_squad)
        enemy_dps = sum(max(u.ground_dps, u.air_dps) for u in enemy_squad)

        own_rng = (
            sum(max(u.ground_range, u.air_range) for u in own_squad) / max(1, len(own_squad))
        )
        enemy_rng = (
            sum(max(u.ground_range, u.air_range) for u in enemy_squad) / max(1, len(enemy_squad))
        )

        own_aa = sum(unit_value(u) for u in own_squad if u.can_attack_air)
        enemy_air = sum(unit_value(u) for u in enemy_squad if u.is_flying)

        own_splash = sum(
            1 for u in own_squad if getattr(u.type_id, "name", "").upper() in SPLASH_UNITS
        )
        enemy_splash = sum(
            1 for u in enemy_squad if getattr(u.type_id, "name", "").upper() in SPLASH_UNITS
        )

        on_creep = False
        if len(own_squad) > 0:
            center = own_squad.center
            try:
                on_creep = bool(bot.has_creep(center))
            except Exception:
                on_creep = False

        return CombatSnapshot(
            own_value=own_val,
            enemy_value=enemy_val,
            own_hp_frac=own_hp / max(1.0, own_hp_max),
            enemy_hp_frac=enemy_hp / max(1.0, enemy_hp_max),
            own_dps=own_dps,
            enemy_dps=enemy_dps,
            own_range_avg=own_rng,
            enemy_range_avg=enemy_rng,
            own_anti_air_ratio=own_aa / max(1.0, own_val),
            enemy_air_ratio=enemy_air / max(1.0, enemy_val),
            own_splash_count=own_splash,
            enemy_splash_count=enemy_splash,
            on_creep=on_creep,
        )
