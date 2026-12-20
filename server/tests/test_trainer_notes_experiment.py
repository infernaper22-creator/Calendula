import copy
import unittest
from unittest.mock import patch

from app import custom_support, master_data, region, trainer_notes_experiment as experiment
from app.handlers import bond, note_archive


class TrainerNotesExperimentTests(unittest.TestCase):
    def setUp(self):
        self.region_token = region.CURRENT_REGION.set("global")
        self.addCleanup(region.CURRENT_REGION.reset, self.region_token)
        self.original = {
            "data_headers": {"result_code": 1, "viewer_id": 123},
            "data": {"res_version": "10007400", "release_card_array": [100701],
                     "chara_list": [{"chara_id": 1007, "love_point": 1}],
                     "card_list": [{"card_id": 100701}],
                     "support_card_list": [{"support_card_id": 10001, "limit_break_count": 0}],
                     "chara_profile_array": [{"chara_id": 1007, "data_id": 1, "is_unlocked": 0}],
                     "score_summary": {}, "item_list": [{"item_id": 1, "number": 0}],
                     "directory_card_array": [], "single_mode_chara": None},
        }

    def test_matrix_only_selected_fields_change_and_input_unchanged(self):
        snapshot = copy.deepcopy(self.original)
        for mode, keys in [("baseline", set()), ("a", {"res_version"}),
                           ("b", {"release_card_array"}),
                           ("ab", {"res_version", "release_card_array"}),
                           ("invalid", set())]:
            with self.subTest(mode=mode), patch.object(experiment.config, "get", return_value=mode):
                output = experiment.apply("load/index", self.original, lambda: "10008900")
                self.assertEqual(self.original, snapshot)
                self.assertEqual(output["data_headers"], snapshot["data_headers"])
                changed = {k for k in snapshot["data"] if output["data"][k] != snapshot["data"][k]}
                self.assertEqual(keys, changed)
                self.assertEqual(output["data"]["res_version"], "10008900" if "res_version" in keys else "10007400")
                if "release_card_array" in keys:
                    self.assertEqual(output["data"]["release_card_array"], note_archive._release_card_array())

    def test_endpoints_regions_and_refusal_untouched(self):
        with patch.object(experiment.config, "get", return_value="ab"):
            for endpoint in ("tool/start_session", "note/index", "note/trainer_note",
                             "card/get_release_card_array", "gacha/index", "single_mode/load",
                             "team_stadium/index", "note/directory"):
                self.assertIs(experiment.apply(endpoint, self.original, lambda: "1"), self.original)
            refused = {"data_headers": {"result_code": 201}, "data": {}}
            self.assertIs(experiment.apply("load/index", refused, lambda: "1"), refused)
            token = region.CURRENT_REGION.set("jp")
            try:
                self.assertIs(experiment.apply("load/index", self.original, lambda: "1"), self.original)
            finally:
                region.CURRENT_REGION.reset(token)

    def test_default_and_query_failure(self):
        with patch.object(experiment.config, "get", side_effect=lambda key, default: default):
            with patch.object(note_archive, "_release_card_array", side_effect=RuntimeError):
                out = experiment.apply("load/index", self.original, lambda: "10008900")
        self.assertEqual(out["data"]["res_version"], "10008900")
        self.assertEqual(out["data"]["release_card_array"], self.original["data"]["release_card_array"])

    def test_release_catalogue_real_master(self):
        expected = [r["id"] for r in master_data.query(
            "SELECT id FROM card_data WHERE id < 9000000 AND id != 100103 ORDER BY id")]
        self.assertTrue(expected)
        actual = note_archive._release_card_array()
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), len(set(actual)))
        actual.clear()
        self.assertEqual(note_archive._release_card_array(), expected)

    def test_cache_contexts_do_not_share_metadata(self):
        for fn in (bond._profile_rows, bond._rows_for, bond._profile_chara_ids):
            fn.cache_clear()
            self.addCleanup(fn.cache_clear)

        def query(sql):
            key = (region.CURRENT_REGION.get(), custom_support.CURRENT_PACK.get())
            ident = {("global", ""): 1001, ("global", "test"): 1002, ("jp", ""): 1003}[key]
            if "FROM note_profile" in sql:
                return [{"id": ident, "chara_id": ident, "lock_type": 1, "lock_value": 0}]
            return [{"id": ident}]

        with patch.object(master_data, "query", side_effect=query), patch.object(master_data, "is_trainee_chara", return_value=False):
            for reg, pack, ident in [("global", "", 1001), ("global", "test", 1002),
                                     ("jp", "", 1003), ("global", "", 1001)]:
                rt = region.CURRENT_REGION.set(reg)
                pt = custom_support.CURRENT_PACK.set(pack)
                try:
                    self.assertEqual(note_archive._release_card_array(), [ident])
                    self.assertEqual(bond._profile_rows()[0]["id"], ident)
                    self.assertEqual(bond._profile_chara_ids(), (ident,))
                    self.assertEqual(bond._rows_for(ident)[0]["id"], ident)
                finally:
                    custom_support.CURRENT_PACK.reset(pt)
                    region.CURRENT_REGION.reset(rt)

    def test_diagnostics_opt_in_sanitized_read_only(self):
        before = copy.deepcopy(self.original)
        headers = {"res-ver": "10008900", "session": "secret", "device": "secret"}
        with patch.object(experiment.config, "get", side_effect=lambda key, default: True if key.endswith("diagnostics") else "ab"):
            with self.assertLogs("uma-server", level="INFO") as logs:
                experiment.observe("umamusume/load/index", self.original, headers)
            self.assertIn("release_card_array", logs.output[0])
            self.assertIn("client_res=10008900", logs.output[0])
            self.assertNotIn("secret", logs.output[0])
            self.assertNotIn("viewer_id", logs.output[0])
        self.assertEqual(before, self.original)
        with patch.object(experiment.config, "get", return_value=False), patch.object(experiment.log, "info") as info:
            experiment.observe("load/index", self.original, headers)
            info.assert_not_called()

    def test_decoded_login_pipeline_real_account(self):
        import uuid
        from app import accounts, dispatch, player_profiles, state
        from app.handlers import collection
        viewer = str(100000000000 + uuid.uuid4().int % 800000000000)
        player_profiles.ensure(viewer, "Trainer Notes test")
        keys = (collection.CARD_LIST_KEY, collection.SUPPORT_CARD_KEY)
        def owned():
            full = state.get_state(viewer)
            return {k: copy.deepcopy(full.get(k)) for k in keys}
        before = owned()
        payload = {"viewer_id": int(viewer), "device_id": ""}
        device = b"\x18" * 16
        actual = {}
        original_get = experiment.config.get
        for selected in ("baseline", "a", "b", "ab"):
            def get(key, default=None):
                if key == "trainer_notes_experiment":
                    return selected
                if key == "resource_version":
                    return "10008900"
                return original_get(key, default)
            with patch.object(experiment.config, "get", side_effect=get):
                first = dispatch.handle_decoded("tool/start_session", payload, None, udid_raw=device)
                self.assertEqual(first["data_headers"]["result_code"], 1)
                self.assertEqual(first["data"]["resource_version"], "10008900")
                sid = accounts._expected_wire_sid(first["data_headers"]["sid"])
                login = dispatch.handle_decoded("load/index", payload, sid, udid_raw=device)
                self.assertEqual(login["data_headers"]["result_code"], 1)
                actual[selected] = login["data"]
                self.assertEqual(owned(), before)
        for selected in ("a", "b", "ab"):
            for key in ("card_list", "support_card_list", "chara_list", "chara_profile_array"):
                self.assertEqual(actual[selected].get(key), actual["baseline"].get(key), key)
        self.assertEqual(actual["a"]["res_version"], "10008900")
        self.assertEqual(actual["ab"]["res_version"], "10008900")
        self.assertEqual(actual["b"]["res_version"], actual["baseline"]["res_version"])
        self.assertEqual(actual["a"]["release_card_array"], actual["baseline"]["release_card_array"])
        self.assertEqual(actual["b"]["release_card_array"], note_archive._release_card_array())
        self.assertEqual(actual["ab"]["release_card_array"], note_archive._release_card_array())
