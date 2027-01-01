# milestones: race-agnostic timing benchmark & milestone-driven procedures

Standalone, zero-`ares`, zero-top-level-`sc2` package that separates **what** a rush or timing strategy wants to reach (`configs/*.yml`) from **how** the bot executes it (`sparring/engine/macro_exec.py` + `procedures/*.yml`), scored deterministically in headless StarCraft II.

---

## Layout

- [`schema.py`](schema.py) — Pure-Python `MilestoneRequirement`, `MilestoneBenchmarkSpec`, `list_milestone_specs()`, and `load_milestone_spec()` (YAML/JSON loader with `parse_simple_yaml` fallback).
- [`tracker.py`](tracker.py) — Read-only `MilestoneTracker` recording `T_m0`, `T_built`, `T_arrive` (staging progress along `start → enemy_start`), per-track critical-path `slack_s` & `bottleneck_track`, `Sustain60s` unique-tag reinforcement rate, and waste breakdown (`supply_block_s`, `idle_worker_s`, `idle_prod_s`, `builder_delays`, `mean_mineral_float`, `mean_vespene_float`, `march_gap_s`).
- [`benchmark.py`](benchmark.py) — Headless SC2 solitaire timing runner & pure-Python JSON comparator (`--list`, `--milestone`, `--all`, `--procedures-dir`, `--strategy`, `--set`, `--map`, `--detailed`, `--json-out`, `--compare`).
- [`configs/`](configs) — 5 starter race-agnostic milestone specs (`zerg_12pool_rush`, `zerg_12pool_speedling`, `protoss_proxy_4gate`, `protoss_blink_timing`, `terran_2base_bio_stim`).
- [`procedures/`](procedures) — 5 milestone-driven optimized procedure configs (`*_opt.yml`) using prerequisite-driven steps and toggleable execution primitives in [`sparring/engine/macro_exec.py`](../sparring/engine/macro_exec.py).
- [`tests/test_milestones.py`](tests/test_milestones.py) — Pure-Python unit tests verifying configs, procedures, equivalence families, slack, `Sustain60s`, waste metrics, and `--list`/`--compare`.

---

## CLI Usage

```bash
# Pure-Python (no SC2 required)
python3 -m unittest discover -s milestones/tests -v
python3 -m milestones.benchmark --list
python3 -m milestones.benchmark --compare /tmp/milestone_bench/baseline.json /tmp/milestone_bench/after_proc.json

# Headless SC2 solitaire benchmarks (PylonAIE_v4, vs Protoss VeryEasy)
SC2PATH="$HOME/StarCraftII" "$HOME/venv/bin/python" -m milestones.benchmark --all --detailed \
  --json-out /tmp/milestone_bench/baseline.json

# Stage 1: Execution primitives only on unmodified baseline strategies
SC2PATH="$HOME/StarCraftII" "$HOME/venv/bin/python" -m milestones.benchmark --all --detailed \
  --set economy.reserve_resources=true \
  --set economy.pre_dispatch_builders=true \
  --set economy.supply_policy=dynamic_lookahead \
  --set tactics.pre_march_lead_s=24 \
  --json-out /tmp/milestone_bench/after_exec.json

# Stage 2: Milestone-driven procedures (milestones/procedures/*_opt.yml)
SC2PATH="$HOME/StarCraftII" "$HOME/venv/bin/python" -m milestones.benchmark --all --detailed \
  --procedures-dir milestones/procedures \
  --json-out /tmp/milestone_bench/after_proc.json
```

---

## Toggleable Execution Primitives (`sparring/engine/macro_exec.py`)

All four dials default to disabled (`false` / `0.0` / `fixed_buffer`) so existing presets and mimic calibration remain unchanged until opted in:

- `economy.reserve_resources` — Single-item priority reservation (supply → opening → Orbital → upgrade → Terran add-on → 1st-of-kind tech structure → expand) with capped (`<=1`), broke-safe, retry-bounded Terran add-on slot reservation and upgrade-before-scaling priority ordering.
- `economy.pre_dispatch_builders` — Leases 1 non-carrying worker toward blocking/expansion build sites `walk_time + 1.0s` before resources arrive (`8.0s` safety timeout; auto-excluded from `mining/`).
- `economy.supply_policy: dynamic_lookahead` — Scales supply buffer and max pending supply from active base/production/reactor burn rate (conservative below 18 supply).
- `tactics.pre_march_lead_s` / `tactics.pre_march_progress` — Rallies the army to the staging line once required timing upgrades are within `lead_s` of completion.

