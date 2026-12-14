"""Automated seed-data collector, offline IQL trainer, and SPRT weight gate.

Supports both real downloadable AI Arena opponents (via `harness/versus.py`)
and built-in SC2 AI fallback (`overmind/run.py`).

Usage:
    # 1. Collect trajectories against real AI Arena bots
    python -m overmind.harness.collect_and_train collect \
        --opponents monsterbot,CryptBotRevival,mini-puck,who --games 4 --epsilon 0.12

    # 2. Train candidate Twin-Q IQL + calibrated CombatEvaluator weights
    python -m overmind.harness.collect_and_train train --epochs 60 --version iql_v4

    # 3. SPRT-gate candidate weights vs live baseline on paired Arena opponents
    python -m overmind.harness.collect_and_train sprt \
        --opponents monsterbot,CryptBotRevival,mini-puck,who --max-pairs 8
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from overmind.harness.sprt_gate import sprt_evaluate
from overmind.train.dataset import load_combat_dataset, load_macro_dataset, mix_rehearsal
from overmind.train.train_combat import (
    eval_saved_combat_brier,
    save_combat_evaluator,
    train_combat_evaluator,
)
from overmind.train.train_iql import save_macro_policy, train_iql

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
OVERMIND_DIR = REPO_ROOT / "overmind"
DATA_DIR = OVERMIND_DIR / "data" / "trajectories"
MODELS_DIR = OVERMIND_DIR / "models"
CANDIDATE_DIR = OVERMIND_DIR / "data" / "candidates"

PERSONAS = ("macro_roach_hydra", "ling_bane_aggro", "greedy_macro", "safe_defensive")
RACES = ("protoss", "terran", "zerg")
DEFAULT_MAPS = ("PylonAIE_v4", "PersephoneAIE_v4", "LeyLinesAIE_v3", "IncorporealAIE_v4")


def _parse_match_result(out: str) -> str:
    for line in reversed(out.splitlines()):
        if "Victory" in line and (line.startswith("Result:") or line.startswith("[1/1]")):
            return "Victory"
        if "Defeat" in line and (line.startswith("Result:") or line.startswith("[1/1]")):
            return "Defeat"
        if "Tie" in line and (line.startswith("Result:") or line.startswith("[1/1]")):
            return "Tie"
    return "Error"


def _run_one_match(
    python_bin: str,
    map_name: str,
    race: str,
    difficulty: str,
    env_overrides: dict[str, str],
    opponent: Optional[str] = None,
    timeout: int = 360,
) -> str:
    env = os.environ.copy()
    env.setdefault("SC2PATH", str(Path.home() / "StarCraftII"))
    env.setdefault("LADDER_PYTHON", python_bin)
    env.setdefault("OVERMIND_GAME_STEP", "4")
    env.update(env_overrides)

    if opponent:
        cmd = [
            python_bin,
            str(REPO_ROOT / "harness" / "versus.py"),
            "--bot",
            "overmind",
            "--opponent",
            opponent,
            "--map",
            map_name,
            "--games",
            "1",
            "--timeout",
            str(timeout),
        ]
    else:
        cmd = [
            python_bin,
            str(OVERMIND_DIR / "run.py"),
            "--map",
            map_name,
            "--race",
            race,
            "--difficulty",
            difficulty,
        ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout + 30,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(["pkill", "-x", "SC2_x64"], capture_output=True)
        return "Timeout"
    return _parse_match_result(proc.stdout + "\n" + proc.stderr)


def cmd_collect(args: argparse.Namespace) -> int:
    opponents = [o.strip() for o in args.opponents.split(",") if o.strip()] if args.opponents else []
    wins = losses = errors = 0
    for i in range(args.games):
        persona = PERSONAS[i % len(PERSONAS)]
        race = RACES[i % len(RACES)]
        map_name = DEFAULT_MAPS[i % len(DEFAULT_MAPS)]
        opp = opponents[i % len(opponents)] if opponents else None
        env = {
            "OVERMIND_PERSONA": persona,
            "OVERMIND_EPSILON": str(args.epsilon),
            "OVERMIND_LOG_TRAJECTORIES": "1",
        }
        if args.scripted_only:
            env["OVERMIND_MACRO_MODEL"] = "none"
            env["OVERMIND_COMBAT_MODEL"] = "none"
        res = _run_one_match(args.python, map_name, race, args.difficulty, env, opponent=opp)
        if res == "Victory":
            wins += 1
        elif res == "Defeat":
            losses += 1
        else:
            errors += 1
        target_lbl = opp if opp else f"{race} ({args.difficulty})"
        print(
            f"[{i + 1}/{args.games}] {persona} vs {target_lbl} on {map_name} -> {res}",
            flush=True,
        )
    print(f"Collection complete: {wins}W-{losses}L-{errors}E (dir={DATA_DIR})", flush=True)
    return 0


def cmd_train(args: argparse.Namespace) -> int:
    CANDIDATE_DIR.mkdir(parents=True, exist_ok=True)
    init_weights: Optional[Path] = None
    boot_ds = None
    pretrain_dir = Path(args.pretrain_dir) if args.pretrain_dir else (OVERMIND_DIR / "data" / "bootstrap_trajectories")
    if pretrain_dir.is_dir() and any(pretrain_dir.glob("*.jsonl")):
        boot_ds = load_macro_dataset(pretrain_dir)
        if boot_ds.num_games > 0:
            b_actor, b_v, bm = train_iql(boot_ds, epochs=max(30, args.epochs // 2), hidden=args.hidden)
            init_weights = CANDIDATE_DIR / "macro_policy_pretrained.npz"
            save_macro_policy(init_weights, b_actor, b_v, version=f"{args.version}_pretrain")
            print(
                f"Stage 1 Pretrain on {boot_ds.num_games} bootstrap games "
                f"(train={bm.num_samples}, val={bm.val_samples}, best_ep={bm.best_epoch}): "
                f"val_v={bm.val_v_loss:.4f} val_actor={bm.val_actor_loss:.4f}",
                flush=True,
            )

    macro_ds = load_macro_dataset(DATA_DIR)
    if macro_ds.num_games == 0:
        raise SystemExit(f"No trajectory files in {DATA_DIR} — run `collect` first.")

    live_games = macro_ds.num_games
    if boot_ds is not None and boot_ds.num_games > 0:
        macro_ds = mix_rehearsal(macro_ds, boot_ds, rehearsal_frac=0.35, seed=42)

    ft_lr = 1e-3 if init_weights is not None else 3e-3
    anchor_lam = 0.02 if init_weights is not None else 0.0
    actor, v_net, m = train_iql(
        macro_ds,
        epochs=args.epochs,
        hidden=args.hidden,
        lr=ft_lr,
        init_weights=init_weights,
        anchor_lambda=anchor_lam,
    )
    cand_macro = CANDIDATE_DIR / "macro_policy.npz"
    save_macro_policy(cand_macro, actor, v_net, version=args.version)
    print(
        f"Stage 2 Fine-Tune Twin-Q IQL on {live_games} live + {macro_ds.num_games - live_games} rehearsal games "
        f"(train={m.num_samples}, val={m.val_samples}, best_ep={m.best_epoch}, anchor={anchor_lam}): "
        f"train_v={m.v_loss:.4f} train_q={m.q_loss:.4f} "
        f"val_v={m.val_v_loss:.4f} val_actor={m.val_actor_loss:.4f}",
        flush=True,
    )

    combat_ds = load_combat_dataset(DATA_DIR)
    cand_combat_brier: Optional[float] = None
    if len(combat_ds.labels) > 0:
        c_net, cm = train_combat_evaluator(combat_ds, epochs=args.epochs, hidden=32)
        cand_combat = CANDIDATE_DIR / "combat_eval.npz"
        save_combat_evaluator(cand_combat, c_net, version=f"{args.version}_combat")
        cand_combat_brier = cm.val_brier
        print(
            f"CombatEvaluator trained on {combat_ds.num_games} games (train={cm.num_samples}, "
            f"val={cm.val_samples}, best_ep={cm.best_epoch}): val_bce={cm.val_bce:.4f} "
            f"val_brier={cm.val_brier:.4f} val_acc={cm.val_accuracy:.1%}"
        )

    if args.promote:
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cand_macro, MODELS_DIR / "macro_policy.npz")
        existing_combat = MODELS_DIR / "combat_eval.npz"
        cand_combat_path = CANDIDATE_DIR / "combat_eval.npz"
        if cand_combat_path.is_file() and cand_combat_brier is not None:
            if existing_combat.is_file():
                base_brier = eval_saved_combat_brier(existing_combat, combat_ds)
                if cand_combat_brier <= base_brier + 1e-4:
                    shutil.copy2(cand_combat_path, existing_combat)
                    print(
                        f"Promoted macro_policy + combat_eval (val_brier {base_brier:.4f} -> {cand_combat_brier:.4f})"
                    )
                else:
                    print(
                        f"Promoted macro_policy; KEPT existing combat_eval "
                        f"(cand val_brier {cand_combat_brier:.4f} > base {base_brier:.4f})"
                    )
            else:
                shutil.copy2(cand_combat_path, existing_combat)
                print(f"Promoted candidate weights to {MODELS_DIR}")
        else:
            print(f"Promoted macro_policy to {MODELS_DIR}")
    return 0


def cmd_sprt(args: argparse.Namespace) -> int:
    cand_macro = CANDIDATE_DIR / "macro_policy.npz"
    cand_combat = CANDIDATE_DIR / "combat_eval.npz"
    if not cand_macro.is_file():
        raise SystemExit(f"Missing candidate {cand_macro} — run `train` first.")

    base_macro = str(MODELS_DIR / "macro_policy.npz") if (MODELS_DIR / "macro_policy.npz").is_file() else "none"
    base_combat = str(MODELS_DIR / "combat_eval.npz") if (MODELS_DIR / "combat_eval.npz").is_file() else "none"
    opponents = [o.strip() for o in args.opponents.split(",") if o.strip()] if args.opponents else []

    wins = draws = losses = 0
    for i in range(args.max_pairs):
        race = RACES[i % len(RACES)]
        map_name = DEFAULT_MAPS[i % len(DEFAULT_MAPS)]
        opp = opponents[i % len(opponents)] if opponents else None

        base_res = _run_one_match(
            args.python,
            map_name,
            race,
            args.difficulty,
            {
                "OVERMIND_MACRO_MODEL": base_macro,
                "OVERMIND_COMBAT_MODEL": base_combat,
                "OVERMIND_LOG_TRAJECTORIES": "0",
            },
            opponent=opp,
        )
        cand_res = _run_one_match(
            args.python,
            map_name,
            race,
            args.difficulty,
            {
                "OVERMIND_MACRO_MODEL": str(cand_macro),
                "OVERMIND_COMBAT_MODEL": str(cand_combat) if cand_combat.is_file() else base_combat,
                "OVERMIND_LOG_TRAJECTORIES": "1",
            },
            opponent=opp,
        )

        # Skip pair if opponent crashed on both or either timed out
        if base_res not in ("Victory", "Defeat", "Tie") or cand_res not in ("Victory", "Defeat", "Tie"):
            print(
                f"Pair {i + 1}/{args.max_pairs} ({opp or race} on {map_name}): "
                f"skipped (base={base_res}, cand={cand_res})",
                flush=True,
            )
            continue

        score_map = {"Victory": 1, "Tie": 0, "Defeat": -1}
        diff = score_map[cand_res] - score_map[base_res]
        if diff > 0:
            wins += 1
        elif diff < 0:
            losses += 1
        else:
            draws += 1

        res = sprt_evaluate(wins, draws, losses, elo0=0.0, elo1=args.elo1)
        print(
            f"Pair {i + 1}/{args.max_pairs} ({opp or race} on {map_name}): "
            f"base={base_res} cand={cand_res} | SPRT {wins}W-{draws}D-{losses}L "
            f"LLR={res.llr:.2f} [{res.lower_bound:.2f}, {res.upper_bound:.2f}] -> {res.decision}",
            flush=True,
        )
        if res.decision in ("ACCEPT_H1", "REJECT_H0"):
            break

    final = sprt_evaluate(wins, draws, losses, elo0=0.0, elo1=args.elo1)
    promote = final.decision == "ACCEPT_H1" or (
        args.promote_nonregressing and final.decision != "REJECT_H0" and wins >= losses
    )
    if promote:
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cand_macro, MODELS_DIR / "macro_policy.npz")
        if cand_combat.is_file():
            shutil.copy2(cand_combat, MODELS_DIR / "combat_eval.npz")
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        print(f"[{stamp}] PROMOTED candidate weights to {MODELS_DIR} ({final.decision})", flush=True)
        return 0

    print(f"REJECTED candidate weights ({final.decision})", flush=True)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="OvermindBot offline-RL data/train/SPRT runner")
    parser.add_argument("--python", default=sys.executable)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_col = sub.add_parser("collect", help="Collect seed/on-policy trajectories")
    p_col.add_argument("--games", type=int, default=6)
    p_col.add_argument("--opponents", default="", help="Comma-separated downloaded AI Arena bots (uses harness/versus.py)")
    p_col.add_argument("--difficulty", default="Hard")
    p_col.add_argument("--epsilon", type=float, default=0.12)
    p_col.add_argument("--scripted-only", action="store_true")

    p_tr = sub.add_parser("train", help="Train candidate Twin-Q IQL + CombatEvaluator weights")
    p_tr.add_argument("--epochs", type=int, default=60)
    p_tr.add_argument("--hidden", type=int, default=64)
    p_tr.add_argument("--version", default="iql_v4")
    p_tr.add_argument("--pretrain-dir", default="", help="Optional bootstrap trajectories dir for Stage 1 pretraining")
    p_tr.add_argument("--promote", action="store_true")

    p_sp = sub.add_parser("sprt", help="SPRT-gate candidate weights vs baseline")
    p_sp.add_argument("--max-pairs", type=int, default=8)
    p_sp.add_argument("--opponents", default="", help="Comma-separated downloaded AI Arena bots (uses harness/versus.py)")
    p_sp.add_argument("--difficulty", default="Hard")
    p_sp.add_argument("--elo1", type=float, default=35.0)
    p_sp.add_argument("--promote-nonregressing", action="store_true")

    args = parser.parse_args()
    if args.cmd == "collect":
        return cmd_collect(args)
    if args.cmd == "train":
        return cmd_train(args)
    return cmd_sprt(args)


if __name__ == "__main__":
    raise SystemExit(main())
