import hashlib
import os
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

BRAND = "H2T ROBOSHOP"
MAX_MONEY = 1_000_000_000
MAX_QUANTITY = 100
DEMO_CREDIT = 200_000
DEMO_PREFIX = "H2T-DEMO-"
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, username TEXT NOT NULL,
    balance INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
    blocked INTEGER NOT NULL DEFAULT 0, language TEXT,
    referrer INTEGER REFERENCES users(id), state TEXT NOT NULL DEFAULT '',
    api_hash TEXT UNIQUE, cart_revision INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY, category TEXT NOT NULL, name TEXT NOT NULL,
    description TEXT NOT NULL, price INTEGER NOT NULL CHECK (price > 0),
    active INTEGER NOT NULL, tiers TEXT NOT NULL, search TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    total INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'done',
    request_key TEXT NOT NULL, input TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, request_key)
);
CREATE TABLE IF NOT EXISTS order_lines (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    name TEXT NOT NULL, price INTEGER NOT NULL, quantity INTEGER NOT NULL,
    PRIMARY KEY(order_id, product_id)
);
CREATE TABLE IF NOT EXISTS stock (
    id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
    code TEXT NOT NULL, order_id INTEGER REFERENCES orders(id),
    UNIQUE(product_id, code)
);
CREATE INDEX IF NOT EXISTS stock_available ON stock(product_id, order_id);
CREATE TABLE IF NOT EXISTS cart (
    user_id INTEGER NOT NULL REFERENCES users(id),
    product_id INTEGER NOT NULL REFERENCES products(id), quantity INTEGER NOT NULL,
    PRIMARY KEY(user_id, product_id)
);
CREATE TABLE IF NOT EXISTS deposits (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    amount INTEGER NOT NULL, memo TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending', bank_ref TEXT UNIQUE,
    note TEXT NOT NULL DEFAULT '', request_key TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, request_key)
);
CREATE TABLE IF NOT EXISTS partner_bank_ledger (
    deposit_id INTEGER PRIMARY KEY REFERENCES deposits(id), user_id INTEGER NOT NULL REFERENCES users(id),
    amount INTEGER NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS bank_receipts (
    provider_id INTEGER PRIMARY KEY, bank_ref TEXT UNIQUE, deposit_id INTEGER REFERENCES deposits(id),
    amount INTEGER NOT NULL, account TEXT NOT NULL, gateway TEXT NOT NULL,
    memo TEXT, result TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS bank_receipt_deposit ON bank_receipts(deposit_id);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    amount INTEGER NOT NULL, balance INTEGER NOT NULL, kind TEXT NOT NULL,
    reference INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, kind, reference)
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL, order_id INTEGER REFERENCES orders(id),
    details TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    note TEXT NOT NULL DEFAULT '', created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS open_refund ON tickets(order_id)
    WHERE kind = 'refund' AND status = 'pending';
CREATE TABLE IF NOT EXISTS referral_rewards (
    user_id INTEGER PRIMARY KEY REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    message TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS subscriptions (
    user_id INTEGER NOT NULL REFERENCES users(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    PRIMARY KEY(user_id, product_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS partner_codes (
    user_id INTEGER PRIMARY KEY REFERENCES users(id), code_hash TEXT NOT NULL UNIQUE,
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS partner_plans (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
    price INTEGER NOT NULL, days INTEGER NOT NULL, active INTEGER NOT NULL
);
"""

WALLET_LABELS = {"deposit": "Nạp tiền", "purchase": "Mua hàng", "refund": "Hoàn tiền",
                 "referral": "Giới thiệu", "demo_credit": "Nạp điểm demo",
                 "demo_purchase": "Mua thử", "demo_refund": "Hoàn điểm demo"}


class ShopError(ValueError):
    pass


def integer(value, lower, upper):
    if type(value) not in (int, str) or isinstance(value, str) and (
        not value.isascii() or not value.isdecimal() or len(value) > 16
    ):
        raise ShopError("Vui lòng nhập số nguyên hợp lệ.")
    result = int(value)
    if not lower <= result <= upper:
        raise ShopError(f"Giá trị phải nằm trong khoảng {lower:,} – {upper:,}.")
    return result


def positive_id(value):
    return integer(value, 1, 9_000_000_000_000_000)


def money(amount):
    return f"{amount:,} ₫".replace(",", ".")


def payment_units(amount, demo=False):
    return f"{amount:,} điểm demo".replace(",", ".") if demo else money(amount)


def normalize(value):
    value = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def load_env():
    path = Path(".env")
    if path.is_file():
        for line in path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip().isidentifier():
                os.environ.setdefault(key.strip(), value.strip())


def tier_pairs(value):
    return [tuple(map(int, item.split(":"))) for item in value.split()]


def unit_price(product, quantity):
    return next(
        (price for minimum, price in reversed(tier_pairs(product["tiers"])) if quantity >= minimum),
        product["price"],
    )


class Shop:
    def __init__(self, filename):
        self.filename = Path(filename)
        self.filename.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.filename.touch(mode=0o600, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
        self.migrate()
        self.min_deposit = integer(os.getenv("MIN_DEPOSIT", "10000"), 1, MAX_MONEY)
        self.referral_reward = integer(os.getenv("REFERRAL_REWARD", "0"), 0, MAX_MONEY)

    def migrate(self):
        with self.connect(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version < 1:
                db.execute("ALTER TABLE users ADD COLUMN demo_balance INTEGER NOT NULL DEFAULT 0 CHECK (demo_balance >= 0)")
                db.execute("ALTER TABLE products ADD COLUMN demo INTEGER NOT NULL DEFAULT 0 CHECK (demo IN (0,1))")
                db.execute("ALTER TABLE orders ADD COLUMN demo INTEGER NOT NULL DEFAULT 0 CHECK (demo IN (0,1))")
                db.execute("ALTER TABLE notifications ADD COLUMN product_id INTEGER REFERENCES products(id)")
                # Earlier deployments had visibly marked demo products. Migrate only products
                # whose existing fulfillment codes all use the reserved test prefix.
                db.execute("""UPDATE products SET demo=1 WHERE name LIKE 'DEMO · %'
                              AND NOT EXISTS (SELECT 1 FROM stock WHERE product_id=products.id
                                              AND substr(code,1,?)<>?)""", (len(DEMO_PREFIX), DEMO_PREFIX))
                db.execute("PRAGMA user_version = 1")
            if version < 2:
                db.execute("ALTER TABLE deposits ADD COLUMN target TEXT NOT NULL DEFAULT 'wallet' CHECK (target IN ('wallet','partner'))")
                for column in ("bank_name", "bank_account", "bank_holder", "bank_bin", "bank_gateway"):
                    db.execute(f"ALTER TABLE deposits ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
                db.execute("CREATE INDEX IF NOT EXISTS deposits_owner_target ON deposits(user_id,target,status)")
                db.execute("PRAGMA user_version = 2")

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.filename, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def query(self, sql, *params):
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, params)]

    def one(self, sql, *params):
        return next(iter(self.query(sql, *params)), None)

    def user(self, telegram, referral=None):
        uid = positive_id(telegram["id"])
        name = " ".join(filter(None, (telegram.get("first_name"), telegram.get("last_name"))))
        with self.connect(write=True) as db:
            referrer = db.execute("SELECT id FROM users WHERE id=? AND id<>? AND blocked=0",
                                  (referral, uid)).fetchone()
            db.execute("""INSERT INTO users(id,name,username,referrer) VALUES(?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET name=excluded.name, username=excluded.username""",
                       (uid, name[:180], telegram.get("username", "")[:80],
                        referrer["id"] if referrer else None))
            return dict(self.require_user(db, uid, check=False))

    @staticmethod
    def require_user(db, uid, check=True):
        row = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row or check and row["blocked"]:
            raise ShopError("Tài khoản không khả dụng.")
        return row

    def preferences(self, uid, *, state=None, language=None):
        with self.connect(write=True) as db:
            if state is not None:
                db.execute("UPDATE users SET state=? WHERE id=?", (state, uid))
            if language is not None:
                db.execute("UPDATE users SET language=? WHERE id=?", (language, uid))

    def products(self, *, category=None, search=None, active=True, demo=None, limit=100, offset=0):
        pattern = "%" + normalize(search or "").replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        return self.query("""SELECT p.*, (SELECT count(*) FROM stock s
                          WHERE s.product_id=p.id AND s.order_id IS NULL) AS available
                          FROM products p WHERE (?=0 OR p.active=1) AND (? IS NULL OR p.category=?)
                          AND (? IS NULL OR p.demo=?) AND p.search LIKE ? ESCAPE '!'
                          ORDER BY p.category,p.name,p.id LIMIT ? OFFSET ?""",
                          int(active), category, category, demo, demo, pattern, limit, offset)

    def product(self, pid):
        return self.one("""SELECT p.*, (SELECT count(*) FROM stock s WHERE
                        s.product_id=p.id AND s.order_id IS NULL) AS available
                        FROM products p WHERE p.id=?""", pid)

    def save_product(self, data):
        name, category, description = (str(data.get(k, "")).strip() for k in ("name", "category", "description"))
        if not 1 <= len(name) <= 120 or not 1 <= len(category) <= 60 or len(description) > 1200:
            raise ShopError("Kiểm tra tên, danh mục và mô tả sản phẩm.")
        price = integer(data.get("price"), 1, MAX_MONEY)
        tiers = str(data.get("tiers", "")).split()
        previous = (1, price + 1)
        for entry in tiers:
            minimum, sep, discount = entry.partition(":")
            if not sep:
                raise ShopError("Bậc giá dùng dạng số lượng:đơn giá.")
            pair = (integer(minimum, previous[0] + 1, MAX_QUANTITY),
                    integer(discount, 1, previous[1] - 1))
            previous = pair
        normalized_tiers = " ".join(f"{int(a)}:{int(b)}" for a, b in (x.split(":") for x in tiers))
        demo = int(data.get("demo") == "1")
        values = (category, name, description, price, int(data.get("active") == "1"), demo,
                  normalized_tiers, normalize(" ".join((name, category, description))))
        with self.connect(write=True) as db:
            if data.get("id"):
                pid = positive_id(data["id"])
                product = db.execute("SELECT demo FROM products WHERE id=?", (pid,)).fetchone()
                if product and product["demo"] != demo and db.execute(
                    "SELECT 1 FROM stock WHERE product_id=? AND order_id IS NULL", (pid,)
                ).fetchone():
                    raise ShopError("Hãy tạo sản phẩm riêng khi đổi giữa hàng demo và hàng thật có tồn kho.")
                cursor = db.execute("""UPDATE products SET category=?,name=?,description=?,price=?,
                                       active=?,demo=?,tiers=?,search=? WHERE id=?""", (*values, pid))
                if cursor.rowcount != 1:
                    raise ShopError("Sản phẩm không tồn tại.")
                return pid
            return db.execute("""INSERT INTO products(category,name,description,price,active,demo,tiers,search)
                                  VALUES(?,?,?,?,?,?,?,?)""", values).lastrowid

    def import_stock(self, pid, codes):
        lines = list(dict.fromkeys(line.strip() for line in codes.splitlines() if line.strip()))
        if not lines or len(lines) > 500 or any(len(line) > 1000 for line in lines):
            raise ShopError("Nhập từ 1–500 dòng, mỗi dòng tối đa 1.000 ký tự.")
        with self.connect(write=True) as db:
            product = db.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
            if not product:
                raise ShopError("Sản phẩm không tồn tại.")
            if any(line.startswith(DEMO_PREFIX) != bool(product["demo"]) for line in lines):
                raise ShopError(f"Mã demo phải bắt đầu bằng {DEMO_PREFIX}. Hàng thật dùng mã riêng.")
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO stock(product_id,code) VALUES(?,?)",
                           ((pid, line) for line in lines))
            count = db.total_changes - before
            if count and product["active"]:
                db.execute("""INSERT INTO notifications(user_id,message,product_id)
                              SELECT u.id, ?, ? FROM subscriptions s JOIN users u ON u.id=s.user_id
                              WHERE s.product_id=? AND u.blocked=0""",
                           (f"📦 {product['name']} vừa được nhập thêm {count} vật phẩm.", pid, pid))
            return count

    def subscribe(self, uid, pid, enabled):
        with self.connect(write=True) as db:
            self.require_user(db, uid)
            if not db.execute("SELECT 1 FROM products WHERE id=? AND active=1", (pid,)).fetchone():
                raise ShopError("Sản phẩm không tồn tại.")
            if enabled:
                db.execute("INSERT OR IGNORE INTO subscriptions VALUES(?,?)", (uid, pid))
            else:
                db.execute("DELETE FROM subscriptions WHERE user_id=? AND product_id=?", (uid, pid))

    def cart_set(self, uid, pid, quantity):
        quantity = integer(quantity, 0, MAX_QUANTITY)
        with self.connect(write=True) as db:
            self.require_user(db, uid)
            db.execute("UPDATE users SET cart_revision=cart_revision+1 WHERE id=?", (uid,))
            if not quantity:
                db.execute("DELETE FROM cart WHERE user_id=? AND product_id=?", (uid, pid))
                return
            product = db.execute("SELECT demo FROM products WHERE id=? AND active=1", (pid,)).fetchone()
            if not product:
                raise ShopError("Sản phẩm đã ngừng bán.")
            if db.execute("""SELECT 1 FROM cart c JOIN products p ON p.id=c.product_id
                              WHERE c.user_id=? AND c.product_id<>? AND p.demo<>?""",
                          (uid, pid, product["demo"])).fetchone():
                raise ShopError("Hãy mua hàng demo và hàng thật trong hai giỏ riêng.")
            db.execute("""INSERT INTO cart VALUES(?,?,?)
                          ON CONFLICT(user_id,product_id) DO UPDATE SET quantity=excluded.quantity""",
                       (uid, pid, quantity))

    @staticmethod
    def cart_items(db, uid):
        return [(row["product_id"], row["quantity"]) for row in
                db.execute("SELECT * FROM cart WHERE user_id=? ORDER BY product_id", (uid,))]

    @staticmethod
    def quote(db, items, revision=0):
        rows = []
        for pid, quantity in items:
            product = db.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
            available = db.execute("SELECT count(*) FROM stock WHERE product_id=? AND order_id IS NULL",
                                   (pid,)).fetchone()[0]
            rows.append(dict(id=pid, name=product["name"], active=product["active"], demo=product["demo"],
                             qty=quantity, available=available, price=unit_price(product, quantity)))
        signature = digest(repr((revision, [(r["id"], r["qty"], r["price"], r["demo"]) for r in rows])))[:20]
        return rows, sum(r["qty"] * r["price"] for r in rows), signature

    def cart(self, uid):
        with self.connect() as db:
            db.execute("BEGIN")
            revision = self.require_user(db, uid)["cart_revision"]
            return self.quote(db, self.cart_items(db, uid), revision)

    @staticmethod
    def ledger(db, uid, amount, kind, reference, note=""):
        demo = kind.startswith("demo_")
        column = "demo_balance" if demo else "balance"
        current = db.execute(f"SELECT {column} FROM users WHERE id=?", (uid,)).fetchone()[column]
        balance = current + amount
        if balance < 0:
            if demo:
                raise ShopError("Ví demo chưa đủ điểm. Dùng /demo để nhận điểm thử lần đầu.")
            raise ShopError("Số dư không đủ. Hãy nạp thêm tiền vào ví.")
        db.execute(f"UPDATE users SET {column}=? WHERE id=?", (balance, uid))
        db.execute("INSERT INTO ledger(user_id,amount,balance,kind,reference,note) VALUES(?,?,?,?,?,?)",
                   (uid, amount, balance, kind, reference, note))

    @staticmethod
    def notify(db, uid, message):
        db.execute("INSERT INTO notifications(user_id,message) VALUES(?,?)", (uid, message))

    def claim_demo(self, uid):
        with self.connect(write=True) as db:
            self.require_user(db, uid)
            if not db.execute("SELECT 1 FROM products WHERE demo=1 AND active=1").fetchone():
                raise ShopError("Chưa có sản phẩm demo.")
            if db.execute("SELECT 1 FROM ledger WHERE user_id=? AND kind='demo_credit'", (uid,)).fetchone():
                return False
            self.ledger(db, uid, DEMO_CREDIT, "demo_credit", 0)
            return True

    def partner_code(self, uid):
        code = secrets.token_urlsafe(18)
        with self.connect(write=True) as db:
            self.require_user(db, uid)
            db.execute("""INSERT INTO partner_codes VALUES(?,?,?) ON CONFLICT(user_id)
                          DO UPDATE SET code_hash=excluded.code_hash,expires=excluded.expires""",
                       (uid, digest(code), int(time.time()) + 600))
        return code

    def save_partner_plan(self, data):
        name = data.get("name", "").strip()
        description = data.get("description", "").strip()
        if not 1 <= len(name) <= 100 or len(description) > 600:
            raise ShopError("Tên gói cần từ 1–100 ký tự, mô tả tối đa 600 ký tự.")
        price = integer(data.get("price"), 0, MAX_MONEY)
        days = integer(data.get("days"), 1, 365)
        values = name, description, price, days, int(data.get("active") == "1")
        with self.connect(write=True) as db:
            if data.get("id"):
                count = db.execute("""UPDATE partner_plans SET name=?,description=?,price=?,days=?,active=?
                                      WHERE id=?""", (*values, positive_id(data["id"]))).rowcount
                if not count:
                    raise ShopError("Gói thuê không tồn tại.")
            else:
                db.execute("INSERT INTO partner_plans(name,description,price,days,active) VALUES(?,?,?,?,?)", values)

    def partner_request(self, code, pid, details):
        code, details = code.strip(), details.strip()
        if len(code) != 24 or not 1 <= len(details) <= 560:
            raise ShopError("Nhập mã từ /portal và mô tả nhu cầu từ 1–560 ký tự.")
        with self.connect(write=True) as db:
            key = digest(code)
            account = db.execute("SELECT user_id FROM partner_codes WHERE code_hash=? AND expires>?",
                                 (key, int(time.time()))).fetchone()
            if not account:
                raise ShopError("Mã đã dùng hoặc đã hết hạn. Gõ /portal để nhận mã mới.")
            uid = account["user_id"]
            self.require_user(db, uid)
            plan = db.execute("SELECT * FROM partner_plans WHERE id=? AND active=1", (pid,)).fetchone()
            if not plan:
                raise ShopError("Gói thuê không còn mở.")
            price = money(plan["price"]) if plan["price"] else "Báo giá theo yêu cầu"
            summary = f'Gói {plan["name"]} · {plan["days"]} ngày · {price}\n{details}'
            tid = db.execute("INSERT INTO tickets(user_id,kind,details) VALUES(?,'rent',?)",
                             (uid, summary)).lastrowid
            db.execute("DELETE FROM partner_codes WHERE code_hash=?", (key,))
            self.notify(db, uid, f"Đã nhận yêu cầu thuê bot #{tid}. Shop sẽ phản hồi qua Telegram.")
            return tid

    def purchase(self, uid, request_key, *, signature=None, items=None, maximum=None):
        request_input = signature if items is None else repr((items, maximum))
        with self.connect(write=True) as db:
            user = self.require_user(db, uid)
            old = db.execute("SELECT id,input FROM orders WHERE user_id=? AND request_key=?",
                             (uid, request_key)).fetchone()
            if old:
                if old["input"] != request_input:
                    raise ShopError("Mã yêu cầu đã được dùng cho nội dung khác.")
                return old["id"]
            use_cart = items is None
            if use_cart:
                items = self.cart_items(db, uid)
            if not items:
                raise ShopError("Giỏ hàng đang trống.")
            if len(items) > 30:
                raise ShopError("Mỗi đơn tối đa 30 loại vật phẩm.")
            for pid, quantity in items:
                positive_id(pid)
                integer(quantity, 1, MAX_QUANTITY)
                if not db.execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone():
                    raise ShopError("Sản phẩm không tồn tại.")
            rows, total, current_signature = self.quote(db, items, user["cart_revision"])
            kinds = {row["demo"] for row in rows}
            if len(kinds) != 1 or (not use_cart and 1 in kinds):
                raise ShopError("Mua hàng demo trong giỏ Telegram và tách khỏi hàng thật.")
            demo = kinds.pop()
            if use_cart and current_signature != signature:
                raise ShopError("Giỏ hàng hoặc giá đã thay đổi. Hãy mở lại giỏ hàng.")
            if maximum is not None and total > maximum:
                raise ShopError("Tổng tiền vượt mức đã xác nhận.")
            for row in rows:
                if not row["active"] or row["qty"] > row["available"]:
                    raise ShopError(f'{row["name"]} đã ngừng bán hoặc không đủ hàng.')
            oid = db.execute("INSERT INTO orders(user_id,total,request_key,input,demo) VALUES(?,?,?,?,?)",
                             (uid, total, request_key, request_input, demo)).lastrowid
            self.ledger(db, uid, -total, "demo_purchase" if demo else "purchase", oid)
            for row in rows:
                db.execute("INSERT INTO order_lines VALUES(?,?,?,?,?)",
                           (oid, row["id"], row["name"], row["price"], row["qty"]))
                db.execute("""UPDATE stock SET order_id=? WHERE id IN
                              (SELECT id FROM stock WHERE product_id=? AND order_id IS NULL
                               ORDER BY id LIMIT ?)""", (oid, row["id"], row["qty"]))
            if use_cart:
                db.execute("DELETE FROM cart WHERE user_id=?", (uid,))
                db.execute("UPDATE users SET cart_revision=cart_revision+1 WHERE id=?", (uid,))
            return oid

    def order(self, uid, oid):
        order = self.one("SELECT * FROM orders WHERE user_id=? AND id=?", uid, oid)
        if not order:
            raise ShopError("Không tìm thấy đơn hàng của bạn.")
        order["lines"] = self.query("SELECT * FROM order_lines WHERE order_id=?", oid)
        if order["status"] == "done":
            for line in order["lines"]:
                line["codes"] = [row["code"] for row in self.query(
                    "SELECT code FROM stock WHERE order_id=? AND product_id=? ORDER BY id",
                    oid, line["product_id"])]
        return order

    def deposit(self, uid, amount, request_key, *, target="wallet", bank=None):
        amount = integer(amount, self.min_deposit, MAX_MONEY)
        fields = bank or {}
        bank_details = tuple(fields.get(k, "") for k in ("bank_name", "bank_account", "bank_holder", "bank_bin", "bank_gateway"))
        if target not in ("wallet", "partner"):
            raise ShopError("Ví nạp không hợp lệ.")
        with self.connect(write=True) as db:
            self.require_user(db, uid)
            row = db.execute("SELECT * FROM deposits WHERE user_id=? AND request_key=?",
                             (uid, request_key)).fetchone()
            if row:
                if row["target"] != target or row["amount"] != amount:
                    raise ShopError("Yêu cầu nạp này đã dùng cho giao dịch khác.")
                return dict(row)
            pending = db.execute("SELECT count(*) FROM deposits WHERE user_id=? AND target=? AND status='pending'",
                                 (uid, target)).fetchone()[0]
            if pending >= 10:
                raise ShopError("Ví này có 10 yêu cầu đang chờ. Hãy hủy yêu cầu chưa chuyển khoản.")
            memo = "H2T" + secrets.token_hex(6).upper()
            did = db.execute("""INSERT INTO deposits(user_id,amount,memo,request_key,target,bank_name,
                                bank_account,bank_holder,bank_bin,bank_gateway) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                             (uid, amount, memo, request_key, target, *bank_details)).lastrowid
            return dict(db.execute("SELECT * FROM deposits WHERE id=?", (did,)).fetchone())

    def cancel_deposit(self, uid, did, target="wallet"):
        with self.connect(write=True) as db:
            self.require_user(db, uid)
            if not db.execute("""SELECT 1 FROM deposits WHERE id=? AND user_id=? AND target=?
                                 AND status='pending'""", (did, uid, target)).fetchone():
                raise ShopError("Yêu cầu đã được xử lý hoặc không tồn tại.")
            if db.execute("""SELECT 1 FROM bank_receipts WHERE deposit_id=? AND result NOT IN
                             ('wrong_account','destination_changed')""", (did,)).fetchone():
                raise ShopError("Đã ghi nhận giao dịch ngân hàng. Liên hệ hỗ trợ để đối soát.")
            db.execute("UPDATE deposits SET status='cancelled' WHERE id=?", (did,))

    def _settle_deposit(self, db, row, approve, bank_ref, note):
        did, uid = row["id"], row["user_id"]
        db.execute("UPDATE deposits SET status=?,bank_ref=?,note=? WHERE id=?",
                   ("approved" if approve else "rejected", bank_ref if approve else None, note, did))
        if approve and row["target"] == "partner":
            db.execute("INSERT INTO partner_bank_ledger(deposit_id,user_id,amount) VALUES(?,?,?)",
                       (did, uid, row["amount"]))
        elif approve:
            self.ledger(db, uid, row["amount"], "deposit", did, bank_ref)
            referrer = db.execute("SELECT referrer FROM users WHERE id=?", (uid,)).fetchone()[0]
            if referrer and self.referral_reward and db.execute(
                "INSERT OR IGNORE INTO referral_rewards VALUES(?)", (uid,)
            ).rowcount:
                self.ledger(db, referrer, self.referral_reward, "referral", uid)
                self.notify(db, referrer, f"🎁 Thưởng giới thiệu {money(self.referral_reward)}.")
        status = "đã được duyệt" if approve else "đã bị từ chối"
        wallet = "Ví vốn Partner VND" if row["target"] == "partner" else "Ví Telegram"
        self.notify(db, uid, f'{wallet}: khoản nạp {row["memo"]} ({money(row["amount"])}) {status}.\n{note}'.strip())

    def review_deposit(self, did, approve, bank_ref, note):
        bank_ref, note = bank_ref.strip().upper(), note.strip()[:500]
        if approve and not 3 <= len(bank_ref) <= 100:
            raise ShopError("Cần nhập mã giao dịch trên sao kê ngân hàng.")
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM deposits WHERE id=?", (did,)).fetchone()
            if not row or row["status"] != "pending":
                raise ShopError("Yêu cầu nạp đã được xử lý hoặc không tồn tại.")
            if approve:
                if db.execute("SELECT 1 FROM deposits WHERE bank_ref=?", (bank_ref,)).fetchone():
                    raise ShopError("Mã giao dịch ngân hàng đã được dùng.")
                receipt = db.execute("SELECT * FROM bank_receipts WHERE bank_ref=?", (bank_ref,)).fetchone()
                if receipt and (receipt["deposit_id"] not in (None, did) or receipt["amount"] != row["amount"]
                                or row["bank_account"] and row["bank_account"] != receipt["account"]
                                or row["bank_gateway"] and row["bank_gateway"] != receipt["gateway"]):
                    raise ShopError("Giao dịch ngân hàng đã lưu không khớp yêu cầu nạp.")
                if receipt:
                    db.execute("UPDATE bank_receipts SET deposit_id=?,result='manual' WHERE bank_ref=?",
                               (did, bank_ref))
            self._settle_deposit(db, row, approve, bank_ref, note)

    def reconcile_deposit(self, event, *, account, gateway):
        with self.connect(write=True) as db:
            reference = event["reference"]
            prior = db.execute("SELECT 1 FROM bank_receipts WHERE provider_id=? OR bank_ref=?",
                               (event["id"], reference)).fetchone()
            if prior:
                return "duplicate"
            row = db.execute("SELECT * FROM deposits WHERE memo=?", (event["memo"],)).fetchone()
            settled = db.execute("SELECT id FROM deposits WHERE bank_ref=?", (reference,)).fetchone()
            if settled:
                result = "duplicate"
            elif event["account"] != account or event["gateway"] != gateway:
                result = "wrong_account"
            elif not row:
                result = "unmatched"
            elif not reference:
                result = "missing_ref"
            elif row["status"] != "pending":
                result = "closed_request"
            elif row["bank_account"] != account or row["bank_gateway"] != gateway:
                result = "destination_changed"
            elif row["amount"] != event["amount"]:
                result = "amount_mismatch"
            elif not db.execute("SELECT 1 FROM users WHERE id=? AND blocked=0", (row["user_id"],)).fetchone():
                result = "blocked_user"
            else:
                result = "credited"
                self._settle_deposit(db, row, True, reference, "Đã đối soát tự động qua SePay.")
            db.execute("""INSERT INTO bank_receipts(provider_id,bank_ref,deposit_id,amount,account,gateway,memo,result)
                          VALUES(?,?,?,?,?,?,?,?)""",
                       (event["id"], reference, row["id"] if row else None, event["amount"], event["account"],
                        event["gateway"], event["memo"], result))
            return result

    def ticket(self, uid, kind, details, oid=None):
        details = details.strip()
        if not 1 <= len(details) <= 800:
            raise ShopError("Nội dung cần từ 1–800 ký tự.")
        with self.connect(write=True) as db:
            self.require_user(db, uid)
            if kind == "refund":
                order = db.execute("SELECT * FROM orders WHERE user_id=? AND id=?", (uid, oid)).fetchone()
                if not order or order["status"] != "done":
                    raise ShopError("Đơn này không thể gửi yêu cầu hoàn tiền.")
                if db.execute("SELECT 1 FROM tickets WHERE order_id=? AND status='pending'", (oid,)).fetchone():
                    raise ShopError("Đơn này đã có yêu cầu hoàn tiền đang chờ.")
            return db.execute("INSERT INTO tickets(user_id,kind,order_id,details) VALUES(?,?,?,?)",
                              (uid, kind, oid, details)).lastrowid

    def review_ticket(self, tid, approve, note):
        note = note.strip()[:500]
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
            if not row or row["status"] != "pending":
                raise ShopError("Yêu cầu đã được xử lý hoặc không tồn tại.")
            uid = row["user_id"]
            if row["kind"] == "refund" and approve:
                oid = row["order_id"]
                order = db.execute("SELECT * FROM orders WHERE id=? AND status='done'", (oid,)).fetchone()
                if not order:
                    raise ShopError("Đơn đã được hoàn tiền.")
                db.execute("UPDATE orders SET status='refunded' WHERE id=?", (oid,))
                self.ledger(db, uid, order["total"], "demo_refund" if order["demo"] else "refund", oid, note)
            status = "đã được duyệt" if approve else "đã bị từ chối"
            db.execute("UPDATE tickets SET status=?,note=? WHERE id=?",
                       ("approved" if approve else "rejected", note, tid))
            self.notify(db, uid, f"Yêu cầu #{tid} {status}.\n{note}".strip())

    def api_key(self, uid, enabled):
        key = "h2t_" + secrets.token_urlsafe(32) if enabled else None
        with self.connect(write=True) as db:
            self.require_user(db, uid)
            db.execute("UPDATE users SET api_hash=? WHERE id=?", (digest(key) if key else None, uid))
        return key

    def set_block(self, uid, blocked):
        with self.connect(write=True) as db:
            self.require_user(db, uid, check=False)
            db.execute("UPDATE users SET blocked=? WHERE id=?", (blocked, uid))
