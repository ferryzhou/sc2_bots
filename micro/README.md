# micro: standalone, zero-`ares` race-agnostic SC2 contact micro library

Standalone Python library consolidating proven contact-micro infrastructure from [`archon/bot/skills/`](../archon/bot/skills/) (`base.py`, `StalkerSkill`, `ZealotSkill`) with net-new `MarineSkill` and `ZerglingSkill`, paired with the generalized multi-race [`micro_arena/`](../micro_arena/) harness and opt-in `sparring/` integration (`tactics.use_unit_skills: false` by default).

Designed to have **zero `ares-sc2` dependency** and **zero top-level `sc2` imports** so it can be reused by any `python-sc2` bot, unit-tested in bare Python, and benchmarked/tuned independently.

---

## Layout

- [`__init__.py`](__init__.py) — Public exports (`UnitSkill`, `MicroController`, `MicroConfig`, `Posture`, `SkillContext`, `ALL_SKILL_CLASSES`, `build_skill_registry`, `build_sc2_skill_registry`).
- [`types.py`](types.py) — Pure-Python data contracts (`Posture`, frozen `SkillContext`, `MicroConfig`, `Vec2`) and lazy SC2/name-lookup helpers (`make_point`, `type_name`, `has_buff_name`, `has_upgrade_name`, `resolve_ability`, `resolve_upgrade`).
- [`base.py`](base.py) — Shared `UnitSkill` base class, `DamageTracker`, `VelocityTracker`, P/T/Z fallback weapon damage, anti-overkill tick ledger (`bot._micro_tick_damage`), and structure-deprioritizing target selection.
- [`skills/`](skills) — Isolated per-unit micro modules:
  - [`skills/stalker.py`](skills/stalker.py) — Blink-back, range kiting, and threat/anti-overkill target selection (extracted from `archon/bot/skills/stalker.py`).
  - [`skills/zealot.py`](skills/zealot.py) — Charge commitment, non-cancel melee attacks, and surround/target selection (extracted from `archon/bot/skills/zealot.py`).
  - [`skills/marine.py`](skills/marine.py) — Smart Stim, AoE dodge, windup-safe stutter-step, close-melee threat priority, Baneling spread, and wounded pullback.
  - [`skills/zergling.py`](skills/zergling.py) — Tight surround scoring, melee wounded pullback, and fleeing-ranged flanking (`move()` past retreating ranged targets without cancelling stationary melee attacks).
- [`registry.py`](registry.py) — `ALL_SKILL_CLASSES`, `build_skill_registry()` (zero `sc2` imports), and `build_sc2_skill_registry()`.
- [`controller.py`](controller.py) — Single-writer `MicroController` dispatching supported units to registered `UnitSkill` instances, honoring `excluded_tags`, and returning unhandled units for clean legacy fallback.
- [`benchmark.py`](benchmark.py) — Multi-race benchmark & comparator CLI (`--list`, `--compare` in bare Python; lazy `sc2` imports for headless runs).
- [`scenarios/`](scenarios) — Multi-race combat scenarios (`marine.yml`, `stalker.yml`, `zealot.yml`, `zergling.yml`).
- [`tests/test_micro.py`](tests/test_micro.py) — 10 pure-Python unit tests (zero SC2 dependency).

---

## Usage

### Standalone `MicroController`

```python
from micro import MicroConfig, MicroController, Posture

class MyBot(BotAI):
    def __init__(self):
        super().__init__()
        self.micro = MicroController(MicroConfig())

    async def on_start(self):
        self.micro.reset()

    async def on_step(self, iteration: int):
        unhandled = self.micro.step(
            self,
            units=self.units.of_type({UnitTypeId.MARINE, UnitTypeId.STALKER}),
            enemies=self.enemy_units,
            target=self.enemy_start_locations[0],
            retreat_point=self.start_location,
            allies=self.units,
            posture=Posture.ATTACK,
            excluded_tags=None,
        )
        # Fall back to legacy micro for any units not handled by a registered skill.
```

### Opt-in `sparring/` Integration

`TacticsConfig.use_unit_skills` defaults to `False` so existing mimic calibrations remain unchanged. Opt in with `--set`:

