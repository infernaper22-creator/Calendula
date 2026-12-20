"""Administrative profile selection for a local game identity with approved devices.

A selection is pending until start_session. The active target is persisted and
the wire SID is checked against that target before every managed request.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import time
import uuid
import threading
from contextlib import contextmanager

from . import accounts, region, state

_guard = threading.RLock()
log = logging.getLogger("uma-server")
_UDID_PREFIX = "global-udid:v1:"


@contextmanager
def _connect():
    conn = accounts._connect()
    try:
        # The panel runs in a separate worker process. Serialize database
        # changes (including first-use migration) across those processes.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS profile_route (
            origin TEXT PRIMARY KEY, selected TEXT NOT NULL, active TEXT NOT NULL,
            device_hash TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS profile_device (
            origin TEXT PRIMARY KEY, device_hash TEXT NOT NULL, seen INTEGER NOT NULL)""")
        conn.execute("CREATE TABLE IF NOT EXISTS profile_binding (profile TEXT PRIMARY KEY, origin TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS deleted_profiles (viewer_id TEXT PRIMARY KEY)")
        conn.execute("""CREATE TABLE IF NOT EXISTS profile_authorized_device (
            origin TEXT NOT NULL, device_hash TEXT NOT NULL, name TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','authorized','revoked')),
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
            PRIMARY KEY(origin,device_hash))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS profile_active_device (
            origin TEXT PRIMARY KEY, device_hash TEXT)""")
        # Keep revocation tombstones: subsequent startup/migration must never
        # silently authorize the original device again.
        if region.CURRENT_REGION.get() == "global":
            conn.execute("""INSERT OR IGNORE INTO profile_authorized_device
                SELECT r.origin,r.device_hash,'Existing device','authorized',
                       COALESCE(d.seen,?),COALESCE(d.seen,?)
                FROM profile_route r LEFT JOIN profile_device d ON d.origin=r.origin
                WHERE r.device_hash LIKE ? AND length(r.device_hash)=?
                  AND NOT EXISTS (SELECT 1 FROM profile_authorized_device a
                    WHERE a.origin=r.origin AND a.device_hash=r.device_hash
                      AND a.status!='authorized')""",
                (int(time.time()),int(time.time()),_UDID_PREFIX+'%',len(_UDID_PREFIX)+64))
            conn.execute("""INSERT OR IGNORE INTO profile_active_device
                SELECT r.origin,r.device_hash FROM profile_route r
                JOIN profile_authorized_device d ON d.origin=r.origin AND d.device_hash=r.device_hash
                WHERE d.status='authorized'""")
        with conn:
            yield conn
    finally:
        conn.close()


def _device(payload):
    value = payload.get("device_id")
    return hashlib.sha256(str(value).encode()).hexdigest() if value else ""


def _wire_device(udid_raw):
    """Fingerprint the binary protocol identity, never an arbitrary payload key."""
    if (region.CURRENT_REGION.get() != "global" or not isinstance(udid_raw, bytes)
            or len(udid_raw) != 16 or not any(udid_raw)):
        return ""
    return _UDID_PREFIX + hashlib.sha256(udid_raw).hexdigest()


def _legacy_udid_match(stored, udid_raw):
    """Accept an exact old SHA256 of a textual representation of this UDID.

    The old payload field is not guaranteed to be a UUID. Do not equate
    unrelated device identifiers or silently rebind when the hash differs.
    """
    if not _wire_device(udid_raw):
        return False
    values = (udid_raw.hex(), str(uuid.UUID(bytes=udid_raw)))
    return any(hmac.compare_digest(stored, hashlib.sha256(value.encode()).hexdigest())
               for item in values for value in (item, item.upper()))


def _current_sid(viewer, sid):
    stored = (accounts.get_account(viewer) or {}).get("sid")
    return bool(stored and isinstance(sid, bytes) and len(sid) == 16
                and hmac.compare_digest(sid, accounts._expected_wire_sid(stored)))


