# SC2 Analysis — Model Accuracy & Iteration Log

> Auto-generated from [`analysis/accuracy_history.json`](../analysis/accuracy_history.json) via `python3 analysis/render_accuracy_dashboard.py` (Updated: `2026-12-28`).

## Current Best Metrics

| Track | Headline Metric | Delta / Benchmark | Details |
|---|---|---|---|
| **Omniscient Win Prob (v5)** | **`0.9041` AA AUC** | v5-bot (3-18m): 0.8619 -> 0.8796 (+1.77 pp, ECE 0.0256) | Pooled 1,403 reps (Human 0.860) · Bot 800 reps (pre75 0.9967) |
| **Live Fog-of-War Value (fow_scout)** | **`0.9032` AA AUC** | 99.9% of omniscient oracle · 0.0055 ECE | Zero-scout: 0.8853 AA AUC (0.0070 ECE) · <1 ms |
| **Combat Win Predictor (v2)** | **`0.8625` AA AUC** | 1,359 replays (4,718 fights) · FoW 0.8443 (97.9%) | 0.0161 ECE · 0.333 R^2 · HD frames power micro/terrain forensics |
| **Macro & Style Director (L1 + L2)** | **`+2.71` pp DR-ATE** | Protoss +1.65pp (z=3.45) · Terran +2.60pp (z=7.52) | 4 styles/race (EB shrinkage) · 5 simultaneous levers |

## Iteration History (Newest First)

| PR | Date | Track | Milestone | Primary Metric | Calibration / Aux | What Changed |
|---|---|---|---|---|---|---|
| `#370` | 2026-12-28 | v5-bot (3-18m) | **v5-bot Calibrated + Coach Fix** | `0.8796` AA 5-fold OOF AUC (all 3-18m) | vs pooled 0.8619 (+1.77 pp) · ECE 0.0325->0.0256 · pre75 0.9967 | Trained dedicated bot-only AI Arena v5-bot (800 replays, 8,716 balanced trajectory snapshots, phase temperatures early=0.8764 mid=0.8226 late=0.9382, pre75 AUC 0.9967). Added sustained-peak throw gating, behind-in-eco blindspot, MACRO_DEFICIT takeaway, and OUTMACROED classification fix. |
| `#341` | 2026-12-20 | Combat (1,359-rep) | **Combat v2 + FoW** | `0.8625` AA Fight AUC (1,359-rep) | FoW 0.8443 · 0.0161 ECE · 0.333 R^2 | 41 omniscient + 44 FoW features (role buckets, splash/air/siege, scout age). Leak-free 16.0-lps HD check (30-rep) confirmed positive residual correlations (+0.11) for local EHP/HP%, pending 300+ replay HD pool. |
| `#339` | 2026-12-19 | Combat (1,359-rep) | **Combat Predictor v1** | `0.8597` AA Fight AUC (1,359-rep) | 0.0198 ECE · 4,718 fights | Built dedicated pre-fight Combat Win Predictor separating fight selection vs micro. |
| `#321` | 2026-12-17 | v5 Value | **v5 + Cloak/StaticDef** | `0.9041` AA AUC (97 feats) | 0.0 ULP swap · 20/20 fault recall | Added cloak_uncontested & static_def_val to eliminate stealth/cannon-rush blind-spots. |
| `#311` | 2026-12-16 | Policy | **Two-Layer Director v2** | `+2.71 pp` +pp HARASS DR-ATE | Terran +2.60pp (z=7.52) | 4 race-specific army styles + 5 simultaneous levers (EB shrinkage + hysteresis in #322). |
| `#308` | 2026-12-16 | Policy | **FoW T-Learner v3 + Gate** | `+1.65 pp` +pp EXPAND DR-ATE | 120s horizon (z=4.56) | T-learner v3 + SC2 expand_gate; fixed greed-expand false positives. |
| `#306` | 2026-12-16 | v5 Value | **v5 Comp Counters** | `0.9041` AA AUC (Human 0.860) | 1,403 replays · 95 features | Added air/splash/anti-armored/anti-light hard-counter features & retrained on 1,403 online replays. |
| `#306` | 2026-12-16 | FoW Value | **FoW v3 + 60s Scout Memory** | `0.9032` AA AUC (99.9% oracle) | 0.0055 ECE · 60s lag | Added 60s-lagged FoW scout_intel memory (enemy bases, army, tech tier) (+1.8 pp). |
| `#305` | 2026-12-16 | FoW Value | **FoW v3 Timing Spikes** | `0.8880` AA AUC (zero-scout) | 0.0082 ECE · <1 ms | Added power-spike timing & upgrade-completion momentum features (+1.7 pp). |
| `#298` | 2026-12-15 | Policy | **DR Macro Q v1 (Single)** | `+1.15 pp` +pp DR-OPE Lift | Coarse 4-action space | Initial Doubly Robust Macro Q(s, a) with 90s shaping horizon. |
| `#294` | 2026-12-15 | FoW Value | **FoW v2 Ensemble** | `0.8710` AA AUC (zero-scout) | Custom-mod filter | Upgraded GBDT ensemble features & filtered custom-mod replays (+2.9 pp). |
| `#289` | 2026-12-14 | FoW Value | **FoW v1 Baseline** | `0.8420` AA AUC (zero-scout) | First FoW-legal model | Built strictly Fog-of-War-legal value estimator (own state + elapsed time only). |
| `#281` | 2026-12-14 | v5 Value | **v5 + Actions GBDT** | `0.8760` Human pre-75% AUC | pytest invariants · 0.0 ULP | Added --with-actions Human Pro GBDT & automated invariant test suite. |
| `#273` | 2026-12-13 | v5 Value | **v5 Human Pro + Morphs** | `0.8280` Human pre-75% AUC | 825 replays · 10/10 SIGNAL flags | Added morph/upgrade fixes, calibrated SUPPLY_BLOCK, Human Pro features (+4.7 pp). |
| `#265` | 2026-12-13 | v5 Value | **v4 Clock Fix** | `0.7810` Human pre-75% AUC | 778 replays · true 1.4x clock | Fixed 1.4x Faster clock truncation (last ~29% of replays previously cut off). |

## Training Loss & Calibration Note

All win-probability and combat models train with Binary Cross-Entropy (Log-Loss) on exact 50/50 P1<->P2 symmetrized online-only data rather than pairwise AUC loss, preserving probability calibration (ECE 0.0055-0.0161) needed for throw thresholds, DR-OPE percentage-point lift, and combat execution_residual.
