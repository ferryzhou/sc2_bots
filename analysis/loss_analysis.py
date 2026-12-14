"""Deep loss analysis: why did the bot lose the battles, not just the game?

game_report answers "was macro ok?". This answers the next question -- what
happened in the FIGHTS. It reconstructs, for both players, army value/supply,
composition, and upgrades over time from unit births/deaths, finds the decisive
engagements (death spikes), and reports the state going into each: army balance,
composition matchup, and upgrade deficit -- then a root-cause summary.

    python analysis/loss_analysis.py <replay> [our_pid]   (default pid 1)

Costs are minerals+gas; army value is the sum over alive army units.
"""
import argparse
import sys
import os
from collections import defaultdict, Counter

import principle_analyzer as pa  # sc2reader arena shim
import sc2reader

# resource cost (minerals, gas) for value; supply for army-supply.
COST = {
    # Protoss
    "Probe": (50, 0, 1), "Zealot": (100, 0, 2), "Stalker": (125, 50, 2),
    "Sentry": (50, 100, 2), "Adept": (100, 25, 2), "HighTemplar": (50, 150, 2),
    "DarkTemplar": (125, 125, 2), "Immortal": (275, 100, 4), "Colossus": (300, 200, 6),
    "Disruptor": (150, 150, 3), "Archon": (175, 275, 4), "Observer": (25, 75, 1),
    "WarpPrism": (250, 0, 2), "WarpPrismPhasing": (250, 0, 2),
    "Phoenix": (150, 100, 2), "VoidRay": (250, 150, 4), "Oracle": (150, 150, 3),
    "Carrier": (350, 250, 6), "Tempest": (250, 175, 5), "Mothership": (400, 400, 8),
    # Zerg
    "Drone": (50, 0, 1), "Zergling": (25, 0, 1), "Baneling": (50, 25, 1),
    "Roach": (75, 25, 2), "Ravager": (100, 100, 3), "Hydralisk": (100, 50, 2),
    "LurkerMP": (150, 150, 3), "LurkerMPBurrowed": (150, 150, 3),
    "Mutalisk": (100, 100, 2), "Corruptor": (150, 100, 2),
    "BroodLord": (300, 250, 4), "Ultralisk": (300, 200, 6), "Infestor": (100, 150, 2),
    "Queen": (150, 0, 2), "Overlord": (100, 0, 0), "Overseer": (150, 50, 0),
    "SwarmHostMP": (100, 75, 3), "Viper": (100, 200, 3),
    # Terran
    "SCV": (50, 0, 1), "Marine": (50, 0, 1), "Marauder": (100, 25, 2),
    "Reaper": (50, 50, 1), "Ghost": (150, 125, 3), "GhostAlternate": (150, 125, 3),
    "Hellion": (100, 0, 2), "Hellbat": (100, 0, 2), "HellionTank": (100, 0, 2),
    "WidowMine": (75, 25, 2), "WidowMineBurrowed": (75, 25, 2),
    "SiegeTank": (150, 125, 3), "SiegeTankSieged": (150, 125, 3),
    "SiegeTankSCBW": (150, 125, 3), "SiegeTankSCBWSieged": (150, 125, 3),
    "Cyclone": (150, 100, 3), "Thor": (300, 200, 6), "ThorAP": (300, 200, 6),
    "VikingFighter": (150, 75, 2), "VikingAssault": (150, 75, 2),
    "Medivac": (100, 100, 2), "Liberator": (150, 150, 3), "LiberatorAG": (150, 150, 3),
    "Banshee": (150, 100, 3), "Raven": (100, 200, 2), "Battlecruiser": (400, 300, 6),
}
WORKERS = {"Probe", "SCV", "Drone"}
NONARMY = WORKERS | {"Overlord", "Larva", "Egg", "Broodling", "MULE",
                     "Interceptor", "AutoTurret", "LocustMP", "Observer"}
TOWNHALLS = {"Nexus", "Hatchery", "Lair", "Hive", "CommandCenter",
             "OrbitalCommand", "PlanetaryFortress"}


def val(name):
    m, g, _ = COST.get(name, (0, 0, 0))
    return m + g


def is_army(name):
    return name in COST and name not in NONARMY


def mmss(s):
    return f"{int(s)//60}:{int(s) % 60:02d}"


def load(path):
    r = sc2reader.load_replay(path, load_level=3)
    units = {}  # unit_id -> [owner_pid, name, born, died]
    for e in r.tracker_events:
        if e.name in ("UnitBornEvent", "UnitInitEvent"):
            owner = getattr(e, "control_pid", None)
            name = getattr(getattr(e, "unit", None), "name", None)
            if owner and name:
                units.setdefault(e.unit_id, [owner, name, e.second, None])
        elif e.name == "UnitDiedEvent":
            if e.unit_id in units:
                units[e.unit_id][3] = e.second
    stats = defaultdict(list)  # pid -> [(sec, event)]
    upgrades = defaultdict(list)  # pid -> [(sec, name)]
    for e in r.tracker_events:
        if e.name == "PlayerStatsEvent":
            stats[e.pid].append(e)
        elif e.name == "UpgradeCompleteEvent":
            n = e.upgrade_type_name
            if not n.lower().startswith("spray") and "weapon" not in n.lower()[:1]:
                upgrades[e.pid].append((e.second, n))
    return r, units, stats, upgrades


def alive_army(units, pid, t):
    """(value, supply, Counter(comp)) of pid's army alive at time t."""
    v = s = 0
    comp = Counter()
    for owner, name, born, died in units.values():
        if owner != pid or not is_army(name):
            continue
        if born <= t and (died is None or died > t):
            v += val(name)
            s += COST.get(name, (0, 0, 0))[2]
            comp[name] += 1
    return v, s, comp