def _device_check(stored, payload, udid_raw, active, sid, starting):
    """Return (allowed, replacement_hash). Existing mappings fail closed.

    A legacy mapping is upgraded only after matching the old fingerprint
    or proving possession of the currently active session. Once upgraded
    the framed UDID is required and the legacy JSON field is no longer
    authoritative. JP retains its existing device_id checking.
    """
    wire = _wire_device(udid_raw)
    legacy = _device(payload)
    if stored.startswith(_UDID_PREFIX):
        return bool(wire and hmac.compare_digest(stored, wire)), None

    # JP and old in-process callers: retain the original behavior.
    if region.CURRENT_REGION.get() != "global" or udid_raw is None:
        return (not starting or legacy == stored) and (not legacy or legacy == stored), None

    # The HTTP decoder always supplies a UDID, including on title relogin.
    # An invalid/zero header must not cause a downgrade to payload identity.
    if not wire:
        return False, None
    if legacy and hmac.compare_digest(stored, legacy):
        return True, wire
    if _legacy_udid_match(stored, udid_raw):
        return True, wire
    # In a title relogin device_id may be blank, but the latest active SID
    # can prove continuity. Never use the pending target's or an older SID.
    if not legacy and _current_sid(active, sid):
        return True, wire
    return False, None


def status():
    with _connect() as conn:
        return [{"origin": a, "selected": b, "active": c}
                for a, b, c in conn.execute("SELECT origin,selected,active FROM profile_route")]


def devices():
    with _connect() as conn:
        return [r[0] for r in conn.execute("SELECT origin FROM profile_device ORDER BY seen DESC")]


def _active_device(conn, origin, wire=None):
    if wire is not None:
        conn.execute("""INSERT INTO profile_active_device VALUES (?,?)
            ON CONFLICT(origin) DO UPDATE SET device_hash=excluded.device_hash""",
            (origin, wire or None))
    row = conn.execute("SELECT device_hash FROM profile_active_device WHERE origin=?", (origin,)).fetchone()
    return row[0] if row else None


def _record_device(conn, origin, wire, status):
    now = int(time.time())
    conn.execute("""INSERT INTO profile_authorized_device VALUES (?,?,?,?,?,?)
        ON CONFLICT(origin,device_hash) DO UPDATE SET last_seen=excluded.last_seen""",
        (origin, wire, "Existing device" if status == "authorized" else "New device",
         status, now, now))
    return conn.execute("SELECT status FROM profile_authorized_device WHERE origin=? AND device_hash=?",
                        (origin, wire)).fetchone()[0]


def device_inventory():
    """Administrative view only; identifiers are hashes, never raw UDIDs."""
    if region.CURRENT_REGION.get() != "global":
        return {"supported": False, "origins": []}
    with _connect() as conn:
        result = []
        for origin, selected, active, primary in conn.execute(
                "SELECT origin,selected,active,device_hash FROM profile_route ORDER BY origin"):
            current = _active_device(conn, origin)
            items = [{"id": key, "name": name, "status": status, "first_seen": first,
                      "last_seen": last, "active": current == key and status == "authorized"}
                     for key,name,status,first,last in conn.execute(
                         """SELECT device_hash,name,status,first_seen,last_seen
                         FROM profile_authorized_device WHERE origin=?
                         ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'authorized' THEN 1 ELSE 2 END,last_seen DESC""",
                         (origin,))]
            result.append({"origin": origin, "selected": selected, "active": active,
                           "legacy": not primary.startswith(_UDID_PREFIX), "devices": items})
        return {"supported": True, "origins": result}


def manage_device(origin, device, action, name=None):
    """Only explicit panel actions can authorize or revoke a known request."""
    if region.CURRENT_REGION.get() != "global":
        raise ValueError("Device management is available for Global only.")
    origin, device = str(origin), str(device)
    if action not in {"authorize", "rename", "revoke"}:
        raise ValueError("Unknown device action.")
    if name is not None:
        name = str(name).strip()
        if not name or len(name) > 48 or any(ord(c) < 32 for c in name):
            raise ValueError("Enter a device name of 1–48 characters.")
    with _guard, _connect() as conn:
        route = conn.execute("SELECT active,selected,device_hash FROM profile_route WHERE origin=?", (origin,)).fetchone()
        row = conn.execute("SELECT status FROM profile_authorized_device WHERE origin=? AND device_hash=?",
                           (origin, device)).fetchone()
        if not route or not row:
            raise ValueError("Unknown device for this origin.")
        if action == "authorize":
            if row[0] not in {"pending", "revoked"}:
                raise ValueError("Device already authorized.")
            # Explicit trusted administrator recovery for an old binding
            # that could not prove continuity. Never infer identity from ID.
            if not route[2].startswith(_UDID_PREFIX):
                conn.execute("UPDATE profile_route SET device_hash=? WHERE origin=?", (device,origin))
                conn.execute("INSERT INTO profile_device VALUES (?,?,?) ON CONFLICT(origin) DO UPDATE SET device_hash=excluded.device_hash,seen=excluded.seen",
                             (origin,device,int(time.time())))
                _active_device(conn, origin, "")
                conn.execute("UPDATE accounts SET sid=NULL WHERE viewer_id IN (?,?,?)", (origin,route[0],route[1]))
            conn.execute("UPDATE profile_authorized_device SET status='authorized' WHERE origin=? AND device_hash=?", (origin,device))
        elif action == "revoke":
            conn.execute("UPDATE profile_authorized_device SET status='revoked' WHERE origin=? AND device_hash=?", (origin,device))
            if _active_device(conn, origin) == device:
                _active_device(conn, origin, "")
                conn.execute("UPDATE accounts SET sid=NULL WHERE viewer_id=?", (route[0],))
        elif name is None:
            raise ValueError("Enter a device name.")
        if name is not None:
            conn.execute("UPDATE profile_authorized_device SET name=? WHERE origin=? AND device_hash=?", (name,origin,device))
    return {"ok": True}


