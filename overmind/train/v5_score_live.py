"""Score OvermindBot live trajectories with the frozen v5 win-prob critic for Path C online RL.

Matches each live trajectory JSONL in `overmind/data/trajectories/` to its saved
`.SC2Replay` in `overmind/replays/versus/`, computes Ng-style potential-based
shaping rewards via `analysis/shaping.py`, and assigns per-step actor weights
(`step_w`) based on v5 win-probability gain `dv = V(s_{t+1}) - V(s_t)`:

  - `dv > +0.015`  -> `step_w = 2.0`  (positive-EV transition: strongly reinforce)
  - `-0.005 <= dv` -> `step_w = 0.6`  (neutral macro step)
  - `dv < -0.005`  -> `step_w = 0.0`  (mistake/throw: zero actor weight, critic still learns)

Usage:
    /home/antigravity/venv/bin/python -m overmind.train.v5_score_live
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

from analysis import replay_features as rf, shaping as sh, win_prob_model as wpm


def _match_replay(traj_path: Path, game: dict, replays: list[tuple[float, str, Path]]) -> Optional[Path]:
    """Match a trajectory JSONL to its corresponding versus .SC2Replay by timestamp + result."""
    try:
        traj_ts = float(traj_path.stem.split("_")[0])
    except ValueError:
        traj_ts = traj_path.stat().st_mtime
    res_str = str(game.get("result", ""))
    want = "Victory" if "Victory" in res_str else ("Defeat" if "Defeat" in res_str else "")
    best: Optional[tuple[float, Path]] = None
    for mtime, rname, rpath in replays:
        if want and want not in rname:
            continue
        # Trajectory is written at game end (or started at traj_ts); replay mtime is at game end
        diff = abs(mtime - traj_ts)
        if diff <= 600.0 and (best is None or diff < best[0]):
            best = (diff, rpath)
    return best[1] if best is not None else None


def score_trajectory_file(traj_path: Path, replay_path: Path) -> tuple[int, int, float]:
    """Enrich one live trajectory JSONL in-place with v5 shaping rewards & positive-dV step_w."""
    lines = [ln for ln in traj_path.read_text().splitlines() if ln.strip()]
    if not lines:
        return 0, 0, 0.0
    game = json.loads(lines[0])
    steps = game.get("steps", [])
    if len(steps) < 2:
        return 0, 0, 0.0

    ev = rf.load_replay_events(replay_path)
    our_pid = next((pid for pid, info in ev["players"].items() if info.get("race") == "Z"), 1)
    won = "Victory" in str(game.get("result", ""))

    # Vectorized v5 win-prob scoring across all step timestamps
    pair_diffs, our_pids, contexts, eval_idx = [], [], [], []
    for i, st in enumerate(steps):
        t_sec = int(round(float(st.get("t", st["s"][0] * 1200.0))))
        if t_sec >= 60:
            pair = rf.extract_pair_at(ev, min(t_sec, int(ev["length"])))
            pair_diffs.append(pair["diff"])
            our_pids.append(our_pid)
            contexts.append(pair.get("context", {}))
            eval_idx.append(i)

    probs = [0.5] * len(steps)
    if eval_idx:
        preds = wpm.predict_win_prob_batch(pair_diffs, our_pids, contexts)
        for i, pv in zip(eval_idx, preds):
            probs[i] = float(pv)

    # Mean execution quality score at 3m / 5m / 8m
    eqs = []
    for t_ck in (180, 300, 480):
        if t_ck <= ev["length"]:
            s_ck = rf.extract_pair_at(ev, t_ck)[f"p{our_pid}"]
            eqs.append(rf.execution_quality_score(s_ck, t_ck))
    if eqs:
        game["eq_score"] = round(sum(eqs) / len(eqs), 2)

    pos_steps = 0
    zero_steps = 0
    for i, st in enumerate(steps):
        is_last = i == len(steps) - 1 or bool(st.get("done"))
        v_curr = probs[i]
        v_next = probs[i + 1] if i + 1 < len(probs) else (1.0 if won else 0.0)
        res = sh.shaping_reward(
            v_curr,
            v_next,
            gamma=0.97,
            scale=0.5,
            mode="win_prob",
            terminal=is_last,
            won=won if is_last else None,
            terminal_weight=1.0,
        )
        st["r"] = round(float(res["total_reward"] if is_last else res["shaping_reward"]), 5)
        st["v_est"] = round(float(v_curr), 4)
        dv = v_next - v_curr
        if dv > 0.015:
            st["step_w"] = 2.0
            pos_steps += 1
        elif dv >= -0.005:
            st["step_w"] = 0.6
        else:
            st["step_w"] = 0.0
            zero_steps += 1

    game["v5_scored"] = True
    game["matched_replay"] = replay_path.name
    traj_path.write_text(json.dumps(game) + "\n")
    return pos_steps, zero_steps, float(game.get("eq_score", 0.0))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--traj-dir", type=Path, default=Path("overmind/data/trajectories"))
    parser.add_argument("--replay-dir", type=Path, default=Path("overmind/replays/versus"))
    args = parser.parse_args()

    replays = [
        (p.stat().st_mtime, p.name, p)
        for p in sorted(args.replay_dir.glob("*.SC2Replay"))
    ]
    matched = skipped = total_pos = total_zero = 0
    for tpath in sorted(args.traj_dir.glob("*.jsonl")):
        lines = [ln for ln in tpath.read_text().splitlines() if ln.strip()]
        if not lines:
            continue
        game = json.loads(lines[0])
        rpath = _match_replay(tpath, game, replays)
        if rpath is None:
            skipped += 1
            continue
        try:
            pos_s, zero_s, eq = score_trajectory_file(tpath, rpath)
            matched += 1
            total_pos += pos_s
            total_zero += zero_s
        except Exception as exc:
            print(f"  WARN {tpath.name}: {exc}")
            skipped += 1

    print(
        f"v5-scored {matched} live trajectories (skipped={skipped}): "
        f"positive_dV_steps={total_pos}, filtered_out_steps={total_zero}"
    )


if __name__ == "__main__":
    main()