---

## Empirical 3-Stage Benchmark (`PylonAIE_v4`, vs Protoss VeryEasy)

| Milestone | Stage | `T_built` | `T_arrive` | `Δ T_arrive` | `march` | `Sustain60s` | `sup_blk` | `bld_dly` | `idle_p` |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`protoss_blink_timing` (P)** | Baseline | 6:46.2 | 6:46.2 | — | 0.0s | 8.7/m | 44.1s | 0.0s | 75.9s |
| | +Exec Dials | 5:07.1 | 5:23.6 | −82.7s | 16.4s | 20.0/m | 0.0s | 4.3s | 111.6s |
| | **+Procedures (post-fix)** | **4:53.0** | **5:09.3** | **−97.0s** | 16.2s | **20.0/m** | **0.0s** | 3.8s | 118.8s |
| **`zerg_12pool_speedling` (Z)** | Baseline | 2:48.6 | 3:33.4 | — | 44.8s | 11.7/m* | 1.2s | 0.0s | 31.1s |
| | +Exec Dials | 3:02.7 | 3:53.0 | +19.7s | 50.4s | 7.8/m* | 0.0s | 0.0s | 44.3s |
| | **+Procedures (post-fix)** | **2:23.0** | **2:23.9** | **−69.5s** | **0.9s** | 5.0/m | 7.7s | **0.0s** | **23.8s** |
| **`zerg_12pool_rush` (Z)** | Baseline | 1:30.7 | 1:57.9 | — | 27.1s | 5.0/m | 0.0s | 0.0s | 41.8s |
| | +Exec Dials | 1:30.9 | 1:58.0 | +0.2s | 27.1s | 5.0/m | 0.0s | 0.0s | 42.0s |
| | **+Procedures (post-fix)** | **1:19.3** | **1:45.7** | **−12.2s** | **26.4s** | 5.0/m | 13.4s | **0.0s** | **19.3s** |
| **`protoss_proxy_4gate` (P)** | Baseline | 2:31.8 | 2:32.0 | — | 0.2s | 16.0/m | 0.0s | 23.0s | 61.8s |
| | +Exec Dials | 2:37.9 | 2:37.9 | +5.9s | 0.0s | 18.0/m | 0.0s | 23.0s | 49.8s |
| | **+Procedures (post-fix)** | **2:25.4** | **2:25.4** | **−6.6s** | **0.0s** | 14.0/m | **0.0s** | 23.0s | **17.3s** |
| **`terran_2base_bio_stim` (T)** | Baseline | — | — | — | — | — | 20.0s | 0.0s | 69.8s |
| | +Exec Dials | — | — | — | — | — | 0.0s | 0.0s | 589.8s |
| | **+Procedures (post-fix)** | **4:52.9** | **5:27.3** | **reached** | 34.5s | **25.0/m** | 6.1s | **0.0s** | 87.1s |

\*`mimic_12poolbot` ended in victory before the full 60s sustain window elapsed (`46.2s` / `45.9s`).

Key milestone sub-track wins (`+Procedures (post-fix)` vs Baseline):
- `protoss_blink_timing`: `U:BLINKTECH` `6:46.2 → 4:35.2` (**−131.0s**), `TWILIGHTCOUNCIL` start `4:19.5 → 2:08.0` (**−131.5s**), `idle_p` `143.8s → 118.8s` (pre-fix → post-fix).
- `zerg_12pool_speedling`: `U:ZERGLINGMOVEMENTSPEED` `2:48.6 → 2:23.0` (**−25.6s**), `march_gap` `44.8s → 0.9s` (**−43.9s**).
- `zerg_12pool_rush`: `S:SPAWNINGPOOL` start `0:27.1 → 0:14.8` (**−12.3s**), `m_flt` `381.6 → 268.5`, `sup_blk` `25.7s → 13.4s` (pre-fix → post-fix).
- `protoss_proxy_4gate`: `idle_w` `162.9s → 33.4s` (pre-fix → post-fix), `T_arrive` `2:30.5 → 2:25.4` (**−5.2s** pre-fix → post-fix, **−6.6s** vs Baseline).
- `terran_2base_bio_stim`: `BASES>=2` `3:13.4 → 1:46.4` (**−87.0s**), `U:STIMPACK` `NEVER → 3:48.9`, `idle_w` `332.7s → 30.4s` and `Sustain60s` `20.0/m` (incl. 2 MULEs) `→ 25.0/m` pure Marines (pre-fix → post-fix).