def select(origin, target, *, only_new=False):
    from . import player_profiles as profiles
    origin, target = str(origin), str(target)
    if not profiles.complete(origin) or not profiles.complete(target):
        raise ValueError("Both profiles must exist")
    with _guard, _connect() as conn:
        if only_new and conn.execute("SELECT 1 FROM profile_route WHERE origin=?", (origin,)).fetchone():
            raise ValueError("This origin is already managed.")
        device = conn.execute("SELECT device_hash FROM profile_device WHERE origin=?", (origin,)).fetchone()
        if not device:
            raise ValueError("Connect the original game account once before selecting a profile.")
        if conn.execute("SELECT 1 FROM profile_binding WHERE profile=? AND origin<>?", (origin,origin)).fetchone() or conn.execute(
                "SELECT 1 FROM profile_route WHERE origin<>? AND (active=? OR selected=?)", (origin,origin,origin)).fetchone():
            raise ValueError("Origin is already bound to another game identity.")
        if conn.execute("SELECT 1 FROM profile_route WHERE origin<>? AND (origin=? OR active=? OR selected=?)",
                        (origin, target, target, target)).fetchone():
            raise ValueError("Profile is already bound to another game identity.")
        binding = conn.execute("SELECT origin FROM profile_binding WHERE profile=?", (target,)).fetchone()
        if binding and binding[0] != origin:
            raise ValueError("This profile is bound to another game identity.")
        if target != origin:
            conn.execute("INSERT OR IGNORE INTO profile_binding VALUES (?,?)", (target, origin))
        conn.execute("""INSERT INTO profile_route VALUES (?,?,?,?)
                        ON CONFLICT(origin) DO UPDATE SET selected=excluded.selected""",
                     (origin, target, origin, device[0]))
    return {"origin": origin, "selected": target, "reconnect": True}


def is_bound(viewer):
    vid = str(viewer)
    with _connect() as conn:
        return bool(conn.execute("SELECT 1 FROM profile_route WHERE origin=? OR active=? OR selected=?",
                                 (vid, vid, vid)).fetchone())


def release(origin):
    """Return to the physical account and require a new session before play."""
    origin = str(origin)
    with _guard, _connect() as conn:
        row = conn.execute("SELECT active,selected FROM profile_route WHERE origin=?", (origin,)).fetchone()
        if not row:
            raise ValueError("No game binding for this identity.")
        # Keep the origin protected: an old request must not fall through
        # to the permissive legacy authentication path after release.
        conn.execute("UPDATE profile_route SET active=?, selected=? WHERE origin=?", (origin, origin, origin))
        _active_device(conn, origin, "")
        conn.execute("DELETE FROM profile_binding WHERE origin=?", (origin,))
        conn.execute("UPDATE accounts SET sid=NULL WHERE viewer_id IN (?,?,?)", (origin,row[0],row[1]))
    return {"ok": True}


def revoke(viewer):
    vid = str(viewer)
    with _guard, _connect() as conn:
        # Removing a target must not make its originating session fall back
        # to another save. Force a new login to the surviving origin.
        origins = conn.execute("SELECT origin FROM profile_route WHERE origin<>? AND (active=? OR selected=?)",
                               (vid,vid,vid)).fetchall()
        for (origin,) in origins:
            conn.execute("UPDATE profile_route SET active=?, selected=? WHERE origin=?", (origin,origin,origin))
            _active_device(conn, origin, "")
            conn.execute("UPDATE accounts SET sid=NULL WHERE viewer_id=?", (origin,))
        conn.execute("DELETE FROM profile_active_device WHERE origin=?", (vid,))
        conn.execute("DELETE FROM profile_authorized_device WHERE origin=?", (vid,))
        conn.execute("DELETE FROM profile_device WHERE origin=?", (vid,))
        conn.execute("DELETE FROM profile_route WHERE origin=?", (vid,))
        conn.execute("DELETE FROM profile_binding WHERE origin=? OR profile=?", (vid, vid))


