"""Anniversary exchange shops and login-bonus schedules.

The immutable master and server-side enforcement use the same policy and stock
rows, so a client with an older pack cannot buy a suppressed anniversary item
or receive a disabled login reward. No account data is modified here.
"""
from datetime import datetime

LOGIN_TYPES = {1: "Normal Login Bonus", 2: "Start Dash Bonus",
               3: "Campaign Login Bonus", 4: "Multiple Step Bonus",
               5: "Comeback Bonus"}
_DATE_FORMAT = "%Y/%m/%d %H:%M:%S"
_EXPIRED = ("1970/01/01 00:00:01", "1970/01/01 00:00:02")


def parse_date(value):
    """Match the existing login bonus clock, including nonbreaking spaces."""
    try:
        return int(datetime.strptime(str(value).strip().replace("\xa0", " "),
                                     _DATE_FORMAT).timestamp())
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def date_text(value):
    return datetime.fromtimestamp(value).strftime(_DATE_FORMAT)


def policy(cfg):
    raw = cfg.get("special_events") or {}
    if not isinstance(raw, dict):
        raw = {}
    def integer(key):
        try:
            return int(raw[key]) if raw.get(key) is not None else None
        except (TypeError, ValueError):
            return None
    disabled = raw.get("login_disabled_types") or []
    if not isinstance(disabled, (list, tuple, set)):
        disabled = []
    disabled_types = set()
    for item in disabled:
        try:
            disabled_types.add(int(item))
        except (ValueError, TypeError):
            continue
    return {
        "anniversary_id": integer("anniversary_id"),
        "anniversary_disabled": bool(raw.get("anniversary_disabled", False)),
        "anniversary_start": integer("anniversary_start"),
        "login_id": integer("login_id"),
        "login_start": integer("login_start"),
        "login_disabled_types": sorted(disabled_types & set(LOGIN_TYPES)),
    }


def configured(p):
    return bool(p["anniversary_id"] or p["anniversary_disabled"] or
                p["login_id"] or p["login_disabled_types"])


def _has(connection, table, columns):
    return set(columns) <= {r[1] for r in connection.execute(f'PRAGMA table_info("{table}")')}


def anniversary_rows(connection):
    if not _has(connection, "item_exchange_top", ("id", "is_anniv_shop_top", "start_date", "end_date")):
        return []
    return [dict(r) for r in connection.execute(
        "SELECT * FROM item_exchange_top WHERE is_anniv_shop_top<>0 ORDER BY start_date,id")]


def login_rows(connection):
    if not _has(connection, "login_bonus_data", ("id", "type", "start_date", "end_date")):
        return []
    return [dict(r) for r in connection.execute("SELECT * FROM login_bonus_data")]


def login_groups(rows):
    groups = {}
    for row in rows:
        kind = int(row["type"])
        if kind not in (3, 4):
            continue
        key = (kind, int(row.get("group_id") or row["id"])) if kind == 4 else (kind, row["id"])
        groups.setdefault(key, []).append(row)
    result = {}
    for group in groups.values():
        group.sort(key=lambda r: (r.get("step", 0), r["id"]))
        result[group[0]["id"]] = group
    return result


def anniversary_window(row, p, overwrite_all):
    selected = p["anniversary_id"]
    if p["anniversary_disabled"] or (overwrite_all and selected is None):
        return None
    if selected is None:
        return (int(row["start_date"]), int(row["end_date"]))
    if row["id"] != selected or p["anniversary_start"] is None:
        return None
    start = int(p["anniversary_start"])
    return start, start + max(1, int(row["end_date"]) - int(row["start_date"]))


def login_windows(rows, p, overwrite_all):
    """id -> text window or None. Multiple-step group is shifted together."""
    groups = login_groups(rows)
    selected = groups.get(p["login_id"], [])
    selected_ids = {r["id"] for r in selected}
    starts = [parse_date(r["start_date"]) for r in selected]
    delta = None
    if starts and all(x is not None for x in starts) and p["login_start"] is not None:
        delta = int(p["login_start"]) - min(starts)
    result = {}
    for row in rows:
        kind = int(row["type"])
        ident = row["id"]
        if kind in p["login_disabled_types"]:
            result[ident] = None
        elif kind in (3, 4) and (overwrite_all or p["login_id"] is not None):
            start, end = parse_date(row["start_date"]), parse_date(row["end_date"])
            if ident in selected_ids and delta is not None and start is not None and end is not None:
                result[ident] = (date_text(start + delta), date_text(end + delta))
            else:
                result[ident] = None
        else:
            result[ident] = (row["start_date"], row["end_date"])
    return result


def apply(connection, p, overwrite_all=False):
    """Modify only private master. Expire competitor rows, never delete IDs."""
    if p["anniversary_disabled"] or p["anniversary_id"] is not None or overwrite_all:
        for row in anniversary_rows(connection):
            window = anniversary_window(row, p, overwrite_all) or (1, 2)
            connection.execute("UPDATE item_exchange_top SET start_date=?,end_date=? WHERE id=?",
                               (*window, row["id"]))
            # A selected anniversary exposes all its products for its new
            # window; preserve IDs and purchase limits, not release phases.
            if _has(connection, "item_exchange", ("item_exchange_top_id", "start_date", "end_date")):
                connection.execute("UPDATE item_exchange SET start_date=?,end_date=? WHERE item_exchange_top_id=?",
                                   (*window, row["id"]))
    if p["login_disabled_types"] or p["login_id"] is not None or overwrite_all:
        rows = login_rows(connection)
        for ident, window in login_windows(rows, p, overwrite_all).items():
            connection.execute("UPDATE login_bonus_data SET start_date=?,end_date=? WHERE id=?",
                               (*(window or _EXPIRED), ident))


def can_buy_anniversary(connection, exchange_id, cfg, now):
    """Only enforce the additional gate for anniversary items; other shops unchanged."""
    if not _has(connection, "item_exchange_top", ("is_anniv_shop_top", "start_date", "end_date")):
        return True
    row = connection.execute(
        "SELECT t.*,i.start_date AS product_start,i.end_date AS product_end "
        "FROM item_exchange i JOIN item_exchange_top t ON t.id=i.item_exchange_top_id "
        "WHERE i.id=? AND t.is_anniv_shop_top<>0", (exchange_id,)).fetchone()
    if row is None:
        return True
    row = dict(row)
    p = policy(cfg)
    window = anniversary_window(row, p, bool(cfg.get("event_overwrite_all")))
    if window is None or not window[0] <= now <= window[1]:
        return False
    if p["anniversary_id"] is not None:
        return True
    return row["product_start"] <= now <= row["product_end"]
