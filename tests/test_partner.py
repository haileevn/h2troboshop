import importlib.util
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bot import Bot, Chat
from partner import Partner, TEST_CUSTOMER
from partner_views import SECTIONS
from shop import Shop, ShopError
from web import Admin, Handler


class PartnerTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.shop = Shop(Path(self.directory.name) / "shop.sqlite3")
        for owner in (100, 200):
            self.shop.user({"id": owner, "first_name": "Đối tác thử"})
        self.view = Admin(self.shop, "test-only-password").partner
        self.partner = self.view.data
        code = self.shop.partner_code(100)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.try_login(code), range(2)))
        tokens = [x for x in results if x]
        self.assertEqual(len(tokens), 1)
        self.session = self.partner.session(tokens[0])
        self.other = self.partner.session(self.partner.login(self.shop.partner_code(200)))
        self.pid = self.shop.save_product({"category": "AI", "name": "DEMO · AI",
                                          "price": 29000, "active": "1", "demo": "1"})
        self.shop.import_stock(self.pid, "H2T-DEMO-BACKING-1\nH2T-DEMO-BACKING-2")
        self.plan = 1
        self.shop.save_partner_plan({"name": "DEMO · Partner", "days": 30, "price": 0, "active": "1"})
        self.partner.preferences(100, "shop", {"title": "Thử shop", "terms": "Demo", "published": "1"})
        self.partner.preferences(100, "warehouse", {"margin": 20, "sell_all": "1"})
        self.partner.preferences(100, "payments", {"payments": "1", "auto_credit": "1"})

    def try_login(self, code):
        try:
            return self.partner.login(code)
        except ShopError:
            return None

    def test_demo_flow_and_owner_boundaries(self):
        p = self.partner
        self.assertTrue(p.fund(100, 250000, "fund:once:100"))
        self.assertFalse(p.fund(100, 250000, "fund:once:100"))
        self.assertEqual(p.catalog(100)[0]["sale"], 35000)
        self.assertEqual(p.customer_credit(100, TEST_CUSTOMER, 150000, 150000, "demo:credit:1"), "auto")
        self.assertEqual(p.customer_credit(100, TEST_CUSTOMER, 100000, 20000, "demo:credit:2"), "pending")
        credit = self.shop.one("SELECT id FROM reseller_credits WHERE state='pending'")["id"]
        with self.assertRaises(ShopError):
            p.review_credit(200, credit, True)
        p.review_credit(100, credit, True)
        self.assertEqual(p.purchase(100, TEST_CUSTOMER, self.pid, 2, "demo:order:1", 35000)["sale"], 70000)
        order = p.purchase(100, TEST_CUSTOMER, self.pid, 2, "demo:order:1", 35000)
        self.assertEqual(p.catalog(100)[0]["available"], 0)
        self.assertEqual(self.shop.product(self.pid)["available"], 2)
        self.assertTrue(order["code"].startswith("H2T-PARTNER-DEMO-"))
        with self.assertRaises(ShopError):
            p.warranty_open(200, TEST_CUSTOMER, order["id"], "Thử truy cập")
        wid = p.warranty_open(100, TEST_CUSTOMER, order["id"], "Thử bảo hành")
        p.warranty_review(100, wid, "forwarded", "Đã chuyển")
        p.warranty_review(100, wid, "forwarded", "Thử gửi lại")
        self.assertEqual(self.shop.one("SELECT count(*) n FROM tickets WHERE user_id=100")["n"], 1)
        p.warranty_review(100, wid, "refund", "")
        self.assertEqual(p.account(100)["capital"], 250000)
        self.assertEqual(p.account(200)["capital"], 0)
        self.assertEqual(self.shop.one("SELECT balance FROM reseller_customers WHERE owner=100")["balance"], 170000)
        self.assertIn("Khách demo", self.view.export(100, {"section_name": "orders"})[1])
        self.assertNotIn("Khách demo", self.view.export(200, {"section_name": "orders"})[1])
        self.assertNotIn(order["code"], self.view.get("orders", {}, self.session))

    def test_sections_and_extension(self):
        for name in SECTIONS:
            self.assertIn("<h1>", self.view.get(name, {}, self.session), name)
        first = self.partner.rental(100, self.plan, "rental:once:1")
        self.assertEqual(self.partner.rental(100, self.plan, "rental:once:1"), first)
        self.assertEqual(self.partner.rental(100, self.plan, "rental:once:2"), first + 30 * 86400)
        self.assertIsNone(self.shop.one("SELECT * FROM reseller_rentals WHERE owner=?", self.other["owner"]))

    def test_telegram_link_confirmation_accepts_webview_without_origin(self):
        calls = []
        api = SimpleNamespace(call=lambda method, payload: calls.append((method, payload)))
        bot = Bot(self.shop, api)
        bot.partner_url = "https://roboshop.h2t.dev"
        user = self.shop.one("SELECT * FROM users WHERE id=100")
        Chat(bot, user, "test-partner-link").command("portal")
        message = calls[-1][1]
        buttons = message["reply_markup"]["inline_keyboard"]
        code = buttons[1][0]["copy_text"]["text"]
        self.assertTrue(message["protect_content"])
        self.assertNotIn(code, message["text"])
        self.assertEqual(buttons[0][0]["url"], f"https://roboshop.h2t.dev/partner/login?from=telegram#code={code}")

        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(admin=self.view.admin)
        nonce = "n" * 32
        handler.headers = {"Cookie": f"{handler.partner_login_cookie()}={nonce}"}
        handler.inputs = lambda: {"code": code, "csrf": self.view.admin.csrf("partner-login:" + nonce)}
        handler.partner_login_page = lambda message, status: calls.append(("error", status))
        handler.redirect = lambda route, **params: calls.append((route, params))

        handler.headers["Origin"] = "https://unrelated.example"
        handler.partner_sign_in()
        self.assertEqual(calls[-1], ("error", 403))
        del handler.headers["Origin"]
        handler.partner_sign_in()
        destination, redirect = calls[-1]
        self.assertEqual(destination, "/partner/overview")
        self.assertEqual(self.partner.session(redirect["cookie"])["owner"], 100)
        with self.assertRaises(ShopError):
            handler.partner_sign_in()

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "Cần cryptography cho kiểm thử webhook")
    def test_telegram_webhook_secret_encryption_and_catalog(self):
        from cryptography.fernet import Fernet

        class FakeTelegram:
            calls = []

            def __init__(self, token):
                self.token = token

            def call(self, method, data):
                self.calls.append((method, data))
                if method == "getMe":
                    return {"id": 1234567, "username": "demo_partner_bot", "is_bot": True}
                if method == "getWebhookInfo":
                    return {"url": ""}
                return True

        fake_token = "1234567:" + "x" * 36
        with patch.dict(os.environ, {"PARTNER_TOKEN_KEY": Fernet.generate_key().decode()}):
            data = Partner(self.shop, "https://roboshop.h2t.dev", FakeTelegram)
            self.assertEqual(data.connect(100, fake_token), "demo_partner_bot")
            secret = next(args["secret_token"] for method, args in FakeTelegram.calls if method == "setWebhook")
            bot = data.webhook_identity(1234567, secret)
            self.assertIsNotNone(bot)
            self.assertNotIn(fake_token, bot["encrypted_token"])
            self.assertIsNone(data.webhook_identity(1234567, "incorrect"))
            with self.assertRaises(ShopError):
                data.connect(200, fake_token)
            data.rental(100, self.plan, "test-rental-1")
            data.fund(100, 250000, "test-fund-1")
            sender = {"id": 7777, "first_name": "Khách Telegram"}
            base = {"chat": {"id": 7777, "type": "private"}, "from": sender}
            data.receive(bot, {"update_id": 1, "message": {**base, "text": "/topup"}})
            data.receive(bot, {"update_id": 2, "message": {**base, "text": "/catalog"}})
            reply = FakeTelegram.calls[-1][1]
            purchase = reply["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            update = {"update_id": 3, "callback_query": {"id": "1", "from": sender, "message": base, "data": purchase}}
            data.receive(bot, update)
            self.assertIn("H2T-PARTNER-DEMO-", FakeTelegram.calls[-1][1]["text"])
            data.receive(bot, update)
            self.assertEqual(self.shop.one("SELECT count(*) AS n FROM reseller_orders WHERE owner=100")["n"], 1)
            data.disconnect(100)
            self.assertIsNone(data.webhook_identity(1234567, secret))


if __name__ == "__main__":
    unittest.main()
