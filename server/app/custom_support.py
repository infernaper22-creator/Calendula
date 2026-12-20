"""Optional, revisioned support cards. Stock requests never open a custom master.

Definitions live separately from viewer saves and the downloaded game master.
The HTTP adapter establishes a request-local pack capability; game handlers
continue using their usual master queries. All published artifacts are immutable.
"""
from __future__ import annotations

import base64
import contextvars
import logging
import copy
import functools
import hashlib
import json
import secrets
import sqlite3
import struct
import threading
import time
import zlib
from contextlib import contextmanager, closing, ExitStack
from datetime import datetime
from pathlib import Path

from . import region

PROTOCOL = 1
log = logging.getLogger("uma-server")
CURRENT_PACK = contextvars.ContextVar("custom_support_pack", default="")
_lock = threading.RLock()
_connections = threading.local()
_capabilities: dict[str, dict] = {}
_challenges: dict[str, dict] = {}
LEVEL_COLUMNS = ["init", *[f"limit_lv{i}" for i in range(5, 51, 5)]]
EFFECTS = {
    1: "Friendship bonus", 2: "Mood effect", 3: "Speed bonus", 4: "Stamina bonus",
    5: "Power bonus", 6: "Guts bonus", 7: "Wisdom bonus", 8: "Training bonus",
    9: "Initial speed", 10: "Initial stamina", 11: "Initial power", 12: "Initial guts",
    13: "Initial wisdom", 14: "Initial bond", 15: "Race bonus", 16: "Fan bonus",
    17: "Hint level", 18: "Hint frequency", 19: "Specialty priority",
    25: "Event recovery", 26: "Event effect", 27: "Failure rate reduction",
    28: "Energy cost reduction", 30: "Skill point bonus", 31: "Wisdom friendship recovery",
}
COMMANDS = {"speed": 101, "stamina": 105, "power": 102, "guts": 103, "wiz": 106}


def root() -> Path:
    return region.data_dir() / "custom_support"


