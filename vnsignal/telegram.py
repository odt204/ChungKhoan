"""Gửi tin Telegram một chiều. Token chỉ đọc từ env và luôn bị che trong mọi thông báo lỗi."""

from __future__ import annotations

import os
import re

import requests

API_BASE = "https://api.telegram.org"
MAX_LEN = 4000
_TOKEN_IN_URL = re.compile(r"/bot[^/\s]+")


class TelegramError(RuntimeError):
    pass


def mask(text: str, token: str | None = None) -> str:
    """Che token (nếu biết) và mọi đoạn /bot<token> trong URL."""
    if token:
        text = text.replace(token, "***")
    return _TOKEN_IN_URL.sub("/bot***", text)


SECRET_ENV = ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VNSIGNAL_BACKTEST_CAPITAL", "TELEGRAM_WEBHOOK_SECRET")


def scrub(text: str) -> str:
    """Che mọi secret/vốn đang có trong env và mọi /bot<token> trong URL."""
    for name in SECRET_ENV:
        value = os.getenv(name, "").strip()
        if len(value) >= 4:
            text = text.replace(value, "***")
    return mask(text)


def credentials() -> tuple[str, str]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise TelegramError("chưa cấu hình TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID trong environment")
    return token, chat_id


def _chunks(text: str) -> list[str]:
    parts, current = [], ""
    for line in text.split("\n"):
        while len(line) > MAX_LEN:
            parts.append(line[:MAX_LEN])
            line = line[MAX_LEN:]
        if len(current) + len(line) + 1 > MAX_LEN:
            parts.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        parts.append(current)
    return parts or [""]


def send(text: str, session: requests.Session | None = None) -> int:
    """Gửi tin tới TELEGRAM_CHAT_ID; trả số tin đã gửi. Lỗi → TelegramError đã che token."""
    token, chat_id = credentials()
    http = session or requests.Session()
    sent = 0
    for part in _chunks(text):
        try:
            response = http.post(
                f"{API_BASE}/bot{token}/sendMessage",
                data={"chat_id": chat_id, "text": part, "disable_web_page_preview": "true"},
                timeout=(5, 20),
            )
            if response.status_code != 200:
                raise TelegramError(f"Telegram trả HTTP {response.status_code}")
            payload = response.json()
            if not payload.get("ok"):
                raise TelegramError(f"Telegram từ chối: {payload.get('description', 'không rõ')}")
        except TelegramError as exc:
            raise TelegramError(mask(str(exc), token)) from None
        except (requests.RequestException, ValueError) as exc:
            raise TelegramError(mask(f"gửi Telegram thất bại ({type(exc).__name__}): {exc}", token)) from None
        sent += 1
    return sent
