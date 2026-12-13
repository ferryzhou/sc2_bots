# Strength report: overmind

- run started: 2026-12-13T15:04:06  (10 games, 6/12 opponents)
- **decisive record: 3-1-0 (75% of W+L)**
- opponent errors (crashes, not counted): 6
- **Elo estimate: ~1784** (MLE over 4 games vs ranked opponents)

## By opponent race

- vs P: 2/2
- vs Z: 1/1
- vs R: 0/1

## Per opponent

| result | opponent | elo | race | wall | replay |
|---|---|---|---|---|---|
| E | who | 1855 | R | 173s |  |
| L | who | 1855 | R | 290s | OvermindBot_vs_who_IncorporealAIE_v4_Defeat_152414.SC2Replay |
| **W** | mini-puck | 1580 | P | 194s | OvermindBot_vs_mini-puck_PersephoneAIE_v4_Victory_150706.SC2Replay |
| E | GenesisLotus | 1547 | P | 260s |  |
| **W** | CryptBotRevival | 1437 | P | 170s | OvermindBot_vs_CryptBotRevival_IncorporealAIE_v4_Victory_151021.SC2Replay |
| E | PrimordialOrigin | 1357 | P | 432s |  |
| E | PrimordialOrigin | 1357 | P | 604s |  |
| E | monsterbot | 1226 | Z | 462s |  |
| E | monsterbot | 1226 | Z | 642s |  |
| **W** | monsterbot | 1226 | Z | 268s | OvermindBot_vs_monsterbot_PersephoneAIE_v4_Victory_154314.SC2Replay |

## Loss replays (feed to analysis/sc2reader_analyzer.py)

- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_who_IncorporealAIE_v4_Defeat_152414.SC2Replay

## Opponent errors

- who: n
    await ai.on_step(iteration)
  File "/home/antigravity/ferryzhou/sc2_bots/overmind/bot/main.py", line 79, in on_ste
- PrimordialOrigin: opponent exited at launch (rc=None): PROTOSS_A
- PrimordialOrigin: opponent exited at launch (rc=None): PROTOSS_
- monsterbot: opponent crashed in-game (rc=None): WARNING:WickedZergBot:SLOW FRAME: 47.80ms (target: 45ms)
- monsterbot: opponent crashed in-game (rc=None): INFO:StrategyManagerV2:[751s] DEFENSE MODE AUTO-EXIT: No major attack for 120s, retu
- GenesisLotus: opponent exited at launch (rc=-11): Entered displayExpansions @/__w/GenesisLotusSC2/GenesisLotusSC2/src/auxiliary/hfree(
