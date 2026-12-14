# Strength report: overmind

- run started: 2026-12-13T15:04:06  (26 games, 10/56 opponents)
- **decisive record: 9-10-0 (47% of W+L)**
- opponent errors (crashes, not counted): 7
- **Elo estimate: ~1536** (MLE over 19 games vs ranked opponents)

## By opponent race

- vs P: 2/2
- vs T: 1/7
- vs Z: 5/8
- vs R: 1/2

## Per opponent

| result | opponent | elo | race | wall | replay |
|---|---|---|---|---|---|
| E | who | 2044 | R | 173s |  |
| L | who | 2044 | R | 290s | OvermindBot_vs_who_IncorporealAIE_v4_Defeat_152414.SC2Replay |
| **W** | Krillin | 1600 | Z | 124s | OvermindBot_vs_Krillin_PylonAIE_v4_Victory_214646.SC2Replay |
| L | Krillin | 1600 | Z | 152s | OvermindBot_vs_Krillin_PylonAIE_v4_Defeat_220033.SC2Replay |
| **W** | Krillin | 1600 | Z | 220s | OvermindBot_vs_Krillin_PersephoneAIE_v4_Victory_215920.SC2Replay |
| **W** | Krillin | 1600 | Z | 118s | OvermindBot_vs_Krillin_PylonAIE_v4_Victory_220259.SC2Replay |
| L | Krillin | 1600 | Z | 96s | OvermindBot_vs_Krillin_PylonAIE_v4_Defeat_233606.SC2Replay |
| L | Krillin | 1600 | Z | 84s | OvermindBot_vs_Krillin_PylonAIE_v4_Defeat_233903.SC2Replay |
| **W** | Krillin | 1600 | Z | 154s | OvermindBot_vs_Krillin_PylonAIE_v4_Victory_234048.SC2Replay |
| **W** | mini-puck | 1590 | P | 194s | OvermindBot_vs_mini-puck_PersephoneAIE_v4_Victory_150706.SC2Replay |
| L | Stockfish | 1571 | T | 240s | OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_214125.SC2Replay |
| L | Stockfish | 1571 | T | 274s | OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_215025.SC2Replay |
| L | Stockfish | 1571 | T | 258s | OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_215500.SC2Replay |
| L | Stockfish | 1571 | T | 289s | OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_232604.SC2Replay |
| L | Stockfish | 1571 | T | 320s | OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_233049.SC2Replay |
| L | Stockfish | 1571 | T | 273s | OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_235559.SC2Replay |
| E | Stockfish | 1571 | T | 394s |  |
| E | GenesisLotus | 1513 | P | 260s |  |
| **W** | CompetitiveBotTest | 1482 | T | 72s | OvermindBot_vs_CompetitiveBotTest_PersephoneAIE_v4_Victory_214522.SC2Replay |
| E | PrimordialOrigin | 1357 | P | 432s |  |
| E | PrimordialOrigin | 1357 | P | 604s |  |
| **W** | Chance | 1290 | R | 75s | OvermindBot_vs_Chance_PersephoneAIE_v4_Victory_214851.SC2Replay |
| **W** | CryptBotRevival | 1226 | P | 170s | OvermindBot_vs_CryptBotRevival_IncorporealAIE_v4_Victory_151021.SC2Replay |
| E | monsterbot | - | Z | 462s |  |
| E | monsterbot | - | Z | 642s |  |
| **W** | monsterbot | - | Z | 268s | OvermindBot_vs_monsterbot_PersephoneAIE_v4_Victory_154314.SC2Replay |

## Loss replays (feed to analysis/sc2reader_analyzer.py)

- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_who_IncorporealAIE_v4_Defeat_152414.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_214125.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_215025.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_215500.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Krillin_PylonAIE_v4_Defeat_220033.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_232604.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_233049.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Krillin_PylonAIE_v4_Defeat_233606.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Krillin_PylonAIE_v4_Defeat_233903.SC2Replay
- /home/antigravity/ferryzhou/sc2_bots/overmind/replays/versus/OvermindBot_vs_Stockfish_PylonAIE_v4_Defeat_235559.SC2Replay

## Opponent errors

- who: n
    await ai.on_step(iteration)
  File "/home/antigravity/ferryzhou/sc2_bots/overmind/bot/main.py", line 79, in on_ste
- PrimordialOrigin: opponent exited at launch (rc=None): PROTOSS_A
- PrimordialOrigin: opponent exited at launch (rc=None): PROTOSS_
- monsterbot: opponent crashed in-game (rc=None): WARNING:WickedZergBot:SLOW FRAME: 47.80ms (target: 45ms)
- monsterbot: opponent crashed in-game (rc=None): INFO:StrategyManagerV2:[751s] DEFENSE MODE AUTO-EXIT: No major attack for 120s, retu
- GenesisLotus: opponent exited at launch (rc=-11): Entered displayExpansions @/__w/GenesisLotusSC2/GenesisLotusSC2/src/auxiliary/hfree(
- Stockfish: opponent crashed in-game (rc=None): 2026-12-14 00:07:42.264 | 18:34   34ms   28M  549G  26/102U [EnemyArmyPredicter] Pre
