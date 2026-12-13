import binascii
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from bank_payments import BankConfig, qr_png, sepay_event, vietqr_payload
from shop import Shop, ShopError
from web import Handler

BANK = BankConfig("Ngân hàng thử nghiệm", "0000000000", "TEN CHU TK MAU", "970436", "vietcombank", True)


class BankPaymentsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.shop = Shop(Path(directory.name) / "shop.sqlite3")
        self.shop.user({"id": 100, "first_name": "Khách thử"})
        self.topup = self.shop.deposit(100, 50_000, "top-up-wallet", bank=BANK.deposit_fields())

    def payload(self, row, **changes):
        return {"id": 123, "gateway": "Vietcombank", "accountNumber": BANK.account, "transferType": "in",
                "transferAmount": row["amount"], "referenceCode": "TEST-SAO-KE-001",
                "content": f" Nap {row['memo']} ", **changes}

    def reconcile(self, payload):
        return self.shop.reconcile_deposit(sepay_event(payload), account=BANK.account, gateway=BANK.gateway)

    def test_vietqr_contains_amount_and_exact_reference(self):
        payload = vietqr_payload(BANK.bin, BANK.account, 50_000, self.topup["memo"])
        self.assertIn("540550000", payload)
        self.assertIn("5303704", payload)
        self.assertIn("0815" + self.topup["memo"], payload)
        self.assertEqual(payload[-4:], f"{binascii.crc_hqx(payload[:-4].encode(), 0xFFFF):04X}")
        self.assertTrue(qr_png(self.topup).startswith(b"\x89PNG\r\n\x1a\n"))

    def test_credit_both_wallets_once_with_concurrent_duplicates(self):
        partner = self.shop.deposit(100, 60_000, "top-up-partner", target="partner", bank=BANK.deposit_fields())
        with ThreadPoolExecutor(4) as executor:
            statuses = list(executor.map(self.reconcile, [self.payload(self.topup)] * 4))
        self.assertEqual(statuses.count("credited"), 1)
        self.assertEqual(statuses.count("duplicate"), 3)
        self.assertEqual(self.reconcile(self.payload(partner, id=124)), "duplicate")
        self.assertEqual(self.reconcile(self.payload(partner, id=125, referenceCode="TEST-SAO-KE-002")), "credited")
        self.assertEqual(self.shop.one("SELECT balance,demo_balance FROM users WHERE id=100"),
                         {"balance": 50_000, "demo_balance": 0})
        self.assertEqual(self.shop.one("SELECT amount FROM partner_bank_ledger WHERE user_id=100")["amount"], 60_000)
        self.assertEqual(self.shop.one("SELECT count(*) n FROM bank_receipts")["n"], 2)

    def test_wrong_amount_destination_and_manual_deduplication(self):
        wrong = self.payload(self.topup, transferAmount=49_999)
        self.assertEqual(self.reconcile(wrong), "amount_mismatch")
        with self.assertRaises(ShopError):
            self.shop.review_deposit(self.topup["id"], True, wrong["referenceCode"], "")
        with self.assertRaises(ShopError):
            self.shop.cancel_deposit(100, self.topup["id"])
        wrong_bank = self.payload(self.topup, id=124, referenceCode="TEST-WRONG", gateway="Khac")
        self.assertEqual(self.reconcile(wrong_bank), "wrong_account")
        unmatched = self.payload(self.topup, id=125, referenceCode="TEST-UNMATCHED", content="khong co noi dung")
        self.assertEqual(self.reconcile(unmatched), "unmatched")
        self.assertEqual(self.reconcile(self.payload(self.topup, id=126, referenceCode="")), "missing_ref")
        self.assertEqual(self.shop.one("SELECT balance FROM users WHERE id=100")["balance"], 0)
        self.shop.review_deposit(self.topup["id"], True, "TEST-UNMATCHED", "Đã đối chiếu sao kê mẫu")
        self.assertEqual(self.reconcile(unmatched), "duplicate")
        self.assertEqual(self.shop.one("SELECT balance FROM users WHERE id=100")["balance"], 50_000)

    def test_webhook_only_processes_authenticated_incoming_transfers(self):
        payload = self.payload(self.topup)
        replies = []
        key = "test-only-" + "q" * 30
        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(admin=SimpleNamespace(bank=BANK, shop=self.shop, secure=True, sepay_key=key))
        handler.inputs = lambda api: payload
        handler.json = lambda body, status=200: replies.append((body, status))
        handler.headers = {"Authorization": "Apikey wrong"}
        handler.sepay_webhook()
        self.assertEqual(replies[-1][1], 401)
        self.assertIsNone(self.shop.one("SELECT provider_id FROM bank_receipts"))
        handler.headers["Authorization"] = "Apikey " + key
        payload["transferType"] = "out"
        handler.sepay_webhook()
        self.assertEqual(replies[-1], ({"success": True}, 200))
        self.assertIsNone(self.shop.one("SELECT provider_id FROM bank_receipts"))
        payload["transferType"] = "in"
        handler.sepay_webhook()
        self.assertEqual(self.shop.one("SELECT balance FROM users WHERE id=100")["balance"], 50_000)


if __name__ == "__main__":
    unittest.main()
