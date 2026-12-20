"""Regression tests for the supplied Global master and new Events controls."""
import copy
import sqlite3
import tempfile
from pathlib import Path
import hashlib
import unittest
from unittest.mock import patch

from app import master_data as M, special_events as S, config, custom_support as C
from app.handlers import login_bonus as L, shop
from admin_panel.ops import events

NOW = 1797595200  # 2026-12-18, during second-anniversary shop
STOCK = M.get_connection


class SpecialEventTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        STOCK().backup(self.db)

    def tearDown(self):
        self.db.close()

    def cfg(self, **kw):
        return {"special_events": kw}

    def active_anniv(self):
        return [r[0] for r in self.db.execute(
            "SELECT id FROM item_exchange_top WHERE is_anniv_shop_top<>0 AND start_date<=? AND end_date>=?",
            (NOW, NOW))]

    def test_switch_anniversary_is_exclusive_and_all_products_open(self):
        self.assertEqual(self.active_anniv(), [12005])
        normal_before = list(self.db.execute("SELECT * FROM item_exchange_top WHERE is_anniv_shop_top=0"))
        p = S.policy(self.cfg(anniversary_id=12000, anniversary_start=NOW))
        S.apply(self.db, p)
        self.assertEqual(self.active_anniv(), [12000])
        current = self.db.execute(
            "SELECT COUNT(*) FROM item_exchange WHERE item_exchange_top_id=12000 AND start_date<=? AND end_date>=?",
            (NOW,NOW)).fetchone()[0]
        self.assertEqual(current, 11)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM item_exchange WHERE item_exchange_top_id=12005 AND end_date>=?",(NOW,)).fetchone()[0],0)
        self.assertEqual(normal_before,list(self.db.execute("SELECT * FROM item_exchange_top WHERE is_anniv_shop_top=0")))
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_disable_and_automatic(self):
        S.apply(self.db,S.policy({}))
        self.assertEqual(self.active_anniv(),[12005])
        S.apply(self.db,S.policy(self.cfg(anniversary_disabled=True)))
        self.assertEqual(self.active_anniv(),[])

    def test_overwrite_disables_only_anniv_and_temporal_login_without_selection(self):
        normal = list(self.db.execute("SELECT * FROM login_bonus_data WHERE type IN (1,2,5) ORDER BY id"))
        S.apply(self.db,S.policy({}),True)
        self.assertEqual(self.active_anniv(),[])
        self.assertEqual(normal,list(self.db.execute("SELECT * FROM login_bonus_data WHERE type IN (1,2,5) ORDER BY id")))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM login_bonus_data WHERE type IN (3,4) AND end_date<>?",(S._EXPIRED[1],)).fetchone()[0],0)

    def test_server_blocks_expired_shop_even_with_stock_client(self):
        selected = self.cfg(anniversary_id=12000,anniversary_start=NOW)
        first = STOCK().execute("SELECT id FROM item_exchange WHERE item_exchange_top_id=12000 LIMIT 1").fetchone()[0]
        second = STOCK().execute("SELECT id FROM item_exchange WHERE item_exchange_top_id=12005 LIMIT 1").fetchone()[0]
        self.assertTrue(S.can_buy_anniversary(STOCK(),first,selected,NOW))
        self.assertFalse(S.can_buy_anniversary(STOCK(),second,selected,NOW))
        self.assertFalse(S.can_buy_anniversary(STOCK(),second,self.cfg(anniversary_disabled=True),NOW))
        self.assertTrue(S.can_buy_anniversary(STOCK(),second,{},NOW))
        full = {"unrelated": "keep"}
        with patch.object(config,"load",return_value=selected), patch.object(shop.patch,"_servertime",return_value=NOW), patch.object(shop,"_pay") as pay:
            self.assertFalse(shop._buy(full,second,1,shop._empty_summary()))
            pay.assert_not_called()
        self.assertEqual(full,{"unrelated":"keep"})

    def test_login_types_disabled_and_historical_group_keeps_step_offsets(self):
        rows=S.login_rows(STOCK())
        p=S.policy(self.cfg(login_id=30048,login_start=NOW,login_disabled_types=[1,2,5]))
        windows=S.login_windows(rows,p,False)
        self.assertEqual({i for i,w in windows.items() if w is not None},{30048,30049,30050})
        self.assertEqual(S.parse_date(windows[30048][0]),NOW)
        original={r["id"]:r for r in rows}
        self.assertEqual(S.parse_date(windows[30050][0])-S.parse_date(windows[30048][0]),
                         S.parse_date(original[30050]["start_date"])-S.parse_date(original[30048]["start_date"]))
        S.apply(self.db,p)
        self.assertEqual(tuple(self.db.execute("SELECT start_date,end_date FROM login_bonus_data WHERE id=30048").fetchone()),windows[30048])
        self.assertEqual(tuple(self.db.execute("SELECT start_date,end_date FROM login_bonus_data WHERE id=30089").fetchone()),S._EXPIRED)

    def test_disabled_type_wins_over_selected(self):
        p=S.policy(self.cfg(login_id=30048,login_start=NOW,login_disabled_types=[4]))
        self.assertIsNone(S.login_windows(S.login_rows(STOCK()),p,True)[30048])

    def test_login_no_grants_keeps_login_day_and_campaign_progress(self):
        full={L.LOGIN_BONUS_STATE_KEY:{"campaigns":{"11001":{"total_count":3,"last_claim_day":4}}},
              "unrelated": "keep"}
        before=copy.deepcopy(full[L.LOGIN_BONUS_STATE_KEY])
        cfg=self.cfg(login_disabled_types=[1,2,3,4,5])
        with patch.object(config,"load",return_value=cfg), patch.object(L.patch,"_servertime",return_value=NOW), \
             patch.object(L.daily_races,"_served_day",return_value=5), \
             patch.object(L.state_store,"get_state",return_value=full), \
             patch.object(L.state_store,"save_state") as save, \
             patch("app.handlers.campaign_walking.add_gauge") as gauge, \
             patch.object(L,"_grant_day") as grant:
            self.assertEqual(L.apply_and_report(123),[])
            self.assertEqual(full[L.LOGIN_DAYS_KEY]["days"],[5])
            self.assertTrue(L.logged_in_today(full))
            self.assertEqual(full[L.LOGIN_BONUS_STATE_KEY],before)
            grant.assert_not_called()
            save.assert_called_once()
            gauge.assert_called_once()
            self.assertEqual(L.apply_and_report(123),[])
            gauge.assert_called_once()

    def test_enabled_login_resumes_only_today(self):
        full={L.LOGIN_BONUS_STATE_KEY:{"campaigns":{"11001":{"total_count":3,"last_claim_day":4}}},
              L.LOGIN_DAYS_KEY:{"days":[4,5,6]}}
        row=next(r for r in S.login_rows(STOCK()) if r["id"]==11001)
        with patch.object(L,"_active_campaigns",return_value=[row]), patch.object(L.daily_races,"_served_day",return_value=7), \
             patch.object(L.state_store,"get_state",return_value=full), patch.object(L.state_store,"save_state"), \
             patch("app.handlers.campaign_walking.add_gauge"),patch.object(L,"_grant_day") as grant:
            self.assertEqual(L.apply_and_report(123),[{"login_bonus_id":11001,"total_count":4}])
            grant.assert_called_once_with(123,11001,4)
            self.assertEqual(L.apply_and_report(123),[])

    def test_panel_validation_and_keep_anchor(self):
        cat=events._special_catalog()
        self.assertEqual({r["id"] for r in cat["anniversary"]},{12000,12003,12005})
        group=next(r for r in cat["login"] if r["id"]==30048)
        self.assertEqual(group["steps"],3)
        with patch("app.patch._servertime",return_value=NOW):
            p=events._special_settings({"anniversary_id":12000,"login_id":30048,"login_disabled_types":[1]}, {}, cat)
        with patch("app.patch._servertime",return_value=NOW+86400):
            self.assertEqual(events._special_settings({"anniversary_id":12000,"login_id":30048,"login_disabled_types":[1]}, {"special_events":p},cat),p)
        with self.assertRaises(events.OpError):
            events._special_settings({"anniversary_id":9000},{},cat)
        with self.assertRaises(events.OpError):
            events._special_settings({"login_disabled_types":[9]},{},cat)

    def test_panel_publishes_and_restores_private_master_without_mutating_source(self):
        before=hashlib.sha256(Path(M.MASTER_MDB_PATH).read_bytes()).digest()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            cfgpath=root/"client_config.json"
            cfgpath.write_text("{}",encoding="utf-8")
            with patch.object(C,"root",return_value=root/"packs_root"), \
                 patch.object(config,"CONFIG_PATH",str(cfgpath)), \
                 patch.object(config,"_cache",{"mtime":None,"data":{}}), \
                 patch("app.patch._servertime",return_value=NOW):
                args={"selected":{"limited":3},"force":{"limited":True},"overwrite_all":True,
                      "special":{"anniversary_id":12000,"anniversary_disabled":False,
                                 "login_id":30048,"login_disabled_types":[1,2]}}
                for ident in (12000,12003,None):
                    args["special"]["anniversary_id"]=ident
                    args["special"]["anniversary_disabled"] = ident is None
                    result=events.save_events(None,args)
                    manifest=C.manifest()
                    self.assertEqual(result["private_master"]["digest"],manifest["digest"])
                    conn=sqlite3.connect(C.root()/"packs"/manifest["digest"]/"master.mdb")
                    try:
                        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0],"ok")
                        active=[r[0] for r in conn.execute(
                            "SELECT id FROM item_exchange_top WHERE is_anniv_shop_top<>0 AND start_date<=? AND end_date>=?",(NOW,NOW))]
                        self.assertEqual(active,[ident] if ident else [])
                        self.assertEqual(conn.execute("SELECT COUNT(*) FROM limited_exchange WHERE start_date<=? AND end_date>=?",(NOW,NOW)).fetchone()[0],1)
                    finally:
                        conn.close()
                args["overwrite_all"]=False
                args["special"]={"anniversary_id":None,"anniversary_disabled":False,"login_id":None,"login_disabled_types":[]}
                events.save_events(None,args)
                manifest=C.manifest()
                conn=sqlite3.connect(C.root()/"packs"/manifest["digest"]/"master.mdb")
                try:
                    self.assertEqual(conn.execute("SELECT start_date FROM item_exchange_top WHERE id=12005").fetchone()[0],1795298400)
                    self.assertEqual(conn.execute("SELECT start_date FROM login_bonus_data WHERE id=30048").fetchone()[0],"2026/10/07 22:00:00")
                finally:
                    conn.close()
        self.assertEqual(hashlib.sha256(Path(M.MASTER_MDB_PATH).read_bytes()).digest(),before)


if __name__=="__main__":
    unittest.main()
