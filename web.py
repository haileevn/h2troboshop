import hmac
import json
import os
import re
import secrets
import threading
import time
from html import escape
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from bank_payments import BankConfig, WEBHOOK_PATH, qr_png, sepay_event
from shop import BRAND, MAX_MONEY, MAX_QUANTITY, WALLET_LABELS, ShopError, digest, integer, money, payment_units, positive_id

TABS = {
    "/": "Tổng quan", "/products": "Sản phẩm", "/deposits": "Nạp tiền",
    "/orders": "Đơn hàng", "/users": "Tài khoản", "/tickets": "Yêu cầu", "/partners": "Gói thuê bot",
}
STATUS = {
    "pending": "Đang chờ", "done": "Đã giao", "approved": "Đã duyệt",
    "rejected": "Từ chối", "refunded": "Đã hoàn", "cancelled": "Đã hủy",
}
RECEIPT_STATUS = {"credited": "Đã cộng ví", "manual": "Đã duyệt thủ công", "duplicate": "Trùng giao dịch",
                  "amount_mismatch": "Lệch số tiền", "unmatched": "Thiếu mã khớp", "wrong_account": "Sai tài khoản nhận",
                  "closed_request": "Yêu cầu đã đóng", "destination_changed": "Thông tin nhận khác",
                  "blocked_user": "Tài khoản khách bị khóa", "missing_ref": "Thiếu mã sao kê"}
KINDS = {"deposit": "Nạp tiền", "purchase": "Mua hàng", "refund": "Hoàn tiền",
         "referral": "Giới thiệu", "support": "Hỗ trợ", "rent": "Thuê bot"}
STYLE = Path(__file__).with_name("admin.css")
PARTNER_STYLE = Path(__file__).with_name("partner.css")
PARTNER_LOGIN_SCRIPT = Path(__file__).with_name("partner-login.js")


def esc(value):
    return escape(str(value if value is not None else ""), quote=True)


def badge(state):
    return f'<span class="status {esc(state)}">{esc(STATUS.get(state, state))}</span>'


