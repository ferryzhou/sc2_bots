"""Unit tests for the sparring engine schema, YAML/JSON loader, presets, and overrides."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sparring.engine import (
    SparringRace,
    StrategyArchetype,
    StrategyConfig,
    apply_overrides,
    list_presets,
    load_preset_summaries,
    load_strategy,
    parse_env_overrides,
    parse_simple_yaml,
    parse_time_seconds,
)


class TestSchemaAndLoader(unittest.TestCase):
    def test_all_builtin_presets_load_and_validate(self) -> None:
        presets = list_presets()
        self.assertGreaterEqual(len(presets), 12)
        races_seen: set[SparringRace] = set()
        archetypes_seen: set[StrategyArchetype] = set()
        for key, path in presets.items():
            cfg = load_strategy(path)
            self.assertEqual(cfg.name, key)
            races_seen.add(cfg.race)
            archetypes_seen.add(cfg.archetype)
            # Validate every phase resolves cleanly
            for idx in range(len(cfg.phases)):
                resolved = cfg.resolve_phase(idx)
                self.assertEqual(resolved.phase_name, cfg.phases[idx].name)
        self.assertEqual(
            races_seen,
            {SparringRace.PROTOSS, SparringRace.TERRAN, SparringRace.ZERG},
        )
        self.assertGreaterEqual(len(archetypes_seen), 5)

    def test_load_preset_summaries(self) -> None:
        rows = load_preset_summaries()
        self.assertGreaterEqual(len(rows), 12)
        keys = {r["key"] for r in rows}
        self.assertIn("protoss_proxy_4gate", keys)
        self.assertIn("terran_tank_lib_push", keys)
        self.assertIn("zerg_macro_roach_hydra", keys)

    def test_legacy_bot_aliases_resolve(self) -> None:
        from sparring.engine import LEGACY_BOT_PRESETS

        self.assertEqual(len(LEGACY_BOT_PRESETS), 10)
        for alias, target in LEGACY_BOT_PRESETS.items():
            cfg = load_strategy(alias)
            self.assertEqual(cfg.name, target)
            cfg_upper = load_strategy(alias.upper())
            self.assertEqual(cfg_upper.name, target)

    def test_parse_time_seconds(self) -> None:
        self.assertEqual(parse_time_seconds(0), 0.0)
        self.assertEqual(parse_time_seconds(12.5), 12.5)
        self.assertEqual(parse_time_seconds("4:45"), 285.0)
        self.assertEqual(parse_time_seconds("0:20"), 20.0)
        self.assertEqual(parse_time_seconds("10:05.5"), 605.5)
        self.assertIsNone(parse_time_seconds(None))
        with self.assertRaises(ValueError):
            parse_time_seconds(-5)
        with self.assertRaises(ValueError):
            parse_time_seconds("bad_time")
        with self.assertRaises(ValueError):
            parse_time_seconds(True)

    def test_simple_yaml_parser_constructs(self) -> None:
        sample = """
        # leading comment
        name: demo_yaml
        enabled: true # trailing comment
        disabled: false
        empty: null
        count: 42
        ratio: 0.72
        timing: "4:45"
        quoted: 'hello ''world'''
        tags: [rush, "proxy", 3]
        inline_map: {a: 1, b: "two"}
        items:
          - action: build
            target: PYLON
            nested:
              flag: true
          - action: train
            target: ZEALOT
        empty_list: []
        empty_map: {}
        """
        parsed = parse_simple_yaml(sample)
        self.assertEqual(parsed["name"], "demo_yaml")
        self.assertIs(parsed["enabled"], True)
        self.assertIs(parsed["disabled"], False)
        self.assertIsNone(parsed["empty"])
        self.assertEqual(parsed["count"], 42)
        self.assertAlmostEqual(parsed["ratio"], 0.72)
        self.assertEqual(parsed["timing"], "4:45")
        self.assertEqual(parsed["quoted"], "hello 'world'")
        self.assertEqual(parsed["tags"], ["rush", "proxy", 3])
        self.assertEqual(parsed["inline_map"], {"a": 1, "b": "two"})
        self.assertEqual(len(parsed["items"]), 2)
        self.assertEqual(parsed["items"][0]["nested"]["flag"], True)
        self.assertEqual(parsed["empty_list"], [])
        self.assertEqual(parsed["empty_map"], {})

    def test_json_roundtrip_and_file_loading(self) -> None:
        original = load_strategy("terran_tank_lib_push")
        payload = original.model_dump(mode="json")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "custom_tank.json"
            p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            reloaded = load_strategy(p)
        self.assertEqual(reloaded.model_dump(mode="json"), payload)

    def test_toml_file_loading(self) -> None:
        toml_text = """
        name = "toml_demo"
        race = "z"
        archetype = "rush"
        [economy]
        target_workers = 14
        [tactics]
        attack_policy = "continuous_flood"
        """
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "demo.toml"
            p.write_text(toml_text, encoding="utf-8")
            cfg = load_strategy(p)
        self.assertEqual(cfg.race, SparringRace.ZERG)
        self.assertEqual(cfg.economy.target_workers, 14)

    def test_cli_overrides_nested_and_indexed(self) -> None:
        cfg = load_strategy(
            "zerg_macro_roach_hydra",
            overrides=[
                "economy.target_workers=55",
                "tactics.micro_style=kite",
                "phases[0].economy.target_workers=65",
            ],
        )
        self.assertEqual(cfg.economy.target_workers, 55)
        self.assertEqual(cfg.tactics.micro_style.value, "kite")
        self.assertEqual(cfg.resolve_phase(0).economy.target_workers, 65)

        self.assertEqual(
            parse_env_overrides("economy.target_workers=30; tactics.attack_policy=never;"),
            ["economy.target_workers=30", "tactics.attack_policy=never"],
        )

    def test_invalid_overrides_rejected(self) -> None:
        raw = {"name": "x", "race": "protoss", "phases": [{"name": "p0", "enter_when": {}}]}
        with self.assertRaises(ValueError):
            apply_overrides(raw, ["missing_equals_sign"])
        with self.assertRaises(ValueError):
            apply_overrides(raw, ["=123"])
        with self.assertRaises(IndexError):
            apply_overrides(raw, ["phases[3].name=bad"])
        with self.assertRaises(ValidationError):
            load_strategy("protoss_proxy_4gate", overrides=["economy.nonexistent_field=1"])

    def test_strict_validation_errors(self) -> None:
        # Unknown extra key
        with self.assertRaises(ValidationError):
            StrategyConfig.model_validate(
                {"name": "bad", "race": "protoss", "typo_key": 123}
            )
        # Cross-race unit
        with self.assertRaises(ValidationError):
            StrategyConfig.model_validate(
                {
                    "name": "bad_unit",
                    "race": "terran",
                    "production": {"unit_mix": [{"unit": "STALKER", "weight": 1.0}]},
                }
            )
        # Cross-race upgrade
        with self.assertRaises(ValidationError):
            StrategyConfig.model_validate(
                {
                    "name": "bad_upg",
                    "race": "terran",
                    "production": {"upgrades": [{"upgrade": "BLINKTECH"}]},
                }
            )
        # Cross-race structure in condition
        with self.assertRaises(ValidationError):
            StrategyConfig.model_validate(
                {
                    "name": "bad_cond",
                    "race": "zerg",
                    "tactics": {"attack_trigger": {"has_structures": ["BARRACKS"]}},
                }
            )
        # Invalid proxy_fraction
        with self.assertRaises(ValidationError):
            StrategyConfig.model_validate(
                {
                    "name": "bad_proxy",
                    "race": "protoss",
                    "economy": {"proxy_fraction": 1.0},
                }
            )
        # siege_release_radius < siege_engage_radius
        with self.assertRaises(ValidationError):
            StrategyConfig.model_validate(
                {
                    "name": "bad_radii",
                    "race": "terran",
                    "tactics": {"siege_engage_radius": 13.0, "siege_release_radius": 11.0},
                }
            )
        # Bad phase override key
        with self.assertRaises(ValidationError):
            StrategyConfig.model_validate(
                {
                    "name": "bad_phase",
                    "race": "protoss",
                    "phases": [
                        {
                            "name": "p1",
                            "enter_when": {"min_time_s": "1:00"},
                            "economy": {"unknown_knob": 99},
                        }
                    ],
                }
            )

    def test_alias_normalization(self) -> None:
        cfg = StrategyConfig.model_validate(
            {
                "name": "alias_test",
                "race": "t",
                "opening_build": [
                    {"action": "build", "target": "rax", "count": 1},
                    {"action": "upgrade", "target": "stim"},
                ],
                "production": {
                    "unit_mix": [{"unit": "tank", "weight": 1.0}],
                    "upgrades": [{"upgrade": "combatshield"}],
                },
            }
        )
        self.assertEqual(cfg.opening_build[0].target, "BARRACKS")
        self.assertEqual(cfg.opening_build[1].target, "STIMPACK")
        self.assertEqual(cfg.production.unit_mix[0].unit, "SIEGETANK")
        self.assertEqual(cfg.production.upgrades[0].upgrade, "SHIELDWALL")

    def test_real_sc2_ids_and_preset_instantiation(self) -> None:
        try:
            from sc2.bot_ai import BotAI
            from sc2.data import Race
            from sc2.ids.ability_id import AbilityId
            from sc2.ids.buff_id import BuffId
            from sc2.ids.unit_typeid import UnitTypeId
            from sc2.ids.upgrade_id import UpgradeId
        except ImportError:
            self.skipTest("python-sc2 not installed")

        import re
        from sparring.engine import (
            EQUIVALENT_STRUCTURES,
            EQUIVALENT_UNITS,
            STRUCTURES,
            UNITS,
            UPGRADES,
            ConfigDrivenSparringBot,
            create_sparring_bot,
        )

        for name in UNITS:
            self.assertTrue(hasattr(UnitTypeId, name), f"Missing UnitTypeId.{name}")
        for name in STRUCTURES:
            self.assertTrue(hasattr(UnitTypeId, name), f"Missing UnitTypeId.{name}")
        for key, fam in EQUIVALENT_UNITS.items():
            self.assertTrue(hasattr(UnitTypeId, key), f"Missing UnitTypeId.{key}")
            for member in fam:
                self.assertTrue(hasattr(UnitTypeId, member), f"Missing UnitTypeId.{member}")
        for key, fam in EQUIVALENT_STRUCTURES.items():
            self.assertTrue(hasattr(UnitTypeId, key), f"Missing UnitTypeId.{key}")
            for member in fam:
                self.assertTrue(hasattr(UnitTypeId, member), f"Missing UnitTypeId.{member}")
        for name in UPGRADES:
            self.assertTrue(hasattr(UpgradeId, name), f"Missing UpgradeId.{name}")

        eng_dir = REPO_ROOT / "sparring" / "engine"
        ability_refs: set[str] = set()
        buff_refs: set[str] = set()
        for spec in list(UNITS.values()) + list(STRUCTURES.values()):
            for attr in ("morph_ability", "warpgate_ability"):
                val = getattr(spec, attr, None)
                if val:
                    ability_refs.add(val)
        for fname in ("executor.py", "micro.py"):
            text = (eng_dir / fname).read_text(encoding="utf-8")
            ability_refs.update(re.findall(r'\.ability\("([A-Z0-9_]+)"\)', text))
            buff_refs.update(re.findall(r'\.buff\("([A-Z0-9_]+)"\)', text))
            ability_refs.update(
                re.findall(r'_morph_structure\([^)]*,\s*"([A-Z0-9_]+)"\s*\)', text)
            )
        for ab in ability_refs:
            self.assertTrue(hasattr(AbilityId, ab), f"Missing AbilityId.{ab}")
        for bf in buff_refs:
            self.assertTrue(hasattr(BuffId, bf), f"Missing BuffId.{bf}")

        for key in sorted(list_presets()):
            bot, race = create_sparring_bot(key)
            self.assertIsInstance(bot, ConfigDrivenSparringBot)
            self.assertIsInstance(bot, BotAI)
            self.assertIsInstance(race, Race)


if __name__ == "__main__":
    unittest.main()
