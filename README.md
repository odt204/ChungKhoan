# VNSignal v2

Hệ thống tín hiệu cổ phiếu Việt Nam chạy serverless cho FPT, ACV, HVN:

- Dữ liệu: API công khai VCI.
- Tín hiệu: 4 luật (EMA20/50/200, RSI/MACD, khối lượng đột biến, breakout 20 phiên), gộp thành MUA/BÁN/GIỮ.
- Sentiment tin tức: Claude Haiku, chỉ điều chỉnh độ tin cậy ±10 điểm.
- Backtest: luật T+2, phí 0,15%, thuế bán 0,1%, lô 100, trần/sàn theo sàn.
- Dashboard: GitHub Pages, kèm trang **Kiểm chứng thực tế** (nhật ký tín hiệu thật + tỷ lệ đúng/sai từ 2024).
- Cảnh báo: Telegram, kèm bot hỏi đáp chạy trên Cloudflare Workers.

**Không đặt lệnh, không kết nối tài khoản chứng khoán. Chỉ để tham khảo.**

## 1. Thiết lập trên Windows 11 / PowerShell

1. Cài Python 3.11+ từ python.org, kiểm tra bằng lệnh `py -3.11 --version`.
2. Tạo môi trường ảo: `py -3.11 -m venv .venv`
3. Kích hoạt: `.\.venv\Scripts\Activate.ps1`
4. Cài các gói đã pin: `python -m pip install -r requirements.txt`
5. (Tùy chọn) Cài Node.js 18+ để chạy test bot Worker. Không có Node thì test này tự bỏ qua.
6. Tạo file local: `Copy-Item .env.example .env`, rồi tự điền giá trị vào `.env`. **Không commit `.env`.**

Các biến môi trường (local đặt trong `.env`, trên GitHub đặt trong Secrets):

| Biến | Dùng cho | Bắt buộc |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Gửi cảnh báo/digest | Có, để nhận Telegram |
| `TELEGRAM_CHAT_ID` | Chat duy nhất nhận tin | Có |
| `ANTHROPIC_API_KEY` | Chấm sentiment (`claude-haiku-5-5`) | Không. Thiếu thì tin hiện "chưa chấm" kèm cảnh báo |
| `VNSIGNAL_BACKTEST_CAPITAL` | Vốn giả định cho backtest (chỉ để làm tròn lô 100; báo cáo chỉ hiện %) | Không. Thiếu thì backtest hiện "chưa có dữ liệu" |
| `VNSIGNAL_PAGES_URL` | Link dashboard gắn vào tin Telegram | Không |
| `VNSIGNAL_DATA_DIR` | Đổi thư mục dữ liệu | Không |

## 2. Lệnh CLI

Chạy dưới dạng `python -m vnsignal.cli <lệnh>`.

| Lệnh | Việc làm |
|---|---|
| `fetch [--backfill]` | Tải/cập nhật dữ liệu VCI. Chỉ lấy phiên đã đóng (sau 15:05 giờ VN) |
| `check` | Kiểm tra dữ liệu giá còn mới |
| `proof [--compare YYYY-MM-DD]` | Số phiên, 5 dòng giá cuối, đối chiếu giá đóng cửa với VCI |
| `signals` | Tín hiệu phiên đã đóng mới nhất kèm giải thích, SL/TP, tỷ trọng |
| `backtest` | Walk-forward: in-sample 2020–2023, out-of-sample từ 2024, so với buy-and-hold |
| `news` | Chấm sentiment cho tin mới. Lỗi thì đánh dấu "chưa chấm" và báo Telegram |
| `build` | Dựng `data/summary.json`, `site/index.html`, `site/kiem-chung.html` và ghi thêm `data/signal_log.jsonl` (mở trực tiếp bằng `file://` được) |
| `alert` | Gửi Telegram khi tín hiệu đổi trạng thái, cộng digest cuối ngày (chống gửi trùng) |
| `intraday [--force]` | Lấy giá tạm tính trong phiên và cảnh báo chạm SL/TP (mỗi mã tối đa 1 lần/ngày, bỏ qua mã BÁN) |
| `daily` | Chạy lần lượt fetch → check → news → build → alert; bước nào lỗi cũng báo Telegram |
| `notify-failure --workflow X --run-url URL` | Báo Telegram khi một job GitHub Actions lỗi |

Chạy test, hoàn toàn offline: `python -m pytest -q`

Xem dashboard ở máy: `python -m vnsignal.cli build`, sau đó mở file `site\index.html` bằng trình duyệt.

## 3. Cách đọc tín hiệu

- **MUA** khi điểm tổng hợp ≥ +0,40. **BÁN** khi ≤ −0,40. Các trường hợp còn lại là **GIỮ**.
- Điểm tổng hợp là trung bình điểm của 4 luật. Mọi chỉ báo chỉ dùng dữ liệu đến hết phiên đang xét.
- **SL** = giá đóng cửa − 2×ATR14. **TP** = giá đóng cửa + 3×ATR14.
- **Tỷ trọng** = min(35%, 2% × giá / (giá − SL)).
- **Độ tin cậy** (0–100) = 100×|điểm tổng hợp| cho mọi hành động. GIỮ thường có độ tin cậy thấp, nghĩa là chưa có tín hiệu rõ, không phải "chắc chắn nên giữ".
  - Sentiment chỉ cộng/trừ tối đa 10 điểm và không bao giờ đổi hướng MUA/BÁN/GIỮ.
