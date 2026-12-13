"""VietQR rendering and the SePay webhook contract."""

import binascii
import os
import re
from dataclasses import dataclass
from io import BytesIO

from shop import MAX_MONEY, ShopError, integer, positive_id

WEBHOOK_PATH = "/payments/sepay/webhook"
MEMO = re.compile(r"(?<![A-Z0-9])H2T[0-9A-F]{12}(?![A-Z0-9])")


def gateway_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


@dataclass(frozen=True)
class BankConfig:
    name: str
    account: str
    holder: str
    bin: str
    gateway: str
    partner_enabled: bool

    @classmethod
    def load(cls):
        return cls(os.getenv("BANK_NAME", "").strip(), os.getenv("BANK_ACCOUNT", "").strip(),
                   os.getenv("BANK_HOLDER", "").strip(), os.getenv("BANK_BIN", "").strip(),
                   gateway_key(os.getenv("SEPAY_GATEWAY")),
                   os.getenv("PARTNER_BANK_TOPUP_ENABLED") == "1")

    @property
    def ready(self):
        return bool(self.name and self.holder and re.fullmatch(r"[A-Za-z0-9]{1,30}", self.account))

    @property
    def qr_ready(self):
        return self.ready and bool(re.fullmatch(r"[0-9]{6}", self.bin))

    def deposit_fields(self):
        return {"bank_name": self.name, "bank_account": self.account, "bank_holder": self.holder,
                "bank_bin": self.bin if self.qr_ready else "", "bank_gateway": self.gateway}


def _tlv(tag, value):
    return f"{tag}{len(value):02d}{value}"


def vietqr_payload(bank_bin, account, amount, memo):
    amount = integer(amount, 1, MAX_MONEY)
    if not (re.fullmatch(r"[0-9]{6}", bank_bin) and re.fullmatch(r"[A-Za-z0-9]{1,30}", account)
            and MEMO.fullmatch(memo)):
        raise ShopError("Thông tin tạo VietQR không hợp lệ.")
    beneficiary = _tlv("00", bank_bin) + _tlv("01", account)
    napas = _tlv("00", "A000000727") + _tlv("01", beneficiary) + _tlv("02", "QRIBFTTA")
    payload = ("000201010212" + _tlv("38", napas) + "5303704"
               + _tlv("54", str(amount)) + "5802VN" + _tlv("62", _tlv("08", memo)) + "6304")
    return payload + f"{binascii.crc_hqx(payload.encode('ascii'), 0xFFFF):04X}"


def qr_png(deposit):
    import qrcode
    from qrcode.image.pure import PyPNGImage

    payload = vietqr_payload(deposit["bank_bin"], deposit["bank_account"], deposit["amount"], deposit["memo"])
    image = qrcode.make(payload, image_factory=PyPNGImage, box_size=8, border=4)
    output = BytesIO()
    image.save(output)
    return output.getvalue()


def sepay_event(payload):
    if payload.get("transferType") != "in":
        return None
    provider_id = positive_id(payload.get("id"))
    amount = integer(payload.get("transferAmount"), 1, MAX_MONEY)
    account = payload.get("accountNumber")
    gateway = payload.get("gateway")
    reference = payload.get("referenceCode")
    if not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9]{1,30}", account):
        raise ShopError("Thiếu tài khoản nhận hợp lệ trong webhook.")
    if not isinstance(gateway, str) or not 1 <= len(gateway_key(gateway)) <= 60:
        raise ShopError("Thiếu tên ngân hàng nhận trong webhook.")
    if not isinstance(reference, str) or len(reference) > 100 or reference and not reference.isprintable():
        raise ShopError("Mã giao dịch ngân hàng không hợp lệ.")
    memos = set()
    for value in (payload.get("code"), payload.get("content")):
        if isinstance(value, str):
            memos.update(MEMO.findall(value[:1000].upper()))
    return {"id": provider_id, "amount": amount, "account": account, "gateway": gateway_key(gateway),
            "reference": reference.strip().upper() or None, "memo": next(iter(memos)) if len(memos) == 1 else None}
