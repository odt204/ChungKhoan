// Test bot Worker bằng node:test, fetch giả — không gọi mạng.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import worker, { handleUpdate, route, safeEqual } from "../../bot/worker.js";

const SUMMARY = {
  session_date: "2026-12-14",
  warnings: ["HVN: sentiment chưa chấm"],
  disclaimer: "Không phải khuyến nghị.",
  tickers: {
    FPT: {
      ticker: "FPT", name: "Công ty Cổ phần FPT", action: "GIỮ", session_date: "2026-12-14", close: 47700,
      change_pct: 0.0063, confidence: 79, confidence_label: "Cao", advice: "Chưa có tín hiệu rõ ràng (GIỮ).",
      reasons: ["Xu hướng giảm"], stop_loss: 44302, take_profit: 52797, weight: 0.281,
      sentiment: { status: "không có tin", news: [] }, intraday: { price: 48000, time: "10:15" },
    },
    HVN: {
      ticker: "HVN", name: "Vietnam Airlines", action: "MUA", session_date: "2026-12-14", close: 22350,
      change_pct: -0.01, confidence: null, confidence_label: "chưa có dữ liệu", advice: "Có thể cân nhắc MUA.",
      reasons: [], stop_loss: 20682, take_profit: 24852, weight: 0.268, intraday: null,
      sentiment: { status: "chưa chấm", warning: "thiếu key", news: [{ date: "2026-12-11", title: "HVN CBTT", status: "chưa chấm" }] },
    },
  },
};
const ENV = {
  TELEGRAM_BOT_TOKEN: "123:FAKE",
  TELEGRAM_CHAT_ID: "777",
  TELEGRAM_WEBHOOK_SECRET: "s3cret-value",
  SUMMARY_URL: "https://example.github.io/vnsignal/data/summary.json",
};

