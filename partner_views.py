import csv
import io
import secrets
import time
from datetime import date, datetime, time as day_time, timedelta
from urllib.parse import urlencode

from partner import DAY, DEMO_FUNDS, MAX_DEMO_BALANCE, STATES, TEST_CUSTOMER, TZ, Partner, points, request_key, timestamp
from shop import MAX_MONEY, ShopError, integer, money, positive_id
from web import STATUS, esc, field, link, table

GROUPS = (
    ("Vận hành", (
        ("overview", "Tổng quan", "Overview", "◈"),
        ("orders", "Đơn hàng", "Orders", "▤"),
        ("warehouse", "Kho hàng", "Warehouse", "▦"),
        ("customers", "Khách hàng", "Customers", "◎"),
        ("warranty", "Bảo hành", "Warranty", "◇"),
        ("wallet", "Ví vốn", "Capital wallet", "◫"),
        ("revenue", "Doanh thu", "Revenue", "▥"),
    )),
    ("Cửa hàng & bot", (
        ("bot", "Kết nối bot", "Connect bot", "⌘"),
        ("rentals", "Gói thuê", "Plans", "◷"),
        ("payments", "Thanh toán", "Payments", "▱"),
        ("auto-credit", "Cộng ví tự động", "Auto credit", "⊕"),
        ("shop", "Thông tin shop", "Shop profile", "□"),
        ("bot-messages", "Tin nhắn bot", "Bot messages", "▰"),
        ("notifications", "Thông báo", "Notifications", "◉"),
        ("settings", "Cài đặt", "Settings", "⚙"),
    )),
)
SECTIONS = {item[0]: item for _, group in GROUPS for item in group}
STATUS_KIND = {"topup": "Nạp vốn demo", "sale": "Khấu trừ giá vốn", "refund": "Hoàn vốn",
               "rental": "Thuê bot demo"}
PRICE_MODES = {"default": "% mặc định", "percent": "% riêng", "plus": "Cộng điểm cố định", "fixed": "Giá bán cố định"}


def url(section, **params):
    return "/partner/" + section + ("?" + urlencode(params) if params else "")


def checked(label, name, value):
    return (f'<label class="check"><input type="checkbox" name="{esc(name)}" value="1"'
            f'{" checked" if value else ""}> {esc(label)}</label>')


def select(label, name, options, value=None):
    body = "".join(f'<option value="{esc(k)}"{" selected" if str(k) == str(value) else ""}>{esc(v)}</option>'
                   for k, v in options)
    return f'<label>{esc(label)}<select name="{esc(name)}">{body}</select></label>'


def badge(status):
    return f'<span class="pill {esc(status)}">{esc(STATES.get(status, status))}</span>'


def button(label, name=None, value=None, css=""):
    attrs = f' name="{esc(name)}" value="{esc(value)}"' if name else ""
    return f'<button class="{esc(css)}"{attrs}>{esc(label)}</button>'


def metrics(cards):
    return '<div class="metrics">' + "".join(
        f'<article class="metric"><span>{esc(label)}</span><strong>{esc(value)}</strong></article>'
        for label, value in cards) + '</div>'


def panel(title, content, css=""):
    return f'<section class="panel {esc(css)}"><h2>{esc(title)}</h2>{content}</section>'


def customer_id(raw):
    return TEST_CUSTOMER if str(raw) == str(TEST_CUSTOMER) else positive_id(raw)


def csv_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def safe_csv(headers, rows):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows([csv_value(cell) for cell in row] for row in rows)
    return "\ufeff" + output.getvalue()