def stat_at(stats, pid, t, field, default=0):
    v = default
    for e in stats[pid]:
        if e.second <= t:
            v = getattr(e, field, default)
        else:
            break
    return v


def bases_at(units, pid, t):
    """Townhalls alive at time t (morphs keep their unit_id, so counted once)."""
    return sum(1 for owner, name, born, died in units.values()
               if owner == pid and name in TOWNHALLS
               and born <= t and (died is None or died > t))


def deaths_in(units, pid, t0, t1):
    """(value, Counter) of pid's army units that died in (t0, t1]."""
    v = 0
    comp = Counter()
    for owner, name, born, died in units.values():
        if owner == pid and is_army(name) and died is not None and t0 < died <= t1:
            v += val(name)
            comp[name] += 1
    return v, comp


def collected_by(stats, pid, t):
    """(minerals, gas) accumulated by pid up to time t, integrating income rate.

    PlayerStatsEvent fires periodically; collection_rate is per-minute, so each
    interval contributes rate * dt / 60. Approximates total resources mined.
    """
    tot_m = tot_g = 0.0
    prev = None
    for e in stats[pid]:
        if e.second > t:
            break
        if prev is not None:
            dt = e.second - prev.second
            tot_m += getattr(prev, "minerals_collection_rate", 0) * dt / 60.0
            tot_g += getattr(prev, "vespene_collection_rate", 0) * dt / 60.0
        prev = e
    return tot_m, tot_g


def army_value_made(units, pid, t):
    """Cumulative army value pid ever produced up to time t (alive + dead)."""
    return sum(val(name) for owner, name, born, died in units.values()
               if owner == pid and is_army(name) and born <= t)


