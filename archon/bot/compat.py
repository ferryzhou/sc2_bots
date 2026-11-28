"""Compatibility patches for running under the 4.10 headless Linux client."""

from sc2.constants import CREATION_ABILITY_FIX
from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId

CREATION_ABILITY_FIX.setdefault(
    UnitTypeId.TROOPERMENGSKACGLUESCREENDUMMY, AbilityId.PROTOSSBUILD_ASSIMILATOR
)
