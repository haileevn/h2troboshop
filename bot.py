import json
import os
import re
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from bank_payments import BankConfig, qr_png
from shop import BRAND, DEMO_CREDIT, MAX_QUANTITY, WALLET_LABELS, ShopError, integer, money, payment_units, positive_id, tier_pairs

COMMANDS = {
    "start": "Trang chủ", "catalog": "Danh mục", "menu": "Danh mục",
    "search": "Tìm sản phẩm", "cart": "Giỏ hàng", "wallet": "Ví và nạp tiền",
    "history": "Lịch sử", "refund": "Yêu cầu hoàn tiền", "apikey": "Quản lý API key",
    "lang": "Ngôn ngữ", "contact": "Hỗ trợ", "rentbot": "Yêu cầu thuê bot",
    "ref": "Giới thiệu bạn bè", "help": "Hướng dẫn", "demo": "Nhận điểm ví demo",
    "portal": "Mã đăng nhập cổng đối tác", "paysupport": "Hỗ trợ thanh toán",
}
LABELS = (
    ("🛍️ Danh mục", "🛍️ Catalog", "catalog"),
    ("🔎 Tìm sản phẩm", "🔎 Search", "search"),
    ("🛒 Giỏ hàng", "🛒 Cart", "cart"),
    ("💰 Ví", "💰 Wallet", "wallet"),
    ("📜 Lịch sử", "📜 History", "history"),
    ("↩️ Hoàn tiền", "↩️ Refund", "refund"),
    ("🔑 API Key", "🔑 API Key", "apikey"),
    ("🎁 Giới thiệu", "🎁 Referrals", "ref"),
    ("🌐 Ngôn ngữ", "🌐 Language", "lang"),
    ("💬 Hỗ trợ", "💬 Support", "contact"),
    ("🤖 Thuê bot", "🤖 Rent a bot", "rentbot"),
)


class TelegramError(Exception):
    def __init__(self, message, code=0, retry_after=0):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


class Telegram:
    def __init__(self, token):
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
            raise ValueError("TELEGRAM_BOT_TOKEN không đúng định dạng.")
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method, payload, document=None, *, photo=None):
        if document is None and photo is None:
            data = json.dumps(payload).encode()
            content_type = "application/json"
        else:
            boundary = secrets.token_hex(20)
            parts = [
                f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                for key, value in payload.items()
            ]
            if photo is None:
                filename, contents = document
                attachment, mime = "document", "text/plain; charset=utf-8"
                contents = contents.encode()
            else:
                filename, contents = photo
                attachment, mime = "photo", "image/png"
            parts.extend([
                (f'--{boundary}\r\nContent-Disposition: form-data; name="{attachment}"; filename="{filename}"'
                 f'\r\nContent-Type: {mime}\r\n\r\n').encode(),
                contents, f'\r\n--{boundary}--\r\n'.encode(),
            ])
            data = b"".join(parts)
            content_type = f"multipart/form-data; boundary={boundary}"
        request = Request(self.base + method, data=data, headers={"Content-Type": content_type})
        try:
            with urlopen(request, timeout=35) as response:
                result = json.load(response)
        except HTTPError as error:
            try:
                result = json.load(error)
            except ValueError:
                raise TelegramError(f"Telegram HTTP {error.code}", error.code) from None
        except (URLError, OSError, ValueError):
            raise TelegramError("Mất kết nối Telegram.") from None
        if not result.get("ok"):
            raise TelegramError(result.get("description", "Telegram API error"),
                                result.get("error_code", 0), result.get("parameters", {}).get("retry_after", 0))
        return result["result"]


def button(label, data):
    return {"text": label, "callback_data": data}


