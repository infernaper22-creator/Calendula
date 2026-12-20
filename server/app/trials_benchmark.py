"""Offline-only local career and Team Trials measurements.

Imported only by the isolated worker, never by a web request.
"""
from __future__ import annotations

import random

from . import master_data as md, state, training_formula
from .handlers import independent_training_controller as controller
from .handlers import single_mode_team as sm, team_stadium as ts, trained_chara as tc
from .scenarios.base import restricted_support_cards


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def choose_trainees(now, rng):
    rows = [dict(r) for r in md.query("""
        SELECT c.id AS card_id,c.chara_id,c.default_rarity,r.*
        FROM card_data c JOIN chara_data d ON d.id=c.chara_id
        JOIN card_rarity_data r ON r.card_id=c.id AND r.rarity=c.default_rarity
        WHERE d.start_date<=? AND c.limited_chara=0 AND c.default_rarity<=3
        AND EXISTS(SELECT 1 FROM single_mode_route m WHERE m.chara_id=c.chara_id)
        ORDER BY c.default_rarity,c.id
    """, (now,))]
    # Prefer low base rarity and original outfits. Chara release alone does
    # not establish costume release, so only the original card (suffix 01).
    rows = [r for r in rows if r["card_id"] % 100 == 1]
    slots = [d for d in (5, 1, 4, 2, 3) for _ in range(3)]
    def candidates(d):
        pool = [r for r in rows if r[ts._GROUND_COLUMN[d]] >= 5 and
                r[ts._DISTANCE_TYPE_COLUMN[d]] >= 5]
        rng.shuffle(pool)
        pool.sort(key=lambda r: (r[ts._GROUND_COLUMN[d]] + r[ts._DISTANCE_TYPE_COLUMN[d]],
                                 -r["default_rarity"]), reverse=True)
        return pool
    pools = {d: candidates(d) for d in set(slots)}
    # Bipartite matching: never reuse a character between distances.
    assigned = {}
    def place(i, seen):
        for r in pools[slots[i]]:
            cid = r["chara_id"]
            if cid in seen:
                continue
            seen.add(cid)
            if cid not in assigned or place(assigned[cid][0], seen):
                assigned[cid] = (i, r)
                return True
        return False
    for i in range(len(slots)):
        require(place(i, set()), "not enough distinct compatible released trainees")
    return sorted(((slots[i], r) for i, r in assigned.values()), key=lambda x:x[0])


def support_collection(now, scenario, rng, cohort):
    rows = [dict(r) for r in md.query("SELECT * FROM support_card_data WHERE start_date<=? ORDER BY id", (now,))
            if r["id"] not in restricted_support_cards(scenario)]
    # Fixed collection budget per simulated trainer; mix by rarity, not future cards.
    counts = {1: 18, 2: 12, 3: 4} if cohort == "entry" else {1: 25, 2: 24, 3: 14}
    result = []
    for rarity, n in counts.items():
        pool = [r for r in rows if r["rarity"] == rarity]
        rng.shuffle(pool)
        for r in pool[:n]:
            lb = rng.randint(0, 2) if cohort == "entry" else rng.randint(2, 4)
            if rarity == 3 and cohort == "entry":
                lb = rng.randint(0, 1)
            limit = md.query_one("SELECT * FROM support_card_limit WHERE rarity=?", (rarity,))
            level = int(limit["limit_"+str(lb)])
            exp = md.query_one("SELECT total_exp FROM support_card_level WHERE rarity=? AND level=?", (rarity,level))
            require(exp is not None, "support level not in master")
            result.append({**r, "support_card_id":r["id"], "limit_break_count":lb, "exp":exp["total_exp"]})
    return result


def card_quality(row):
    level=training_formula.card_level(row["id"],row.get("exp",0),row["limit_break_count"])
    # Actual released card effect tables, not a hardcoded tier list.
    return (row["rarity"] + .35*row["limit_break_count"] +
            .05*training_formula.master_effect(row["id"],1,level) +
            .08*training_formula.master_effect(row["id"],8,level))


def choose_deck(collection, trainee, distance, rng, count=6):
    # Training command codes: speed 101, stamina 102, power 103, guts 105, wit 106.
    desired = [101, 101, 102 if distance in (3,4) else 103, 103, 106, 106]
    available = [r for r in collection if r["chara_id"] != trainee["chara_id"]]
    result, used = [], set()
    for command in desired[:count]:
        pool = [r for r in available if r["chara_id"] not in used]
        require(pool, "not enough distinct usable supports")
        r = max(pool, key=lambda x: (int(x["command_id"] == command),
                                     card_quality(x) + rng.random()))
        result.append(r["id"])
        used.add(r["chara_id"])
    return result


