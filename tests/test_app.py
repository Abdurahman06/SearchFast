"""Клиентская часть и API для неё: проверка initData, тексты бота, подписки, методы API.

API-тесты используют отдельную базу searchfast_apptest на демо-прайсах и работают без нейросети
(SF_DENSE=0), поэтому идут несколько секунд. Пропускаются без пакетов .venv.
"""

import json
import os
import time
import unittest
from pathlib import Path

from searchfast.app_store import event_text
from searchfast.bot import texts
from searchfast.tgauth import AuthError, bot_secret, sign_init_data, validate_init_data

TOKEN = "123456:TEST-token"
DEMO = Path(__file__).resolve().parent.parent / "data" / "demo"


def init_data(uid=42, auth_date=None, token=TOKEN):
    return sign_init_data({"auth_date": str(int(auth_date or time.time())), "query_id": "AAH",
                           "user": json.dumps({"id": uid, "first_name": "Иван", "username": "ivan"},
                                              ensure_ascii=False)}, token)


class InitDataTest(unittest.TestCase):
    def test_valid(self):
        u = validate_init_data(init_data(), TOKEN)
        self.assertEqual((u.id, u.first_name, u.username), (42, "Иван", "ivan"))

    def test_same_as_aiogram(self):
        try:
            from aiogram.utils.web_app import check_webapp_signature
        except ImportError:
            self.skipTest("aiogram не установлен")
        self.assertTrue(check_webapp_signature(TOKEN, init_data()))

    def test_other_token(self):
        with self.assertRaises(AuthError):
            validate_init_data(init_data(token="999:other"), TOKEN)

    def test_tampered_user(self):
        data = init_data().replace("42", "43")
        with self.assertRaises(AuthError):
            validate_init_data(data, TOKEN)

    def test_expired(self):
        with self.assertRaises(AuthError):
            validate_init_data(init_data(auth_date=time.time() - 3 * 86400), TOKEN)

    def test_no_token_on_server(self):
        with self.assertRaises(AuthError):
            validate_init_data(init_data(), "")

    def test_bot_secret_is_not_token(self):
        self.assertNotIn(TOKEN, bot_secret(TOKEN))


class NotificationTextTest(unittest.TestCase):
    def test_price_drop(self):
        t = event_text("price_drop", "SG105", 1500, "in_stock", 1290, "in_stock", "КомТек", None)
        self.assertIn("1 500 ₽ → 1 290 ₽", t)

    def test_drop_above_target_is_silent(self):
        self.assertIsNone(event_text("price_drop", "SG105", 1500, "in_stock", 1400, "in_stock", "КомТек", 1300))

    def test_back_in_stock(self):
        t = event_text("in_stock", "SG105", None, None, 1290, "in_stock", "КСК", None)
        self.assertIn("Появился в наличии", t)

    def test_no_change(self):
        self.assertIsNone(event_text("any_change", "SG105", 1290, "in_stock", 1290, "in_stock", "КСК", None))

    def test_price_rise_only_for_any_change(self):
        self.assertIsNone(event_text("price_drop", "x", 1000, "in_stock", 1200, "in_stock", "А", None))
        self.assertIn("выросла", event_text("any_change", "x", 1000, "in_stock", 1200, "in_stock", "А", None))


class BotTextsTest(unittest.TestCase):
    def test_out_of_domain(self):
        d = {"understood": {"out_of_domain": True}, "hits": []}
        self.assertIn("ничего нет", texts.search_results(d))

    def test_results_escape_html(self):
        d = {"understood": {"category_ru": "Коммутаторы", "constraints": [{"name": "Порты", "value": "8"}]},
             "hits": [{"id": 1, "title": "Switch <8p>", "brand": None, "exact_sku": True,
                       "best": {"price": 1290.0, "supplier": "КСК", "stock": "в наличии"}}]}
        t = texts.search_results(d)
        self.assertIn("Switch &lt;8p&gt;", t)
        self.assertIn("1 290 ₽", t)
        self.assertIn("точное совпадение", t)

    def test_brand_not_duplicated(self):
        self.assertEqual(texts._name({"title": "TP-Link LS1008", "brand": "TP-Link"}), "TP-Link LS1008")
        self.assertEqual(texts._name({"title": "LS1008", "brand": "TP-Link"}), "TP-Link LS1008")


try:
    from fastapi.testclient import TestClient
    import psycopg  # noqa: F401
    HAVE_API = True
except (ImportError, RuntimeError):
    HAVE_API = False


