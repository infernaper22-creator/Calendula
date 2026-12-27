#!/usr/bin/env python3
"""Conservative regional GameTora gacha banner artwork importer for UmamusumePS.

Uses GameTora's public, versioned JSON data to discover real Global banner IDs,
then downloads the confirmed artwork path:
  /images/umamusume/en/gacha/img_bnr_gacha_<banner_id>.png

Explicit opt-in only; bounded, cached, no HTML crawling or background requests.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

ROOT = Path(__file__).resolve().parents[1]
CACHE_ROOT = ROOT / "admin_panel" / "cache" / "gacha_sources"
ART_ROOT = ROOT / "admin_panel" / "cache" / "icons" / "banner"
MANIFEST = CACHE_ROOT / "banner_art_manifest.json"
SOURCE_MANIFEST_URL = "https://gametora.com/data/manifests/umamusume.json"
DATA_BASE = "https://gametora.com/data/umamusume/"
IMAGE_BASE = "https://gametora.com/images/umamusume/en/gacha/img_bnr_gacha_"
JP_IMAGE_BASE = "https://gametora.com/images/umamusume/gacha/img_bnr_gacha_"
USER_AGENT = "UmamusumePS-local-banner-art-importer/2.0 (manual, cached, low-rate)"
SOURCE_TTL = 30 * 24 * 3600
MAX_JSON = 40 * 1024 * 1024
MAX_IMAGE = 8 * 1024 * 1024

# The two history datasets define which banners actually belong to Global's
# character/support standard history. The mapping datasets add featured cards.
DATA_KEYS = (
    "en/gacha/char-standard",
    "en/gacha/support-standard",
    "gacha/char_banners",
    "gacha/support_banners",
    "character-cards",
    "support-cards",
)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class JPRedirectPolicy(HTTPRedirectHandler):
    """Keep JP preview requests on the verified HTTPS origin."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        if (parsed.scheme != "https" or parsed.hostname != "gametora.com"
                or parsed.port not in (None, 443) or parsed.username or parsed.password):
            raise RuntimeError("unexpected redirect from JP preview source")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request_bytes(url: str, accept: str, cap: int) -> tuple[bytes, str]:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    try:
        # Do not change the established Global importer transport.
        opener = (build_opener(JPRedirectPolicy()).open
                  if url.startswith(JP_IMAGE_BASE) or url == "https://gametora.com/robots.txt"
                  else urlopen)
        with opener(req, timeout=30) as response:
            content_type = response.headers.get("Content-Type", "")
            data = response.read(cap + 1)
            if len(data) > cap:
                raise RuntimeError(f"respuesta supera el límite de {cap // (1024 * 1024)} MB; se detiene.")
            return data, content_type
    except HTTPError as exc:
        if exc.code in (403, 429):
            raise RuntimeError(f"HTTP {exc.code} desde {urlparse(url).hostname}; parada inmediata para evitar insistir.") from exc
        if exc.code == 404:
            raise FileNotFoundError(url) from exc
        raise RuntimeError(f"HTTP {exc.code} al consultar {url}; no se reintentará.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"fallo de red al consultar {url} ({exc}); no se reintentará.") from exc


def fetch_json_doc(cache_key: str, url: str, force: bool, delay: float, last_request: list[float]) -> object:
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", cache_key)
    body_path = CACHE_ROOT / f"gametora_{safe}.json"
    meta_path = CACHE_ROOT / f"gametora_{safe}.meta.json"
    meta = read_json(meta_path, {}) or {}
    fresh = time.time() - float(meta.get("fetched_at", 0) or 0) < SOURCE_TTL
    if body_path.is_file() and fresh and not force and meta.get("url") == url:
        print(f"[CACHE] {cache_key}: reutilizado ({int((time.time()-meta.get('fetched_at',0))//86400)} días; 0 peticiones).")
        value = read_json(body_path)
        if value is not None:
            return value
    if last_request:
        elapsed = time.monotonic() - last_request[0]
        if elapsed < delay:
            time.sleep(delay - elapsed)
    try:
        data, content_type = request_bytes(url, "application/json", MAX_JSON)
    except FileNotFoundError as exc:
        raise RuntimeError(f"{cache_key}: GameTora devolvió HTTP 404 para el dataset; se detiene sin intentar imágenes.") from exc
    last_request[:] = [time.monotonic()]
    if "json" not in content_type.lower() and not data.lstrip().startswith((b"{", b"[")):
        raise RuntimeError(f"{cache_key}: respuesta inesperada ({content_type}); no se guardó.")
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(f"{cache_key}: JSON inválido; no se guardó.") from exc
    body_path.write_bytes(data)
    write_json(meta_path, {"url": url, "fetched_at": time.time(), "sha256": hashlib.sha256(data).hexdigest()})
    print(f"[FETCH] {cache_key}: {len(data):,} bytes guardados.")
    return value


def iter_dicts(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from iter_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from iter_dicts(child)


def int_value(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def add_banner(target: dict, banner_id, start=None, end=None, kind=None):
    bid = int_value(banner_id)
    if bid is None or bid < 30000 or bid > 39999:
        return
    row = target.setdefault(bid, {"id": bid, "start": None, "end": None, "types": set(), "featured_cards": [], "featured_characters": []})
    if int_value(start) is not None:
        row["start"] = int(start)
    if int_value(end) is not None:
        row["end"] = int(end)
    if kind:
        row["types"].add(kind)


def extract_history_banners(data, kind: str, target: dict) -> int:
    count = 0
    for obj in iter_dicts(data):
        # The history endpoint's records use id/start/end. Avoid interpreting
        # card IDs as banner IDs by requiring the date field as well.
        bid = int_value(obj.get("id"))
        start = int_value(obj.get("start"))
        if bid is not None and start is not None and 30000 <= bid <= 39999:
            add_banner(target, bid, start, obj.get("end"), kind)
            count += 1
    return count


def card_name(card: dict) -> str:
    for key in ("name_en", "char_name", "title_en_gl", "title_en", "title"):
        value = card.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().strip("[]")
    return ""


def build_card_lookup(data, id_field: str) -> dict[int, dict]:
    result = {}
    for obj in iter_dicts(data):
        cid = int_value(obj.get(id_field))
        if cid is not None:
            result[cid] = obj
    return result


def extract_card_banner_map(data, card_field: str, cards: dict[int, dict], kind: str, banners: dict) -> int:
    linked = 0
    for obj in iter_dicts(data):
        card_id = int_value(obj.get(card_field))
        locale_map = obj.get("banners")
        if card_id is None or not isinstance(locale_map, dict):
            continue
        en_rows = locale_map.get("en")
        if not isinstance(en_rows, list):
            continue
        card = cards.get(card_id, {})
        name = card_name(card)
        for entry in en_rows:
            if not isinstance(entry, dict):
                continue
            bid = int_value(entry.get("id"))
            if bid is None:
                continue
            # Mapping datasets cover multiple banner types/regions. Enrich
            # only IDs already present in the two Global history datasets.
            row = banners.get(bid)
            if row is None:
                continue
            label = {"id": card_id, "name": name, "type": kind}
            if label not in row["featured_cards"]:
                row["featured_cards"].append(label)
            if name and name not in row["featured_characters"]:
                row["featured_characters"].append(name)
            linked += 1
    return linked


def png_dimensions(data: bytes):
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def fetch_banner_png(banner_id: int) -> bytes:
    url = f"{IMAGE_BASE}{banner_id:05d}.png"
    data, content_type = request_bytes(url, "image/png", MAX_IMAGE)
    if "image/png" not in content_type.lower():
        raise RuntimeError(f"banner {banner_id}: el servidor no devolvió image/png ({content_type}).")
    dims = png_dimensions(data)
    if not dims or dims[0] < 500 or dims[1] < 120 or dims[0] / max(1, dims[1]) < 1.5:
        raise RuntimeError(f"banner {banner_id}: respuesta PNG no válida o dimensiones inesperadas ({dims}).")
    return data


def special_gacha_rows() -> list[dict]:
    """Add special/ticket pools with a real banner_data image association.

    GameTora's standard-history JSON does not list these pools. Their gacha IDs
    are still deterministic local asset candidates; missing files are cached
    for 30 days and never retried in a loop.
    """
    master = ROOT / "master.mdb"
    if not master.is_file():
        return []
    try:
        db = sqlite3.connect(f"file:{master.as_posix()}?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT g.id, g.start_date, g.end_date,
                   MAX(COALESCE(b.banner_image_id, b.banner_id, 0)) AS image_id
            FROM gacha_data g
            JOIN banner_data b ON b.transition=g.id AND b.type=1
            WHERE g.type=5 AND COALESCE(b.banner_image_id, b.banner_id, 0)>0
            GROUP BY g.id, g.start_date, g.end_date
            ORDER BY g.start_date, g.id
        """).fetchall()
        db.close()
        return [{"id": int(r["id"]), "start": int(r["start_date"] or 0),
                 "end": int(r["end_date"] or 0), "types": ["special"],
                 "featured_cards": [], "featured_characters": [], "special": True,
                 "image_ids": list(dict.fromkeys([int(r["id"]), int(r["image_id"])]))}
                for r in rows]
    except (sqlite3.Error, OSError, ValueError) as exc:
        print(f"[WARN] No se pudieron enumerar los banners especiales del master: {exc}")
        return []


def jp_master_rows(master: Path) -> list[dict]:
    """Only use artwork IDs associated with real banners in the JP master."""
    with sqlite3.connect(master.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT g.id, g.start_date, g.end_date, b.banner_image_id, b.banner_id
            FROM gacha_data g LEFT JOIN banner_data b
            ON b.transition=g.id AND b.type=1 ORDER BY g.id, b.priority DESC
        """).fetchall()
    result = {}
    for r in rows:
        gid = int(r["id"])
        row = result.setdefault(gid, {"id": gid, "start": int(r["start_date"] or 0),
                                     "end": int(r["end_date"] or 0), "types": [],
                                     "featured_cards": [], "featured_characters": [], "image_ids": []})
        image = int(r["banner_image_id"] or r["banner_id"] or 0)
        if image > 0 and image not in row["image_ids"]:
            row["image_ids"].append(image)
    return [r for r in result.values() if r["image_ids"]]


def intact_png(data: bytes) -> bool:
    """Check PNG chunk integrity without decoding or importing any art."""
    import zlib
    if not png_dimensions(data):
        return False
    offset = 8
    has_data = False
    while offset + 12 <= len(data):
        length = int.from_bytes(data[offset:offset + 4], "big")
        end = offset + 12 + length
        if end > len(data):
            return False
        kind = data[offset + 4:offset + 8]
        if offset == 8 and (kind != b"IHDR" or length != 13):
            return False
        if zlib.crc32(data[offset + 4:end - 4]) != int.from_bytes(data[end - 4:end], "big"):
            return False
        if kind == b"IDAT":
            has_data = True
        if kind == b"IEND":
            return has_data and length == 0 and end == len(data)
        offset = end
    return False


def import_jp_local(master: Path, source: Path, dry_run: bool = False) -> int:
    """Import explicitly supplied, authorized PNGs named by JP gacha ID.

    No guessed URLs, no deletion of cached images, no Global cache writes.
    Master banner associations are metadata, not proof of artwork URLs.
    """
    with sqlite3.connect(master.resolve().as_uri() + "?mode=ro", uri=True) as db:
        ids = {int(r[0]) for r in db.execute("SELECT id FROM gacha_data")}
    art_root = ART_ROOT / "jp"
    manifest = CACHE_ROOT / "jp" / "banner_art_manifest.json"
    previous = read_json(manifest, {}) or {}
    entries = previous.get("banners", {})
    if not isinstance(entries, dict):
        entries = {}
    imported = invalid = cached = 0
    for gid in sorted(ids):
        target = art_root / f"{gid}.png"
        picture = source / target.name
        if not picture.is_file():
            cached += target.is_file()
            continue
        if picture.stat().st_size > MAX_IMAGE:
            invalid += 1
            continue
        data = picture.read_bytes()
        dims = png_dimensions(data)
        if not intact_png(data) or not dims or dims[0] < 500 or dims[1] < 120 or dims[0] / dims[1] < 1.5:
            invalid += 1
            print(f"[WARN] JP banner {gid}: invalid PNG; previous cache retained.")
            continue
        if target.is_file() and target.stat().st_size == len(data) and target.read_bytes() == data:
            cached += 1
            continue
        if not dry_run:
            art_root.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(".png.tmp")
            temp.write_bytes(data)
            temp.replace(target)
            entries[str(gid)] = {**entries.get(str(gid), {}), "id": gid,
                                 "local_file": target.name, "source": "authorized local import",
                                 "sha256": hashlib.sha256(data).hexdigest(),
                                 "width": dims[0], "height": dims[1]}
        imported += 1
    if imported and not dry_run:
        previous["banners"] = entries
        previous["updated_at"] = utc_now()
        manifest.parent.mkdir(parents=True, exist_ok=True)
        write_json(manifest, previous)
    print(f"[JP ART] catalog={len(ids)} imported={imported} cached={cached} invalid={invalid}; source={source}")
    if not imported:
        print("[JP ART] No new authorized PNGs found; existing JP and legacy previews retained.")
    return 2 if invalid or not (imported or cached) else 0



def jp_remote_candidates(master: Path) -> list[dict]:
    """Use only the verified master association: image ID = gacha ID + 100000.

    GameTora's JP path uses the gacha ID, not the asset ID. Unknown
    associations are intentionally omitted rather than trying arbitrary URLs.
    """
    rows = jp_master_rows(master)
    return [dict(row, source_url=f"{JP_IMAGE_BASE}{row['id']:05d}.png")
            for row in rows if row["id"] > 0 and row["id"] + 100000 in row["image_ids"]]


def jp_robots_policy():
    """Fetch the current public robots policy before an opt-in network batch."""
    from urllib.robotparser import RobotFileParser

    data, content_type = request_bytes("https://gametora.com/robots.txt", "text/plain", 256 * 1024)
    if "text/plain" not in content_type.lower():
        raise RuntimeError("GameTora robots.txt did not return text/plain")
    policy = RobotFileParser()
    policy.parse(data.decode("utf-8-sig").splitlines())
    return policy


def valid_banner_png(data: bytes):
    """Return dimensions only for a complete, banner-shaped PNG."""
    dims = png_dimensions(data)
    if (not intact_png(data) or not dims or dims[0] < 160 or dims[1] < 50
            or dims[0] / dims[1] < 1.5 or dims[0] * dims[1] > 16_000_000):
        return None
    return dims


def import_jp_remote(master: Path, limit: int, delay: float, dry_run: bool = False,
                     start_id=None, end_id=None, refresh=False) -> int:
    """Incrementally fill the JP panel cache from the verified public path.

    Limits count actual image requests. Cache 404 only; stop on permission,
    rate limit, network or format errors. Never delete a previous PNG or
    touch Global. Dry-run is all-local and writes nothing.
    """
    rows = jp_remote_candidates(master)
    rows = [r for r in rows if (start_id is None or r["id"] >= start_id)
            and (end_id is None or r["id"] <= end_id)]
    rows.sort(key=lambda r: (-int(r["start"]), -r["id"]))
    art_root = ART_ROOT / "jp"
    manifest = CACHE_ROOT / "jp" / "banner_art_manifest.json"
    previous = read_json(manifest, {}) or {}
    if not isinstance(previous, dict):
        previous = {}
    entries = previous.get("banners", {})
    if not isinstance(entries, dict):
        entries = {}
    pending = []
    cached = missed = downloaded = attempted = not_found = 0
    for row in rows:
        gid = row["id"]
        target = art_root / f"{gid}.png"
        if target.is_file() and target.stat().st_size <= MAX_IMAGE and valid_banner_png(target.read_bytes()):
            cached += 1
            continue
        miss = read_json(art_root / f"{gid}.miss.json", {}) or {}
        # Old JP misses used the wrong graphic IDs, so exact URL equality is
        # required to reuse a negative entry.
        if (not refresh and isinstance(miss, dict) and miss.get("source_url") == row["source_url"]
                and miss.get("status") == 404 and isinstance(miss.get("checked_at"), (int, float))
                and 0 <= time.time() - miss["checked_at"] < SOURCE_TTL):
            missed += 1
            continue
        pending.append(row)
    print(f"[JP ART] candidates={len(rows)} cached={cached} negative_cache={missed} pending={len(pending)}")
    if dry_run:
        for row in pending[:limit]:
            print(f"[DRY] {row['id']} -> {row['source_url']}")
        return 0
    if not pending:
        return 0 if cached or missed else 2
    print("[JP ART] Explicit request for publicly accessible previews; use only with permission.")
    try:
        policy = jp_robots_policy()
    except (RuntimeError, FileNotFoundError, UnicodeError) as exc:
        print(f"[STOP] JP robots policy: {exc}; existing cache retained.")
        return 2
    crawl_delay = policy.crawl_delay(USER_AGENT)
    request_rate = policy.request_rate(USER_AGENT)
    delay = max(delay, crawl_delay or 0,
                request_rate.seconds / request_rate.requests if request_rate and request_rate.requests else 0)
    last_request = time.monotonic()
    stopped = False
    for row in pending:
        if attempted >= limit:
            break
        gid, url = row["id"], row["source_url"]
        if not policy.can_fetch(USER_AGENT, url):
            print("[STOP] JP artwork disallowed by robots.txt; no request made.")
            stopped = True
            break
        time.sleep(max(0, delay - (time.monotonic() - last_request)))
        attempted += 1
        try:
            data, kind = request_bytes(url, "image/png", MAX_IMAGE)
            dims = valid_banner_png(data) if "image/png" in kind.lower() else None
            if not dims:
                raise RuntimeError("invalid or unexpected PNG")
        except FileNotFoundError:
            write_json(art_root / f"{gid}.miss.json",
                       {"source_url": url, "checked_at": time.time(), "status": 404})
            not_found += 1
            print(f"[MISS] JP {gid}: HTTP 404 (cached)")
            last_request = time.monotonic()
            continue
        except RuntimeError as exc:
            print(f"[STOP] JP {gid}: {exc}; existing cache retained.")
            stopped = True
            break
        last_request = time.monotonic()
        art_root.mkdir(parents=True, exist_ok=True)
        target = art_root / f"{gid}.png"
        temp = target.with_suffix(".png.tmp")
        temp.write_bytes(data)
        temp.replace(target)
        entries[str(gid)] = {**entries.get(str(gid), {}), **row,
                             "local_file": target.name, "source": "GameTora JP",
                             "source_image_id": gid + 100000,
                             "sha256": hashlib.sha256(data).hexdigest(),
                             "width": dims[0], "height": dims[1], "imported_at": utc_now()}
        previous["banners"] = entries
        previous["updated_at"] = utc_now()
        write_json(manifest, previous)
        downloaded += 1
        print(f"[OK] JP {gid}: {dims[0]}x{dims[1]} ({len(data):,} bytes)")
    print(f"[JP ART] attempted={attempted} downloaded={downloaded} not_found={not_found} remaining={len(pending)-attempted} cached={cached}")
    return 2 if stopped else 0

def main() -> int:
    global CACHE_ROOT, ART_ROOT, MANIFEST, IMAGE_BASE
    ap = argparse.ArgumentParser(description="Importa previsualizaciones regionales de banners desde GameTora.")
    ap.add_argument("--region", choices=("global", "jp"), default="global")
    ap.add_argument("--master", type=Path, help="ruta a master.mdb JP (solo lectura)")
    ap.add_argument("--jp-art-dir", type=Path, help="local-only import of authorized PNG files named by JP gacha ID")
    ap.add_argument("--dry-run", action="store_true", help="descubre IDs y muestra URLs; no descarga imágenes")
    ap.add_argument("--auto", action="store_true", help="modo de sincronización automática desde el actualizador del servidor")
    ap.add_argument("--limit", type=int, default=10, help="máximo de intentos de imagen por ejecución (1-20)")
    ap.add_argument("--delay", type=float, default=4.0, help="pausa mínima entre peticiones externas (mínimo 3 s)")
    ap.add_argument("--refresh-sources", action="store_true", help="actualiza manifiesto y JSON aunque la caché tenga menos de 30 días")
    ap.add_argument("--start-id", type=int, default=None, help="opcional: no procesar IDs inferiores a este valor")
    ap.add_argument("--end-id", type=int, default=None, help="opcional: no procesar IDs superiores a este valor")
    args = ap.parse_args()
    if not 1 <= args.limit <= 20:
        ap.error("--limit debe estar entre 1 y 20")
    if args.delay < 3:
        ap.error("--delay no puede ser inferior a 3 segundos")

    if args.region == "jp":
        if args.master is None or not args.master.is_file():
            ap.error("--region jp requiere --master con el master.mdb JP")
        try:
            if args.jp_art_dir is not None:
                return import_jp_local(args.master, args.jp_art_dir, args.dry_run)
            source = CACHE_ROOT / "jp" / "artwork"
            if source.is_dir() and not args.dry_run:
                import_jp_local(args.master, source)
            return import_jp_remote(args.master, args.limit, args.delay, args.dry_run,
                                    args.start_id, args.end_id, args.refresh_sources)
        except (sqlite3.Error, OSError, ValueError) as exc:
            print(f"[STOP] JP artwork: {exc}; caches retained.")
            return 2
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    ART_ROOT.mkdir(parents=True, exist_ok=True)
    print("UmamusumePS — importador regional de banners GameTora")
    print("Modo automático de baja frecuencia." if args.auto else "Modo manual; el panel nunca realiza peticiones externas.")
    last_request: list[float] = []
    try:
        source_manifest = fetch_json_doc("manifest", SOURCE_MANIFEST_URL, args.refresh_sources, args.delay, last_request)
        if not isinstance(source_manifest, dict):
            raise RuntimeError("manifiesto GameTora inesperado.")
        hashes = source_manifest
        docs = {}
        for key in DATA_KEYS:
            digest = hashes.get(key)
            if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{8,64}", digest):
                raise RuntimeError(f"el manifiesto no contiene un hash válido para {key}; se detiene sin descargar imágenes.")
            url = f"{DATA_BASE}{key}.{digest}.json"
            docs[key] = fetch_json_doc(key, url, args.refresh_sources, args.delay, last_request)
    except RuntimeError as exc:
        print(f"[STOP] {exc}")
        return 2

    banners: dict[int, dict] = {}
    n_char = extract_history_banners(docs["en/gacha/char-standard"], "character", banners)
    n_sup = extract_history_banners(docs["en/gacha/support-standard"], "support", banners)
    char_cards = build_card_lookup(docs["character-cards"], "card_id")
    support_cards = build_card_lookup(docs["support-cards"], "support_id")
    char_links = extract_card_banner_map(docs["gacha/char_banners"], "card_id", char_cards, "character", banners)
    support_links = extract_card_banner_map(docs["gacha/support_banners"], "support_id", support_cards, "support", banners)

    rows = sorted(banners.values(), key=lambda x: (x.get("start") or 0, x["id"]))
    known_ids = {int(row["id"]) for row in rows}
    for special in special_gacha_rows():
        if int(special["id"]) not in known_ids:
            rows.append(special)
    rows.sort(key=lambda x: (x.get("start") or 0, x["id"]))
    for row in rows:
        row["types"] = sorted(row["types"])
        row["featured_cards"].sort(key=lambda x: (x["type"], x["id"]))
        row["featured_characters"] = sorted(row["featured_characters"])
    if args.start_id is not None:
        rows = [r for r in rows if r["id"] >= args.start_id]
    if args.end_id is not None:
        rows = [r for r in rows if r["id"] <= args.end_id]

    print(f"[CATALOG] {len(rows)} banners {args.region} (incluye pools especiales con artwork asociado) | character-history={n_char}, support-history={n_sup}.")
    print(f"[LINKS] featured-card associations: character={char_links}, support={support_links}.")
    missing = []
    for row in rows:
        image_path = ART_ROOT / f"{row['id']}.png"
        miss_path = ART_ROOT / f"{row['id']}.miss.json"
        if image_path.is_file() and image_path.stat().st_size > 100:
            row["local_file"] = image_path.name
        elif miss_path.is_file():
            miss = read_json(miss_path, {}) or {}
            candidate_ids = row.get("image_ids") or [row["id"]]
            expected_urls = [f"{IMAGE_BASE}{int(x):05d}.png" for x in candidate_ids]
            cached_urls = miss.get("source_urls") or ([miss.get("source_url")] if miss.get("source_url") else [])
            same_source = set(cached_urls) == set(expected_urls)
            if same_source and time.time() - float(miss.get("checked_at", 0) or 0) < SOURCE_TTL:
                row["image_status"] = "not_found_cached"
            else:
                missing.append(row)
        else:
            missing.append(row)

    # Prioritize special pools and the newest regular banners; older artwork
    # is filled in on subsequent starts without re-downloading existing files.
    missing.sort(key=lambda r: (0 if r.get("special") else 1, -int(r.get("start") or 0), -int(r["id"])))

    if args.dry_run:
        for row in rows:
            status = row.get("image_status", "local" if row.get("local_file") else "candidate")
            date = dt.datetime.fromtimestamp(row["start"], dt.timezone.utc).date().isoformat() if row.get("start") else "fecha-desconocida"
            names = ", ".join(row["featured_characters"][:5]) or "cartas no asociadas"
            print(f"  [DRY] {row['id']} | {date} | {','.join(row['types']) or 'history'} | {names} | {IMAGE_BASE}{row['id']:05d}.png | {status}")
        print("[DRY-RUN] No se descargó ninguna imagen.")
        return 0

    attempted = downloaded = not_found = 0
    out_manifest = read_json(MANIFEST, {}) or {}
    out_entries = out_manifest.get("banners", {}) if isinstance(out_manifest.get("banners"), dict) else {}
    for row in missing:
        if attempted >= args.limit:
            break
        attempted += 1
        if last_request:
            elapsed = time.monotonic() - last_request[0]
            if elapsed < args.delay:
                time.sleep(args.delay - elapsed)
        candidate_ids = row.get("image_ids") or [row["id"]]
        data = None
        used_url = None
        used_image_id = None
        all_urls = [f"{IMAGE_BASE}{int(x):05d}.png" for x in candidate_ids]
        for candidate_id, url in zip(candidate_ids, all_urls):
            if last_request:
                elapsed = time.monotonic() - last_request[0]
                if elapsed < args.delay:
                    time.sleep(args.delay - elapsed)
            try:
                data = fetch_banner_png(int(candidate_id))
                used_url, used_image_id = url, int(candidate_id)
                last_request[:] = [time.monotonic()]
                break
            except FileNotFoundError:
                last_request[:] = [time.monotonic()]
                continue
            except RuntimeError as exc:
                print(f"[STOP] {exc}")
                data = None
                used_url = "STOP"
                break
        if data is None:
            if used_url == "STOP":
                break
            write_json(ART_ROOT / f"{row['id']}.miss.json", {"id": row["id"], "checked_at": time.time(), "source_urls": all_urls, "status": 404})
            not_found += 1
            print(f"[MISS] {row['id']}: no se encontró artwork en sus IDs candidatos (se recordará durante 30 días).")
            continue
        target = ART_ROOT / f"{row['id']}.png"
        temp = target.with_suffix(".png.tmp")
        temp.write_bytes(data)
        temp.replace(target)
        dims = png_dimensions(data)
        row["local_file"] = target.name
        row["source_url"] = used_url
        row["source_image_id"] = used_image_id
        row["width"], row["height"] = dims
        row["sha256"] = hashlib.sha256(data).hexdigest()
        row["imported_at"] = utc_now()
        row["image_status"] = "downloaded"
        out_entries[str(row["id"])] = row
        downloaded += 1
        print(f"[OK] {row['id']}: {dims[0]}x{dims[1]} ({len(data):,} bytes).")

    # Keep catalog metadata for already-cached images too; this manifest is
    # additive and does not touch any character/support icon cache.
    for row in rows:
        if row.get("local_file"):
            out_entries.setdefault(str(row["id"]), row)
    out_manifest["source"] = "GameTora Global gacha history + banner/card mapping JSON + local special gacha IDs"
    out_manifest["image_pattern"] = IMAGE_BASE + "{banner_id:05d}.png"
    out_manifest["updated_at"] = utc_now()
    out_manifest["banners"] = out_entries
    write_json(MANIFEST, out_manifest)
    print(f"[DONE] intentos={attempted}, nuevas={downloaded}, inexistentes={not_found}.")
    print(f"[CACHE] Imágenes en {ART_ROOT}; manifiesto en {MANIFEST}.")
    print("El panel no realiza peticiones a GameTora: utiliza únicamente archivos locales.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
