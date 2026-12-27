"""One-stop setup + start for the UmaPS server. Called by the four root launchers
(start-global/start-jp, .ps1 for Windows and .sh for macOS/Linux).

    python server/launcher.py --region global|jp [--no-admin] [--reset-venv] [--yes]

Each run, idempotently:
  1. creates server/.venv and installs server/requirements.txt (again only when
     that file changes),
  2. mints a self-signed TLS key/cert for the region (the redirect plugin
     accepts the configured server's certificate, so nothing is installed into
     any trust store),
  3. checks for Rust -- offering to install it via rustup -- and builds the
     race engines when their sources are newer than the binaries,
  4. finds the game install, points MASTER_MDB_PATH at its master.mdb and
     extracts the race course data from its assets (tools/extract_race_assets.py)
     (installing plugin/hachimi_redirect.dll is left to the user; see README),
  5. starts the server, plus the admin panel (opened in your browser) unless
     --no-admin or --reload is given.

Only the standard library is used before the venv exists.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

SERVER = Path(__file__).resolve().parent
ROOT = SERVER.parent
VENV = SERVER / ".venv"
WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
VENV_PY = VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")
MIN_PY = (3, 11)

# Unprivileged ports on loopback: no root/admin, no setcap. The plugin is told
# the exact address in its Hachimi menu, so the official port 443 isn't needed.
REGIONS = {
    "global": dict(app="app.main:app", port=8443, admin_port=8189, cert="server", install="UmamusumePrettyDerby",
                   data="UmamusumePrettyDerby_Data", exe="UmamusumePrettyDerby.exe"),
    "jp": dict(app="app.jp.server:app", port=8444, admin_port=8190, cert="jp", install="UmamusumePrettyDerby_Jpn",
               data="UmamusumePrettyDerby_Jpn_Data", exe="UmamusumePrettyDerby_Jpn.exe"),
}
HOST = "127.0.0.1"

ASSUME_YES = False


def say(msg: str = "") -> None:
    print(msg, flush=True)


def step(msg: str) -> None:
    say(f"\n== {msg}")


def ask(question: str) -> bool:
    if ASSUME_YES:
        say(f"{question} [Y/n] y (--yes)")
        return True
    try:
        answer = input(f"{question} [Y/n] ").strip().lower()
    except EOFError:
        return False
    return answer in ("", "y", "yes")


def die(msg: str) -> "None":
    say(f"\nERROR: {msg}")
    sys.exit(1)


def run(cmd: list, **kw) -> None:
    say("  $ " + " ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], check=True, **kw)


# --- 1. venv -----------------------------------------------------------------

def ensure_venv(reset: bool) -> None:
    step("Python environment")
    if sys.version_info < MIN_PY:
        die(f"Python {MIN_PY[0]}.{MIN_PY[1]}+ is required (this is {platform.python_version()}).")
    if reset and VENV.exists():
        shutil.rmtree(VENV)
    if not VENV_PY.exists():
        say(f"  creating {VENV}")
        run([sys.executable, "-m", "venv", VENV])
    req = SERVER / "requirements.txt"
    stamp = VENV / ".requirements.sha256"
    digest = hashlib.sha256(req.read_bytes()).hexdigest()
    if not stamp.exists() or stamp.read_text().strip() != digest:
        run([VENV_PY, "-m", "pip", "install", "--disable-pip-version-check", "-q", "--upgrade", "pip"])
        run([VENV_PY, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", req])
        stamp.write_text(digest)
    say("  ok")


def in_venv() -> bool:
    try:
        return Path(sys.prefix).resolve() == VENV.resolve()
    except OSError:
        return False


# --- 2. certificates -----------------------------------------------------------

def ensure_cert(name: str) -> tuple[Path, Path]:
    step("TLS certificate")
    certs = SERVER / "certs"
    if name == "jp":
        import jp_local_tls
        key, cert, ca = jp_local_tls.configured_paths(certs)
        if ca is not None:
            jp_local_tls.validate(ca.parent)
            say("  JP local TLS: explicitly enabled development certificate")
            return key, cert
    key_path, cert_path = certs / f"{name}.key.pem", certs / f"{name}.cert.pem"
    if key_path.exists() and cert_path.exists():
        say(f"  ok ({cert_path.relative_to(ROOT)})")
        return key_path, cert_path

    import datetime
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    certs.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"UmaPS local {name}")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName([
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address(HOST)),
        ]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.TraditionalOpenSSL,
                                           serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    if not WINDOWS:
        key_path.chmod(0o600)
    say(f"  created {cert_path.relative_to(ROOT)}")
    return key_path, cert_path


# --- 3. Rust + race engines ----------------------------------------------------

def find_cargo() -> str | None:
    found = shutil.which("cargo")
    if found:
        return found
    home = Path.home() / ".cargo" / "bin" / ("cargo.exe" if WINDOWS else "cargo")
    return str(home) if home.exists() else None


def install_rust() -> None:
    if WINDOWS:
        # The GNU host toolchain ships its own linker, so no Visual Studio
        # Build Tools are needed for the race engines.
        exe = Path(tempfile.gettempdir()) / "rustup-init.exe"
        say("  downloading rustup-init.exe ...")
        urllib.request.urlretrieve("https://win.rustup.rs/x86_64", exe)
        run([exe, "-y", "--profile", "minimal", "--default-host", "x86_64-pc-windows-gnu"])
    else:
        if not shutil.which("curl"):
            die("curl is needed to install Rust. Install curl (or Rust from https://rustup.rs) and re-run.")
        run(["sh", "-c", "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal"])


def newest_mtime(paths: list[Path]) -> float:
    newest = 0.0
    for p in paths:
        if p.is_file():
            newest = max(newest, p.stat().st_mtime)
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    newest = max(newest, f.stat().st_mtime)
    return newest


def ensure_engines() -> None:
    step("Race engines (Rust)")
    cargo = find_cargo()
    if not cargo:
        say("  Rust is not installed. The race simulator is written in Rust and has to be")
        say("  built once on this machine (a few minutes).")
        if not ask("  Install Rust now via rustup (https://rustup.rs)?"):
            die("Rust is required. Install it from https://rustup.rs and re-run this launcher.")
        install_rust()
        cargo = find_cargo()
        if not cargo:
            die("Rust was installed but cargo isn't found. Open a new terminal and re-run.")
    for crate in ("race_exact_rs", "race_engine_rs"):
        root = SERVER / crate
        binary = root / "target" / "release" / (crate + (".exe" if WINDOWS else ""))
        sources = [root / "src", root / "Cargo.toml", root / "Cargo.lock"]
        if binary.exists() and binary.stat().st_mtime >= newest_mtime(sources):
            say(f"  {crate}: up to date")
            continue
        say(f"  building {crate} ...")
        cmd = [cargo, "build", "--release", "--quiet", "--manifest-path", root / "Cargo.toml",
               "--target-dir", root / "target"]
        if (root / "Cargo.lock").exists():
            cmd.insert(3, "--locked")
        # Compiler warnings are developer noise for someone just running the server.
        run(cmd, env=dict(os.environ, RUSTFLAGS="-Awarnings"))
        binary.touch()  # cargo skips relinking an unchanged crate; mark it fresh


# --- 4. game install, master.mdb, Hachimi plugin ---------------------------------

def steam_roots() -> list[Path]:
    home = Path.home()
    roots: list[Path] = []
    if WINDOWS:
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(env):
                roots.append(Path(os.environ[env]) / "Steam")
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                roots.insert(0, Path(winreg.QueryValueEx(k, "SteamPath")[0]))
        except OSError:
            pass
    elif MAC:
        prefix = Path(os.environ.get("UMA_WINEPREFIX", home / "Games" / "steam"))
        roots.append(prefix / "drive_c" / "Program Files (x86)" / "Steam")
    else:
        roots += [home / ".local/share/Steam", home / ".steam/steam",
                  home / ".var/app/com.valvesoftware.Steam/.local/share/Steam"]
    # Extra libraries listed in libraryfolders.vdf.
    libraries: list[Path] = []
    for root in roots:
        libraries.append(root)
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            for line in vdf.read_text(errors="ignore").splitlines():
                parts = line.strip().split('"')
                if len(parts) >= 4 and parts[1] == "path":
                    lib = parts[3].replace("\\\\", "\\")
                    if MAC or not WINDOWS:
                        # Wine-side paths (C:\..., Z:\...) inside a prefix.
                        if lib[1:3] == ":\\":
                            drive = lib[0].lower()
                            rest = lib[3:].replace("\\", "/")
                            lib = ("/" + rest) if drive == "z" else str(root.parents[2] / f"drive_{drive}" / rest)
                    libraries.append(Path(lib))
    seen, unique = set(), []
    for lib in libraries:
        key = str(lib).lower()
        if key not in seen:
            seen.add(key)
            unique.append(lib)
    return unique


def find_game(info: dict) -> Path | None:
    override = os.environ.get("UMA_GAME_DIR")
    if override:
        return Path(override)
    for lib in steam_roots():
        game = lib / "steamapps" / "common" / info["install"]
        if (game / info["exe"]).exists():
            return game
    return None


RACE_ASSETS = {"global": ("race_param_define_global.json", "Global"), "jp": ("race_param_define.json", "JP")}


def ensure_race_assets(region: str, persistent: Path | None) -> None:
    """Course tables + lane curves for the race engine, extracted from the
    user's own install (tools/extract_race_assets.py). Re-extracted after a
    game update changes the asset index."""
    name, label = RACE_ASSETS[region]
    out = SERVER / "data" / name
    meta = persistent / "meta" if persistent else None
    if out.exists() and not (meta and meta.exists() and meta.stat().st_mtime > out.stat().st_mtime):
        say("  race assets: up to date")
        return
    if not (meta and meta.exists()):
        die(f"server/data/{name} is missing and the game's data folder wasn't found to extract it. "
            "Use --game-dir so the launcher can find the game.")
    say("  extracting race course data from your game install ...")
    run([VENV_PY, ROOT / "tools" / "extract_race_assets.py", "--region", label,
         "--persistent", persistent, "--output", out])


def setup_game(region: str, info: dict) -> None:
    step("Game install")
    game = find_game(info)
    if not game:
        say(f"  {info['install']} not found in any Steam library.")
        say("  Set UMA_GAME_DIR to the game folder (the one with the .exe) and re-run,")
        say("  or point at a master.mdb directly with --mdb.")
        if not os.environ.get("MASTER_MDB_PATH"):
            die("master.mdb is required -- the server reads all game data from it.")
        ensure_race_assets(region, None)
        return
    say(f"  found {game}")
    mdb = game / info["data"] / "Persistent" / "master" / "master.mdb"
    if not os.environ.get("MASTER_MDB_PATH"):
        if not mdb.exists():
            die(f"{mdb} is missing. Start the game once so it downloads its data, then re-run.")
        os.environ["MASTER_MDB_PATH"] = str(mdb)
    if region == "jp" and not os.environ.get("UMA_EN_TEXT_MDB"):
        gl = find_game(REGIONS["global"]) if not os.environ.get("UMA_GAME_DIR") else None
        gl_mdb = gl and gl / REGIONS["global"]["data"] / "Persistent" / "master" / "master.mdb"
        if gl_mdb and gl_mdb.exists():
            os.environ["UMA_EN_TEXT_MDB"] = str(gl_mdb)
        else:
            say("  note: Global isn't installed, so JP career events match on Japanese text only.")
    ensure_race_assets(region, game / info["data"] / "Persistent")


# --- 5. start --------------------------------------------------------------------

def refresh_private_master(region: str) -> None:
    """Rebase the Hachimi-delivered private master on the synchronized MDB.

    This is local SQLite work only. It does not contact the official game API.
    The plugin downloads the resulting immutable pack from this private server
    when the client opens master.mdb and server event schedules are enabled.
    """
    if region != "global":
        return
    tool = ROOT / "tools" / "refresh_private_master.py"
    if not tool.is_file():
        say("  private master rebase tool missing; existing pack left untouched")
        return
    mdb = os.environ.get("MASTER_MDB_PATH")
    if not mdb:
        say("  MASTER_MDB_PATH is not set; private master rebase skipped")
        return
    step("Private master compatibility (events / daily Legend Races)")
    run([VENV_PY, tool, "--region", region, "--mdb", mdb])


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind((HOST, port))
            return True
        except OSError:
            return False


def warn_knobs() -> None:
    cfg_path = SERVER / "client_config.json"
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        for knob in ("force_failure_rate", "force_training_gain"):
            if cfg.get(knob) is not None:
                say(f"  TESTING KNOB LIVE: {knob} = {cfg[knob]} (set it to null in server/client_config.json)")


def open_panel_when_ready(port: int, server: subprocess.Popen) -> None:
    """The server hosts the admin panel itself (app/admin_lifecycle.py); open
    it in the browser once it answers."""
    import time
    import webbrowser
    url = f"http://localhost:{port}"
    for _ in range(240):
        if server.poll() is not None:
            return
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                say(f"  admin panel: {url} (opening in your browser)")
                webbrowser.open(url)
                return
        time.sleep(0.5)



def listener_leaf_der(cert: Path) -> bytes:
    """Read the first public certificate in a PEM chain, never a private key."""
    import ssl

    text = cert.read_text(encoding="ascii")
    begin = "-----BEGIN CERTIFICATE-----"
    end = "-----END CERTIFICATE-----"
    start = text.index(begin)
    stop = text.index(end, start) + len(end)
    return ssl.PEM_cert_to_DER_cert(text[start:stop])


def probe_local_tls(port: int, cert: Path, *, http_timeout: float = 10.0,
                    default_trust: bool = False, ca: Path | None = None) -> dict:
    """Verify direct loopback TLS and a harmless HTTP response in separate stages.

    TCP/TLS keep their short timeout; HTTP has its own bounded deadline.
    By default the configured PEM is an explicit trust input; default_trust
    instead checks the normal Python/platform trust context. Both verify
    hostname and exact listener leaf. No system trust changes or downgrade.
    A harmless GET / may produce 404/405; that still proves HTTPS works.
    """
    import ssl
    import time

    report = {"tcp": False, "trusted_local_certificate": False, "http_status": None,
              "stage": "tcp", "elapsed_ms": {}, "http_timeout_seconds": http_timeout,
              "trust_source": "python_default_context" if default_trust else ("configured_ca" if ca else "configured_pem")}
    started = time.monotonic()
    stage_started = started

    def next_stage(stage):
        nonlocal stage_started
        now = time.monotonic()
        report["elapsed_ms"][report["stage"]] = round((now - stage_started) * 1000)
        report["stage"] = stage
        stage_started = now

    try:
        with socket.create_connection((HOST, port), timeout=3) as raw:
            report["tcp"] = True
            next_stage("tls")
            context = ssl.create_default_context() if default_trust else ssl.create_default_context(cafile=str(ca or cert))
            with context.wrap_socket(raw, server_hostname=HOST) as tls:
                expected = listener_leaf_der(cert)
                if tls.getpeercert(binary_form=True) != expected:
                    report["error"] = "listener certificate differs from configured certificate"
                    return report
                report["trusted_local_certificate"] = True
                next_stage("http")
                deadline = time.monotonic() + http_timeout
                tls.settimeout(http_timeout)
                tls.sendall(f"GET / HTTP/1.1\r\nHost: {HOST}:{port}\r\nConnection: close\r\n\r\n".encode("ascii"))
                line = b""
                while b"\n" not in line and len(line) < 1024:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("HTTP response deadline exceeded")
                    tls.settimeout(remaining)
                    part = tls.recv(256)
                    if not part:
                        break
                    line += part
                status = line.split(b"\n", 1)[0].split(b" ", 2)
                if (b"\n" in line and len(status) > 1 and status[0] in (b"HTTP/1.0", b"HTTP/1.1")
                        and len(status[1]) == 3 and status[1].isdigit()):
                    report["http_status"] = int(status[1])
                    next_stage("complete")
                else:
                    report["error"] = "no complete HTTP status line"
    except ssl.SSLCertVerificationError as exc:
        report["error"] = type(exc).__name__
        report["verify_code"] = exc.verify_code
        report["verify_message"] = exc.verify_message
    except (OSError, ValueError) as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)
    finally:
        now = time.monotonic()
        if report["stage"] != "complete":
            report["elapsed_ms"][report["stage"]] = round((now - stage_started) * 1000)
        report["total_ms"] = round((now - started) * 1000)
    return report


def probe_windows_tls(port: int, cert: Path) -> dict:
    """Attempt a normal Windows/.NET TLS handshake to the loopback listener.

    No custom validation callback or CA file is supplied to SslStream. Compare
    the authenticated leaf to our public PEM after normal system verification.
    Never change trust, proxy, client settings or send HTTP/game requests.
    """
    if not WINDOWS:
        return {"available": False, "reason": "not_windows"}
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not powershell.is_file():
        return {"available": False, "reason": "windows_powershell_not_found"}
    report = {"available": True, "backend": "Windows/.NET SslStream",
              "trusted_local_certificate": False}
    try:
        expected = hashlib.sha256(listener_leaf_der(cert)).hexdigest().upper()
    except (OSError, ValueError) as exc:
        return {**report, "stage": "certificate_file", "error": type(exc).__name__}
    # Fixed local endpoint and integer port only; no user-supplied shell text.
    script = r"""
