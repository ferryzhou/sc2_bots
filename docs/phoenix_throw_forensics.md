# PhoenixBot (`bot-id 772` / `lishimin`) — Live Ladder Throw Forensics Handoff

> **Live build audited:** `phoenix-iter56` (`27730a9`), last 25 AI Arena ranked games: **`15W–10L (60.0% WR)`** (`PvT 8W–1L 89%`, `PvZ 4W–3L 57%`, `PvP 3W–6L 33%`).
> **Purpose:** Actionable handoff for a dedicated `phoenix/` bot-dev conversation (per `AGENTS.md`: isolate macro/tech-gating PRs from combat/defense PRs and A/B-gate against `27730a9` via `scripts/ab_gate.py`).

---

## 1. The 3 Major Throws (`peak win_prob >= 68%`)

All 3 macro throws share the exact same signature: **PhoenixBot's `tech_val` crosses above its `army_val`** right inside the collapse window while lean opponents scale army and run over it.

1. **vs Blinkstep (`PvP`, `aa_5201297`, Peak `98% @ 13:00` → Loss `20:49`):** Up `78` vs `55` workers, `4` vs `2` bases, `3425v` vs `2650v` army. Built **3 Robo + Bay + TA + Twilight + Forge + 9 Gates + 5 HT**, ballooning `tech_val 2150 → 3450` (vs enemy `1950`) while army bled `3425 → 1050` trickling into Blinkstep's 14 Blink Stalkers + 3 Immortals + 4 Shield Batteries.
2. **vs Blinkstep (`PvP`, `aa_5193588`, Peak `74% @ 7:30` → Loss `16:38`):** Even `3/3` bases, ahead in workers (`62` vs `59`). Built **2 Robo + Twilight + TA + 7 Gates** (`tech_val 2700` vs lean `1700` on `4G + 1R + 3SB`). Took a `0.86x` fight inside main/nat (`-3525v` vs `-800v`, `0.23` trade).
3. **vs LoveBuzz (`PvT`, `aa_5200429`, Peak `68% @ 6:00` → Loss `18:55`):** Up `45` vs `40` workers and `2.6x` army (`1675v` vs `650v`). Simultaneously queued **2 Robo + Bay + Twilight + TA + 2 Forge + 6 Gates** (`tech_val 1150 → 3050`), freezing army at `~1.7k` for 2.5 minutes. `Charge` didn't finish until **`13:24`** (0 Zealots at `9:30` vs 13 Marauders + 14 Marines).

---

## 2. Exact Root Causes in `phoenix/bot/`

1. **Simultaneous Multi-Tech Sprawl (`phoenix/bot/macro.py:615-755`, `940-953`):**
   - `_plan_primary_tech_branch` (`RoboticsBay` enabled at `4:30` vs Terran by `strategy.py:262-290`) and `_plan_scaling_and_late_tech` (`2nd/3rd RoboticsFacility`, `TwilightCouncil`, `TemplarArchive` firing unconditionally at `390s` on `26` army supply, plus `2nd Forge` at `360s` on `24` army supply) all fire in parallel with no tech-budget cap.
2. **Blink-First Lockout Delays `Charge` & All Zealots (`phoenix/bot/production.py:634-676`, `consts.py:15-23, 173-182`):**
   - `UpgradeId.BLINKTECH` is in `DESIRED_UPGRADES`, allowing `UpgradeController` to snipe Blink before `_next_twilight_upgrade` chooses Charge. Every pre-Charge comp (`ARMY_COMP`, `IMMORTAL_COMP`, `COLOSSUS_COMP`, `MIXED_ROBO_COMP`, `LATE_COMP`) has **0% Zealots**—so in **9/9** macro losses, `Charge` finished at `10:33–13:24`.
3. **HT Priority-0 Gas Drain & Front Shield Battery Gap (`phoenix/bot/macro.py:975-997, 1068-1154`):**
   - `_build_gateway_spawn_comp` injects `24%` `HighTemplar` at **priority 0** ahead of Stalkers/Zealots once `TemplarArchive` finishes and `free_g >= 200`.
   - Front-Nexus Shield Batteries (`macro.py:1068-1094`) only trigger on `two_base_hold`, and `ProtossStaticDefence` (`macro.py:1145`) is disabled whenever `self._home_threat()` is true.

---

## 3. Recommended Isolated PRs (Per `AGENTS.md`)

- **PR 1 (Macro / Tech-Gating):** Gate `TemplarArchive` behind `army_supply >= 52.0` (unless `enemy_archons >= 2 or enemy_mutas >= 5`) and cap simultaneous non-Gateway tech buildings in progress to `<= 1` when `army_supply < 48.0`; gate `HT` priority-0 injection behind `army_supply >= 44.0` and `free_g >= 350`.
- **PR 2 (Twilight Priority):** Remove `BLINKTECH` from `DESIRED_UPGRADES` (let `_next_twilight_upgrade` drive Twilight exclusively) and default to `Charge`-first in PvT on 2+ bases when `air_sup < 12.0`.
- **PR 3 (Defensive Static Defense):** Allow 1–2 front-Nexus Shield Batteries on 3+ bases even while `self._home_threat()` is active.
