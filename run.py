import argparse
import os
import sys
import tempfile

from bot import Bot, Telegram, TelegramError
from shop import Shop, load_env
from web import serve

DEMO_PASSWORD = "H2T-demo-chi-em"


def seed(shop):
    sample = [
        ("Thiết kế", "Gói mẫu thiết kế", 49000, "Bộ tài nguyên thiết kế demo.", "5:42000", 7),
        ("Năng suất", "Bộ mẫu quản lý công việc", 29000, "Mẫu bảng quản lý công việc demo.", "", 4),
        ("Học tập", "Bộ thẻ từ vựng", 19000, "Bộ thẻ từ vựng demo.", "5:16000", 12),
    ]
    for category, name, price, description, tiers, count in sample:
        pid = shop.save_product(dict(category=category, name=name, price=price, active="1",
                                     description=description, tiers=tiers))
        shop.import_stock(pid, "\n".join(f"DEMO-{pid:03}-{i:03}" for i in range(1, count + 1)))
    uid = 510000001
    shop.user({"id": uid, "first_name": "Minh Demo", "username": "h2t_sample"})
    first = shop.deposit(uid, 100000, "demo-approved")
    shop.review_deposit(first["id"], True, "DEMO-BANK-001", "")
    shop.deposit(uid, 50000, "demo-pending")
    shop.cart_set(uid, 1, 1)
    _, _, signature = shop.cart(uid)
    order = shop.purchase(uid, "demo-order", signature=signature)
    shop.ticket(uid, "support", f"Tôi cần hướng dẫn sử dụng vật phẩm trong đơn #{order}.")


def main():
    parser = argparse.ArgumentParser(description="H2T ROBOSHOP")
    parser.add_argument("service", choices=("admin", "bot", "demo"))
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    # Demo uses an isolated temporary database and always binds to loopback.
    if args.service == "demo":
        with tempfile.TemporaryDirectory(prefix="h2t-roboshop-") as directory:
            shop = Shop(os.path.join(directory, "demo.sqlite3"))
            seed(shop)
            serve(shop, DEMO_PASSWORD, "127.0.0.1", args.port or 8787)
        return
    load_env()
    shop = Shop(os.getenv("DATABASE", "data/shop.sqlite3"))
    if args.service == "admin":
        serve(shop, os.getenv("ADMIN_PASSWORD", ""), os.getenv("HOST", "127.0.0.1"),
              args.port or int(os.getenv("PORT", "8787")))
    else:
        token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        if not token:
            raise ValueError("Thiếu TELEGRAM_BOT_TOKEN trong .env.")
        Bot(shop, Telegram(token)).run()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TelegramError, OSError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        pass