```bash
SC2PATH="$HOME/StarCraftII" "$HOME/venv/bin/python" sparring/vs_archon.py \
  --config milestones/procedures/zerg_12pool_speedling_opt.yml \
  --set tactics.use_unit_skills=true \
  --map PylonAIE_v4 --games 1
```

---

## CLI Commands

```bash
# Pure-Python (no SC2 required)
python3 -m unittest discover -s micro/tests -v
"$HOME/venv/bin/python" -m pytest micro/tests -v
python3 -m micro.benchmark --list
python3 -m micro.benchmark --compare /tmp/micro_bench/a_move_s4.json /tmp/micro_bench/micro_v2_s4.json

# Headless SC2 multi-race benchmark (PylonAIE_v4, game_step=4 matching sparring/)
SC2PATH="$HOME/StarCraftII" "$HOME/venv/bin/python" -m micro.benchmark \
  --all --engine a_move --game-step 4 --rounds 3 \
  --json-out /tmp/micro_bench/a_move_s4.json

SC2PATH="$HOME/StarCraftII" "$HOME/venv/bin/python" -m micro.benchmark \
  --all --engine micro --game-step 4 --rounds 3 \
  --json-out /tmp/micro_bench/micro_v2_s4.json
```

---

## Empirical Results (`PylonAIE_v4`)

### Stage 1: Multi-Race Arena (`--game-step 4`, 3 rounds/scenario)

Comparing `a_move` baseline vs `micro` (`micro_v2_s4.json`):

| Skill / Scenario | Score (`b -> a`) | `Δ Score` | Win (`b -> a`) | Trade (`b -> a`) | `Δ DPS` |
|---|---:|---:|---:|---:|---:|
| **`[marine]` COMPOSITE** | `15.8 -> 65.8` | **`+50.04`** | — | — | — |
| `stim_marines_vs_kiting_stalkers` | `35.4 -> 59.4` | `+23.95` | `33% -> 67%` | `1.32 -> 2.13` | `-0.5` |
| `stim_marines_vs_speedlings` | `11.8 -> 86.1` | `+74.30` | `0% -> 100%` | `0.47 -> 1.87` | `+0.4` |
| `stim_marines_vs_zealot_stalker` | `9.0 -> 36.6` | `+27.61` | `0% -> 33%` | `0.58 -> 1.30` | `+0.3` |
| `stim_marines_vs_zealots` | `6.9 -> 81.2` | `+74.31` | `0% -> 100%` | `0.28 -> 1.33` | `+0.3` |
| **`[stalker]` COMPOSITE** | `6.2 -> 66.5` | **`+60.29`** | — | — | — |
| `blink_stalkers_vs_marines_medivac` | `4.9 -> 41.9` | `+36.94` | `0% -> 33%` | `0.15 -> 0.81` | `-7.3` |
| `blink_stalkers_vs_stim_bio_parity` | `6.4 -> 61.7` | `+55.38` | `0% -> 67%` | `0.20 -> 0.94` | `-6.2` |
| `stalkers_vs_zealots` | `7.3 -> 95.8` | `+88.54` | `0% -> 100%` | `0.22 -> 4.57` | `-4.2` |
| **`[zealot]` COMPOSITE** | `89.5 -> 89.5` | **`+0.10`** | — | — | — |
| `charge_zealots_vs_kiting_bio` | `86.4 -> 83.9` | `-2.50` | `100% -> 100%` | `2.29 -> 1.75` | `-1.1` |
| `zealots_vs_marines_early` | `91.7 -> 91.7` | `+0.00` | `100% -> 100%` | `2.00 -> 2.00` | `-1.8` |
| `zealots_vs_stalkers_early` | `90.3 -> 93.1` | `+2.78` | `100% -> 100%` | `4.08 -> 4.67` | `-3.3` |
| **`[zergling]` COMPOSITE** | `65.0 -> 69.1` | **`+4.12`** | — | — | — |
| `slow_lings_vs_zealots` | `87.5 -> 85.4` | `-2.08` | `100% -> 100%` | `2.09 -> 1.73` | `-0.1` |
| `speedlings_vs_kiting_bio` | `77.9 -> 76.9` | `-1.05` | `100% -> 100%` | `1.40 -> 1.31` | `-14.2` |
| `speedlings_vs_marines` | `62.5 -> 82.8` | `+20.32` | `67% -> 100%` | `1.27 -> 1.48` | `-16.4` |
| `speedlings_vs_stalkers` | `31.9 -> 31.2` | `-0.69` | `33% -> 33%` | `1.43 -> 1.75` | `-15.8` |
| **OVERALL MEAN COMPOSITE** | **`44.1 -> 72.7`** | **`+28.64`** | — | — | — |