- Chi tiết giả định của backtest nằm trong lệnh `backtest` và trên dashboard.
- Schema các file dữ liệu: xem [docs/data-format.md](docs/data-format.md).

## 4. Kiểm chứng độ thực tế (trang `kiem-chung.html`)

Dashboard có thêm trang **Kiểm chứng thực tế** (link trên thanh điều hướng). Trang này trả lời câu hỏi "tín hiệu có đúng không?" bằng dữ liệu thật, không tô vẽ:

- **Nhật ký tín hiệu thật** (`data/signal_log.jsonl`): mỗi lần `build` ghi lại đúng điều hệ thống đã nói cho phiên đã đóng (hành động, giá, SL/TP, độ tin cậy). Mỗi (ngày, mã) chỉ ghi một lần, **không bao giờ ghi đè**. Khi đã đủ phiên sau đó, trang tự chấm đúng/sai. Đây là phép thử forward thật sự: nhật ký bắt đầu từ ngày bạn chạy hệ thống mới.
- **Lịch sử tín hiệu từ 2024** (ngoài mẫu backtest): mọi lần tín hiệu chuyển sang MUA/BÁN, giả định vào ở **giá mở cửa phiên sau**, đo lãi/lỗ sau 5/10/20 phiên.
  - MUA tính **đúng** nếu chạm TP trước SL trong 20 phiên; **sai** nếu chạm SL trước. Cùng phiên chạm cả hai thì tính SL (thận trọng). Không chạm gì thì xét lãi/lỗ sau 20 phiên.
  - BÁN tính đúng nếu giá giảm sau 20 phiên.
  - Có bộ lọc theo mã, hành động, kết quả.
- **Chất lượng dữ liệu**: số phiên, phiên đầu/cuối, phiên khối lượng 0, nến OHLC bất thường, khoảng trống dài, ngày trùng.
- Mũi tên MUA/BÁN trên biểu đồ ở trang chính là chính các sự kiện này.

Cách đọc: tỷ lệ đúng quanh 50% nghĩa là tín hiệu **chưa tốt hơn tung đồng xu** cho mục tiêu đó. Hãy xem cùng lãi/lỗ trung bình và backtest trước khi tin.

## 5. Đưa code lên repo `odt204/ChungKhoan` và chạy trên GitHub