function fakeFetch({ summaryStatus = 200 } = {}) {
  const calls = [];
  const fn = async (url, init = {}) => {
    calls.push({ url, init });
    if (url === ENV.SUMMARY_URL) {
      return { ok: summaryStatus === 200, status: summaryStatus, json: async () => SUMMARY };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };
  fn.calls = calls;
  fn.sent = () => calls.filter((c) => c.url.includes("/sendMessage")).map((c) => JSON.parse(c.init.body));
  return fn;
}

const msg = (text, chatId = 777) => ({ message: { chat: { id: chatId }, text } });

test("chỉ trả lời đúng TELEGRAM_CHAT_ID, chat lạ bị bỏ qua im lặng", async () => {
  const f = fakeFetch();
  assert.equal(await handleUpdate(msg("/tomtat", 999), ENV, f), "forbidden");
  assert.equal(f.calls.length, 0);
  assert.equal(await handleUpdate(msg("/tomtat"), ENV, f), "replied");
  const [sent] = f.sent();
  assert.equal(sent.chat_id, "777");
  assert.match(sent.text, /Phiên 2026-12-14/);
  assert.match(sent.text, /FPT: GIỮ/);
});

test("các lệnh /fpt /acv /hvn, gõ tên mã, /gia, /tin, /help", () => {
  assert.match(route("/fpt", SUMMARY), /Nên làm gì: Chưa có tín hiệu/);
  assert.match(route("fpt", SUMMARY), /FPT — Công ty Cổ phần FPT/);
  assert.match(route("HVN", SUMMARY), /Sentiment chưa chấm/);
  assert.match(route("/hvn@VNSignalBot", SUMMARY), /HVN —/);
  assert.match(route("/acv", SUMMARY), /Không hiểu/); // mã không có trong summary
  assert.match(route("/gia", SUMMARY), /tạm tính 48\.000 lúc 10:15/);
  assert.match(route("/gia hvn", SUMMARY), /^HVN: đóng cửa 22\.350/);
  assert.match(route("/tin hvn", SUMMARY), /HVN CBTT — chưa chấm/);
  assert.match(route("/tin", SUMMARY), /Dùng: \/tin/);
  assert.match(route("/tin fpt", SUMMARY), /không có tin/);
  assert.match(route("/help", SUMMARY), /\/tomtat/);
  assert.match(route("xin chào", SUMMARY), /Không hiểu/);
});

test("lỗi tải summary vẫn trả lời có thông báo, /help không cần summary", async () => {
  const f = fakeFetch({ summaryStatus: 503 });
  await handleUpdate(msg("/tomtat"), ENV, f);
  assert.match(f.sent()[0].text, /Chưa lấy được dữ liệu tóm tắt \(HTTP 503\)/);
  const g = fakeFetch();
  await handleUpdate(msg("/help"), ENV, g);
  assert.equal(g.calls.filter((c) => c.url === ENV.SUMMARY_URL).length, 0);
});

test("webhook: sai secret → 401, đúng secret → 200, GET → không xử lý", async () => {
  const original = globalThis.fetch;
  const f = fakeFetch();
  globalThis.fetch = f;
  try {
    const bad = new Request("https://bot.example/", {
      method: "POST", headers: { "x-telegram-bot-api-secret-token": "wrong" }, body: JSON.stringify(msg("/tomtat")),
    });
    assert.equal((await worker.fetch(bad, ENV)).status, 401);
    const missing = new Request("https://bot.example/", { method: "POST", body: "{}" });
    assert.equal((await worker.fetch(missing, ENV)).status, 401);
    assert.equal(f.calls.length, 0);
    const good = new Request("https://bot.example/", {
      method: "POST", headers: { "x-telegram-bot-api-secret-token": ENV.TELEGRAM_WEBHOOK_SECRET }, body: JSON.stringify(msg("/tomtat")),
    });
    assert.equal((await worker.fetch(good, ENV)).status, 200);
    assert.equal(f.sent().length, 1);
    assert.equal((await worker.fetch(new Request("https://bot.example/"), ENV)).status, 200);
  } finally {
    globalThis.fetch = original;
  }
});

test("không log token khi gửi lỗi", async () => {
  const logs = [];
  const original = console.log;
  console.log = (...a) => logs.push(a.join(" "));
  try {
    const f = async (url) => (url === ENV.SUMMARY_URL ? { ok: true, status: 200, json: async () => SUMMARY } : { ok: false, status: 400 });
    await handleUpdate(msg("/tomtat"), ENV, f);
  } finally {
    console.log = original;
  }
  assert.ok(logs.length > 0);
  assert.ok(logs.every((l) => !l.includes(ENV.TELEGRAM_BOT_TOKEN)));
});

test("safeEqual", () => {
  assert.equal(safeEqual("abc", "abc"), true);
  assert.equal(safeEqual("abc", "abd"), false);
  assert.equal(safeEqual("abc", "ab"), false);
  assert.equal(safeEqual(undefined, "ab"), false);
});

test("hợp đồng với data/summary.json thật do Python sinh (nếu có)", () => {
  const path = new URL("../../data/summary.json", import.meta.url);
  if (!existsSync(path)) return;
  const real = JSON.parse(readFileSync(path, "utf-8"));
  const text = route("/tomtat", real);
  for (const code of Object.keys(real.tickers)) {
    assert.match(text, new RegExp(`${code}: (MUA|BÁN|GIỮ)`));
    assert.match(route(code, real), /Nên làm gì/);
    assert.doesNotThrow(() => route(`/tin ${code}`, real));
  }
  assert.match(route("/gia", real), /đóng cửa/);
});

test("/gia dùng INTRADAY_URL khi là dữ liệu hôm nay (giờ VN); ngày cũ hoặc lỗi → giữ summary", async () => {
  const { withIntraday, vnToday } = await import("../../bot/worker.js");
  const now = new Date("2026-12-16T03:30:00Z"); // 10:30 giờ VN
  assert.equal(vnToday(now), "2026-12-16");
  assert.equal(vnToday(new Date("2026-12-16T18:00:00Z")), "2026-12-17"); // 01:00 VN hôm sau
  const env = { ...ENV, INTRADAY_URL: "https://raw.example/intraday.json" };
  const mk = (body, ok = true) => async () => ({ ok, status: ok ? 200 : 500, json: async () => body });
  const fresh = { date: "2026-12-16", tickers: { HVN: { price: 23000, time: "10:30" } } };
  const merged = await withIntraday(SUMMARY, env, mk(fresh), now);
  assert.match(route("/gia hvn", merged), /tạm tính 23\.000 lúc 10:30/);
  assert.equal(SUMMARY.tickers.HVN.intraday, null); // không sửa object gốc
  const stale = await withIntraday(SUMMARY, env, mk({ ...fresh, date: "2026-12-15" }), now);
  assert.doesNotMatch(route("/gia hvn", stale), /tạm tính/);
  assert.equal(await withIntraday(SUMMARY, env, mk(null, false), now), SUMMARY);
  assert.equal(await withIntraday(SUMMARY, env, async () => { throw new Error("net"); }, now), SUMMARY);
  assert.equal(await withIntraday(SUMMARY, ENV, mk(fresh), now), SUMMARY); // không cấu hình → bỏ qua
});

test("handleUpdate /gia gọi INTRADAY_URL, lệnh khác thì không", async () => {
  const env = { ...ENV, INTRADAY_URL: "https://raw.example/intraday.json" };
  const f = fakeFetch();
  await handleUpdate(msg("/tomtat"), env, f);
  assert.equal(f.calls.filter((c) => c.url === env.INTRADAY_URL).length, 0);
  await handleUpdate(msg("/gia"), env, f);
  assert.equal(f.calls.filter((c) => c.url === env.INTRADAY_URL).length, 1);
  assert.match(f.sent().at(-1).text, /đóng cửa/);
});
