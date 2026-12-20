"""Standard-library-only regression tests for local maintenance changes."""
from contextlib import closing
import importlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SERVER = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SERVER), str(SERVER.parent)]
from app import config, region
from app.handlers import registry
from local_preflight import check, inspect_db, REQUIRED
from tools.audit_local_runtime import audit
import auto_update_master as updater


class ConfigTests(unittest.TestCase):
    def test_bad_reload_keeps_last_good(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            with patch.object(config, "CONFIG_PATH", str(p)), patch.object(
                config, "_cache", {"mtime": None, "data": {}}
            ):
                p.write_text('{"resource_version":"current"}', encoding="utf-8")
                self.assertEqual(config.resource_version("old"), "current")
                for invalid in ("[1]", "{", "null", "{}", '{"resource_version":null}', '{"resource_version":""}'):
                    p.write_text(invalid, encoding="utf-8")
                    self.assertEqual(config.resource_version("old"), "current")
                p.unlink()
                self.assertEqual(config.resource_version("old"), "current")
                p.write_text('{"resource_version":"next"}', encoding="utf-8")
                self.assertEqual(config.resource_version("old"), "next")

    def test_config_cache_does_not_cross_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            config, "_cache", {"mtime": None, "data": {}}
        ):
            one = Path(tmp) / "one.json"
            two = Path(tmp) / "two.json"
            one.write_text('{"resource_version":"one"}')
            two.write_text("{")
            with patch.object(config, "CONFIG_PATH", str(one)):
                self.assertEqual(config.resource_version("old"), "one")
            with patch.object(config, "CONFIG_PATH", str(two)):
                self.assertEqual(config.resource_version("old"), "old")

    @unittest.skipUnless(region.PROCESS_REGION == "global", "global process test")
    def test_region_context_isolated_and_restored(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(region, "_DATA_ROOT", Path(tmp)), \
             patch.object(config, "_cache", {"mtime": None, "data": {}}), patch.object(config, "_other_caches", {}):
            global_path = Path(tmp) / "global.json"
            global_path.write_text('{"resource_version":"global"}')
            jp_path = Path(tmp) / "jp/config.json"
            jp_path = jp_path.with_name("client_config.json")
            jp_path.parent.mkdir()
            jp_path.write_text('{"resource_version":"jp"}')
            with patch.object(config, "CONFIG_PATH", str(global_path)):
                self.assertEqual(config.resource_version("old"), "global")
                with region.use_region("jp"):
                    self.assertEqual(config.resource_version("old"), "jp")
                    jp_path.write_text("[")
                    self.assertEqual(config.resource_version("old"), "jp")
                self.assertEqual(config.resource_version("old"), "global")
            with self.assertRaises(ValueError):
                with region.use_region("../bad"):
                    self.fail("unexpected context entry")
            self.assertEqual(region.CURRENT_REGION.get(), "global")


class PreflightTests(unittest.TestCase):
    def test_both_regions_and_unchanged_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            mdb = Path(tmp) / "catalog.sqlite"
            with closing(sqlite3.connect(mdb)) as db, db:
                for table in sorted(REQUIRED):
                    db.execute(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY)')
            original = mdb.read_bytes()
            cfg = Path(tmp) / "config.json"
            cfg.write_text('{"resource_version":"local:abc"}')
            for reg in ("global", "jp"):
                result = check(reg, mdb, cfg)
                self.assertEqual(result["region_requested"], reg)
                self.assertFalse(result["region_and_version_verified"])
                self.assertEqual(result["database"]["tables"], len(REQUIRED))
            self.assertEqual(mdb.read_bytes(), original)
            with closing(sqlite3.connect(mdb)) as db, db:
                db.execute("DROP TABLE chara_data")
            with self.assertRaisesRegex(ValueError, "missing minimum tables"):
                inspect_db(mdb)

    def test_missing_and_invalid_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            mdb = Path(tmp) / "missing.sqlite"
            cfg = Path(tmp) / "config.json"
            cfg.write_text("[]")
            with self.assertRaises(ValueError):
                check("global", mdb, cfg)
            cfg.write_text('{"resource_version":"local"}')
            with self.assertRaises(OSError):
                check("global", mdb, cfg)
            self.assertFalse(mdb.exists())
            mdb.write_text("not sqlite")
            with self.assertRaises(sqlite3.DatabaseError):
                check("global", mdb, cfg)


class UpdaterTests(unittest.TestCase):
    def test_existing_lock_refuses_and_preserves_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.sqlite"
            dst = Path(tmp) / "target.sqlite"
            dst.write_bytes(b"old")
            lock = dst.with_name(dst.name + ".sync.lock")
            lock.write_text("external")
            with self.assertRaisesRegex(RuntimeError, "sincronización"):
                updater.apply(src, dst)
            self.assertEqual(dst.read_bytes(), b"old")
            self.assertEqual(lock.read_text(), "external")

    def test_sidecar_refused_and_lock_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.sqlite"
            dst = Path(tmp) / "target.sqlite"
            src.write_bytes(b"source")
            dst.write_bytes(b"old")
            src.with_name(src.name + "-wal").write_bytes(b"pending")
            with patch.object(updater, "wait_stable"):
                with self.assertRaisesRegex(RuntimeError, "transacción"):
                    updater.apply(src, dst)
            self.assertEqual(dst.read_bytes(), b"old")
            self.assertFalse(dst.with_name(dst.name + ".sync.lock").exists())

    def test_wait_stable_has_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source"
            src.touch()
            with self.assertRaises(TimeoutError):
                updater.wait_stable(src, timeout=0)

    def test_valid_update_and_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.sqlite"
            dst = Path(tmp) / "target.sqlite"
            for path, value in ((src, b"new"), (dst, b"old")):
                with closing(sqlite3.connect(path)) as db, db:
                    for table in sorted(updater.REQUIRED):
                        db.execute(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY, payload BLOB)')
                    db.execute("INSERT INTO chara_data VALUES (1, ?)", (value * 400000,))
            before = dst.read_bytes()
            with patch.object(updater, "wait_stable"), patch.object(updater, "clear_negative_icon_cache", return_value=0):
                self.assertTrue(updater.apply(src, dst))
            self.assertEqual(src.read_bytes(), dst.read_bytes())
            backups = list(Path(tmp).glob("target.backup_*.sqlite"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), before)
            self.assertFalse(list(Path(tmp).glob("*.incoming")))


class DiagnosticsTests(unittest.TestCase):
    def test_aggregate_does_not_disclose_identifiers(self):
        result = audit([
            "INFO REQUEST unknown/path\n",
            "WARNING no handler/fixture for unknown/path -- returning no-op success\n",
            "INFO RESULT unknown/path -> 205 PARAM_ERROR\n",
            "WARNING registry: dependency missing while loading private.module\n",
            "private viewer 1234 token sensitive\n",
        ])
        self.assertEqual(result["observed"]["requests"], 1)
        self.assertEqual(result["observed"]["unhandled_noop"], 1)
        self.assertEqual(result["logged_result_codes"], {"205": 1})
        self.assertEqual(result["observed"]["registry_failures"], 1)
        for value in ("unknown/path", "1234", "sensitive", "private.module"):
            self.assertNotIn(value, json.dumps(result))

    def test_dependency_failure_is_reported(self):
        with patch.object(registry, "_FEATURE_MODULES", ["test.optional"]), \
             patch.object(importlib, "import_module", side_effect=ModuleNotFoundError(name="dependency")), \
             self.assertLogs("uma-server", level="ERROR") as logged:
            registry.autoload()
        self.assertIn("dependency missing", logged.output[0])


if __name__ == "__main__":
    unittest.main()
