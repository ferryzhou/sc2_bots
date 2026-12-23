# SC2 Analysis — Model Accuracy & Iteration Log

> Auto-generated from [`analysis/accuracy_history.json`](../analysis/accuracy_history.json) via `python3 analysis/render_accuracy_dashboard.py` (Updated: `2026-12-23`).

## Current Best Metrics

| Track | Headline Metric | Delta / Benchmark | Details |
|---|---|---|---|
| **Omniscient Win Prob (v5)** | **`0.9041` AA AUC** | Human Pro pre-75%: 0.781 -> 0.860 (+7.9 pp) | 1,403 online replays · 97 features · 0.0 ULP swap err |
| **Live Fog-of-War Value (fow_scout)** | **`0.9032` AA AUC** | 99.9% of omniscient oracle · 0.0055 ECE | Zero-scout: 0.8853 AA AUC (0.0070 ECE) · <1 ms |
| **Combat Win Predictor (v2 + HD)** | **`0.8625` AA AUC** | HD Local EHP + Terrain: +4.73 pp AUC, 2.14x R^2 | FoW Combat: 0.8443 AA AUC (97.9% of oracle) · 0.0161 ECE |
| **Macro & Style Director (L1 + L2)** | **`+2.71` pp DR-ATE** | Protoss +1.65pp (z=3.45) · Terran +2.60pp (z=7.52) | 4 styles/race (EB shrinkage) · 5 simultaneous levers |

## Iteration History (Newest First)

| PR | Date | Track | Milestone | Primary Metric | Calibration / Aux | What Changed |
|---|---|---|---|---|---|---|
| `#311` | 2026-12-16 | Policy | **Two-Layer Director v2** | `+2.71 pp` +pp HARASS DR-ATE | Terran +2.60pp (z=7.52) | 4 race-specific army styles + 5 simultaneous levers (EB shrinkage + hysteresis in #322). |
| `#308` | 2026-12-16 | Policy | **FoW T-Learner v3 + Gate** | `+1.65 pp` +pp EXPAND DR-ATE | 120s horizon (z=4.56) | T-learner v3 + SC2 expand_gate; fixed greed-expand false positives. |
| `#298` | 2026-12-15 | Policy | **DR Macro Q v1 (Single)** | `+1.15 pp` +pp DR-OPE Lift | Coarse 4-action space | Initial Doubly Robust Macro Q(s, a) with 90s shaping horizon. |
| `#351` | 2026-12-22 | Combat HD (30-rep) | **HD Local EHP + Terrain** | `0.8549` 30-Replay Subset AUC (+4.73pp) | R^2 0.226->0.483 (2.14x) · Brier 0.153 | Headless SC2 4.10 Local EHP, pre-fight HP%, elevation/ramp/choke (+4.73 pp over 0.8076 subset baseline; 100% MICRO_THROW explained). |
| `#351` | 2026-12-22 | Combat HD (30-rep) | **HD Subset Baseline (sc2reader 41f)** | `0.8076` 30-Replay Subset AUC | 61 fights · R^2 0.226 · Brier 0.181 | Apples-to-apples sc2reader global baseline evaluated on the exact 30-replay HD subset. |
| `#341` | 2026-12-20 | Combat (1,359-rep) | **Combat v2 + FoW** | `0.8625` AA Fight AUC (FoW 0.8443) | 0.0161 ECE · 0.333 R^2 | 41 omniscient + 44 FoW features (role buckets, splash/air/siege, scout age). |
| `#339` | 2026-12-19 | Combat (1,359-rep) | **Combat Predictor v1** | `0.8597` AA Fight AUC | 0.0198 ECE · 4,718 fights | Built dedicated pre-fight Combat Win Predictor separating fight selection vs micro. |
| `#306` | 2026-12-16 | FoW Value | **FoW v3 + 60s Scout Memory** | `0.9032` AA AUC (99.9% oracle) | 0.0055 ECE · 60s lag | Added 60s-lagged FoW scout_intel memory (enemy bases, army, tech tier) (+1.8 pp). |
| `#305` | 2026-12-16 | FoW Value | **FoW v3 Timing Spikes** | `0.8880` AA AUC (zero-scout) | 0.0082 ECE · <1 ms | Added power-spike timing & upgrade-completion momentum features (+1.7 pp). |
| `#294` | 2026-12-15 | FoW Value | **FoW v2 Ensemble** | `0.8710` AA AUC (zero-scout) | Custom-mod filter | Upgraded GBDT ensemble features & filtered custom-mod replays (+2.9 pp). |
| `#289` | 2026-12-14 | FoW Value | **FoW v1 Baseline** | `0.8420` AA AUC (zero-scout) | First FoW-legal model | Built strictly Fog-of-War-legal value estimator (own state + elapsed time only). |
| `#321` | 2026-12-17 | v5 Value | **v5 + Cloak/StaticDef** | `0.9041` AA AUC (97 feats) | 0.0 ULP swap · 20/20 fault recall | Added cloak_uncontested & static_def_val to eliminate stealth/cannon-rush blind-spots. |
| `#306` | 2026-12-16 | v5 Value | **v5 Comp Counters** | `0.9041` AA AUC (Human 0.860) | 1,403 replays · 95 features | Added air/splash/anti-armored/anti-light hard-counter features & retrained on 1,403 online replays. |
| `#281` | 2026-12-14 | v5 Value | **v5 + Actions GBDT** | `0.8760` Human pre-75% AUC | pytest invariants · 0.0 ULP | Added --with-actions Human Pro GBDT & automated invariant test suite. |
| `#273` | 2026-12-13 | v5 Value | **v5 Human Pro + Morphs** | `0.8280` Human pre-75% AUC | 825 replays · 10/10 SIGNAL flags | Added morph/upgrade fixes, calibrated SUPPLY_BLOCK, Human Pro features (+4.7 pp). |
| `#265` | 2026-12-13 | v5 Value | **v4 Clock Fix** | `0.7810` Human pre-75% AUC | 778 replays · true 1.4x clock | Fixed 1.4x Faster clock truncation (last ~29% of replays previously cut off). |

## Training Loss & Calibration Note

All win-probability and combat models train with Binary Cross-Entropy (Log-Loss) on exact 50/50 P1<->P2 symmetrized online-only data rather than pairwise AUC loss, preserving probability calibration (ECE 0.0055-0.0161) needed for throw thresholds, DR-OPE percentage-point lift, and combat execution_residual.
