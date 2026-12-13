"""Data and Telegram entry points for a partner's isolated demo storefront."""

import hmac
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone, timedelta

from bot import Telegram, TelegramError, button
from shop import ShopError, digest, integer, normalize, positive_id, MAX_MONEY

SCHEMA = """
CREATE TABLE IF NOT EXISTS reseller (
    owner INTEGER PRIMARY KEY REFERENCES users(id),
    title TEXT NOT NULL DEFAULT '', support TEXT NOT NULL DEFAULT '',
    terms TEXT NOT NULL DEFAULT '', published INTEGER NOT NULL DEFAULT 0,
    language TEXT NOT NULL DEFAULT 'vi', margin INTEGER NOT NULL DEFAULT 0,
    sell_all INTEGER NOT NULL DEFAULT 0, capital INTEGER NOT NULL DEFAULT 0 CHECK(capital>=0),
    warning INTEGER NOT NULL DEFAULT 200000, welcome TEXT NOT NULL DEFAULT '',
    receipt TEXT NOT NULL DEFAULT '', low_alert INTEGER NOT NULL DEFAULT 1,
    payments INTEGER NOT NULL DEFAULT 0, auto_credit INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS reseller_sessions (
    id TEXT PRIMARY KEY, owner INTEGER NOT NULL REFERENCES reseller(owner), expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS reseller_items (
    owner INTEGER NOT NULL REFERENCES reseller(owner), product INTEGER NOT NULL REFERENCES products(id),
    enabled INTEGER NOT NULL, mode TEXT NOT NULL, value INTEGER NOT NULL,
    PRIMARY KEY(owner,product)
);
CREATE TABLE IF NOT EXISTS reseller_customers (
    owner INTEGER NOT NULL REFERENCES reseller(owner), customer INTEGER NOT NULL,
    name TEXT NOT NULL, username TEXT NOT NULL DEFAULT '',
    balance INTEGER NOT NULL DEFAULT 0 CHECK(balance>=0), discount INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0, seen INTEGER NOT NULL,
    PRIMARY KEY(owner,customer)
);
CREATE TABLE IF NOT EXISTS reseller_ledger (
    id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES reseller(owner), amount INTEGER NOT NULL,
    kind TEXT NOT NULL, reference TEXT NOT NULL, created INTEGER NOT NULL,
    UNIQUE(owner,kind,reference)
);
CREATE TABLE IF NOT EXISTS reseller_orders (
    id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES reseller(owner),
    customer INTEGER NOT NULL, product INTEGER NOT NULL REFERENCES products(id), product_name TEXT NOT NULL,
    quantity INTEGER NOT NULL, sale INTEGER NOT NULL, cost INTEGER NOT NULL, code TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'delivered', request TEXT NOT NULL, created INTEGER NOT NULL,
    UNIQUE(owner,request), FOREIGN KEY(owner,customer) REFERENCES reseller_customers(owner,customer)
);
CREATE TABLE IF NOT EXISTS reseller_warranty (
    id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES reseller(owner),
    sale INTEGER NOT NULL UNIQUE REFERENCES reseller_orders(id), reason TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open', note TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS reseller_credits (
    id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES reseller(owner),
    customer INTEGER NOT NULL, expected INTEGER NOT NULL, received INTEGER NOT NULL,
    reference TEXT NOT NULL, state TEXT NOT NULL, created INTEGER NOT NULL,
    UNIQUE(owner,reference), FOREIGN KEY(owner,customer) REFERENCES reseller_customers(owner,customer)
);
CREATE TABLE IF NOT EXISTS reseller_rentals (
    id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES reseller(owner),
    plan INTEGER NOT NULL REFERENCES partner_plans(id), name TEXT NOT NULL,
    charged INTEGER NOT NULL, expires INTEGER NOT NULL, request TEXT NOT NULL,
    created INTEGER NOT NULL, UNIQUE(owner,request)
);
CREATE TABLE IF NOT EXISTS reseller_bots (
    owner INTEGER PRIMARY KEY REFERENCES reseller(owner), tg_id INTEGER NOT NULL UNIQUE,
    username TEXT NOT NULL, secret_hash TEXT NOT NULL, encrypted_token TEXT NOT NULL,
    connected INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS reseller_sales_by_owner ON reseller_orders(owner,created,id);
"""
DEMO_FUNDS = 250_000
MAX_DEMO_BALANCE = 5_000_000
TEST_CUSTOMER = -1
DAY = 86_400
TZ = timezone(timedelta(hours=7))
STATES = {"delivered": "Đã giao", "refunded": "Đã hoàn", "open": "Đang mở",
          "forwarded": "Đã chuyển hỗ trợ", "closed": "Đã đóng", "pending": "Chờ duyệt",
          "auto": "Tự cộng", "approved": "Đã duyệt", "rejected": "Từ chối"}