def buy_skills(viewer, ci, now):
    tips = {(t["group_id"], t["rarity"]): t.get("level",0) for t in ci.get("skill_tips_array",[]) }
    owned = {s["skill_id"] for s in ci.get("skill_array",[])}
    groups = {md.skill_tip_key(s)[0] for s in owned}
    budget = int(ci.get("skill_point",0))
    candidates = []
    # Only ordinary single-mode skills whose group/rarity hint was actually earned.
    for r in md.query("""SELECT s.id,s.group_id,s.rarity,s.grade_value FROM skill_data s
          JOIN single_mode_skill_need_point p ON p.id=s.id
          WHERE s.start_date<=? AND s.end_date>? AND s.disable_singlemode=0
          AND s.rarity=1 AND p.need_skill_point>0 AND p.solvable_type=0""",(now,now)):
        if (r["group_id"],r["rarity"]) not in tips or r["group_id"] in groups or r["id"] in owned:
            continue
        cost = sm._skill_purchase_cost(r["id"],tips,ci.get("condition_array",[]))
        if cost>0:
            candidates.append((r["grade_value"]/cost, r["id"],r["group_id"],cost))
    purchases=[]
    for _,sid,g,cost in sorted(candidates, reverse=True):
        if g not in groups and cost <= budget:
            groups.add(g); budget-=cost; purchases.append({"skill_id":sid,"level":1})
    if purchases:
        require(controller._response_ok(sm.handle_gain_skills({"viewer_id":viewer,
                "gain_skill_info_array":purchases})), "skill purchase refused")


def loan_card(now,scenario,trainee,collection,deck,rng):
    used={r["chara_id"] for r in collection if r["id"] in deck}|{trainee["chara_id"]}
    barred=restricted_support_cards(scenario)
    max_level=md.query_one("SELECT limit_4 FROM support_card_limit WHERE rarity=3")["limit_4"]
    exp=md.query_one("SELECT total_exp FROM support_card_level WHERE rarity=3 AND level=?",(max_level,))["total_exp"]
    pool=[{**dict(r),"limit_break_count":4,"exp":exp} for r in md.query(
        "SELECT * FROM support_card_data WHERE rarity=3 AND start_date<=? ORDER BY id",(now,))
        if r["chara_id"] not in used and r["id"] not in barred and r["command_id"] in (101,106)]
    require(pool,"no eligible maxed SSR loan")
    best=max(pool,key=lambda r:card_quality(r)+rng.random())
    return {"support_card_id":best["id"],"limit_break_count":4,"exp":exp}


def train_team(scenario, now, rng, cohort, index, progress, partial=None, save_partial=None):
    viewer = str(-10000-index)
    collection = support_collection(now,scenario,rng,cohort)
    cards = [{k:r[k] for k in ("support_card_id","limit_break_count","exp")} for r in collection]
    roster, slots = [], []
    trainees = choose_trainees(now,rng)
    if partial:
        roster, slots = list(partial["roster"]), list(partial["slots"])
        require(len(roster) == len(slots) <= len(trainees), "invalid partial team")
        rng.setstate(_tuple_tree(partial["rng"]))
    for i,(distance,trainee) in enumerate(trainees):
        if i < len(roster):
            continue
        random.seed(rng.getrandbits(63))
        state.save_state(viewer, {"support_card_collection":cards, tc.ROSTER_KEY:roster,
                                  tc.ROSTER_VERSION_KEY:tc.ROSTER_VERSION})
        deck=choose_deck(collection,trainee,distance,rng,count=5)
        loan=loan_card(now,scenario,trainee,collection,deck,rng)
        start = {"card_id":trainee["card_id"],"rarity":trainee["default_rarity"],"talent_level":1,
                 "scenario_id":scenario,"support_card_ids":deck,
                 "friend_support_card_info":{"viewer_id":-9999,"support_card_id":loan["support_card_id"]},"succession_trained_chara_id_1":0,
                 "succession_trained_chara_id_2":0}
        # Synthetic loan only inside the isolated process. No real social/account
        # lookup or mutation. The actual support array/start logic still runs.
        orig=sm._lent_card
        sm._lent_card=lambda v,info,sid: loan if v==viewer and sid==loan["support_card_id"] else {}
        try:
            require(controller._response_ok(sm.handle_start({"viewer_id":viewer,"start_chara":start})),
                    "career start refused")
        finally:
            sm._lent_card=orig
        full=state.get_state(viewer)
        ci=full[sm.STATE_KEY]["data"]["chara_info"]
        require(len(ci.get("support_card_array",[]))==6 and
                all(x.get("exp")==next(c["exp"] for c in [loan,*cards] if c["support_card_id"]==x["support_card_id"])
                    for x in ci["support_card_array"]), "career deck differs from benchmark collection")
        full["idle_single_mode_run"]={"simulation_active":True,"simulation_complete":False,"consecutive_races":0}
        state.save_state(viewer,full)
        outcome=controller.simulate(viewer, {"training_policy_param_rate_set_id":3,
                                            "priority_skill_array":[],"race_array":[]})
        full=state.get_state(viewer); career=full[sm.STATE_KEY]; ci=career["data"]["chara_info"]
        require(outcome.get("completed") is True and controller._career_is_over(ci), "incomplete career")
        buy_skills(viewer,ci,now)
        full=state.get_state(viewer)
        rec=tc.build_trained_chara_from_career(viewer,full[sm.STATE_KEY],start,roster,full_state=full)
        require(rec.get("rank_score",0)>0,"invalid career rating")
        roster.append(rec)
        style=max(range(1,5),key=lambda s:rec.get(ts._STYLE_COLUMN[s],0))
        slots.append({"distance_type":distance,"member_id":1+sum(s["distance_type"]==distance for s in slots),
                      "trained_chara_id":rec["trained_chara_id"],"running_style":style})
        if save_partial:
            save_partial({"roster": roster, "slots": slots, "rng": rng.getstate()})
        progress(f"{cohort} team {index}: career {i+1}/15 rating={rec['rank_score']}")
    return {"viewer":viewer,"roster":roster,"slots":slots,"cards":cards,
            "ep":ts._team_evaluation_point(slots,tc_roster(roster))}


