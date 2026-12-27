"""JP banner import and local connection regressions; no external requests."""
from __future__ import annotations

import contextlib
import importlib.util
import os
from pathlib import Path
import sqlite3
import ssl
import struct
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.robotparser import RobotFileParser
import zlib

ROOT = Path(__file__).resolve().parents[2]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def synthetic_png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 512, 188, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0" * ((512 * 3 + 1) * 188)))
            + chunk(b"IEND", b""))


def robots(allow=True):
    policy = RobotFileParser()
    policy.parse(["User-agent: *", "Disallow: " + ("" if allow else "/images/")])
    return policy


class JPRemoteBannerTests(unittest.TestCase):
    def setUp(self):
        self.tool = load_module("banner_importer", ROOT / "tools/import_gacha_banner_art.py")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "master.mdb"
        with sqlite3.connect(self.db) as db:
            db.executescript("""
                CREATE TABLE gacha_data(id INTEGER, start_date INTEGER, end_date INTEGER);
                INSERT INTO gacha_data VALUES (30487, 30, 40), (30486, 20, 40),
                    (30485, 10, 40), (30484, 5, 40);
                CREATE TABLE banner_data(transition INTEGER, type INTEGER,
                    banner_image_id INTEGER, banner_id INTEGER, priority INTEGER);
                INSERT INTO banner_data VALUES (30487, 1, 130487, 130487, 10),
                    (30486, 1, 130486, 130486, 10), (30485, 1, 12345, 12345, 10);
            """)
        self.art = self.root / "art"
        self.art.mkdir()
        (self.art / "jp").mkdir()
        for name, value in (("ART_ROOT", self.art), ("CACHE_ROOT", self.root / "meta")):
            p = patch.object(self.tool, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_candidate_mapping_and_dry_run(self):
        rows = self.tool.jp_remote_candidates(self.db)
        self.assertEqual([row["id"] for row in rows], [30486, 30487])
        self.assertTrue(rows[-1]["source_url"].endswith("/gacha/img_bnr_gacha_30487.png"))
        with patch.object(self.tool, "request_bytes") as request:
            self.assertEqual(self.tool.import_jp_remote(self.db, 1, 3, True), 0)
            request.assert_not_called()
        self.assertFalse((self.root / "meta").exists())

    def test_incremental_download_keeps_global_and_local_cache(self):
        legacy = self.art / "30487.png"
        legacy.write_bytes(b"global")
        image = synthetic_png()
        with patch.object(self.tool, "jp_robots_policy", return_value=robots()), \
                patch.object(self.tool.time, "sleep"), \
                patch.object(self.tool, "request_bytes", return_value=(image, "image/png")) as request:
            self.assertEqual(self.tool.import_jp_remote(self.db, 1, 3), 0)
            request.assert_called_once_with(self.tool.JP_IMAGE_BASE + "30487.png", "image/png", self.tool.MAX_IMAGE)
            self.assertEqual((self.art / "jp/30487.png").read_bytes(), image)
            manifest = self.tool.read_json(self.root / "meta/jp/banner_art_manifest.json")
            self.assertEqual(manifest["banners"]["30487"]["source_image_id"], 130487)
            request.reset_mock()
            self.assertEqual(self.tool.import_jp_remote(self.db, 1, 3), 0)
            request.assert_called_once_with(self.tool.JP_IMAGE_BASE + "30486.png", "image/png", self.tool.MAX_IMAGE)
            request.reset_mock()
            self.assertEqual(self.tool.import_jp_remote(self.db, 1, 3), 0)
            request.assert_not_called()
        self.assertEqual(legacy.read_bytes(), b"global")

    def test_404_is_cached_and_invalid_response_preserves_previous(self):
        target = self.art / "jp/30487.png"
        target.write_bytes(b"previous")
        with patch.object(self.tool, "jp_robots_policy", return_value=robots()), \
                patch.object(self.tool.time, "sleep"), \
                patch.object(self.tool, "request_bytes", side_effect=FileNotFoundError) as request:
            self.assertEqual(self.tool.import_jp_remote(self.db, 1, 3), 0)
            request.assert_called_once()
            self.assertEqual(target.read_bytes(), b"previous")
        with patch.object(self.tool, "jp_robots_policy", return_value=robots()), \
                patch.object(self.tool.time, "sleep"), \
                patch.object(self.tool, "request_bytes", return_value=(b"html", "text/html")) as request:
            self.assertEqual(self.tool.import_jp_remote(self.db, 2, 3), 2)
            request.assert_called_once_with(self.tool.JP_IMAGE_BASE + "30486.png", "image/png", self.tool.MAX_IMAGE)
            self.assertEqual(target.read_bytes(), b"previous")

    def test_global_transport_unchanged(self):
        class Response:
            headers = {"Content-Type": "image/png"}
            def __enter__(self):
                return self
            def __exit__(self, *_):
                pass
            def read(self, _):
                return synthetic_png()
        with patch.object(self.tool, "urlopen", return_value=Response()) as original, \
                patch.object(self.tool, "build_opener") as jp:
            data = self.tool.fetch_banner_png(30487)
            self.assertEqual(self.tool.png_dimensions(data), (512, 188))
            self.assertEqual(original.call_args.args[0].full_url, self.tool.IMAGE_BASE + "30487.png")
            jp.assert_not_called()

    def test_untrusted_redirect_is_refused(self):
        handler = self.tool.JPRedirectPolicy()
        from urllib.request import Request
        req = Request(self.tool.JP_IMAGE_BASE + "30487.png")
        for url in ("http://gametora.com/image.png", "https://example.com/image.png"):
            with self.assertRaises(RuntimeError):
                handler.redirect_request(req, None, 302, "redirect", {}, url)

    def test_permission_and_rate_limit_stop(self):
        with patch.object(self.tool, "jp_robots_policy", return_value=robots(False)), \
                patch.object(self.tool, "request_bytes") as request:
            self.assertEqual(self.tool.import_jp_remote(self.db, 10, 3), 2)
            request.assert_not_called()
        with patch.object(self.tool, "jp_robots_policy", return_value=robots()), \
                patch.object(self.tool.time, "sleep"), \
                patch.object(self.tool, "request_bytes", side_effect=RuntimeError("HTTP 429")) as request:
            self.assertEqual(self.tool.import_jp_remote(self.db, 10, 3), 2)
            request.assert_called_once()
        self.assertEqual(list((self.art / "jp").iterdir()), [])


class JPRealMasterTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "masterJP.mdb").is_file(), "JP master not in checkout")
    def test_real_master_associations_and_potential(self):
        from app import card_potential, master_data, region
        tool = load_module("banner_importer", ROOT / "tools/import_gacha_banner_art.py")
        master = ROOT / "masterJP.mdb"
        rows = {r["id"]: r for r in tool.jp_remote_candidates(master)}
        self.assertIn(130487, rows[30487]["image_ids"])
        self.assertEqual(rows[30487]["source_url"], tool.JP_IMAGE_BASE + "30487.png")
        with contextlib.closing(sqlite3.connect(master.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            with region.use_region("jp"), \
                    patch.object(master_data, "query", side_effect=lambda q, p=(): db.execute(q, p).fetchall()), \
                    patch.object(master_data, "has_table", side_effect=lambda t: bool(db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())):
                caps = card_potential.limits(now=1798329600)
                for cid in (107501, 114901, 114401):
                    self.assertEqual(caps[cid], 5)
                self.assertEqual(caps[100101], 7)
                trainees = {r[0] for r in db.execute("SELECT id FROM card_data WHERE default_rarity>0")}
                self.assertTrue(trainees <= set(caps))
                self.assertGreater(db.execute("SELECT COUNT(*) FROM card_talent_level_upgrade_item WHERE start_date=''").fetchone()[0], 0)
                with region.use_region("global"):
                    self.assertIsNone(card_potential.limits())


class JPConnectionTests(unittest.TestCase):
    def test_redirect_read_only_and_direct_tls(self):
        launcher = load_module("jp_launcher", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "redirect.cfg"
            cfg.write_text("enabled=1\nserver=https://127.0.0.2\n", encoding="utf-8")
            original = cfg.read_bytes()
            self.assertFalse(launcher.inspect_redirect_config(cfg, "https://127.0.0.1:8444")["matches_listener"])
            self.assertEqual(cfg.read_bytes(), original)
            cfg.write_text("enabled=1\nserver=https://127.0.0.1:8444\n", encoding="utf-8")
            self.assertTrue(launcher.inspect_redirect_config(cfg, "https://127.0.0.1:8444")["matches_listener"])

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(405)
                    self.end_headers()

                def log_message(self, *_):
                    pass

            with patch.object(launcher, "SERVER", root), patch.object(launcher, "ROOT", root):
                key, cert = launcher.ensure_cert("jp")
                _, wrong_cert = launcher.ensure_cert("wrong")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.socket = context.wrap_socket(server.socket, server_side=True)
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    with patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:1"}):
                        result = launcher.probe_local_tls(server.server_port, cert)
                    self.assertTrue(result["trusted_local_certificate"], result)
                    self.assertEqual(result["http_status"], 405)
                    bad = launcher.probe_local_tls(server.server_port, wrong_cert)
                    self.assertFalse(bad["trusted_local_certificate"], bad)
                finally:
                    server.shutdown()
                    worker.join()


    def test_jp_local_pki_default_trust_and_legacy_isolation(self):
        import jp_local_tls as local
        launcher = load_module("jp_launcher_local_pki", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            certs = root / "certs"
            with patch.object(launcher, "SERVER", root), patch.object(launcher, "ROOT", root):
                global_key, global_cert = launcher.ensure_cert("server")
                old_key, old_cert = launcher.ensure_cert("jp")
                originals = {p: p.read_bytes() for p in (global_key, global_cert, old_key, old_cert)}
                folder = local.prepare(certs)
                self.assertEqual(set(p.name for p in folder.iterdir()),
                                 {"server.key.pem", "server.cert.pem", "ca.cert.pem"})
                existing = {p: p.read_bytes() for p in folder.iterdir()}
                self.assertEqual(local.prepare(certs), folder)
                self.assertEqual(existing, {p: p.read_bytes() for p in folder.iterdir()})
                self.assertEqual(launcher.ensure_cert("jp"), (old_key, old_cert))
                # Only a successful explicit setup in production publishes this marker.
                local.set_active(folder, True)
                key, cert, ca = local.configured_paths(certs)
                self.assertEqual(launcher.ensure_cert("jp"), (key, cert))
                self.assertEqual(launcher.ensure_cert("server"), (global_key, global_cert))
                self.assertEqual(originals, {p: p.read_bytes() for p in originals})
                class Handler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        self.send_response(405)
                        self.end_headers()

                    def log_message(self, *_):
                        pass

                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(cert, key)
                empty = root / "empty-trust-dir"
                empty.mkdir()
                with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                    server.socket = context.wrap_socket(server.socket, server_side=True)
                    worker = threading.Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    try:
                        with patch.dict(os.environ, {"SSL_CERT_FILE": str(old_cert), "SSL_CERT_DIR": str(empty)}):
                            self.assertEqual(launcher.probe_local_tls(server.server_port, cert, ca=ca)["http_status"], 405)
                            bad = launcher.probe_local_tls(server.server_port, cert, default_trust=True)
                            self.assertFalse(bad["trusted_local_certificate"], bad)
                        with patch.dict(os.environ, {"SSL_CERT_FILE": str(ca), "SSL_CERT_DIR": str(empty)}):
                            good = launcher.probe_local_tls(server.server_port, cert, default_trust=True)
                            self.assertEqual(good["http_status"], 405, good)
                    finally:
                        server.shutdown()
                        worker.join()
                local.set_active(folder, False)
                self.assertEqual(launcher.ensure_cert("jp"), (old_key, old_cert))
                self.assertEqual(originals, {p: p.read_bytes() for p in originals})

    def test_jp_local_pki_invalid_bundle_fails_closed(self):
        import jp_local_tls as local
        with tempfile.TemporaryDirectory() as tmp:
            certs = Path(tmp)
            folder = local.prepare(certs)
            local.set_active(folder, True)
            (folder / "active").write_text("different-fingerprint", encoding="ascii")
            with self.assertRaises(ValueError):
                local.configured_paths(certs)
            local.set_active(folder, False)
            (folder / "server.key.pem").write_bytes(b"invalid")
            with self.assertRaises(ValueError):
                local.prepare(certs)
            self.assertEqual((folder / "server.key.pem").read_bytes(), b"invalid")

    def test_jp_local_pki_activation_only_after_approved_trust(self):
        import jp_local_tls as local
        launcher = load_module("jp_launcher_trust_setup", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            certs = root / "certs"
            with patch.object(launcher, "SERVER", root), patch.object(launcher, "WINDOWS", True), \
                    patch.object(launcher, "port_free", return_value=True), \
                    patch.object(local, "change_current_user_trust") as trust:
                with patch.object(launcher, "ask", return_value=False):
                    launcher.configure_jp_local_tls(remove=False)
                trust.assert_not_called()
                self.assertFalse((certs / local.FOLDER / "active").exists())
                with patch.object(launcher, "ask", return_value=True):
                    trust.side_effect = RuntimeError("store refused")
                    with self.assertRaises(SystemExit):
                        launcher.configure_jp_local_tls(remove=False)
                    self.assertFalse((certs / local.FOLDER / "active").exists())
                    trust.side_effect = None
                    launcher.configure_jp_local_tls(remove=False)
                    self.assertTrue((certs / local.FOLDER / "active").exists())
                    launcher.configure_jp_local_tls(remove=True)
                    self.assertFalse((certs / local.FOLDER / "active").exists())
                    self.assertFalse(trust.call_args.kwargs["install"])
                    self.assertEqual(trust.call_args.kwargs["approved_fingerprint"],
                                     local.fingerprint(certs / local.FOLDER / "ca.cert.pem"))

    def test_jp_local_pki_store_operation_exact_current_user_ca(self):
        import base64
        import hashlib
        from types import SimpleNamespace
        import jp_local_tls as local
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = local.prepare(root / "certs")
            expected = local.fingerprint(folder / "ca.cert.pem")
            exe = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            with patch.object(local, "WINDOWS", True), patch.dict(os.environ, {"SystemRoot": str(root)}), \
                    patch.object(local.subprocess, "run", return_value=SimpleNamespace(
                        returncode=0, stdout="OK")) as run:
                with self.assertRaises(ValueError):
                    local.change_current_user_trust(folder, True, approved_fingerprint="0" * 64)
                run.assert_not_called()
                for install in (True, False):
                    local.change_current_user_trust(folder, install, approved_fingerprint=expected)
                    args, kwargs = run.call_args
                    script = args[0][-1]
                    self.assertIn("X509Store]::new('Root', 'CurrentUser')", script)
                    self.assertNotIn("LocalMachine", script)
                    self.assertEqual(kwargs["env"]["UMA_JP_CA_ACTION"], "add" if install else "remove")
                    der = base64.b64decode(kwargs["env"]["UMA_JP_CA_DER"])
                    self.assertEqual(hashlib.sha256(der).hexdigest(), expected)
                    self.assertEqual(kwargs["env"]["UMA_JP_CA_HASH"], expected.upper())

    def test_explicit_and_default_tls_trust_are_distinct(self):
        launcher = load_module("jp_launcher_trust", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(launcher, "SERVER", root), patch.object(launcher, "ROOT", root):
                key, cert = launcher.ensure_cert("jp")
                _, unrelated = launcher.ensure_cert("unrelated")
            # PEM chain parsing checks only the leaf, not concatenated DER.
            bundle = root / "bundle.pem"
            bundle.write_bytes(cert.read_bytes() + unrelated.read_bytes())
            self.assertEqual(launcher.listener_leaf_der(bundle), launcher.listener_leaf_der(cert))

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(405)
                    self.end_headers()

                def log_message(self, *_):
                    pass

            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            empty = root / "empty-trust-dir"
            empty.mkdir()
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.socket = context.wrap_socket(server.socket, server_side=True)
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    with patch.dict(os.environ, {"SSL_CERT_FILE": str(unrelated), "SSL_CERT_DIR": str(empty)}):
                        explicit = launcher.probe_local_tls(server.server_port, cert)
                        default = launcher.probe_local_tls(server.server_port, cert, default_trust=True)
                    self.assertEqual(explicit["http_status"], 405, explicit)
                    self.assertEqual(explicit["trust_source"], "configured_pem")
                    self.assertTrue(default["tcp"], default)
                    self.assertFalse(default["trusted_local_certificate"], default)
                    self.assertEqual(default["stage"], "tls")
                    self.assertEqual(default["error"], "SSLCertVerificationError")
                    self.assertIn("verify_code", default)
                    with patch.dict(os.environ, {"SSL_CERT_FILE": str(cert), "SSL_CERT_DIR": str(empty)}):
                        default = launcher.probe_local_tls(server.server_port, bundle, default_trust=True)
                    self.assertEqual(default["http_status"], 405, default)
                    self.assertEqual(default["trust_source"], "python_default_context")
                finally:
                    server.shutdown()
                    worker.join()

    def test_windows_native_tls_result_is_strict_and_bounded(self):
        import hashlib
        import subprocess
        from types import SimpleNamespace
        launcher = load_module("jp_launcher_native", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(launcher, "SERVER", root), patch.object(launcher, "ROOT", root):
                _, cert = launcher.ensure_cert("jp")
            expected = hashlib.sha256(launcher.listener_leaf_der(cert)).hexdigest().upper()
            exe = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            with patch.object(launcher, "WINDOWS", False):
                self.assertFalse(launcher.probe_windows_tls(8444, cert)["available"])
            with patch.object(launcher, "WINDOWS", True), patch.dict(os.environ, {"SystemRoot": str(root)}):
                with patch.object(launcher.subprocess, "run", return_value=SimpleNamespace(
                        returncode=0, stdout="OK|" + expected)) as run:
                    report = launcher.probe_windows_tls(8444, cert)
                    self.assertTrue(report["trusted_local_certificate"], report)
                    self.assertEqual(report["stage"], "complete")
                    args, kwargs = run.call_args
                    self.assertIn("-NoProfile", args[0])
                    self.assertIn("AuthenticateAsClient('127.0.0.1')", args[0][-1])
                    self.assertNotIn("RemoteCertificateValidationCallback", args[0][-1])
                    self.assertEqual(kwargs["timeout"], 10)
                with patch.object(launcher.subprocess, "run", return_value=SimpleNamespace(
                        returncode=0, stdout="OK|" + "0" * 64)):
                    report = launcher.probe_windows_tls(8444, cert)
                    self.assertFalse(report["trusted_local_certificate"])
                    self.assertEqual(report["stage"], "identity")
                with patch.object(launcher.subprocess, "run", return_value=SimpleNamespace(
                        returncode=0, stdout="ERROR|tls|AuthenticationException|-2146233087")):
                    report = launcher.probe_windows_tls(8444, cert)
                    self.assertFalse(report["trusted_local_certificate"])
                    self.assertEqual(report["stage"], "tls")
                    self.assertEqual(report["error"], "AuthenticationException")
                with patch.object(launcher.subprocess, "run", side_effect=subprocess.TimeoutExpired("probe", 10)):
                    self.assertEqual(launcher.probe_windows_tls(8444, cert)["error"], "TimeoutExpired")

    def test_redirect_log_distinguishes_certificate_hook_failures(self):
        launcher = load_module("jp_launcher_cert_log", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hachimi.log"
            path.write_text(
                "crypt32!CertVerifyCertificateChainPolicy not found; the server's certificate must be trusted by the system\n"
                "hooked crypt32!CertVerifyCertificateChainPolicy (only the configured server's name is affected)\n"
                "failed to hook CertVerifyCertificateChainPolicy; the server's certificate must be trusted by the system\n",
                encoding="utf-8")
            report = launcher.inspect_redirect_log(path)
            counts = report["marker_counts"]
            self.assertEqual(counts["certificate_hook_failed"], 2)
            self.assertEqual(counts["certificate_export_missing"], 1)
            self.assertEqual(counts["certificate_hook_installed"], 1)
            self.assertEqual(counts["certificate_hook_install_failed"], 1)
            self.assertEqual(report["last_certificate_hook_event"], "certificate_hook_install_failed")
            self.assertNotIn("crypt32!", str(report))

    def test_redirect_config_matches_plugin_utf8_and_empty_assignment(self):
        launcher = load_module("jp_launcher_cfg", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "redirect.cfg"
            expected = "https://127.0.0.1:8444"
            cfg.write_text("enabled=1\nserver=" + expected + "\n", encoding="utf-8-sig")
            before = cfg.read_bytes()
            report = launcher.inspect_redirect_config(cfg, expected)
            self.assertTrue(report["utf8_bom"])
            self.assertFalse(report["enabled"])  # Rust does not strip the BOM
            self.assertTrue(report["matches_listener"])
            self.assertEqual(cfg.read_bytes(), before)
            cfg.write_text("enabled=1\nserver=HTTPS://127.0.0.1:8444/\nserver=\n", encoding="utf-8")
            report = launcher.inspect_redirect_config(cfg, expected)
            self.assertTrue(report["enabled"])
            self.assertTrue(report["matches_listener"])
            self.assertFalse(report["utf8_bom"])

    def test_redirect_log_returns_only_bounded_marker_counts(self):
        launcher = load_module("jp_launcher_log", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hachimi.log"
            path.write_text("hooked Cute.Http.WWWRequest.Post\n" + "x" * (256 * 1024)
                            + "\nloaded (Jp client); redirect ON -> private-url\n"
                            + "first request redirected: secret-query-value\n"
                            + "not armed: private session\n", encoding="utf-8")
            before = path.read_bytes()
            report = launcher.inspect_redirect_log(path)
            self.assertTrue(report["tail_truncated"])
            self.assertEqual(report["marker_counts"]["post_hook_installed"], 0)
            self.assertEqual(report["marker_counts"]["jp_plugin_loaded"], 1)
            self.assertEqual(report["marker_counts"]["first_redirect"], 1)
            self.assertEqual(report["marker_counts"]["not_armed"], 1)
            self.assertNotIn("private-url", str(report))
            self.assertNotIn("secret-query-value", str(report))
            self.assertNotIn("private session", str(report))
            self.assertEqual(path.read_bytes(), before)

    def test_redacted_arrival_observer_preserves_asgi_response(self):
        import asyncio
        from app.jp import connection_trace
        import httpx

        async def asgi(scope, receive, send):
            event = await receive()
            await send({"type": "http.response.start", "status": 201, "headers": []})
            await send({"type": "http.response.body", "body": event["body"]})

        async def check():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(
                    app=connection_trace.ArrivalMiddleware(asgi)), base_url="http://127.0.0.1") as client:
                response = await client.post("/private-path?secret-query", content=b"secret-body",
                                             headers={"Authorization": "secret-header"})
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.content, b"secret-body")

        with self.assertLogs("uma-server", "INFO") as logs:
            asyncio.run(check())
        output = " ".join(logs.output)
        self.assertIn("https arrival", output)
        self.assertIn("status=201", output)
        for secret in ("private-path", "secret-query", "secret-body", "secret-header"):
            self.assertNotIn(secret, output)

    def test_arming_observation_opt_in_and_regional(self):
        from app.jp import connection_trace
        with patch.dict(os.environ, {"UMA_REGION": "global", "UMA_JP_CONNECTION_TRACE": "1"}):
            self.assertFalse(connection_trace.enabled())
        with patch.dict(os.environ, {"UMA_REGION": "jp", "UMA_JP_CONNECTION_TRACE": "0"}):
            self.assertFalse(connection_trace.enabled())
        with patch.dict(os.environ, {"UMA_REGION": "jp", "UMA_JP_CONNECTION_TRACE": "1"}):
            self.assertTrue(connection_trace.enabled())
            with self.assertLogs("uma-server", "INFO") as logs:
                connection_trace.arming_event("arrival", connection_trace.arming_kind("/arm?secret-query"))
                connection_trace.arming_event("response", "arm", 200)
                connection_trace.arming_event("response", connection_trace.arming_kind("/unknown?secret-query"), 404)
            output = " ".join(logs.output)
            self.assertIn("kind=arm status=200", output)
            self.assertIn("kind=other status=404", output)
            self.assertNotIn("secret-query", output)
            self.assertNotIn("/unknown", output)

    def test_http_timeout_is_distinct_from_tls_and_proxy(self):
        import time
        launcher = load_module("jp_launcher_delay", ROOT / "server/launcher.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(launcher, "SERVER", root), patch.object(launcher, "ROOT", root):
                key, cert = launcher.ensure_cert("jp")
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    time.sleep(.25)
                    try:
                        self.send_response(405)
                        self.end_headers()
                    except OSError:
                        pass  # the intentionally short probe has already closed

                def log_message(self, *_):
                    pass

            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.socket = context.wrap_socket(server.socket, server_side=True)
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    short = launcher.probe_local_tls(server.server_port, cert, http_timeout=.08)
                    self.assertTrue(short["trusted_local_certificate"], short)
                    self.assertEqual(short["stage"], "http")
                    self.assertIsNone(short["http_status"])
                    self.assertIn("TimeoutError", short["error"])
                    for proxy in ("", "http://127.0.0.1:1"):
                        with patch.dict(os.environ, {"HTTPS_PROXY": proxy}):
                            result = launcher.probe_local_tls(server.server_port, cert)
                        self.assertEqual(result["http_status"], 405, result)
                        self.assertEqual(result["stage"], "complete")
                        self.assertGreaterEqual(result["elapsed_ms"]["http"], 200)
                finally:
                    server.shutdown()
                    worker.join()

    def test_uvicorn_https_without_system_proxy(self):
        import socket
        import time
        import uvicorn
        from fastapi import FastAPI

        launcher = load_module("jp_launcher_uvicorn", ROOT / "server/launcher.py")
        app = FastAPI()

        @app.post("/{path:path}")
        async def post(path: str):
            return {"ok": True}

        with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
            root = Path(tmp)
            with patch.object(launcher, "SERVER", root), patch.object(launcher, "ROOT", root):
                key, cert = launcher.ensure_cert("jp")
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, ssl_keyfile=str(key), ssl_certfile=str(cert),
                                                  lifespan="off", log_level="warning"))
            worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            worker.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(.025)
                self.assertTrue(server.started)
                for proxy in ("", "http://127.0.0.1:1", ""):
                    with patch.dict(os.environ, {"HTTP_PROXY": proxy, "HTTPS_PROXY": proxy}):
                        result = launcher.probe_local_tls(port, cert)
                    self.assertEqual(result["http_status"], 405, result)
                    self.assertEqual(result["stage"], "complete")
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())

    def test_arming_http_is_read_only(self):
        launcher = load_module("jp_launcher_arm_probe", ROOT / "server/launcher.py")
        paths = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_error(404)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1"}):
                    report = launcher.probe_local_http(server.server_port)
                self.assertEqual(report["http_status"], 404)
                self.assertEqual(paths, ["/"])
            finally:
                server.shutdown()
                worker.join()

    def test_calibration_config_does_not_block_loop(self):
        import asyncio
        from types import SimpleNamespace
        from app import config, region, trials_calibration_scheduler as scheduler

        for name in ("jp", "global"):
            with self.subTest(region=name):
                entered, released, lock_held = threading.Event(), threading.Event(), threading.Event()
                original_get = config.get
                def get(*args):
                    entered.set()
                    original_get(*args)
                    return False

                def hold_lock():
                    with config._lock:
                        lock_held.set()
                        released.wait(2)
                    released.set()

                async def sleep(seconds):
                    if seconds > 30:
                        await asyncio.Event().wait()
                    else:
                        await asyncio.sleep(0)

                async def check():
                    # Only the scheduler's sleep is replaced; the real config
                    # lock and asynchronous event loop are exercised.
                    shim = SimpleNamespace(sleep=sleep, to_thread=asyncio.to_thread,
                                           CancelledError=asyncio.CancelledError)
                    with region.use_region(name), patch.object(scheduler, "asyncio", shim), \
                            patch.object(config, "get", side_effect=get):
                        task = asyncio.create_task(scheduler.monitor())
                        try:
                            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                            self.assertFalse(released.is_set(), "config lock stalled the event loop")
                        finally:
                            released.set()
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)

                worker = threading.Thread(target=hold_lock)
                worker.start()
                try:
                    self.assertTrue(lock_held.wait(1))
                    asyncio.run(check())
                finally:
                    released.set()
                    worker.join()


if __name__ == "__main__":
    unittest.main()