def table(headers, rows):
    if not rows:
        return '<div class="empty">Chưa có dữ liệu.</div>'
    head = "".join(f"<th scope=col>{esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def link(path, text, css=""):
    return f'<a href="{esc(path)}" class="{esc(css)}">{esc(text)}</a>'


def field(label, name, value="", *, kind="text", required=False, attrs=""):
    extra = " required" if required else ""
    if kind == "textarea":
        control = f'<textarea name="{esc(name)}" {attrs}{extra}>{esc(value)}</textarea>'
    else:
        control = f'<input type="{kind}" name="{esc(name)}" value="{esc(value)}" {attrs}{extra}>'
    return f'<label>{esc(label)}{control}</label>'


class Admin:
    def __init__(self, shop, password):
        self.shop = shop
        self.password_hash = digest(password)
        self.secure = os.getenv("SECURE_COOKIE", "0") == "1"
        self.origin = os.getenv("ADMIN_ORIGIN", "").rstrip("/")
        self.bank = BankConfig.load()
        self.sepay_key = os.getenv("SEPAY_WEBHOOK_KEY", "").strip()
        self.signing_key = secrets.token_bytes(32)
        self.login_lock = threading.Lock()
        self.attempts = []
        from partner_views import PartnerWeb
        self.partner = PartnerWeb(self)

    def csrf(self, session):
        return hmac.digest(self.signing_key, session.encode(), "sha256").hex()

    def page(self, path, title, content, session=None, notice=""):
        nav = ""
        if session:
            nav = '<aside><a class="brand" href="/"><i>H₂</i><span>H2T<strong>ROBOSHOP</strong></span></a><nav aria-label="Quản trị">'
            for url, label in TABS.items():
                nav += link(url, label, "selected" if path == url or url == "/products" and path == "/product" else "")
            nav += '</nav>' + self.form(session, "logout", {}, '<button class="quiet">Đăng xuất</button>') + '</aside>'
        flash = f'<p class="notice" role="status">{esc(notice)}</p>' if notice else ""
        return (
            '<!doctype html><html lang="vi"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)} · {BRAND}</title><link rel="stylesheet" href="/admin.css"></head>'
            f'<body class="{"layout" if session else "signin"}">{nav}<main>'
            + ('<div class="admin-top"><span>H2T ROBOSHOP / Quản trị</span>' + link("/partner", "Cổng đối tác") + '</div>' if session else '') +
            f'<header><h1>{esc(title)}</h1></header>'
            f'{flash}{content}</main></body></html>'
        )

    def form(self, session, action, hidden, contents, css=""):
        fields = {"csrf": self.csrf(session), "action": action, **hidden}
        inputs = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in fields.items())
        return f'<form method="post" action="/admin" class="{esc(css)}">{inputs}{contents}</form>'

    def login_form(self, notice=""):
        password = field("Mật khẩu quản trị", "password", kind="password", required=True,
                         attrs='autocomplete="current-password"')
        return self.page("/login", "Đăng nhập quản trị",
                         f'<form method="post" action="/login" class="panel fields">{password}'
                         '<button>Đăng nhập</button></form>', notice=notice)

    def partner_page(self, notice=""):
        plans = self.shop.query("SELECT * FROM partner_plans WHERE active=1 ORDER BY price,id")
        if not plans:
            return self.partner.shell("Gói thuê đối tác", '<div class="empty">Chưa có gói thuê đang mở. '
                             'Gõ /rentbot trong Telegram để trao đổi với shop.</div>', notice=notice)
        cards = []
        for plan in plans:
            price = money(plan["price"]) if plan["price"] else "Báo giá theo yêu cầu"
            cards.append(f'<article class="panel"><h2>{esc(plan["name"])}</h2>'
                         f'<p><strong>{price} · {plan["days"]} ngày</strong></p>'
                         f'<p>{esc(plan["description"])}</p></article>')
        options = "".join(f'<option value="{p["id"]}">{esc(p["name"])}</option>' for p in plans)
        content = ('<div class="metrics">' + "".join(cards) + '</div>'
                   '<p>Gõ /portal trong bot Telegram để nhận mã gửi yêu cầu dùng một lần.</p>'
                   '<form method="post" action="/partner/request" class="panel fields">'
                   f'<label>Gói thuê<select name="plan_id" required>{options}</select></label>'
                   + field("Mã gửi yêu cầu", "code", required=True, attrs='maxlength="24" autocomplete="off"')
                   + field("Nhu cầu sử dụng", "details", kind="textarea", required=True, attrs='maxlength="560"')
                   + '<button>Gửi yêu cầu thuê</button></form>')
        return self.partner.shell("Gói thuê đối tác", content, notice=notice)

    def edit_plan(self, session, plan):
        plan_id = plan.get("id", "")
        name = plan.get("name", "")
        fields = (field("Tên gói", "name", name, required=True, attrs="maxlength=100"),
                  field("Thời hạn (ngày)", "days", plan.get("days", 30), kind="number", required=True, attrs="min=1 max=365"),
                  field("Giá VND (0 để báo giá)", "price", plan.get("price", 0), kind="number", required=True,
                        attrs=f"min=0 max={MAX_MONEY}"),
                  field("Mô tả", "description", plan.get("description", ""), kind="textarea", attrs="maxlength=600"),
                  '<label class="check"><input type="checkbox" name="active" value="1" ' +
                  ("checked" if plan.get("active", 1) else "") + '> Mở nhận yêu cầu</label>')
        return self.form(session, "partner_plan", {"id": plan_id}, "".join(fields) +
                         ('<button>Lưu gói</button>' if plan_id else '<button>Thêm gói</button>'), "panel fields")

    def section(self, path, params, session):
        page = integer(params.get("page", "0"), 0, 100000)
        uid = positive_id(params["uid"]) if params.get("uid") else None
        offset = page * 25
        where = "WHERE (? IS NULL OR user_id=?)"
        s = self.shop
        title = TABS.get(path, "Sản phẩm")
        if path == "/":
            stats = (
                ("Tài khoản", "SELECT count(*) n FROM users", False),
                ("Ví khách hàng", "SELECT coalesce(sum(balance),0) n FROM users", True),
                ("Đơn thật đã giao", "SELECT count(*) n FROM orders WHERE status='done' AND demo=0", False),
                ("Nạp đang chờ", "SELECT count(*) n FROM deposits WHERE status='pending'", False),
            )
            cards = []
            for label, sql, currency in stats:
                n = s.one(sql)["n"]
                cards.append(f'<article class="metric"><span>{label}</span><strong>{money(n) if currency else n}</strong></article>')
            recent = s.query("SELECT * FROM orders ORDER BY id DESC LIMIT 8")
            return title, '<div class="metrics">' + "".join(cards) + '</div><section class="panel"><h2>Đơn gần đây</h2>' + table(
                ("Đơn", "Khách hàng", "Tổng tiền", "Trạng thái", "Ngày tạo"),
                [self.order_row(row) for row in recent]) + "</section>"
        if path == "/product":
            pid = positive_id(params["id"]) if params.get("id") else None
            product = s.product(pid) if pid else {}
            if product is None:
                raise ShopError("Sản phẩm không tồn tại.")
            fields = (
                field("Tên sản phẩm", "name", product.get("name"), required=True, attrs="maxlength=120"),
                field("Danh mục", "category", product.get("category"), required=True, attrs="maxlength=60"),
                field("Đơn giá (VND)", "price", product.get("price"), kind="number", required=True,
                      attrs=f"min=1 max={MAX_MONEY}"),
                field("Giá theo số lượng", "tiers", product.get("tiers"), attrs='placeholder="10:45000 25:40000"'),
                field("Mô tả", "description", product.get("description"), kind="textarea", attrs="maxlength=1200"),
                '<label class="check"><input type="checkbox" name="active" value="1" ' +
                ("checked" if product.get("active", 1) else "") + '> Hiển thị trong Telegram</label>',
                '<label class="check"><input type="checkbox" name="demo" value="1" ' +
                ("checked" if product.get("demo") else "") + '> Chỉ nhận điểm demo</label>',
            )
            html = self.form(session, "product", {"id": pid or ""}, "".join(fields) +
                             '<button>Lưu sản phẩm</button>', "panel fields")
            if pid:
                html += '<section class="panel"><h2>Kho · ' + str(product["available"]) + ' vật phẩm còn lại</h2>'
                html += self.form(session, "stock", {"id": pid}, field(
                    "Mỗi dòng là một mã hoặc một nội dung giao hàng", "codes", kind="textarea",
                    required=True, attrs='rows="6"') + '<button>Nhập kho</button>', "fields")
                html += "</section>"
            return product.get("name", "Thêm sản phẩm"), html
        if path == "/products":
            products = s.products(active=False, search=params.get("q", "")[:100], limit=26, offset=offset)
            toolbar = '<div class="toolbar"><form method="get" class="search">' + field(
                "Tìm sản phẩm", "q", params.get("q"), attrs="maxlength=100") + (
                '<button class="secondary">Tìm</button></form>' + link("/product", "Thêm sản phẩm", "button") + "</div>"
            )
            content = toolbar + table(("Sản phẩm", "Danh mục", "Giá", "Trong kho", "Hiển thị"),
                [(link(f'/product?id={p["id"]}', p["name"]), esc(p["category"]), payment_units(p["price"], p["demo"]),
                  str(p["available"]), "Có" if p["active"] else "Ẩn") for p in products[:25]])
            count = len(products)
        elif path == "/deposits":
            records = s.query(f"""SELECT * FROM deposits {where} ORDER BY status<>'pending',id DESC
                                 LIMIT 26 OFFSET ?""", uid, uid, offset)
            content = table(("Yêu cầu nạp", "Khách hàng", "Số tiền", "Trạng thái", "Đối soát"),
                [self.deposit_row(row, session) for row in records[:25]])
            receipts = s.query("""SELECT b.* FROM bank_receipts b LEFT JOIN deposits d ON d.id=b.deposit_id
                                 WHERE (? IS NULL OR d.user_id=?) ORDER BY b.created DESC,b.provider_id DESC LIMIT 30""", uid, uid)
            content += '<section class="panel"><h2>30 giao dịch gần nhất từ SePay</h2>' + table(
                ("Mã trên sao kê", "Yêu cầu", "Tiền thực nhận", "Đối soát"),
                [(esc(r["bank_ref"] or f'SePay #{r["provider_id"]}'), esc(r["memo"] or "—"), money(r["amount"]), esc(RECEIPT_STATUS[r["result"]]))
                 for r in receipts]) + "</section>"
            count = len(records)
        elif path == "/orders":
            oid = positive_id(params["id"]) if params.get("id") else None
            if oid:
                summary = s.one("SELECT user_id FROM orders WHERE id=?", oid)
                if not summary:
                    raise ShopError("Đơn hàng không tồn tại.")
                order = s.order(summary["user_id"], oid)
                return f"Đơn #{oid}", '<section class="panel">' + table(
                    ("Sản phẩm", "Số lượng", "Đơn giá"),
                    [(esc(row["name"]), str(row["quantity"]), payment_units(row["price"], order["demo"])) for row in order["lines"]]
                ) + f'<p><strong>{payment_units(order["total"], order["demo"])}</strong> · {badge(order["status"])}</p></section>'
            records = s.query(f"SELECT * FROM orders {where} ORDER BY id DESC LIMIT 26 OFFSET ?", uid, uid, offset)
            content = table(("Đơn", "Khách hàng", "Tổng tiền", "Trạng thái", "Ngày tạo"),
                            [self.order_row(row) for row in records[:25]])
            count = len(records)
        elif path == "/users":
            search = params.get("q", "")[:100]
            pattern = "%" + search.lstrip("@") + "%"
            records = s.query("""SELECT * FROM users WHERE (cast(id AS TEXT) LIKE ? OR name LIKE ?
                                 OR username LIKE ?) AND (? IS NULL OR id=?)
                                 ORDER BY id DESC LIMIT 26 OFFSET ?""", pattern, pattern, pattern, uid, uid, offset)
            toolbar = '<div class="toolbar"><form method="get" class="search">' + field(
                "Tìm theo tên hoặc Telegram ID", "q", search, attrs="maxlength=100") + (
                '<button class="secondary">Tìm</button></form></div>'
            )
            content = toolbar + table(("Khách hàng", "Số dư", "Trạng thái", "Hoạt động", "Quản lý"), [
                self.user_row(row, session) for row in records[:25]
            ])
            if uid:
                changes = s.query("SELECT * FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT 50", uid)
                content += '<section class="panel"><h2>50 giao dịch ví gần nhất</h2>' + table(
                    ("Giao dịch", "Biến động", "Số dư", "Ngày tạo"), [
                        (esc(WALLET_LABELS[r["kind"]]), payment_units(r["amount"], r["kind"].startswith("demo_")),
                         payment_units(r["balance"], r["kind"].startswith("demo_")), esc(r["created"])) for r in changes
                    ]) + "</section>"
            count = len(records)
        elif path == "/partners":
            plans = s.query("SELECT * FROM partner_plans ORDER BY id DESC LIMIT 26 OFFSET ?", offset)
            content = link("/partner", "Xem cổng đối tác", "button secondary") + '<h2>Thêm gói thuê</h2>'
            content += self.edit_plan(session, {})
            content += "".join(f'<h2>{esc(plan["name"])}</h2>' + self.edit_plan(session, plan) for plan in plans[:25])
            count = len(plans)
        else:
            records = s.query(f"""SELECT * FROM tickets {where} ORDER BY status<>'pending',id DESC
                                  LIMIT 26 OFFSET ?""", uid, uid, offset)
            content = table(("Yêu cầu", "Khách hàng", "Nội dung", "Trạng thái", "Xử lý"),
                            [self.ticket_row(row, session) for row in records[:25]])
            count = len(records)
        pager = []
        for enabled, destination, label in ((page > 0, page - 1, "Trang trước"), (count > 25, page + 1, "Trang sau")):
            if enabled:
                query = {k: v for k, v in params.items() if k in ("q", "uid")}
                query["page"] = destination
                pager.append(link(path + "?" + urlencode(query), label, "button secondary"))
        if pager:
            content += '<div class="pager">' + "".join(pager) + "</div>"
        return title, content

    @staticmethod
    def order_row(row):
        return (link(f'/orders?id={row["id"]}', f'#{row["id"]}'),
                link(f'/users?uid={row["user_id"]}', row["user_id"]), payment_units(row["total"], row["demo"]),
                badge(row["status"]), esc(row["created"]))

    def deposit_row(self, row, session):
        controls = esc(row["bank_ref"]) + "<br>" + esc(row["note"])
        if row["status"] == "pending":
            inputs = field("Mã giao dịch trên sao kê", "bank_ref", attrs="maxlength=100")
            inputs += field("Ghi chú", "note", attrs="maxlength=500")
            inputs += ('<div class="actions"><button name="decision" value="approve">Xác nhận đã nhận</button>'
                       '<button class="secondary" name="decision" value="reject">Từ chối</button></div>')
            controls = self.form(session, "deposit", {"id": row["id"]}, inputs, "fields compact")
        wallet = "Ví vốn Partner" if row["target"] == "partner" else "Ví Telegram"
        return (f'<strong>{esc(row["memo"])}</strong><br><small>{wallet} · {esc(row["created"])}</small>',
                link(f'/users?uid={row["user_id"]}', row["user_id"]), money(row["amount"]),
                badge(row["status"]), controls)

    def user_row(self, row, session):
        uid = row["id"]
        controls = self.form(session, "block", {"id": uid, "blocked": 1 - row["blocked"]},
                             '<button class="secondary">' + ("Mở khóa" if row["blocked"] else "Khóa mua hàng") + "</button>")
        return (link(f"/users?uid={uid}", row["name"] or uid) +
                f'<br><small>{esc(row["username"])} · {uid}</small>', money(row["balance"]) +
                (f'<br><small>{payment_units(row["demo_balance"], True)}</small>' if row["demo_balance"] else ""),
                "Đang khóa" if row["blocked"] else "Hoạt động",
                link(f"/orders?uid={uid}", "Đơn") + " · " + link(f"/deposits?uid={uid}", "Nạp"), controls)

    def ticket_row(self, row, session):
        controls = esc(row["note"])
        if row["status"] == "pending":
            label = "Hoàn tiền vào ví" if row["kind"] == "refund" else "Chấp nhận"
            inputs = field("Phản hồi", "note", attrs="maxlength=500")
            inputs += (f'<div class="actions"><button name="decision" value="approve">{label}</button>'
                       '<button class="secondary" name="decision" value="reject">Từ chối</button></div>')
            controls = self.form(session, "ticket", {"id": row["id"]}, inputs, "fields compact")
        order = "<br>" + link(f'/orders?id={row["order_id"]}', f'Đơn #{row["order_id"]}') if row["order_id"] else ""
        return (f'#{row["id"]} · {KINDS[row["kind"]]}{order}',
                link(f'/users?uid={row["user_id"]}', row["user_id"]), esc(row["details"]),
                badge(row["status"]), controls)

    def apply(self, data):
        action = data.get("action")
        decision = data.get("decision")
        if action == "product":
            return f'/product?id={self.shop.save_product(data)}', "Đã lưu sản phẩm."
        if action == "partner_plan":
            self.shop.save_partner_plan(data)
            return "/partners", "Đã lưu gói thuê."
        pid = positive_id(data.get("id"))
        if action == "stock":
            count = self.shop.import_stock(pid, data.get("codes", ""))
            return f"/product?id={pid}", f"Đã nhập {count} mã mới."
        if action == "block":
            self.shop.set_block(pid, integer(data.get("blocked"), 0, 1))
            return f"/users?uid={pid}", "Đã cập nhật tài khoản."
        if decision not in ("approve", "reject"):
            raise ShopError("Chọn cách xử lý yêu cầu.")
        approve = decision == "approve"
        if action == "deposit":
            self.shop.review_deposit(pid, approve, data.get("bank_ref", ""), data.get("note", ""))
            return "/deposits", "Đã xử lý yêu cầu nạp tiền."
        if action == "ticket":
            self.shop.review_ticket(pid, approve, data.get("note", ""))
            return "/tickets", "Đã xử lý yêu cầu."
        raise ShopError("Thao tác không hợp lệ.")