$ErrorActionPreference = 'Stop'
$tcp = $null
$tls = $null
$sha = $null
$stage = 'tcp'
try {
    $tcp = [Net.Sockets.TcpClient]::new()
    $tcp.Connect('127.0.0.1', PORT_NUMBER)
    $stage = 'tls'
    $tls = [Net.Security.SslStream]::new($tcp.GetStream(), $false)
    $tls.AuthenticateAsClient('127.0.0.1')
    if (-not ($tls.IsAuthenticated -and $tls.IsEncrypted -and $tls.IsSigned)) {
        throw 'TLS authentication is incomplete'
    }
    $stage = 'identity'
    $sha = [Security.Cryptography.SHA256]::Create()
    $hash = [BitConverter]::ToString($sha.ComputeHash($tls.RemoteCertificate.GetRawCertData())).Replace('-', '')
    Write-Output ('OK|' + $hash)
} catch {
    $err = $_.Exception
    while ($null -ne $err.InnerException) { $err = $err.InnerException }
    Write-Output ('ERROR|' + $stage + '|' + $err.GetType().Name + '|' + $err.HResult)
} finally {
    if ($null -ne $sha) { $sha.Dispose() }
    if ($null -ne $tls) { $tls.Dispose() }
    if ($null -ne $tcp) { $tcp.Dispose() }
}
""".replace("PORT_NUMBER", str(int(port)))
    try:
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {**report, "stage": "probe", "error": type(exc).__name__}
    output = result.stdout.strip().split("|")
    if result.returncode == 0 and len(output) == 2 and output[0] == "OK":
        matches = output[1] == expected
        return {**report, "stage": "complete" if matches else "identity",
                "trusted_local_certificate": matches}
    if (len(output) == 4 and output[0] == "ERROR" and output[1] in {"tcp", "tls", "identity"}
            and output[2].isascii() and output[2].isalnum()
            and output[3].lstrip("-").isdigit()):
        return {**report, "stage": output[1], "error": output[2], "hresult": int(output[3])}
    return {**report, "stage": "probe", "error": "unexpected_native_probe_result"}


def probe_local_http(port: int) -> dict:
    """Probe the arming HTTP listener at / (not /arm); no session or credentials."""
    import http.client
    import time

    started = time.monotonic()
    conn = http.client.HTTPConnection(HOST, port, timeout=3)
    report = {"http_status": None}
    try:
        conn.request("GET", "/", headers={"Connection": "close"})
        report["http_status"] = conn.getresponse().status
    except (OSError, http.client.HTTPException) as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)
    finally:
        conn.close()
        report["total_ms"] = round((time.monotonic() - started) * 1000)
    return report


def local_tcp_open(port: int) -> bool:
    """Read-only loopback connectivity check, without issuing an API request."""
    try:
        with socket.create_connection((HOST, port), timeout=2):
            return True
    except OSError:
        return False


def inspect_redirect_config(path: Path | None, expected: str) -> dict:
    """Report only whether the existing redirect configuration matches.

    Never write the plugin configuration or expose unrelated values.
    """
    if path is None or not path.is_file():
        return {"found": False}
    try:
        # Rust read_to_string preserves a BOM; its line parser ignores a
        # BOM-prefixed key and empty server assignments. Reflect that behavior
        # rather than silently reporting a configuration the plugin did not load.
        text = path.read_text(encoding="utf-8")
        values = {}
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if sep and (key == "enabled" or (key == "server" and value)):
                values[key] = value
        server = values.get("server", "https://127.0.0.2").rstrip("/")
        if server.lower().startswith("https://"):
            server = "https://" + server[8:]
        elif "://" not in server:
            server = "https://" + server
        return {"found": True, "enabled": values.get("enabled", "") in ("1", "true", "yes", "on"),
                "matches_listener": server == expected, "explicit_server": "server" in values,
                "utf8_bom": text.startswith("\ufeff")}
    except (OSError, UnicodeError) as exc:
        return {"found": True, "error": type(exc).__name__}


def inspect_redirect_log(path: Path | None) -> dict:
    """Summarize known plugin status markers from a bounded log tail only.

    Never return log lines, paths, URLs, credentials or other game data.
    Historical markers are not evidence of the current process or connection.
    """
    if path is None or not path.is_file():
        return {"found": False}
    markers = {
        "jp_plugin_loaded": "loaded (Jp client); redirect",
        "global_plugin_loaded": "loaded (Global client); redirect",
        "post_hook_installed": "hooked Cute.Http.WWWRequest.Post",
        "post_hook_failed": "traffic will NOT be redirected",
        "first_redirect": "first request redirected:",
        "armed": "ARMED: sealing to the custom server",
        "not_armed": "not armed:",
        "certificate_hook_failed": "server's certificate must be trusted by the system",
        "certificate_export_missing": "crypt32!CertVerifyCertificateChainPolicy not found",
        "certificate_hook_install_failed": "failed to hook CertVerifyCertificateChainPolicy",
        "certificate_hook_installed": "hooked crypt32!CertVerifyCertificateChainPolicy",
    }
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 256 * 1024))
            tail = stream.read(256 * 1024).decode("utf-8", errors="replace")
        counts = {name: tail.count(marker) for name, marker in markers.items()}
        events = ("certificate_export_missing", "certificate_hook_install_failed", "certificate_hook_installed")
        latest = max(events, key=lambda event: tail.rfind(markers[event]))
        return {"found": True, "tail_truncated": size > 256 * 1024,
                "marker_counts": counts, "last_certificate_hook_event": latest if counts[latest] else None,
                "scope": "Historical log tail; not proof of current state."}
    except OSError as exc:
        return {"found": True, "error": type(exc).__name__}


def windows_proxy_indicators() -> dict:
    """Read WinINET flags without exposing proxy URLs or changing the registry."""
    if not WINDOWS:
        return {"available": False}
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            def value(name, default=None):
                try:
                    return winreg.QueryValueEx(key, name)[0]
                except OSError:
                    return default
            return {"available": True, "manual_enabled": bool(value("ProxyEnable", 0)),
                    "pac_configured": bool(value("AutoConfigURL")),
                    "override_configured": bool(value("ProxyOverride"))}
    except OSError:
        return {"available": False}


def diagnose_jp_connection(redirect_config: Path | None = None, redirect_log: Path | None = None) -> dict:
    """Read-only comparison data for Fiddler closed and open.

    Python proxy settings are indicators, not proof of Unity's proxy choice.
    The probe itself uses a direct verified socket and never contacts an
    official service or modifies the Windows registry.
    """
    info = REGIONS["jp"]
    expected = f"https://{HOST}:{info['port']}"
    game = find_game(info) if redirect_config is None or redirect_log is None else None
    if redirect_config is None:
        candidate = game / "hachimi" / "redirect.cfg" if game else None
        if candidate and candidate.is_file():
            redirect_config = candidate
    if redirect_log is None and game:
        redirect_log = next((p for p in (game / "hachimi" / "hachimi.log", game / "hachimi.log")
                             if p.is_file()), None)
    proxies = urllib.request.getproxies()
    arm_port = int(os.environ.get("UMA_JP_ARM_PORT", "8090"))
    # Independent connections: one success or timeout is not evidence of a
    # stable association with the state of a system proxy.
    import jp_local_tls
    try:
        _, cert, ca = jp_local_tls.configured_paths(SERVER / "certs")
    except (OSError, ValueError) as exc:
        return {"expected_listener": expected, "tls_configuration_error": type(exc).__name__ + ": " + str(exc)}
    samples = [probe_local_tls(info["port"], cert, ca=ca) for _ in range(3)]
    report = {
        "expected_listener": expected,
        "jp_local_tls_enabled": ca is not None,
        "diagnostic_runtime": {"python": platform.python_version(), "pid": os.getpid()},
        "direct_https": samples[0],
        "direct_https_samples": samples,
        "direct_https_successes": sum(s["http_status"] is not None for s in samples),
        "default_trust_https": probe_local_tls(info["port"], cert, default_trust=True),
        "windows_native_tls": probe_windows_tls(info["port"], cert),
        "arming_tcp": {"port": arm_port, "open": local_tcp_open(arm_port),
                       "matches_plugin_default": arm_port == 8090},
        "arming_http": probe_local_http(arm_port),
        "proxy_indicators": {
            "http_or_https_configured": bool(proxies.get("http") or proxies.get("https") or proxies.get("all")),
            "loopback_bypass": urllib.request.proxy_bypass(HOST),
            "localhost_bypass": urllib.request.proxy_bypass("localhost"),
            "typical_fiddler_port_8888_open": local_tcp_open(8888),
        },
        "wininet_proxy_indicators": windows_proxy_indicators(),
        "redirect_config": inspect_redirect_config(redirect_config, expected),
        "redirect_log": inspect_redirect_log(redirect_log),
        "scope": "Direct local network and saved configuration/log indicators only; no client or system settings changed.",
    }
    return report


def start(region: str, info: dict, key: Path, cert: Path, reload: bool, admin: bool) -> None:
    import threading
    os.environ["UMA_REGION"] = region
    if not admin:
        os.environ["UMA_ADMIN_ENABLED"] = "0"
    if not port_free(info["port"]):
        die(f"port {info['port']} is in use -- is the {region} server already running?")
    arm_port = int(os.environ.get("UMA_JP_ARM_PORT", "8090"))
    if region == "jp" and not port_free(arm_port):
        die(f"port {arm_port} (JP arming channel) is in use -- is another JP server running?")
    warn_knobs()
    args = [str(VENV_PY), "-m", "uvicorn", info["app"], "--host", HOST, "--port", str(info["port"]),
            "--ssl-keyfile", str(key), "--ssl-certfile", str(cert)]
    if reload:
        args += ["--reload", "--reload-dir", "app"]
    step(f"Starting the {region} server on https://{HOST}:{info['port']}  (Ctrl-C to stop)")
    say(f"  In the game's Hachimi menu, set the redirect server to https://{HOST}:{info['port']}")
    server = subprocess.Popen(args, cwd=SERVER)
    if region == "jp":
        say(f"  JP launch: launcher PID {os.getpid()}; Uvicorn child PID {server.pid}; Python {platform.python_version()}")
    if admin:
        panel_port = int(os.environ.get("UMA_ADMIN_PORT", info["admin_port"]))
        threading.Thread(target=open_panel_when_ready, args=(panel_port, server), daemon=True).start()
    try:
        code = server.wait()
    except KeyboardInterrupt:
        code = server.wait()  # Ctrl-C reached uvicorn too; let it save and exit
    sys.exit(code)


def configure_jp_local_tls(*, remove: bool) -> None:
    """Explicit, one-time local development trust setup or rollback, without starting JP."""
    import jp_local_tls

    if not WINDOWS:
        die("JP local certificate trust setup is for Windows only.")
    if not port_free(REGIONS["jp"]["port"]):
        die("Stop the JP server before changing its TLS configuration.")
    try:
        certs = SERVER / "certs"
        folder = certs / jp_local_tls.FOLDER if remove else jp_local_tls.prepare(certs)
        jp_local_tls.validate(folder, check_validity=not remove)
        root = jp_local_tls.fingerprint(folder / "ca.cert.pem")
        say(f"  Local JP CA SHA-256: {root}")
        if remove:
            question = "Remove ONLY this CA from your CurrentUser Root store and restore the old JP certificate?"
        else:
            say("  This adds a dedicated local development CA to your Windows CurrentUser Root store.")
            say("  Its one-time signing key was not saved; the only issued server certificate is for loopback.")
            question = "Approve this exact local CA and activate its JP certificate?"
        if not ask(question):
            say("  No trust or activation changes made.")
            return
        jp_local_tls.change_current_user_trust(folder, install=not remove, approved_fingerprint=root)
        if not remove:
            jp_local_tls.validate(folder)
        jp_local_tls.set_active(folder, active=not remove, approved_fingerprint=root)
        say("  JP local TLS removed; existing certificates retained." if remove else
            "  JP local TLS enabled. Start JP normally, then test direct HTTPS with Fiddler closed.")
    except Exception as exc:
        # Never continue normal startup after an incomplete trust operation.
        die(f"JP local TLS setup could not finish ({type(exc).__name__}: {exc}). "
            "No automatic trust retry or fallback; verify the exact CA before retrying.")


def main() -> None:
    global ASSUME_YES
    ap = argparse.ArgumentParser(description="Set up and start the UmaPS server.")
    ap.add_argument("--region", choices=REGIONS, required=True)
    tls_group = ap.add_mutually_exclusive_group()
    tls_group.add_argument("--setup-jp-local-tls", action="store_true",
                           help="explicit Windows CurrentUser trust setup for JP only; exits without starting")
    tls_group.add_argument("--remove-jp-local-tls", action="store_true",
                           help="remove the exact JP development CA and restore legacy JP certificate")
    ap.add_argument("--sync-jp-banner-art", action="store_true", help="opt-in JP panel artwork refresh (community source)")
    ap.add_argument("--diagnose-jp-connection", action="store_true",
                    help="read-only JP connection report while the server is running; does not launch")
    ap.add_argument("--redirect-config", type=Path, help="optional Hachimi redirect.cfg for the connection report")
    ap.add_argument("--redirect-log", type=Path, help="optional existing Hachimi log for safe status counts")
    ap.add_argument("--trace-jp-connection", action="store_true", help="opt-in redacted JP request arrival logging")
    ap.add_argument("--no-admin", action="store_true", help="don't start the admin panel")
    ap.add_argument("--reset-venv", action="store_true", help="recreate server/.venv from scratch")
    ap.add_argument("--reload", action="store_true", help="dev only: restart on code edits")
    ap.add_argument("--mdb", metavar="FILE", help="use this master.mdb instead of the game install's")
    ap.add_argument("--game-dir", metavar="DIR", help="game folder (the one with the .exe), if not auto-detected")
    ap.add_argument("--yes", "-y", action="store_true", help="answer yes to every prompt")
    args = ap.parse_args()
    ASSUME_YES = args.yes
    tls_setup = args.setup_jp_local_tls or args.remove_jp_local_tls
    if tls_setup and (args.region != "jp" or args.diagnose_jp_connection or args.trace_jp_connection
                      or args.sync_jp_banner_art or args.reload):
        ap.error("JP local TLS setup/removal must be run separately for region jp")
    if tls_setup and not WINDOWS:
        ap.error("JP local TLS trust setup/removal is Windows-only")
    if args.mdb:
        mdb = Path(args.mdb).expanduser().resolve()
        if not mdb.is_file():
            die(f"--mdb: {mdb} not found")
        os.environ["MASTER_MDB_PATH"] = str(mdb)
    if args.game_dir:
        os.environ["UMA_GAME_DIR"] = str(Path(args.game_dir).expanduser().resolve())
    info = REGIONS[args.region]
    if args.trace_jp_connection:
        if args.region != "jp" or args.diagnose_jp_connection:
            ap.error("--trace-jp-connection requires a JP server start")
        os.environ["UMA_JP_CONNECTION_TRACE"] = "1"
    if args.diagnose_jp_connection:
        if args.region != "jp":
            ap.error("--diagnose-jp-connection requires --region jp")
        print(json.dumps(diagnose_jp_connection(args.redirect_config, args.redirect_log), indent=2))
        return

    if not in_venv():
        ensure_venv(args.reset_venv)
        env = dict(os.environ, UMAPS_LAUNCHER_STAGE2="1")
        rest = [a for a in sys.argv[1:] if a != "--reset-venv"]
        sys.exit(subprocess.call([str(VENV_PY), __file__, *rest], env=env))

    if tls_setup:
        configure_jp_local_tls(remove=args.remove_jp_local_tls)
        return

    key, cert = ensure_cert(info["cert"])
    ensure_engines()
    setup_game(args.region, info)
    os.environ["UMA_REGION"] = args.region
    step("Local database and configuration preflight")
    from local_preflight import check
    import sqlite3
    try:
        report = check(args.region, Path(os.environ["MASTER_MDB_PATH"]))
    except (OSError, ValueError, sqlite3.Error) as exc:
        die(f"Local preflight failed: {exc}")
    say(f"  SQLite OK; {report['database']['tables']} tables; configured resource version: "
        f"{report['config']['resource_version']}")
    say("  Local integrity only: confirm the selected region and client version independently.")
    refresh_private_master(args.region)
    if args.region == "jp" and args.sync_jp_banner_art:
        tool = ROOT / "tools" / "import_gacha_banner_art.py"
        try:
            result = subprocess.run([str(VENV_PY), str(tool), "--region", "jp", "--master",
                            os.environ["MASTER_MDB_PATH"], "--auto", "--limit", "10",
                            "--delay", "3"], cwd=ROOT, timeout=240, check=False)
            if result.returncode:
                say("  JP banner artwork refresh incomplete; cached images retained.")
        except (OSError, subprocess.TimeoutExpired) as exc:
            say(f"  JP banner artwork refresh skipped: {exc}")
    start(args.region, info, key, cert, args.reload, not (args.no_admin or args.reload))


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        die(f"command failed with exit code {e.returncode}")
    except KeyboardInterrupt:
        pass
