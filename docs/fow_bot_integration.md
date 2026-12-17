# Live Bot & Offline RL Integration Guide (`analysis/` Suite)

Quick reference for plugging our frozen `analysis/` models into `phoenix/`, `archon/`, or `overmind/` (all models trained on clean online replays only; zero omniscient/maphack features in live APIs).

---

## 1. Live Fog-of-War Win Probability (`analysis/fow_win_prob.py`)
- **Artifacts:** `analysis/fow_win_prob_gbdt.joblib` (`fow_v3`, zero scouting) and `analysis/fow_scout_win_prob_gbdt.joblib` (`fow_scout_v1`, 60s-lagged scout memory, `340 KB`, `<1 ms` per call)
- **Quality (5-fold GroupKFold OOF, `1,403` online replays):**
  - Without scouting (`fow_v3`): `0.883–0.888` AI Arena AUC, `0.0082` ECE.
  - **With `scout_intel` (`fow_scout_v1`):** **`0.9018` AI Arena AUC (`99.6%` of omniscient `v5` `0.9033`)**, **`+3.05 pp`** late-game AUC, **`0.0030` overall ECE**.
- **Best use:** Query every 5–10s in `phoenix/` or `archon/` to detect **Ahead (`v_fow >= 0.60`)** (suppress extra tech sprawl!) vs **Behind (`v_fow < 0.40`)** (prioritize comeback expansion!). Passing `scout_intel` auto-routes to `fow_scout_v1`; omitting it falls back cleanly to `fow_v3`.

```python
from analysis.fow_win_prob import predict_fow_win_prob

p_live = predict_fow_win_prob(
    snap={
        "workers": self.supply_workers,
        "bases": len(self.townhalls),
        "income": income_rate,
        "bank": self.minerals + self.vespene,
        "army_val": army_value,
        "army_supply": self.supply_army,
        "tech_val": tech_value,
        "res_killed": killed_val,
        "res_lost": lost_val,
        "trade_eff": killed_val / max(killed_val + lost_val, 1.0),
        "frontline_pos_60s": frontline_pos,  # 0=our main .. 1=enemy main
        "is_protoss": 1.0,
    },
    time_sec=self.time,
    opp_race="T",  # "P" | "T" | "Z"
    scout_intel={  # Optional: omit to use zero-scouting fow_v3
        "scouted_enemy_bases": last_seen_enemy_bases,
        "scouted_enemy_tech_tier": last_seen_tech_tier,  # 1, 2, or 3
        "scouted_enemy_air": 1.0 if seen_enemy_air else 0.0,
        "scouted_enemy_cloak": 1.0 if seen_enemy_cloak else 0.0,
        "scouted_army_val_lag60": last_seen_enemy_army_val,
    },
)
```

---

## 2. Two-Layer Fog-of-War Director (Recommended)

### Layer 1: Strategic Army Style Director (`analysis/army_style_eval.py`)
- **Artifact:** `analysis/army_style_director.joblib` (`800 KB`, `<1 ms`, `Delta_V150` horizon)
- **Quality (5-fold DR-OPE, `24,928` states):** Protoss **`+2.39 pp` (`z=4.81`)**, Terran **`+3.37 pp` (`z=8.26`)**, Zerg **`+1.76 pp` (`z=3.47`)**.
- **Best use:** Query every 30–60s to choose your target army composition (`GATEWAY_CORE` / `ROBO_SPLASH` / `TEMPLAR_STORM` / `SKYTOSS`, etc.) conditioned on scouted opponent style.

```python
from analysis.army_style_eval import recommend_army_style

l1 = recommend_army_style(
    snap=self_snap, time_sec=self.time, our_race="P", opp_race="T",
    current_style="GATEWAY_CORE", scout_opp_style="BIO_MEDIVAC",
)
# l1 -> {"target_style": "TEMPLAR_STORM", "v_fow": 0.56, "q_dv150": {...}}
```

### Layer 2: 5 Simultaneous Macro & Tempo Levers (`analysis/multilabel_macro.py`)
- **Artifact:** `analysis/multilabel_macro_director.joblib` (`1.1 MB`, `<1 ms`, `scout_age_sec` freshness gate, `180s` `UPGRADE` horizon, `FULL_ATTACK` supersedes `HARASS`)
- **Quality (5-fold DR-OPE, `55,620` decisions):** `HARASS` **`+2.71 pp` DR-ATE (`+1.03 pp` DR-OPE, `z=7.63`)**, `FULL_ATTACK` **`+2.65 pp` DR-ATE (`+0.53 pp` DR-OPE, `z=4.47`)**, `EXPAND` **`+1.65 pp` DR-ATE (`+0.86 pp` DR-OPE, `z=6.14`)**, `SCOUT` (`+0.45 pp` AI Arena DR-ATE, fires selectively at `8.2%` when `scout_age_sec >= 45s`).

```python
from analysis.multilabel_macro import recommend_simultaneous_levers

l2 = recommend_simultaneous_levers(
    snap=self_snap, time_sec=self.time, opp_race="T",
    scout_age_sec=last_scout_age_sec,
    key_spike_imminent_30s=1.0,  # Start moving out 20-30s before Stim/Blink/Charge finishes
    splash_unit_spike_60s=1.0,
)
# l2 -> {"active_levers": ["EXPAND", "HARASS"], "v_fow": 0.58, "levers": {...}}
```

*(Legacy 1-of-4 T-learner v3 policy remains available via `analysis/fow_macro_policy.py` — `q_gated +1.80 pp, z=9.07` with `attack_gate` + `expand_gate`.)*

---

## 3. Dense RL Reward Shaping (`analysis/shaping.py`)
- **Backed by:** Frozen omniscient `v5` (`0.9054` AI Arena AUC, `4.44e-16` player-swap antisymmetry).
- **Guarantee:** Ng–Harada–Russell (1999) potential-based shaping $F(s_t, s_{t+1}) = \gamma \Phi(s_{t+1}) - \Phi(s_t)$ preserves the optimal policy when paired with sparse terminal `+1 / -1` win/loss reward.
- **Best use:** Offline replay import / IQL training in `overmind/train/`.

```python
from analysis.shaping import compute_replay_shaping, shaping_reward

traj = compute_replay_shaping(
    "match.SC2Replay", our_pid=1, step_sec=15, gamma=0.99, mode="win_prob"
)
for tr in traj["transitions"]:
    # tr["t_sec"], tr["v_curr"], tr["shaping_reward"], tr["terminal_reward"], tr["total_reward"]
    ...
```