Repo cũ đã có sẵn: Secrets (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ANTHROPIC_API_KEY`, `CAPITAL_VND`), Pages deploy bằng GitHub Actions, và cron-job.org gọi `daily.yml`/`intraday.yml`. Code mới **dùng lại tất cả**, không cần tạo lại.

> Đừng dùng `gh secret set`: nhập secret qua giao diện web. Không commit `.env`.

### 5.1. Secrets và Variables (chỉ kiểm tra)

Vào **Settings** → **Secrets and variables** → **Actions**:

- Cần có: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ANTHROPIC_API_KEY`.
- Vốn giả định cho backtest: workflow đọc `VNSIGNAL_BACKTEST_CAPITAL`, nếu không có thì dùng **`CAPITAL_VND` cũ**. Không cần thêm gì.
- `VNSIGNAL_PAGES_URL` (Variable, tuỳ chọn): mặc định workflow tự dùng `https://odt204.github.io/ChungKhoan/`.
- **Settings** → **Actions** → **General** → **Workflow permissions**: nếu bước commit dữ liệu báo lỗi quyền, chọn **Read and write permissions**.
- **Settings** → **Pages** → **Source** phải là **GitHub Actions** (repo cũ đã đặt sẵn).

### 5.2. Chạy thử workflow `daily`

1. Tab **Actions** → **daily** → **Run workflow** → **Run workflow**.
2. Kết quả đúng:
   - Job `eod` và `deploy` xanh; `notify-failure` bị bỏ qua (skipped).
   - https://odt204.github.io/ChungKhoan/ hiện "Phiên YYYY-MM-DD" đúng phiên đã đóng mới nhất (trước 15:05 là phiên hôm trước).
   - Trang https://odt204.github.io/ChungKhoan/kiem-chung.html mở được.
   - Telegram nhận digest "tổng kết phiên". Chạy lại cùng ngày sẽ **không** gửi digest lần hai.
3. Workflow `smoke` tự chạy test mỗi lần push.
4. Workflow `intraday` (trong giờ 9:00–15:00): mỗi lần chạy commit `data/intraday.json` để bot `/gia` có giá tạm tính; chỉ dựng lại và deploy Pages khi có cảnh báo SL/TP mới.

### 5.3. cron-job.org (đã có, chỉ kiểm tra)

- Job daily: `POST https://api.github.com/repos/odt204/ChungKhoan/actions/workflows/daily.yml/dispatches`, body `{"ref":"main"}`, header `Authorization: Bearer <PAT>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`. Nên đặt **15:30** thứ 2–6 (giờ VN).
- Job intraday: giống trên, thay `daily.yml` bằng `intraday.yml`; mỗi 15 phút, thứ 2–6, 9:00–14:45.
- Bấm **Test run**: GitHub trả **HTTP 204** là thành công. Nếu 401/404 thì PAT hết hạn hoặc thiếu quyền **Actions: Read and write** trên repo `ChungKhoan`.
- `schedule:` trong workflow chỉ là dự phòng; chạy lặp vẫn an toàn vì digest/cảnh báo chống gửi trùng qua `data/alert_state.json`.

## 6. Bot Telegram trên Cloudflare Workers (thay bot polling cũ)

Bot cũ chạy `getUpdates` trên máy tính, nên tắt máy là bot chết. Bot mới là webhook trên Cloudflare Workers (miễn phí), dùng **cùng bot và cùng token** như trước.

> Khi đã đặt webhook, **không chạy lại bot polling cũ** trên máy: Telegram không cho dùng `getUpdates` khi có webhook.

1. Đăng ký https://dash.cloudflare.com → **Workers & Pages** → **Create** → **Create Worker**, đặt tên `vnsignal-bot` → **Deploy**.
2. **Edit code**, xoá code mẫu, dán toàn bộ [bot/worker.js](bot/worker.js) → **Deploy**.
3. **Settings** → **Variables and Secrets**:
   - Kiểu **Secret**: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (cùng giá trị như GitHub), `TELEGRAM_WEBHOOK_SECRET` (chuỗi ngẫu nhiên):
     ```powershell
     -join ((48..57)+(65..90)+(97..122) | Get-Random -Count 32 | ForEach-Object {[char]$_})
     ```
   - Kiểu **Text**:
     - `SUMMARY_URL` = `https://odt204.github.io/ChungKhoan/data/summary.json`
     - `INTRADAY_URL` = `https://raw.githubusercontent.com/odt204/ChungKhoan/main/data/intraday.json`
4. Đặt webhook (token chỉ nằm trong biến tạm của phiên PowerShell):
   ```powershell
   $env:TG = "<TOKEN>"
   Invoke-RestMethod -Method Post -Uri "https://api.telegram.org/bot$($env:TG)/setWebhook" -Body @{
     url = "https://vnsignal-bot.<subdomain>.workers.dev"
     secret_token = "<TELEGRAM_WEBHOOK_SECRET>"
     allowed_updates = '["message"]'
   }
   Invoke-RestMethod "https://api.telegram.org/bot$($env:TG)/getWebhookInfo"
   Remove-Item Env:TG
   ```
   `getWebhookInfo` đúng khi `url` là địa chỉ Worker và `last_error_message` trống.
5. Nhắn `/tomtat` cho bot. Lệnh hỗ trợ: `/tomtat`, `/fpt` `/acv` `/hvn` (hoặc gõ tên mã), `/gia [mã]`, `/tin <mã>`, `/help`.

**Bảo mật bot:** Worker từ chối request không mang đúng `secret_token` (HTTP 401), im lặng với mọi chat khác `TELEGRAM_CHAT_ID`, chỉ đọc dữ liệu công khai.

**Giới hạn:** `/gia` hiện giá tạm tính khi `intraday.json` là của hôm nay (giờ VN), trễ tối đa ~15 phút + cache 1 phút; ngoài giờ hiện giá đóng cửa gần nhất. Gói Free cho tối đa 100.000 request/ngày.

## 7. Kiểm tra repo không chứa secret hay số tiền

```powershell
git grep -n -I -E "sk-ant|bot[0-9]{6,}:|ghp_|github_pat_|VNSIGNAL_BACKTEST_CAPITAL=[0-9]"
git grep -n -I -E "[0-9]{7,}" -- vnsignal tests bot .github docs README.md config.yaml
git ls-files | Select-String "\.env$"
```

Kết quả đúng:
- Lệnh đầu chỉ in ra chính dòng lệnh grep trong README.
- Lệnh thứ hai chỉ in ra `41898282`. Đây là ID công khai của tài khoản `github-actions[bot]`, nằm trong email commit của workflow.
- Lệnh thứ ba không tìm thấy `.env`.
- Dữ liệu giá trong `data/` là giá cổ phiếu công khai, không phải tiền của tài khoản.

## 8. Giới hạn đã biết

- Giá từ VCI là giá đã điều chỉnh. Trần/sàn trong backtest được tính trên giá điều chỉnh, nên lệch nhẹ ở ngày giao dịch không hưởng quyền.
- ACV có 6 phiên 22–29/07/2021 khối lượng bằng 0 (giữ nguyên như dữ liệu gốc).
- VCI chỉ trả tiêu đề tin, không có nội dung, nên sentiment chỉ chấm theo tiêu đề.
- Kết quả backtest là quá khứ, không đảm bảo tương lai, và không tối ưu tham số.