class PartnerWeb:
    def __init__(self, admin):
        self.admin = admin
        self.data = Partner(admin.shop, admin.origin)
        self.shop = admin.shop

    def csrf(self, sid):
        return self.admin.csrf("partner:" + sid)

    def form(self, session, section, action, body, hidden=None, css="fields"):
        fields = {"csrf": self.csrf(session["id"]), "action": action, "req": secrets.token_urlsafe(18)}
        fields.update(hidden or {})
        inputs = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in fields.items())
        return f'<form class="{esc(css)}" method="post" action="{url(section)}">{inputs}{body}</form>'

    def login(self, csrf, notice=""):
        body = ('<p>Lấy mã đăng nhập một lần bằng lệnh <strong>/portal</strong> trong bot H2T ROBOSHOP.</p>'
                '<form class="fields panel" id="partner-login" method="post" action="/partner/login">'
                f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
                + field("Mã đăng nhập", "code", kind="password", required=True,
                        attrs='maxlength="24" autocomplete="one-time-code" autocapitalize="none" spellcheck="false"')
                + '<p id="partner-login-ready" role="status" hidden>Mã từ Telegram đã được điền.</p>'
                + button("Vào không gian đối tác") + '</form>'
                '<div class="signin-actions">'
                + link("https://t.me/H2TRoboShopBot", "Mở bot Telegram", "button secondary")
                + link("/partner/request", "Xem gói thuê công khai", "button secondary")
                + '</div>')
        return self.shell("Đăng nhập đối tác", body, notice=notice, login_script=True)

    def shell(self, title, body, *, section="", session=None, notice="", login_script=False):
        nav = top = ""
        lang = "vi"
        if session:
            account = self.data.account(session["owner"])
            lang = account["language"]
            brand = '<a href="/partner/overview" class="brand"><i>H₂</i><span>H2T Partner</span></a>'
            groups = []
            for name, entries in GROUPS:
                rows = "".join(
                    f'<a class="{"selected" if key == section else ""}" href="{url(key)}">'
                    f'<span aria-hidden="true">{icon}</span>{esc(en if lang == "en" else label)}</a>'
                    for key, label, en, icon in entries)
                groups.append(f'<section><h2>{esc(name if lang == "vi" else ("Operations" if name == "Vận hành" else "Shop & bot"))}</h2><nav>{rows}</nav></section>')
            nav = f'<aside>{brand}<details open><summary>Menu</summary>{"".join(groups)}</details></aside>'
            user = account["title"] or "Shop của bạn"
            top = ('<div class="topbar"><span class="context">H2T / ' + esc(user) + '</span>'
                   + link(url("wallet"), points(account["capital"]), "balance") + '</div>')
        flash = f'<p class="notice" role="status">{esc(notice)}</p>' if notice else ""
        script = '<script src="/partner-login.js" defer></script>' if login_script else ''
        return ('<!doctype html><html lang="' + lang + '"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<title>{esc(title)} · H2T Partner</title><link rel="stylesheet" href="/partner.css">{script}</head>'
                f'<body class="{"p-layout" if session else "p-login"}">{nav}<main>{top}'
                f'<header class="heading"><h1>{esc(title)}</h1></header>{flash}{body}</main></body></html>')

    def get(self, section, params, session, notice=""):
        owner = session["owner"]
        account = self.data.account(owner)
        label = SECTIONS[section][2 if account["language"] == "en" else 1]
        render = getattr(self, "view_" + section.replace("-", "_"))
        body = render(owner, account, session, params)
        return self.shell(label, body, section=section, session=session, notice=notice)

    def view_overview(self, owner, account, session, params):
        now = int(time.time())
        recent = self.shop.one("""SELECT coalesce(sum(sale),0) sale,coalesce(sum(cost),0) cost,count(*) n
                                  FROM reseller_orders WHERE owner=? AND created>=? AND state='delivered'""",
                               owner, self.midnight(0))
        customers = self.shop.one("SELECT count(*) n FROM reseller_customers WHERE owner=?", owner)["n"]
        connected = self.shop.one("SELECT username FROM reseller_bots WHERE owner=? AND connected=1", owner)
        expired = self.shop.one("SELECT coalesce(max(expires),0) e FROM reseller_rentals WHERE owner=?", owner)["e"]
        listed = bool(self.shop.one(self.data.catalog_sql() + " AND coalesce(i.enabled,a.sell_all)=1", owner))
        checks = (
            ("Gói thuê", expired > now, "rentals"), ("Kết nối bot", bool(connected), "bot"),
            ("Bật ví khách demo", account["payments"], "payments"), ("Chọn sản phẩm bán", listed, "warehouse"),
            ("Xác nhận thông tin shop", account["published"], "shop"), ("Giao đơn thử", recent["n"], "orders"),
        )
        tasks = "".join(f'<li><span>{esc(label)}</span>{badge("Xong") if done else link(url(route), "Thiết lập")}</li>'
                        for label, done, route in checks)
        summary = metrics((("Đơn hôm nay", recent["n"]), ("Doanh thu hôm nay", points(recent["sale"])),
                           ("Lãi trước hoàn", points(recent["sale"] - recent["cost"])), ("Ví vốn", points(account["capital"]))))
        intro = ('<div class="hero"><div><h2>Không gian vận hành đối tác</h2>'
                 '<p>Thiết lập danh mục, ví vốn và bot để chạy thử một đơn hàng.</p></div>'
                 + link(url("warehouse"), "Mở kho hàng", "button") + '</div>')
        return intro + summary + '<div class="split">' + panel("Tiến độ thiết lập", f'<ul class="checklist">{tasks}</ul>') + panel(
            "Cửa hàng", f'<dl><dt>Khách hàng</dt><dd>{customers}</dd><dt>Bot</dt><dd>{esc(connected["username"]) if connected else "Chưa kết nối"}</dd>'
            f'<dt>Hạn gói thuê</dt><dd>{timestamp(expired) if expired > now else "Chưa có gói còn hạn"}</dd></dl>') + '</div>'

    def view_warehouse(self, owner, account, session, params):
        listing = params.get("listing", "all")
        if listing not in ("all", "on", "off"):
            listing = "all"
        query = params.get("q", "")[:100]
        page = integer(params.get("page", "0"), 0, 9999)
        rows = self.data.catalog(owner, query, listing, page * 25)
        rules = self.form(session, "warehouse", "warehouse",
                          field("% lãi mặc định", "margin", account["margin"], kind="number", attrs="min=0 max=500", required=True)
                          + checked("Bán toàn bộ kho demo", "sell_all", account["sell_all"])
                          + button("Lưu định giá mặc định"), css="inline-form")
        filters = ('<form method="get" class="toolbar">' + field("Tìm sản phẩm", "q", query, attrs="maxlength=100")
                   + select("Trạng thái", "listing", (("all", "Tất cả"), ("on", "Đang bán"), ("off", "Chưa bán")), listing)
                   + button("Lọc", css="secondary") + '</form>')
        rendered = []
        for row in rows:
            pid = row["id"]
            form = self.form(session, "warehouse", "item",
                             checked("Bán trên bot", "enabled", row["enabled"])
                             + select("Cách tính", "mode", PRICE_MODES.items(), row["mode"])
                             + field("Mức định giá", "value", row["value"], kind="number", attrs=f"min=0 max={MAX_MONEY}")
                             + button("Lưu sản phẩm"), {"id": pid})
            sale = ""
            if row["enabled"] and row["available"]:
                sale = self.form(session, "warehouse", "sample_order",
                                 field("Số lượng", "quantity", 1, kind="number", required=True,
                                       attrs=f'min=1 max="{min(row["available"], 25)}"') + button("Đặt đơn demo", css="secondary"),
                                 {"id": pid, "price": row["sale"]})
            name = f'<strong>{esc(row["name"])}</strong><br><small>{esc(row["category"])}</small>'
            controls = f'<details><summary>{esc(PRICE_MODES[row["mode"]])} · Sửa</summary>{form}{sale}</details>'
            rendered.append((name, points(row["price"]), points(row["sale"]),
                             f'{row["available"]} / {row["source"]}<br><small>{"Đang bán" if row["enabled"] else "Chưa bán"}</small>',
                             controls))
        return (panel("Định giá", '<p>Giá được làm tròn lên. Tồn khả dụng dựa trên kho nguồn và số điểm còn trong ví vốn.</p>' + rules)
                + filters + table(("Sản phẩm", "Giá vốn", "Giá bán", "Tồn khả dụng", "Cấu hình"), rendered)
                + self.pager("warehouse", page, len(rows) == 25, q=query, listing=listing))

    @staticmethod
    def pager(section, page, more, **params):
        links = []
        if page:
            links.append(link(url(section, page=page - 1, **params), "Trang trước", "button secondary"))
        if more:
            links.append(link(url(section, page=page + 1, **params), "Trang sau", "button secondary"))
        return '<div class="pager">' + "".join(links) + '</div>' if links else ""

    @staticmethod
    def midnight(offset):
        today = datetime.now(TZ).date() - timedelta(days=offset)
        return int(datetime.combine(today, day_time.min, TZ).timestamp())

    def sale_filters(self, params):
        start, end = params.get("from", ""), params.get("to", "")
        try:
            after = int(datetime.combine(date.fromisoformat(start), day_time.min, TZ).timestamp()) if start else 0
            before = int(datetime.combine(date.fromisoformat(end) + timedelta(days=1), day_time.min, TZ).timestamp()) if end else 32_503_680_000
        except (ValueError, OverflowError):
            raise ShopError("Chọn ngày theo định dạng hợp lệ.") from None
        if before <= after:
            raise ShopError("Ngày kết thúc phải từ ngày bắt đầu trở đi.")
        status = params.get("state", "")
        if status not in ("", "delivered", "refunded"):
            status = ""
        return after, before, status

    def order_rows(self, owner, params, size, offset=0):
        after, before, status = self.sale_filters(params)
        return self.shop.query("""SELECT o.*, c.name customer_name FROM reseller_orders o
                                JOIN reseller_customers c ON c.owner=o.owner AND c.customer=o.customer
                                WHERE o.owner=? AND o.created>=? AND o.created<? AND (?='' OR o.state=?)
                                ORDER BY o.id DESC LIMIT ? OFFSET ?""", owner, after, before, status, status, size, offset)

    def view_orders(self, owner, account, session, params):
        page = integer(params.get("page", "0"), 0, 9999)
        filters = {key: params.get(key, "") for key in ("from", "to", "state")}
        rows = self.order_rows(owner, filters, 25, page * 25)
        toolbar = ('<form method="get" class="toolbar">' +
                   field("Từ ngày", "from", filters["from"], kind="date") +
                   field("Đến ngày", "to", filters["to"], kind="date") +
                   select("Trạng thái", "state", (("", "Tất cả"), ("delivered", "Đã giao"), ("refunded", "Đã hoàn")), filters["state"])
                   + button("Lọc") + link(url("export", section_name="orders", **filters), "Xuất CSV", "button secondary") + '</form>')
        rendered = []
        for row in rows:
            controls = ""
            if row["state"] == "delivered":
                controls = self.form(session, "orders", "open_warranty",
                                     field("Lý do bảo hành", "reason", required=True, attrs="maxlength=500") +
                                     button("Mở phiếu"), {"id": row["id"], "customer": row["customer"]})
            details = f'<details><summary>#{row["id"]} · Chi tiết</summary>'
            details += '<pre>' + esc(row["code"]) + '</pre>' if row["state"] == "delivered" else ""
            details += controls + '</details>'
            rendered.append((timestamp(row["created"]), details, esc(row["customer_name"]), esc(row["product_name"]),
                             str(row["quantity"]), points(row["sale"]), points(row["cost"]),
                             points(row["sale"] - row["cost"] if row["state"] == "delivered" else 0),
                             badge(row["state"])))
        return toolbar + table(("Thời gian", "Đơn", "Khách", "Sản phẩm", "SL", "Giá bán", "Giá vốn", "Lãi", "Trạng thái"),
                               rendered) + self.pager("orders", page, len(rows) == 25, **filters)

    def customers(self, owner, query, size, offset=0):
        return self.shop.query("""SELECT c.*, (SELECT count(*) FROM reseller_orders o WHERE o.owner=c.owner
                                AND o.customer=c.customer AND o.state='delivered') AS sales FROM reseller_customers c
                                WHERE owner=? AND (instr(lower(c.name),lower(?))>0 OR
                                instr(lower(c.username),lower(?))>0 OR instr(cast(c.customer AS TEXT),?)>0)
                                ORDER BY seen DESC LIMIT ? OFFSET ?""", owner, query, query, query, size, offset)

    def view_customers(self, owner, account, session, params):
        page = integer(params.get("page", "0"), 0, 9999)
        query = params.get("q", "")[:100]
        rows = self.customers(owner, query, 25, page * 25)
        toolbar = ('<form method="get" class="toolbar">' + field("Tìm khách", "q", query, attrs="maxlength=100")
                   + button("Lọc") + link(url("export", section_name="customers", q=query), "Xuất CSV", "button secondary") + '</form>')
        rendered = []
        for row in rows:
            edit = self.form(session, "customers", "customer",
                             field("Giảm giá (%)", "discount", row["discount"], kind="number", attrs="min=0 max=50", required=True)
                             + checked("Khóa mua", "blocked", row["blocked"]) + button("Lưu khách"), {"id": row["customer"]})
            rendered.append((esc(row["name"]), str(row["customer"]) if row["customer"] > 0 else "Demo",
                             points(row["balance"]), str(row["sales"]), timestamp(row["seen"]), f'{row["discount"]}%',
                             f'<details><summary>Cấu hình</summary>{edit}</details>'))
        return toolbar + table(("Khách", "Telegram ID", "Ví khách", "Đã mua", "Lần cuối", "Ưu đãi", "Thao tác"), rendered) + self.pager(
            "customers", page, len(rows) == 25, q=query)

    def state_links(self, name, choices, selected):
        return '<div class="filter-tabs">' + "".join(
            link(url(name, state=key), label, "active" if key == selected else "") for key, label in choices
        ) + '</div>'

    def view_warranty(self, owner, account, session, params):
        state = params.get("state", "")
        rows = self.shop.query("""SELECT w.*,o.product_name FROM reseller_warranty w JOIN reseller_orders o ON o.id=w.sale
                                WHERE w.owner=? AND (?='' OR w.state=?) ORDER BY w.id DESC LIMIT 100""", owner, state, state)
        tabs = self.state_links("warranty", (("", "Tất cả"), ("open", "Đang mở"), ("forwarded", "Đã chuyển"), ("closed", "Đã đóng")), state)
        rendered = []
        for row in rows:
            edit = ""
            if row["state"] != "closed":
                edit = self.form(session, "warranty", "warranty", field("Ghi chú", "note", attrs="maxlength=500") +
                                 select("Xử lý", "decision", (("forwarded", "Chuyển hỗ trợ"), ("closed", "Đóng phiếu"),
                                                              ("refund", "Hoàn điểm và giá vốn"))) +
                                 button("Lưu xử lý"), {"id": row["id"]})
            rendered.append((timestamp(row["created"]), f'#{row["sale"]} · {esc(row["product_name"])}', esc(row["reason"]),
                             badge(row["state"]), (f'<details><summary>Xử lý</summary>{edit}</details>' if edit else esc(row["note"]))))
        return tabs + table(("Thời gian", "Đơn", "Khách báo", "Trạng thái", "Phản hồi"), rendered)

    def view_wallet(self, owner, account, session, params):
        form = self.form(session, "wallet", "wallet",
                         field("Số điểm nạp thử", "amount", DEMO_FUNDS, kind="number",
                               attrs=f'min=1000 max="{MAX_DEMO_BALANCE}"', required=True) + button("Nạp ví vốn demo"),
                         css="inline-form")
        rows = self.shop.query("SELECT * FROM reseller_ledger WHERE owner=? ORDER BY id DESC LIMIT 100", owner)
        return (self.bank_wallet(owner, session, params)
                + metrics((("Số dư demo", points(account["capital"])), ("Đang giữ", points(0)), ("Khả dụng demo", points(account["capital"]))))
                + panel("Nạp vốn thử nghiệm", '<p>Điểm demo được dùng để kiểm tra giá vốn và giao mã mẫu.</p>' + form)
                + panel("Sổ ví vốn", table(("Thời gian", "Nội dung", "Số điểm"), [
                    (timestamp(r["created"]), esc(STATUS_KIND[r["kind"]]), points(r["amount"])) for r in rows])))

    def bank_wallet(self, owner, session, params):
        bank = self.admin.bank
        deposits = self.shop.query("SELECT * FROM deposits WHERE user_id=? AND target='partner' ORDER BY id DESC LIMIT 25", owner)
        deposit_id = positive_id(params["deposit"]) if params.get("deposit") else None
        row = (self.shop.one("SELECT * FROM deposits WHERE user_id=? AND target='partner' AND id=?", owner, deposit_id)
               if deposit_id else next((d for d in deposits if d["status"] == "pending"), None))
        if deposit_id and not row:
            raise ShopError("Không tìm thấy yêu cầu nạp Ví vốn của bạn.")
        balance = self.shop.one("SELECT coalesce(sum(amount),0) AS balance FROM partner_bank_ledger WHERE user_id=?", owner)["balance"]
        content = f'<p><strong>{money(balance)}</strong> · VND đã đối soát</p>'
        content += '<p>Số dư VND được ghi vào sổ Ví vốn riêng. Các đơn và gói thuê demo tiếp tục dùng điểm.</p>'
        if bank.partner_enabled and bank.qr_ready:
            content += self.form(session, "wallet", "bank_topup",
                                 field("Số tiền nạp (VND)", "amount", kind="number", required=True,
                                       attrs=f'min={self.shop.min_deposit} max={MAX_MONEY}')
                                 + button("Tạo mã VietQR"), css="inline-form")
        elif not deposits:
            content += '<p>Shop chưa mở nạp VND cho Ví vốn Partner.</p>'
        if row:
            status = STATUS[row["status"]]
            proof = self.shop.one("""SELECT amount FROM bank_receipts WHERE deposit_id=? AND result='amount_mismatch'
                                    ORDER BY created DESC,provider_id DESC LIMIT 1""", row["id"])
            details = f'<p><strong>{esc(row["memo"])}</strong> · {money(row["amount"])} · {esc(status)}</p>'
            if row["status"] == "pending":
                if row["bank_bin"]:
                    details += (f'<img src="{url("wallet/qr", id=row["id"])}" alt="Mã VietQR để nạp ví vốn" '
                                'width="224" height="224">')
                details += ('<dl><dt>Ngân hàng</dt><dd>' + esc(row["bank_name"]) + '</dd><dt>Số tài khoản</dt><dd>'
                            + esc(row["bank_account"]) + '</dd><dt>Chủ tài khoản</dt><dd>' + esc(row["bank_holder"])
                            + '</dd><dt>Nội dung chuyển khoản</dt><dd>' + esc(row["memo"]) + '</dd></dl>')
                if proof:
                    details += f'<p>Đã ghi nhận {money(proof["amount"])}. Số tiền chưa khớp, đang chờ đối soát.</p>'
                details += '<div class="actions">' + link(url("wallet", deposit=row["id"]), "Kiểm tra tiền đã về", "button secondary")
                if not self.shop.one("""SELECT 1 FROM bank_receipts WHERE deposit_id=? AND result NOT IN
                                     ('wrong_account','destination_changed')""", row["id"]):
                    details += self.form(session, "wallet", "bank_cancel", button("Hủy yêu cầu chưa chuyển", css="secondary"),
                                         {"id": row["id"]})
                details += '</div>'
            content += details
        if deposits:
            content += table(("Yêu cầu", "Số tiền", "Trạng thái"), [
                (link(url("wallet", deposit=d["id"]), d["memo"]), money(d["amount"]), esc(STATUS[d["status"]])) for d in deposits])
        return panel("Ví vốn Partner · VND", content)

    def view_revenue(self, owner, account, session, params):
        days = integer(params.get("days", "30"), 7, 90)
        group = params.get("group", "day")
        fields = {"day": "strftime('%Y-%m-%d',created,'unixepoch','+7 hours')",
                  "month": "strftime('%Y-%m',created,'unixepoch','+7 hours')", "product": "product_name"}
        group = group if group in fields else "day"
        stats = self.shop.query(f"""SELECT {fields[group]} bucket,count(*) quantity,
                                sum(sale) gross,sum(cost) cost,
                                sum(CASE WHEN state='refunded' THEN sale ELSE 0 END) refunded,
                                sum(CASE WHEN state='refunded' THEN cost ELSE 0 END) recovered
                                FROM reseller_orders WHERE owner=? AND created>=?
                                GROUP BY bucket ORDER BY bucket DESC""", owner, self.midnight(days - 1))
        totals = {k: sum(row[k] for row in stats) for k in ("gross", "cost", "refunded", "recovered")}
        cards = metrics((("Doanh thu", points(totals["gross"])), ("Giá vốn", points(totals["cost"])),
                         ("Hoàn khách", points(totals["refunded"])),
                         ("Lãi ròng", points(totals["gross"] - totals["cost"] - totals["refunded"] + totals["recovered"]))))
        form = ('<form method="get" class="toolbar">'
                + select("Khoảng thời gian", "days", ((7, "7 ngày"), (30, "30 ngày"), (90, "90 ngày")), days)
                + select("Nhóm theo", "group", (("day", "Ngày"), ("month", "Tháng"), ("product", "Sản phẩm")), group)
                + button("Áp dụng", css="secondary") + '</form>')
        return form + cards + table(("Kỳ", "Đơn", "Giá bán", "Giá vốn", "Lãi ròng"), [
            (esc(r["bucket"]), str(r["quantity"]), points(r["gross"]), points(r["cost"]),
             points(r["gross"] - r["cost"] - r["refunded"] + r["recovered"])) for r in stats])

    def view_bot(self, owner, account, session, params):
        row = self.shop.one("SELECT username,connected FROM reseller_bots WHERE owner=?", owner)
        if row and row["connected"]:
            content = link("https://t.me/" + row["username"], "@" + row["username"], "button secondary")
            content += self.form(session, "bot", "disconnect", button("Ngắt webhook của bot", css="secondary"))
            return panel("Bot đang kết nối", content)
        if not self.data.connect_enabled:
            return panel("Kết nối Telegram", '<p>Máy chủ cần cấu hình PARTNER_TOKEN_KEY và domain HTTPS để nhận webhook.</p>')
        form = self.form(session, "bot", "connect", field("Token bot", "token", kind="password",
                         required=True, attrs='maxlength=120 autocomplete="off"') + button("Xác minh và kết nối"))
        return panel("Bot Telegram riêng của bạn", '<p>Tạo bot ở @BotFather, rồi dùng token của bot mới. Bot Partner hiện phục vụ danh mục demo.</p>' + form)

    def view_rentals(self, owner, account, session, params):
        plans = self.shop.query("SELECT * FROM partner_plans WHERE active=1 ORDER BY price,id")
        cards = []
        for plan in plans:
            form = link("/partner/request", "Yêu cầu báo giá", "button secondary")
            if plan["price"] or plan["name"].startswith("DEMO"):
                form = self.form(session, "rentals", "rental", button("Thuê hoặc gia hạn demo"), {"id": plan["id"]})
            cards.append(panel(plan["name"], f'<p>{esc(plan["description"])}</p><p><strong>{plan["days"]} ngày · '
                               + (points(plan["price"]) if plan["price"] else "Gói thử hoặc báo giá") + '</strong></p>' + form))
        history = self.shop.query("SELECT * FROM reseller_rentals WHERE owner=? ORDER BY id DESC LIMIT 25", owner)
        return '<div class="split">' + "".join(cards) + '</div>' + panel(
            "Lịch sử thuê", table(("Gói", "Đã trừ", "Hiệu lực đến"), [
                (esc(r["name"]), points(r["charged"]), timestamp(r["expires"])) for r in history]))

    def view_payments(self, owner, account, session, params):
        options = self.form(session, "payments", "payments",
                            checked("Cho phép khách nạp ví demo", "payments", account["payments"])
                            + checked("Cộng tự động khi số điểm nhận khớp", "auto_credit", account["auto_credit"])
                            + button("Lưu phương thức"))
        simulator = self.form(session, "payments", "simulate",
                              field("Số điểm của lệnh nạp", "expected", 150_000, kind="number", required=True, attrs="min=1000")
                              + field("Số điểm nhận trong mô phỏng", "received", 150_000, kind="number", required=True, attrs="min=1000")
                              + button("Ghi giao dịch thử"))
        return '<div class="split">' + panel("Ví khách demo", options) + panel("Mô phỏng đối soát", simulator) + '</div>'

    def view_auto_credit(self, owner, account, session, params):
        state = params.get("state", "")
        columns = self.shop.query("""SELECT r.*,c.name FROM reseller_credits r JOIN reseller_customers c
                                    ON c.owner=r.owner AND c.customer=r.customer
                                    WHERE r.owner=? AND (?='' OR r.state=?) ORDER BY r.id DESC LIMIT 100""", owner, state, state)
        choices = (("", "Tất cả"), ("pending", "Chờ duyệt"), ("auto", "Tự cộng"), ("approved", "Đã duyệt"), ("rejected", "Từ chối"))
        rows = []
        for r in columns:
            edit = self.form(session, "auto-credit", "credit",
                             button("Duyệt", "decision", "approve") + button("Từ chối", "decision", "reject", "secondary"),
                             {"id": r["id"]}, css="actions") if r["state"] == "pending" else ""
            rows.append((timestamp(r["created"]), f'#{r["id"]}', esc(r["name"]), points(r["expected"]), points(r["received"]),
                         badge(r["state"]), edit))
        return self.state_links("auto-credit", choices, state) + table(
            ("Thời gian", "Giao dịch", "Khách", "Lệnh nạp", "Nhận thử", "Trạng thái", "Xử lý"), rows)

    def view_shop(self, owner, account, session, params):
        return panel("Hồ sơ hiển thị cho khách", self.form(
            session, "shop", "shop", field("Tên shop", "title", account["title"], required=True, attrs="maxlength=80")
            + field("Liên hệ hỗ trợ", "support", account["support"], attrs="maxlength=100")
            + field("Điều khoản", "terms", account["terms"], kind="textarea", required=True, attrs="maxlength=500")
            + checked("Xác nhận thông tin và mở bán thử", "published", account["published"]) + button("Lưu thông tin")))

    def view_bot_messages(self, owner, account, session, params):
        return panel("Tin nhắn hiển thị trong bot", self.form(
            session, "bot-messages", "messages", field("Lời chào", "welcome", account["welcome"], kind="textarea", attrs="maxlength=450")
            + field("Lời nhắn sau khi giao mã", "receipt", account["receipt"], kind="textarea", attrs="maxlength=450")
            + '<p>Ô trống sử dụng nội dung mặc định.</p>' + button("Lưu tin nhắn")))

    def view_notifications(self, owner, account, session, params):
        notices = []
        if account["low_alert"] and account["capital"] < account["warning"]:
            notices.append(("Ví vốn dưới ngưỡng", "wallet"))
        for section, summary, sql in (
            ("auto-credit", "Giao dịch chờ duyệt", "SELECT count(*) n FROM reseller_credits WHERE owner=? AND state='pending'"),
            ("warranty", "Phiếu bảo hành đang mở", "SELECT count(*) n FROM reseller_warranty WHERE owner=? AND state!='closed'"),
        ):
            count = self.shop.one(sql, owner)["n"]
            if count:
                notices.append((f"{count} {summary.lower()}", section))
        rows = "".join(f'<li>{esc(label)} {link(url(section), "Xử lý")}</li>' for label, section in notices)
        return panel("Thông báo vận hành", (f'<ul class="checklist">{rows}</ul>' if rows else '<p>Chưa có việc cần xử lý.</p>') +
                     self.form(session, "notifications", "notifications",
                               checked("Hiện cảnh báo vốn thấp", "low_alert", account["low_alert"]) + button("Lưu cảnh báo")))

    def view_settings(self, owner, account, session, params):
        body = self.form(session, "settings", "settings",
                         select("Ngôn ngữ điều hướng", "language", (("vi", "Tiếng Việt"), ("en", "English")), account["language"])
                         + field("Ngưỡng cảnh báo vốn", "warning", account["warning"], kind="number", attrs=f"min=0 max={MAX_DEMO_BALANCE}", required=True)
                         + button("Lưu cài đặt"))
        return panel("Tùy chọn tài khoản", body) + panel("Phiên đăng nhập",
                     self.form(session, "settings", "logout", button("Đăng xuất Partner", css="secondary")))

    def export(self, owner, params):
        if params.get("section_name") == "orders":
            rows = self.order_rows(owner, params, 5000)
            columns = ("Mã đơn", "Ngày", "Khách", "Sản phẩm", "Số lượng", "Giá bán", "Giá vốn", "Trạng thái")
            return "partner-orders.csv", safe_csv(columns, (
                (r["id"], timestamp(r["created"]), r["customer_name"], r["product_name"], r["quantity"],
                 r["sale"], r["cost"], STATES[r["state"]]) for r in rows))
        if params.get("section_name") == "customers":
            rows = self.customers(owner, params.get("q", "")[:100], 5000)
            return "partner-customers.csv", safe_csv(("Telegram ID", "Tên", "Ví demo", "Đã mua", "Ưu đãi"), (
                (r["customer"], r["name"], r["balance"], r["sales"], r["discount"]) for r in rows))
        raise ShopError("Báo cáo không tồn tại.")

    def post(self, section, owner, data):
        action = data.get("action")
        if action in ("warehouse", "shop", "messages", "settings", "notifications", "payments"):
            self.data.preferences(owner, action, data)
            return "Đã lưu."
        if action == "item":
            self.data.item_save(owner, positive_id(data.get("id")), data)
            return "Đã lưu sản phẩm."
        if action == "wallet":
            self.data.fund(owner, data.get("amount"), data.get("req"))
            return "Đã ghi điểm vào ví vốn demo."
        if action == "bank_topup":
            bank = self.admin.bank
            if not bank.partner_enabled or not bank.qr_ready:
                raise ShopError("Shop chưa mở nạp VND cho Ví vốn Partner.")
            self.shop.deposit(owner, data.get("amount"), "partner-bank:" + request_key(data.get("req")),
                              target="partner", bank=bank.deposit_fields())
            return "Đã tạo yêu cầu nạp Ví vốn. Quét mã hoặc dùng thông tin chuyển khoản phía dưới."
        if action == "bank_cancel":
            self.shop.cancel_deposit(owner, positive_id(data.get("id")), target="partner")
            return "Đã hủy yêu cầu chưa chuyển khoản."
        if action == "simulate":
            state = self.data.customer_credit(owner, TEST_CUSTOMER, data.get("expected"), data.get("received"), data.get("req"))
            return "Ví khách demo đã được cộng." if state == "auto" else "Giao dịch thử đang chờ duyệt."
        if action == "sample_order":
            row = self.data.purchase(owner, TEST_CUSTOMER, positive_id(data.get("id")), data.get("quantity"),
                                     data.get("req"), data.get("price"))
            return f'Đã giao đơn demo #{row["id"]}. Xem mã ở trang Đơn hàng.'
        if action == "customer":
            self.data.customer_save(owner, customer_id(data.get("id")), data)
        elif action == "open_warranty":
            self.data.warranty_open(owner, customer_id(data.get("customer")), positive_id(data.get("id")), data.get("reason"))
        elif action == "warranty":
            self.data.warranty_review(owner, positive_id(data.get("id")), data.get("decision"), data.get("note"))
        elif action == "credit":
            decision = data.get("decision")
            if decision not in ("approve", "reject"):
                raise ShopError("Chọn duyệt hoặc từ chối.")
            self.data.review_credit(owner, positive_id(data.get("id")), decision == "approve")
        elif action == "rental":
            expires = self.data.rental(owner, positive_id(data.get("id")), data.get("req"))
            return f"Gói demo có hạn đến {timestamp(expires)}."
        elif action == "connect":
            return "Đã kết nối @" + self.data.connect(owner, data.get("token"))
        elif action == "disconnect":
            self.data.disconnect(owner)
        else:
            raise ShopError("Thao tác không hợp lệ.")
        return "Đã cập nhật."
