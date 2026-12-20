"""Regression tests for local economic and social integrity."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import social, region, player_profiles
from app.handlers import circles, friends, shop, limited_shop, collection, trained_chara, missions


class ShopIntegrity(unittest.TestCase):
    def test_invalid_spends_do_not_create_currency(self):
        st = {"coin_info_state": {"coin": 20, "fcoin": 50}}
        for spend in (shop.spend_carats, shop.spend_paid_carats):
            for bad in (-1, True, 1.5, "1"):
                before = copy.deepcopy(st)
                self.assertIsNone(spend(st, bad))
                self.assertEqual(st, before)
        self.assertFalse(shop._pay(st, {"pay_item_category": 1, "pay_item_id": 59}, -10))
        self.assertEqual(shop.spend_carats(st, 60), {"coin": 10, "fcoin": 0})

    def test_invalid_purchase_quantities(self):
        with patch.object(shop.state_store, "get_state", return_value={}), \
                patch.object(shop, "_buy") as buy, patch.object(shop.state_store, "save_state") as save:
            for count in (0, -1, True, 1.5, "bad"):
                self.assertNotEqual(shop.handle_exchange({"viewer_id": 1, "exchange_id": 10,
                    "count": count})["data_headers"]["result_code"], 1)
                self.assertNotEqual(shop.handle_exchange_multi({"viewer_id": 1,
                    "exchange_item_info_array": [{"exchange_id": 10, "count": count}]}
                    )["data_headers"]["result_code"], 1)
            buy.assert_not_called()
            save.assert_not_called()

    def test_actual_grant_at_inventory_cap(self):
        st = {"item_list_state": [{"item_id": 59, "number": 98}]}
        row = {"change_item_category": 0, "change_item_id": 59,
               "change_item_num": 10, "additional_piece_num": 0}
        summary = shop._empty_summary()
        with patch.object(shop, "_item_limit", return_value=100):
            shop._grant(st, row, 1, summary)
        self.assertEqual(shop.item_count(st, 59), 100)
        self.assertEqual(summary["add_item_list"], [{"item_id": 59, "number": 2}])

    def test_trainee_receipt_uses_persisted_rarity(self):
        row = {"change_item_category": shop._CARD_CATEGORY, "change_item_id": 100101,
               "change_item_num": 1, "additional_piece_num": 0}
        summary = shop._empty_summary()
        st = {}
        with patch.object(shop.master_data, "query_one", side_effect=[{"r": 1}, {"chara_id": 1001}]):
            shop._grant(st, row, 1, summary)
        self.assertEqual(st[collection.CARD_LIST_KEY][0]["rarity"], 1)
        self.assertEqual(summary["add_card_list"][0]["rarity"], 1)

    def test_daily_sale_cannot_use_ordinary_route(self):
        row = shop._row(10220)
        self.assertIsNotNone(row)
        self.assertEqual(row["item_exchange_top_id"], 9000)
        st = {}
        with patch.object(shop, "_pay") as pay:
            self.assertFalse(shop._buy(st, 10220, 1, shop._empty_summary()))
            pay.assert_not_called()
        self.assertEqual(st, {})

    def test_daily_sale_success_once_per_open_and_mission(self):
        row = shop._row(10220)
        st = {"item_list_state": [{"item_id": row["pay_item_id"], "number": 999999}]}
        stock = {"goods": [{"open_count": 1, "item_exchange_id": 10220, "exchange_count": 0}]}
        with patch.object(limited_shop, "_campaign", return_value={"id": 1}), \
                patch.object(limited_shop, "_state", return_value=stock):
            self.assertTrue(limited_shop.buy(st, 10220, 1, 1, shop._empty_summary()))
            self.assertFalse(limited_shop.buy(st, 10220, 1, 1, shop._empty_summary()))
        self.assertEqual(st["daily_sale_purchase_count"], 1)
        self.assertEqual(missions._exec_count_for(1, st, {"condition_type": 600037, "condition_value_1": 0}), 1)


class ClubIntegrity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "jp").mkdir()
        for p in (patch.object(region, "_DATA_ROOT", root), patch.object(social, "_conns", {})):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: [c.close() for c in social._conns.values()])
        self.a = social.open_request(7, 11, 59)["request_id"]
        self.b = social.open_request(7, 12, 59)["request_id"]
        self.st = {"item_list_state": [{"item_id": 59, "number": 5}]}
        for p in (patch.object(circles, "_my_circle", return_value=({"circle_id": 7}, None)),
                  patch.object(circles.state_store, "get_state", return_value=self.st),
                  patch.object(circles.state_store, "save_state"),
                  patch.object(shop, "_item_limit", return_value=None)):
            p.start(); self.addCleanup(p.stop)

    def test_batch_total_duplicate_self_and_valid(self):
        for ids, donor in (([self.a, self.b], 13), ([self.a, self.a], 13), ([self.a], 11)):
            result = circles._donate(donor, ids, [{"item_id": 59, "number": 3}])
            self.assertNotEqual(result["data_headers"]["result_code"], 1)
            self.assertEqual(shop.item_count(self.st, 59), 5)
            self.assertEqual(social.donations_for_circle(7), [])
        with patch.object(social, "add_circle_point", return_value=20):
            result = circles._donate(13, [self.a,self.b], [{"item_id": 59, "number": 2}])
        self.assertEqual(result["data_headers"]["result_code"], 1)
        self.assertEqual(shop.item_count(self.st, 59), 1)
        self.assertEqual(sum(d["item_num"] for d in social.donations_for_circle(7)), 4)

    def test_replace_preserves_unclaimed_and_collect_is_idempotent(self):
        self.assertIsNotNone(social.add_donations(7, 13, [(self.a, 59, 2)]))
        new = social.open_request(7, 11, 60)["request_id"]
        self.assertIsNone(social.add_donations(7, 13, [(self.a, 59, 2)]))
        self.assertEqual(sum(d["item_num"] for d in social.collect_requests(11)), 2)
        self.assertEqual(social.collect_requests(11), [])
        self.assertEqual(social.request_row(new)["received"], 0)

    def test_receive_reports_only_actual_inventory_gain(self):
        self.st["item_list_state"][0]["number"] = 9
        self.assertIsNotNone(social.add_donations(7, 13, [(self.a, 59, 3)]))
        with patch.object(shop, "_item_limit", return_value=10):
            result = circles.handle_receive({"viewer_id": 11})
        self.assertEqual(shop.item_count(self.st, 59), 10)
        self.assertEqual(result["data"]["reward_summary_info"]["item_data_array"],
                         [{"item_id": 59, "number": 1}])
        self.assertEqual(social.collect_requests(11), [])

    def test_region_separation(self):
        token = region.CURRENT_REGION.set("jp")
        try:
            self.assertIsNone(social.request_row(self.a))
            self.assertEqual(social.donations_for_circle(7), [])
        finally:
            region.CURRENT_REGION.reset(token)


class FriendIntegrity(unittest.TestCase):
    def test_live_view_clears_stale_owned_ids(self):
        st = {collection.SUPPORT_CARD_KEY: [{"support_card_id": 5}],
              trained_chara.ROSTER_KEY: [{"trained_chara_id": 9}]}
        card = {"support_card_id": 4, "user_support_card": {"support_card_id": 4},
                "partner_chara_id": 8, "user_trained_chara": {"trained_chara_id": 8},
                "support_card_id_array": [4,5,0], "partner_chara_id_array": [8,9]}
        with patch.object(player_profiles, "complete", return_value=True), \
                patch.object(player_profiles.state, "get_state", return_value=st), \
                patch.object(player_profiles.directory, "build_card", return_value=card):
            result = friends._live_cards(["123"])["123"]
        self.assertEqual(result["support_card_id"], 0)
        self.assertEqual(result["partner_chara_id"], 0)
        self.assertNotIn("user_support_card", result)
        self.assertNotIn("user_trained_chara", result)
        self.assertEqual(result["support_card_id_array"], [0,5,0])
        self.assertEqual(result["partner_chara_id_array"], [0,9])


if __name__ == "__main__":
    unittest.main()
