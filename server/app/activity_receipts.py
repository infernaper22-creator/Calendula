"""Local activity accounting. No request may write another profile's progress."""
from . import state

KEY = "local_activity_receipts"


def _identity(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and len(value) <= 20 and value.isascii() and value.isdecimal() and int(value) > 0:
        return str(int(value))
    return None


def record(full_state, actor, owner, kind, object_id=None):
    actor, owner = _identity(actor), _identity(owner)
    if not actor or not owner or actor == owner:
        return
    if kind not in ("loan", "invitation"):
        raise ValueError("unknown activity")
    entries = full_state.setdefault(KEY, {}).setdefault(owner, {})
    if kind == "loan":
        entries["loans"] = entries.get("loans", 0) + 1
    else:
        tid = _identity(object_id)
        if tid:
            ids = entries.setdefault("invitations", [])
            if tid not in ids:
                ids.append(tid)


def count(owner, kind):
    owner = _identity(owner)
    if not owner:
        return 0
    total = 0
    for actor, receipts in state.all_states_for_key(KEY).items():
        if _identity(actor) == owner or not isinstance(receipts, dict):
            continue
        entry = receipts.get(owner) or {}
        if kind == "loan":
            total += entry.get("loans", 0)
        elif kind == "invitation":
            total += len(set(entry.get("invitations", [])))
    return total