def tc_roster(roster):
    return {r["trained_chara_id"]:r for r in roster}


def match(a,b,rng,team_class):
    viewer=a["viewer"]; opp=b["viewer"]
    # Fresh isolated state each attempt. Use the actual frame selection and scoring
    # endpoints. Opponent is another measured team, never a manufactured score.
    full={tc.ROSTER_KEY:a["roster"],tc.ROSTER_VERSION_KEY:tc.ROSTER_VERSION,
          "support_card_collection":a["cards"]}
    st=ts._team_stadium_state(full)
    st.update(team_class=team_class,team_data_array=a["slots"],term_id=ts._term_id())
    offer={"opponent_viewer_id":int(opp),"strength":2,"winning_reward_guarantee_status":0}
    st["pending_offers"]={"candidates":{opp:{"team_data_array":b["slots"],"roster":b["roster"],
        "team_class":team_class,"evaluation_point":b["ep"]}}, "offers":[offer],
        "term_id":ts._term_id(),"seed":rng.getrandbits(63)}
    state.save_state(viewer,full)
    require(controller._response_ok(ts.handle_decide_frame_order({"viewer_id":viewer,
        "opponent_viewer_id":int(opp),"opponent_strength":2})), "benchmark selection failed")
    response=ts.handle_start({"viewer_id":viewer,"item_id_array":[]})
    require(controller._response_ok(response),"benchmark match refused")
    saved=state.get_state(viewer)[ts.TEAM_STADIUM_STATE_KEY]["current_match"]
    rounds=saved["rounds"]
    require(len(rounds)==5,"incomplete five-race match")
    return int(ts._completed_match_total(rounds,b["ep"])[0])


def _tuple_tree(value):
    return tuple(_tuple_tree(x) for x in value) if isinstance(value, (list, tuple)) else value


def run(scenario,now,teams,matches,seed,progress=print,checkpoint=None,fingerprint=None):
    """Resume completed synthetic teams/match batches for the same input hash."""
    import json
    from pathlib import Path
    from . import trials_calibration as cal
    ts._current_term_state=lambda:1  # offline races may run during maintenance
    from .simulation import race_simulator
    old=race_simulator.run_races
    race_simulator.run_races=lambda jobs:old(jobs,max_workers=1)
    saved={"fingerprint":fingerprint,"teams":{},"matches":{}}
    if checkpoint:
        try:
            prev=json.loads(Path(checkpoint).read_text(encoding="utf-8"))
            if prev.get("fingerprint")==fingerprint:
                saved=prev
        except (OSError,ValueError,TypeError):
            pass
    def commit():
        if checkpoint:
            cal.atomic_json(checkpoint,saved)
    partials = saved.setdefault("partial_teams", {})
    cohorts={}
    for cohort in ("entry","established"):
        pool=[]
        for i in range(teams):
            key=f"{cohort}:{i}"
            if key not in saved["teams"]:
                local_rng=random.Random(int(cal.fingerprint({"seed":seed,"team":key})[:16],16))
                def save_partial(value):
                    partials[key] = value
                    commit()
                saved["teams"][key]=train_team(scenario,now,local_rng,cohort,
                    i+(0 if cohort=="entry" else teams),progress,
                    partial=partials.get(key), save_partial=save_partial)
                partials.pop(key, None)
                commit()
            pool.append(saved["teams"][key])
        cohorts[cohort]=pool
    result={}
    for cohort, pool in cohorts.items():
        team_class=5 if cohort=="entry" else 6
        result[cohort]=[]
        for index,a in enumerate(pool):
            key=f"{cohort}:{index}"
            rivals=sorted((b for b in pool if a is not b),key=lambda b:abs(b["ep"]-a["ep"]))
            scores=saved["matches"].setdefault(key,[])
            for i in range(len(scores),matches):
                rng=random.Random(int(cal.fingerprint({"seed":seed,"match":key,"i":i})[:16],16))
                scores.append(match(a,rivals[i%len(rivals)],rng,team_class))
                commit()
            result[cohort].append({"scores":scores,"career_ratings":[r["rank_score"] for r in a["roster"]],
                                   "team_rating":a["ep"]})
            progress(f"{cohort}: team rating={a['ep']}, weekly sample max={max(scores)}")
    return result