Note: `ZerglingSkill`'s negative `Δ DPS` on the three ranged kiting matchups reflects intentional `move()` flank steps while closing on retreating units rather than idle waste (on melee `slow_lings_vs_zealots`, `Δ DPS` is `-0.1` at `97.5%` DPS uptime, and flanking lifted `speedlings_vs_marines` from `62.5 -> 82.8`, `67% -> 100%` win).

### Stage 2: Solitaire Milestone Timing Non-Regression

Unmodified `milestones/procedures/*_opt.yml` procedures with `--set tactics.use_unit_skills=true` vs `opt_final.json` (without `micro/`):

| Milestone | `T_built` (`b -> a`) | `T_arrive` (`b -> a`) | `Δ T_arrive` | `Sustain60s` (`b -> a`) |
|---|---:|---:|---:|---:|
| `protoss_blink_timing` | `4:59.1 -> 4:47.7` | `5:14.3 -> 5:03.0` | `-11.2s` | `16.0 -> 16.0/m` |
| `protoss_proxy_4gate` | `2:29.3 -> 2:30.4` | `2:29.3 -> 2:30.5` | `+1.2s` | `16.0 -> 16.0/m` |
| `terran_2base_bio_stim` | `3:55.4 -> 3:56.4` | `4:40.4 -> 4:42.0` | `+1.6s` | `13.69 -> 14.42/m` |
| `zerg_12pool_rush` | `1:18.2 -> 1:18.2` | `1:45.5 -> 1:45.5` | `+0.0s` | `7.0 -> 7.0/m` |
| `zerg_12pool_speedling` | `2:22.9 -> 2:23.0` | `2:23.8 -> 2:23.9` | `+0.2s` | `5.0 -> 6.0/m` |

### Stage 2: Full-Game Head-to-Head (`PylonAIE_v4`)

Results are reported from the **milestone bot's perspective** (unmodified `milestones/procedures/*_opt.yml` with `--set tactics.use_unit_skills=true` vs `ArchonBot` and `PhoenixBot`). Baseline without `micro/` was **`1W-4L` vs `ArchonBot`** and **`1W-4L` vs `PhoenixBot`** (only `protoss_proxy_4gate` won against each).

| Milestone Bot | Opponent | Baseline (no `micro/`) | With `micro/` | Duration |
|---|---|---|---|---:|
| `zerg_12pool_rush` | `ArchonBot` | Defeat | Defeat | `671.8s` game (`309.2s` wall) |
| `zerg_12pool_speedling` | `ArchonBot` | Defeat | **Victory** | `319.7s` game (`115.9s` wall) |
| `protoss_proxy_4gate` | `ArchonBot` | Victory | Victory | `311.4s` game (`118.3s` wall) |
| `protoss_blink_timing` | `ArchonBot` | Defeat | Defeat | `638.6s` game (`418.6s` wall) |
| `terran_2base_bio_stim` | `ArchonBot` | Defeat | Defeat | `593.5s` game (`308.6s` wall) |
| **`ArchonBot` Total** | — | **`1W-4L`** | **`2W-3L`** | — |
| `zerg_12pool_rush` | `PhoenixBot` | Defeat | Defeat | `157.6s` wall\* |
| `zerg_12pool_speedling` | `PhoenixBot` | Defeat | Defeat | `171.0s` wall\* |
| `protoss_proxy_4gate` | `PhoenixBot` | Victory | Victory | `113.5s` wall\* |
| `protoss_blink_timing` | `PhoenixBot` | Defeat | Defeat | `288.4s` wall\* |
| `terran_2base_bio_stim` | `PhoenixBot` | Defeat | Defeat | `318.8s` wall\* |
| **`PhoenixBot` Total** | — | **`1W-4L`** | **`1W-4L`** | — |

\*[`sparring/vs_phoenix.py`](../sparring/vs_phoenix.py) does not print in-game duration, so wall time is reported.
