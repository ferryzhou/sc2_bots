"""Gate 1 invariant & convergence tests for OvermindBot (Zerg Offline-RL)."""

from __future__ import annotations

import ast
import time
from pathlib import Path

import numpy as np

from overmind.bot.policy import CombatEvaluator, MacroPolicy, scripted_macro_policy
from overmind.bot.rl_schema import (
    COMBAT_DIM,
    NUM_MACRO_ACTIONS,
    STATE_DIM,
    CombatSnapshot,
    MacroAction,
    MacroSnapshot,
    compute_step_reward,
    valid_action_mask,
)
from overmind.bot.trajectory import TrajectoryRecorder
from overmind.harness.collect_and_train import _parse_match_result
from overmind.harness.sprt_gate import sprt_evaluate
from overmind.train.dataset import (
    OfflineCombatDataset,
    OfflineMacroDataset,
    load_combat_dataset,
    load_macro_dataset,
    split_combat_by_game,
    split_macro_by_game,
)
from overmind.train.train_combat import save_combat_evaluator, train_combat_evaluator
from overmind.train.train_iql import _masked_softmax, save_macro_policy, train_iql

BOT_DIR = Path(__file__).resolve().parent.parent / "bot"


def test_runtime_has_no_heavy_ml_imports():
    """AI Arena runtime (`overmind/bot/*.py`) must stay pure-Python + NumPy."""
    forbidden = {"torch", "tensorflow", "lightgbm", "xgboost", "sklearn", "onnxruntime"}
    for py_file in BOT_DIR.glob("*.py"):
        tree = ast.parse(py_file.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{py_file} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{py_file} imports {node.module}"


def test_state_and_combat_vector_shapes_and_bounds():
    snap = MacroSnapshot(
        game_time=320.0,
        enemy_race="protoss",
        workers=48,
        bases=3,
        has_pool=True,
        has_lair=True,
        has_roach_warren=True,
        own_army_value=1800.0,
        enemy_army_value=1200.0,
    )
    vec = snap.to_vector()
    assert vec.shape == (STATE_DIM,)
    assert vec.dtype == np.float32
    assert np.all(np.isfinite(vec))
    assert np.all(vec >= -1.0) and np.all(vec <= 1.0)

    csnap = CombatSnapshot(own_value=1500.0, enemy_value=900.0, on_creep=True)
    cvec = csnap.to_vector()
    assert cvec.shape == (COMBAT_DIM,)
    assert np.all(np.isfinite(cvec))


def test_action_mask_and_scripted_personas():
    early = MacroSnapshot(game_time=45.0, workers=14, bases=1, has_pool=False)
    mask = valid_action_mask(early)
    assert not mask[MacroAction.ARMY_LING_BANE]
    assert not mask[MacroAction.ARMY_ROACH_RAVAGER]
    assert not mask[MacroAction.ATTACK_TIMING]

    rush = MacroSnapshot(
        game_time=180.0,
        workers=22,
        bases=2,
        has_pool=True,
        own_army_value=200.0,
        enemy_threat_at_home=600.0,
        enemy_rush_signal=0.9,
    )
    for persona in ("macro_roach_hydra", "ling_bane_aggro", "greedy_macro", "safe_defensive"):
        assert scripted_macro_policy(rush, persona=persona) == MacroAction.DEFEND_RUSH


def test_step_reward_prefers_macro_growth_and_good_trades():
    s0 = MacroSnapshot(game_time=120.0, workers=20, bases=2, own_army_value=400.0, enemy_army_value=400.0)
    s_good = MacroSnapshot(game_time=130.0, workers=26, bases=2, own_army_value=700.0, enemy_army_value=300.0)
    s_bad = MacroSnapshot(
        game_time=130.0,
        workers=16,
        bases=1,
        own_army_value=100.0,
        enemy_army_value=600.0,
        supply_blocked_sec=10.0,
    )
    assert compute_step_reward(s0, s_good) > 0.0
    assert compute_step_reward(s0, s_bad) < 0.0


def test_game_level_splits_have_zero_leakage():
    rng = np.random.default_rng(1)
    gids = np.repeat(np.arange(10, dtype=np.int64), 5)
    mds = OfflineMacroDataset(
        states=rng.uniform(0.0, 1.0, size=(50, STATE_DIM)).astype(np.float32),
        actions=np.zeros(50, dtype=np.int64),
        rewards=np.zeros(50, dtype=np.float32),
        next_states=rng.uniform(0.0, 1.0, size=(50, STATE_DIM)).astype(np.float32),
        dones=np.zeros(50, dtype=np.float32),
        game_ids=gids,
        num_games=10,
    )
    tr, va = split_macro_by_game(mds, val_frac=0.2, seed=1)
    assert len(set(tr.game_ids.tolist()) & set(va.game_ids.tolist())) == 0
    assert tr.num_games == 8 and va.num_games == 2

    cds = OfflineCombatDataset(
        features=rng.uniform(0.0, 1.0, size=(50, COMBAT_DIM)).astype(np.float32),
        labels=rng.uniform(0.0, 1.0, size=(50,)).astype(np.float32),
        game_ids=gids,
        num_games=10,
    )
    ctr, cva = split_combat_by_game(cds, val_frac=0.2, seed=1)
    assert len(set(ctr.game_ids.tolist()) & set(cva.game_ids.tolist())) == 0


def test_masked_softmax_assigns_zero_prob_to_illegal_actions():
    logits = np.array([[10.0, 1.0, 2.0, 99.0]], dtype=np.float32)
    masks = np.array([[False, True, True, False]], dtype=bool)
    probs = _masked_softmax(logits, masks)
    assert probs[0, 0] == 0.0 and probs[0, 3] == 0.0
    assert abs(float(np.sum(probs[0])) - 1.0) < 1e-6


def test_trajectory_roundtrip_and_twin_q_iql_convergence(tmp_path: Path):
    """End-to-end: log synthetic games -> load dataset -> train Twin-Q IQL -> infer in < 2ms."""
    rec = TrajectoryRecorder(output_dir=tmp_path, policy_version="seed", enemy_race="terran")
    s1 = MacroSnapshot(game_time=60.0, workers=18, bases=2, has_pool=True)
    s2 = MacroSnapshot(game_time=180.0, workers=40, bases=3, has_pool=True, has_lair=True, has_roach_warren=True)
    rec.record_decision(s1, MacroAction.DRONE_SAFE)
    rec.record_decision(s2, MacroAction.ARMY_ROACH_RAVAGER)
    rec.update_skirmish(185.0, CombatSnapshot(own_value=1200.0, enemy_value=800.0, on_creep=True))
    # Own lost 200, enemy lost 700 -> continuous trade efficiency = 700 / 900 ~= 0.7778
    rec.update_skirmish(205.0, CombatSnapshot(own_value=1000.0, enemy_value=100.0, on_creep=True))
    out_file = rec.finalize("Victory")
    assert out_file is not None and out_file.is_file()

    ds = load_macro_dataset(tmp_path)
    assert ds.num_games == 1
    assert len(ds.actions) == 2
    assert ds.valid_masks.shape == (2, NUM_MACRO_ACTIONS)
    assert not ds.valid_masks[0, int(MacroAction.ARMY_ROACH_RAVAGER)]
    assert ds.valid_masks[1, int(MacroAction.ARMY_ROACH_RAVAGER)]
    assert ds.dones[-1] == 1.0 and ds.rewards[-1] == 1.0

    cds = load_combat_dataset(tmp_path)
    assert len(cds.labels) == 1
    assert 0.75 < cds.labels[0] < 0.80

    # Synthetic separable offline dataset across 20 games (factorized Posture + TechTarget + dr)
    from overmind.bot.rl_schema import (
        FACTORIZED_ACTOR_DIM,
        NUM_POSTURES,
        NUM_TECH_TARGETS,
        Posture,
        TechTarget,
        factorized_to_joint,
    )

    rng = np.random.default_rng(7)
    n = 800
    states = rng.uniform(0.0, 0.2, size=(n, STATE_DIM)).astype(np.float32)
    states[:, 0] = rng.uniform(0.0, 1.0, size=n).astype(np.float32)
    states[:, 1] = rng.uniform(0.0, 1.0, size=n).astype(np.float32)
    postures = np.where(rng.random(n) < 0.5, int(Posture.ATTACK), int(Posture.DEFEND)).astype(np.int64)
    techs = np.where(rng.random(n) < 0.5, int(TechTarget.ROACH_HYDRA), int(TechTarget.LING_BANE)).astype(np.int64)
    opt_p = np.where(states[:, 0] > 0.5, int(Posture.ATTACK), int(Posture.DEFEND))
    opt_t = np.where(states[:, 1] > 0.5, int(TechTarget.ROACH_HYDRA), int(TechTarget.LING_BANE))
    rewards = (
        np.where(postures == opt_p, 0.5, -0.5) + np.where(techs == opt_t, 0.5, -0.5)
    ).astype(np.float32)
    joint_actions = np.array([factorized_to_joint(int(p), int(t)) for p, t in zip(postures, techs)], dtype=np.int64)
    gids = np.repeat(np.arange(20, dtype=np.int64), n // 20)
    synth_ds = OfflineMacroDataset(
        states=states,
        actions=joint_actions,
        postures=postures,
        techs=techs,
        rewards=rewards,
        next_states=states,
        dones=np.ones(n, dtype=np.float32),
        game_ids=gids,
        num_games=20,
    )
    actor, v_net, metrics = train_iql(synth_ds, epochs=80, batch_size=32, hidden=64, seed=7)
    assert actor.params["b3"].shape == (FACTORIZED_ACTOR_DIM,)
    assert metrics.best_epoch >= 1 and metrics.val_samples > 0
    model_path = tmp_path / "macro_policy.npz"
    save_macro_policy(model_path, actor, v_net, version="test_iql")

    policy = MacroPolicy(model_path=model_path)
    assert policy.model_version == "test_iql"

    p_hits = t_hits = 0
    for i in range(100):
        raw = policy.actor.forward(states[i])
        if int(np.argmax(raw[:NUM_POSTURES])) == int(opt_p[i]):
            p_hits += 1
        if int(np.argmax(raw[NUM_POSTURES : NUM_POSTURES + NUM_TECH_TARGETS])) == int(opt_t[i]):
            t_hits += 1
    assert p_hits >= 80, f"Expected factorized IQL to learn optimal posture, got {p_hits}/100"
    assert t_hits >= 80, f"Expected factorized IQL to learn optimal tech, got {t_hits}/100"

    t0 = time.perf_counter()
    for _ in range(100):
        dec = policy.select_decision(s2)
        assert 0.0 <= dec.drone_ratio <= 1.0
    avg_ms = (time.perf_counter() - t0) * 1000.0 / 100.0
    assert avg_ms < 2.0, f"Inference too slow: {avg_ms:.3f} ms"


def test_combat_evaluator_calibrated_training_and_inference(tmp_path: Path):
    rng = np.random.default_rng(11)
    n = 300
    feats = rng.uniform(0.0, 1.0, size=(n, COMBAT_DIM)).astype(np.float32)
    feats[:, 2] = rng.uniform(-1.0, 1.0, size=n).astype(np.float32)
    # Calibrated continuous targets via logistic function of value_ratio_log
    labels = (1.0 / (1.0 + np.exp(-4.0 * feats[:, 2]))).astype(np.float32)
    gids = np.repeat(np.arange(15, dtype=np.int64), n // 15)
    ds = OfflineCombatDataset(features=feats, labels=labels, game_ids=gids, num_games=15)

    net, metrics = train_combat_evaluator(ds, epochs=60, batch_size=32, hidden=16, seed=11)
    assert metrics.best_epoch >= 15
    assert metrics.val_accuracy >= 0.85
    assert metrics.val_brier < 0.08

    out = tmp_path / "combat_eval.npz"
    save_combat_evaluator(out, net, version="combat_test")
    from overmind.bot.rl_schema import COMBAT_OUT_DIM, CombatTactic
    from overmind.train.train_combat import eval_saved_combat_brier

    assert net.params["b3"].shape == (COMBAT_OUT_DIM,)
    assert abs(eval_saved_combat_brier(out, ds, seed=11) - metrics.val_brier) < 1e-5
    ev = CombatEvaluator(model_path=out)
    p_win, t_win = ev.evaluate(CombatSnapshot(own_value=2400.0, enemy_value=800.0, on_creep=True))
    p_lose, t_lose = ev.evaluate(CombatSnapshot(own_value=600.0, enemy_value=2400.0, on_creep=False))
    assert p_win > 0.70 and p_lose < 0.30
    assert isinstance(t_win, CombatTactic) and isinstance(t_lose, CombatTactic)


def test_sprt_gate_and_result_parser():
    res_win = sprt_evaluate(wins=45, draws=0, losses=10, elo0=0.0, elo1=35.0)
    assert res_win.decision == "ACCEPT_H1"
    assert res_win.llr >= res_win.upper_bound

    res_lose = sprt_evaluate(wins=10, draws=0, losses=45, elo0=0.0, elo1=35.0)
    assert res_lose.decision == "REJECT_H0"
    assert res_lose.llr <= res_lose.lower_bound

    res_mid = sprt_evaluate(wins=3, draws=0, losses=2, elo0=0.0, elo1=35.0)
    assert res_mid.decision == "CONTINUE"

    assert _parse_match_result("Result: Result.Victory\nReplay: x") == "Victory"
    assert _parse_match_result("[1/1] Defeat   vs who (elo 1858)") == "Defeat"
    assert _parse_match_result("[1/1] Victory  vs mini-puck (elo 1580)") == "Victory"


def test_rehearsal_mixer_and_l2sp_anchor(tmp_path: Path):
    """Verify stratified GM rehearsal keeps game_ids disjoint and L2-SP anchor constrains drift."""
    from overmind.bot.rl_schema import Posture, TechTarget, factorized_to_joint
    from overmind.train.dataset import mix_rehearsal

    rng = np.random.default_rng(19)
    n_live, n_boot = 40, 80
    live = OfflineMacroDataset(
        states=rng.uniform(0.0, 1.0, size=(n_live, STATE_DIM)).astype(np.float32),
        actions=np.full(n_live, factorized_to_joint(Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER), dtype=np.int64),
        postures=np.full(n_live, int(Posture.MACRO_EXPAND), dtype=np.int64),
        techs=np.full(n_live, int(TechTarget.ROACH_RAVAGER), dtype=np.int64),
        rewards=np.zeros(n_live, dtype=np.float32),
        next_states=rng.uniform(0.0, 1.0, size=(n_live, STATE_DIM)).astype(np.float32),
        dones=np.zeros(n_live, dtype=np.float32),
        game_ids=np.repeat(np.arange(4, dtype=np.int64), 10),
        num_games=4,
    )
    boot_techs = np.where(np.arange(n_boot) < 40, int(TechTarget.SPIRE), int(TechTarget.ROACH_HYDRA)).astype(np.int64)
    boot_p = np.full(n_boot, int(Posture.MACRO_EXPAND), dtype=np.int64)
    boot = OfflineMacroDataset(
        states=rng.uniform(0.0, 1.0, size=(n_boot, STATE_DIM)).astype(np.float32),
        actions=np.array([factorized_to_joint(int(p), int(t)) for p, t in zip(boot_p, boot_techs)], dtype=np.int64),
        postures=boot_p,
        techs=boot_techs,
        rewards=np.ones(n_boot, dtype=np.float32),
        next_states=rng.uniform(0.0, 1.0, size=(n_boot, STATE_DIM)).astype(np.float32),
        dones=np.zeros(n_boot, dtype=np.float32),
        game_ids=np.repeat(np.arange(8, dtype=np.int64), 10),
        num_games=8,
    )
    mixed = mix_rehearsal(live, boot, rehearsal_frac=0.5, seed=19)
    assert mixed.num_games > live.num_games
    assert np.any(mixed.techs == int(TechTarget.SPIRE)) or np.any(mixed.techs == int(TechTarget.ROACH_HYDRA))

    a0, v0, _ = train_iql(boot, epochs=15, batch_size=16, hidden=32, seed=19)
    pre_path = tmp_path / "pre.npz"
    save_macro_policy(pre_path, a0, v0, version="pre")
    a_free, _, _ = train_iql(live, epochs=20, batch_size=16, hidden=32, lr=1e-2, seed=19, init_weights=pre_path, anchor_lambda=0.0)
    a_anch, _, _ = train_iql(live, epochs=20, batch_size=16, hidden=32, lr=1e-2, seed=19, init_weights=pre_path, anchor_lambda=0.5)
    drift_free = float(np.linalg.norm(a_free.params["w3"] - a0.params["w3"]))
    drift_anch = float(np.linalg.norm(a_anch.params["w3"] - a0.params["w3"]))
    assert drift_anch < drift_free, f"Expected L2-SP anchor to reduce drift ({drift_anch:.4f} vs {drift_free:.4f})"
