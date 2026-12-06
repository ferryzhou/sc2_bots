# StarCraft II AI Bots

This repository contains StarCraft II Protoss bots built with Python, `python-sc2`, and `ares-sc2`, along with benchmarking, sparring, micro-arena, and replay-analysis tooling for [AI Arena](https://aiarena.net/).

## Active Bots

- **`phoenix/` — PhoenixBot (Protoss)**
  Built on `ares-sc2` with data-driven openings (`phoenix/protoss_builds.yml`), adaptive strategy/defense/production modules, and AI Arena ladder packaging (bot ID `772`). See [`phoenix/README.md`](phoenix/README.md) and [`phoenix/SCORECARD.md`](phoenix/SCORECARD.md).
- **`archon/` — ArchonBot (Protoss)**
  Modular Protoss bot on `ares-sc2` organized around a 5-pillar architecture (fog-of-war intel/scouting, threat assessment, economy/production allocation, battle evaluation, and isolated per-unit micro skills) with gated verification (`archon/verify.py`) and AI Arena ladder packaging (bot ID `1529`). See [`archon/DEVELOPMENT_NOTES.md`](archon/DEVELOPMENT_NOTES.md).

## Repository Layout

- `phoenix/` — PhoenixBot source, tests, builds, and results.
- `archon/` — ArchonBot source, skills, tests, benchmarks, replay evaluator, and `verify.py`.
- `harness/` — Local headless runners (`play_one.py`, `gauntlet.py`, `versus.py`, `measure_strength.py`, `field_measure.py`, `download_bots.py`, `ladder_replays.py`, `analyze_replays.py`). See [`harness/README.md`](harness/README.md).
- `sparring/` — Local sparring opponents reproducing common ladder styles (4-gate zealot, 12-pool, mass ling, 1-base stalker, cloaked banshee, void ray, tank-lib, macro builds) plus runners `vs_phoenix.py` and `vs_archon.py`. See [`sparring/README.md`](sparring/README.md).
- `micro_arena/` — Fast isolated micro benchmark scenarios for `archon/bot/skills/` (Archon Gate 2).
- `scripts/` — Environment setup (`setup_env.sh`), ladder zip builder (`create_ladder_zip.py`), AI Arena uploader (`upload_to_aiarena.py`), and match requester (`request_matches.py`).
- `analysis/` — Replay parsing and loss-investigation utilities (`sc2reader_analyzer.py`, `investigate.py`, `game_report.py`, `loss_analysis.py`, `principle_analyzer.py`, etc.).
- `bot_profiles/` — Scouting profiles of AI Arena ladder opponents. See [`OPPONENTS.md`](OPPONENTS.md).
- `results/` — Opponent manifests, blocklists, and replay manifest.
- `PRINCIPLES.md`, `STRATEGY.md`, `COMBAT.md`, `INFORMATION.md`, `OPPONENTS.md`, `RULES.md` — Strategy and combat reference notes.

## Quick Start

### Environment Setup

```bash
bash scripts/setup_env.sh
```

Or manually install `python-sc2` / `ares-sc2` (and `sc2reader`, `matplotlib`, `numpy` for replay analysis) into a Python 3.12 virtual environment.

### Running Tests & Verification

```bash
# Unit tests
pytest phoenix/tests archon/tests

# ArchonBot gated verification
python archon/verify.py --gate 1
python archon/verify.py --gate 2
python archon/verify.py --gate 3 --suite smoke
```

### Running Local Matches & Benchmarks

```bash
# Single local game
python phoenix/run.py
python archon/run.py

# Sparring matches
python sparring/vs_phoenix.py
python sparring/vs_archon.py

# Downloaded AI Arena opponents
python harness/versus.py --bot archon --opponent MicroMachine --games 2
python harness/measure_strength.py --bot phoenix --games 2 --concurrency 3
```

### Packaging & Uploading to AI Arena

```bash
python scripts/create_ladder_zip.py --bot phoenix
python scripts/create_ladder_zip.py --bot archon

AIARENA_API_TOKEN=... python scripts/upload_to_aiarena.py --bot phoenix --bot-id 772
AIARENA_API_TOKEN=... python scripts/upload_to_aiarena.py --bot archon --bot-id 1529
```

### Replay Analysis

```bash
python analysis/sc2reader_analyzer.py path/to/replay.SC2Replay
```

## License

MIT License. See [`LICENSE`](LICENSE).