def _db(write=False):
    p = root() / "definitions.sqlite3"
    if not write and not p.exists():
        return None
    if write:
        p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p) if write else p.as_uri() + "?mode=ro", uri=not write)
    try:
        c.row_factory = sqlite3.Row
        if write:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS cards(id INTEGER PRIMARY KEY, definition TEXT NOT NULL,
                    version INTEGER NOT NULL, retired INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS revisions(digest TEXT PRIMARY KEY, manifest TEXT NOT NULL,
                    created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at REAL NOT NULL,
                    action TEXT NOT NULL, card_id INTEGER, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS plugin_status(instance TEXT PRIMARY KEY,
                    viewer TEXT NOT NULL, digest TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS capabilities(token_hash TEXT PRIMARY KEY, digest TEXT NOT NULL,
                    instance TEXT NOT NULL, expires REAL NOT NULL, region TEXT NOT NULL, viewer TEXT NOT NULL);
            """)
    except BaseException:
        c.close()
        raise
    return c



def _token_hash(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def _save_capability(db, token, c):
    db.execute("INSERT OR REPLACE INTO capabilities VALUES(?,?,?,?,?,?)",
               (_token_hash(token), c["digest"], c["instance"], c["expires"], c["region"], c["viewer"]))


def _capability(token):
    """Plugin readiness by token; persisted so a server reload keeps live clients' careers playable."""
    token = str(token)
    c = _capabilities.get(token)
    if c is None and token:
        db = _db()
        if db is not None:
            try:
                r = db.execute("SELECT * FROM capabilities WHERE token_hash=?", (_token_hash(token),)).fetchone()
            except sqlite3.OperationalError:
                r = None
            finally:
                db.close()
            if r and r["expires"] > time.time():
                c = _capabilities[token] = {k: r[k] for k in ("digest", "instance", "expires", "region", "viewer")}
    return c


@contextmanager
def _writing():
    c = _db(True)
    try:
        with c:
            yield c
    finally:
        c.close()


def _audit(c, action, card_id=None, detail=None):
    c.execute("INSERT INTO audit(at,action,card_id,detail) VALUES(?,?,?,?)",
              (time.time(), action, card_id, json.dumps(detail or {}, ensure_ascii=False)))


def is_enabled() -> bool:
    c = _db()
    if c is None:
        return False
    try:
        r = c.execute("SELECT value FROM settings WHERE key='enabled'").fetchone()
        return bool(r and r[0] == "true")
    finally:
        c.close()


def _has_server_master_features(m: dict | None) -> bool:
    """Whether the active private pack contains server-event/master features.

    This is separate from the custom-support-card switch: the Hachimi plugin
    has an independent "Enable server event schedules" switch. Event-only
    packs must therefore bootstrap even when custom support cards are off.
    """
    if not isinstance(m, dict):
        return False
    return any(m.get(k) for k in ("events", "event_schedules", "daily_legend_races",
                                   "event_window_overrides", "daily_legend_trophy_windows",
                                   "daily_legend_start_overrides"))


def _transport_enabled() -> bool:
    if is_enabled():
        return True
    return _has_server_master_features(manifest())


def status() -> dict:
    c = _db()
    if c is None:
        return {"enabled": False, "digest": "", "cards": [], "sessions": [], "revisions": []}
    try:
        settings = dict(c.execute("SELECT key,value FROM settings"))
        cards = [dict(json.loads(r["definition"]), version=r["version"], retired=bool(r["retired"]))
                 for r in c.execute("SELECT * FROM cards ORDER BY id DESC")]
        sessions = [dict(r) for r in c.execute("SELECT viewer,digest,expires FROM plugin_status WHERE expires>?", (time.time(),))]
        revisions = [{"digest": r["digest"], "created": r["created"],
                      "cards": len(json.loads(r["manifest"])["cards"])}
                     for r in c.execute("SELECT * FROM revisions ORDER BY created DESC")]
        return {"enabled": settings.get("enabled") == "true", "digest": settings.get("active", ""),
                "cards": cards, "sessions": sessions, "revisions": revisions,
                "event_window_overrides": _event_window_overrides()}
    finally:
        c.close()


def manifest(digest: str | None = None) -> dict | None:
    c = _db()
    if c is None:
        return None
    try:
        if digest is None:
            r = c.execute("SELECT value FROM settings WHERE key='active'").fetchone()
            digest = r[0] if r else ""
        return _immutable_manifest(str(root() / "definitions.sqlite3"), digest)
    finally:
        c.close()


@functools.lru_cache(maxsize=64)
def _immutable_manifest(path, digest):
    c = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)
    try:
        r = c.execute("SELECT manifest FROM revisions WHERE digest=?", (digest,)).fetchone()
        # Do not cache missing revisions; callers only pass committed digests.
        return json.loads(r[0]) if r else None
    finally:
        c.close()


def known_ids() -> set[int]:
    c = _db()
    if c is None:
        return set()
    try:
        return {r[0] for r in c.execute("SELECT id FROM cards")}
    finally:
        c.close()


def definitions() -> dict[int, dict]:
    m = manifest(CURRENT_PACK.get()) if CURRENT_PACK.get() else None
    return {int(d["id"]): d for d in m["cards"]} if m else {}


def card(sid) -> dict | None:
    try:
        return definitions().get(int(sid))
    except (TypeError, ValueError):
        return None


def event_donor(sid) -> int:
    d = card(sid)
    return int(d["event_donor"]) if d else int(sid)


def digest_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


@contextmanager
def use_pack(digest: str):
    # All callers execute this synchronous scope on the owning thread. Keep
    # one SQLite handle per revision during a request/job, including nested
    # stock-master lookups, but do not pin old files between requests.
    depth = getattr(_connections, "scope_depth", 0)
    _connections.scope_depth = depth + 1
    t = CURRENT_PACK.set(digest)
    try:
        yield
    finally:
        CURRENT_PACK.reset(t)
        _connections.scope_depth = depth
        if depth == 0:
            close_connections()


def connection():
    digest = CURRENT_PACK.get()
    if not digest:
        return None
    key = (str(root()), region.CURRENT_REGION.get(), digest)
    pool = getattr(_connections, "pool", None)
    if pool is None:
        pool = _connections.pool = {}
    if key not in pool:
        m = manifest(digest)
        if not m:
            raise ValueError("Custom support revision is unavailable")
        p = root() / "packs" / digest / "master.mdb"
        if not p.is_file():
            print(f"[PRIVATE MASTER] WARNING: Active master pack missing: {p}")
            return None
        c = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, check_same_thread=False)
        try:
            c.row_factory = sqlite3.Row
            if region.PROCESS_REGION == "jp":
                from . import master_data
                master_data._overlay_english_text(c)
        except BaseException:
            c.close()
            raise
        pool[key] = c
    return pool[key]


def close_connections():
    """Release this thread's private master handles (tests and worker teardown)."""
    pool = getattr(_connections, "pool", {})
    _connections.pool = {}
    # ExitStack closes every handle, even if an earlier close raises.
    with ExitStack() as stack:
        for c in pool.values():
            stack.callback(c.close)


def template(sid: int) -> dict:
    from . import master_data as M
    with use_pack(""):
        r = M.query_one("SELECT * FROM support_card_data WHERE id=?", (sid,))
        if not r or r["support_card_type"] != 1:
            raise ValueError("Choose an existing normal training support card")
        def txt(cat):
            row = M.query_one("SELECT text FROM main.text_data WHERE category=? AND [index]=?", (cat, sid))
            return row[0] if row else ""
        effects = [dict(x) for x in M.query("SELECT * FROM support_card_effect_table WHERE id=?", (r["effect_table_id"],))]
        hints = [dict(x) for x in M.query("SELECT * FROM single_mode_hint_gain WHERE support_card_id=? ORDER BY hint_group,id", (sid,))]
        unique = M.query_one("SELECT * FROM support_card_unique_effect WHERE id=?", (sid,))
        return {"id": 0, "template": sid, "chara_id": r["chara_id"], "rarity": r["rarity"],
                "type": next((k for k, v in COMMANDS.items() if v == r["command_id"]), "speed"),
                "name": txt(77), "title": txt(76).strip("[]"), "description": txt(88),
                "event_donor": sid, "art_donor": sid, "art": "",
                "effects": [{"type": x["type"], "values": [x.get(k, -1) for k in LEVEL_COLUMNS]}
                            for x in effects if x["type"] in EFFECTS],
                "hints": [{k: x.get(k, 0) for k in ("hint_group", "hint_gain_type", "hint_value_1", "hint_value_2")}
                          for x in hints], "unique": dict(unique) if unique else None}


def _int(v, lo, hi, label):
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError(f"{label} must be an integer from {lo} to {hi}")
    return v


def validate(d: dict, require_id=False) -> dict:
    from . import master_data as M
    if not isinstance(d, dict):
        raise ValueError("A card definition is required")
    d = copy.deepcopy(d)
    d.pop("version", None)
    d.pop("retired", None)
    with use_pack(""):
        for key in ("template", "event_donor", "art_donor"):
            _int(d.get(key), 1, 99999, key)
            r = M.query_one("SELECT * FROM support_card_data WHERE id=?", (d[key],))
            if not r or r["support_card_type"] != 1:
                raise ValueError(f"{key}: select an existing normal card in this region")
            if key == "event_donor" and r["chara_id"] != d.get("chara_id"):
                raise ValueError("The event donor must feature the same character")
        _int(d.get("chara_id"), 1, 99999, "Character")
        if not M.query_one("SELECT id FROM chara_data WHERE id=?", (d["chara_id"],)):
            raise ValueError("Character is not in this region's master")
        _int(d.get("rarity"), 1, 3, "Rarity")
        if d.get("type") not in COMMANDS:
            raise ValueError("Choose a training type")
        for key, limit in (("name", 100), ("title", 150), ("description", 2000)):
            value = d.get(key, "")
            if not isinstance(value, str) or len(value) > limit or "\0" in value:
                raise ValueError(f"{key}: maximum {limit} characters")
            d[key] = value.strip()
        if not d["name"] or not d["title"]:
            raise ValueError("Name and title are required")
        sid = _int(d.get("id", 0), 0, 99999, "Card ID")
        if require_id and not sid:
            raise ValueError("Save the draft to allocate its ID first")
        if sid and (sid // 10000 != d["rarity"] or not 9000 <= sid % 10000 <= 9999):
            raise ValueError("Custom IDs use the rarity's reserved 9000–9999 suffix")
        if sid and M.query_one("SELECT id FROM support_card_data WHERE id=?", (sid,)):
            raise ValueError("Card ID collides with the official master")
        effects = d.get("effects")
        if not isinstance(effects, list) or not effects or len(effects) > len(EFFECTS):
            raise ValueError("Invalid support effects")
        seen = set()
        for e in effects:
            if e.get("type") not in EFFECTS or e["type"] in seen:
                raise ValueError("Effects must use distinct supported types")
            seen.add(e["type"])
            values = e.get("values")
            if not isinstance(values, list) or len(values) != 11:
                raise ValueError("Each effect needs 11 level breakpoints")
            for v in values:
                _int(v, -1, {14: 100, 17: 5, 27: 100, 28: 100}.get(e["type"], 10000), EFFECTS[e["type"]])
            if all(v == -1 for v in values):
                raise ValueError("An effect needs at least one defined breakpoint")
        hints = d.get("hints", [])
        if not isinstance(hints, list) or len(hints) > 100:
            raise ValueError("Too many hint rows")
        skills, kinds = set(), {}
        for h in hints:
            g = _int(h.get("hint_group"), 1, 1000, "Hint group")
            kind = _int(h.get("hint_gain_type"), 0, 1, "Hint kind")
            if g in kinds and (kinds[g] != kind or kind == 0):
                raise ValueError("A skill hint has one row; stat rows may share a group")
            kinds[g] = kind
            val = _int(h.get("hint_value_1"), 1, 2147483647, "Hint target")
            _int(h.get("hint_value_2", 0), 0, 1000, "Hint amount")
            if kind == 0:
                if val in skills or not M.query_one("SELECT id FROM skill_data WHERE id=?", (val,)):
                    raise ValueError("Hints must use distinct existing skills in this region")
                skills.add(val)
            elif val not in (1, 2, 3, 4, 5, 30):
                raise ValueError("Stat hints target speed, stamina, power, guts, wisdom or skill points")
        if len(skills) > 20:
            raise ValueError("The displayed skill set supports up to 20 skills")
        d["hints"] = hints
        # Unique effects are cloned from the template, not arbitrary unsupported conditions.
        original = M.query_one("SELECT * FROM support_card_unique_effect WHERE id=?", (d["template"],))
        unique = d.get("unique")
        if unique is not None:
            if not original:
                raise ValueError("This template has no unique effect to inherit")
            expected = dict(original)
            for k, v in expected.items():
                if k != "id" and unique.get(k) != v:
                    raise ValueError("Unique effects currently inherit their template's verified behavior")
            d["unique"] = expected
        art = d.get("art", "")
        if not isinstance(art, str):
            raise ValueError("Invalid artwork")
        if art:
            validate_png(art)
        d["art"] = art
        for key in ("icon_focus", "card_focus"):
            focus = d.get(key)
            if focus is None:
                continue
            if not isinstance(focus, dict):
                raise ValueError("Invalid crop")
            # Per-mille of the art: top-left corner, and size as a share of
            # the largest crop of that shape that fits.
            d[key] = {"x": _int(focus.get("x"), 0, 1000, "Crop"),
                      "y": _int(focus.get("y"), 0, 1000, "Crop"),
                      "size": _int(focus.get("size"), 100, 1000, "Crop")}
    return d


# Stock support_thumb / support_card_s textures carry their rarity frame (and
# the icon its rarity badge) baked in; the UI draws nothing over them. These
# overlays come from tools/gen_support_frames.py. Slot numbers match the
# plugin's ResourcePath hooks: 2 = thumbnail, 3 = small icon.
FRAMES_DIR = Path(__file__).resolve().parent.parent / "data" / "support_frames"
FRAMED_SLOTS = {2: "thumb", 3: "s"}


# Crop shapes (width:height). The deck/list card shows its art area at 3:4
# (measured on screen: 0.742) although the texture stores it near-square, so
# stock thumbnails hold 3:4 art squeezed sideways; ours is cropped 3:4 and
# squeezed the same way.
CROP_ASPECT = {"icon_focus": (1, 1), "card_focus": (3, 4)}


def crop_box(width, height, focus, key):
    """The part of the art a framed slot shows, in pixels. Mirrors the
    studio's crop editor (custom-support.js), defaults included."""
    aw, ah = CROP_ASPECT[key]
    # Largest crop of this shape that fits.
    full_w = min(width, height * aw // ah)
    full_h = full_w * ah // aw
    if focus:
        cw, ch = max(1, full_w * focus["size"] // 1000), max(1, full_h * focus["size"] // 1000)
        x, y = width * focus["x"] // 1000, height * focus["y"] // 1000
    elif key == "icon_focus":
        # Upper middle, where a portrait's face usually sits.
        cw, ch = full_w * 6 // 10, full_h * 6 // 10
        x, y = (width - cw) // 2, height // 20
    else:
        cw, ch = full_w, full_h
        x, y = (width - cw) // 2, 0
    x, y = max(0, min(x, width - cw)), max(0, min(y, height - ch))
    return x, y, x + cw, y + ch


def framed_slot_art(png: bytes, rarity: int, slot: int, focus=None) -> bytes | None:
    """`focus` is the draft: its icon_focus / card_focus pick the crop."""
    """Custom art laid into a stock card's frame for one framed slot."""
    import io
    from PIL import Image
    name = FRAMED_SLOTS[slot]
    frame_path = FRAMES_DIR / f"{name}_{rarity}.png"
    if not frame_path.exists():
        return None
    frame = Image.open(frame_path).convert("RGBA")
    mask = Image.open(FRAMES_DIR / f"{name}_{rarity}_mask.png").convert("L")
    art = Image.open(io.BytesIO(png)).convert("RGBA")
    key = "icon_focus" if slot == 3 else "card_focus"
    art = art.crop(crop_box(art.width, art.height, (focus or {}).get(key), key))
    box = mask.getbbox() or (0, 0) + frame.size
    # Stretched, not fitted: the crop already has the shape the game shows.
    fitted = art.resize((box[2] - box[0], box[3] - box[1]), Image.LANCZOS)
    layer = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    layer.paste(fitted, box[:2])
    layer.putalpha(mask)
    layer.alpha_composite(frame)
    out = io.BytesIO()
    layer.save(out, "PNG")
    return out.getvalue()


def validate_png(data: str) -> bytes:
    try:
        raw = base64.b64decode(data.removeprefix("data:image/png;base64,"), validate=True)
    except (ValueError, TypeError) as e:
        raise ValueError("Upload a PNG image") from e
    if len(raw) > 8 * 1024 * 1024 or raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Artwork must be a PNG smaller than 8 MB")
    # Verify chunk boundaries and CRCs; bound dimensions before Unity decodes it.
    pos, dims, end = 8, None, False
    while pos + 12 <= len(raw):
        n = struct.unpack_from(">I", raw, pos)[0]
        if pos + n + 12 > len(raw):
            raise ValueError("Truncated PNG")
        tag, payload = raw[pos + 4:pos + 8], raw[pos + 8:pos + 8 + n]
        if zlib.crc32(tag + payload) & 0xffffffff != struct.unpack_from(">I", raw, pos + 8 + n)[0]:
            raise ValueError("Invalid PNG checksum")
        if pos == 8:
            if tag != b"IHDR" or n != 13:
                raise ValueError("Invalid PNG header")
            dims = struct.unpack_from(">II", payload)
            if not all(32 <= v <= 4096 for v in dims):
                raise ValueError("Artwork dimensions must be between 32 and 4096 pixels")
        pos += n + 12
        if tag == b"IEND":
            end = n == 0 and pos == len(raw)
            break
    if not dims or not end:
        raise ValueError("Incomplete PNG")
    return raw


def save_draft(d, version=0):
    d = validate(d)
    with _lock, _writing() as c:
        sid = d["id"]
        if not sid:
            lo = d["rarity"] * 10000 + 9000
            used = {r[0] for r in c.execute("SELECT id FROM cards")}
            from . import master_data as M
            with use_pack(""):
                used |= {r[0] for r in M.query("SELECT id FROM support_card_data WHERE id>=? AND id<?", (lo, lo + 1000))}
            sid = next((i for i in range(lo, lo + 1000) if i not in used), None)
            if sid is None:
                raise ValueError("Reserved ID range is full")
            d["id"] = sid
        old = c.execute("SELECT version,retired FROM cards WHERE id=?", (sid,)).fetchone()
        if (old and old["version"] != version) or (not old and version):
            raise ValueError("This draft changed in another editor. Reload before saving.")
        if old and old["retired"]:
            raise ValueError("Retired IDs cannot be reused; duplicate the card instead")
        c.execute("INSERT INTO cards(id,definition,version) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET definition=excluded.definition,version=excluded.version",
                  (sid, json.dumps(d, ensure_ascii=False), version + 1))
        _audit(c, "save", sid, {"version": version + 1})
    return dict(d, version=version + 1, retired=False)


def retire(sid):
    with _lock, _writing() as c:
        if not c.execute("UPDATE cards SET retired=1,version=version+1 WHERE id=?", (sid,)).rowcount:
            raise ValueError("Card not found")
        _audit(c, "retire", sid)


def set_enabled(on):
    with _lock, _writing() as c:
        if on and not manifest():
            raise ValueError("Publish a valid pack first")
        c.execute("INSERT OR REPLACE INTO settings VALUES('enabled',?)", ("true" if on else "false",))
        _audit(c, "enable" if on else "disable")


def _insert(c, table, row):
    cols = [r[1] for r in c.execute(f'PRAGMA table_info("{table}")')]
    if set(row) - set(cols):
        raise ValueError(f"Unsupported {table} schema")
    names = list(row)
    quoted = ",".join('"' + k + '"' for k in names)
    c.execute(f'INSERT INTO "{table}" ({quoted}) VALUES ({",".join("?" for _ in names)})', tuple(row[k] for k in names))


def _next(c, table):
    return int(c.execute(f'SELECT COALESCE(MAX(id),0)+1 FROM "{table}"').fetchone()[0])


def _daily_legend_race_rows(connection):
    """Return event Legend Races absent from the permanent daily catalogue.

    IDs are stable and match handlers/daily_races.py: 20000 + legend_race.id.
    Only event races with an actual race_trophy association are included.
    Native daily IDs and race definitions are never replaced.
    """
    daily_cols = {r[1] for r in connection.execute("PRAGMA table_info(daily_legend_race)")}
    event_cols = {r[1] for r in connection.execute("PRAGMA table_info(legend_race)")}
    columns = [r[1] for r in connection.execute("PRAGMA table_info(daily_legend_race)")]
    if not daily_cols or not event_cols or "race_instance_id" not in daily_cols:
        raise ValueError("Master database is missing the daily/event Legend Race tables")
    if not {"race_instance_id", "id"}.issubset(event_cols):
        raise ValueError("legend_race schema is incompatible")
    if not {"race_instance_id"}.issubset({r[1] for r in connection.execute("PRAGMA table_info(race_trophy)")}):
        raise ValueError("race_trophy schema is incompatible")
    shared = [c for c in columns if c in event_cols]
    rows = connection.execute(
        "SELECT " + ",".join('r."' + c + '"' for c in shared) +
        " FROM legend_race r "
        "WHERE NOT EXISTS (SELECT 1 FROM daily_legend_race d WHERE d.race_instance_id=r.race_instance_id) "
        "AND EXISTS (SELECT 1 FROM race_trophy t WHERE t.race_instance_id=r.race_instance_id) "
        "ORDER BY r.id"
    ).fetchall()
    result = []
    for raw in rows:
        row = dict(zip(shared, raw))
        original_id = int(row["id"])
        row["id"] = 20000 + original_id
        if connection.execute("SELECT 1 FROM daily_legend_race WHERE id=? OR race_instance_id=?",
                              (row["id"], row["race_instance_id"])).fetchone():
            continue
        result.append(row)
    return result


# Use the same long display horizon as existing permanent Legend trophies.
# This is a private-master policy, not an official release schedule.
DAILY_LEGEND_TROPHY_SCHEMA = 2
_DAILY_LEGEND_TROPHY_END = "2050/01/01 0:00:00"


def _daily_legend_trophy_window_ids(connection, additions=()):
    """Find event Trophy Room rows for the permanent daily catalogue only.

    Native daily races can also retain an expired event display window.
    Preserve trophy IDs, release dates, order, and all non-daily trophies.
    """
    instances = {int(r[0]) for r in connection.execute(
        "SELECT race_instance_id FROM daily_legend_race")}
    instances.update(int(r["race_instance_id"]) for r in additions)
    horizon = datetime.strptime(_DAILY_LEGEND_TROPHY_END, "%Y/%m/%d %H:%M:%S")
    ids = []
    for rid, instance, end in connection.execute(
            "SELECT id, race_instance_id, display_end_date FROM race_trophy "
            "WHERE event_type=1 ORDER BY id"):
        if int(instance) not in instances:
            continue
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
            try:
                expires = datetime.strptime(end, fmt)
                break
            except (TypeError, ValueError):
                continue
        else:
            log.warning("Daily Legend trophy row %s: unknown display_end_date %r; preserved", rid, end)
            continue
        if expires < horizon:
            ids.append(int(rid))
    return ids


def _apply_daily_legend_trophy_windows(connection, ids):
    """Only alter the display deadline in the generated private master."""
    connection.executemany(
        "UPDATE race_trophy SET display_end_date=? WHERE id=? AND event_type=1 "
        "AND EXISTS (SELECT 1 FROM daily_legend_race d "
        "WHERE d.race_instance_id=race_trophy.race_instance_id)",
        [(_DAILY_LEGEND_TROPHY_END, rid) for rid in ids])


def _daily_legend_start_overrides(connection, server_now):
    """Native daily rows may replace previously injected event races.

    Do not let a future permanent-catalogue release hide a trophy for a
    race already available in the private event-to-daily catalogue. Match
    by race instance (not by synthetic or official daily ID). The original
    event's start is the earliest permitted date, including for future
    events. Leave native rows already available at the server clock alone.
    """
    rows = connection.execute(
        "SELECT d.id,d.race_instance_id,d.start_date,MIN(l.start_date) "
        "FROM daily_legend_race d JOIN legend_race l "
        "ON l.race_instance_id=d.race_instance_id "
        "WHERE d.start_date>? AND l.start_date>0 AND l.start_date<d.start_date "
        "AND EXISTS (SELECT 1 FROM race_trophy t "
        "WHERE t.race_instance_id=d.race_instance_id AND t.event_type=1) "
        "GROUP BY d.id,d.race_instance_id,d.start_date ORDER BY d.id",
        (int(server_now),)).fetchall()
    return [{"id": int(r[0]), "race_instance_id": int(r[1]),
             "previous_start_date": int(r[2]), "start_date": int(r[3])}
            for r in rows]


def _apply_daily_legend_start_overrides(connection, overrides):
    """Modify only the start date of existing native daily rows in the pack."""
    connection.executemany(
        "UPDATE daily_legend_race SET start_date=? "
        "WHERE id=? AND race_instance_id=? AND start_date=?",
        [(r["start_date"], r["id"], r["race_instance_id"],
          r["previous_start_date"]) for r in overrides])


def _private_master_event_marker(connection) -> dict | None:
    """Return a no-op, already-expired event row understood by protocol-1 clients.

    The shipped Hachimi plugin validates every `events` manifest entry by
    querying its row in the opened SQLite connection. A generic marker family
    would be rejected as unsupported. This marker reuses an existing expired
    Training Challenge (or Story) row with its original dates; it is not passed
    to event_schedule.apply and cannot open an event window.
    """
    now = int(time.time())
    try:
        row = connection.execute(
            "SELECT id,start_date,end_result_date FROM training_challenge_master "
            "WHERE end_result_date>0 AND end_result_date<? ORDER BY end_result_date DESC LIMIT 1",
            (now,)).fetchone()
        if row:
            return {"family": "training_challenge", "event_id": int(row[0]),
                    "start_date": int(row[1]), "end_date": int(row[2])}
    except sqlite3.Error:
        pass
    try:
        row = connection.execute(
            "SELECT story_event_id,start_date,end_date FROM story_event_data "
            "WHERE end_date>0 AND end_date<? ORDER BY end_date DESC LIMIT 1",
            (now,)).fetchone()
        if row:
            return {"family": "story_event", "event_id": int(row[0]),
                    "start_date": int(row[1]), "end_date": int(row[2])}
    except sqlite3.Error:
        pass
    return None


def _event_window_overrides() -> list[dict]:
    c = _db()
    if c is None:
        return []
    try:
        row = c.execute("SELECT value FROM settings WHERE key='event_window_overrides'").fetchone()
        return json.loads(row[0]) if row else []
    finally:
        c.close()


def _date_epoch(value: str, label: str, end_of_day=False) -> int:
    from datetime import date, datetime, time as dt_time, timezone
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a YYYY-MM-DD date")
    try:
        d = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid YYYY-MM-DD date") from exc
    dt = datetime.combine(d, dt_time(23, 59, 59) if end_of_day else dt_time.min, tzinfo=timezone.utc)
    return int(dt.timestamp())


def validate_event_window_overrides(items, connection=None) -> list[dict]:
    from . import master_data as M
    if items is None:
        items = []
    if not isinstance(items, list) or len(items) > 256:
        raise ValueError("Event window overrides must be a list of at most 256 entries")
    own = connection is None
    c = connection or M.get_connection()
    try:
        out, seen = [], set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Each event window override must be an object")
            kind = item.get("kind")
            table, id_col = (("story_event_data", "story_event_id") if kind == "story" else
                             ("transfer_event_data", "transfer_event_id") if kind == "transfer" else
                             ("campaign_data", "campaign_id") if kind in ("outing", "campaign") else
                             ("limited_exchange", "id") if kind == "limited" else (None, None))
            if not table:
                raise ValueError("Event kind must be story, transfer, limited, outing or campaign")
            try:
                event_id = int(item.get("id"))
            except (TypeError, ValueError):
                raise ValueError("Event ID must be an integer") from None
            key = (kind, event_id)
            if key in seen:
                raise ValueError(f"Duplicate {kind} event ID {event_id}")
            seen.add(key)
            row = c.execute(f'SELECT * FROM "{table}" WHERE "{id_col}"=?', (event_id,)).fetchone()
            if row is None:
                raise ValueError(f"{kind.title()} event {event_id} does not exist in this master.mdb")
            if kind == "outing":
                walking = c.execute("SELECT 1 FROM campaign_walking_data WHERE campaign_id=?", (event_id,)).fetchone()
                if walking is None:
                    raise ValueError(f"Campaign {event_id} is not a Let's Go! Uma Outing campaign")
            elif kind == "campaign":
                if int(row["effect_type_1"] or 0) not in (1, 2, 3, 4, 5, 7, 9, 11, 12, 13):
                    raise ValueError(f"Campaign {event_id} is not a supported miscellaneous event")
                if not {"start_time", "end_time"}.issubset(set(row.keys())):
                    raise ValueError(f"Campaign {event_id} has an incompatible date schema")
            else:
                required_dates = ({"notice_date", "start_date", "middle_date_01", "middle_date_02", "ending_date", "end_date"}
                                  if kind == "story" else
                                  {"pre_start_date", "start_date", "end_date"} if kind == "transfer" else
                                  {"start_date", "end_date"})
                if not required_dates.issubset(set(row.keys())):
                    missing = sorted(required_dates - set(row.keys()))
                    raise ValueError(f"{kind.title()} event {event_id} has an incompatible date schema; missing {missing}")
            start = _date_epoch(item.get("start_date"), "Start date")
            end = _date_epoch(item.get("end_date"), "End date", True)
            if end <= start:
                raise ValueError(f"End date must be after start date for {kind} event {event_id}")
            out.append({"kind": kind, "id": event_id, "start_date": item["start_date"], "end_date": item["end_date"]})
        return sorted(out, key=lambda x: (x["kind"], x["id"]))
    finally:
        if own:
            try: c.close()
            except Exception: pass


def set_event_window_overrides(items) -> list[dict]:
    from . import master_data as M
    validated = validate_event_window_overrides(items, M.get_connection())
    with _lock, _writing() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES('event_window_overrides',?)",
                  (json.dumps(validated, sort_keys=True),))
        _audit(c, "event_window_overrides", detail={"overrides": validated})
    return validated


EVENT_WINDOW_SCHEMA = 7


def _apply_event_window_overrides(connection, items, overwrite_all=False, misc_manual=False):
    """Shift event date windows in the private client master copy only."""
    from datetime import date, datetime, time as dt_time, timezone
    validated = validate_event_window_overrides(items, connection)
    # Disabling dates rather than deleting rows keeps foreign references and
    # already-owned event progress intact. Panel-managed event families can
    # be selected; unsupported Champions Meeting is suppressed only by the
    # global overwrite switch.
    chosen = {kind: {x["id"] for x in validated if x["kind"] == kind}
              for kind in ("story", "transfer", "limited", "outing", "campaign")}
    tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def expire(table, ids, key, date_cols, where="1=1", params=()):
        if table not in tables:
            return
        cols = {r[1] for r in connection.execute(f'PRAGMA table_info("{table}")')}
        if key not in cols:
            return
        dates = [col for col in date_cols if col in cols]
        if not dates:
            return
        clause = f'({where})'
        if ids:
            clause += f' AND "{key}" NOT IN ({",".join("?" for _ in ids)})'
        # A nonzero, long-expired timestamp avoids relying on the client's
        # interpretation of zero as an unset/unrestricted date.
        assignments = ",".join(f'"{col}"={2 if col in ("end_date","end_time","interval_end_time") else 1}' for col in dates)
        connection.execute(f'UPDATE "{table}" SET {assignments} WHERE {clause}',
                           (*params, *sorted(ids)))

    if overwrite_all:
        # Champions Meeting is not an implemented selectable panel event.
        # The client gates its icon/rounds from BOTH schedule tables; expire
        # all notice, main, round and interval windows in the private master.
        # Keep ids and every reward/race definition for existing references.
        expire("champions_schedule", set(), "id",
               ("notice_date", "start_date", "end_date"))
        expire("champions_round_schedule", set(), "champions_id",
               ("start_date", "end_date", "interval_start_time", "interval_end_time"))
        # Time-limited free character-story campaigns, not the permanent
        # chara_story_data catalog or the account's story_state.
        if "campaign_chara_story_schedule" in tables:
            expire("campaign_data", set(), "campaign_id",
                   ("start_time", "end_time"),
                   "campaign_id IN (SELECT DISTINCT campaign_id FROM campaign_chara_story_schedule)")


    for kind, table, key, dates in (
        ("story", "story_event_data", "story_event_id", ("notice_date","start_date","middle_date_01","middle_date_02","ending_date","end_date")),
        ("transfer", "transfer_event_data", "transfer_event_id", ("pre_start_date","start_date","end_date")),
        ("limited", "limited_exchange", "id", ("start_date","end_date")),
    ):
        if overwrite_all or chosen[kind]:
            expire(table, chosen[kind], key, dates)
            if kind == "story":
                for related in tables:
                    if related.startswith("story_event_") and related != table:
                        expire(related, chosen[kind], key, ("start_date","end_date"))
            elif kind == "transfer":
                expire("transfer_event_detail", chosen[kind], key, ("start_date","end_date"))
            elif kind == "limited" and not chosen["limited"] and "item_exchange_top" in tables:
                connection.execute("UPDATE item_exchange_top SET start_date=1,end_date=2 "
                                   "WHERE id IN (SELECT item_exchange_top_id FROM limited_exchange)")

    if "campaign_data" in tables:
        if "campaign_walking_data" in tables and (overwrite_all or chosen["outing"]):
            expire("campaign_data", chosen["outing"], "campaign_id", ("start_time","end_time"),
                   "campaign_id IN (SELECT campaign_id FROM campaign_walking_data)")
        # Only the five effects offered by the panel, not unrelated campaigns.
        effects = {1, 2, 3, 4, 5, 7, 9, 11, 12, 13}
        if not (overwrite_all or misc_manual):
            effects = {int(r[0]) for eid in chosen["campaign"] for r in connection.execute(
                "SELECT effect_type_1 FROM campaign_data WHERE campaign_id=?", (eid,))}
        if effects:
            expire("campaign_data", chosen["campaign"] | chosen["outing"], "campaign_id",
                   ("start_time","end_time"),
                   f'effect_type_1 IN ({",".join("?" for _ in effects)})', tuple(sorted(effects)))

    for item in validated:
        kind, event_id = item["kind"], item["id"]
        table, id_col = (("story_event_data", "story_event_id") if kind == "story" else
                         ("transfer_event_data", "transfer_event_id") if kind == "transfer" else
                         ("campaign_data", "campaign_id") if kind in ("outing", "campaign") else
                         ("limited_exchange", "id"))
        row = connection.execute(f'SELECT * FROM "{table}" WHERE "{id_col}"=?', (event_id,)).fetchone()
        old_start = int(row["start_time"] if kind in ("outing", "campaign") else row["start_date"])
        new_start = _date_epoch(item["start_date"], "Start date")
        new_end = _date_epoch(item["end_date"], "End date", True)
        delta = new_start - old_start
        def shifted_marker(value):
            # Zero is used by some master rows as an unset/sentinel date.
            return 0 if not value else max(0, int(value) + delta)

        if kind == "story":
            # Keep the original announcement and chapter cadence relative to the new start.
            updates = {col: shifted_marker(row[col]) for col in
                       ("notice_date", "middle_date_01", "middle_date_02", "ending_date")}
            updates["start_date"] = new_start
            updates["end_date"] = new_end
            # A shortened window must not leave the ending marker after the event closes.
            updates["middle_date_01"] = min(updates["middle_date_01"], new_end)
            updates["middle_date_02"] = min(updates["middle_date_02"], new_end)
            updates["ending_date"] = min(updates["ending_date"], new_end)
        elif kind == "transfer":
            updates = {"pre_start_date": shifted_marker(row["pre_start_date"]),
                       "start_date": new_start, "end_date": new_end}
        elif kind in ("outing", "campaign"):
            updates = {"start_time": new_start, "end_time": new_end}
        else:
            updates = {"start_date": new_start, "end_date": new_end}
        assignments = ",".join(f'"{col}"=?' for col in updates)
        connection.execute(f'UPDATE "{table}" SET {assignments} WHERE "{id_col}"=?',
                           (*updates.values(), event_id))

        # The client also reads the event's dependent rows. Keep their date
        # gates aligned with the selected event in the private master copy.
        if kind == "story":
            tables = [r[0] for r in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")]
            for related in tables:
                if related == table or not related.startswith("story_event_"):
                    continue
                cols = {r[1] for r in connection.execute(f'PRAGMA table_info("{related}")')}
                date_cols = [col for col in ("start_date", "end_date") if col in cols]
                if "story_event_id" not in cols or "id" not in cols or not date_cols:
                    continue
                rows = connection.execute(
                    f'SELECT id,{",".join(chr(34)+c+chr(34) for c in date_cols)} '
                    f'FROM "{related}" WHERE story_event_id=?', (event_id,)).fetchall()
                for related_row in rows:
                    vals = [shifted_marker(related_row[col]) for col in date_cols]
                    connection.execute(
                        f'UPDATE "{related}" SET ' +
                        ",".join(f'"{col}"=?' for col in date_cols) + ' WHERE id=?',
                        (*vals, related_row["id"]))
        elif kind == "transfer":
            cols = {r[1] for r in connection.execute('PRAGMA table_info("transfer_event_detail")')}
            date_cols = [col for col in ("start_date", "end_date") if col in cols]
            key_col = "transfer_detail_id" if "transfer_detail_id" in cols else "id"
            if date_cols and key_col in cols:
                rows = connection.execute(
                    f'SELECT "{key_col}",{",".join(chr(34)+c+chr(34) for c in date_cols)} '
                    'FROM transfer_event_detail WHERE transfer_event_id=?', (event_id,)).fetchall()
                for related_row in rows:
                    vals = [shifted_marker(related_row[col]) for col in date_cols]
                    connection.execute(
                        'UPDATE transfer_event_detail SET ' +
                        ",".join(f'"{col}"=?' for col in date_cols) + f' WHERE "{key_col}"=?',
                        (*vals, related_row[key_col]))
        elif kind == "limited":
            top_id = int(row["item_exchange_top_id"])
            connection.execute(
                "UPDATE item_exchange_top SET start_date=?,end_date=? WHERE id=?",
                (new_start, new_end, top_id))
            # All Global limited campaigns share top_id 9000. The reward
            # pool, not this shared top id, identifies the selected goods.
            first_group = (10 + int(row["odds_id"]) - 1000) * 10 + 1
            last_group = first_group + int(row["item_lineup_value"]) - 1
            connection.execute(
                "UPDATE item_exchange SET start_date=1,end_date=2 "
                "WHERE item_exchange_top_id=? AND id NOT IN "
                "(SELECT item_exchange_id FROM limited_exchange_reward WHERE group_id BETWEEN ? AND ?)",
                (top_id, first_group, last_group))
            connection.execute(
                "UPDATE item_exchange SET start_date=?,end_date=? "
                "WHERE item_exchange_top_id=? AND id IN "
                "(SELECT item_exchange_id FROM limited_exchange_reward WHERE group_id BETWEEN ? AND ?)",
                (new_start, new_end, top_id, first_group, last_group))


def _compatible_entries(items, validator, label):
    """Keep valid saved overrides when rebasing to a newer master database.

    Invalid saved entries are reported but not deleted. This lets a future
    master restore a temporarily absent event without losing the user's choice.
    """
    valid = []
    for item in items or []:
        try:
            valid.extend(validator([item]))
        except Exception as exc:  # noqa: BLE001 - one stale row must not kill the pack
            log.warning("master rebase: skipping incompatible %s entry %r: %s", label, item, exc)
    return valid


def publish(rebase: bool = False, allow_empty: bool = False) -> dict:
    from . import config, master_data as M
    from . import event_schedule, special_events
    with _lock:
        s = status()
        drafts = []
        for draft in s["cards"]:
            if draft["retired"]:
                continue
            try:
                drafts.append(validate(draft, True))
            except Exception as exc:  # noqa: BLE001 - preserve draft, skip this revision
                if not rebase:
                    raise
                log.warning("master rebase: skipping incompatible custom card %s: %s", draft.get("id"), exc)

        saved_events = event_schedule.schedules()
        if rebase:
            events = _compatible_entries(saved_events,
                lambda rows: event_schedule.validate(rows, M.get_connection()), "event schedule")
        else:
            events = event_schedule.validate(saved_events, M.get_connection())

        try:
            daily_race_rows = _daily_legend_race_rows(M.get_connection())
        except Exception as exc:  # noqa: BLE001 - schema changes must not destroy saved settings
            if not rebase:
                raise
            log.warning("master rebase: additional daily Legend Races unavailable: %s", exc)
            daily_race_rows = []

        try:
            trophy_windows = _daily_legend_trophy_window_ids(M.get_connection(), daily_race_rows)
        except Exception as exc:
            if not rebase:
                raise
            log.warning("master rebase: Daily Legend trophy windows unavailable: %s", exc)
            trophy_windows = []

        try:
            from . import patch
            daily_starts = _daily_legend_start_overrides(M.get_connection(), patch._servertime())
        except Exception as exc:
            if not rebase:
                raise
            log.warning("master rebase: Daily Legend start overrides unavailable: %s", exc)
            daily_starts = []

        saved_windows = _event_window_overrides()
        if rebase:
            event_windows = _compatible_entries(saved_windows,
                lambda rows: validate_event_window_overrides(rows, M.get_connection()), "event date")
        else:
            event_windows = validate_event_window_overrides(saved_windows, M.get_connection())

        daily_races = [{"id": int(r["id"]),
                        "race_instance_id": int(r["race_instance_id"]),
                        "boss_npc_id": int(r["legend_race_boss_npc_id"])}
                       for r in daily_race_rows]
        overwrite_all = bool(config.get("event_overwrite_all", False))
        misc_manual = bool(config.get("misc_campaign_manual", False))
        special = special_events.policy(config.load())
        special_enabled = special_events.configured(special)
        if not drafts and not events and not daily_races and not trophy_windows and not daily_starts and not event_windows and not overwrite_all and not misc_manual and not special_enabled:
            if not (rebase or allow_empty):
                raise ValueError("There are no custom cards, event schedules, daily Legend Races, or event date overrides to publish")
            # No compatible private feature remains. Deactivate the stale pack;
            # keep all drafts/settings and historical revisions for recovery.
            with _writing() as db:
                db.execute("INSERT OR REPLACE INTO settings VALUES('active','')")
                _audit(db, "rebase_empty", detail={"base_sha256": digest_file(M.MASTER_MDB_PATH)})
            log.warning("master rebase: no compatible private features remain; old pack deactivated")
            return {"skipped": True, "reason": "No compatible private features remain"}
        # Retain old packs for pinned careers; activation only changes new sessions.
        base = digest_file(M.MASTER_MDB_PATH)
        # The installed Hachimi redirect plugin (protocol 1) recognises an
        # event-bearing pack by a non-empty `events` array. Preserve that wire
        # contract for daily-race-only and date-window-only packs by adding a
        # marker. Actual server schedule rows stay separately in
        # `event_schedules` and are the only rows passed to event_schedule.apply.
        plugin_events = list(events)
        if (daily_races or trophy_windows or daily_starts or event_windows or overwrite_all or misc_manual or special_enabled) and not plugin_events:
            marker = _private_master_event_marker(M.get_connection())
            if marker is None:
                raise ValueError("The current master has no expired Training Challenge/Story row for the protocol-1 private-master marker; update the Hachimi plugin before publishing event-only packs")
            plugin_events.append(marker)
        encoded = json.dumps({"protocol": PROTOCOL, "region": region.CURRENT_REGION.get(),
                              "base_sha256": base, "cards": drafts, "events": plugin_events,
                              "event_schedules": events, "daily_legend_races": daily_races,
                              "daily_legend_trophy_windows": trophy_windows, "daily_legend_trophy_schema": DAILY_LEGEND_TROPHY_SCHEMA,
                              "daily_legend_start_overrides": daily_starts,
                              "event_window_overrides": event_windows, "event_window_schema": EVENT_WINDOW_SCHEMA,
                              "event_overwrite_all": overwrite_all, "misc_campaign_manual":misc_manual, "special_events": special}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        directory = root() / "packs" / digest
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "master.mdb"
        tmp = directory / "master.pending"
        if not path.exists():
            tmp.unlink(missing_ok=True)
            with closing(sqlite3.connect(Path(M.MASTER_MDB_PATH).as_uri() + "?mode=ro", uri=True)) as src, \
                 closing(sqlite3.connect(tmp)) as dst:
                dst.row_factory = sqlite3.Row
                src.backup(dst)
                event_schedule.apply(dst, events)
                _apply_event_window_overrides(dst, event_windows, overwrite_all, misc_manual)
                special_events.apply(dst, special, overwrite_all)
                # Deliver the same stable IDs emitted by daily_races.py. This
                # changes only the downloaded private master copy, never the
                # server's source master or the user's account state.
                for race_row in daily_race_rows:
                    _insert(dst, "daily_legend_race", race_row)
                _apply_daily_legend_trophy_windows(dst, trophy_windows)
                _apply_daily_legend_start_overrides(dst, daily_starts)
                for d in drafts:
                    row = dict(dst.execute("SELECT * FROM support_card_data WHERE id=?", (d["template"],)).fetchone())
                    if dst.execute("SELECT 1 FROM support_card_data WHERE id=?", (d["id"],)).fetchone():
                        raise ValueError("Custom card ID collides with base master")
                    effect_id = max(_next(dst, "support_card_effect_table"),
                                    dst.execute("SELECT COALESCE(MAX(effect_table_id),0)+1 FROM support_card_data").fetchone()[0])
                    skill_set_id = _next(dst, "skill_set")
                    row.update(id=d["id"], chara_id=d["chara_id"], rarity=d["rarity"],
                               effect_table_id=effect_id, unique_effect_id=d["id"] if d["unique"] else 0,
                               command_id=COMMANDS[d["type"]], skill_set_id=skill_set_id,
                               exchange_item_id=0, start_date=0)
                    if "exchange_item_num" in row:
                        row["exchange_item_num"] = 0
                    if "disp_order" in row:
                        row["disp_order"] = d["id"]
                    _insert(dst, "support_card_data", row)
                    for e in d["effects"]:
                        _insert(dst, "support_card_effect_table", dict(id=effect_id, type=e["type"], **dict(zip(LEVEL_COLUMNS, e["values"]))))
                    if d["unique"]:
                        u = dict(d["unique"], id=d["id"])
                        _insert(dst, "support_card_unique_effect", u)
                    sk = {r[1]: 0 for r in dst.execute("PRAGMA table_info(skill_set)")}
                    sk["id"] = skill_set_id
                    skills = [h["hint_value_1"] for h in d["hints"] if h["hint_gain_type"] == 0]
                    for i, skill in enumerate(skills, 1):
                        sk[f"skill_id{i}"] = skill
                        sk[f"skill_level{i}"] = 1
                    _insert(dst, "skill_set", sk)
                    hint_id = _next(dst, "single_mode_hint_gain")
                    for i, h in enumerate(d["hints"]):
                        hr = {r[1]: 0 for r in dst.execute("PRAGMA table_info(single_mode_hint_gain)")}
                        hr.update(h, id=hint_id + i, support_card_id=d["id"])
                        _insert(dst, "single_mode_hint_gain", hr)
                    for cat, text in ((75, "[" + d["title"] + "] " + d["name"]), (76, '[' + d["title"] + ']'), (77, d["name"]), (78, d["name"]), (88, d["description"])):
                        _insert(dst, "text_data", {"id": _next(dst, "text_data"), "category": cat, "index": d["id"], "text": text})
                    if d["unique"]:
                        for cat in (150, 155):
                            label = dst.execute("SELECT text FROM text_data WHERE category=? AND [index]=?", (cat, d["template"])).fetchone()
                            if label:
                                _insert(dst, "text_data", {"id": _next(dst, "text_data"), "category": cat, "index": d["id"], "text": label[0]})
                    if d["art"]:
                        (directory / f'{d["id"]}.png').write_bytes(validate_png(d["art"]))
                dst.commit()
                if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Generated master failed integrity validation")
            tmp.replace(path)
        cards = []
        for d in drafts:
            item = {k: v for k, v in d.items() if k != "art"}
            item["art_sha256"] = digest_file(directory / f'{d["id"]}.png') if d["art"] else ""
            item["slot_art"] = {}
            for slot in FRAMED_SLOTS if d["art"] else ():
                framed = framed_slot_art(validate_png(d["art"]), d["rarity"], slot, d)
                if framed:
                    (directory / f'{d["id"]}_{slot}.png').write_bytes(framed)
                    item["slot_art"][str(slot)] = digest_file(directory / f'{d["id"]}_{slot}.png')
            cards.append(item)
        m = {"protocol": PROTOCOL, "region": region.CURRENT_REGION.get(), "digest": digest,
             "base_sha256": base, "master_sha256": digest_file(path), "cards": cards,
             "events": plugin_events, "event_schedules": events,
             "daily_legend_races": daily_races,
             "daily_legend_trophy_windows": trophy_windows, "daily_legend_trophy_schema": DAILY_LEGEND_TROPHY_SCHEMA,
             "daily_legend_start_overrides": daily_starts,
             "event_window_overrides": event_windows, "event_window_schema": EVENT_WINDOW_SCHEMA,
             "event_overwrite_all": overwrite_all, "misc_campaign_manual":misc_manual, "special_events": special, "created": time.time()}
        with _writing() as c:
            c.execute("INSERT OR REPLACE INTO revisions VALUES(?,?,?)", (digest, json.dumps(m, ensure_ascii=False), time.time()))
            c.execute("INSERT OR REPLACE INTO settings VALUES('active',?)", (digest,))
            _audit(c, "publish", detail={"digest": digest, "cards": [d["id"] for d in drafts]})
        return m


def rebase_if_needed() -> dict:
    """Rebuild the active private master pack when Steam's master.mdb changes.

    Called by launcher.py after the Steam database has been synchronized and
    before the HTTP server starts. No official-server request is made.
    """
    from . import master_data as M
    current = digest_file(M.MASTER_MDB_PATH)
    active = manifest()
    if (active and active.get("base_sha256") == current
            and active.get("event_window_schema") == EVENT_WINDOW_SCHEMA
            and active.get("daily_legend_trophy_schema") == DAILY_LEGEND_TROPHY_SCHEMA):
        return {"updated": False, "digest": active.get("digest", ""),
                "daily_legend_races": len(active.get("daily_legend_races") or [])}
    # Create the private-master settings database on first run as well: the
    # permanent daily Legend Race catalogue is extended from the current
    # master's trophy-backed event races even when no custom cards exist.
    db = _db(write=True)
    db.close()
    old_digest = (active or {}).get("digest", "")
    result = publish(rebase=True)
    if result.get("skipped"):
        return {"updated": bool(old_digest), "deactivated": bool(old_digest), **result}
    log.info("master rebase: %s -> %s; %d additional daily Legend Races; %d event windows",
             old_digest[:12] or "none", result["digest"][:12],
             len(result.get("daily_legend_races") or []),
             len(result.get("event_window_overrides") or []))
    return {"updated": True, "digest": result["digest"],
            "daily_legend_races": len(result.get("daily_legend_races") or []),
            "event_windows": len(result.get("event_window_overrides") or [])}


def activate(digest):
    m = manifest(str(digest))
    if not m or not (root() / "packs" / m["digest"] / "master.mdb").exists():
        raise ValueError("Published pack is unavailable")
    with _lock, _writing() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES('active',?)", (m["digest"],))
        _audit(c, "activate", detail={"digest": m["digest"]})
    return m


def history():
    c = _db()
    if c is None:
        return []
    try:
        return [dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 100")]
    finally:
        c.close()


def bootstrap(protocol, target_region, base_sha256):
    m = manifest()
    if protocol != PROTOCOL or target_region != region.CURRENT_REGION.get() or not _transport_enabled() or not m:
        raise ValueError("Custom support cards are off or the plugin is incompatible")
    if not secrets.compare_digest(str(base_sha256), m["base_sha256"]):
        raise ValueError("Client and server master versions differ; custom cards remain hidden")
    with _lock:
        now = time.time()
        for k in list(_challenges):
            if _challenges[k]["expires"] < now:
                del _challenges[k]
        challenge = secrets.token_hex(32)
        _challenges[challenge] = {"digest": m["digest"], "expires": now + 300,
                                  "region": region.CURRENT_REGION.get()}
    return dict(m, challenge=challenge)


def ready(challenge, digest, master_sha256, instance):
    if not isinstance(instance, str) or not 16 <= len(instance) <= 128:
        raise ValueError("Invalid plugin instance")
    with _lock:
        c = _challenges.pop(str(challenge), None)
        if not c or c["expires"] < time.time() or c["digest"] != digest or c["region"] != region.CURRENT_REGION.get():
            raise ValueError("Plugin readiness challenge expired")
        m = manifest(digest)
        if not _transport_enabled() or not m or master_sha256 != m["master_sha256"]:
            raise ValueError("Plugin pack is not ready")
        now = time.time()
        for k in list(_capabilities):
            if _capabilities[k]["expires"] < now:
                del _capabilities[k]
        token = secrets.token_hex(32)
        _capabilities[token] = {"digest": digest, "instance": instance, "expires": now + 86400,
                                "region": region.CURRENT_REGION.get(), "viewer": ""}
        with _writing() as db:
            db.execute("INSERT OR REPLACE INTO plugin_status VALUES(?,?,?,?)", (instance, "", digest, now + 86400))
            db.execute("DELETE FROM capabilities WHERE expires<?", (now,))
            _save_capability(db, token, _capabilities[token])
        return {"token": token, "expires": now + 86400}


def renew(token):
    with _lock:
        c = _capability(token)
        if not c or c["expires"] < time.time() or c["region"] != region.CURRENT_REGION.get() or not _transport_enabled():
            raise ValueError("Restart the client to renew plugin readiness")
        c["expires"] = time.time() + 86400
        with _writing() as db:
            db.execute("UPDATE plugin_status SET expires=? WHERE instance=?", (c["expires"], c["instance"]))
            _save_capability(db, token, c)
        return {"token": token, "expires": c["expires"]}


@contextmanager
def request_context(headers, payload):
    digest = ""
    token = headers.get("x-uma-custom-support", "")
    with _lock:
        c = _capability(token)
        if c and c["expires"] > time.time() and c["region"] == region.CURRENT_REGION.get() and _transport_enabled():
            common = payload.get("request_common") or {}
            viewer = str(payload.get("viewer_id") or (common.get("viewer_id") if isinstance(common, dict) else "") or "")
            if c["viewer"] in ("", viewer):
                if viewer not in ("", "0", "unknown"):
                    if c["viewer"] != viewer:
                        c["viewer"] = viewer
                        with _writing() as db:
                            db.execute("UPDATE plugin_status SET viewer=? WHERE instance=?", (viewer, c["instance"]))
                            _save_capability(db, token, c)
                digest = c["digest"]
    with use_pack(digest):
        yield


def _direct_ref(node, ids):
    if not isinstance(node, dict):
        return False
    if any("support_card_id" in k and isinstance(v, int) and v in ids for k, v in node.items()):
        return True
    if node.get("item_type", node.get("item_category")) == 51 and isinstance(node.get("item_id"), int) and node["item_id"] in ids:
        return True
    if node.get("reward_type") == 51 and isinstance(node.get("reward_id"), int) and node["reward_id"] in ids:
        return True  # present box rows
    return node.get("card_type") == 2 and isinstance(node.get("card_id"), int) and node["card_id"] in ids


def _refs(node, ids, key=""):
    if isinstance(node, dict):
        if _direct_ref(node, ids):
            return True
        for k, v in node.items():
            if k in ("support_card_id", "leader_support_card_id", "rental_support_card_id") and isinstance(v, int) and v in ids:
                return True
            if _refs(v, ids, k):
                return True
    elif isinstance(node, (list, tuple)):
        if "support_card_id" in key and any(isinstance(v, int) and v in ids for v in node):
            return True
        return any(_refs(v, ids, key) for v in node)
    return False


def preflight(endpoint, payload):
    """Run inside the account lock, before any handler can mutate a save."""
    from . import state
    ids = known_ids()
    full = state.get_state(payload.get("viewer_id")) or {}
    if endpoint.startswith("single_mode") and full.get("single_mode_team") and full.get("_custom_support_pack"):
        if not (payload.get("is_force_delete") is True and endpoint.endswith("/finish")):
            if full["_custom_support_pack"] != CURRENT_PACK.get():
                return False
    if not ids:
        return True
    allowed = set(definitions())
    # Abandoning a career must always work: it only discards the run, so a
    # pack mismatch or hidden card must never trap the player inside it.
    if payload.get("is_force_delete") is True and endpoint.endswith("/finish"):
        return True
    if _refs(payload, ids - allowed):
        log.warning("custom_support: %s refused (payload references a card outside the active pack)", endpoint)
        return False
    full = state.get_state(payload.get("viewer_id")) or {}
    career = full.get("single_mode_team") or {}
    # Detect actual career storage without depending on scenario-specific key names.
    for k, v in full.items():
        if ("career" in k or "single_mode" in k) and _refs(v, ids):
            career = v
            break
    if endpoint.split("/")[0].startswith("single_mode") and _refs(career, ids - allowed):
        log.warning("custom_support: %s refused (career holds a card outside the active pack)", endpoint)
        return False
    if endpoint.split("/")[0].startswith("single_mode") and _refs(career, ids) and full.get("_custom_support_pack") != CURRENT_PACK.get():
        log.warning("custom_support: %s refused (career pinned to pack %s, active %s)", endpoint,
                    str(full.get("_custom_support_pack"))[:8], CURRENT_PACK.get()[:8])
        return False
    if endpoint == "support_card_deck/change_party" and ids - allowed:
        decks = full.get("support_card_deck_state") or []
        updates = {d.get("deck_id") for d in payload.get("support_card_deck_array", [])}
        if any(d.get("deck_id") in updates and _refs(d, ids - allowed) for d in decks):
            return False  # stock projection cannot overwrite hidden deck slots
    return True



def pin_career(endpoint, payload, response):
    # idle_single_mode/start (the auto-run start) creates a career too.
    if not CURRENT_PACK.get() or not endpoint.endswith("/start") or "single_mode" not in endpoint.split("/")[0]:
        return
    if (response.get("data_headers") or {}).get("result_code", 1) != 1:
        return
    from . import state
    full = state.get_state(payload.get("viewer_id")) or {}
    m = manifest(CURRENT_PACK.get()) or {}
    if _has_server_master_features(m) or _refs(full.get("single_mode_team", {}), set(definitions())):
        full["_custom_support_pack"] = CURRENT_PACK.get()
        state.save_state(payload["viewer_id"], full)


def project(response):
    """Copy the wire view; never mutate canonical ownership or cached fixtures."""
    hidden = known_ids() - set(definitions())
    if not hidden:
        return response
    def walk(n, key=""):
        if isinstance(n, list):
            if "support_card_id" in key:
                return [0 if isinstance(x, int) and x in hidden else x for x in n]
            out = []
            for x in n:
                if _direct_ref(x, hidden):
                    continue
                if isinstance(x, dict) and key in ("summary_user_info_array", "directory_card_array") and _refs(x, hidden):
                    continue
                out.append(walk(x, key))
            return out
        if isinstance(n, dict):
            out = {}
            for k, v in n.items():
                if "support_card_id" in k and isinstance(v, int) and v in hidden:
                    out[k] = 0
                elif k in ("single_mode_chara_light", "single_mode_start_common", "single_mode_load_common") and _refs(v, hidden):
                    out[k] = None
                else:
                    out[k] = walk(v, k)
            return out
        return n
    result = walk(response)
    if _refs(result, hidden):
        from .result_codes import refuse
        refused = refuse()
        refused["data_headers"] = dict(response.get("data_headers") or {}, **refused["data_headers"])
        return refused
    return result
