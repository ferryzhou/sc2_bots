# mining: reusable, zero-`ares` SC2 mining optimization library

Standalone Python library implementing optimal initial worker splitting, persistent close-patch-first assignment, multi-base rebalancing, gas saturation with precision vespene-cap ramp-down, and dual-leg (mineral & townhall return) speed-mining.

Designed to have **zero `ares-sc2` dependency** and **zero top-level `sc2` imports** so it can be reused by any `python-sc2` bot, unit-tested in pure Python, and benchmarked/tuned independently.

---

## Architecture

- [`mining/config.py`](config.py) — `MiningConfig` dataclass (`to_dict`/`from_dict`) and preset profiles (`VANILLA_CONFIG`, `SPLIT_ONLY_CONFIG`, `SPEED_MINING_CONFIG`).
- [`mining/geometry.py`](geometry.py) — Pure-Python vector/footprint geometry: rectangle-to-rectangle closest points, footprint mining legs, neighbor blocking checks, circle-intersection mineral targets, townhall return targets, and gas approach targets.
- [`mining/assigner.py`](assigner.py) — `ResourceAssigner` & `effective_workers_per_gas`: optimal 12-worker split (2 on closest 4 patches, 1 on farthest 4), close-patch priority, depleted-patch pruning, multi-base rebalancing, and vespene-cap ramp-down (`>=cap -> 0`, `>=cap-4 -> 1`, `>=cap-8 -> 2`).
- [`mining/controller.py`](controller.py) — `MiningController` & `MiningMetrics`: `on_start(bot)` initial split and per-step `step(bot, excluded_tags=..., workers_per_gas=..., vespene_cap=..., iteration=...)` with automatic non-mining worker exclusion (builders, attackers, excluded tags, distant move scouts) and adaptive boost window scaling when `game_step > 2`.
- [`mining/benchmark.py`](benchmark.py) — Standalone headless SC2 benchmark CLI (`compare` and `sweep` modes across races and scenarios; lazy `sc2` imports).
- [`mining/tests/test_mining.py`](tests/test_mining.py) — 8 pure-Python unit tests (zero SC2 dependency).

---

## Usage

```python
from mining import MiningConfig, MiningController

class MyBot(BotAI):
    def __init__(self):
        super().__init__()
        self.miner = MiningController(MiningConfig())

    async def on_start(self):
        self.client.game_step = 4  # empirical sweet spot vs game_step=2/8
        self.miner.on_start(self)

    async def on_step(self, iteration: int):
        self.miner.step(
            self,
            excluded_tags={proxy_probe_tag} if proxy_probe_tag is not None else None,
            workers_per_gas=3,
            vespene_cap=None,  # e.g., 100 to pull off gas cleanly for Ling Speed
            iteration=iteration,
        )
```

---

## Standalone Benchmark & Parameter Sweep

Run unit tests (pure Python, no SC2 required):

```bash
python3 -m unittest discover -s mining/tests -v
"$HOME/venv/bin/python" -m pytest mining/tests -v
```

Run headless SC2 benchmarks (`PylonAIE_v4`, `180s`):

```bash
SC2PATH="$HOME/StarCraftII" "$HOME/venv/bin/python" -m mining.benchmark \
  --mode compare --scenario fixed12 --race protoss --map PylonAIE_v4 --duration 180 \
  --json-out /tmp/mining_bench/compare_fixed12.json

SC2PATH="$HOME/StarCraftII" "$HOME/venv/bin/python" -m mining.benchmark \
  --mode sweep --scenario fixed12 --race protoss --map PylonAIE_v4 --duration 180 \
  --json-out /tmp/mining_bench/sweep.json
```

### Empirical Compare Results (`PylonAIE_v4`, `180s`)

| Scenario (Race) | `vanilla@step8` | `split_only@step8` | `speed_mining@step8` | `speed_mining@step4` | `speed_mining@step2` | Best Gain |
|---|---:|---:|---:|---:|---:|---:|
| `fixed12` (Protoss) | 2060 (671/m) | 2115 (+2.7%) | 2325 (+12.9%) | **2340 (+13.6%, 811/m)** | 2330 (+13.1%) | **+280 (+13.6%)** |
| `ramp1base` (Protoss) | 2720 (1091/m, 224.1s idle) | 2825 (+3.9%, 0.6s idle) | 3005 (+10.5%) | **3020 (+11.0%, 1147/m)** | 3010 (+10.7%) | **+300 (+11.0%)** |
| `fixed12` (Terran) | 2055 (643/m) | 2115 (+2.9%) | 2325 (+13.1%) | **2340 (+13.9%, 811/m)** | 2330 (+13.4%) | **+285 (+13.9%)** |
| `fixed12` (Zerg) | 2055 (643/m) | 2115 (+2.9%) | 2320 (+12.9%) | **2335 (+13.6%, 811/m)** | 2330 (+13.4%) | **+280 (+13.6%)** |

`speed_mining@step4` outperformed `speed_mining@step2` on every tested scenario and race while taking ~25% less wall time, so `sparring` defaults to `mining_game_step: 4`.

### Parameter Sweep (`fixed12`, Protoss, `step=2`, `180s`)

Swept `townhall_return_factor ∈ {1.04, 1.08, 1.14}`, `mineral_target_offset ∈ {0.05, 0.10, 0.18}`, and `use_footprint_leg ∈ {False, True}` (18 configs total):

- `use_footprint_leg=True` beat `False` at every `(f, o)` pair (`2310–2345` vs `2300–2315`).
- **Global winner:** `townhall_return_factor=1.08`, `mineral_target_offset=0.05`, `use_footprint_leg=True` → **2345 minerals (811/m, 0.00s idle)** (`+13.8%` vs `vanilla@step8 2060`). These are the default values in `MiningConfig`.
