# Repository Agent Guidelines (`sc2_bots`)

This file defines mandatory repo-level guardrails for all coding agents working in `ferryzhou/sc2_bots`.

## 1. Repository Layout & Bot Isolation
- `phoenix/` — PhoenixBot (AI Arena `bot-id 772`)
- `archon/` — ArchonBot (AI Arena `bot-id 1529`)
- `overmind/` — Overmind (Zerg RL/policy bot)
- `analysis/` — Result-blind SC2 replay feature extractor, win-probability models (`v5`), and 4-pillar benchmark suite
- `scripts/` & `harness/` — A/B gating, packaging, AI Arena upload/canary/monitoring, and local match runners

**Isolation rule:** Never modify another bot's directory (e.g., do not touch `phoenix/` during an `archon/` iteration, or vice versa) unless the user explicitly asks.

## 2. Anti-Regression Release Guardrails (Mandatory)
Full runbook: [`.agents/skills/aiarena-release/SKILL.md`](.agents/skills/aiarena-release/SKILL.md).

1. **Never overfit a race-wide default opening to one opponent.** Keep macro-safe defaults (e.g., `SafeExpandTerran`) and handle opponent-specific rushes or cheeses via scouting reactions.
2. **Separate combat-micro PRs from opening/macro PRs.** Keep pure micro changes separate from build-order, production, or expansion-reserve changes so regressions can be isolated cleanly.
3. **Always A/B-gate before uploading.** Run unit/invariant tests (`pytest <bot>/tests/test_invariants.py` or `<bot>/tests/`) and `scripts/ab_gate.py` against the last proven good live SHA in `<bot>/results/uploads.jsonl` (never against an unverified or regressed commit). Only upload on `GATE PASS` (`candidate_wins >= baseline_wins` and `0` W→L regressions).
4. **Monitor live uploads and roll back fast.** Track post-upload performance with `scripts/ladder_timeline.py`. If it flags `ROLLBACK ALERT` (`< 35%` WR or `<= -20` Elo over `>= 10` ranked games), immediately package and upload the previous proven SHA from `<bot>/results/uploads.jsonl` from a clean detached `git worktree`, then sync `main` via a revert PR.

## 3. Code & Analyzer Invariants
- **PhoenixBot budgets:** Keep all `phoenix/bot/*.py` methods `<= 125` lines and define all `self._*` attributes in `PhoenixBot.__init__`.
- **Replay analyzer (`analysis/`):** Full runbook: [`.agents/skills/sc2-replay-analysis/SKILL.md`](.agents/skills/sc2-replay-analysis/SKILL.md).
  - Every feature added to `FEATURE_KEYS` in `analysis/replay_features.py` must be strictly result-blind (using only events `<= cutoff`), exact-antisymmetric under P1↔P2 swap, and mapped in `FEATURE_PILLARS` in `analysis/win_prob_model.py`.
  - Before merging `analysis/` changes, run `pytest analysis/tests/test_analyzer_invariants.py` and `analysis/benchmark_analyzer.py`, verifying player-swap antisymmetry `max_err < 1e-9`, synthetic fault-injection recall `20/20`, and `0` `NOISY`/`INVERTED` flags.
  - Keep `analysis/win_prob_weights.json` and `analysis/win_prob_gbdt.joblib` trained on online-only replays (AI Arena + Human Pro; zero Blizzard A.I. or local practice games).

## 4. Git & Security Hygiene
- Develop on feature branches and merge to `main` via pull request. Never force-push `main`.
- Never commit raw `.SC2Replay` binaries, ladder `.zip` archives, or API tokens/secrets. Use environment variables (`AIARENA_API_TOKEN`) for all AI Arena CLI scripts.
