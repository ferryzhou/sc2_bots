"""Scouting and persistent enemy intelligence -> immutable EnemyRead."""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.unit import Unit

from bot.types import EnemyRead, ThreatProfile

LIGHT_GROUND_TYPES = {
    UnitID.ZERGLING,
    UnitID.ZERGLINGBURROWED,
    UnitID.BANELING,
    UnitID.BANELINGBURROWED,
    UnitID.HYDRALISK,
    UnitID.HYDRALISKBURROWED,
    UnitID.LOCUSTMP,
    UnitID.LOCUSTMPFLYING,
    UnitID.INFESTOR,
    UnitID.INFESTORBURROWED,
    UnitID.BROODLING,
    UnitID.MARINE,
    UnitID.REAPER,
    UnitID.HELLION,
    UnitID.GHOST,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.ZEALOT,
    UnitID.ADEPT,
    UnitID.HIGHTEMPLAR,
    UnitID.DARKTEMPLAR,
    UnitID.SENTRY,
}
ARMORED_GROUND_TYPES = {
    UnitID.ROACH,
    UnitID.ROACHBURROWED,
    UnitID.RAVAGER,
    UnitID.ULTRALISK,
    UnitID.QUEEN,
    UnitID.QUEENBURROWED,
    UnitID.SWARMHOSTMP,
    UnitID.SWARMHOSTBURROWEDMP,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.MARAUDER,
    UnitID.SIEGETANK,
    UnitID.SIEGETANKSIEGED,
    UnitID.THOR,
    UnitID.THORAP,
    UnitID.CYCLONE,
    UnitID.HELLIONTANK,
    UnitID.STALKER,
    UnitID.IMMORTAL,
    UnitID.COLOSSUS,
    UnitID.DISRUPTOR,
    UnitID.ARCHON,
}
LIGHT_AIR_TYPES = {
    UnitID.MUTALISK,
    UnitID.PHOENIX,
    UnitID.ORACLE,
    UnitID.BANSHEE,
}
ARMORED_AIR_TYPES = {
    UnitID.VOIDRAY,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.BATTLECRUISER,
    UnitID.BROODLORD,
    UnitID.CORRUPTOR,
    UnitID.VIPER,
    UnitID.MOTHERSHIP,
}
LONG_RANGE_SIEGE_TYPES = {
    UnitID.TEMPEST,
    UnitID.BROODLORD,
    UnitID.SIEGETANKSIEGED,
    UnitID.LIBERATORAG,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.SWARMHOSTMP,
    UnitID.SWARMHOSTBURROWEDMP,
}

AIR_COMBAT_TYPES = {
    UnitID.VOIDRAY,
    UnitID.PHOENIX,
    UnitID.ORACLE,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.MUTALISK,
    UnitID.CORRUPTOR,
    UnitID.BROODLORD,
    UnitID.BANSHEE,
    UnitID.VIKINGFIGHTER,
    UnitID.LIBERATOR,
    UnitID.LIBERATORAG,
    UnitID.BATTLECRUISER,
}

AIR_TECH_STRUCTURES = {
    UnitID.STARGATE,
    UnitID.FLEETBEACON,
    UnitID.STARPORT,
    UnitID.SPIRE,
    UnitID.GREATERSPIRE,
}

CLOAK_ENABLERS = {
    UnitID.DARKSHRINE,
    UnitID.DARKTEMPLAR,
    UnitID.BANSHEE,
    UnitID.STARPORTTECHLAB,
    UnitID.GHOST,
    UnitID.GHOSTACADEMY,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.LURKERDENMP,
    UnitID.ROACHBURROWED,
    UnitID.MOTHERSHIP,
}

BIO_TYPES = {UnitID.MARINE, UnitID.MARAUDER, UnitID.MEDIVAC, UnitID.GHOST}
MECH_TYPES = {
    UnitID.SIEGETANK,
    UnitID.SIEGETANKSIEGED,
    UnitID.THOR,
    UnitID.THORAP,
    UnitID.HELLION,
    UnitID.HELLIONTANK,
    UnitID.CYCLONE,
    UnitID.BATTLECRUISER,
}
SPLASH_TYPES = {
    UnitID.COLOSSUS,
    UnitID.HIGHTEMPLAR,
    UnitID.DISRUPTOR,
    UnitID.SIEGETANK,
    UnitID.SIEGETANKSIEGED,
    UnitID.BANELING,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
}
TOWN_HALLS = {
    UnitID.NEXUS,
    UnitID.COMMANDCENTER,
    UnitID.ORBITALCOMMAND,
    UnitID.PLANETARYFORTRESS,
    UnitID.HATCHERY,
    UnitID.LAIR,
    UnitID.HIVE,
}
NON_COMBAT = {
    UnitID.PROBE,
    UnitID.SCV,
    UnitID.DRONE,
    UnitID.MULE,
    UnitID.OVERLORD,
    UnitID.OVERSEER,
    UnitID.OBSERVER,
    UnitID.LARVA,
    UnitID.EGG,
    UnitID.INTERCEPTOR,
}


