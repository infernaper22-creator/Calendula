import random
import sqlite3
from contextlib import closing
import unittest
from unittest.mock import patch
from app import career_campaigns as C, custom_support as S, master_data as M, config
from app.handlers import single_mode_team as smt, stamina
from admin_panel.ops import events

class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {"misc_campaign_force":True,"event_overwrite_all":True,"misc_campaign_ids":[]}
        self.p = patch.object(config,"get",side_effect=lambda k,d=None:self.cfg.get(k,d))
        self.p.start()
        self.addCleanup(self.p.stop)
        self.clock=patch.object(C.patch,"_servertime",return_value=1797595200)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_audit_catalogue_all_race_sets_and_modes(self):
        catalog=events._catalog()["misc"]
        exposed={i for card in catalog for i in card["legacy_ids"]}
        expected={r["campaign_id"] for r in M.query("SELECT campaign_id FROM campaign_data WHERE target_type=1 AND effect_type_1 IN (3,5,7,9,12)")}
        self.assertTrue(expected <= exposed, expected-exposed)
        # Campaign IDs grow on master updates; compare the catalogue to the
        # actual historical rows and stable race-program IDs, not an old count.
        star_ids = {r["campaign_id"] for r in M.query(
            "SELECT campaign_id FROM campaign_data WHERE effect_type_1=9 AND target_type=1")}
        star = next(card for card in catalog if card["id"] == 9)
        self.assertEqual(set(star["legacy_ids"]), star_ids)
        self.assertEqual(star["historical_count"], len(star_ids))
        race_ids = {r["race_program_id"] for r in M.query(
            "SELECT DISTINCT a.race_program_id FROM campaign_single_race_add_data a "
            "JOIN campaign_data c ON c.effect_value_1=a.race_additional_id "
            "JOIN single_mode_program p ON p.id=a.race_program_id "
            "WHERE c.effect_type_1=9 AND c.target_type=1")}
        ids = [row["id"] for row in star["options"]]
        self.assertEqual(set(ids), race_ids)
        self.assertEqual(len(ids), len(set(ids)))

    def test_overwrite_all_scoped(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        M.get_connection().backup(db)
        unrelated=db.execute("SELECT campaign_id,start_time,end_time FROM campaign_data WHERE effect_type_1=8").fetchall()
        S._apply_event_window_overrides(db,[{"kind":"campaign","id":286,"start_date":"2026-12-18","end_date":"2026-12-25"}],True)
        self.assertEqual(db.execute("SELECT end_time FROM campaign_data WHERE campaign_id=288").fetchone()[0],2)
        self.assertGreater(db.execute("SELECT end_time FROM campaign_data WHERE campaign_id=286").fetchone()[0],2)
        self.assertEqual(db.execute("SELECT MAX(end_time) FROM campaign_data WHERE effect_type_1=9").fetchone()[0],2)
        self.assertEqual(db.execute("SELECT campaign_id,start_time,end_time FROM campaign_data WHERE effect_type_1=8").fetchall(),unrelated)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_raffle_scope_and_rate(self):
        self.cfg["misc_campaign_ids"]=[286]
        weights=C.raffle_weights(smt._RAFFLE_PRIZES,1)
        self.assertAlmostEqual(sum(x[1] for x in weights),100)
        self.assertEqual(dict((i,w) for i,w,_ in weights)[1],10)
        self.assertEqual(C.raffle_weights(smt._RAFFLE_PRIZES,2),list(smt._RAFFLE_PRIZES))

    def test_daily_retry_and_reset(self):
        self.cfg["misc_campaign_ids"]=[191]
        acc={}
        self.assertEqual(smt._continue_counts(acc,{})["available_free_continue_num"],3)
        for n in range(3): C.consume_free(acc,{})
        self.assertEqual(smt._continue_counts(acc,{})["available_free_continue_num"],0)
        self.clock.stop()
        with patch.object(C.patch,"_servertime",return_value=1797595200+86400):
            self.assertEqual(smt._continue_counts(acc,{})["available_free_continue_num"],3)

    def test_race_reward_daily_and_account_scope(self):
        self.cfg["misc_campaign_ids"]=[97]
        a={}
        rng=random.Random(1)
        result=C.race_rewards(a,623,1,1,rng)
        self.assertEqual({i["item_id"] for i in result},{104001})
        self.assertIn(sum(i["item_num"] for i in result),(6,7))
        self.assertEqual(C.race_rewards(a,623,1,1,rng),[])
        self.assertEqual(C.race_rewards(a,624,1,1,rng),[])
        self.assertEqual(sum(r["item_num"] for r in C.race_rewards({},623,2,1,rng)),5)

    def test_race_credit_idempotent(self):
        self.cfg["misc_campaign_ids"]=[97]
        account={}
        ctx={"campaign_race_items":C.race_rewards(account,623,1,1,random.Random(1))}
        first=smt._credit_race_reward(account,ctx)
        self.assertTrue(first["add_item_list"])
        self.assertEqual(smt._credit_race_reward(account,ctx),first)
        self.assertEqual(len(account["item_list_state"]),1)

    def test_tp_and_bond(self):
        self.cfg.update(misc_campaign_ids=[254,257],career_tp_cost=30)
        self.assertEqual(stamina.career_tp_cost({"scenario_id":1},1797595200),15)
        self.assertEqual(stamina.career_tp_cost({"scenario_id":2},1797595200),30)
        self.assertEqual(C.bond_points(16,1),24)

    def test_mode_master_stats_and_retry(self):
        self.cfg["misc_campaign_ids"]=[62]
        start={"scenario_id":1,"selected_difficulty_info":{"difficulty_id":1001,"difficulty":405}}
        self.assertTrue(C.validate_difficulty(start))
        runners=[{"speed":100,"power":200,"motivation":3}]
        C.apply_difficulty(runners,start)
        self.assertEqual(runners,[{"speed":113,"power":226,"motivation":5}])
        self.assertTrue(C.retry_disabled(start))
        self.cfg["misc_campaign_ids"]=[]
        self.assertFalse(C.validate_difficulty(start))

class PanelPublishTests(unittest.TestCase):
    def test_select_all_43_races_and_other_families(self):
        import hashlib
        import tempfile
        from pathlib import Path
        before=hashlib.sha256(Path(M.MASTER_MDB_PATH).read_bytes()).digest()
        race_ids={r["campaign_id"] for r in M.query("SELECT campaign_id FROM campaign_data WHERE effect_type_1=9")}
        catalogue=events._catalog()["misc"]
        stars=next(c for c in catalogue if c["id"]==9)
        self.assertEqual(len(stars["options"]),38)
        self.assertEqual(set(stars["legacy_ids"]),race_ids)
        cards=[3,5,7,9,12]
        options={"race_ids":[r["id"] for r in stars["options"]],"reward_multiplier":2}
        _,_,selected=events._resolve_misc(catalogue,cards,options)
        self.assertEqual(len(selected),42)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            cfg=root/"config.json"
            cfg.write_text("{}",encoding="utf-8")
            with patch.object(S,"root",return_value=root/"packs_root"), patch.object(config,"CONFIG_PATH",str(cfg)), patch.object(config,"_cache",{"mtime":None,"data":{}}), patch.object(C.patch,"_servertime",return_value=1797595200):
                result=events.save_events(None,{"selected":{"misc":cards},"misc_options":options,"misc_manual":True,"force":{"misc":True},"overwrite_all":True})
                pack=S.root()/"packs"/result["private_master"]["digest"]/"master.mdb"
                with closing(sqlite3.connect(pack.as_uri() + "?mode=ro", uri=True)) as db:
                    got={r[0] for r in db.execute("SELECT campaign_id FROM campaign_data WHERE effect_type_1 IN (3,5,7,9,12) AND start_time<=? AND end_time>=?",(1797595200,1797595200))}
                    self.assertEqual(got,set(selected))
                    self.assertTrue(all(r[0]>=2145830399 for r in db.execute("SELECT end_time FROM campaign_data WHERE campaign_id IN ("+",".join("?"*len(selected))+")", selected)))
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
        self.assertEqual(hashlib.sha256(Path(M.MASTER_MDB_PATH).read_bytes()).digest(),before)

class GroupedCampaignTests(unittest.TestCase):
    def setUp(self):
        self.catalog=events._catalog()
        self.cards=self.catalog["misc"]

    def test_grouped_options_and_global_rows(self):
        self.assertEqual(len(self.cards),11)
        _,_,ids=events._resolve_misc(self.cards,[1,4,7,11],{"reward_multiplier":2,"race_ids":[]})
        self.assertEqual(set(ids),{273,275,123,322,323})
        _,_,ids=events._resolve_misc(self.cards,[1],{"reward_multiplier":3,"race_ids":[]})
        self.assertEqual(ids,[253])
        with self.assertRaises(events.OpError):
            events._resolve_misc(self.cards,[3,1003],{})
        with self.assertRaises(events.OpError):
            events._resolve_misc(self.cards,[9],{"race_ids":[]})

    def test_migrate_old_campaigns_and_preferences(self):
        snap=events._event_snapshot({"misc_campaign_force":True,"misc_campaign_ids":[286,288,253,97,260,61]},self.catalog)
        self.assertEqual(set(snap["selected"]["misc"]),{1,3,7,9})
        self.assertEqual(snap["misc_options"],{"reward_multiplier":3,"race_ids":[623]})
        self.assertTrue(snap["misc_manual"])
        _,_,ids=events._resolve_misc(self.cards,snap["selected"]["misc"],snap["misc_options"])
        self.assertEqual(set(ids),{253,63,123,260})
        snap=events._event_snapshot({"misc_campaign_manual":True,"misc_campaign_options":{"race_ids":[623],"reward_multiplier":3}},self.catalog)
        self.assertEqual(snap["selected"]["misc"],[])
        self.assertEqual(snap["misc_options"],{"race_ids":[623],"reward_multiplier":3})

    def test_all_off_manual_does_not_change_other_events(self):
        with patch.object(config,"get",side_effect=lambda k,d=None:{"misc_campaign_manual":True}.get(k,d)):
            self.assertEqual(C.rows(11,1,now=1797595200),[])
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        M.get_connection().backup(db)
        story=db.execute("SELECT story_event_id,start_date,end_date FROM story_event_data").fetchall()
        S._apply_event_window_overrides(db,[],False,True)
        self.assertEqual(db.execute("SELECT MAX(end_time) FROM campaign_data WHERE effect_type_1=9").fetchone()[0],2)
        self.assertEqual(db.execute("SELECT story_event_id,start_date,end_date FROM story_event_data").fetchall(),story)

    def test_duplicate_race_claim_same_day(self):
        cfg={"misc_campaign_force":True,"misc_campaign_ids":[97]}
        with patch.object(config,"get",side_effect=lambda k,d=None:cfg.get(k,d)),patch.object(C.patch,"_servertime",return_value=1797595200):
            a={}
            self.assertTrue(C.race_rewards(a,623,1,1,random.Random(1)))
            # Simulate the old ledger format without the new program key.
            C.ledger(a)["race_claims"].pop("program:623")
            cfg["misc_campaign_ids"]=[260]
            self.assertEqual(C.race_rewards(a,623,1,1,random.Random(1)),[])
            cfg["misc_campaign_ids"]=[97,260]
            both=C.race_rewards({},623,1,1,random.Random(1))
            self.assertIn(sum(i["item_num"] for i in both),(6,7))