def recover_legacy_device(origin, udid_raw):
    """Offline administrator recovery, never called by an HTTP game request.

    Use only with a locally trusted capture and the game and server stopped.
    This cannot replace an already migrated binding with another device.
    """
    from . import player_profiles as profiles
    origin = str(origin)
    wire = _wire_device(udid_raw)
    if not wire or not profiles.valid_id(origin) or not profiles.complete(origin):
        raise ValueError("Invalid origin or Global wire UDID.")
    with _guard, _connect() as conn:
        row = conn.execute("SELECT active,selected,device_hash FROM profile_route WHERE origin=?", (origin,)).fetchone()
        if not row:
            raise ValueError("No existing profile binding for this origin.")
        if row[2].startswith(_UDID_PREFIX):
            if hmac.compare_digest(row[2], wire):
                return {"changed": False}
            raise ValueError("This binding already has a different wire UDID; recovery refused.")
        if not all(profiles.complete(v) for v in row[:2]):
            raise ValueError("The bound profiles are not complete.")
        conn.execute("UPDATE profile_route SET device_hash=? WHERE origin=?", (wire, origin))
        conn.execute("INSERT INTO profile_device VALUES (?,?,?) ON CONFLICT(origin) DO UPDATE SET device_hash=excluded.device_hash, seen=excluded.seen",
                     (origin, wire, int(time.time())))
        conn.execute("UPDATE accounts SET sid=NULL WHERE viewer_id IN (?,?,?)", (origin,row[0],row[1]))
        _record_device(conn, origin, wire, "authorized")
        # Trusted offline recovery is explicit, like panel approval.
        conn.execute("UPDATE profile_authorized_device SET status='authorized' WHERE origin=? AND device_hash=?", (origin,wire))
        _active_device(conn, origin, "")
    return {"changed": True}


