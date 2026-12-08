"""Deep loss analysis: why did the bot lose the battles, not just the game?

game_report answers "was macro ok?". This answers the next question -- what
happened in the FIGHTS. It reconstructs, for both players, army value/supply,
composition, and upgrades over time from unit births/deaths, finds the decisive
engagements (death spikes), and reports the state going into each: army balance,
composition matchup, and upgrade deficit -- then a root-cause summary.

    python analysis/loss_analysis.py <replay> [our_pid]   (default pid 1)

Costs are minerals+gas; army value is the sum over alive army units.
"""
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
    "Archon": (175, 275, 4), "Observer": (25, 75, 1), "WarpPrism": (250, 0, 2),
    "Phoenix": (150, 100, 2), "VoidRay": (250, 150, 4), "Oracle": (150, 150, 3),
    "Carrier": (350, 250, 6), "Tempest": (250, 175, 5), "Mothership": (400, 400, 8),
    # Zerg
    "Drone": (50, 0, 1), "Zergling": (25, 0, 1), "Baneling": (50, 25, 1),
    "Roach": (75, 25, 2), "Ravager": (100, 100, 3), "Hydralisk": (100, 50, 2),
    "LurkerMP": (150, 150, 3), "Mutalisk": (100, 100, 2), "Corruptor": (150, 100, 2),
    "BroodLord": (300, 250, 4), "Ultralisk": (300, 200, 6), "Infestor": (100, 150, 2),
    "Queen": (150, 0, 2), "Overlord": (100, 0, 0), "Overseer": (150, 50, 0),
    "SwarmHostMP": (100, 75, 3), "Viper": (100, 200, 3),
    # Terran
    "SCV": (50, 0, 1), "Marine": (50, 0, 1), "Marauder": (100, 25, 2),
    "Reaper": (50, 50, 1), "Ghost": (150, 125, 3), "Hellion": (100, 0, 2),
    "Hellbat": (100, 0, 2), "WidowMine": (75, 25, 2), "SiegeTank": (150, 125, 3),
    "Cyclone": (150, 100, 3), "Thor": (300, 200, 6), "VikingFighter": (150, 75, 2),
    "Medivac": (100, 100, 2), "Liberator": (150, 150, 3), "Banshee": (150, 100, 3),
    "Raven": (100, 200, 2), "Battlecruiser": (400, 300, 6),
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
    path = sys.argv[1]
    ours = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    theirs = 2 if ours == 1 else 1
    r, units, stats, upgrades = load(path)
    length = int(r.game_length.seconds)

    print(f"# Loss analysis: {os.path.basename(path)}  ({r.map_name}, {r.game_length})")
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
    _print_macro_forensics(r, units, stats, ours, theirs, length, eco_behind, behind_since)


ROBO_UNITS = {"Immortal", "Colossus", "Observer", "WarpPrism", "Disruptor"}
STARGATE_UNITS = {"Oracle", "Phoenix", "VoidRay", "Tempest", "Carrier", "Mothership"}
TH_NAMES = {"Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "Hatchery", "Lair", "Hive"}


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


def _fmt(counter):
    return ", ".join(f"{n}x{name}" for name, n in counter.most_common(6)) or "-"


if __name__ == "__main__":
    main()