def unit_value(bot, u: Unit) -> float:
    try:
        cost = bot.calculate_unit_value(u.type_id)
        return float(cost.minerals + cost.vespene)
    except Exception:
        return 100.0


def _accumulate_threat(bucket: dict[str, float], ut: UnitID, val: float) -> None:
    """Add a unit's resource value into the orthogonal ThreatProfile buckets."""
    if ut in LIGHT_GROUND_TYPES:
        bucket["light_ground"] += val
    elif ut in ARMORED_GROUND_TYPES:
        bucket["armored_ground"] += val
    if ut in LIGHT_AIR_TYPES:
        bucket["light_air"] += val
    elif ut in ARMORED_AIR_TYPES:
        bucket["armored_air"] += val
    if ut in LONG_RANGE_SIEGE_TYPES:
        bucket["long_range_siege"] += val


# Air units that threaten ground armies and warrant a dedicated Stargate/anti-air switch
# (explicitly excludes support/anti-colossus air like Medivac, Raven, Viking, WarpPrism).
MASS_AIR_THREAT_TYPES = {
    UnitID.VOIDRAY,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.MUTALISK,
    UnitID.BROODLORD,
    UnitID.BATTLECRUISER,
    UnitID.BANSHEE,
    UnitID.ORACLE,
    UnitID.PHOENIX,
}

LURKER_TYPES = {
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.LURKERDENMP,
}

ROACH_RAVAGER_TYPES = {
    UnitID.ROACH,
    UnitID.ROACHBURROWED,
    UnitID.RAVAGER,
}

LING_HYDRA_TYPES = {
    UnitID.ZERGLING,
    UnitID.ZERGLINGBURROWED,
    UnitID.HYDRALISK,
    UnitID.HYDRALISKBURROWED,
    UnitID.BANELING,
    UnitID.BANELINGBURROWED,
}


