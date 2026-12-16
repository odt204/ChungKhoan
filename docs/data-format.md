# Phase 1: committed data format (fixed)

The repository stores only public market data as UTF-8 text. Once adopted, these paths and schemas are not to be changed without approval.

- `data/prices/{TICKER}.csv`: one row per Vietnam trading session, sorted ascending and unique by `date`. Exact columns: `date,open,high,low,close,volume`. `date` is ISO `YYYY-MM-DD`, obtained from VCI's UTC-midnight `t`; OHLC are adjusted VND prices as returned by VCI; volume is shares.
- `data/company/{TICKER}.json`: VCI company-details response `data` object, UTF-8 JSON, non-ASCII preserved.
- `data/fundamentals/{TICKER}.json`: object with `ticker`, `fetched_at` (UTC ISO timestamp), and `quarters` (up to the latest eight available records from the VCI financial-statistics `data` array, sorted oldest to newest).
- `data/news/{TICKER}.jsonl`: one original VCI news `data.content` object per line, UTF-8 JSON. Rows are unique by `id` (fallback `newsId`) and sorted by `publicDate` ascending when written.
- No account balance, capital, orders, credentials, or absolute portfolio amounts are stored.

Fetches merge by the documented keys, so re-running a fetch is idempotent. Files are rewritten as UTF-8 with LF newlines.

## Phase 2–6: tệp bổ sung (không thay đổi các tệp ở trên)

- `data/sentiment/{TICKER}.json`: `{ticker, items: {<news id>: {status: "đã chấm"|"chưa chấm", score (-1..1)|null, label, reason, error, title, publicDate, scored_at}}}`. Tin "chưa chấm" được thử lại ở lần chạy sau.
- `data/summary.json`: dữ liệu công khai cho dashboard/bot/client khác, `schema_version` = 1. Gồm `generated_at` (giờ VN), `session_date` (phiên đã đóng mới nhất), `tickers.{T}` (hành động, điểm, độ tin cậy, lý do, SL/TP, tỷ trọng, sentiment, backtest chỉ ở dạng %), `warnings`, `disclaimer`. Không chứa secret, vốn hay số tiền tài khoản.
- `data/alert_state.json`: chống gửi trùng Telegram — `last_action.{T}` {action, date}, `digest_sent` (ngày phiên), `intraday` {date, sent.{T}}.
- `data/intraday.json`: giá tạm tính lần chạy intraday gần nhất trong phiên `{date, updated_at, tickers.{T}: {price, high, low, volume, time}}` — chưa phải giá đóng cửa. Workflow intraday commit file này mỗi lần chạy trong giờ giao dịch (bot `/gia` đọc qua raw GitHub).
- `data/signal_log.jsonl`: nhật ký tín hiệu thật, mỗi dòng một JSON `{date, ticker, action, close, composite, confidence, stop_loss, take_profit, logged_at}`, sắp theo (date, ticker). Mỗi (date, ticker) chỉ ghi một lần, không ghi đè, không xoá; trang `kiem-chung.html` chấm đúng/sai khi đủ phiên.
- `site/` (không commit): trang tĩnh được dựng lại mỗi lần chạy và deploy lên GitHub Pages.