def main():
    parser = argparse.ArgumentParser(
        description="Deep SC2 replay loss analysis with macro forensics, Why-chain, and metrics plots."
    )
    parser.add_argument("replay", help="Path to .SC2Replay file")
    parser.add_argument("our_pid", nargs="?", type=int, default=1, help="Our player id (default: 1)")
    parser.add_argument(
        "--plot",
        nargs="?",
        const="__AUTO__",
        default=None,
        help="Save a 6-panel metrics dashboard PNG (default: <replay>_analysis.png)",
    )
    args = parser.parse_args()
    path = args.replay
    ours = args.our_pid
    theirs = 2 if ours == 1 else 1
    r, units, stats, upgrades = load(path)
    # Use tracker-event game clock (1.4x Faster) so `length` matches `e.second`
    # and never truncates the final ~29% of the game.
    tracker_len = max((int(getattr(e, "second", 0) or 0) for e in r.tracker_events), default=0)
    length = max(tracker_len, int(r.game_length.seconds))

    print(f"# Loss analysis: {os.path.basename(path)}  ({r.map_name}, {mmss(length)} game time)")
    print(f"# our pid={ours}, enemy pid={theirs}\n")
    marks_all = list(range(60, length + 1, 60))

    # 0) head-to-head ECONOMY (workers, bases, minerals, gas -- banked + income)
    print("--- economy: us vs enemy (workers | bases | min bank/inc | gas bank/inc) ---")
    print("time  |  workers   bases  |   minerals(bank/min)   gas(bank/min)  | wkr ratio")
    eco_behind = None
    for t in marks_all:
        w1 = int(stat_at(stats, ours, t, "workers_active_count"))
        w2 = int(stat_at(stats, theirs, t, "workers_active_count"))
        b1, b2 = bases_at(units, ours, t), bases_at(units, theirs, t)
        m1b = int(stat_at(stats, ours, t, "minerals_current"))
        m1r = int(stat_at(stats, ours, t, "minerals_collection_rate"))
        m2b = int(stat_at(stats, theirs, t, "minerals_current"))
        m2r = int(stat_at(stats, theirs, t, "minerals_collection_rate"))
        g1b = int(stat_at(stats, ours, t, "vespene_current"))
        g1r = int(stat_at(stats, ours, t, "vespene_collection_rate"))
        g2b = int(stat_at(stats, theirs, t, "vespene_current"))
        g2r = int(stat_at(stats, theirs, t, "vespene_collection_rate"))
        ratio = (w1 / w2) if w2 else 1.0
        flag = ""
        if w2 and w1 < 0.85 * w2:
            flag = "  <-- economy behind"
            if eco_behind is None:
                eco_behind = t
        print(f"{mmss(t):>5} | {w1:>3} v {w2:<3}  {b1} v {b2}  | "
              f"{m1b:>4}/{m1r:<4} v {m2b:>4}/{m2r:<4}  "
              f"{g1b:>4}/{g1r:<4} v {g2b:>4}/{g2r:<4} | {ratio:>4.2f}{flag}")
    pw1 = max((int(stat_at(stats, ours, t, "workers_active_count")) for t in marks_all), default=0)
    pw2 = max((int(stat_at(stats, theirs, t, "workers_active_count")) for t in marks_all), default=0)
    print(f"  peak workers: us {pw1} vs enemy {pw2} | "
          f"economy first fell behind ~ {mmss(eco_behind) if eco_behind else 'never'}\n")

    # 0b) accumulated resources mined + army value produced (cumulative, over time)
    print("--- accumulated: total mined vs army value produced ---")
    print("time  |   resources mined (min+gas=tot)      | army value made | share to army")
    print("      |   us (m/g/tot)     enemy (m/g/tot)    |   us  v enemy    |  us    enemy")
    for t in marks_all:
        m1, g1 = collected_by(stats, ours, t)
        m2, g2 = collected_by(stats, theirs, t)
        a1, a2 = army_value_made(units, ours, t), army_value_made(units, theirs, t)
        tot1, tot2 = m1 + g1, m2 + g2
        sh1 = a1 / tot1 if tot1 else 0
        sh2 = a2 / tot2 if tot2 else 0
        print(f"{mmss(t):>5} | {int(m1):>5}/{int(g1):<4}/{int(tot1):<5} "
              f"{int(m2):>5}/{int(g2):<4}/{int(tot2):<5} | "
              f"{a1:>5} v {a2:<5} | {sh1:>4.0%}  {sh2:>4.0%}")
    fm1, fg1 = collected_by(stats, ours, length)
    fm2, fg2 = collected_by(stats, theirs, length)
    fa1, fa2 = army_value_made(units, ours, length), army_value_made(units, theirs, length)
    ft1, ft2 = fm1 + fg1, fm2 + fg2
    print(f"  TOTAL mined:  us {int(ft1)} ({int(fm1)}m/{int(fg1)}g)  "
          f"vs enemy {int(ft2)} ({int(fm2)}m/{int(fg2)}g)  ratio {ft1/ft2 if ft2 else 0:.2f}")
    print(f"  TOTAL army value produced: us {fa1} vs enemy {fa2}  ratio {fa1/fa2 if fa2 else 0:.2f}"
          f"  |  invested in army: us {fa1/ft1 if ft1 else 0:.0%} vs enemy {fa2/ft2 if ft2 else 0:.0%}\n")

    # 1) army value / supply timeline, with the fight that minute inline
    print("time  | our army (val/sup)  enemy army (val/sup) | ratio | upg u/e | this-min fight: lost u/e (trade)")
    marks = list(range(60, length + 1, 60))
    behind_since = None
    for t in marks:
        ov, os_, _ = alive_army(units, ours, t)
        ev, es_, _ = alive_army(units, theirs, t)
        ratio = (ov / ev) if ev else (9.9 if ov else 1.0)
        oup = sum(1 for s, _ in upgrades[ours] if s <= t)
        eup = sum(1 for s, _ in upgrades[theirs] if s <= t)
        lost1, _ = deaths_in(units, ours, t - 60, t)
        lost2, _ = deaths_in(units, theirs, t - 60, t)
        battle = ""
        if max(lost1, lost2) >= 200:  # a real fight happened this minute
            trade = (lost2 / lost1) if lost1 else 9.9
            mark = "BATTLE" if max(lost1, lost2) >= 700 else "skirm "
            battle = f" | {mark} lost {lost1:>4}/{lost2:<4} trade {trade:>4.2f}"
        flag = ""
        if ev > 0 and ov < 0.7 * ev:
            flag = "  <-- army deficit"
            if behind_since is None:
                behind_since = t
        print(f"{mmss(t):>5} | {ov:>6}/{os_:<3}        {ev:>6}/{es_:<3}       "
              f"| {ratio:>4.1f}  | {oup:>2}/{eup:<2}{battle}{flag}")

    # 2) decisive engagements: 30s buckets where our army lost the most value
    print("\n--- engagements (our army value lost, 30s buckets) ---")
    buckets = []
    for t0 in range(0, length, 30):
        lv, lc = deaths_in(units, ours, t0, t0 + 30)
        ev_, ec = deaths_in(units, theirs, t0, t0 + 30)
        if lv >= 300 or ev_ >= 300:
            buckets.append((t0, lv, lc, ev_, ec))
    buckets.sort(key=lambda b: -(b[1]))
    for t0, lv, lc, ev_, ec in buckets[:6]:
        ov, os_, ocomp = alive_army(units, ours, t0)
        env, es_, ecomp = alive_army(units, theirs, t0)
        trade = (ev_ / lv) if lv else 9.9
        print(f"\n  {mmss(t0)}-{mmss(t0+30)}: we lost {lv} ({_fmt(lc)}); "
              f"they lost {ev_} ({_fmt(ec)})  trade={trade:.2f}")
        print(f"     going in -- us: {ov}v/{os_}s {_fmt(ocomp)}")
        print(f"                enemy: {env}v/{es_}s {_fmt(ecomp)}")

    # 3) composition + upgrades summary
    peak_t = max(marks, key=lambda t: alive_army(units, ours, t)[0]) if marks else length
    ov, os_, ocomp = alive_army(units, ours, peak_t)
    env, es_, ecomp = alive_army(units, theirs, peak_t)
    print(f"\n--- our peak army @ {mmss(peak_t)} ({ov}v/{os_}s) ---")
    print(f"  us:    {_fmt(ocomp)}")
    print(f"  enemy: {_fmt(ecomp)}")
    print(f"  our upgrades:   {[n for _, n in upgrades[ours]]}")
    print(f"  enemy upgrades: {[n for _, n in upgrades[theirs]]}")

    # 4) totals
    tot_lost, _ = deaths_in(units, ours, 0, length)
    tot_killed, _ = deaths_in(units, theirs, 0, length)
    print(f"\n--- game trade totals ---")
    print(f"  army value we lost: {tot_lost} | enemy army value we killed: {tot_killed}"
          f"  (overall trade {tot_killed/max(1,tot_lost):.2f})")
    print(f"  first fell behind on army ~ {mmss(behind_since) if behind_since else 'never'}")

    # 5) macro & opening forensics (tech sprawl, pylon overbuild, idle tech production, rush read)
    forensics = _print_macro_forensics(r, units, stats, ours, theirs, length, eco_behind, behind_since)

    # 6) deep "keep asking why" causal chain & concrete fix/win playbook
    _print_why_chain_and_fixes(
        r, units, stats, upgrades, ours, theirs, length,
        tot_lost, tot_killed, ft1, ft2, fa1, fa2, eco_behind, behind_since, forensics,
    )

    # 6b) v3 result-blind win-probability curve, turning points, and calibrated flags (works on wins & losses)
    _print_v3_win_prob_section(path, ours)

    # 7) optional 6-panel metrics dashboard plot
    if args.plot is not None:
        out_png = (
            os.path.splitext(path)[0] + "_analysis.png"
            if args.plot == "__AUTO__"
            else args.plot
        )
        _save_metrics_plot(r, units, stats, ours, theirs, length, out_png, replay_path=path)