def routed(endpoint, payload, sid, callback, *, udid_raw=None):
    """Call the whole game pipeline with the chosen identity, not only handlers."""
    from . import player_profiles as profiles
    from .patch import patch_response, make_sid
    from .result_codes import ResultCode, refuse
    origin = str(payload.get("viewer_id") or "")
    endpoint = endpoint.strip("/").removeprefix("umamusume/")
    starting = endpoint == "tool/start_session"
    if not profiles.valid_id(origin):
        return callback(payload)
    def denied(reason):
        log.warning("profile session rejected: origin=%s endpoint=%s reason=%s", origin, endpoint, reason)
        return patch_response(refuse(ResultCode.SESSION_ERROR), payload, make_sid())
    with _guard:
        with _connect() as conn:
            row = conn.execute("SELECT selected,active,device_hash FROM profile_route WHERE origin=?", (origin,)).fetchone()
            protected = conn.execute("SELECT 1 FROM profile_route WHERE origin<>? AND (active=? OR selected=?)",
                                     (origin, origin, origin)).fetchone()
            if conn.execute("SELECT 1 FROM deleted_profiles WHERE viewer_id=?", (origin,)).fetchone() or protected or conn.execute("SELECT 1 FROM profile_binding WHERE profile=? AND origin<>?", (origin, origin)).fetchone():
                return denied("deleted-or-protected-profile")
            if not row:
                # A normal, unbound account still follows the original login
                # path. Register the observed binary identity for later
                # administrative selection. Do not register an invalid header.
                observed = (_wire_device(udid_raw) if udid_raw is not None
                            and region.CURRENT_REGION.get() == "global" else _device(payload))
                if starting and observed:
                    conn.execute("INSERT INTO profile_device VALUES (?,?,?) ON CONFLICT(origin) DO UPDATE SET device_hash=excluded.device_hash, seen=excluded.seen",
                                 (origin, observed, int(time.time())))
            else:
                target = row[0] if starting else row[1]
                if not profiles.complete(target) or (accounts.get_account(target) or {}).get("pending_deletion_at"):
                    return denied("unavailable-profile")
                wire = _wire_device(udid_raw)
                replacement = None
                if row[2].startswith(_UDID_PREFIX):
                    if not wire:
                        return denied("invalid-wire-device")
                    record = conn.execute("SELECT status FROM profile_authorized_device WHERE origin=? AND device_hash=?",
                                          (origin,wire)).fetchone()
                    if not record or record[0] != "authorized":
                        if starting:
                            status = _record_device(conn, origin, wire, "pending")
                            return denied("device-" + status + "-authorization-required")
                        return denied("unauthorized-device")
                    if not starting and _active_device(conn, origin) != wire:
                        return denied("inactive-device")
                else:
                    allowed, replacement = _device_check(row[2], payload, udid_raw, row[1], sid, starting)
                    if not allowed:
                        if starting and wire:
                            _record_device(conn, origin, wire, "pending")
                        return denied("device-mismatch-or-legacy-proof-required")
                    if replacement:
                        # A previously rejected request cannot override an
                        # explicit revocation by providing legacy proof.
                        prior = conn.execute("SELECT status FROM profile_authorized_device WHERE origin=? AND device_hash=?",
                                             (origin,wire)).fetchone()
                        if prior and prior[0] == "revoked":
                            return denied("device-revoked-authorization-required")
                if endpoint.startswith("account/") and endpoint in {"account/deletion_request", "account/chain_by_transition_code"}:
                    return denied("account-operation-blocked")
                if not starting:
                    if not _current_sid(target, sid):
                        return denied("missing-or-stale-sid")
                # Migrate only after every relevant check. This updates both
                # tables in the same transaction, without touching saves,
                # selected/active target or profile ownership.
                if replacement:
                    conn.execute("UPDATE profile_route SET device_hash=? WHERE origin=?", (replacement, origin))
                    conn.execute("INSERT INTO profile_device VALUES (?,?,?) ON CONFLICT(origin) DO UPDATE SET device_hash=excluded.device_hash, seen=excluded.seen",
                                 (origin, replacement, int(time.time())))
                    _record_device(conn, origin, replacement, "authorized")
                    conn.execute("UPDATE profile_authorized_device SET status='authorized' WHERE origin=? AND device_hash=?", (origin,replacement))
                    _active_device(conn, origin, replacement)
                    log.info("profile device binding upgraded to Global wire UDID: origin=%s", origin)
                if wire:
                    _record_device(conn, origin, wire, "authorized")
                    if starting:
                        _active_device(conn, origin, wire)
                if starting:
                    if target != row[1]:
                        conn.execute("UPDATE accounts SET sid=NULL WHERE viewer_id=?", (row[1],))
                    conn.execute("UPDATE profile_route SET active=? WHERE origin=?", (target, origin))
        if not row:
            return callback(payload)
        # Keep the originating client identity in the header; the profile
        # identity in gameplay data is the genuine selected account.
        routed_payload = dict(payload, viewer_id=int(target))
        response = callback(routed_payload)
        response.setdefault("data_headers", {})["viewer_id"] = int(origin)
        return response


def waiting_target(payload, sid, udid_raw=None):
    """Read-only pre-wait hint; actual routing authenticates again after wait."""
    origin = str(payload.get("viewer_id") or "")
    from . import player_profiles as profiles
    if not profiles.valid_id(origin):
        return None
    with _guard, _connect() as conn:
        row = conn.execute("SELECT active,device_hash FROM profile_route WHERE origin=?", (origin,)).fetchone()
        if conn.execute("SELECT 1 FROM deleted_profiles WHERE viewer_id=?", (origin,)).fetchone():
            return None
        if not row:
            if conn.execute("SELECT 1 FROM profile_binding WHERE profile=? AND origin<>?", (origin,origin)).fetchone():
                return None
            if conn.execute("SELECT 1 FROM profile_route WHERE origin<>? AND (active=? OR selected=?)",
                            (origin,origin,origin)).fetchone():
                return None
            return origin if _current_sid(origin, sid) else None
        target, stored = row
        if not _current_sid(target, sid):
            return None
        if stored.startswith(_UDID_PREFIX):
            wire = _wire_device(udid_raw)
            if not wire or _active_device(conn, origin) != wire:
                return None
            record = conn.execute("SELECT status FROM profile_authorized_device WHERE origin=? AND device_hash=?",
                                  (origin,wire)).fetchone()
            return target if record and record[0] == "authorized" else None
        allowed, _ = _device_check(stored, payload, udid_raw, target, sid, False)
        return target if allowed else None