def timestamp(value):
    return datetime.fromtimestamp(value, TZ).strftime("%d/%m/%Y %H:%M")


def points(value):
    return f"{value:,}".replace(",", ".") + " điểm"


def text(value, limit, *, required=False):
    value = str(value or "").strip()
    if len(value) > limit or required and not value:
        raise ShopError(f"Nhập nội dung hợp lệ, tối đa {limit} ký tự.")
    return value


def request_key(value):
    if not re.fullmatch(r"[A-Za-z0-9_:-]{8,96}", value or ""):
        raise ShopError("Thao tác đã hết hạn. Hãy tải lại trang.")
    return value


class Partner:
    def __init__(self, shop, origin="", api=Telegram):
        self.shop = shop
        self.origin = origin.rstrip("/")
        self.api = api
        self.bot_changes = threading.Lock()
        self.token_key = os.getenv("PARTNER_TOKEN_KEY", "").strip()
        self.reserved = os.getenv("PARTNER_RESERVED_BOT_USERNAME", "H2TRoboShopBot").casefold().lstrip("@")
        with shop.connect() as db:
            db.executescript(SCHEMA)

    def login(self, code):
        if not re.fullmatch(r"[A-Za-z0-9_-]{24}", code or ""):
            raise ShopError("Lấy mã đăng nhập mới bằng lệnh /portal trong Telegram.")
        now = int(time.time())
        with self.shop.connect(write=True) as db:
            row = db.execute("SELECT user_id FROM partner_codes WHERE code_hash=? AND expires>?",
                             (digest(code), now)).fetchone()
            if not row:
                raise ShopError("Mã đã dùng hoặc hết hạn. Gõ /portal để nhận mã mới.")
            owner = row["user_id"]
            self.shop.require_user(db, owner)
            db.execute("DELETE FROM partner_codes WHERE user_id=?", (owner,))
            db.execute("INSERT OR IGNORE INTO reseller(owner) VALUES(?)", (owner,))
            db.execute("DELETE FROM reseller_sessions WHERE expires<=?", (now,))
            raw = secrets.token_urlsafe(32)
            db.execute("INSERT INTO reseller_sessions VALUES(?,?,?)", (digest(raw), owner, now + 8 * 3600))
            return raw

    def session(self, raw):
        if not raw or len(raw) > 100:
            return None
        sid = digest(raw)
        return self.shop.one("""SELECT s.id,s.owner FROM reseller_sessions s
                                JOIN users u ON u.id=s.owner AND u.blocked=0
                                WHERE s.id=? AND s.expires>?""", sid, int(time.time()))

    def logout(self, sid):
        with self.shop.connect(write=True) as db:
            db.execute("DELETE FROM reseller_sessions WHERE id=?", (sid,))

    def account(self, owner):
        return self.shop.one("SELECT * FROM reseller WHERE owner=?", owner)

    def preferences(self, owner, section, data):
        if section == "warehouse":
            values = integer(data.get("margin"), 0, 500), int(data.get("sell_all") == "1")
            fields = "margin=?,sell_all=?"
        elif section == "shop":
            fields = "title=?,support=?,terms=?,published=?"
            values = (text(data.get("title"), 80, required=True), text(data.get("support"), 100),
                      text(data.get("terms"), 500, required=True), int(data.get("published") == "1"))
        elif section == "messages":
            fields = "welcome=?,receipt=?"
            values = text(data.get("welcome"), 450), text(data.get("receipt"), 450)
        elif section == "settings":
            language = data.get("language")
            if language not in ("vi", "en"):
                raise ShopError("Chọn ngôn ngữ hợp lệ.")
            fields = "language=?,warning=?"
            values = language, integer(data.get("warning"), 0, MAX_DEMO_BALANCE)
        elif section == "notifications":
            fields, values = "low_alert=?", (int(data.get("low_alert") == "1"),)
        elif section == "payments":
            fields, values = "payments=?,auto_credit=?", (int(data.get("payments") == "1"),
                                                            int(data.get("auto_credit") == "1"))
        else:
            raise ShopError("Thao tác không hợp lệ.")
        with self.shop.connect(write=True) as db:
            db.execute(f"UPDATE reseller SET {fields} WHERE owner=?", (*values, owner))

    def item_save(self, owner, pid, data):
        mode = data.get("mode")
        if mode not in ("default", "percent", "fixed", "plus"):
            raise ShopError("Chọn cách tính giá hợp lệ.")
        maximum = 500 if mode == "percent" else MAX_MONEY
        value = 0 if mode == "default" else integer(data.get("value"), 0, maximum)
        product = self.shop.product(pid)
        if not product or not product["demo"] or not product["active"]:
            raise ShopError("Sản phẩm demo không khả dụng.")
        if mode == "fixed" and value < product["price"]:
            raise ShopError("Giá bán cố định cần ít nhất bằng giá vốn.")
        with self.shop.connect(write=True) as db:
            db.execute("""INSERT INTO reseller_items VALUES(?,?,?,?,?) ON CONFLICT(owner,product)
                          DO UPDATE SET enabled=excluded.enabled,mode=excluded.mode,value=excluded.value""",
                       (owner, pid, int(data.get("enabled") == "1"), mode, value))

    @staticmethod
    def quote(record, capital, discount=0):
        cost = record["price"]
        value = record["value"]
        mode = record["mode"]
        if mode == "fixed":
            selling = max(cost, value)
        elif mode == "plus":
            selling = cost + value
        else:
            percent = record["margin"] if mode == "default" else value
            selling = (cost * (100 + percent) + 99) // 100
        step = 100 if selling < 10_000 else 1_000
        selling = ((selling + step - 1) // step) * step
        sale = max(cost, (selling * (100 - discount) + 99) // 100)
        stock = max(0, record["quantity"] - record["sold"])
        return {**dict(record), "sale": sale, "available": min(stock, capital // cost), "source": stock}

    @staticmethod
    def catalog_sql():
        return """SELECT p.id,p.name,p.category,p.description,p.search,p.price,a.capital,a.margin,
                  coalesce(i.enabled,a.sell_all) AS enabled,coalesce(i.mode,'default') AS mode,
                  coalesce(i.value,0) AS value,
                  (SELECT count(*) FROM stock s WHERE s.product_id=p.id AND s.order_id IS NULL) AS quantity,
                  coalesce((SELECT sum(o.quantity) FROM reseller_orders o
                            WHERE o.owner=a.owner AND o.product=p.id),0) AS sold
                  FROM reseller a JOIN products p ON p.demo=1 AND p.active=1
                  LEFT JOIN reseller_items i ON i.owner=a.owner AND i.product=p.id
                  WHERE a.owner=?"""

    def catalog(self, owner, query="", listing="all", offset=0):
        statement = self.catalog_sql() + """ AND instr(p.search,?)>0
                  AND (?='all' OR coalesce(i.enabled,a.sell_all)=?) ORDER BY p.category,p.name LIMIT 25 OFFSET ?"""
        rows = self.shop.query(statement, owner, normalize(query), listing, int(listing == "on"), offset)
        return [self.quote(r, r["capital"]) for r in rows]

    @staticmethod
    def ensure_customer(db, owner, cid, name, username=""):
        db.execute("""INSERT INTO reseller_customers(owner,customer,name,username,seen) VALUES(?,?,?,?,?)
                      ON CONFLICT(owner,customer) DO UPDATE SET
                      name=excluded.name,username=excluded.username,seen=excluded.seen""",
                   (owner, cid, name[:100], username[:80], int(time.time())))

    def test_customer(self, db, owner):
        self.ensure_customer(db, owner, TEST_CUSTOMER, "Khách demo")

    def customer_save(self, owner, cid, data):
        discount = integer(data.get("discount"), 0, 50)
        blocked = int(data.get("blocked") == "1")
        with self.shop.connect(write=True) as db:
            if not db.execute("""UPDATE reseller_customers SET discount=?,blocked=?
                                 WHERE owner=? AND customer=?""", (discount, blocked, owner, cid)).rowcount:
                raise ShopError("Không tìm thấy khách hàng.")

    @staticmethod
    def capital(db, owner, delta, kind, ref):
        now = int(time.time())
        row = db.execute("SELECT capital FROM reseller WHERE owner=?", (owner,)).fetchone()
        if delta < 0 and row["capital"] + delta < 0:
            raise ShopError("Ví vốn chưa đủ điểm.")
        cursor = db.execute("""INSERT OR IGNORE INTO reseller_ledger(owner,amount,kind,reference,created)
                               VALUES(?,?,?,?,?)""", (owner, delta, kind, str(ref), now))
        if cursor.rowcount:
            db.execute("UPDATE reseller SET capital=capital+? WHERE owner=?", (delta, owner))
        return bool(cursor.rowcount)

    def fund(self, owner, amount, req):
        amount = integer(amount, 1_000, MAX_DEMO_BALANCE)
        req = request_key(req)
        with self.shop.connect(write=True) as db:
            prior = db.execute("SELECT amount FROM reseller_ledger WHERE owner=? AND kind='topup' AND reference=?",
                               (owner, req)).fetchone()
            if prior:
                if prior["amount"] != amount:
                    raise ShopError("Mã nạp vốn đã được dùng.")
                return False
            balance = db.execute("SELECT capital FROM reseller WHERE owner=?", (owner,)).fetchone()["capital"]
            if balance + amount > MAX_DEMO_BALANCE:
                raise ShopError("Ví vốn demo vượt giới hạn 5.000.000 điểm.")
            return self.capital(db, owner, amount, "topup", req)

    def customer_credit(self, owner, cid, expected, received, req):
        expected = integer(expected, 1_000, MAX_DEMO_BALANCE)
        received = integer(received, 1_000, MAX_DEMO_BALANCE)
        req = request_key(req)
        with self.shop.connect(write=True) as db:
            account = db.execute("SELECT payments,auto_credit FROM reseller WHERE owner=?", (owner,)).fetchone()
            if not account["payments"]:
                raise ShopError("Bật phương thức ví demo trước khi mô phỏng nạp.")
            if cid == TEST_CUSTOMER:
                self.test_customer(db, owner)
            prior = db.execute("SELECT * FROM reseller_credits WHERE owner=? AND reference=?", (owner, req)).fetchone()
            if prior:
                if (prior["customer"], prior["expected"], prior["received"]) != (cid, expected, received):
                    raise ShopError("Mã giao dịch đã được dùng.")
                return prior["state"]
            state = "auto" if account["auto_credit"] and expected == received else "pending"
            db.execute("""INSERT INTO reseller_credits(owner,customer,expected,received,reference,state,created)
                          VALUES(?,?,?,?,?,?,?)""", (owner, cid, expected, received, req, state, int(time.time())))
            if state == "auto":
                self.add_customer_credit(db, owner, cid, received)
            else:
                self.shop.notify(db, owner, "Partner có giao dịch demo cần kiểm tra trong mục Cộng ví tự động.")
            return state

    @staticmethod
    def add_customer_credit(db, owner, cid, amount):
        change = db.execute("""UPDATE reseller_customers SET balance=balance+? WHERE owner=? AND customer=?
                               AND blocked=0 AND balance+?<=?""",
                            (amount, owner, cid, amount, MAX_DEMO_BALANCE))
        if not change.rowcount:
            raise ShopError("Ví khách đã bị khóa hoặc vượt giới hạn demo.")

    def review_credit(self, owner, cid, approve):
        with self.shop.connect(write=True) as db:
            row = db.execute("SELECT * FROM reseller_credits WHERE owner=? AND id=? AND state='pending'",
                             (owner, cid)).fetchone()
            if not row:
                raise ShopError("Giao dịch đã xử lý hoặc không tồn tại.")
            if approve:
                self.add_customer_credit(db, owner, row["customer"], row["received"])
            db.execute("UPDATE reseller_credits SET state=? WHERE owner=? AND id=?",
                       ("approved" if approve else "rejected", owner, cid))

    def purchase(self, owner, cid, pid, qty, req, max_sale):
        qty = integer(qty, 1, 25)
        max_sale = integer(max_sale, 1, MAX_MONEY * 2)
        req = request_key(req)
        with self.shop.connect(write=True) as db:
            prior = db.execute("SELECT * FROM reseller_orders WHERE owner=? AND request=?", (owner, req)).fetchone()
            if prior:
                if (prior["customer"], prior["product"], prior["quantity"]) != (cid, pid, qty):
                    raise ShopError("Mã đặt đơn đã được dùng.")
                return dict(prior)
            account = db.execute("SELECT * FROM reseller WHERE owner=?", (owner,)).fetchone()
            if not account["published"] or not account["payments"]:
                raise ShopError("Xác nhận thông tin shop và bật thanh toán demo trước khi bán.")
            customer = db.execute("SELECT * FROM reseller_customers WHERE owner=? AND customer=?", (owner, cid)).fetchone()
            if not customer or customer["blocked"]:
                raise ShopError("Khách chưa có ví hoặc đang bị khóa.")
            listing = db.execute(self.catalog_sql() + " AND p.id=?", (owner, pid)).fetchone()
            if not listing or not listing["enabled"]:
                raise ShopError("Sản phẩm demo chưa mở bán.")
            item = self.quote(listing, account["capital"], customer["discount"])
            if item["sale"] > max_sale:
                raise ShopError("Giá đã thay đổi. Hãy xem lại sản phẩm.")
            if item["available"] < qty:
                raise ShopError("Không đủ tồn khả dụng hoặc vốn.")
            total = item["sale"] * qty
            costs = item["price"] * qty
            if customer["balance"] < total:
                raise ShopError("Ví khách chưa đủ điểm.")
            code = "\n".join("H2T-PARTNER-DEMO-" + secrets.token_hex(6).upper() for _ in range(qty))
            oid = db.execute("""INSERT INTO reseller_orders(owner,customer,product,product_name,quantity,sale,cost,code,request,created)
                                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                             (owner, cid, pid, item["name"], qty, total, costs, code, req, int(time.time()))).lastrowid
            self.capital(db, owner, -costs, "sale", oid)
            if account["low_alert"] and account["capital"] >= account["warning"] > account["capital"] - costs:
                self.shop.notify(db, owner, "Ví vốn demo của Partner đã xuống dưới ngưỡng cảnh báo.")
            db.execute("UPDATE reseller_customers SET balance=balance-? WHERE owner=? AND customer=?",
                       (total, owner, cid))
            return dict(db.execute("SELECT * FROM reseller_orders WHERE owner=? AND id=?", (owner, oid)).fetchone())

    def warranty_open(self, owner, cid, oid, reason):
        reason = text(reason, 500, required=True)
        with self.shop.connect(write=True) as db:
            if not db.execute("""SELECT 1 FROM reseller_orders WHERE owner=? AND customer=? AND id=?
                                 AND state='delivered'""", (owner, cid, oid)).fetchone():
                raise ShopError("Đơn không đủ điều kiện bảo hành.")
            out = db.execute("""INSERT OR IGNORE INTO reseller_warranty(owner,sale,reason,created) VALUES(?,?,?,?)""",
                             (owner, oid, reason, int(time.time())))
            wid = db.execute("SELECT id FROM reseller_warranty WHERE owner=? AND sale=?", (owner, oid)).fetchone()["id"]
            if out.rowcount:
                self.shop.notify(db, owner, f"Partner có phiếu bảo hành demo #{wid} cho đơn #{oid}.")
            return wid

    def warranty_review(self, owner, wid, action, note):
        if action not in ("forwarded", "closed", "refund"):
            raise ShopError("Chọn cách xử lý phiếu.")
        with self.shop.connect(write=True) as db:
            row = db.execute("""SELECT w.state,o.id,o.state AS order_state,o.sale,o.cost,o.customer
                                FROM reseller_warranty w JOIN reseller_orders o ON o.id=w.sale
                                WHERE w.owner=? AND w.id=?""", (owner, wid)).fetchone()
            if not row or row["state"] == "closed":
                raise ShopError("Phiếu đã đóng hoặc không tồn tại.")
            note = text(note, 500)
            if action == "forwarded" and row["state"] == "open":
                detail = f"Partner chuyển phiếu bảo hành demo #{wid}, đơn Partner #{row['id']}.\n{note}"
                db.execute("INSERT INTO tickets(user_id,kind,details) VALUES(?,'support',?)", (owner, detail))
            if action == "refund":
                if row["order_state"] != "delivered":
                    raise ShopError("Đơn đã hoàn.")
                db.execute("UPDATE reseller_orders SET state='refunded' WHERE owner=? AND id=?", (owner, row["id"]))
                self.capital(db, owner, row["cost"], "refund", row["id"])
                db.execute("UPDATE reseller_customers SET balance=balance+? WHERE owner=? AND customer=?",
                           (row["sale"], owner, row["customer"]))
                action = "closed"
            db.execute("UPDATE reseller_warranty SET state=?,note=? WHERE owner=? AND id=?",
                       (action, note, owner, wid))

    def rental(self, owner, pid, req):
        req = request_key(req)
        with self.shop.connect(write=True) as db:
            now = int(time.time())
            prior = db.execute("SELECT plan,expires FROM reseller_rentals WHERE owner=? AND request=?",
                               (owner, req)).fetchone()
            if prior:
                if prior["plan"] != pid:
                    raise ShopError("Mã thuê đã được dùng cho gói khác.")
                return prior["expires"]
            plan = db.execute("SELECT * FROM partner_plans WHERE id=? AND active=1", (pid,)).fetchone()
            if not plan:
                raise ShopError("Gói thuê không còn mở.")
            if not plan["price"] and not plan["name"].startswith("DEMO"):
                raise ShopError("Gói này cần liên hệ H2T để báo giá.")
            last = db.execute("SELECT max(expires) AS expired FROM reseller_rentals WHERE owner=?", (owner,)).fetchone()
            expires = max(now, last["expired"] or 0) + plan["days"] * DAY
            if expires > now + 3 * 365 * DAY:
                raise ShopError("Hạn thuê vượt giới hạn demo.")
            rid = db.execute("""INSERT INTO reseller_rentals(owner,plan,name,charged,expires,request,created)
                                VALUES(?,?,?,?,?,?,?)""",
                             (owner, pid, plan["name"], plan["price"], expires, req, now)).lastrowid
            self.capital(db, owner, -plan["price"], "rental", rid)
            return expires

    @property
    def connect_enabled(self):
        return self.origin.startswith("https://") and bool(self.token_key)

    def cipher(self):
        if not self.connect_enabled:
            raise ShopError("Máy chủ chưa bật kết nối bot Partner.")
        from cryptography.fernet import Fernet
        try:
            return Fernet(self.token_key)
        except ValueError:
            raise ShopError("Máy chủ chưa cấu hình đúng khóa mã hóa bot.") from None

    def connect(self, owner, token):
        with self.bot_changes:
            return self.attach_webhook(owner, token)

    def attach_webhook(self, owner, token):
        cipher = self.cipher()
        token = text(token, 120, required=True)
        if not re.fullmatch(r"\d{6,16}:[A-Za-z0-9_-]{25,80}", token):
            raise ShopError("Token Telegram không đúng định dạng.")
        api = self.api(token)
        try:
            me = api.call("getMe", {})
            current = api.call("getWebhookInfo", {})
        except TelegramError:
            raise ShopError("Telegram không xác minh được token.") from None
        username = me.get("username", "")
        if me.get("is_bot") is not True or not username or username.casefold() == self.reserved:
            raise ShopError("Hãy dùng bot đối tác riêng.")
        tid = positive_id(me.get("id"))
        path = f"/partner/telegram/{tid}"
        url = self.origin + path
        if current.get("url") and current["url"] != url:
            raise ShopError("Bot đang dùng webhook khác. Hãy dùng bot Telegram mới dành riêng cho Partner.")
        secret = secrets.token_urlsafe(32)
        with self.shop.connect(write=True) as db:
            conflict = db.execute("SELECT * FROM reseller_bots WHERE owner=? OR tg_id=?", (owner, tid)).fetchall()
            if any(row["owner"] != owner or row["tg_id"] != tid for row in conflict):
                raise ShopError("Bot hoặc tài khoản này đã có kết nối khác.")
            db.execute("""INSERT INTO reseller_bots(owner,tg_id,username,secret_hash,encrypted_token)
                          VALUES(?,?,?,?,?) ON CONFLICT(owner) DO UPDATE SET username=excluded.username,
                          secret_hash=excluded.secret_hash,encrypted_token=excluded.encrypted_token,connected=0""",
                       (owner, tid, username, digest(secret), cipher.encrypt(token.encode()).decode()))
        try:
            api.call("setWebhook", {"url": url, "secret_token": secret,
                                    "allowed_updates": ["message", "callback_query"], "max_connections": 4})
        except TelegramError:
            raise ShopError("Telegram chưa xác nhận webhook. Thử kết nối lại với cùng token.") from None
        with self.shop.connect(write=True) as db:
            db.execute("UPDATE reseller_bots SET connected=1 WHERE owner=? AND secret_hash=?", (owner, digest(secret)))
        return username

    def disconnect(self, owner):
        with self.bot_changes:
            row = self.shop.one("SELECT * FROM reseller_bots WHERE owner=?", owner)
            if not row:
                return
            try:
                self.bot_api(row).call("deleteWebhook", {})
            except TelegramError:
                raise ShopError("Chưa ngắt được webhook Telegram.") from None
            with self.shop.connect(write=True) as db:
                db.execute("DELETE FROM reseller_bots WHERE owner=? AND secret_hash=?", (owner, row["secret_hash"]))

    def webhook_identity(self, tg_id, secret):
        row = self.shop.one("SELECT * FROM reseller_bots WHERE tg_id=? AND connected=1", tg_id)
        if not row or not secret or not hmac.compare_digest(row["secret_hash"], digest(secret)):
            return None
        if not self.shop.one("SELECT 1 FROM users WHERE id=? AND blocked=0", row["owner"]):
            return None
        return row

    def bot_api(self, row):
        from cryptography.fernet import InvalidToken
        try:
            token = self.cipher().decrypt(row["encrypted_token"].encode()).decode()
        except InvalidToken:
            raise ShopError("Không mở được token đã mã hóa. Kiểm tra khóa máy chủ hoặc kết nối lại bot.") from None
        return self.api(token)

    def receive(self, bot, update):
        owner = bot["owner"]
        api = self.bot_api(bot)
        callback = update.get("callback_query")
        message = callback.get("message") if isinstance(callback, dict) else update.get("message")
        if not isinstance(message, dict) or message.get("chat", {}).get("type") != "private":
            return
        person = callback.get("from") if callback else message.get("from")
        if not person or person.get("is_bot"):
            return
        cid = positive_id(person.get("id"))
        if message["chat"]["id"] != cid:
            return
        with self.shop.connect(write=True) as db:
            self.ensure_customer(db, owner, cid, person.get("first_name", "Khách"), person.get("username", ""))
        account = self.account(owner)
        active = self.shop.one("SELECT 1 FROM reseller_rentals WHERE owner=? AND expires>?", owner, int(time.time()))
        if not account["published"] or not active:
            if callback:
                try:
                    api.call("answerCallbackQuery", {"callback_query_id": callback["id"]})
                except TelegramError as exc:
                    if exc.code != 400:
                        raise
            api.call("sendMessage", {"chat_id": cid, "text": "Shop đang chuẩn bị mở cửa."})
            return
        data = callback.get("data", "") if callback else (message.get("text") or "")
        heading, _, args = data.strip().partition(" ")
        payload = {"chat_id": cid}
        try:
            if callback:
                try:
                    api.call("answerCallbackQuery", {"callback_query_id": callback["id"]})
                except TelegramError as exc:
                    if exc.code != 400:
                        raise
            if heading == "/wallet":
                row = self.shop.one("SELECT balance FROM reseller_customers WHERE owner=? AND customer=?", owner, cid)
                payload["text"] = f"Ví khách demo: {points(row['balance'])}. Dùng /topup để nhận điểm thử."
            elif heading == "/topup":
                state = self.customer_credit(owner, cid, DEMO_FUNDS, DEMO_FUNDS, f"telegram-credit:{cid}")
                payload["text"] = "Ví demo đã ghi nhận yêu cầu nạp điểm." if state == "pending" else "Ví demo đã nhận điểm thử một lần. Dùng /wallet."
            elif heading == "/terms":
                payload["text"] = account["terms"]
            elif heading in ("/contact", "/paysupport"):
                payload["text"] = account["support"] or "Liên hệ chủ shop để được hỗ trợ."
            elif heading == "/history":
                rows = self.shop.query("""SELECT id,product_name,sale,state FROM reseller_orders
                                          WHERE owner=? AND customer=? ORDER BY id DESC LIMIT 12""", owner, cid)
                payload["text"] = "\n".join(f"#{r['id']} · {r['product_name']} · {points(r['sale'])} · {STATES[r['state']]}" for r in rows) or "Chưa có đơn."
                payload["text"] += "\nDùng /order MÃ_ĐƠN để mở lại đơn."
            elif heading == "/order":
                order = self.shop.one("SELECT * FROM reseller_orders WHERE owner=? AND customer=? AND id=?",
                                      owner, cid, positive_id(args.strip()))
                if not order:
                    raise ShopError("Không tìm thấy đơn của bạn.")
                self.receipt(payload, account, order)
            elif heading == "/warranty":
                oid, _, reason = args.strip().partition(" ")
                wid = self.warranty_open(owner, cid, positive_id(oid), reason)
                payload["text"] = f"Đã tạo phiếu bảo hành #{wid}."
            elif heading.startswith("buy:") and callback:
                _, pid, price = heading.split(":")
                order = self.purchase(owner, cid, positive_id(pid), 1,
                                      f"telegram:{update['update_id']}", price)
                self.receipt(payload, account, order)
            else:
                items = self.catalog(owner, "", "on")
                customer = self.shop.one("SELECT discount FROM reseller_customers WHERE owner=? AND customer=?", owner, cid)
                rows = [self.quote(r, r["capital"], customer["discount"]) for r in items]
                payload["text"] = ((account["welcome"] or account["title"]) + "\n\n"
                                   "Danh mục thử nghiệm · /wallet · /topup · /history · /terms\n"
                                   "/warranty MÃ_ĐƠN LÝ_DO · /contact")
                payload["reply_markup"] = {"inline_keyboard": [
                    [button(f"{r['name'][:40]} · {points(r['sale'])}", f"buy:{r['id']}:{r['sale']}")]
                    for r in rows if r["available"]
                ]}
        except (ShopError, ValueError) as exc:
            payload["text"] = str(exc) if isinstance(exc, ShopError) else "Lựa chọn không hợp lệ."
        api.call("sendMessage", payload)

    @staticmethod
    def receipt(payload, account, order):
        if order["state"] == "refunded":
            payload["text"] = f"Đơn demo #{order['id']} đã hoàn điểm."
            return
        payload["text"] = (f"Đơn demo #{order['id']} · {points(order['sale'])}\n{order['code']}\n"
                           + (account["receipt"] or "Xem lại đơn bằng /history."))
        payload["protect_content"] = True