class Bot:
    def __init__(self, shop, api):
        self.shop = shop
        self.api = api
        self.username = ""
        self.bank = BankConfig.load()
        self.support = os.getenv("SUPPORT_TELEGRAM", "").strip().lstrip("@")
        self.news = os.getenv("NEWS_CHANNEL", "").strip().lstrip("@")
        self.partner_url = os.getenv("ADMIN_ORIGIN", "").strip().rstrip("/")

    def run(self):
        me = self.api.call("getMe", {})
        self.username = me["username"]
        webhook = self.api.call("getWebhookInfo", {})
        if webhook.get("url"):
            raise TelegramError("Token đang dùng webhook. Hãy dùng token của bot H2T ROBOSHOP mới.")
        self.api.call("setMyName", {"name": BRAND})
        self.api.call("setMyCommands", {"commands": [
            {"command": name, "description": description} for name, description in COMMANDS.items()
        ]})
        print(f"Telegram: @{self.username}", flush=True)
        offset = None
        while True:
            try:
                self.notifications()
                updates = self.api.call("getUpdates", {
                    "offset": offset, "timeout": 10, "allowed_updates": ["message", "callback_query"],
                })
                for update in updates:
                    self.handle(update)
                    offset = update["update_id"] + 1
            except TelegramError as error:
                print(f"Telegram: {error}", flush=True)
                time.sleep(max(3, error.retry_after))

    def notifications(self):
        rows = self.shop.query("SELECT * FROM notifications WHERE state='pending' ORDER BY id LIMIT 30")
        for row in rows:
            payload = {"chat_id": row["user_id"], "text": row["message"]}
            if row["product_id"]:
                payload["reply_markup"] = {"inline_keyboard": [[button("Xem sản phẩm", f'item:{row["product_id"]}')]]}
            try:
                self.api.call("sendMessage", payload)
            except TelegramError as error:
                if error.code not in (400, 403):
                    raise
                state = "failed"
            else:
                state = "sent"
            with self.shop.connect(write=True) as db:
                db.execute("UPDATE notifications SET state=? WHERE id=?", (state, row["id"]))

    def handle(self, update):
        callback = update.get("callback_query")
        message = callback.get("message", {}) if callback else update.get("message", {})
        sender = callback.get("from") if callback else message.get("from")
        if not sender or sender.get("is_bot") or message.get("chat", {}).get("type") != "private":
            return
        raw = callback.get("data", "") if callback else message.get("text", "").strip()
        if not raw:
            return
        uid = sender["id"]
        command, _, args = raw.partition(" ")
        command = command.split("@", 1)[0].removeprefix("/").lower() if raw.startswith("/") else command
        if not callback and not raw.startswith("/"):
            command = next((key for vi, en, key in LABELS if raw in (vi, en)), "")
        referral = None
        if command == "start" and re.fullmatch(r"ref_\d{1,16}", args):
            referral = positive_id(args[4:])
        user = self.shop.user(sender, referral)
        if callback:
            try:
                self.api.call("answerCallbackQuery", {"callback_query_id": callback["id"]})
            except TelegramError as error:
                if error.code != 400:
                    raise
        ui = Chat(self, user, str(update["update_id"]))
        if user["blocked"]:
            ui.send("Tài khoản đang bị khóa. / Account unavailable.")
            return
        try:
            if callback:
                self.shop.preferences(uid, state="")
                ui.action(raw)
            elif command:
                self.shop.preferences(uid, state="")
                ui.command(command, args.strip())
            else:
                ui.text(raw)
        except ShopError as error:
            ui.send(str(error))


