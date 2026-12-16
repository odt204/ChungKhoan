// VNSignal Telegram bot — Cloudflare Worker (webhook). Chỉ đọc data/summary.json công khai trên GitHub Pages.
// Không đặt lệnh, không giữ trạng thái, chỉ trả lời đúng TELEGRAM_CHAT_ID.
//
// Biến môi trường (Cloudflare → Worker → Settings → Variables and Secrets):
//   TELEGRAM_BOT_TOKEN       (Secret)  token bot từ @BotFather
//   TELEGRAM_CHAT_ID         (Secret)  chat id duy nhất được phép
//   TELEGRAM_WEBHOOK_SECRET  (Secret)  chuỗi ngẫu nhiên, trùng secret_token khi setWebhook
//   SUMMARY_URL              (Text)    https://<user>.github.io/<repo>/data/summary.json
//   INTRADAY_URL             (Text, tuỳ chọn) https://raw.githubusercontent.com/<user>/<repo>/main/data/intraday.json
//                                     — /gia dùng giá tạm tính mới nhất (workflow intraday cập nhật mỗi 15 phút)

const HELP = [
  "VNSignal bot — tín hiệu tham khảo, không đặt lệnh.",
  "/tomtat — tóm tắt tín hiệu cả 3 mã",
  "/fpt, /acv, /hvn hoặc gõ tên mã (vd: FPT) — chi tiết 1 mã",
  "/gia — giá đóng cửa gần nhất và giá tạm tính trong phiên (nếu có)",
  "/tin <mã> — tin gần đây và sentiment (vd: /tin HVN)",
  "/help — hướng dẫn",
].join("\n");

const vnd = (x) => (x === null || x === undefined ? "chưa có dữ liệu" : Math.round(x).toLocaleString("vi-VN"));
const pct = (x) =>
  x === null || x === undefined ? "chưa có dữ liệu" : `${x >= 0 ? "+" : ""}${(x * 100).toFixed(2).replace(".", ",")}%`;
const conf = (s) => (s.confidence === null || s.confidence === undefined ? "chưa có dữ liệu" : `${s.confidence}/100 (${s.confidence_label})`);

export function safeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export function line(s) {
  return `${s.ticker}: ${s.action} · đóng cửa ${vnd(s.close)} (${pct(s.change_pct)}) · tin cậy ${conf(s)}`;
}

export function tomtat(summary) {
  const rows = Object.values(summary.tickers || {}).map(line);
  const warn = (summary.warnings || []).map((w) => `⚠ ${w}`);
  return [`📊 Phiên ${summary.session_date || "chưa có dữ liệu"}`, ...rows, ...warn, summary.disclaimer || ""]
    .filter(Boolean)
    .join("\n");
}

export function detail(s) {
  const out = [`${s.ticker} — ${s.name || ""} — phiên ${s.session_date || "chưa có dữ liệu"}`, line(s), `Nên làm gì: ${s.advice}`];
  if (s.stop_loss) out.push(`SL ${vnd(s.stop_loss)} · TP ${vnd(s.take_profit)} · tỷ trọng tối đa ${pct(s.weight).replace("+", "")}`);
  out.push("Vì sao?", ...(s.reasons || []).map((r) => `• ${r}`));
  if (s.sentiment && s.sentiment.status === "chưa chấm") out.push("⚠ Sentiment chưa chấm — độ tin cậy chỉ dựa trên kỹ thuật.");
  return out.join("\n");
}

export function gia(summary, only) {
  const list = Object.values(summary.tickers || {}).filter((s) => !only || s.ticker === only);
  if (!list.length) return `Không có mã ${only}.`;
  return list
    .map((s) => {
      let t = `${s.ticker}: đóng cửa ${vnd(s.close)} (${pct(s.change_pct)}) phiên ${s.session_date || "chưa có dữ liệu"}`;
      if (s.intraday) t += `\n  tạm tính ${vnd(s.intraday.price)} lúc ${s.intraday.time} (chưa phải giá đóng cửa)`;
      return t;
    })
    .join("\n");
}

