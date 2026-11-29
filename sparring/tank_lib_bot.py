"""TankLibBot: a scripted 1-base Terran Siege Tank + Liberator + Marine push bot.

Reproduces the 1-base Siege Tank + Liberator + Marine containment/push losses
recorded in archon/LESSONS.yml (L005 / L008: zig-spudde, Molly):
  - 1-base 1-1-1 economy (~22 SCVs, 2 Refineries, Orbital Command + MULEs),
  - Reactor Barracks (Marine screen), TechLab Factory (Siege Tanks),
    Starport (Liberators),
  - Stages defensively at the main ramp until reaching a critical Tank + Lib
    + Marine core (~4:30-4:45), then pushes and sieges in front of Protoss's
    natural/army, forcing proper siege-zone discipline and army grouping.
"""

from sc2.bot_ai import BotAI
from sc2.data import Result
from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as U


class TankLibBot(BotAI):
    TARGET_SCVS = 22
    PUSH_TANKS = 2
    PUSH_LIBS = 1
    PUSH_MARINES = 6
    PUSH_DEADLINE_S = 285.0

    async def on_start(self):
        self.pushing = False

    async def on_step(self, it):
        if not self.townhalls:
            for u in self.units.of_type(
                {U.MARINE, U.SIEGETANK, U.LIBERATOR}
            ):
                u.attack(self.enemy_start_locations[0])
            return

        await self.distribute_workers()
        cc = self.townhalls.first
        await self.depots(cc)
        await self.gas(cc)
        await self.orbital_and_mule()
        await self.production(cc)
        await self.addons()
        await self.scvs()
        await self.train()
        await self.micro()

    async def depots(self, cc):
        if (
            self.supply_left < 5
            and self.supply_cap < 200
            and self.already_pending(U.SUPPLYDEPOT) < 2
            and self.can_afford(U.SUPPLYDEPOT)
        ):
            await self.build(
                U.SUPPLYDEPOT,
                near=cc.position.towards(self.game_info.map_center, 6),
            )

    async def gas(self, cc):
        if self.time < 20:
            return
        want = 1 if not self.structures(U.BARRACKS) and self.already_pending(U.BARRACKS) == 0 else 2
        if self.gas_buildings.amount + self.already_pending(U.REFINERY) >= want:
            return
        if not self.can_afford(U.REFINERY):
            return
        for g in self.vespene_geyser.closer_than(10, cc):
            if not self.gas_buildings.closer_than(1, g):
                w = self.select_build_worker(g.position)
                if w:
                    w.build_gas(g)
                    return

    async def orbital_and_mule(self):
        for cc in self.townhalls.idle:
            if (
                cc.type_id == U.COMMANDCENTER
                and self.structures(U.BARRACKS).ready
                and self.can_afford(U.ORBITALCOMMAND)
            ):
                cc(AbilityId.UPGRADETOORBITAL_ORBITALCOMMAND)
        for oc in self.townhalls:
            if oc.type_id == U.ORBITALCOMMAND and oc.energy >= 50:
                mfs = self.mineral_field.closer_than(10, oc)
                if mfs:
                    oc(AbilityId.CALLDOWNMULE_CALLDOWNMULE, mfs.closest_to(oc))

    async def production(self, cc):
        if not self.structures(U.SUPPLYDEPOT).ready:
            return
        pos = cc.position.towards(self.game_info.map_center, 5)

        rax_total = self.structures(U.BARRACKS).amount + self.already_pending(U.BARRACKS)
        if rax_total < 1 and self.can_afford(U.BARRACKS):
            await self.build(U.BARRACKS, near=pos)
            return

        fac_total = self.structures(U.FACTORY).amount + self.already_pending(U.FACTORY)
        if self.structures(U.BARRACKS).ready and fac_total < 1 and self.can_afford(U.FACTORY):
            await self.build(U.FACTORY, near=pos)
            return

        sp_total = self.structures(U.STARPORT).amount + self.already_pending(U.STARPORT)
        if self.structures(U.FACTORY).ready and sp_total < 1 and self.can_afford(U.STARPORT):
            await self.build(U.STARPORT, near=cc.position.towards(self.game_info.map_center, 3))
            return

        # Add a second Barracks once Starport is underway and minerals allow
        if sp_total >= 1 and rax_total < 2 and self.minerals >= 300 and self.can_afford(U.BARRACKS):
            await self.build(U.BARRACKS, near=pos)

    async def addons(self):
        for fac in self.structures(U.FACTORY).ready.idle:
            if fac.add_on_tag == 0 and self.can_afford(U.FACTORYTECHLAB):
                fac.build(U.FACTORYTECHLAB)

        for rax in self.structures(U.BARRACKS).ready.idle:
            if rax.add_on_tag == 0 and self.structures(U.FACTORY).amount > 0 and self.can_afford(U.BARRACKSREACTOR):
                rax.build(U.BARRACKSREACTOR)

    async def scvs(self):
        if self.supply_workers >= self.TARGET_SCVS or self.supply_left <= 0:
            return
        for cc in self.townhalls.ready.idle:
            if self.can_afford(U.SCV):
                cc.train(U.SCV)

    async def train(self):
        if self.supply_left <= 0:
            return
        # Prioritize Siege Tanks from TechLab Factory
        for fac in self.structures(U.FACTORY).ready.idle:
            if fac.has_techlab and self.supply_left >= 3 and self.can_afford(U.SIEGETANK):
                fac.train(U.SIEGETANK)

        # Continuous Liberators from Starport
        for sp in self.structures(U.STARPORT).ready.idle:
            if self.supply_left >= 3 and self.can_afford(U.LIBERATOR):
                sp.train(U.LIBERATOR)

        # Marines from Barracks (Reactor allows up to 2 queued)
        for rax in self.structures(U.BARRACKS).ready:
            cap = 2 if rax.has_reactor else 1
            if len(rax.orders) < cap and self.supply_left >= 1 and self.can_afford(U.MARINE):
                rax.train(U.MARINE)

    async def micro(self):
        tanks_unsieged = self.units(U.SIEGETANK)
        tanks_sieged = self.units(U.SIEGETANKSIEGED)
        all_tanks = tanks_unsieged | tanks_sieged
        libs_aa = self.units(U.LIBERATOR)
        libs_ag = self.units(U.LIBERATORAG)
        all_libs = libs_aa | libs_ag
        marines = self.units(U.MARINE)

        if not self.pushing:
            if (
                all_tanks.amount >= self.PUSH_TANKS
                and all_libs.amount >= self.PUSH_LIBS
                and marines.amount >= self.PUSH_MARINES
            ) or self.time >= self.PUSH_DEADLINE_S:
                self.pushing = True

        home_rally = self.main_base_ramp.top_center.towards(self.start_location, 3)
        enemy_ground = self.enemy_units.not_flying
        enemy_structures = self.enemy_structures
        enemy_ground_all = enemy_ground | enemy_structures

        if not self.pushing:
            # Defend home / stage at ramp
            near_home = self.enemy_units.closer_than(22, self.start_location)
            for tank in tanks_unsieged:
                if near_home.not_flying and tank.distance_to(near_home.not_flying.closest_to(tank)) <= 12.5:
                    tank(AbilityId.SIEGEMODE_SIEGEMODE)
                elif tank.distance_to(home_rally) > 4:
                    tank.attack(home_rally)
            for tank in tanks_sieged:
                if not near_home.not_flying:
                    tank(AbilityId.UNSIEGE_UNSIEGE)
            for lib in libs_aa:
                if near_home.not_flying and lib.distance_to(near_home.not_flying.closest_to(lib)) <= 9.5:
                    lib(AbilityId.MORPH_LIBERATORAGMODE, near_home.not_flying.closest_to(lib).position)
                elif lib.distance_to(home_rally) > 5:
                    lib.move(home_rally)
            for lib in libs_ag:
                if not near_home.not_flying:
                    lib(AbilityId.MORPH_LIBERATORAAMODE)
            for m in marines:
                if near_home:
                    m.attack(near_home.closest_to(m))
                elif m.distance_to(home_rally) > 4:
                    m.attack(home_rally)
            return

        # Pushing across the map
        army_center = (
            all_tanks.center
            if all_tanks
            else (marines.center if marines else self.start_location)
        )
        if enemy_structures:
            target = enemy_structures.closest_to(army_center).position
        else:
            target = self.enemy_start_locations[0]

        # Siege Tank leapfrog micro
        for tank in tanks_unsieged:
            threats = enemy_ground_all.closer_than(12.0, tank)
            if threats:
                tank(AbilityId.SIEGEMODE_SIEGEMODE)
            else:
                tank.attack(target)

        for tank in tanks_sieged:
            threats = enemy_ground_all.closer_than(14.5, tank)
            if not threats:
                tank(AbilityId.UNSIEGE_UNSIEGE)

        # Liberator zone-control micro
        for lib in libs_aa:
            ground_near = enemy_ground.closer_than(10.0, lib)
            if ground_near:
                zone_center = ground_near.closest_to(lib).position
                lib(AbilityId.MORPH_LIBERATORAGMODE, zone_center)
            elif enemy_structures.closer_than(9.0, lib):
                zone_center = enemy_structures.closer_than(9.0, lib).closest_to(lib).position
                lib(AbilityId.MORPH_LIBERATORAGMODE, zone_center)
            else:
                anchor = all_tanks.closest_to(target).position if all_tanks else target
                lib.move(anchor.towards(target, 3))

        for lib in libs_ag:
            if not enemy_ground_all.closer_than(11.5, lib):
                lib(AbilityId.MORPH_LIBERATORAAMODE)

        # Marine screen micro: protect tanks first, otherwise advance with siege core
        for m in marines:
            close_enemies = self.enemy_units.closer_than(11.0, army_center)
            if close_enemies:
                m.attack(close_enemies.closest_to(m))
            elif all_tanks and m.distance_to(army_center) > 6.5:
                m.attack(army_center.towards(target, 3))
            else:
                m.attack(target)

    async def on_end(self, result: Result):
        tanks = self.units.of_type({U.SIEGETANK, U.SIEGETANKSIEGED}).amount
        libs = self.units.of_type({U.LIBERATOR, U.LIBERATORAG}).amount
        print(
            f"TankLibBot game ended: {result} "
            f"(alive: {tanks} tanks, {libs} libs, {self.units(U.MARINE).amount} marines)"
        )
