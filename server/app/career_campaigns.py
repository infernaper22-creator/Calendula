"""Career live-ops rules backed by the installed regional master.

Only confirmed effects are applied automatically. Hot spring odds are an
explicit private-server estimate; difficulty reward protocol is not inferred.
"""
from . import config, event_schedule, master_data as M, patch, region

MANAGED_EFFECTS = (1, 2, 3, 4, 5, 7, 9, 11, 12, 13)
DAILY_KEY = "career_campaign_daily"
# Global reset is 15 UTC; JP 05 JST.
def day(now=None):
    return (int(patch._servertime() if now is None else now)
            - (15 if region.CURRENT_REGION.get() == "global" else 20)*3600)//86400

def ledger(state):
    current = day()
    row = state.get(DAILY_KEY)
    if not isinstance(row, dict) or row.get("day") != current:
        row = state[DAILY_KEY] = {"day": current, "free_used": 0, "race_claims": {}}
    return row

def rows(effect, scenario=0, target_type=1, now=None):
    return [r for r in event_schedule.active_campaign_rows(effect, int(patch._servertime() if now is None else now))
            if r["target_type"] == target_type and r["target_id"] in (0, scenario)]

def value(effect, scenario=0, default=0, target_type=1):
    row = max(rows(effect, scenario, target_type),
              key=lambda r:(bool(r["target_id"]), r["start_time"], r["campaign_id"]), default=None)
    return int(row["effect_value_1"]) if row else default

def free_allowance(base=1):
    return base + max(0, value(12))

def free_used(state):
    return int(ledger(state).get("free_used", 0))

def consume_free(state, ctx):
    l = ledger(state)
    l["free_used"] = int(l.get("free_used", 0)) + 1
    ctx["continue_free_used"] = int(ctx.get("continue_free_used") or 0) + 1

def raffle_weights(prizes, scenario):
    if not rows(7, scenario):
        return list(prizes)
    # No official numeric rate in the supplied master or notices. 10% is an
    # estimate relative to the existing 5%; preserve conditional other odds.
    try:
        pct = float(config.get("hot_spring_campaign_ticket_percent", 10))
    except (ValueError, TypeError):
        pct = 10
    if not 5 < pct <= 100:
        pct = 10
    other = sum(w for i,w,e in prizes if i != 1)
    return [(i, pct if i == 1 else w*(100-pct)/other, e) for i,w,e in prizes]

def bond_points(amount, scenario=0, target_type=1):
    # Round down; master specifies percentage, not rounding.
    return int(amount)*value(11, scenario, 100, target_type)//100

def race_rewards(state, program, rank, scenario, rng):
    """First participation daily earns type 1, win earns weighted type 2.
    Return ordinary item rows; caller's existing race settlement credits them.
    No extra invented response structures."""
    if not program or not M.has_table("campaign_single_race_add_data") or not M.has_table("campaign_single_race_add_reward"):
        return []
    claims = ledger(state).setdefault("race_claims", {})
    rewards = []
    # Historical campaigns sometimes reuse the same race and prize mapping.
    # A claim under any old mapping for this program is still a claim today.
    program_claim_key = "program:" + str(program)
    alias_keys = [str(r["id"]) for r in M.query(
        "SELECT id FROM campaign_single_race_add_data WHERE race_program_id=?", (program,))]
    for c in rows(9, scenario):
        mappings = M.query("SELECT * FROM campaign_single_race_add_data WHERE race_additional_id=? AND race_program_id=?",
                           (c["effect_value_1"], program))
        for m in mappings:
            key = str(m["id"])
            already = max([int(claims.get(program_claim_key, 0))] +
                          [int(claims.get(alias, 0)) for alias in alias_keys])
            if already >= int(m["reward_limit"]):
                continue
            data = M.query("SELECT * FROM campaign_single_race_add_reward WHERE race_additional_reward_id=? ORDER BY id",
                           (m["race_additional_reward_id"],))
            for r in data:
                if r["reward_type"] == 1 and rng.randrange(10000) < r["reward_rate"]:
                    rewards.append({"item_type":r["item_category"],"item_id":r["item_id"],"item_num":r["reward_value"]})
            if rank == 1:
                roll = rng.randrange(10000)
                for r in data:
                    if r["reward_type"] != 2:
                        continue
                    roll -= r["reward_rate"]
                    if roll < 0:
                        rewards.append({"item_type":r["item_category"],"item_id":r["item_id"],"item_num":r["reward_value"]})
                        break
            claims[key] = already+1
            claims[program_claim_key] = already+1
    return rewards

def difficulty_row(start):
    selection = start.get("selected_difficulty_info") or {}
    if not isinstance(selection, dict):
        return None
    try:
        mode = int(selection.get("difficulty_id") or 0)
        level = int(selection.get("difficulty") or 0)
    except (ValueError,TypeError):
        return None
    if not mode or not M.has_table("single_mode_difficulty_data"):
        return None
    return M.query_one("SELECT * FROM single_mode_difficulty_data WHERE difficulty_id=? AND difficulty=?", (mode,level))

def validate_difficulty(start):
    selection = start.get("selected_difficulty_info") or {}
    if not isinstance(selection,dict):
        return False
    try:
        mode = int(selection.get("difficulty_id") or 0)
    except (ValueError,TypeError):
        return False
    if not mode:
        return True
    row = difficulty_row(start)
    if row is None:
        return False
    return any(r["effect_value_1"] == mode for r in rows(3, int(start.get("scenario_id") or 0)))

def apply_difficulty(opponents, start):
    """Apply the master rate to the rivals only; never to trainee gains.
    The extra skill, special flags, gauge and unlock rules need protocol
    evidence. This helper implements only the documented race stat effect."""
    row = difficulty_row(start)
    if row is None:
        return
    rate = int(row["difficulty_rate"] or 10000)
    for opp in opponents:
        for stat in ("speed","stamina","power","guts","wiz"):
            if stat in opp:
                opp[stat] = max(1, round(opp[stat] * rate / 10000))
        if row["difficulty_motivation"]:
            opp["motivation"] = int(row["difficulty_motivation"])

def retry_disabled(start):
    row = difficulty_row(start)
    # Verified explicitly for Showtime Level 5, not other special flags.
    return bool(row and row["difficulty_id"] in (1001,1003) and row["continue_flag"] == 1)
