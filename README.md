# H2T ROBOSHOP

Bot Telegram bán vật phẩm số với trang quản trị tiếng Việt. Bot và web dùng chung cơ sở dữ liệu SQLite. Dự án chạy với Python 3.10 trở lên và thư viện chuẩn.

[Hướng dẫn cài trên Coolify cho roboshop.h2t.dev](COOLIFY.md)

## Mở bản demo

```sh
python3 run.py demo
```

Mở [quản trị demo](http://127.0.0.1:8787/login) và đăng nhập bằng mật khẩu `H2T-demo-chi-em`. Demo chỉ lắng nghe tại máy này, tạo dữ liệu mẫu trong thư mục tạm và chạy riêng với cơ sở dữ liệu thật.

## Chạy shop

1. Tạo bot qua [@BotFather](https://t.me/BotFather). Chọn tên hiển thị **H2T ROBOSHOP** và một username còn trống kết thúc bằng `bot`. Bot sẽ tự đặt tên hiển thị và menu lệnh khi khởi động.
2. Tạo cấu hình riêng tư bằng `cp .env.example .env && chmod 600 .env`. Điền `TELEGRAM_BOT_TOKEN` và `ADMIN_PASSWORD` (tối thiểu 12 ký tự). Điền `BANK_NAME`, `BANK_ACCOUNT`, `BANK_HOLDER` để mở chức năng nạp tiền. `SUPPORT_TELEGRAM` và `NEWS_CHANNEL` nhận username Telegram nếu shop có kênh hỗ trợ hoặc thông báo.
3. Từ cùng thư mục dự án, chạy hai tiến trình sau. Dùng một tiến trình bot cho mỗi token. Chế độ kết nối bot Partner dùng `cryptography`, được cài sẵn trong image Docker. Khi chạy trực tiếp Python với chế độ này, cài `python3 -m pip install -r requirements.txt`.

```sh
python3 run.py admin
python3 run.py bot
```

Cấu hình của lần cài đặt này dùng [127.0.0.1:8789](http://127.0.0.1:8789) cho quản trị và cổng 8787 cho demo. Mật khẩu quản trị thật nằm ở biến `ADMIN_PASSWORD` trong `.env`. Sau khi sửa cấu hình Telegram hoặc ngân hàng, khởi động lại `python3 run.py bot`. Nếu dùng reverse proxy HTTPS, giữ ứng dụng trên loopback, đặt `SECURE_COOKIE=1` và `ADMIN_ORIGIN` bằng origin HTTPS của web quản trị rồi cấu hình proxy chuyển tiếp các đường dẫn cần dùng. Cơ sở dữ liệu thật nằm ở `data/shop.sqlite3` theo mặc định. Sao lưu bằng công cụ SQLite hỗ trợ backup khi tiến trình đang chạy.

## Vận hành

Telegram yêu cầu [Telegram Stars](https://core.telegram.org/bots/payments-stars#faq) cho thanh toán hàng số trong ứng dụng. Chỉ dùng luồng chuyển khoản VND cho trường hợp phù hợp với chính sách thanh toán của Telegram.

Ví Telegram và Ví vốn Partner có thể tạo VietQR riêng cho từng lệnh nạp. H2T kiểm tra tiền thực nhận qua webhook SePay và cộng đúng ví khi mã nạp, số tiền và tài khoản nhận khớp. [Cấu hình VietQR và SePay](COOLIFY.md#vietqr-và-đối-soát-sepay)

- **Sản phẩm và kho.** Tạo danh mục bằng trường Danh mục của sản phẩm. Tắt hiển thị để ngừng bán. Mỗi dòng nhập kho là nội dung giao cho một lượt mua. Ví dụ `10:45000 25:40000` áp dụng đơn giá tương ứng khi mua từ 10 hoặc 25 vật phẩm của cùng một sản phẩm.
- **Đối soát nạp tiền.** Khách nhận số tài khoản, số tiền và nội dung chuyển khoản duy nhất. Khi tiền đã về, so khớp cả nội dung và số tiền trên sao kê, rồi nhập mã giao dịch ngân hàng và xác nhận yêu cầu. Một mã giao dịch chỉ được duyệt một lần. Khách nhận thông báo và kiểm tra giao dịch trong Ví.
- **Mua hàng.** Khách chọn sản phẩm, số lượng và xác nhận tổng tiền trong giỏ hàng. Shop trừ ví, ghi đơn và giữ mã giao hàng cùng lúc. Khách xem lại mã từ lịch sử đơn.
- **Hoàn tiền.** Khách chọn đơn và gửi lý do. Duyệt yêu cầu hoàn toàn bộ tiền đơn vào ví. Mã đã giao vẫn được ghi nhận đã xuất kho. Quản trị viên xem sổ giao dịch của từng tài khoản và có thể khóa hoặc mở quyền mua hàng.
- **Hỗ trợ và thuê bot.** Quản trị viên tạo gói trong tab Gói thuê bot. Khách mở `/partner` để xem giá, thời hạn và gửi yêu cầu bằng mã dùng một lần từ `/portal`. Quản trị viên xử lý yêu cầu và phản hồi qua Telegram. Việc bàn giao bot do shop thực hiện.
- **Ví demo.** `/demo` cấp một lần 200.000 điểm cho mỗi tài khoản khi shop có hàng demo. Tạo sản phẩm với tùy chọn Chỉ nhận điểm demo và nhập mã theo tiền tố `H2T-DEMO-`. Điểm mua và hoàn được ghi vào sổ ví demo riêng. Giỏ demo dùng riêng với giỏ VND.
- **Giới thiệu.** Mỗi khách có link riêng. Đặt `REFERRAL_REWARD` bằng số VND muốn thưởng khi người được giới thiệu có khoản nạp đầu tiên được duyệt. Giá trị mặc định là 0.
- **Thông báo hàng mới.** Khách bật theo dõi trong trang sản phẩm. Bot gửi thông báo khi shop nhập thêm mã mới cho sản phẩm đang bán.
- **Ngôn ngữ.** Menu khách hàng có tiếng Việt và tiếng Anh. Thông báo vận hành, lỗi kiểm tra và quản trị sử dụng tiếng Việt.

## Cổng đối tác

Gõ `/portal` trên Telegram, bấm **Đăng nhập cổng đối tác** và xác nhận trên web. Nút **Sao chép mã đăng nhập** dùng để dán vào `/partner/login` nếu mở portal bằng trình duyệt khác. Mã chỉ dùng một lần trong 10 phút. Tài khoản đối tác có phiên đăng nhập riêng và dữ liệu theo Telegram ID. Trang quản trị chính dùng mật khẩu riêng như trước.

1. Trong **Thông tin shop**, lưu tên, điều khoản và xác nhận mở bán thử.
2. Trong **Ví vốn**, nạp điểm thử. Trong **Thanh toán**, bật ví khách demo và mô phỏng một lệnh nạp. Nhập hai số khác nhau để thử xử lý thủ công ở **Cộng ví tự động**.
3. Trong **Kho hàng**, đặt giá mặc định hoặc giá theo từng sản phẩm, chọn sản phẩm đang bán và đặt đơn demo trong chi tiết sản phẩm. Kho demo hiển thị theo sản phẩm mẫu của H2T, mức tiêu thụ của đối tác và vốn còn khả dụng.
4. Mở **Đơn hàng** để xem mã demo và mở phiếu bảo hành. Khi hoàn điểm, hệ thống trả lại điểm cho khách và giá vốn cho đối tác. **Doanh thu** phản ánh giá bán, giá vốn và hoàn điểm. **Đơn hàng** và **Khách hàng** có xuất CSV.
5. **Gói thuê** cho phép thử mua và gia hạn bằng điểm vốn. Yêu cầu thuê thực tế và báo giá dùng `/partner/request`.

Chế độ bot Partner phục vụ hàng mẫu khi đã có gói thuê demo còn hạn và shop được mở bán. Để bật kết nối, đặt `PARTNER_TOKEN_KEY` bằng một khóa Fernet do bạn quản lý và dùng domain HTTPS trong `ADMIN_ORIGIN`. Giữ khóa ổn định qua các lần deploy để giải mã được token đã lưu. `PARTNER_RESERVED_BOT_USERNAME` dành riêng cho bot shop chính. Bot Partner cần là bot Telegram riêng và webhook chuyển tới `/partner/telegram/<id>`.

Ví vốn, ví khách, thuê và đối soát trong Partner hiện chạy bằng điểm thử. Thao tác mô phỏng không gửi yêu cầu tiền tới ngân hàng, Binance hay blockchain. Nguồn hàng demo lấy từ danh mục H2T và phát mã mẫu riêng của Partner.

## API khách hàng

Tạo hoặc thu hồi khóa từ `/apikey`. Gửi khóa bằng header `Authorization: Bearer <key>`. Khóa có quyền mua hàng từ ví.

| Phương thức và đường dẫn | Chức năng |
| --- | --- |
| GET `/api/v1/products?q=&page=0` | Danh mục, giá và tồn kho |
| GET `/api/v1/wallet` | Số dư VND |
| GET `/api/v1/orders/{id}` | Đơn thuộc tài khoản gọi API |
| POST `/api/v1/orders` | Mua vật phẩm, trừ ví và nhận mã |

Gửi POST với `Content-Type: application/json`, `Idempotency-Key` riêng cho mỗi lần mua và JSON dạng `{"product_id":1,"quantity":2,"max_total":100000}`. Khi thử lại cùng giao dịch, gửi cùng khóa và cùng dữ liệu. Nếu giá vượt `max_total`, đơn sẽ bị từ chối.
