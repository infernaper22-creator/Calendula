import csv
import tempfile
import unittest
from pathlib import Path
from tools.validate_trainer_notes_trace import audit, HOOKS, FIELDS


class TraceSymbolAuditTests(unittest.TestCase):
    def fixtures(self, folder, duplicate=False, wrong_offset=False):
        methods = folder / "methods.tsv"
        fields = folder / "fields.tsv"
        with methods.open("w", newline="") as f:
            w = csv.writer(f, delimiter="\t")
            w.writerow(["rva", "image", "class", "method", "params", "slot"])
            for (cls, method), (rva, argc) in HOOKS.items():
                w.writerow([rva, "umamusume.dll", cls, method, argc, 0])
            if duplicate:
                w.writerow([next(iter(HOOKS.values()))[0], "other.dll", "Other", "Shared", 0, 0])
        with fields.open("w", newline="") as f:
            w = csv.writer(f, delimiter="\t")
            w.writerow(["image", "class", "field", "offset", "static"])
            for i, ((cls, field), (offset, static)) in enumerate(FIELDS.items()):
                w.writerow(["umamusume.dll", cls, field, "0x999" if wrong_offset and i == 0 else offset, static])
        return methods, fields

    def test_exact_candidates(self):
        with tempfile.TemporaryDirectory() as d:
            checks = audit(*self.fixtures(Path(d)))
            self.assertEqual(len(checks), 11)
            self.assertTrue(all(checks.values()))

    def test_shared_method_address_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            checks = audit(*self.fixtures(Path(d), duplicate=True))
            self.assertFalse(checks["Gallop.CharacterNoteSelectViewController.CreateCharaList"])

    def test_field_layout_drift_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            checks = audit(*self.fixtures(Path(d), wrong_offset=True))
            self.assertFalse(checks["Gallop.CharacterNoteSelectViewController._availableCharaIdArrayCache"])
