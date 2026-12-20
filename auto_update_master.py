#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synchronize Umamusume Global's Steam master.mdb into the server root.

Designed to run before server/launcher.py. It never edits accounts/configuration
or Python sources. It refuses incompatible SQLite schemas and keeps backups.
"""
from __future__ import annotations
import argparse, hashlib, logging, os, re, shutil, sqlite3, subprocess, sys, tempfile, time, uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "master.mdb"
LOG_PATH = ROOT / "auto_update_master.log"
REQUIRED = {"chara_data", "card_data", "support_card_data", "gacha_data", "gacha_available", "banner_data", "text_data"}
GAME = "UmamusumePrettyDerby"
DATA = "UmamusumePrettyDerby_Data"

log = logging.getLogger("uma-master-sync")
log.setLevel(logging.INFO)
_fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
_sh = logging.StreamHandler(sys.stdout); _sh.setFormatter(_fmt); log.addHandler(_sh)
try:
    _fh = logging.FileHandler(LOG_PATH, encoding="utf-8"); _fh.setFormatter(_fmt); log.addHandler(_fh)
except OSError:
    pass


def steam_roots() -> list[Path]:
    roots: list[Path] = []
    if os.name == "nt":
        for key in ("ProgramFiles(x86)", "ProgramFiles"):
            base = os.environ.get(key)
            if base: roots.append(Path(base) / "Steam")
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                roots.insert(0, Path(winreg.QueryValueEx(k, "SteamPath")[0]))
        except OSError:
            pass
    else:
        home = Path.home()
        roots += [home / ".local/share/Steam", home / ".steam/steam"]
    out: list[Path] = []
    for root in roots:
        out.append(root)
        vdf = root / "steamapps/libraryfolders.vdf"
        if vdf.is_file():
            try:
                content = vdf.read_text(errors="ignore")
                for raw in re.findall(r'"path"\s*"([^"]+)"', content):
                    out.append(Path(raw.replace("\\\\", "\\")))
            except OSError:
                pass
    unique, seen = [], set()
    for p in out:
        k = str(p).casefold()
        if k not in seen: seen.add(k); unique.append(p)
    return unique


def find_source(explicit: Path | None = None) -> Path | None:
    if explicit:
        return explicit.expanduser().resolve()
    game_dir = os.environ.get("UMA_GAME_DIR")
    if game_dir:
        p = Path(game_dir) / DATA / "Persistent/master/master.mdb"
        if p.is_file(): return p.resolve()
    for steam in steam_roots():
        p = steam / "steamapps/common" / GAME / DATA / "Persistent/master/master.mdb"
        if p.is_file(): return p.resolve()
    return None


def connect(path: Path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""): h.update(chunk)
    return h.hexdigest()


def validate(path: Path) -> tuple[int, int]:
    if not path.is_file() or path.stat().st_size < 1_000_000:
        raise RuntimeError(f"La base no existe o es demasiado pequeña: {path}")
    with closing(connect(path)) as db:
        check = db.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok": raise RuntimeError(f"PRAGMA quick_check: {check!r}")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = REQUIRED - tables
        if missing: raise RuntimeError("Faltan tablas Global esenciales: " + ", ".join(sorted(missing)))
        return len(tables), int(db.execute("SELECT COUNT(*) FROM chara_data").fetchone()[0])


def schema(path: Path) -> dict:
    with closing(connect(path)) as db:
        return {(r[0], r[1], r[2]): (r[3] or "") for r in db.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}


def wait_stable(path: Path, observations=3, delay=2.0, timeout=60.0):
    previous, stable = None, 0
    deadline = time.monotonic() + timeout
    while stable < observations:
        if time.monotonic() >= deadline:
            raise TimeoutError("La base de origen no se estabilizó dentro del plazo.")
        if not path.is_file(): raise RuntimeError(f"No se encuentra la base de Steam: {path}")
        st = path.stat(); current = (st.st_size, st.st_mtime_ns)
        stable = stable + 1 if current == previous else 0
        previous = current
        if stable < observations: time.sleep(min(delay, max(0, deadline - time.monotonic())))


def clear_negative_icon_cache() -> int:
    folder = ROOT / "admin_panel/cache/icons"
    removed = 0
    if folder.is_dir():
        for miss in folder.rglob("*.miss"):
            try: miss.unlink(); removed += 1
            except OSError as exc: log.warning("No se pudo borrar %s: %s", miss, exc)
    return removed


def _reject_sidecars(source: Path):
    # A standalone byte copy is not a snapshot of a database with live
    # transactions in a SQLite sidecar file.
    for suffix in ("-wal", "-journal"):
        sidecar = source.with_name(source.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise RuntimeError(f"Base con transacción pendiente: {sidecar.name}. Cierra el proceso escritor.")


def apply(source: Path, target: Path = TARGET) -> bool:
    source, target = source.resolve(), target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = target.with_name(target.name + ".sync.lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RuntimeError("Otra sincronización está activa. Si se interrumpió, comprueba los procesos antes de retirar el bloqueo.") from exc
    try:
        os.close(fd)
        return _apply_locked(source, target)
    finally:
        lock.unlink(missing_ok=True)


def _apply_locked(source: Path, target: Path) -> bool:
    if source == target: raise RuntimeError("Origen y destino son la misma base; no se modificará Steam.")
    log.info("Origen Steam: %s", source)
    log.info("Destino servidor: %s", target)
    wait_stable(source)
    _reject_sidecars(source)
    _reject_sidecars(target)
    new_hash = sha256(source)
    if target.is_file() and sha256(target) == new_hash:
        log.info("La base del servidor ya coincide con Steam; no hay cambios.")
        validate(target)
        return False
    tables, charas = validate(source)
    log.info("Base nueva válida: %d tablas; %d filas chara_data; SHA-256 %s", tables, charas, new_hash)
    if target.is_file():
        validate(target)
        old_schema, new_schema = schema(target), schema(source)
        if old_schema != new_schema:
            added = sorted(set(new_schema) - set(old_schema))
            removed = sorted(set(old_schema) - set(new_schema))
            changed = sorted(k for k in set(old_schema) & set(new_schema) if old_schema[k] != new_schema[k])
            log.error("ACTUALIZACIÓN BLOQUEADA: cambió el esquema SQLite; no se reemplazó master.mdb.")
            for k in added[:20]: log.error("  añadido: %s", k)
            for k in removed[:20]: log.error("  eliminado: %s", k)
            for k in changed[:20]: log.error("  definición modificada: %s", k)
            raise RuntimeError("El esquema nuevo requiere revisar compatibilidad del código antes de aplicarlo.")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=target.name + ".", suffix=".incoming", dir=target.parent)
    os.close(fd)
    temp = Path(filename)
    try:
        shutil.copy2(source, temp)
        validate(temp)
        _reject_sidecars(source)
        if sha256(temp) != new_hash or sha256(source) != new_hash:
            raise RuntimeError("La base de origen cambió durante la copia; no se reemplazará el destino.")
        if target.is_file():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = target.with_name(f"{target.stem}.backup_{stamp}_{uuid.uuid4().hex[:8]}{target.suffix}")
            shutil.copy2(target, backup)
            log.info("Backup creado: %s", backup)
        _reject_sidecars(target)
        os.replace(temp, target)
        cleared = clear_negative_icon_cache()
        log.info("master.mdb actualizada correctamente.")
        log.info("Marcadores de iconos no encontrados eliminados: %d (PNG existentes conservados).", cleared)
        log.info("Los catálogos de Umas, cartas y banners del panel se cargarán desde esta DB al iniciar sus workers.")
        return True
    finally:
        try: temp.unlink(missing_ok=True)
        except OSError: pass



def sync_banner_art() -> None:
    """Fill missing normal and special banner artwork using the local cache.

    The importer caches GameTora JSON for 30 days, downloads sequentially,
    and treats failures as non-fatal so server startup/master sync can proceed.
    It never contacts Cygames or the game client.
    """
    script = ROOT / "tools" / "import_gacha_banner_art.py"
    if not script.is_file():
        log.warning("No existe %s; se omite la sincronización de imágenes de banners.", script)
        return
    try:
        log.info("Sincronizando artwork de banners normales y especiales (máximo 10 imágenes por arranque; caché de fuentes 30 días).")
        result = subprocess.run(
            [sys.executable, str(script), "--auto", "--limit", "10", "--delay", "3"],
            cwd=ROOT, timeout=240, check=False,
        )
        if result.returncode:
            log.warning("La sincronización de artwork terminó con código %s; el servidor continuará con las imágenes ya almacenadas.", result.returncode)
        else:
            log.info("Sincronización de artwork de banners finalizada.")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("No se pudo completar la sincronización de artwork: %s. Se conservan las imágenes locales.", exc)


def main() -> int:
    ap = argparse.ArgumentParser(description="Sincroniza master.mdb Global antes de arrancar UmamusumePS.")
    ap.add_argument("--source", type=Path, help="Ruta explícita a la master.mdb de Steam.")
    ap.add_argument("--target", type=Path, default=TARGET, help=argparse.SUPPRESS)
    ap.add_argument("--watch", action="store_true", help="Vigila Steam y aplica nuevas bases (requiere reiniciar servidor después).")
    ap.add_argument("--interval", type=int, default=60, help="Segundos entre comprobaciones en modo watch.")
    args = ap.parse_args()
    try:
        source = find_source(args.source)
        if source is None:
            if args.target.is_file():
                validate(args.target)
                log.warning("No se detectó la instalación Steam. Se usará la master.mdb existente del servidor.")
                sync_banner_art()
                return 0
            raise RuntimeError("No se encontró master.mdb de Steam ni existe una master.mdb en la raíz del servidor.")
        if not args.watch:
            apply(source, args.target)
            sync_banner_art()
            return 0
        log.info("Modo vigilancia activo. El servidor que ya esté ejecutándose NO recarga su DB en caliente.")
        last = None
        while True:
            try:
                st = source.stat(); marker = (st.st_size, st.st_mtime_ns)
                if marker != last:
                    apply(source, args.target); last = marker
            except Exception as exc: log.error("No se pudo sincronizar: %s", exc)
            time.sleep(max(10, args.interval))
    except Exception as exc:
        log.error("No se pudo actualizar master.mdb: %s", exc)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
