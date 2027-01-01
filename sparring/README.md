# sparring: config-driven multi-race SC2 sparring partners

Declarative, config-driven StarCraft II sparring bots supporting **Protoss**, **Terran**, and **Zerg**, plus headless replay extraction and a 5-pillar **Reproduction Quality Score (`RQS`)** benchmark suite.

The 10 earlier hand-scripted `*_bot.py` files have been removed; their short `--bot` / `SPARRING_BOT` keys (`fourgate`, `twelvepool`, `macroroach`, etc.) are preserved as aliases in `LEGACY_BOT_PRESETS` so `archon/verify.py`, `harness/versus.py`, and existing CLI invocations continue working unchanged.

---

## Config-Driven Engine (`sparring/engine/` & `sparring/configs/`)

### Key Modules

- `sparring/engine/enums.py` — Typed `(str, Enum)` knobs (`SparringRace`, `StrategyArchetype`, `PlacementMode`, `AddonType`, `BuildStepAction`, `BuildOrderMode`, `AttackPolicy`, `MicroStyle`, `TargetPriority`, `RallyLocation`, `ChronoTarget`, `WorkerPolicy`, `SupplyPolicy`, `UnitAbilityRule`).
- `sparring/engine/catalog.py` — Pure-Python SC2 tech-tree metadata, equivalence families (e.g. `GATEWAY`/`WARPGATE`, `SIEGETANK`/`SIEGETANKSIEGED`, `HATCHERY`/`LAIR`/`HIVE`), and alias normalization.
- `sparring/engine/schema.py` — Strict Pydantic v2 schema (`extra="forbid"`) with `"mm:ss"` time parsing, recursive `ConditionSpec` (`all_of`, `any_of`, `not_condition`), cross-race validation, and eager `PhaseConfig` merge checks.
- `sparring/engine/conditions.py` — `GameSnapshot`, `evaluate_condition`, and monotonic/reversible `select_active_phase`.
- `sparring/engine/loader.py` — YAML/JSON/TOML loader (with stdlib YAML fallback when `PyYAML` is absent), preset discovery, `LEGACY_BOT_PRESETS` alias map, and `--set path=value` override engine (including list indexing like `phases[0].economy.target_workers=65`).
- `sparring/engine/micro.py` — `TacticalController` handling attack policies, harass squads, defenders, micro styles, and active ability rules.
- `sparring/engine/executor.py` — Pure-Python `SparringController` executing opening build orders, supply, expansions, staged gas, race mechanics, structures/add-ons, upgrades, proportional `unit_mix` training, unit morphs, open-ground proxy refinement, and worker mining via [`mining/`](../mining/README.md) (with legacy `distribute_workers()` + `_saturate_gas()` fallback when `economy.speed_mining: false`).
- `sparring/engine/bot.py` — `ConfigDrivenSparringBot` (`BotAI` wrapper applying `economy.mining_game_step` on start) and factory helpers (`create_sparring_bot`, `create_bot_instance`).
- `sparring/engine/__main__.py` — CLI for `list`, `validate`, `dump`, and `schema`.

#### Mining Controls (`economy.*`)

Worker splitting, gas saturation, vespene-cap ramp-down, and dual-leg speed-mining are delegated to the reusable [`mining/`](../mining/README.md) library and configured per strategy/phase:

- `speed_mining` (`bool`, default `true`) — Enable `MiningController` per step (runs even on proxy builds where `distribute_workers: false`, while excluding `proxy_builder_tag`).
- `initial_worker_split` (`bool`, default `true`) — Optimal opening 12-worker split (2 on closest 4 patches, 1 on farthest 4).
- `workers_per_gas` (`int`, default `3`, range `0..3`) — Target harvesters per ready gas structure.
- `vespene_cap` (`int | None`, default `null`) — Precision ramp-down to pull workers off gas as vespene reaches the cap (used by `mimic_12poolbot` at `100`).
- `mining_game_step` (`int | None`, default `4`, range `1..16`) — Applied to `client.game_step` on start.

### Built-In Presets (17 Total in `sparring/configs/`)

- **Protoss:** `protoss_proxy_4gate`, `protoss_1base_stalker`, `protoss_blink_timing`, `protoss_2base_voidray`, `protoss_macro_immortal`
- **Terran:** `terran_cloaked_banshee`, `terran_tank_lib_push`, `terran_2base_bio_stim`, `terran_3base_mech_macro`
- **Zerg:** `zerg_12pool_rush`, `zerg_roach_ravager_timing`, `zerg_macro_roach_hydra`, `zerg_mass_ling_bane`
- **AI Arena Mimics:** `mimic_zealocalypse` (P), `mimic_arpy` (P), `mimic_zig_reapers` (T), `mimic_12poolbot` (Z)

### Backward-Compatible `--bot` Short Aliases (`LEGACY_BOT_PRESETS`)

Used by `archon/verify.py`, `harness/versus.py`, and `--bot` / `SPARRING_BOT` invocations:

| Short Key | Target YAML Preset | Race |
|---|---|---|
| `banshee` | `terran_cloaked_banshee` | Terran |
| `fourgate` | `protoss_proxy_4gate` | Protoss |
| `macroprotoss` | `protoss_macro_immortal` | Protoss |
| `macroroach` | `zerg_macro_roach_hydra` | Zerg |
| `macroterran` | `terran_2base_bio_stim` | Terran |
| `massling` | `zerg_mass_ling_bane` | Zerg |
| `stalker` | `protoss_1base_stalker` | Protoss |
| `tanklib` | `terran_tank_lib_push` | Terran |
| `twelvepool` | `zerg_12pool_rush` | Zerg |
| `voidray` | `protoss_2base_voidray` | Protoss |

### Usage Examples

