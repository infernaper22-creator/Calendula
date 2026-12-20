import csv
from pathlib import Path
import tempfile
import unittest
from tools.validate_trainer_notes_trace_v2 import audit, HOOKS, RELEASE

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin" / "hachimi_redirect" / "src"


class TrainerNotesTraceV2(unittest.TestCase):
    def fixtures(self, folder, duplicate=False, wrong_arity=False, shared_release=True):
        methods = folder / "methods.tsv"
        fields = folder / "fields.tsv"
        with methods.open("w", newline="") as f:
            w = csv.writer(f, delimiter="\t")
            w.writerow(["rva", "image", "class", "method", "params", "slot"])
            for i, ((cls, method), (rva, argc)) in enumerate(HOOKS.items()):
                w.writerow([rva, "umamusume.dll", cls, method,
                            "99" if wrong_arity and i == 0 else argc, 0])
            if duplicate:
                w.writerow([next(iter(HOOKS.values()))[0], "other.dll", "Other", "Shared", "0", 0])
            w.writerow(["0x50b6b0", "umamusume.dll", *RELEASE, "0", 0])
            if shared_release:
                w.writerow(["0x50b6b0", "other.dll", "Other", "SharedGetter", "0", 0])
        with fields.open("w", newline="") as f:
            w = csv.writer(f, delimiter="\t")
            w.writerow(["image", "class", "field", "offset", "static"])
            w.writerow(["umamusume.dll", RELEASE[0], "<ReleaseCardIdList>k__BackingField", "0x18", "0"])
        return methods, fields

    def test_exact_candidates(self):
        with tempfile.TemporaryDirectory() as d:
            checks, shared = audit(*self.fixtures(Path(d)))
            self.assertEqual(len(checks), 9)
            self.assertTrue(all(checks.values()))
            self.assertEqual(shared, 2)

    def test_reject_shared_candidate_and_wrong_arity(self):
        for kwargs in ({"duplicate": True}, {"wrong_arity": True}):
            with self.subTest(kwargs=kwargs), tempfile.TemporaryDirectory() as d:
                checks, _ = audit(*self.fixtures(Path(d), **kwargs))
                self.assertFalse(checks["Gallop.CharacterNoteSelectViewController.InitializeEachPlayIn"])

    def test_release_getter_not_assumed_shared_if_dump_changed(self):
        with tempfile.TemporaryDirectory() as d:
            checks, shared = audit(*self.fixtures(Path(d), shared_release=False))
            self.assertEqual(shared, 1)
            self.assertFalse(checks["release getter shared RVA (must not hook)"])

    def test_official_entry_bypasses_redirect_features(self):
        # Source-level regression guard. This is not a native runtime test.
        lib = (PLUGIN / "lib.rs").read_text()
        start = lib[lib.index("pub extern \"C\" fn hachimi_init_v3"):lib.index("unsafe extern \"C\" fn on_game_initialized")]
        branch = start.index("if trainer_notes_trace::official_mode()")
        self.assertIn("trainer_notes_trace::start_official();\n        return 1;", start[branch:])
        for hook in ("custom_support::install()", "reg(Some(menu_section)", "install_cert_hook()", "spawn_seal_installer()", "try_install_post(false)"):
            self.assertGreater(start.index(hook), branch)
        trace = (PLUGIN / "trainer_notes_trace.rs").read_text()
        official = trace[trace.index("unsafe extern \"C\" fn official_bootstrap"):trace.index("unsafe fn place(")]
        for forbidden in ("hk_post", "try_install_post", "rewrite(", "set_config(", "custom_support::", "install_cert_hook"):
            self.assertNotIn(forbidden, official)
        self.assertIn("original(this,mi)", official)
        self.assertIn("AtomicBool::new(false)", trace.split("pub static ALLOW_OFFICIAL:")[1].split(";")[0])
        self.assertIn("enabled && allow && global && !redirect", trace)
        self.assertNotIn('place(r,cards,m,"get_ReleaseCardIdList"', trace)
