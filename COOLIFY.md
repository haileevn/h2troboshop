# Cài H2T ROBOSHOP trên Coolify

## DNS và proxy

Trong DNS của `h2t.dev`, tạo bản ghi **A** cho `roboshop` trỏ tới IPv4 công khai của máy chủ sẽ chạy ứng dụng trong Coolify. Nếu có bản ghi AAAA cho tên này, kiểm tra IPv6 cũng trỏ đến đúng máy chủ. Bật proxy Traefik hoặc Caddy của Coolify và cho cổng TCP `80` và `443` đi tới proxy.

```sh
dig +short roboshop.h2t.dev A
```

## Tạo ứng dụng

1. Trong Project, chọn **New Resource → Public Repository**. Dùng repo `https://github.com/haileevn/h2troboshop`, nhánh `main` và máy chủ đã chọn ở bước DNS. Nếu repo được chuyển sang private, dùng nguồn GitHub App hoặc Deploy Key đã cấp quyền đọc cho repo.
2. Chọn build pack **Docker Compose**, Base Directory `/` và Compose Location `/compose.yaml`. Giữ chế độ Compose mặc định để Coolify tạo cấu hình proxy.
3. Tại **Domains**, thêm Protocol `HTTPS`, Domain `roboshop.h2t.dev`, Port `8787` và Service `admin`. Nếu giao diện dùng ô URL theo từng service, nhập `https://roboshop.h2t.dev:8787` cho `admin`. Cổng `8787` là đích định tuyến nội bộ. Truy cập từ trình duyệt qua `https://roboshop.h2t.dev`. Service `bot` kết nối Telegram bằng long polling.
4. Trong **Environment Variables**, đặt các giá trị sau cho môi trường Production. Giữ `ADMIN_PASSWORD` và `TELEGRAM_BOT_TOKEN` ở runtime.

   | Biến | Giá trị |
   | --- | --- |
   | `ADMIN_PASSWORD` | Mật khẩu quản trị, tối thiểu 12 ký tự. Có thể tạo bằng `openssl rand -hex 24`. |
   | `TELEGRAM_BOT_TOKEN` | Token do BotFather cấp cho `@H2TRoboShopBot`, hiện lưu trong `.env` cục bộ. |
   | `BANK_NAME`, `BANK_ACCOUNT`, `BANK_HOLDER` | Thông tin nhận chuyển khoản, cấu hình khi mở luồng ví VND. |
   | `SUPPORT_TELEGRAM`, `NEWS_CHANNEL` | Username Telegram của hỗ trợ và kênh tin, tùy chọn. |
   | `MIN_DEPOSIT`, `REFERRAL_REWARD` | Mặc định lần lượt là `10000` và `0` VND. |
   | `PARTNER_TOKEN_KEY` | Tùy chọn để nhận webhook bot Partner. Tạo khóa Fernet bằng `python3 -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'` rồi lưu ở runtime. |
   | `PARTNER_RESERVED_BOT_USERNAME` | Mặc định `H2TRoboShopBot`. Username giữ riêng cho bot chính. |

5. Dừng tiến trình `python3 run.py bot` trên máy cục bộ trước khi deploy với cùng token. Mỗi token dùng một tiến trình polling. Nếu chạy từ terminal, nhấn `Ctrl+C` trong terminal của bot. Giữ một bản triển khai bot đang hoạt động trên Coolify và tránh dùng chung token với PR preview.
6. Chọn **Deploy**. Mở [trang đăng nhập](https://roboshop.h2t.dev/login), kiểm tra [health check](https://roboshop.h2t.dev/healthz) trả về `ok`, rồi gửi `/start` cho [bot](https://t.me/H2TRoboShopBot). Log service `bot` sẽ có dòng `Telegram: @H2TRoboShopBot` nếu kết nối thành công.

## Dữ liệu và vận hành

Compose lưu SQLite ở `/app/data/shop.sqlite3` trên volume `shop-data`, dùng chung giữa `admin` và `bot`. Một volume mới bắt đầu với shop trống. Dữ liệu máy cục bộ cần được sao lưu và chuyển riêng nếu muốn giữ tài khoản, số dư hoặc đơn hiện có. Dùng API backup của SQLite khi tạo bản sao từ cơ sở dữ liệu đang mở. Giữ volume qua các lần deploy và sao lưu định kỳ.

Web đặt cookie `Secure` và kiểm tra origin `https://roboshop.h2t.dev`. Nếu đổi hostname, cập nhật `ADMIN_ORIGIN` trong `compose.yaml` cùng domain của `admin` trong Coolify. Nếu trình duyệt báo lỗi chứng chỉ, xem lại DNS và đường tới proxy qua cổng `80/443`.

Telegram yêu cầu Stars cho hàng số bán trực tiếp trong ứng dụng. Bản này có ví VND đối soát thủ công. [Quy định thanh toán Telegram](https://core.telegram.org/bots/payments-stars#faq)

[Tài liệu Coolify về Docker Compose](https://coolify.io/docs/applications/builds/docker-compose) · [Cấu hình DNS và HTTPS](https://coolify.io/docs/core/networking/domains)
