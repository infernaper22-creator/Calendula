"""Keep strong references to DB handles so Linux also detects Windows leaks."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from app import accounts, custom_support as packs, player_profiles, profile_sessions, region
import run_tests


class SQLiteLifecycleTests(unittest.TestCase):
    def assert_closed(self, conn):
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_account_operations_release_handles_in_both_regions(self):
        actual_connect = accounts._connect
        opened = []

        def capture():
            conn = actual_connect()
            opened.append(conn)  # Prevent reference counting from concealing a leak.
            return conn

        with tempfile.TemporaryDirectory() as tmp, patch.object(region, "_DATA_ROOT", Path(tmp)):
            with patch.object(accounts, "_connect", side_effect=capture):
                for name in region.REGIONS:
                    with region.use_region(name):
                        accounts.record_signup(123, "key-" + name)
                        accounts.touch(123, "sid-" + name)
                        self.assertEqual(accounts.get_account(123)["auth_key"], "key-" + name)
                        self.assertEqual(accounts.get_account(123)["sid"], "sid-" + name)
                        self.assertTrue(accounts.all_accounts())
                        self.assertFalse(player_profiles.deleted(123))
                        player_profiles.mark_deleted(123)
                        self.assertTrue(player_profiles.deleted(123))
                        self.assertEqual(profile_sessions.status(), [])
                for name in region.REGIONS:
                    with region.use_region(name):
                        self.assertEqual(accounts.get_account(123)["auth_key"], "key-" + name)
            self.assertTrue(opened)
            try:
                for conn in opened:
                    self.assert_closed(conn)
            finally:
                for conn in opened:
                    conn.close()
            # Windows would reject rename/delete while any handle remains open.
            for path in (Path(tmp) / "accounts.sqlite3", Path(tmp) / "jp" / "accounts.sqlite3"):
                moved = path.with_suffix(".moved")
                path.rename(moved)
                moved.unlink()

    def test_account_transaction_rolls_back_and_closes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(region, "_DATA_ROOT", Path(tmp)), region.use_region("global"):
            accounts.record_signup(123, "original")
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                with accounts._transaction() as conn:
                    conn.execute("UPDATE accounts SET auth_key='changed' WHERE viewer_id='123'")
                    raise RuntimeError("rollback")
            self.assert_closed(conn)
            self.assertEqual(accounts.get_account(123)["auth_key"], "original")

    def test_account_init_failure_closes(self):
        conn = Mock()
        conn.execute.side_effect = sqlite3.OperationalError("schema failure")
        with patch.object(accounts, "_db_path", return_value=Path("unused")), patch.object(accounts.sqlite3, "connect", return_value=conn):
            with self.assertRaisesRegex(sqlite3.OperationalError, "schema failure"):
                accounts._connect()
        conn.close.assert_called_once()

    @staticmethod
    def create_pack(digest, value):
        path = packs.root() / "packs" / digest / "master.mdb"
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE probe(value TEXT)")
            conn.execute("INSERT INTO probe VALUES (?)", (value,))
        return path

    def test_master_pack_reused_within_nested_scope_and_released_after(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(region, "_DATA_ROOT", Path(tmp)), patch.object(packs, "manifest", return_value={"digest": "mock"}):
            with region.use_region("global"):
                path = self.create_pack("one", "global-one")
                other = self.create_pack("two", "global-two")
                with packs.use_pack("one"):
                    first = packs.connection()
                    self.assertIs(packs.connection(), first)
                    with packs.use_pack(""):
                        self.assertIsNone(packs.connection())
                    with packs.use_pack("one"):
                        self.assertIs(packs.connection(), first)
                    with packs.use_pack("two"):
                        second = packs.connection()
                        self.assertEqual(second.execute("SELECT value FROM probe").fetchone()[0], "global-two")
                    self.assertIs(packs.connection(), first)
                    self.assertEqual(first.execute("SELECT value FROM probe").fetchone()[0], "global-one")
                self.assert_closed(first)
                self.assert_closed(second)
                self.assertEqual(packs.CURRENT_PACK.get(), "")
                path.unlink()
                other.unlink()

    def test_master_pack_exception_and_thread_region_isolation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(region, "_DATA_ROOT", Path(tmp)), patch.object(packs, "manifest", return_value={"digest": "same"}):
            for name in region.REGIONS:
                with region.use_region(name):
                    self.create_pack("same", name)
            barrier = threading.Barrier(2)
            def probe(name):
                with region.use_region(name):
                    try:
                        with packs.use_pack("same"):
                            conn = packs.connection()
                            barrier.wait(timeout=5)
                            self.assertEqual(conn.execute("SELECT value FROM probe").fetchone()[0], name)
                            raise RuntimeError("simulated failure")
                    except RuntimeError as err:
                        self.assertEqual(str(err), "simulated failure")
                    self.assert_closed(conn)
                    self.assertEqual(packs.CURRENT_PACK.get(), "")
                    return conn
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(probe, region.REGIONS))
            self.assertIsNot(results[0], results[1])
            for conn in results:
                self.assert_closed(conn)

    def test_pack_schema_init_failure_releases_handle(self):
        conn = Mock()
        conn.executescript.side_effect = sqlite3.OperationalError("schema failure")
        with tempfile.TemporaryDirectory() as tmp, patch.object(packs, "root", return_value=Path(tmp)), patch.object(packs.sqlite3, "connect", return_value=conn):
            with self.assertRaisesRegex(sqlite3.OperationalError, "schema failure"):
                packs._db(write=True)
        conn.close.assert_called_once()


class DependencyPreflightTests(unittest.TestCase):
    def test_reports_all_failed_imports_and_not_only_first(self):
        def fake_import(name):
            if name in {"fastapi", "msgpack", "Crypto.Cipher.AES"}:
                raise ImportError("missing")
            return object()
        with patch.object(run_tests.importlib, "import_module", side_effect=fake_import):
            errors = run_tests.dependency_errors()
        self.assertEqual(set(errors), {"fastapi", "msgpack", "pycryptodome"})
        self.assertIn("Crypto.Cipher.AES", errors["pycryptodome"][0])

    def test_aborts_before_discovery_with_install_command(self):
        log = io.StringIO()
        with patch.object(run_tests, "dependency_errors", return_value={"fastapi": ["missing"], "httpx": ["missing"]}), patch.object(run_tests.unittest.defaultTestLoader, "discover") as discover, redirect_stderr(log), redirect_stdout(log):
            self.assertEqual(run_tests.main([]), 2)
        discover.assert_not_called()
        self.assertIn("requirements-test.txt", log.getvalue())
        self.assertIn("fastapi", log.getvalue())
        self.assertIn("httpx", log.getvalue())

    def test_tools_are_optional_for_server_suite(self):
        with patch.object(run_tests.importlib, "import_module", return_value=object()) as importer:
            self.assertEqual(run_tests.dependency_errors(), {})
            self.assertNotIn(unittest.mock.call("UnityPy"), importer.call_args_list)
            self.assertEqual(run_tests.dependency_errors(include_tools=True), {})
            self.assertIn(unittest.mock.call("UnityPy"), importer.call_args_list)