class Chat:
    def __init__(self, bot, user, request_key):
        self.bot = bot
        self.shop = bot.shop
        self.user = user
        self.uid = user["id"]
        self.request_key = request_key

    def tr(self, vi, en):
        return en if self.user["language"] == "en" else vi

    def send(self, text, rows=None, *, keyboard=False, private=False):
        payload = {"chat_id": self.uid, "text": text, "protect_content": private,
                   "link_preview_options": {"is_disabled": True}}
        if rows:
            payload["reply_markup"] = {"inline_keyboard": rows}
        elif keyboard:
            labels = [self.tr(vi, en) for vi, en, _ in LABELS]
            payload["reply_markup"] = {
                "keyboard": [labels[i:i + 3] for i in range(0, len(labels), 3)], "resize_keyboard": True,
            }
        self.bot.api.call("sendMessage", payload)

    def command(self, cmd, args=""):
        if cmd == "start":
            if re.fullmatch(r"item_\d{1,16}", args):
                self.product(positive_id(args[5:]))
            elif self.user["language"] is None:
                self.language()
            else:
                self.home()
        elif cmd in ("catalog", "menu"):
            self.catalog()
        elif cmd == "item":
            self.product(positive_id(args))
        elif cmd == "search":
            if args:
                self.list_products(search=args)
            else:
                self.prompt("search", "Nhập tên vật phẩm cần tìm.", "Enter the name of an item.")
        elif cmd == "cart":
            self.cart()
        elif cmd == "wallet":
            self.wallet()
        elif cmd == "history":
            self.history()
        elif cmd == "order":
            self.delivery(positive_id(args))
        elif cmd == "refund":
            self.refund_reason(positive_id(args)) if args else self.refund()
        elif cmd == "lang":
            self.language()
        elif cmd in ("contact", "paysupport"):
            self.support()
        elif cmd == "rentbot":
            rows = [[button(self.tr("Gửi yêu cầu thuê qua Telegram", "Request via Telegram"), "rent_chat")]]
            if self.bot.partner_url:
                rows[:0] = [[{"text": self.tr("Xem gói thuê", "Browse plans"), "url": self.bot.partner_url + "/partner/request"}],
                            [button(self.tr("Lấy mã đăng nhập", "Get a login code"), "portal")]]
            self.send(self.tr("🤖 Thuê bot bán hàng", "🤖 Rent a shop bot"), rows)
        elif cmd == "portal":
            if not self.bot.partner_url:
                raise ShopError("Chưa cấu hình cổng đối tác.")
            code = self.shop.partner_code(self.uid)
            login_url = f"{self.bot.partner_url}/partner/login?from=telegram#code={code}"
            self.send(self.tr("Bấm Đăng nhập cổng đối tác rồi xác nhận trên web. Mã dùng một lần trong 10 phút.",
                              "Open Partner sign-in and confirm on the website. The code works once within 10 minutes."),
                      [[{"text": self.tr("Đăng nhập cổng đối tác", "Sign in to Partner"), "url": login_url}],
                       [{"text": self.tr("Sao chép mã đăng nhập", "Copy sign-in code"), "copy_text": {"text": code}}]],
                      private=True)
        elif cmd == "demo":
            created = self.shop.claim_demo(self.uid)
            message = self.tr(f"Đã nạp {payment_units(DEMO_CREDIT, True)}.", "Added 200,000 demo points.") if created else self.tr(
                "Bạn đã nhận điểm demo trước đó.", "You already claimed your demo points.")
            self.send(message + "\n" + self.tr("Chọn sản phẩm DEMO để mua thử. Điểm demo chỉ dùng cho hàng mẫu.",
                                               "Demo points are valid for test products only."),
                      [[button(self.tr("Xem sản phẩm demo", "Browse demo products"), "demo_products:0"),
                        button(self.tr("Ví", "Wallet"), "wallet")]])
        elif cmd == "apikey":
            label = self.tr("Tạo / đổi khóa API", "Create / rotate API key")
            self.send(self.tr("Khóa API cho phép đọc ví và mua hàng từ API. Giữ khóa ở nơi an toàn.",
                              "An API key can read your wallet and make purchases. Keep it private."),
                      [[button(label, "key_confirm")],
                       [button(self.tr("Thu hồi khóa", "Revoke key"), "key_off")]])
        elif cmd == "ref":
            count = self.shop.one("SELECT count(*) AS n FROM users WHERE referrer=?", self.uid)["n"]
            link = f"https://t.me/{self.bot.username}?start=ref_{self.uid}"
            intro = self.tr(f"🎁 Bạn đã giới thiệu {count} người.",
                            f"🎁 You have referred {count} people.")
            reward = self.shop.referral_reward
            if reward:
                intro += "\n" + self.tr(f"Thưởng {money(reward)} sau lần nạp đầu tiên được duyệt.",
                                         f"Earn {money(reward)} upon the first approved top-up.")
            self.send(f"{intro}\n{link}")
        elif cmd == "help":
            self.send("\n".join(f"/{key} — {label}" for key, label in COMMANDS.items()) +
                      "\n/cancel — " + self.tr("Hủy thao tác đang nhập", "Cancel current input"))
        elif cmd == "cancel":
            self.home()
        else:
            self.send(self.tr("Gõ /help để xem các lệnh.", "Enter /help for commands."))

    def home(self):
        self.send(f"{BRAND}\n" + self.tr("Chọn một mục bên dưới để bắt đầu.",
                                          "Choose a menu option below."), keyboard=True)

    def language(self):
        self.send("Chọn ngôn ngữ / Choose your language", [[
            button("🇻🇳 Tiếng Việt", "lang:vi"), button("🇬🇧 English", "lang:en"),
        ]])

    def prompt(self, state, vi, en):
        self.shop.preferences(self.uid, state=state)
        self.send(self.tr(vi, en))

    def catalog(self, page=0):
        categories = self.shop.query("""SELECT min(id) AS id,category FROM products WHERE active=1
                                        GROUP BY category ORDER BY category LIMIT 13 OFFSET ?""", page * 12)
        rows = [[button(row["category"], f'cat:{row["id"]}:0')] for row in categories[:12]]
        nav = []
        if page > 0:
            nav.append(button("‹", f"categories:{page - 1}"))
        if len(categories) > 12:
            nav.append(button("›", f"categories:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([button(self.tr("Tìm sản phẩm", "Search"), "search")])
        self.send(self.tr("🛍️ Danh mục", "🛍️ Catalog") if categories else
                  self.tr("Shop chưa có sản phẩm.", "There are no products yet."), rows)

    def list_products(self, *, category_id=None, search=None, page=0, demo=None):
        category = None
        if category_id:
            product = self.shop.product(category_id)
            if not product:
                raise ShopError("Danh mục không tồn tại.")
            category = product["category"]
        if search is not None:
            search = search[:100]
            self.shop.preferences(self.uid, state=f"results:{search}")
        products = self.shop.products(category=category, search=search, demo=demo, limit=9, offset=page * 8)
        rows = [[button(f'{p["name"][:38]} · {payment_units(p["price"], p["demo"])} · {p["available"]}', f'item:{p["id"]}')]
                for p in products[:8]]
        prefix = "demo_products" if demo else f"cat:{category_id}" if category_id else "searchpage"
        nav = []
        if page > 0:
            nav.append(button("‹", f"{prefix}:{page - 1}"))
        if len(products) > 8:
            nav.append(button("›", f"{prefix}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([button(self.tr("Danh mục", "Catalog"), "catalog")])
        title = self.tr("Sản phẩm demo", "Demo products") if demo else category or self.tr("Kết quả tìm kiếm", "Search results")
        self.send(title if products else
                  self.tr("Không tìm thấy vật phẩm.", "No products found."), rows)

    def product(self, pid):
        product = self.shop.product(pid)
        if not product or not product["active"]:
            raise ShopError("Sản phẩm không còn bán.")
        available = product["available"]
        subscribed = self.shop.one("SELECT 1 FROM subscriptions WHERE user_id=? AND product_id=?", self.uid, pid)
        price = payment_units(product["price"], product["demo"])
        text = f'{product["name"]}\n{product["category"]}\n💳 {price}'
        text += self.tr(f"\n📦 Còn {available}", f"\n📦 {available} available")
        if product["description"]:
            text += f'\n\n{product["description"]}'
        for threshold, price in tier_pairs(product["tiers"]):
            units = payment_units(price, product["demo"])
            text += self.tr(f"\nTừ {threshold} · {units}/cái", f"\nFrom {threshold} · {units} each")
        rows = []
        if available:
            rows.append([button(self.tr("Chọn 1", "Select one"), f"quickadd:{pid}"),
                         button(self.tr("Chọn số lượng", "Choose quantity"), f"quantity:{pid}")])
        if subscribed:
            rows.append([button(self.tr("Tắt báo có hàng", "Disable restock alerts"), f"unfollow:{pid}")])
        else:
            rows.append([button(self.tr("Báo khi nhập hàng", "Notify me of restocks"), f"follow:{pid}")])
        rows.append([button(self.tr("Danh mục", "Catalog"), "catalog")])
        self.send(text, rows)

    def cart(self, page=0):
        items, total, signature = self.shop.cart(self.uid)
        if not items:
            self.send(self.tr("Giỏ hàng đang trống.", "Your cart is empty."),
                      [[button(self.tr("Danh mục", "Catalog"), "catalog")]])
            return
        demo = all(item["demo"] for item in items)
        displayed_total = payment_units(total, demo)
        text = self.tr(f"🛒 Giỏ hàng · {displayed_total}", f"🛒 Cart · {displayed_total}")
        rows = []
        for item in items[page * 8:page * 8 + 8]:
            pid = item["id"]
            warning = " ⚠️" if not item["active"] or item["available"] < item["qty"] else ""
            text += f'\n{item["qty"]} × {item["name"]} · {payment_units(item["price"], item["demo"])}{warning}'
            rows.append([button(self.tr("Sửa", "Edit") + f" · {item['name'][:30]}", f"quantity:{pid}"),
                         button(self.tr("Bỏ", "Remove"), f"remove:{pid}")])
        nav = []
        if page > 0:
            nav.append(button("‹", f"cartpage:{page - 1}"))
        if len(items) > (page + 1) * 8:
            nav.append(button("›", f"cartpage:{page + 1}"))
        if nav:
            rows.append(nav)
        label = self.tr("Dùng điểm demo", "Use demo points") if demo else self.tr("Xác nhận trả bằng ví", "Confirm wallet payment")
        rows.append([button(label, f"buy:{signature}")])
        rows.append([button(self.tr("Ví", "Wallet"), "wallet")])
        self.send(text, rows)

    def wallet(self):
        user = self.shop.one("SELECT balance,demo_balance FROM users WHERE id=?", self.uid)
        rows = [[button(self.tr("Nạp tiền", "Top up"), "deposit")],
                [button(self.tr("Lịch sử giao dịch", "Wallet history"), "ledger:0")]]
        pending = self.shop.query("""SELECT id,amount FROM deposits WHERE user_id=?
                                     AND target='wallet' AND status='pending' ORDER BY id DESC""", self.uid)
        for dep in pending:
            rows.append([button(f'#{dep["id"]} · {money(dep["amount"])}', f'deposit_detail:{dep["id"]}')])
        balance = self.tr(f'💰 Số dư · {money(user["balance"])}', f'💰 Balance · {money(user["balance"])}')
        if self.shop.one("SELECT 1 FROM products WHERE demo=1 AND active=1") or user["demo_balance"]:
            balance += f'\n🧪 Ví demo · {payment_units(user["demo_balance"], True)}'
            rows.append([button(self.tr("Thử ví demo", "Try demo wallet"), "demo")])
        self.send(balance, rows)

    def deposit_menu(self):
        if not self.bot.bank.ready:
            self.send(self.tr("Shop chưa cấu hình tài khoản nhận chuyển khoản.",
                              "Bank transfer is not configured yet."))
            return
        amounts = [a for a in (50000, 100000, 200000, 500000, 1000000, 2000000) if a >= self.shop.min_deposit]
        rows = [[button(money(a), f"amount:{a}") for a in amounts[i:i + 2]] for i in range(0, len(amounts), 2)]
        rows.append([button(self.tr("Nhập số tiền khác", "Enter a custom amount"), "custom_deposit")])
        self.send(self.tr("Chọn số tiền nạp bằng chuyển khoản VND.",
                          "Choose an amount for a VND bank transfer."), rows)

    def new_deposit(self, amount):
        if not self.bot.bank.ready:
            raise ShopError("Shop chưa cấu hình tài khoản nhận chuyển khoản.")
        self.deposit_detail(self.shop.deposit(self.uid, amount, self.request_key, bank=self.bot.bank.deposit_fields()))

    def deposit_detail(self, row):
        bank = row["bank_name"] or self.bot.bank.name
        number = row["bank_account"] or self.bot.bank.account
        name = row["bank_holder"] or self.bot.bank.holder
        details = self.tr(
            f'Nạp {money(row["amount"])} qua chuyển khoản\nNgân hàng: {bank}\nSố tài khoản: {number}\n'
            f'Chủ tài khoản: {name}\nNội dung: {row["memo"]}\nVí được cộng tiền sau khi shop đối soát.',
            f'Transfer {money(row["amount"])}\nBank: {bank}\nAccount: {number}\n'
            f'Account holder: {name}\nReference: {row["memo"]}\nYour balance updates after reconciliation.',
        )
        self.send(details, [[button(self.tr("Kiểm tra tiền đã về", "Check transfer status"), f'deposit_check:{row["id"]}')],
                            [button(self.tr("Hủy yêu cầu chưa chuyển", "Cancel unpaid request"),
                                    f'cancel_deposit:{row["id"]}')]])
        if row["bank_bin"]:
            try:
                self.bot.api.call("sendPhoto", {"chat_id": self.uid, "caption": f'VietQR · {row["memo"]}'},
                                  photo=("vietqr.png", qr_png(row)))
            except TelegramError:
                self.send(self.tr("Chưa gửi được ảnh QR. Bạn có thể dùng thông tin chuyển khoản phía trên.",
                                  "The QR image is unavailable. You can use the transfer details above."))

    def deposit_check(self, did):
        deposit = self.shop.one("SELECT * FROM deposits WHERE id=? AND user_id=? AND target='wallet'", did, self.uid)
        if not deposit:
            raise ShopError("Không tìm thấy yêu cầu nạp của bạn.")
        status = deposit["status"]
        expected = money(deposit["amount"])
        if status == "approved":
            self.send(self.tr(f"Đã nhận và cộng ví {expected}.", f"Received and credited {expected}."))
        elif status == "pending":
            mismatch = self.shop.one("""SELECT amount FROM bank_receipts WHERE deposit_id=? AND result='amount_mismatch'
                                       ORDER BY created DESC,provider_id DESC LIMIT 1""", did)
            message = self.tr("Chưa có giao dịch khớp để cộng ví.", "No matching transfer has been credited yet.")
            if mismatch:
                received = money(mismatch["amount"])
                message = self.tr(f"Đã ghi nhận {received}, yêu cầu {expected}. Đang chờ đối soát.",
                                  f"Received {received}, expected {expected}. Waiting for review.")
            self.send(message, [[button(self.tr("Kiểm tra lại", "Check again"), f"deposit_check:{did}")]])
        else:
            self.send(self.tr("Yêu cầu nạp đã đóng. Dùng /contact nếu bạn đã chuyển khoản.",
                              "The request is closed. Use /contact if you sent a transfer."))

    def history(self, page=0, ledger=False):
        if ledger:
            rows = self.shop.query("SELECT * FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT 9 OFFSET ?",
                                   self.uid, page * 8)
            title = self.tr("📜 Giao dịch ví", "📜 Wallet transactions")
            english = {"deposit": "Top-up", "purchase": "Purchase", "refund": "Refund", "referral": "Referral",
                       "demo_credit": "Demo top-up", "demo_purchase": "Demo purchase", "demo_refund": "Demo refund"}
            title += "".join(f'\n{self.tr(WALLET_LABELS[r["kind"]], english[r["kind"]])} · '
                             f'{payment_units(r["amount"], r["kind"].startswith("demo_"))} · {r["created"][:10]}'
                             for r in rows[:8])
            keyboard = []
        else:
            rows = self.shop.query("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 9 OFFSET ?",
                                   self.uid, page * 8)
            title = self.tr("📜 Đơn hàng", "📜 Orders")
            keyboard = [[button(f'#{r["id"]} · {payment_units(r["total"], r["demo"])}' +
                                (self.tr(" · Đã hoàn", " · Refunded") if r["status"] == "refunded" else ""),
                                f'order:{r["id"]}')] for r in rows[:8]]
            keyboard.append([button(self.tr("Giao dịch ví", "Wallet transactions"), "ledger:0")])
        if not rows:
            title += "\n" + self.tr("Chưa có giao dịch.", "No transactions yet.")
        nav = []
        action = "ledger" if ledger else "orders"
        if page:
            nav.append(button("‹", f"{action}:{page - 1}"))
        if len(rows) > 8:
            nav.append(button("›", f"{action}:{page + 1}"))
        if nav:
            keyboard.append(nav)
        self.send(title, keyboard)

    def delivery(self, oid):
        order = self.shop.order(self.uid, oid)
        if order["status"] == "refunded":
            self.send(self.tr(f"Đơn #{oid} đã hoàn tiền.", f"Order #{oid} was refunded."))
            return
        total = payment_units(order["total"], order["demo"])
        header = self.tr(f'✅ Đơn #{oid} · {total}', f'✅ Order #{oid} · {total}')
        text = [header]
        for line in order["lines"]:
            text.extend(["", f'{line["name"]} × {line["quantity"]}', *line["codes"]])
        receipt = "\n".join(text)
        if len(receipt.encode("utf-16-le")) // 2 <= 3500:
            self.send(receipt, private=True)
        else:
            self.bot.api.call("sendDocument", {
                "chat_id": self.uid, "caption": header, "protect_content": "true",
            }, document=(f"H2T-{oid}.txt", receipt))

    def refund(self):
        rows = self.shop.query("""SELECT o.id,o.total,o.demo FROM orders o WHERE o.user_id=? AND o.status='done'
                                  AND NOT EXISTS (SELECT 1 FROM tickets t WHERE t.order_id=o.id
                                                  AND t.status='pending') ORDER BY id DESC LIMIT 10""", self.uid)
        self.send(self.tr("Chọn một đơn để gửi yêu cầu hoàn tiền. Đơn cũ: /refund ID",
                          "Choose an order to request a refund. Older orders: /refund ID")
                  if rows else self.tr("Chưa có đơn có thể yêu cầu hoàn tiền.", "No eligible orders."),
                  [[button(f'#{r["id"]} · {payment_units(r["total"], r["demo"])}', f'refund_order:{r["id"]}')] for r in rows])

    def support(self):
        rows = [[button(self.tr("Gửi yêu cầu hỗ trợ", "Create support request"), "support_ticket")]]
        if self.bot.support:
            rows.append([{"text": self.tr("Nhắn hỗ trợ", "Message support"), "url": f"https://t.me/{self.bot.support}"}])
        if self.bot.news:
            rows.append([{"text": self.tr("Kênh tin", "News channel"), "url": f"https://t.me/{self.bot.news}"}])
        self.send(self.tr("💬 Hỗ trợ", "💬 Support"), rows)

    def action(self, data):
        cmd, _, arg = data.partition(":")
        if cmd in COMMANDS:
            if cmd == "lang" and arg in ("vi", "en"):
                self.shop.preferences(self.uid, language=arg)
                self.user["language"] = arg
                self.home()
            else:
                self.command(cmd)
        elif cmd == "categories":
            self.catalog(integer(arg, 0, 10000))
        elif cmd == "cat":
            pid, _, page = arg.partition(":")
            self.list_products(category_id=positive_id(pid), page=integer(page, 0, 10000))
        elif cmd == "searchpage":
            state = self.user["state"]
            if not state.startswith("results:"):
                raise ShopError("Hãy mở lại /search để tìm sản phẩm.")
            self.list_products(search=state[8:], page=integer(arg, 0, 10000))
        elif cmd == "item":
            self.product(positive_id(arg))
        elif cmd == "demo_products":
            self.list_products(demo=1, page=integer(arg, 0, 10000))
        elif cmd == "quickadd":
            self.shop.cart_set(self.uid, positive_id(arg), 1)
            self.cart()
        elif cmd == "rent_chat":
            self.prompt("rent", "Mô tả bot bạn muốn thuê và cách liên hệ.", "Describe the bot you need and how to contact you.")
        elif cmd == "quantity":
            pid = positive_id(arg)
            self.prompt(f"qty:{pid}", "Nhập số lượng (1–100), hoặc 0 để bỏ khỏi giỏ.",
                        "Enter a quantity (1–100), or 0 to remove the item.")
        elif cmd == "remove":
            self.shop.cart_set(self.uid, positive_id(arg), 0)
            self.cart()
        elif cmd in ("follow", "unfollow"):
            pid = positive_id(arg)
            self.shop.subscribe(self.uid, pid, cmd == "follow")
            self.product(pid)
        elif cmd == "cartpage":
            self.cart(integer(arg, 0, 10000))
        elif cmd == "buy" and re.fullmatch(r"[0-9a-f]{20}", arg):
            oid = self.shop.purchase(self.uid, f"cart:{arg}", signature=arg)
            self.delivery(oid)
        elif cmd == "deposit":
            self.deposit_menu()
        elif cmd == "amount":
            self.new_deposit(arg)
        elif cmd == "custom_deposit":
            self.prompt("amount", f"Nhập số tiền VND (tối thiểu {money(self.shop.min_deposit)}).",
                        f"Enter a VND amount (minimum {money(self.shop.min_deposit)}).")
        elif cmd == "deposit_detail":
            row = self.shop.one("SELECT * FROM deposits WHERE user_id=? AND id=? AND target='wallet' AND status='pending'",
                                self.uid, positive_id(arg))
            if not row or not (row["bank_account"] or self.bot.bank.ready):
                raise ShopError("Yêu cầu không còn khả dụng.")
            self.deposit_detail(row)
        elif cmd == "deposit_check":
            self.deposit_check(positive_id(arg))
        elif cmd == "cancel_deposit":
            self.shop.cancel_deposit(self.uid, positive_id(arg))
            self.wallet()
        elif cmd in ("ledger", "orders"):
            self.history(integer(arg, 0, 10000), ledger=cmd == "ledger")
        elif cmd == "order":
            self.delivery(positive_id(arg))
        elif cmd == "refund_order":
            self.refund_reason(positive_id(arg))
        elif cmd == "support_ticket":
            self.prompt("support", "Mô tả vấn đề bạn cần hỗ trợ.", "Describe what you need help with.")
        elif cmd == "key_confirm":
            self.send(self.tr("Tạo khóa mới sẽ thu hồi khóa hiện tại.", "Creating a key revokes the current key."),
                      [[button(self.tr("Xác nhận tạo khóa", "Confirm key creation"), "key_on")]])
        elif cmd in ("key_on", "key_off"):
            key = self.shop.api_key(self.uid, cmd == "key_on")
            self.send(key or self.tr("Đã thu hồi khóa API.", "API key revoked."), private=True)

    def refund_reason(self, oid):
        self.shop.order(self.uid, oid)
        self.prompt(f"refund:{oid}", "Nhập lý do yêu cầu hoàn tiền.", "Enter the reason for the refund request.")

    def text(self, raw):
        state = self.user["state"]
        if state == "search":
            self.list_products(search=raw)
            return
        if state == "amount":
            self.new_deposit(raw)
        elif state.startswith("qty:"):
            self.shop.cart_set(self.uid, positive_id(state[4:]), integer(raw, 0, MAX_QUANTITY))
            self.cart()
        elif state.startswith("refund:") or state in ("support", "rent"):
            kind, _, oid = state.partition(":")
            tid = self.shop.ticket(self.uid, kind, raw, positive_id(oid) if oid else None)
            self.send(self.tr(f"Đã gửi yêu cầu #{tid}.", f"Request #{tid} submitted."))
        else:
            self.send(self.tr("Chọn một mục hoặc dùng /help.", "Choose an option or enter /help."))
            return
        self.shop.preferences(self.uid, state="")