```bash
# Inspect, validate, and export configs (works without StarCraft II installed)
python3 -m sparring.engine list
python3 -m sparring.engine validate terran_tank_lib_push --set economy.target_workers=24 --set tactics.siege_engage_radius=11.5
python3 -m sparring.engine dump protoss_proxy_4gate --set economy.proxy_fraction=0.65
python3 -m sparring.engine schema > /tmp/sparring_schema.json
python3 sparring/run.py --bot fourgate --dump-config

# Run against built-in AI
python3 sparring/run.py --list-presets
python3 sparring/run.py --preset zerg_roach_ravager_timing --map PylonAIE_v4 --set tactics.attack_policy=wave_retreat
python3 sparring/run.py --bot massling --map PylonAIE_v4

# Run against ArchonBot or PhoenixBot
python3 sparring/vs_archon.py --bot core --map PylonAIE_v4
python3 sparring/vs_archon.py --preset terran_tank_lib_push --set economy.target_workers=24
python3 sparring/vs_archon.py --preset all-presets --map PylonAIE_v4
python3 sparring/vs_phoenix.py --config path/to/my_strategy.yml --map PylonAIE_v4

# Ladder-client mode (used by harness/versus.py; honors SPARRING_CONFIG, SPARRING_PRESET, SPARRING_SET, SPARRING_BOT)
SPARRING_PRESET=protoss_blink_timing SPARRING_SET="economy.target_workers=42;tactics.micro_style=kite" \
  python3 sparring/run.py --LadderServer 127.0.0.1 --GamePort 5000 --StartPort 5001 --OpponentId test

# Programmatic Python API
# from sparring.engine import create_sparring_bot
# bot, race = create_sparring_bot("terran_2base_bio_stim", overrides=["economy.target_workers=50"])
```

---

## Replay-Based Bot Reproduction & RQS Metric (`sparring/reproduce/`)

Reproduce real ladder opponents directly from their `.SC2Replay` files and score fidelity on a uniform time grid `[0, T_eval]` (default `max_eval_s=480.0`, `grid_dt=5.0`).

### Modules

- `sparring/reproduce/extractor.py` — Runs `.SC2Replay` files through the headless StarCraft II 4.10 binary (`disable_fog=True`, `game_loop / 22.4`) to emit per-frame economy, structures, production families, morph-aware cumulative unit births, completed upgrades, production placement progress, and army map-position traces.
- `sparring/reproduce/metrics.py` — Pure-Python (zero `sc2` imports) 5-pillar **Reproduction Quality Score (`RQS ∈ [0, 100]`)**:
  - **Build & Timing (25%)**: milestone F1 (`0.45`), exponential timing similarity `exp(-|Δt|/35s)` (`0.40`), median production placement progress toward enemy (`0.15`).
  - **Economy (20%)**: curve similarity for workers (`0.35`), bases (`0.25`), gas buildings (`0.15`), and supply used (`0.25`).
  - **Composition (25%)**: supply-weighted cumulative combat cosine (`0.40`), per-frame distribution overlap (`0.35`), army-supply curve similarity (`0.25`).
  - **Tactics & Timing (20%)**: first-attack timing `exp(-|Δt|/40s)` (`0.40`), army centroid progress MAE (`0.35`), cross-map commitment similarity (`0.25`).
  - **Infrastructure (10%)**: mean curve similarity across canonical production families (`GATEWAY`/`WARPGATE`, `ROBOTICSFACILITY`, `BARRACKS`, `HATCHERY`, add-ons, etc.).
- `sparring/reproduce/__main__.py` — CLI for `extract`, `score`, and live `benchmark`.

### CLI Usage

```bash
# Extract per-frame trace JSON using headless SC2
"$HOME/venv/bin/python" -m sparring.reproduce extract path/to/match.SC2Replay --player 1 --out trace.json

# Score two trace JSON files (pure Python, no SC2 required)
python3 -m sparring.reproduce score ref_trace.json cand_trace.json --max-eval-s 480 --json-out report.json

# Run a live mimic preset on the same map & score against a reference replay
"$HOME/venv/bin/python" -m sparring.reproduce benchmark path/to/match.SC2Replay \
  --player 1 --preset mimic_zealocalypse --difficulty Easy --max-eval-s 480 --json-out report.json
```

### AI Arena Calibration Study (`--difficulty Easy`, `max_eval_s=480s`)

| Target Bot | Negative Control | Neg RQS | Mimic v1 | Mimic Tuned | Gap vs Neg | Self-Consistency (`r1↔r2`) |
|---|---|---:|---:|---:|---:|---:|
| `ZEALOCALYPSE` (P) | `protoss_2base_voidray` | 26.9 | 79.3 | **91.1** | +64.2 | 89.1 (PvZ vs PvT) |
| `Arpy` (P) | `protoss_proxy_4gate` | 44.5 | 86.1 | **88.7** | +44.2 | 58.8\* (PvZ vs PvP) |
| `zig-reapers` (T) | `terran_tank_lib_push` | 41.0 | 81.9 | **90.4** | +49.4 | 90.5 (TvT vs TvT) |
| `12PoolBot` (Z) | `zerg_macro_roach_hydra` | 21.4 | 81.0 | **89.9** | +68.5 | 91.7 (ZvZ vs ZvZ) |

\*`Arpy` is matchup-adaptive (Nexus-first Charge-Zealot/Immortal vs Zerg; Nexus-first 3-Stargate Void Ray vs Protoss), so a single declarative config reproduces one matchup (`r1` vs Zerg: **88.7**) while `r1↔r2` cross-matchup consistency measures **58.8**.

---

## Tests

Pure-Python unit tests run without StarCraft II or `PyYAML`:

```bash
python3 -m unittest discover -s sparring/tests -v
"$HOME/venv/bin/pytest" sparring/tests -v
```