class Handler(BaseHTTPRequestHandler):
    server_version = "H2T"
    sys_version = ""

    @property
    def admin(self):
        return self.server.admin

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, _format, *_args):
        return

    def send(self, content, status=200, kind="text/html; charset=utf-8", headers=(), *, login_script=False):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        policy = "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        if login_script:
            policy += "; script-src 'self'"
        self.send_header("Content-Security-Policy", policy)
        body = content if isinstance(content, bytes) else content.encode("utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, path, cookie=None, notice="", *, partner=False):
        if notice:
            path += ("&" if "?" in path else "?") + urlencode({"notice": notice})
        headers = [("Location", path)]
        if cookie is not None:
            name, scope = ("h2t_partner", "/partner") if partner else ("h2t_session", "/")
            same_site = "Lax" if partner else "Strict"
            value = f"{name}={cookie}; Path={scope}; HttpOnly; SameSite={same_site}"
            value += "; Max-Age=28800" if cookie else "; Max-Age=0"
            if self.admin.secure:
                value += "; Secure"
            headers.append(("Set-Cookie", value))
        self.send("", 303, headers=headers)

    def session(self):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
            raw = jar["h2t_session"].value
        except (CookieError, KeyError):
            return None
        sid = digest(raw)
        if self.admin.shop.one("SELECT 1 FROM sessions WHERE id=? AND expires>?", sid, int(time.time())):
            return sid
        return None

    def partner_session(self):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
            raw = jar["h2t_partner"].value
        except (CookieError, KeyError):
            return None
        return self.admin.partner.data.session(raw)

    def partner_login_cookie(self):
        return "__Host-h2t_partner_login" if self.admin.secure else "h2t_partner_login"

    def partner_login_nonce(self):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
            raw = jar[self.partner_login_cookie()].value
        except (CookieError, KeyError):
            return ""
        return raw if re.fullmatch(r"[A-Za-z0-9_-]{32}", raw) else ""

    def partner_login_page(self, notice="", status=200):
        nonce = self.partner_login_nonce() or secrets.token_urlsafe(24)
        cookie = f"{self.partner_login_cookie()}={nonce}; Path=/; HttpOnly; SameSite=Lax; Max-Age=600"
        if self.admin.secure:
            cookie += "; Secure"
        csrf = self.admin.csrf("partner-login:" + nonce)
        self.send(self.admin.partner.login(csrf, notice), status, headers=[("Set-Cookie", cookie)], login_script=True)

    def partner_sign_in(self):
        data = self.inputs()
        nonce = self.partner_login_nonce()
        supplied = data.get("csrf", "")
        origin = self.headers.get("Origin")
        expected = self.admin.origin or "http://" + self.headers.get("Host", "")
        if (self.headers.get("Sec-Fetch-Site") == "cross-site" or origin not in (None, "null", expected)
                or not nonce or not hmac.compare_digest(self.admin.csrf("partner-login:" + nonce).encode(), supplied.encode())):
            self.partner_login_page("Phiên xác nhận đã hết hạn. Mở lại nút đăng nhập trong tin nhắn /portal mới.", 403)
            return
        raw = self.admin.partner.data.login(data.get("code", "").strip())
        self.redirect("/partner/overview", cookie=raw, partner=True)

    def same_origin(self):
        expected = self.admin.origin or "http://" + self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        site = self.headers.get("Sec-Fetch-Site")
        return site != "cross-site" and (origin == expected or origin in (None, "null") and site == "same-origin")

    def partner_route(self, path, params):
        from partner_views import SECTIONS, url
        from bot import TelegramError

        portal = self.admin.partner
        notice = params.get("notice", "")[:500]
        webhook = re.fullmatch(r"/partner/telegram/(\d{6,16})", path)
        if webhook and self.command == "POST":
            bot = portal.data.webhook_identity(positive_id(webhook[1]), self.headers.get("X-Telegram-Bot-Api-Secret-Token"))
            if not bot:
                self.json({"ok": False}, 403)
                return
            try:
                portal.data.receive(bot, self.inputs(api=True))
            except TelegramError:
                self.json({"ok": False}, 503)
                return
            self.json({"ok": True})
            return
        if path == "/partner/login" and self.command == "POST":
            self.partner_sign_in()
            return
        if self.command == "POST" and not self.same_origin():
            self.send("Yêu cầu không hợp lệ.", 403)
            return
        if path == "/partner/request" or self.command == "POST" and path == "/partner":
            if self.command == "POST":
                data = self.inputs()
                tid = self.admin.shop.partner_request(data.get("code", ""), positive_id(data.get("plan_id")),
                                                      data.get("details", ""))
                self.redirect("/partner/request", notice=f"Đã gửi yêu cầu #{tid}. Shop sẽ phản hồi qua Telegram.")
            else:
                self.send(self.admin.partner_page(notice))
            return
        session = self.partner_session()
        if path in ("/partner", "/partner/", "/partner/login"):
            if session and not (path == "/partner/login" and params.get("from") == "telegram"):
                self.redirect(url("overview"))
            else:
                self.partner_login_page(notice)
            return
        if not session:
            self.redirect("/partner/login")
            return
        if path == "/partner/wallet/qr" and self.command == "GET":
            row = self.admin.shop.one("""SELECT * FROM deposits WHERE id=? AND user_id=? AND target='partner'
                                      AND status='pending' AND bank_bin<>''""",
                                      positive_id(params.get("id")), session["owner"])
            if not row:
                self.send("Không tìm thấy mã QR.", 404)
                return
            self.send(qr_png(row), kind="image/png")
            return
        section = path.removeprefix("/partner/")
        if section == "export" and self.command == "GET":
            filename, result = portal.export(session["owner"], params)
            self.send(result, kind="text/csv; charset=utf-8", headers=[("Content-Disposition", f'attachment; filename="{filename}"')])
            return
        if section not in SECTIONS:
            self.send(portal.shell("Không tìm thấy trang", link(url("overview"), "Về tổng quan"), session=session), 404)
            return
        if self.command == "POST":
            data = self.inputs()
            if not hmac.compare_digest(portal.csrf(session["id"]), data.get("csrf", "")):
                self.send("Phiên đã thay đổi. Hãy tải lại trang.", 403)
                return
            if data.get("action") == "logout":
                portal.data.logout(session["id"])
                self.redirect("/partner/login", cookie="", partner=True)
                return
            message = portal.post(section, session["owner"], data)
            self.redirect(url(section), notice=message)
        else:
            self.send(portal.get(section, params, session, notice))

    def login(self, data):
        now = int(time.time())
        with self.admin.login_lock:
            self.admin.attempts[:] = [t for t in self.admin.attempts if now - t < 60]
            if len(self.admin.attempts) >= 10:
                self.send(self.admin.login_form("Thử lại sau một phút."), 429)
                return
            valid = hmac.compare_digest(self.admin.password_hash, digest(data.get("password", "")))
            if not valid:
                self.admin.attempts.append(now)
        if not valid:
            self.send(self.admin.login_form("Mật khẩu không hợp lệ."), 401)
            return
        token = secrets.token_urlsafe(32)
        with self.admin.shop.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            db.execute("INSERT INTO sessions VALUES(?,?)", (digest(token), now + 28800))
        self.redirect("/", cookie=token)

    def inputs(self, *, api=False):
        length = integer(self.headers.get("Content-Length"), 1, 1_600_000)
        content = self.rfile.read(length).decode("utf-8")
        if api:
            if self.headers.get_content_type() != "application/json":
                raise ShopError("Dùng Content-Type: application/json.")
            data = json.loads(content)
            if not isinstance(data, dict):
                raise ShopError("Yêu cầu JSON không hợp lệ.")
            return data
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            raise ShopError("Biểu mẫu không hợp lệ.")
        return {k: v[-1] for k, v in parse_qs(content, keep_blank_values=True, max_num_fields=32).items()}

    def json(self, data, status=200):
        self.send(json.dumps(data, ensure_ascii=False), status, "application/json; charset=utf-8")

    def sepay_webhook(self):
        bank, key = self.admin.bank, self.admin.sepay_key
        if not self.admin.secure or len(key) < 24 or not bank.ready or not bank.gateway:
            self.json({"success": False}, 503)
            return
        provided = self.headers.get("Authorization", "")
        if not hmac.compare_digest(digest(provided), digest("Apikey " + key)):
            self.json({"success": False}, 401)
            return
        try:
            event = sepay_event(self.inputs(api=True))
        except ValueError:
            self.json({"success": False}, 400)
            return
        if event:
            self.admin.shop.reconcile_deposit(event, account=bank.account, gateway=bank.gateway)
        self.json({"success": True})

    def api(self, path, params):
        shop = self.admin.shop
        key = self.headers.get("Authorization", "").removeprefix("Bearer ")
        user = shop.one("SELECT id,balance FROM users WHERE blocked=0 AND api_hash=?", digest(key)) if key.startswith("h2t_") else None
        if not user:
            self.json({"error": "API key không hợp lệ."}, 401)
            return
        uid = user["id"]
        if self.command == "GET" and path == "/api/v1/wallet":
            self.json({"balance": user["balance"], "currency": "VND"})
        elif self.command == "GET" and path == "/api/v1/products":
            page = integer(params.get("page", "0"), 0, 10000)
            products = shop.products(search=params.get("q", "")[:100], demo=0, limit=51, offset=page * 50)
            for product in products:
                product.pop("search")
                product.pop("demo")
            self.json({"items": products[:50], "next_page": page + 1 if len(products) > 50 else None})
        elif self.command == "GET" and re.fullmatch(r"/api/v1/orders/\d{1,16}", path):
            self.json(shop.order(uid, positive_id(path.rsplit("/", 1)[1])))
        elif self.command == "POST" and path == "/api/v1/orders":
            key = self.headers.get("Idempotency-Key", "")
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,100}", key):
                raise ShopError("Thiếu Idempotency-Key hợp lệ (8–100 ký tự).")
            data = self.inputs(api=True)
            pid = positive_id(data.get("product_id"))
            qty = integer(data.get("quantity"), 1, MAX_QUANTITY)
            maximum = integer(data.get("max_total"), 1, MAX_MONEY * MAX_QUANTITY)
            order_id = shop.purchase(uid, "api:" + key, items=[(pid, qty)], maximum=maximum)
            self.json(shop.order(uid, order_id))
        else:
            self.json({"error": "Không tìm thấy đường dẫn."}, 404)

    def do_GET(self):
        self.route()

    def do_POST(self):
        self.route()

    def route(self):
        target = urlsplit(self.path)
        path = target.path
        api = path.startswith("/api/")
        sid = None
        try:
            params = {k: v[-1] for k, v in parse_qs(target.query, keep_blank_values=True, max_num_fields=12).items()}
            if path == WEBHOOK_PATH and self.command == "POST":
                self.sepay_webhook()
                return
            if api:
                if not self.admin.secure and self.server.server_address[0] not in ("127.0.0.1", "::1"):
                    self.json({"error": "API chỉ mở trên HTTPS hoặc loopback."}, 403)
                    return
                self.api(path, params)
                return
            if self.command == "GET" and path == "/healthz":
                self.send("ok\n", kind="text/plain; charset=utf-8")
                return
            if self.command == "GET" and path == "/admin.css":
                self.send(STYLE.read_text(), kind="text/css; charset=utf-8")
                return
            if self.command == "GET" and path == "/partner.css":
                self.send(PARTNER_STYLE.read_text(), kind="text/css; charset=utf-8")
                return
            if self.command == "GET" and path == "/partner-login.js":
                self.send(PARTNER_LOGIN_SCRIPT.read_text(), kind="text/javascript; charset=utf-8")
                return
            if path == "/partner" or path.startswith("/partner/"):
                self.partner_route(path, params)
                return
            if self.command == "POST":
                if not self.same_origin():
                    self.send("Yêu cầu không hợp lệ.", 403)
                    return
                if path == "/login":
                    self.login(self.inputs())
                    return
            sid = self.session()
            if not sid:
                if path == "/login" and self.command == "GET":
                    self.send(self.admin.login_form())
                else:
                    self.redirect("/login")
                return
            if self.command == "POST" and path == "/admin":
                data = self.inputs()
                if not hmac.compare_digest(self.admin.csrf(sid), data.get("csrf", "")):
                    self.send("Phiên đã thay đổi. Hãy tải lại trang.", 403)
                    return
                if data.get("action") == "logout":
                    with self.admin.shop.connect(write=True) as db:
                        db.execute("DELETE FROM sessions WHERE id=?", (sid,))
                    self.redirect("/login", cookie="")
                else:
                    location, notice = self.admin.apply(data)
                    self.redirect(location, notice=notice)
            elif self.command == "GET" and (path in TABS or path == "/product"):
                title, content = self.admin.section(path, params, sid)
                self.send(self.admin.page(path, title, content, sid, params.get("notice", "")[:500]))
            else:
                self.send(self.admin.page("/", "Không tìm thấy trang", link("/", "Tổng quan"), sid), 404)
        except ValueError as error:
            message = str(error) if isinstance(error, ShopError) else "Yêu cầu không hợp lệ."
            if api:
                self.json({"error": message}, 400)
            elif path == "/partner/request" or self.command == "POST" and path == "/partner":
                self.send(self.admin.partner_page(message), 400)
            elif path == "/partner" or path.startswith("/partner/"):
                session = self.partner_session()
                portal = self.admin.partner
                if path.startswith("/partner/telegram/"):
                    self.json({"ok": False}, 400)
                elif session and path != "/partner/login":
                    safe_path = path if re.fullmatch(r"/partner/[a-z-]+", path) else "/partner/overview"
                    self.send(portal.shell("Không thể xử lý", link(safe_path, "Quay lại"), session=session, notice=message), 400)
                else:
                    self.partner_login_page(message, 400)
            else:
                self.send(self.admin.page("/", "Không thể xử lý yêu cầu",
                                          link("/", "Về tổng quan"), sid, message), 400)


def serve(shop, password, host, port):
    if len(password) < 12:
        raise ValueError("ADMIN_PASSWORD cần tối thiểu 12 ký tự.")
    admin = Admin(shop, password)
    if host not in ("127.0.0.1", "localhost") and not (admin.secure and admin.origin.startswith("https://")):
        raise ValueError("Cấu hình reverse proxy HTTPS, SECURE_COOKIE và ADMIN_ORIGIN trước khi đổi HOST.")
    with ThreadingHTTPServer((host, port), Handler) as server:
        server.admin = admin
        print(f"Quản trị: http://{host}:{server.server_port}", flush=True)
        server.serve_forever()
