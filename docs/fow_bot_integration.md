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

## 2. Live Fog-of-War Macro Policy (`analysis/fow_macro_policy.py`)
- **Artifact:** `analysis/fow_macro_q.joblib` (`220 KB`, `<1 ms` per call, `120s` horizon + power-spike timings)
- **Quality (5-fold DR-OPE):** `q_gated` **`+1.19 ± 0.26 pp` (`z = 4.56`)** overall, **`+1.22 pp` (`z = 3.56`)** on AI Arena; `q_macro_only` (`0%` attack, safest) **`+0.86 ± 0.25 pp` (`z = 3.43`)**.
- **Best use:** Query every 15–30s as a **high-level macro advisor** (pair `ATTACK` with your bot's tactical combat-sim, or use `rec["macro_only_action"]` strictly for `EXPAND` vs `ADD_TECH` vs `BUILD_ARMY`).

```python
from analysis.fow_macro_policy import recommend_macro_action

rec = recommend_macro_action(
    snap=self_snap,
    time_sec=self.time,
    opp_race="Z",
    key_spike_just_finished_60s=1.0,  # Stim / Blink / Charge / +1 finished <=60s ago
    key_spike_imminent_30s=0.0,       # Key upgrade <=30s from completing (pre-moveout!)
    splash_unit_spike_60s=1.0,        # Fresh Colossus / Tank / Medivac / Lurker / Muta
    use_attack_gate=True,             # Gates ATTACK behind army_val >= 1500 & v_fow >= 0.45
)
# rec -> {"action": "ATTACK", "macro_only_action": "EXPAND", "v_fow": 0.61, ...}
```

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