class IntelTracker:
    """Tracks persistent observations about the enemy without touching macro/combat."""

    def __init__(self) -> None:
        self._seen_base_positions: list[tuple[float, float]] = []
        self._seen_air_combat = False
        self._seen_mass_air = False
        self._seen_cloak_or_burrow = False
        self._seen_siege_tanks = False
        self._seen_bio = False
        self._seen_mech = False
        self._seen_splash = False
        self._seen_early_aggression = False
        self._seen_greater_spire_or_broodlord = False
        self._seen_lurker = False
        self._seen_roach_warren = False
        self._seen_mass_roach = False
        self._seen_one_base_allin = False
        self._seen_ling_flood = False
        self._seen_tempest = False
        self._seen_capital_air = False
        self._peak_air_units = 0
        self._seen_air_tech_count = 0
        self._peak_roach_ravager = 0
        self._peak_lings = 0
        self._threat_ema: dict[str, float] = {
            "light_ground": 0.0,
            "armored_ground": 0.0,
            "light_air": 0.0,
            "armored_air": 0.0,
            "long_range_siege": 0.0,
        }
        # Pillar 1 fog-of-war memory: tag -> (type_id, resource_value, last_seen_time)
        self._remembered_enemies: dict[int, tuple[UnitID, float, float]] = {}

    def _scan_structures(self, bot, enemy_structs) -> tuple[int, int, int, int, float]:
        """Scan enemy structures for bases, tech latches, production counts, and proxy threats."""
        enemy_gates = enemy_factories = enemy_starports = enemy_barracks = 0
        stargate_or_spire = 0
        proxy_threat = 0.0
        townhalls = bot.townhalls
        check_proxy = bot.time < 270.0 and bool(townhalls)
        proxy_types = {
            UnitID.PHOTONCANNON, UnitID.PYLON, UnitID.BUNKER,
            UnitID.SPINECRAWLER, UnitID.BARRACKS, UnitID.GATEWAY, UnitID.HATCHERY,
        }
        static_d_types = {UnitID.PHOTONCANNON, UnitID.BUNKER, UnitID.SPINECRAWLER}

        visible_th_positions: list[tuple[float, float]] = []
        for s in enemy_structs:
            ut = s.type_id
            if ut in TOWN_HALLS:
                pos = (round(s.position.x, 0), round(s.position.y, 0))
                visible_th_positions.append(pos)
                if all(abs(pos[0] - px) + abs(pos[1] - py) > 6 for px, py in self._seen_base_positions):
                    self._seen_base_positions.append(pos)
        # L053: Prune remembered enemy bases that are currently visible and empty (destroyed/lifted).
        is_visible_fn = getattr(bot, "is_visible", None)
        if callable(is_visible_fn) and bot.time >= 120.0 and len(self._seen_base_positions) > 1:
            from sc2.position import Point2
            kept: list[tuple[float, float]] = []
            for px, py in self._seen_base_positions:
                still_here = any(abs(vx - px) + abs(vy - py) <= 6 for vx, vy in visible_th_positions)
                if still_here or not is_visible_fn(Point2((px, py))):
                    kept.append((px, py))
            if kept:
                self._seen_base_positions = kept
        for s in enemy_structs:
            ut = s.type_id
            if ut in CLOAK_ENABLERS:
                self._seen_cloak_or_burrow = True
            if ut == UnitID.GREATERSPIRE:
                self._seen_greater_spire_or_broodlord = True
                self._seen_capital_air = True
            if ut == UnitID.FUSIONCORE:
                self._seen_capital_air = True
            if ut == UnitID.FLEETBEACON:
                self._seen_tempest = True
            if ut in LURKER_TYPES:
                self._seen_lurker = True
            if ut == UnitID.ROACHWARREN:
                self._seen_roach_warren = True

            if ut in {UnitID.GATEWAY, UnitID.WARPGATE}:
                enemy_gates += 1
            elif ut in {UnitID.FACTORY, UnitID.FACTORYFLYING}:
                enemy_factories += 1
            elif ut in {UnitID.STARPORT, UnitID.STARPORTFLYING}:
                enemy_starports += 1
            elif ut in {UnitID.BARRACKS, UnitID.BARRACKSFLYING}:
                enemy_barracks += 1

            if ut in {UnitID.STARGATE, UnitID.SPIRE, UnitID.GREATERSPIRE}:
                stargate_or_spire += 1
            if check_proxy and ut in proxy_types and townhalls.closest_distance_to(s) < 28.0:
                proxy_threat += 250.0 if ut in static_d_types else 150.0

        # L030: 2+ Starports always signals air-tech commitment (standard Bio uses 1 Starport).
        multi_starports = enemy_starports if enemy_starports >= 2 else 0
        self._seen_air_tech_count = max(self._seen_air_tech_count, stargate_or_spire, multi_starports)
        return enemy_gates, enemy_factories, enemy_starports, enemy_barracks, proxy_threat

    def _scan_units(
        self, bot, enemies, townhalls
    ) -> tuple[float, float, float, float, int, int, int, dict[str, float]]:
        """Scan visible enemy units for army values, home threat, and per-tick ThreatProfile buckets."""
        army_val = air_val = ground_val = home_threat = 0.0
        mass_air_now = roach_now = ling_now = 0
        tick_threat: dict[str, float] = {k: 0.0 for k in self._threat_ema}

        for e in enemies:
            ut = e.type_id
            if ut in CLOAK_ENABLERS or e.is_cloaked or e.is_burrowed:
                self._seen_cloak_or_burrow = True
            if ut == UnitID.BROODLORD:
                self._seen_greater_spire_or_broodlord = True
                self._seen_capital_air = True
            if ut in {UnitID.BATTLECRUISER, UnitID.CARRIER, UnitID.MOTHERSHIP}:
                self._seen_capital_air = True
            if ut == UnitID.TEMPEST:
                self._seen_tempest = True
            if ut in LURKER_TYPES:
                self._seen_lurker = True
            if ut in {UnitID.SIEGETANK, UnitID.SIEGETANKSIEGED}:
                self._seen_siege_tanks = True
            if ut in BIO_TYPES:
                self._seen_bio = True
            if ut in MECH_TYPES:
                self._seen_mech = True
            if ut in SPLASH_TYPES:
                self._seen_splash = True
            if ut in NON_COMBAT:
                continue

            if ut in ROACH_RAVAGER_TYPES:
                roach_now += 1
            elif ut in LING_HYDRA_TYPES:
                ling_now += 1

            val = unit_value(bot, e)
            army_val += val
            _accumulate_threat(tick_threat, ut, val)

            if ut in MASS_AIR_THREAT_TYPES:
                self._seen_air_combat = True
                air_val += val
                mass_air_now += 1
            elif ut in AIR_COMBAT_TYPES:
                self._seen_air_combat = True
            else:
                ground_val += val

            if townhalls and townhalls.closest_distance_to(e) < 28.0:
                home_threat += val

            tag = getattr(e, "tag", None)
            if tag is not None:
                self._remembered_enemies[tag] = (ut, val, bot.time)

        return army_val, air_val, ground_val, home_threat, mass_air_now, roach_now, ling_now, tick_threat

    def _update_fog_memory(self, bot, ttl_s: float = 90.0) -> tuple[float, float, dict[str, float]]:
        """Prune dead or stale (>ttl_s) enemy units from fog-of-war memory and return (army_val, air_val, fog_threat)."""
        dead_tags = getattr(getattr(bot, "state", None), "dead_units", ())
        for tag in dead_tags:
            self._remembered_enemies.pop(tag, None)
        cutoff = bot.time - ttl_s
        stale = [tag for tag, (_, _, seen_t) in self._remembered_enemies.items() if seen_t < cutoff]
        for tag in stale:
            del self._remembered_enemies[tag]
        remembered_army_val = 0.0
        remembered_air_val = 0.0
        fog_threat: dict[str, float] = {k: 0.0 for k in self._threat_ema}
        for ut, val, _ in self._remembered_enemies.values():
            remembered_army_val += val
            if ut in MASS_AIR_THREAT_TYPES:
                remembered_air_val += val
            _accumulate_threat(fog_threat, ut, val)
        return remembered_army_val, remembered_air_val, fog_threat

    def _update_threat_ema(self, tick_threat: dict[str, float]) -> ThreatProfile:
        """Update rolling EMA threat profile whenever combat units are observed."""
        if sum(tick_threat.values()) > 0.0:
            alpha = 0.20 if sum(self._threat_ema.values()) > 0.0 else 1.0
            for k, v in tick_threat.items():
                self._threat_ema[k] = (1.0 - alpha) * self._threat_ema[k] + alpha * v
        ema_total = sum(self._threat_ema.values())
        if ema_total <= 0.0:
            return ThreatProfile()
        return ThreatProfile(
            light_ground=self._threat_ema["light_ground"] / ema_total,
            armored_ground=self._threat_ema["armored_ground"] / ema_total,
            light_air=self._threat_ema["light_air"] / ema_total,
            armored_air=self._threat_ema["armored_air"] / ema_total,
            long_range_siege=self._threat_ema["long_range_siege"] / ema_total,
        )

    def _update_latches(
        self,
        bot,
        enemy_structs,
        *,
        seen_bases: int,
        enemy_gates: int,
        enemy_factories: int,
        enemy_starports: int,
        enemy_barracks: int,
        enemy_army_val: float,
        enemy_air_val: float,
        enemy_ground_val: float,
        home_threat_val: float,
        mass_air_now: int,
        roach_now: int,
        ling_now: int,
    ) -> bool:
        """Update persistent strategic latches (mass_air, mass_roach, ling_flood, one_base_allin) and return lethal."""
        self._peak_air_units = max(self._peak_air_units, mass_air_now)
        if (
            self._peak_air_units >= 4
            or self._seen_air_tech_count >= 2
            or (enemy_air_val >= 800 and enemy_air_val > enemy_ground_val * 0.8)
        ):
            self._seen_mass_air = True

        # L007 / L021: Mass Roach latch with Ling/Hydra pivot unlatch
        self._peak_roach_ravager = max(self._peak_roach_ravager, roach_now)
        if roach_now > 0 and ling_now <= roach_now * 1.5 and (roach_now >= 5 or (self._seen_roach_warren and roach_now >= 3)):
            self._seen_mass_roach = True
        elif ling_now >= 12 and ling_now > roach_now * 2.0:
            self._seen_mass_roach = False

        # L009 / L016 / L028: Early Spawning Pool & ling flood detection with 03:15 false-positive unlatch
        self._peak_lings = max(self._peak_lings, ling_now)
        early_pool = any(
            s.type_id == UnitID.SPAWNINGPOOL
            and (
                (seen_bases <= 1 and getattr(s, "build_progress", 1.0) >= 0.90 and bot.time < 90.0)
                or (seen_bases >= 3 and getattr(s, "build_progress", 1.0) >= 0.85 and bot.time < 115.0)
            )
            for s in enemy_structs
        )
        early_ling_wave = (bot.time < 180.0 and home_threat_val >= 150.0 and ling_now >= 4) or (
            bot.time < 330.0 and home_threat_val >= 200.0 and ling_now >= 8
        )
        if (
            early_pool
            or (ling_now >= 10 and (bot.time < 210.0 or (bot.time < 300.0 and seen_bases <= 1)))
            or early_ling_wave
        ):
            self._seen_ling_flood = True
        elif (
            self._seen_ling_flood
            and (bot.time >= 195.0 or seen_bases >= 2)
            and self._peak_lings < 6
            and home_threat_val <= 0.0
        ):
            self._seen_ling_flood = False
            self._seen_one_base_allin = False

        if (bot.time < 270.0 and home_threat_val >= 350.0) or early_ling_wave or early_pool:
            self._seen_early_aggression = True

        # L008 / L009: Proactive 1-base all-in detection
        if bot.time < 330.0 and seen_bases <= 1 and (
            self._seen_early_aggression
            or early_pool
            or enemy_gates >= 3
            or (enemy_factories >= 1 and enemy_starports >= 1)
            or enemy_barracks >= 3
            or (bot.time < 210.0 and enemy_army_val >= 450.0)
        ):
            self._seen_one_base_allin = True

        return home_threat_val >= 450.0 or (bot.time < 300.0 and home_threat_val >= 250.0) or early_ling_wave

    def update(self, bot) -> EnemyRead:
        enemy_structs = bot.enemy_structures
        gates, factories, starports, barracks, proxy_threat = self._scan_structures(bot, enemy_structs)
        army_val, air_val, ground_val, unit_home_threat, mass_air_now, roach_now, ling_now, tick_threat = (
            self._scan_units(bot, bot.enemy_units, bot.townhalls)
        )
        remembered_army_val, remembered_air_val, fog_threat = self._update_fog_memory(bot)
        home_threat_val = proxy_threat + unit_home_threat
        ema_input = fog_threat if (sum(tick_threat.values()) > 0.0 and sum(fog_threat.values()) > 0.0) else tick_threat
        threat_profile = self._update_threat_ema(ema_input)
        seen_bases = max(1, len(self._seen_base_positions))
        lethal = self._update_latches(
            bot,
            enemy_structs,
            seen_bases=seen_bases,
            enemy_gates=gates,
            enemy_factories=factories,
            enemy_starports=starports,
            enemy_barracks=barracks,
            enemy_army_val=army_val,
            enemy_air_val=air_val,
            enemy_ground_val=ground_val,
            home_threat_val=home_threat_val,
            mass_air_now=mass_air_now,
            roach_now=roach_now,
            ling_now=ling_now,
        )

        return EnemyRead(
            race=bot.enemy_race.name,
            seen_bases=seen_bases,
            seen_early_aggression=self._seen_early_aggression,
            seen_air_combat=self._seen_air_combat,
            seen_mass_air=self._seen_mass_air,
            seen_cloak_or_burrow=self._seen_cloak_or_burrow,
            seen_siege_tanks=self._seen_siege_tanks,
            seen_bio=self._seen_bio,
            seen_mech=self._seen_mech,
            seen_splash=self._seen_splash,
            enemy_army_value=army_val,
            enemy_air_value=air_val,
            enemy_ground_value=ground_val,
            home_threat_value=home_threat_val,
            lethal_home_threat=lethal,
            seen_greater_spire_or_broodlord=self._seen_greater_spire_or_broodlord,
            seen_lurker=self._seen_lurker,
            seen_mass_roach=self._seen_mass_roach,
            seen_one_base_allin=self._seen_one_base_allin and seen_bases <= 1,
            seen_ling_flood=self._seen_ling_flood,
            seen_tempest=self._seen_tempest,
            seen_capital_air=self._seen_capital_air,
            threat=threat_profile,
            remembered_army_value=remembered_army_val,
            remembered_air_value=remembered_air_val,
        )