ROBO_UNITS = {"Immortal", "Colossus", "Observer", "WarpPrism", "Disruptor"}
STARGATE_UNITS = {"Oracle", "Phoenix", "VoidRay", "Tempest", "Carrier", "Mothership"}
TH_NAMES = {"Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "Hatchery", "Lair", "Hive"}


def _print_v3_win_prob_section(path: str, ours: int) -> None:
    """Print result-blind v3 causal win/loss explanation (works on both wins & losses)."""
    try:
        from win_prob_model import explain_game_reasons, format_causal_report
    except Exception:
        return
    exp = explain_game_reasons(path, our_pid=ours, step=60)
    if not exp:
        return
    print("\n" + format_causal_report(exp))


def _print_macro_forensics(r, units, stats, ours, theirs, length, eco_behind, behind_since):
    init_by_pid = defaultdict(list)
    born_by_pid = defaultdict(list)
    for e in r.tracker_events:
        if e.name == "UnitInitEvent" and e.control_pid in (ours, theirs):
            init_by_pid[e.control_pid].append((e.second, e.unit_type_name))
        elif e.name == "UnitBornEvent" and e.control_pid in (ours, theirs):
            born_by_pid[e.control_pid].append((e.second, e.unit_type_name))

    def exp_times(pid):
        return [t for t, u in init_by_pid[pid] if u in TH_NAMES]

    our_exp = exp_times(ours)
    en_exp = exp_times(theirs)
    print("\n--- macro & opening forensics ---")
    print(f"  our expansions started:   {[mmss(t) for t in our_exp[:4]] or '1-base'}")
    print(f"  enemy expansions started: {[mmss(t) for t in en_exp[:4]] or '1-base'}")

    # Spending split & supply headroom every 2 min
    print("  time  | sup (used/cap)   | armyVal (u v e) | techVal (u v e)  | flags")
    flags_summary = []
    overbuild_times = []
    tech_sprawl_times = []
    supply_block_times = []
    for t in range(120, length + 1, 120):
        fu = stat_at(stats, ours, t, "food_used")
        fm = stat_at(stats, ours, t, "food_made")
        efu = stat_at(stats, theirs, t, "food_used")
        efm = stat_at(stats, theirs, t, "food_made")
        a1 = int(stat_at(stats, ours, t, "minerals_used_current_army") + stat_at(stats, ours, t, "vespene_used_current_army"))
        a2 = int(stat_at(stats, theirs, t, "minerals_used_current_army") + stat_at(stats, theirs, t, "vespene_used_current_army"))
        tc1 = int(stat_at(stats, ours, t, "minerals_used_current_technology") + stat_at(stats, ours, t, "vespene_used_current_technology"))
        tc2 = int(stat_at(stats, theirs, t, "minerals_used_current_technology") + stat_at(stats, theirs, t, "vespene_used_current_technology"))
        row_flags = []
        if fm < 200 and t <= 600 and (fm - fu) >= 20:
            row_flags.append(f"PYLON_OVERBUILD(+{int(fm - fu)})")
            overbuild_times.append((t, int(fm - fu)))
        if fm < 200 and fu >= fm:
            row_flags.append("SUPPLY_BLOCK")
            supply_block_times.append(t)
        if tc1 >= tc2 + 500 and a1 < a2:
            row_flags.append(f"TECH_SPRAWL(+{tc1 - tc2})")
            tech_sprawl_times.append((t, tc1 - tc2))
        print(f"  {mmss(t):>5} | {fu:>3.0f}/{fm:<3.0f} v {efu:>3.0f}/{efm:<3.0f} | "
              f"{a1:>5} v {a2:<5}   | {tc1:>5} v {tc2:<5}    | {', '.join(row_flags) or '-'}")

    # Detect multi-minute idle stretches on RoboticsFacility / Stargate
    def find_idle_stretches(struct_name, unit_set):
        starts = [t for t, u in init_by_pid[ours] if u == struct_name]
        if not starts:
            return []
        ready_t = starts[0] + 55  # build time ~46-50s
        stretches = []
        run_start = None
        for m_start in range(int(ready_t // 60) * 60 + 60, length, 60):
            m_end = min(length, m_start + 60)
            if m_end - m_start < 45:
                continue
            produced = [u for t, u in born_by_pid[ours] if m_start < t <= m_end and u in unit_set]
            if not produced:
                if run_start is None:
                    run_start = m_start
            else:
                if run_start is not None and (m_start - run_start) >= 120:
                    stretches.append((run_start, m_start))
                run_start = None
        if run_start is not None and (length - run_start) >= 120:
            stretches.append((run_start, length))
        return stretches

    robo_idle = find_idle_stretches("RoboticsFacility", ROBO_UNITS)
    sg_idle = find_idle_stretches("Stargate", STARGATE_UNITS)

    # Automated root-cause summary
    if length <= 420 and behind_since and behind_since <= 240:
        ov4, _, _ = alive_army(units, ours, min(240, length))
        ev4, _, ec4 = alive_army(units, theirs, min(240, length))
        flags_summary.append(
            f"EARLY_RUSH_LOSS: fell behind by {mmss(behind_since)} (at 04:00: us {ov4}v vs enemy {ev4}v {_fmt(ec4)}; "
            f"enemy 2nd base: {mmss(en_exp[0]) if en_exp else 'none'})"
        )
    if overbuild_times:
        t0, excess = overbuild_times[0]
        flags_summary.append(f"PYLON_OVERBUILD: +{excess} unused supply by {mmss(t0)} (~{excess // 8 * 100}m locked in early pylons)")
    if tech_sprawl_times:
        worst_t, worst_d = max(tech_sprawl_times, key=lambda x: x[1])
        flags_summary.append(f"TECH_SPRAWL: +{worst_d} more spent on tech/buildings than enemy at {mmss(worst_t)} while behind on army")
    if len(our_exp) >= 2 and our_exp[1] > 390:
        flags_summary.append(f"LATE_THIRD_BASE: 3rd base not started until {mmss(our_exp[1])} (target ~04:45-05:30)")
    for s0, s1 in robo_idle:
        flags_summary.append(f"ROBO_IDLE: zero Robo units born from {mmss(s0)} to {mmss(s1)} ({(s1 - s0)//60}m idle)")
    for s0, s1 in sg_idle:
        flags_summary.append(f"STARGATE_IDLE: zero Stargate units born from {mmss(s0)} to {mmss(s1)} ({(s1 - s0)//60}m idle)")
    if supply_block_times:
        flags_summary.append(f"SUPPLY_BLOCKED at {[mmss(t) for t in supply_block_times]}")

    print("\n--- root-cause diagnosis ---")
    for item in flags_summary or ["No major macro leaks flagged — check engagement trades above."]:
        print(f"  * {item}")

    return {
        "our_exp": our_exp,
        "en_exp": en_exp,
        "overbuild_times": overbuild_times,
        "tech_sprawl_times": tech_sprawl_times,
        "supply_block_times": supply_block_times,
        "robo_idle": robo_idle,
        "sg_idle": sg_idle,
    }


WORKER_NAMES = {"Probe", "SCV", "Drone"}


def _print_why_chain_and_fixes(
    r, units, stats, upgrades, ours, theirs, length,
    tot_lost, tot_killed, ft1, ft2, fa1, fa2, eco_behind, behind_since, fx,
):
    """Trace 'keep asking why' from outcome -> fights -> economy -> conversion -> fixes."""
    overall_trade = tot_killed / max(1, tot_lost)
    our_wkrs_lost = sum(1 for o, n, b, d in units.values() if o == ours and n in WORKER_NAMES and d is not None)
    en_wkrs_killed = sum(1 for o, n, b, d in units.values() if o == theirs and n in WORKER_NAMES and d is not None)
    our_early_wkrs_lost = sum(1 for o, n, b, d in units.values() if o == ours and n in WORKER_NAMES and d is not None and d <= 360)
    en_early_wkrs_killed = sum(1 for o, n, b, d in units.values() if o == theirs and n in WORKER_NAMES and d is not None and d <= 360)
    en_ths_killed = sum(1 for o, n, b, d in units.values() if o == theirs and n in TH_NAMES and d is not None)

    # Detect army lead windows (our army >= 1.25x enemy and >= 400v ahead)
    lead_mins = []
    peak_lead = (0, 0, 0)  # (delta, t, ratio)
    for t in range(240, length + 1, 60):
        ov, _, _ = alive_army(units, ours, t)
        ev, _, _ = alive_army(units, theirs, t)
        if ov >= 600 and ov >= 1.25 * max(ev, 1) and (ov - ev) >= 350:
            lead_mins.append((t, ov, ev))
            if (ov - ev) > peak_lead[0]:
                peak_lead = (ov - ev, t, ov / max(1, ev))

    # Average unspent bank from 4:00 onwards
    bank_samples = [
        stat_at(stats, ours, t, "minerals_current") + stat_at(stats, ours, t, "vespene_current")
        for t in range(240, length + 1, 60)
    ]
    avg_bank = int(sum(bank_samples) / len(bank_samples)) if bank_samples else 0

    print("\n--- deep why-chain (harass, lead conversion, and why we still lost) ---")
    print(f"  workers lost vs killed: we lost {our_wkrs_lost} (first 6m: {our_early_wkrs_lost}) "
          f"| enemy lost {en_wkrs_killed} (first 6m: {en_early_wkrs_killed})")
    print(f"  enemy townhalls destroyed: {en_ths_killed} | avg unspent bank (>=4:00): {avg_bank} res")
    if lead_mins:
        t_start, t_end = lead_mins[0][0], lead_mins[-1][0]
        print(f"  army lead windows: {len(lead_mins)} min ({mmss(t_start)}..{mmss(t_end)}), "
              f"peak +{peak_lead[0]}v ({peak_lead[2]:.2f}x) at {mmss(peak_lead[1])}")
    else:
        print("  army lead windows: NONE (never held a >=25% / +350v army lead)")

    whys = []
    fixes = []

    # Branch 1: Early wins / better trades, yet still lost!
    had_early_win = overall_trade >= 1.0 or len(lead_mins) >= 2
    if had_early_win:
        whys.append(
            f"WHY DID WE LOSE DESPITE WINNING FIGHTS? (overall trade {overall_trade:.2f}"
            + (f", peak army lead +{peak_lead[0]}v @ {mmss(peak_lead[1])}" if lead_mins else "")
            + ")"
        )
        if en_ths_killed == 0 and en_wkrs_killed <= 4:
            whys.append(
                f"  -> UNCONVERTED LEAD: We held an army lead but destroyed 0 enemy bases and only {en_wkrs_killed} workers. "
                "The opponent recovered unpunished and out-scaled us."
            )
            fixes.append(
                "CONVERT EARLY WINS INTO MAP CONTROL & DAMAGE: Once you win a defensive fight and lead army by >=35%, "
                "immediately counter-attack the enemy's newest expansion OR send a 4-Zealot / Oracle harass squad while taking your next Nexus behind it."
            )
        if ft1 < 0.90 * ft2:
            whys.append(
                f"  -> ECONOMY FELL BEHIND: We mined {int(ft1)} vs enemy {int(ft2)} ({ft1/max(1,ft2):.2f}x). "
                f"Our expansions: {[mmss(t) for t in fx['our_exp'][:4]]} vs enemy {[mmss(t) for t in fx['en_exp'][:4]]}."
            )
            fixes.append(
                "EXPAND & RE-DRONE BEHIND EVERY HOLD: Don't stay locked on 2 bases after winning a hold—start 3rd Nexus by ~05:30–06:30 "
                "and continuously rebuild Probes to 66+ (especially after losing early Probes)."
            )
    else:
        whys.append(
            f"WHY DID WE LOSE? Overall fight trade was unfavorable ({overall_trade:.2f}: lost {tot_lost} vs killed {tot_killed})."
        )

    # Early worker damage
    if our_early_wkrs_lost >= 6:
        whys.append(
            f"  -> EARLY WORKER BLEED: Lost {our_early_wkrs_lost} Probes before 06:00, crippling midgame supply and mineral income."
        )
        fixes.append(
            "PROTECT EARLY PROBES: Pull Probes before Marauders/Reapers/Banshees kill them, keep a Shield Battery at the natural mineral line, "
            "and get an Oracle or Immortal out before 04:00."
        )

    # Zero harass pressure
    if en_wkrs_killed <= 2 and length >= 480:
        whys.append(
            f"  -> ZERO HARASS PRESSURE: Enemy only lost {en_wkrs_killed} workers all game, allowing greedy 3rd/4th expansions and late tech."
        )
        fixes.append(
            "ADD CONTINUOUS HARASS: Keep the opening Oracle alive to poke undefended 2nd/3rd/4th mineral lines, "
            "and dispatch 3–4 Chargelot runbys to outer expansions whenever you have excess minerals."
        )

    # Spending / tech sprawl / idle production leaks
    if fx["tech_sprawl_times"]:
        wt, wd = max(fx["tech_sprawl_times"], key=lambda x: x[1])
        whys.append(
            f"  -> TECH SPRAWL: Spent +{wd} more on tech/buildings than enemy at {mmss(wt)} while behind on army."
        )
        fixes.append(
            "FOCUS ONE TECH TREE BEFORE ADDING ANOTHER: Finish 2+ Immortals/Colossi before queuing Templar Archives / extra tech branches."
        )
    if fx["robo_idle"]:
        s0, s1 = fx["robo_idle"][0]
        whys.append(
            f"  -> IDLE TECH PRODUCTION: Robotics Facility produced 0 units from {mmss(s0)} to {mmss(s1)}."
        )
        fixes.append(
            "KEEP ROBO BUSY: Reserve gas/minerals for Immortals/Colossi so Gateway warp-ins don't starve Robo production."
        )
    if fx["overbuild_times"]:
        t0, ex = fx["overbuild_times"][0]
        whys.append(
            f"  -> PYLON OVERBUILD: +{ex} unused supply at {mmss(t0)} locked ~{ex // 8 * 100} minerals out of early army/probes."
        )
        fixes.append(
            "TIGHTEN PYLON PACING: Avoid queuing extra Pylons when supply headroom is already >= 12."
        )
    if len(fx["our_exp"]) < len(fx["en_exp"]) and length >= 540:
        whys.append(
            f"  -> EXPANSION DEFICIT: Finished with {len(fx['our_exp'])+1} bases vs enemy {len(fx['en_exp'])+1} bases."
        )

    print("\n--- keep asking why ---")
    for line in whys:
        print(f"  {line}")

    print("\n--- how to fix & how to win ---")
    for i, fix in enumerate(fixes or ["Review the top 30s engagement buckets above for micro/composition adjustments."], 1):
        print(f"  {i}. {fix}")


def _resolve_player_names(r, ours, theirs, replay_path=None, wp_exp=None):
    """Resolve readable player names from replay metadata, wp_exp, or filename."""
    names = {}
    for p in getattr(r, "players", ()) or ():
        pid = getattr(p, "pid", None)
        pname = getattr(p, "name", None)
        if pid in (1, 2) and pname:
            names[pid] = pname
    if wp_exp:
        if ours not in names and wp_exp.get("our_name") not in (None, f"P{ours}"):
            names[ours] = wp_exp["our_name"]
        if theirs not in names and wp_exp.get("enemy_name") not in (None, f"P{theirs}"):
            names[theirs] = wp_exp["enemy_name"]

    # Fallback for headless bot replays (`aa_<id>_<B1>_vs_<B2>.SC2Replay` or `<B1>_vs_<B2>_<Map>_...`)
    if (ours not in names or theirs not in names) and replay_path:
        stem = os.path.splitext(os.path.basename(replay_path))[0]
        if "_vs_" in stem:
            left, right = stem.split("_vs_", 1)
            if left.startswith("aa_"):
                parts = left.split("_", 2)
                p1_fn = parts[2] if len(parts) >= 3 else left
                p2_fn = right
            else:
                p1_fn = left
                for marker in ("_Victory_", "_Defeat_", "_Tie_"):
                    if marker in right:
                        before = right.split(marker, 1)[0]
                        rparts = before.split("_")
                        if len(rparts) >= 3 and rparts[-1].startswith("v") and rparts[-2].endswith("AIE"):
                            p2_fn = "_".join(rparts[:-2])
                        elif len(rparts) >= 2:
                            p2_fn = "_".join(rparts[:-1])
                        else:
                            p2_fn = before
                        break
                else:
                    p2_fn = right
            names.setdefault(1, p1_fn)
            names.setdefault(2, p2_fn)

    return names.get(ours, f"Player {ours}"), names.get(theirs, f"Player {theirs}")


def _save_metrics_plot(r, units, stats, ours, theirs, length, out_png, replay_path=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.gridspec import GridSpec

    ts = list(range(30, length + 1, 30))
    if not ts or ts[-1] < length:
        ts.append(length)
    mins = [t / 60.0 for t in ts]

    our_army = [alive_army(units, ours, t)[0] for t in ts]
    en_army = [alive_army(units, theirs, t)[0] for t in ts]
    our_wkrs = [stat_at(stats, ours, t, "workers_active_count") for t in ts]
    en_wkrs = [stat_at(stats, theirs, t, "workers_active_count") for t in ts]
    our_bases = [bases_at(units, ours, t) for t in ts]
    en_bases = [bases_at(units, theirs, t) for t in ts]
    our_inc = [stat_at(stats, ours, t, "minerals_collection_rate") + stat_at(stats, ours, t, "vespene_collection_rate") for t in ts]
    en_inc = [stat_at(stats, theirs, t, "minerals_collection_rate") + stat_at(stats, theirs, t, "vespene_collection_rate") for t in ts]
    our_tech = [stat_at(stats, ours, t, "minerals_used_current_technology") + stat_at(stats, ours, t, "vespene_used_current_technology") for t in ts]
    en_tech = [stat_at(stats, theirs, t, "minerals_used_current_technology") + stat_at(stats, theirs, t, "vespene_used_current_technology") for t in ts]
    our_sup = [stat_at(stats, ours, t, "food_used") for t in ts]
    our_cap = [stat_at(stats, ours, t, "food_made") for t in ts]
    en_sup = [stat_at(stats, theirs, t, "food_used") for t in ts]
    cum_lost = [deaths_in(units, ours, 0, t)[0] for t in ts]
    cum_killed = [deaths_in(units, theirs, 0, t)[0] for t in ts]

    # Compute v4 Ensemble win-probability curve (every 30s) when replay_path is available
    wp_exp = None
    if replay_path:
        try:
            from win_prob_model import explain_game_reasons

            wp_exp = explain_game_reasons(replay_path, our_pid=ours, step=30)
        except Exception:
            wp_exp = None

    plt.style.use("dark_background")
    fig = plt.figure(figsize=(14, 13.5 if wp_exp else 11), dpi=130)
    fig.patch.set_facecolor("#0f172a")
    if wp_exp:
        gs = GridSpec(4, 2, figure=fig, height_ratios=[1.05, 1, 1, 1])
        ax_wp = fig.add_subplot(gs[0, :])
        axes = [[fig.add_subplot(gs[row + 1, col]) for col in range(2)] for row in range(3)]
        all_axes = [ax_wp] + [ax for row in axes for ax in row]
    else:
        gs = GridSpec(3, 2, figure=fig)
        ax_wp = None
        axes = [[fig.add_subplot(gs[row, col]) for col in range(2)] for row in range(3)]
        all_axes = [ax for row in axes for ax in row]

    for ax in all_axes:
        ax.set_facecolor("#1e293b")
        ax.grid(True, alpha=0.2, color="#94a3b8")

    our_name, enemy_name = _resolve_player_names(r, ours, theirs, replay_path=replay_path, wp_exp=wp_exp)

    # 0. Win Probability Curve (Full-width top banner)
    if ax_wp is not None and wp_exp is not None:
        wp_mins = [pt["t"] / 60.0 for pt in wp_exp["timeline"]]
        wp_pct = [pt["win_prob"] * 100.0 for pt in wp_exp["timeline"]]
        ax_wp.plot(wp_mins, wp_pct, color="#e2e8f0", lw=2.4, label=f"{our_name} Win % (v4 Log+GBDT Ensemble)")
        ax_wp.axhline(50.0, color="#94a3b8", ls="--", lw=1.1, alpha=0.8)
        ax_wp.fill_between(wp_mins, wp_pct, 50.0, where=[v >= 50.0 for v in wp_pct], color="#22c55e", alpha=0.22)
        ax_wp.fill_between(wp_mins, wp_pct, 50.0, where=[v < 50.0 for v in wp_pct], color="#ef4444", alpha=0.22)
        wd = wp_exp.get("worst_drop")
        if wd and wd["delta_p"] <= -0.08:
            t_m = wd["t"] / 60.0
            y_p = wd["to_p"] * 100.0
            fx = wd.get("forensics") or {}
            short_v = (fx.get("verdict") or "turning point").split("(")[0].strip()
            ax_wp.scatter([t_m], [y_p], color="#f87171", s=55, zorder=5)
            ax_wp.annotate(
                f"Drop {wd['delta_p']:+.0%} @ {mmss(wd['t'])}\n{short_v}",
                xy=(t_m, y_p),
                xytext=(max(0.5, t_m - 2.2), min(88.0, y_p + 18.0)),
                fontsize=8,
                color="#fecaca",
                arrowprops={"arrowstyle": "->", "color": "#f87171", "lw": 1.2},
            )
        ax_wp.set_ylim(-4, 104)
        # Plot actual game-end outcome marker at T_end (keeps model curve result-blind)
        outcome = wp_exp.get("outcome")
        if outcome in ("WIN", "LOSS") and wp_mins:
            end_x = length / 60.0
            end_y = 100.0 if outcome == "WIN" else 0.0
            end_col = "#22c55e" if outcome == "WIN" else "#ef4444"
            ax_wp.plot([wp_mins[-1], end_x], [wp_pct[-1], end_y], color=end_col, ls=":", lw=1.6, alpha=0.85)
            ax_wp.scatter([end_x], [end_y], color=end_col, marker="*", s=140, zorder=6, label=f"Actual Result: {outcome} @ {mmss(length)}")
            ax_wp.annotate(
                f"GG ({outcome})",
                xy=(end_x, end_y),
                xytext=(max(0.5, end_x - 1.3), 86.0 if outcome == "WIN" else 10.0),
                fontsize=8,
                fontweight="bold",
                color=end_col,
                arrowprops={"arrowstyle": "->", "color": end_col, "lw": 1.1},
            )
        ax_wp.set_ylabel(f"{our_name} Win %")
        ax_wp.set_title(
            f"{our_name} Win Probability vs {enemy_name}  |  pre-75%: {wp_exp['pre75_win_prob']:.0%}  |  "
            f"Flags: {', '.join(wp_exp['pre75_flags']) or 'NONE'}"
        )
        ax_wp.legend(loc="upper left", fontsize=8)

    # 1. Army Value
    ax = axes[0][0]
    ax.plot(mins, our_army, color="#38bdf8", lw=2.2, label=our_name)
    ax.plot(mins, en_army, color="#f97316", lw=2.2, label=enemy_name)
    ax.fill_between(mins, our_army, en_army, where=[a >= b for a, b in zip(our_army, en_army)], color="#38bdf8", alpha=0.15)
    ax.fill_between(mins, our_army, en_army, where=[a < b for a, b in zip(our_army, en_army)], color="#f97316", alpha=0.15)
    ax.set_title("Army Value (Minerals + Gas)")
    ax.legend(loc="upper left", fontsize=8)

    # 2. Workers & Bases
    ax = axes[0][1]
    ax.plot(mins, our_wkrs, color="#38bdf8", lw=2.2, label=f"{our_name} Workers")
    ax.plot(mins, en_wkrs, color="#f97316", lw=2.2, label=f"{enemy_name} Workers")
    ax2 = ax.twinx()
    ax2.step(mins, our_bases, where="post", color="#7dd3fc", ls="--", lw=1.4, label=f"{our_name} Bases")
    ax2.step(mins, en_bases, where="post", color="#fdba74", ls="--", lw=1.4, label=f"{enemy_name} Bases")
    ax2.set_ylabel("Bases", color="#cbd5e1", fontsize=8)
    ax.set_title("Workers & Base Count")
    ax.legend(loc="upper left", fontsize=8)

    # 3. Collection Rate
    ax = axes[1][0]
    ax.plot(mins, our_inc, color="#38bdf8", lw=2.2, label=f"{our_name} Income/min")
    ax.plot(mins, en_inc, color="#f97316", lw=2.2, label=f"{enemy_name} Income/min")
    ax.set_title("Total Collection Rate (Min + Gas / min)")
    ax.legend(loc="upper left", fontsize=8)

    # 4. Tech / Building Value
    ax = axes[1][1]
    ax.plot(mins, our_tech, color="#a78bfa", lw=2.2, label=f"{our_name} Tech/Buildings")
    ax.plot(mins, en_tech, color="#fb923c", lw=2.2, label=f"{enemy_name} Tech/Buildings")
    ax.fill_between(mins, our_tech, en_tech, where=[a >= b + 500 for a, b in zip(our_tech, en_tech)], color="#ef4444", alpha=0.22, label="Tech Sprawl (+500)")
    ax.set_title("Tech & Building Investment (Tech Sprawl Check)")
    ax.legend(loc="upper left", fontsize=8)

    # 5. Supply Used vs Cap
    ax = axes[2][0]
    ax.plot(mins, our_sup, color="#38bdf8", lw=2.2, label=f"{our_name} Supply Used")
    ax.plot(mins, our_cap, color="#94a3b8", ls="--", lw=1.6, label=f"{our_name} Supply Cap")
    ax.plot(mins, en_sup, color="#f97316", lw=1.8, alpha=0.85, label=f"{enemy_name} Supply Used")
    ax.fill_between(mins, our_sup, our_cap, where=[(c - u) >= 20 and c < 200 for u, c in zip(our_sup, our_cap)], color="#eab308", alpha=0.2, label="Supply Overbuild (+20)")
    ax.set_title("Supply Used vs Supply Cap")
    ax.set_xlabel("Game Time (min)")
    ax.legend(loc="upper left", fontsize=8)

    # 6. Cumulative Trade Efficiency
    ax = axes[2][1]
    ax.plot(mins, cum_killed, color="#4ade80", lw=2.2, label=f"{enemy_name} Army Lost")
    ax.plot(mins, cum_lost, color="#f87171", lw=2.2, label=f"{our_name} Army Lost")
    ax.fill_between(mins, cum_killed, cum_lost, where=[k >= l for k, l in zip(cum_killed, cum_lost)], color="#4ade80", alpha=0.15)
    ax.fill_between(mins, cum_killed, cum_lost, where=[k < l for k, l in zip(cum_killed, cum_lost)], color="#f87171", alpha=0.15)
    ax.set_title(f"Cumulative Army Value Lost ({our_name} vs {enemy_name})")
    ax.set_xlabel("Game Time (min)")
    ax.legend(loc="upper left", fontsize=8)

    fig.suptitle(f"SC2 Replay Metrics: {our_name} vs {enemy_name} — {os.path.basename(r.filename)} ({r.map_name}, {mmss(length)} game time)", fontsize=12, color="#f8fafc", fontweight="bold")
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    plt.savefig(out_png, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"\nSaved metrics plot: {out_png}")


def _fmt(counter):
    return ", ".join(f"{n}x{name}" for name, n in counter.most_common(6)) or "-"


if __name__ == "__main__":
    main()