@unittest.skipUnless(HAVE_API, "нет fastapi/psycopg — запустите из .venv")
class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.update(SF_DB="searchfast_apptest", SF_DENSE="0", SF_DEV_AUTH="1", SF_BOT_TOKEN=TOKEN)
        from searchfast import demo_api
        from searchfast.db import connect, init_db, load_feed_config, sync_feed
        demo_api._state.clear()
        with connect("searchfast_apptest") as conn:
            init_db(conn, reset=True)
            feeds, tiers = load_feed_config(DEMO / "feeds.json")
            for f in feeds:
                sync_feed(conn, f, tiers)
        from searchfast.web import app
        cls.c = TestClient(app)
        cls.sfp = cls.c.get("/api/search", params={"q": "ABR-SFP-LX20"}).json()["hits"][0]["id"]

    @classmethod
    def tearDownClass(cls):
        from searchfast import demo_api
        if demo_api._state.get("conn"):
            demo_api._state["conn"].close()
        demo_api._state.clear()

    def tma(self, uid=7):
        return {"Authorization": "tma " + init_data(uid)}

    def test_product_card(self):
        p = self.c.get(f"/api/products/{self.sfp}").json()
        self.assertEqual(p["mpn"], "ABR-SFP-LX20")
        self.assertTrue(any(s["evidence"] for s in p["specs"]), "у характеристик должны быть цитаты")
        self.assertTrue(p["supplier_titles"])
        self.assertEqual(self.c.get("/api/products/999999").status_code, 404)

    def test_compare_topsis(self):
        ids = [h["id"] for h in self.c.get("/api/search", params={"q": "SFP 1310 20км", "k": 4}).json()["hits"]]
        d = self.c.post("/api/compare", json={"ids": ids[:3]}).json()
        ranked = [r for r in d["rows"]]
        self.assertTrue(ranked)
        self.assertEqual([r["rank"] for r in ranked], list(range(1, len(ranked) + 1)))
        self.assertEqual(len(ranked[0]["values"]), len(d["criteria"]))
        cheap = self.c.post("/api/compare", json={"ids": ids[:3], "weights": {
            "price": 1, "tech": 0, "brand_tier": 0, "warranty": 0, "lead_time": 0}}).json()["rows"]
        prices = [r["offer"]["price"] for r in cheap]
        self.assertEqual(prices, sorted(prices), "при весе только на цену порядок — по цене")

    def test_personal_requires_auth(self):
        self.assertEqual(self.c.get("/api/me").status_code, 401)
        self.assertEqual(self.c.get("/api/me", headers={"Authorization": "tma hash=bad"}).status_code, 401)
        self.assertEqual(self.c.get("/api/notifications/pending", headers=self.tma()).status_code, 401)

    def test_compare_list_and_subscription_flow(self):
        h = self.tma(uid=1001)
        hits = self.c.get("/api/search", params={"q": "SFP 1310", "k": 10}).json()["hits"]
        pid = next(x["id"] for x in hits if x["best"])          # товар со свежим предложением
        self.assertEqual(self.c.post("/api/me/compare", json={"product_id": pid}, headers=h).json()["compare"],
                         [pid])
        sub = self.c.post("/api/me/subscriptions", json={"product_id": pid, "kind": "any_change"}, headers=h)
        self.assertEqual(sub.status_code, 200)
        me = self.c.get("/api/me", headers=h).json()
        self.assertEqual(me["user"]["first_name"], "Иван")
        self.assertEqual([s["product_id"] for s in me["subscriptions"]], [pid])

        # бот видит те же данные от имени пользователя
        bot = {"Authorization": "bot " + bot_secret(TOKEN), "X-Telegram-User": "1001"}
        self.assertEqual(len(self.c.get("/api/me", headers=bot).json()["subscriptions"]), 1)

        # цена снизилась → после проверки подписок появляется уведомление для бота
        from searchfast import demo_api
        from searchfast.app_store import scan_subscriptions
        conn = demo_api._state["conn"]
        conn.execute("""UPDATE subscription SET last_price = last_price + 1000 WHERE user_id = 1001""")
        self.assertEqual(scan_subscriptions(conn, demo_api._state["items"]), 1)
        pend = self.c.get("/api/notifications/pending", headers=bot).json()
        mine = [n for n in pend if n["user_id"] == 1001]
        self.assertEqual(len(mine), 1)
        self.assertIn("снизилась", mine[0]["text"])
        self.c.post(f"/api/notifications/{mine[0]['id']}/sent", headers=bot)
        self.assertFalse([n for n in self.c.get("/api/notifications/pending", headers=bot).json()
                          if n["user_id"] == 1001])

        sid = me["subscriptions"][0]["id"]
        self.assertEqual(self.c.delete(f"/api/me/subscriptions/{sid}", headers=self.tma(uid=2002)).status_code, 404,
                         "чужую подписку удалить нельзя")
        self.assertEqual(self.c.delete(f"/api/me/subscriptions/{sid}", headers=h).status_code, 200)

    def test_mini_app_page(self):
        r = self.c.get("/app")
        self.assertEqual(r.status_code, 200)
        self.assertIn("telegram-web-app.js", r.text)


if __name__ == "__main__":
    unittest.main()