export function tin(summary, code) {
  const s = (summary.tickers || {})[code];
  if (!s) return `Không có mã ${code}. Dùng: /tin FPT`;
  const news = (s.sentiment && s.sentiment.news) || [];
  if (!news.length) return `${code}: không có tin trong 7 ngày gần nhất.`;
  const rows = news.map((n) => `• ${n.date} ${n.title} — ${n.status === "đã chấm" ? n.label : "chưa chấm"}`);
  const head = `${code} — sentiment: ${s.sentiment.status}` + (s.sentiment.warning ? `\n⚠ ${s.sentiment.warning}` : "");
  return [head, ...rows].join("\n");
}

export function route(text, summary) {
  const parts = String(text || "").trim().split(/\s+/);
  const cmd = (parts[0] || "").toLowerCase().replace(/@.*$/, "");
  const arg = (parts[1] || "").toUpperCase();
  const codes = Object.keys(summary.tickers || {});
  if (cmd === "/start" || cmd === "/help") return HELP;
  if (cmd === "/tomtat") return tomtat(summary);
  if (cmd === "/gia") return gia(summary, arg || null);
  if (cmd === "/tin") return arg ? tin(summary, arg) : "Dùng: /tin <mã>, ví dụ /tin FPT";
  const code = cmd.replace(/^\//, "").toUpperCase();
  if (codes.includes(code) && parts.length === 1) return detail(summary.tickers[code]);
  return `Không hiểu "${parts[0] || ""}".\n\n${HELP}`;
}

export async function loadSummary(env, fetchImpl) {
  const res = await fetchImpl(env.SUMMARY_URL, { headers: { accept: "application/json" }, cf: { cacheTtl: 60 } });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export function vnToday(now = new Date()) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Ho_Chi_Minh" }).format(now); // YYYY-MM-DD
}

// Gộp giá tạm tính hôm nay (giờ VN) vào summary; dữ liệu ngày cũ hoặc lỗi mạng → giữ nguyên summary.
export async function withIntraday(summary, env, fetchImpl, now = new Date()) {
  if (!env.INTRADAY_URL) return summary;
  try {
    const res = await fetchImpl(env.INTRADAY_URL, { headers: { accept: "application/json" }, cf: { cacheTtl: 60 } });
    if (!res.ok) return summary;
    const data = await res.json();
    if (!data || data.date !== vnToday(now) || !data.tickers) return summary;
    const tickers = {};
    for (const [code, s] of Object.entries(summary.tickers || {})) {
      tickers[code] = data.tickers[code] ? { ...s, intraday: data.tickers[code] } : s;
    }
    return { ...summary, tickers };
  } catch {
    return summary;
  }
}

export async function reply(env, fetchImpl, text) {
  const res = await fetchImpl(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ chat_id: env.TELEGRAM_CHAT_ID, text: text.slice(0, 4000), disable_web_page_preview: true }),
  });
  if (!res.ok) console.log(`sendMessage lỗi HTTP ${res.status}`); // không log token
  return res.ok;
}

export async function handleUpdate(update, env, fetchImpl) {
  const msg = update && (update.message || update.edited_message);
  if (!msg || !msg.chat || typeof msg.text !== "string") return "ignored";
  if (String(msg.chat.id) !== String(env.TELEGRAM_CHAT_ID)) return "forbidden"; // im lặng với chat lạ
  let text;
  if (/^\/(help|start)\b/i.test(msg.text.trim())) {
    text = HELP;
  } else {
    try {
      let summary = await loadSummary(env, fetchImpl);
      if (/^\/gia\b/i.test(msg.text.trim())) summary = await withIntraday(summary, env, fetchImpl);
      text = route(msg.text, summary);
    } catch (err) {
      text = `Chưa lấy được dữ liệu tóm tắt (${err.message}). Thử lại sau ít phút.`;
    }
  }
  await reply(env, fetchImpl, text);
  return "replied";
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("VNSignal bot", { status: 200 });
    const secret = request.headers.get("x-telegram-bot-api-secret-token") || "";
    if (!env.TELEGRAM_WEBHOOK_SECRET || !safeEqual(secret, env.TELEGRAM_WEBHOOK_SECRET)) {
      return new Response("unauthorized", { status: 401 });
    }
    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("bad request", { status: 400 });
    }
    try {
      await handleUpdate(update, env, fetch);
    } catch (err) {
      console.log(`Lỗi xử lý update: ${err.name}`);
    }
    return new Response("ok", { status: 200 }); // luôn 200 để Telegram không gửi lặp
  },
};
