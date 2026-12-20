"""Integration tests using isolated databases and the shipped regional seeds."""
import copy
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import accounts, player_profiles as profiles, profile_sessions, region, social, state
from app.handlers import collection, house_lenders, load, single_mode_team as career, trained_chara
from app.patch import make_sid


class ProfileIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        source = Path(__file__).resolve().parents[1] / "data"
        shutil.copytree(source / "seeds", root / "seeds")
        shutil.copytree(source / "jp" / "seeds", root / "jp" / "seeds")
        cls.patches = [patch.object(region, "_DATA_ROOT", root), patch.object(state, "_conns", {}),
                       patch.object(state, "_text_cache", {}), patch.object(social, "_conns", {})]
        for p in cls.patches:
            p.start()

    @classmethod
    def tearDownClass(cls):
        for c in list(state._conns.values()) + list(social._conns.values()):
            c.close()
        for p in reversed(cls.patches):
            p.stop()
        cls.tmp.cleanup()

    def create(self, suffix, name):
        vid = str(902000000000 + suffix)
        profiles.ensure(vid, name)
        return vid

    def test_complete_profile_and_existing_progress(self):
        vid = self.create(1, "Profile A")
        info = state.get_state(vid)
        self.assertTrue(profiles.complete(vid))
        self.assertEqual(info["load_index"]["data"]["user_info"]["tutorial_step"], 1000)
        self.assertTrue(info[collection.CARD_LIST_KEY])
        self.assertTrue(info[collection.SUPPORT_CARD_KEY])
        self.assertEqual(len(info[trained_chara.ROSTER_KEY]), 6)
        info["coin_info_state"]["fcoin"] = 725
        info["load_index"]["data"]["user_info"]["fan"] = 100
        state.save_state(vid, info)
        profiles.ensure(vid, "Not overwritten")
        updated = state.get_state(vid)
        self.assertEqual(updated["coin_info_state"]["fcoin"], 725)
        self.assertEqual(updated["load_index"]["data"]["user_info"]["fan"], 100)
        self.assertEqual(updated["load_index"]["data"]["user_info"]["name"], "Profile A")

    def test_legacy_migration_and_owned_loans(self):
        vid = self.create(2, "Borrower")
        lender = "902000000103"
        other = self.create(3, "Second")
        row = {"viewer_id": int(lender), "name": "Old lender", "friend_state": 3,
               "support_card_id": 30010, "user_support_card": {"viewer_id": int(lender),
                   "support_card_id": 30010, "exp": 23885, "limit_break_count": 0}}
        valid_vet = trained_chara._load_starter_trained_chara(lender)[0]
        valid_vet["trained_chara_id"] = 9001
        state.save_state(lender, {"social_directory_card": {"name": "Old lender"}, "legacy_roster": [valid_vet]})
        st = state.get_state(vid)
        st[profiles.LEGACY] = [row, copy.deepcopy(row), dict(row, viewer_id=int(vid))]
        state.save_state(vid, st)
        profiles.migrate(vid)
        profiles.migrate(vid)
        self.assertTrue(profiles.complete(lender))
        self.assertTrue(any(r["trained_chara_id"] == 9001 for r in state.get_state(lender)["legacy_roster"]))
        self.assertEqual(social.friend_data(vid, lender)["state"], 3)
        self.assertEqual(len(profiles.loan_cards(vid)), 1)
        self.assertEqual(profiles.borrowed_support(vid, lender, 30010)["exp"], 23885)
        self.assertEqual(profiles.borrowed_support(vid, lender, 30010)["limit_break_count"], 0)
        self.assertIsNone(profiles.borrowed_support(other, lender, 30010))
        self.assertIsNone(profiles.borrowed_support(vid, vid, 30010))
        self.assertIsNone(profiles.borrowed_support(vid, lender, 30052))
        record = profiles.veterans(vid)[0]
        self.assertTrue(profiles.borrowed_veteran(vid, lender, record["trained_chara_id"]))
        self.assertIsNone(profiles.borrowed_veteran(other, lender, record["trained_chara_id"]))
        # An updated owned card is immediately visible; not a frozen injection.
        st = state.get_state(lender)
        card = next(c for c in st[collection.SUPPORT_CARD_KEY] if c["support_card_id"] == 30010)
        card["exp"] = 30000
        state.save_state(lender, st)
        self.assertEqual(career._lent_card(vid, {"viewer_id": int(lender)}, 30010)["exp"], 30000)
        st[collection.SUPPORT_CARD_KEY].remove(card)
        state.save_state(lender, st)
        self.assertIsNone(profiles.borrowed_support(vid, lender, 30010))

    def test_follow_and_delete_integrity(self):
        a,b = self.create(4,"A"),self.create(5,"B")
        with self.assertRaises(ValueError):
            social.follow(a,a)
        with self.assertRaises(ValueError):
            social.follow(a,"999999999999")
        social.follow(a,b)
        social.follow(b,a)
        profiles.remove_links(b)
        state.delete_state(b)
        accounts.delete_account(b)
        self.assertNotIn(b,social.following(a))
        self.assertNotIn(b,social.followers(a))

    def test_house_profiles_are_playable_and_not_resurrected_as_edges(self):
        vid = self.create(6,"House borrower")
        profiles.prepare(vid)
        lenders = profiles.loan_cards(vid)
        self.assertGreaterEqual(len(lenders), 1)
        for card in lenders:
            lender = str(card["viewer_id"])
            self.assertTrue(profiles.complete(lender))
            self.assertTrue(profiles.owned_support(lender,card["support_card_id"]))
        chosen = str(lenders[0]["viewer_id"])
        social.unfollow(vid,chosen)
        profiles.prepare(vid)
        self.assertNotIn(chosen,social.following(vid))

    def test_secure_pending_profile_switch_and_stale_sid(self):
        a,b = self.create(7,"Origin"),self.create(8,"New")
        payload = {"viewer_id":int(a),"device_id":"test-local-device"}
        seen = []
        def callback(actual):
            vid = str(actual["viewer_id"])
            sid = make_sid()
            accounts.touch(vid, sid)
            seen.append(vid)
            return {"response_code":1,"data_headers":{"result_code":1,"sid":sid,"viewer_id":int(vid)},"data":{}}
        first = profile_sessions.routed("tool/start_session",payload,None,callback)
        old_sid = accounts._expected_wire_sid(first["data_headers"]["sid"])
        profile_sessions.select(a,b)
        pending = profile_sessions.routed("load/index",payload,old_sid,callback)
        self.assertEqual(seen[-1],a)
        stale_sid = accounts._expected_wire_sid(pending["data_headers"]["sid"])
        switched = profile_sessions.routed("tool/start_session",payload,None,callback)
        self.assertEqual(seen[-1],b)
        self.assertEqual(switched["data_headers"]["viewer_id"],int(a))
        n = len(seen)
        denied = profile_sessions.routed("load/index",payload,stale_sid,callback)
        self.assertEqual(denied["data_headers"]["result_code"],201)
        denied = profile_sessions.routed("load/index",payload,None,callback)
        self.assertEqual(denied["data_headers"]["result_code"],201)
        denied = profile_sessions.routed("tool/start_session",dict(payload,device_id="other"),None,callback)
        self.assertEqual(denied["data_headers"]["result_code"],201)
        denied = profile_sessions.routed("tool/start_session",dict(payload,viewer_id=int(b)),None,callback)
        self.assertEqual(denied["data_headers"]["result_code"],201)
        self.assertEqual(len(seen),n)
        profile_sessions.routed("load/index",payload,accounts._expected_wire_sid(switched["data_headers"]["sid"]),callback)
        self.assertEqual(seen[-1],b)
        latest = accounts._expected_wire_sid(accounts.get_account(b)["sid"])
        profile_sessions.release(a)
        denied = profile_sessions.routed("load/index",payload,latest,callback)
        self.assertEqual(denied["data_headers"]["result_code"],201)
        profile_sessions.routed("tool/start_session",payload,None,callback)
        self.assertEqual(seen[-1],a)

    def _session_callback(self):
        seen = []
        def callback(actual):
            viewer = str(actual["viewer_id"])
            sid = make_sid()
            accounts.touch(viewer, sid)
            seen.append(viewer)
            return {"response_code": 1, "data_headers": {"result_code": 1,
                    "sid": sid, "viewer_id": int(viewer)}, "data": {}}
        return seen, callback

    def _wire_sid(self, response):
        return accounts._expected_wire_sid(response["data_headers"]["sid"])

    def _binding_hashes(self, origin):
        with profile_sessions._connect() as conn:
            return (conn.execute("SELECT device_hash FROM profile_route WHERE origin=?", (origin,)).fetchone()[0],
                    conn.execute("SELECT device_hash FROM profile_device WHERE origin=?", (origin,)).fetchone()[0])

    def test_global_wire_udid_title_relogin_repeated_and_switch(self):
        a,b = self.create(21,"Wire origin"),self.create(22,"Wire target")
        seen,callback = self._session_callback()
        udid = bytes(range(1,17))
        payload = {"viewer_id":int(a), "device_id":""}
        def request(endpoint, sid=None, body=payload, device=udid):
            return profile_sessions.routed(endpoint,body,sid,callback,udid_raw=device)
        first = request("tool/start_session")
        self.assertIn(a, profile_sessions.devices())
        profile_sessions.select(a,b)
        active = request("umamusume/tool/start_session", self._wire_sid(first))
        self.assertEqual(seen[-1],b)
        self.assertEqual(active["data_headers"]["viewer_id"],int(a))
        for _ in range(3):
            old = self._wire_sid(active)
            active = request("tool/start_session",old)
            self.assertEqual(active["data_headers"]["result_code"],1)
            self.assertEqual(seen[-1],b)
            self.assertNotEqual(self._wire_sid(active),old)
            n = len(seen)
            self.assertEqual(request("load/index",old)["data_headers"]["result_code"],201)
            self.assertEqual(len(seen),n)
            active = request("load/index",self._wire_sid(active))
            self.assertEqual(active["data_headers"]["result_code"],1)
        profile_sessions.select(a,a)
        # A pending profile selection does not redirect an in-flight request.
        active = request("load/index", self._wire_sid(active))
        self.assertEqual(seen[-1],b)
        active = request("tool/start_session", self._wire_sid(active))
        self.assertEqual(seen[-1],a)
        self.assertEqual(active["data_headers"]["result_code"],1)
        expected = profile_sessions._wire_device(udid)
        self.assertEqual(self._binding_hashes(a),(expected,expected))

    def test_global_wire_rejects_different_udid_even_with_current_sid(self):
        a,b = self.create(23,"Wire origin"),self.create(24,"Wire target")
        seen,callback = self._session_callback()
        payload = {"viewer_id":int(a),"device_id":"old-value"}
        udid = b"A"*16
        profile_sessions.routed("tool/start_session",payload,None,callback,udid_raw=udid)
        profile_sessions.select(a,b)
        active = profile_sessions.routed("tool/start_session",payload,None,callback,udid_raw=udid)
        sid = self._wire_sid(active)
        n = len(seen)
        for invalid in (b"B"*16,b"\x00"*16,b"short",None):
            for endpoint in ("tool/start_session","load/index"):
                refused = profile_sessions.routed(endpoint,payload,sid,callback,udid_raw=invalid)
                self.assertEqual(refused["data_headers"]["result_code"],201)
        self.assertEqual(len(seen),n)
        self.assertEqual(self._wire_sid(active),accounts._expected_wire_sid(accounts.get_account(b)["sid"]))
        # A tunneled JSON UDID cannot override the trusted transport value.
        refused = profile_sessions.routed("tool/start_session",dict(payload,udid_raw=udid.hex()),sid,callback,udid_raw=b"B"*16)
        self.assertEqual(refused["data_headers"]["result_code"],201)

    def test_global_legacy_upgrade_matching_payload_then_empty_relogin(self):
        a,b = self.create(25,"Legacy origin"),self.create(26,"Legacy target")
        seen,callback = self._session_callback()
        payload={"viewer_id":int(a),"device_id":"previously-known-device"}
        profile_sessions.routed("tool/start_session",payload,None,callback)
        profile_sessions.select(a,b)
        legacy = self._binding_hashes(a)
        self.assertEqual(legacy,(profile_sessions._device(payload),)*2)
        udid=b"C"*16
        upgraded = profile_sessions.routed("tool/start_session",payload,None,callback,udid_raw=udid)
        self.assertEqual(upgraded["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],b)
        self.assertEqual(self._binding_hashes(a),(profile_sessions._wire_device(udid),)*2)
        empty=dict(payload,device_id="")
        relogin=profile_sessions.routed("tool/start_session",empty,None,callback,udid_raw=udid)
        self.assertEqual(relogin["data_headers"]["result_code"],1)

    def test_global_legacy_empty_payload_migrates_only_with_active_sid(self):
        a,b = self.create(27,"Legacy origin"),self.create(28,"Legacy pending")
        seen,callback = self._session_callback()
        payload={"viewer_id":int(a),"device_id":"old-not-uuid"}
        first=profile_sessions.routed("tool/start_session",payload,None,callback)
        current=profile_sessions.routed("load/index",payload,self._wire_sid(first),callback)
        profile_sessions.select(a,b)
        accounts.touch(b,make_sid())  # A pending target's SID is not evidence.
        pending_sid=accounts._expected_wire_sid(accounts.get_account(b)["sid"])
        empty=dict(payload,device_id="")
        udid=b"D"*16
        previous=self._binding_hashes(a)
        n=len(seen)
        for invalid in (None,self._wire_sid(first),pending_sid,b"X"*16):
            refused=profile_sessions.routed("tool/start_session",empty,invalid,callback,udid_raw=udid)
            self.assertEqual(refused["data_headers"]["result_code"],201)
            self.assertEqual(self._binding_hashes(a),previous)
        self.assertEqual(len(seen),n)
        upgraded=profile_sessions.routed("tool/start_session",empty,self._wire_sid(current),callback,udid_raw=udid)
        self.assertEqual(upgraded["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],b)
        self.assertEqual(self._binding_hashes(a),(profile_sessions._wire_device(udid),)*2)
        refused=profile_sessions.routed("load/index",empty,self._wire_sid(current),callback,udid_raw=udid)
        self.assertEqual(refused["data_headers"]["result_code"],201)

    def test_global_legacy_text_udid_exact_match_without_sid(self):
        a,b=self.create(29,"UUID origin"),self.create(30,"UUID target")
        seen,callback=self._session_callback()
        import uuid
        udid=b"E"*16
        payload={"viewer_id":int(a),"device_id":str(uuid.UUID(bytes=udid)).upper()}
        profile_sessions.routed("tool/start_session",payload,None,callback)
        profile_sessions.select(a,b)
        empty=dict(payload,device_id="")
        rejected=profile_sessions.routed("tool/start_session",empty,None,callback,udid_raw=b"F"*16)
        self.assertEqual(rejected["data_headers"]["result_code"],201)
        accepted=profile_sessions.routed("tool/start_session",empty,None,callback,udid_raw=udid)
        self.assertEqual(accepted["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],b)

    def test_offline_legacy_recovery_preserves_selection_and_revokes_old_sid(self):
        a,b=self.create(35,"Offline origin"),self.create(36,"Offline target")
        seen,callback=self._session_callback()
        payload={"viewer_id":int(a),"device_id":"legacy-device"}
        first=profile_sessions.routed("tool/start_session",payload,None,callback)
        profile_sessions.select(a,b)
        active=profile_sessions.routed("tool/start_session",payload,None,callback)
        old_sid=self._wire_sid(active)
        status_before=profile_sessions.status()
        wire=b"H"*16
        self.assertTrue(profile_sessions.recover_legacy_device(a,wire)["changed"])
        self.assertEqual(profile_sessions.status(),status_before)
        self.assertIsNone(accounts.get_account(a)["sid"])
        self.assertIsNone(accounts.get_account(b)["sid"])
        self.assertFalse(profile_sessions.recover_legacy_device(a,wire)["changed"])
        with self.assertRaises(ValueError):
            profile_sessions.recover_legacy_device(a,b"I"*16)
        with self.assertRaises(ValueError):
            profile_sessions.recover_legacy_device(b,wire)
        empty=dict(payload,device_id="")
        denied=profile_sessions.routed("load/index",empty,old_sid,callback,udid_raw=wire)
        self.assertEqual(denied["data_headers"]["result_code"],201)
        accepted=profile_sessions.routed("tool/start_session",empty,None,callback,udid_raw=wire)
        self.assertEqual(accepted["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],b)

    def test_jp_legacy_device_validation_preserved(self):
        with region.use_region("jp"):
            a,b=self.create(31,"JP origin"),self.create(32,"JP target")
            seen,callback=self._session_callback()
            payload={"viewer_id":int(a),"device_id":"jp-device"}
            profile_sessions.routed("tool/start_session",payload,None,callback)
            profile_sessions.select(a,b)
            valid=profile_sessions.routed("tool/start_session",payload,None,callback)
            self.assertEqual(valid["data_headers"]["result_code"],1)
            self.assertEqual(seen[-1],b)
            refused=profile_sessions.routed("tool/start_session",dict(payload,device_id="other"),None,callback)
            self.assertEqual(refused["data_headers"]["result_code"],201)
            self.assertEqual(self._binding_hashes(a),(profile_sessions._device(payload),)*2)
            profile_sessions.revoke(a)  # Do not leak a JP route into the isolation test.

    def test_global_dispatch_passes_transport_udid_to_profile_layer(self):
        from app import dispatch
        a,b=self.create(33,"Dispatch origin"),self.create(34,"Dispatch target")
        seen,callback=self._session_callback()
        payload={"viewer_id":int(a),"device_id":""}
        udid=b"G"*16
        def downstream(endpoint, actual, sid):
            return callback(actual)
        with patch.object(dispatch,"_handle_with_features",side_effect=downstream):
            dispatch.handle_decoded("umamusume/tool/start_session",payload,None,udid_raw=udid)
            profile_sessions.select(a,b)
            response=dispatch.handle_decoded("umamusume/tool/start_session",payload,None,udid_raw=udid)
        self.assertEqual(response["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],b)

    def test_multidevice_migration_approval_switch_and_revocation(self):
        from admin_panel.ops import users
        from admin_panel.ops.common import OpError
        a,b = self.create(41,"Desktop origin"),self.create(42,"Shared save")
        seen,callback = self._session_callback()
        d1,d2,d3 = b"L"*16,b"M"*16,b"N"*16
        payload = {"viewer_id":int(a),"device_id":""}
        def req(device, endpoint="tool/start_session", sid=None):
            return profile_sessions.routed(endpoint,payload,sid,callback,udid_raw=device)
        req(d1)
        profile_sessions.select(a,b)
        active = req(d1)
        first = self._wire_sid(active)
        key1,key2,key3 = (profile_sessions._wire_device(d) for d in (d1,d2,d3))
        # Simulate the exact database state of the earlier Relogin patch.
        with accounts._transaction() as conn:
            conn.execute("DELETE FROM profile_authorized_device WHERE origin=?", (a,))
            conn.execute("DELETE FROM profile_active_device WHERE origin=?", (a,))
        def inventory():
            origins=users.users_devices(a,{})["origins"]
            return {d["id"]:d for o in origins if o["origin"]==a for d in o["devices"]}
        self.assertEqual(inventory()[key1]["status"],"authorized")
        self.assertTrue(inventory()[key1]["active"])
        self.assertEqual(req(d3,"load/index",first)["data_headers"]["result_code"],201)
        self.assertNotIn(key3,inventory())  # Only start_session may request approval.
        for _ in range(3):
            self.assertEqual(req(d2,sid=first)["data_headers"]["result_code"],201)
        self.assertEqual(set(inventory()),{key1,key2})
        self.assertEqual(inventory()[key2]["status"],"pending")
        self.assertEqual(accounts._expected_wire_sid(accounts.get_account(b)["sid"]),first)
        with self.assertRaises(OpError):
            users.users_device_manage(b,{"device":key2,"action":"authorize"})
        users.users_device_manage(a,{"device":key2,"action":"authorize","name":"Laptop"})
        self.assertEqual(inventory()[key2]["name"],"Laptop")
        self.assertEqual(inventory()[key2]["status"],"authorized")
        self.assertEqual(req(d2,"load/index",first)["data_headers"]["result_code"],201)
        # Approving inactive hardware does not invalidate the current session.
        self.assertEqual(req(d1,"load/index",first)["data_headers"]["result_code"],1)
        old = accounts._expected_wire_sid(accounts.get_account(b)["sid"])
        second = req(d2)
        sid2 = self._wire_sid(second)
        self.assertEqual(second["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],b)
        self.assertTrue(inventory()[key2]["active"])
        for device, sid in ((d1,old),(d1,sid2),(d2,old)):
            self.assertEqual(req(device,"load/index",sid)["data_headers"]["result_code"],201)
        profile_sessions.select(a,a)
        # Pending selection does not reroute existing laptop session.
        current=req(d2,"load/index",sid2)
        self.assertEqual(seen[-1],b)
        desktop=req(d1)
        self.assertEqual(seen[-1],a)
        self.assertEqual(req(d2,"load/index",self._wire_sid(current))["data_headers"]["result_code"],201)
        self.assertEqual(req(d1,"load/index",self._wire_sid(desktop))["data_headers"]["result_code"],1)
        users.users_device_manage(a,{"device":key2,"action":"rename","name":"Travel laptop"})
        self.assertEqual(inventory()[key2]["name"],"Travel laptop")
        users.users_device_manage(a,{"device":key2,"action":"revoke"})
        self.assertIsNotNone(accounts.get_account(a)["sid"])
        self.assertEqual(req(d2)["data_headers"]["result_code"],201)
        users.users_device_manage(a,{"device":key1,"action":"revoke"})
        self.assertIsNone(accounts.get_account(a)["sid"])
        for _ in range(3):
            self.assertEqual(req(d1)["data_headers"]["result_code"],201)
            self.assertEqual(inventory()[key1]["status"],"revoked")
            self.assertFalse(inventory()[key1]["active"])
        self.assertEqual(inventory()[key2]["status"],"revoked")
        # Explicit reauthorization only; no automatic resurrection.
        users.users_device_manage(a,{"device":key2,"action":"authorize"})
        self.assertEqual(req(d2)["data_headers"]["result_code"],1)
        self.assertEqual(req(d1)["data_headers"]["result_code"],201)
        self.assertEqual(self._binding_hashes(a),(key1,key1))
        with region.use_region("jp"):
            self.assertFalse(profile_sessions.device_inventory()["supported"])
            with self.assertRaises(ValueError):
                profile_sessions.manage_device(a,key2,"authorize")
        self.assertEqual(inventory()[key2]["status"],"authorized")

    def test_multidevice_recovery_from_legacy_pending(self):
        a,b=self.create(43,"Legacy origin"),self.create(44,"Legacy save")
        seen,callback=self._session_callback()
        payload={"viewer_id":int(a),"device_id":"old-unrelated"}
        profile_sessions.routed("tool/start_session",payload,None,callback)
        profile_sessions.select(a,b)
        active=profile_sessions.routed("tool/start_session",payload,None,callback)
        raw=b"P"*16
        key=profile_sessions._wire_device(raw)
        empty=dict(payload,device_id="")
        denied=profile_sessions.routed("tool/start_session",empty,None,callback,udid_raw=raw)
        self.assertEqual(denied["data_headers"]["result_code"],201)
        before=next(o for o in profile_sessions.device_inventory()["origins"] if o["origin"]==a)
        self.assertTrue(before["legacy"])
        self.assertEqual(before["devices"][0]["status"],"pending")
        self.assertEqual(accounts._expected_wire_sid(accounts.get_account(b)["sid"]),self._wire_sid(active))
        profile_sessions.manage_device(a,key,"authorize","Recovered device")
        self.assertIsNone(accounts.get_account(b)["sid"])
        self.assertIsNone(accounts.get_account(a)["sid"])
        after=next(o for o in profile_sessions.device_inventory()["origins"] if o["origin"]==a)
        self.assertFalse(after["legacy"])
        self.assertEqual(after["selected"],b)
        self.assertFalse(after["devices"][0]["active"])
        self.assertEqual(profile_sessions.routed("load/index",empty,self._wire_sid(active),callback,udid_raw=raw)["data_headers"]["result_code"],201)
        self.assertEqual(profile_sessions.routed("tool/start_session",empty,None,callback,udid_raw=raw)["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],b)
        profile_sessions.release(a)
        after=next(o for o in profile_sessions.device_inventory()["origins"] if o["origin"]==a)
        self.assertFalse(after["devices"][0]["active"])
        self.assertEqual(after["devices"][0]["status"],"authorized")
        self.assertEqual(profile_sessions.routed("tool/start_session",empty,None,callback,udid_raw=raw)["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],a)

    def test_multidevice_explicit_protect_and_origin_isolation(self):
        from admin_panel.ops import users
        from admin_panel.ops.common import OpError
        a,b=self.create(45,"Unbound origin"),self.create(46,"Second origin")
        seen,callback=self._session_callback()
        raw=b"Q"*16
        for viewer in (a,b):
            profile_sessions.routed("tool/start_session",{"viewer_id":int(viewer)},None,callback,udid_raw=raw)
            self.assertIn(viewer,users.users_devices(viewer,{})["available"])
            users.users_device_protect(viewer,{})
        key=profile_sessions._wire_device(raw)
        profile_sessions.manage_device(a,key,"revoke")
        # The same fingerprint may be used for separate origins, but one
        # origin cannot change the permissions of another implicitly.
        self.assertEqual(profile_sessions.routed("tool/start_session",{"viewer_id":int(a)},None,callback,udid_raw=raw)["data_headers"]["result_code"],201)
        self.assertEqual(profile_sessions.routed("tool/start_session",{"viewer_id":int(b)},None,callback,udid_raw=raw)["data_headers"]["result_code"],1)
        self.assertEqual(seen[-1],b)
        with self.assertRaises(OpError):
            users.users_device_protect(b,{})
        with self.assertRaises(ValueError):
            profile_sessions.manage_device(a,profile_sessions._wire_device(b"R"*16),"authorize")

    def test_idle_end_reconnect_multidevice_collect_once(self):
        from app import dispatch, event_gallery, epithets
        from app.handlers import idle_single_mode as idle
        a,b=self.create(61,"Idle origin"),self.create(62,"Idle profile")
        # A simulated completed save, seeded from the regular Career start
        # model, not an actual player's capture or credentials.
        account=state.get_state(b)
        card_id=account["card_collection"][0]["card_id"]
        start={"card_id":card_id,"scenario_id":1,"rarity":3,
               "talent_level":1,"support_card_ids":[],
               "succession_trained_chara_id_1":0,"succession_trained_chara_id_2":0}
        career.handle_start({"viewer_id":b,"start_chara":start})
        account=state.get_state(b)
        ci=account[career.STATE_KEY]["data"]["chara_info"]
        start_ci=copy.deepcopy(ci)
        ci.update(turn=78,state=3,playing_state=1,skill_point=1234,fans=120000)
        account[career.STATE_KEY]["data"]["unchecked_event_array"]=[]
        account[idle.IDLE_RUN_KEY]={"simulation_complete":True,
            "simulation_active":False,"ready_at":1,"start_chara_info":start_ci,
            "account_reward_snapshot":{}}
        gallery=copy.deepcopy(account.get(event_gallery.STATE_KEY))
        state.save_state(b,account)
        d1,d2=b"S"*16,b"T"*16
        def call(device,endpoint="tool/start_session",sid=None,**args):
            return dispatch.handle_decoded(endpoint,dict(args,viewer_id=int(a)),
                                           sid,udid_raw=device)
        def ok(r):
            self.assertEqual(r["data_headers"]["result_code"],1)
            return self._wire_sid(r)
        ok(call(d1))
        profile_sessions.select(a,b)
        first=ok(call(d1))
        end=call(d1,"idle_single_mode/end",first)
        old=ok(end)
        self.assertIs(type(end["data"]["progress_log_info"]["event_gain_info"]["skill_point"]),int)
        self.assertEqual(call(d2)["data_headers"]["result_code"],201)
        profile_sessions.manage_device(a,profile_sessions._wire_device(d2),"authorize","Laptop")
        second=ok(call(d2))
        self.assertEqual(call(d1,"idle_single_mode/end",old)["data_headers"]["result_code"],201)
        again=call(d2,"idle_single_mode/end",second)
        self.assertEqual(again["data"],end["data"])
        loaded=ok(call(d2,"single_mode/load",ok(again)))
        factors=ok(call(d2,"single_mode/factor_select",loaded,current_turn=78))
        n=len(state.get_state(b)[trained_chara.ROSTER_KEY])
        finished=ok(call(d2,"single_mode/finish",factors,current_turn=78))
        saved=state.get_state(b)
        self.assertEqual(len(saved[trained_chara.ROSTER_KEY]),n+1)
        self.assertEqual(saved[trained_chara.ROSTER_KEY][-1]["nickname_id_array"],[394])
        self.assertEqual(epithets.owned_ids(saved,card_id//100),[394])
        self.assertEqual(saved.get(event_gallery.STATE_KEY),gallery)
        self.assertNotIn(idle.IDLE_RUN_KEY,saved)
        ok(call(d2,"single_mode/finish",finished,current_turn=78))
        repeated=state.get_state(b)
        self.assertEqual(len(repeated[trained_chara.ROSTER_KEY]),n+1)
        for key in ("item_list_state","piece_list_state","coin_info_state"):
            self.assertEqual(repeated.get(key),saved.get(key))
        self.assertNotIn(idle.IDLE_RUN_KEY,state.get_state(a))

    def test_region_isolation(self):
        vid = self.create(9,"Global")
        with region.use_region("jp"):
            self.assertFalse(profiles.complete(vid))
            self.assertFalse(profile_sessions.status())
            profiles.ensure(vid,"Japan")
            self.assertEqual(state.get_state(vid)["load_index"]["data"]["user_info"]["name"],"Japan")
            self.assertFalse(social.following(vid))
        self.assertEqual(state.get_state(vid)["load_index"]["data"]["user_info"]["name"],"Global")

    def test_career_rejects_nonexistent_lender(self):
        vid = self.create(10,"Invalid loan")
        resp=career.handle_start({"viewer_id":int(vid),"start_chara":{"card_id":100701,
              "scenario_id":1,"friend_support_card_info":{"viewer_id":999999999999,"support_card_id":30010}}})
        self.assertNotEqual(resp["data_headers"]["result_code"],1)
        self.assertNotIn(career.STATE_KEY,state.get_state(vid))

    def test_career_uses_owned_rental_snapshot(self):
        vid = self.create(11, "Rental")
        profiles.prepare(vid)
        st = state.get_state(vid)
        loan = profiles.loan_cards(vid)[0]
        veteran = profiles.veterans(vid)[0]
        own = next(r["trained_chara_id"] for r in st["legacy_roster"] if r["trained_chara_id"] != veteran["trained_chara_id"])
        start = {"card_id": st["card_collection"][0]["card_id"], "scenario_id": 1,
                 "support_card_ids": [c["support_card_id"] for c in st["support_card_collection"][:5]],
                 "friend_support_card_info": {"viewer_id": loan["viewer_id"], "support_card_id": loan["support_card_id"]},
                 "succession_trained_chara_id_1": own, "succession_trained_chara_id_2": veteran["trained_chara_id"],
                 "rental_succession_trained_chara": {"viewer_id": veteran["viewer_id"], "trained_chara_id": veteran["trained_chara_id"]}}
        response = career.handle_start({"viewer_id": int(vid), "start_chara": start})
        self.assertEqual(response["data_headers"]["result_code"], 1)
        self.assertEqual(state.get_state(vid)["career_rented_veteran"]["viewer_id"], veteran["viewer_id"])
        self.assertFalse(any(r["viewer_id"] == veteran["viewer_id"] for r in state.get_state(vid)["legacy_roster"]))
        career.clear_active_career(vid)
        self.assertNotIn("career_rented_veteran", state.get_state(vid))



if __name__ == "__main__":
    unittest.main()
