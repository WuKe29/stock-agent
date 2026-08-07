#!/usr/bin/env python
"""One-shot Telegram setup: find your chat_id and write it into .env.

Run it, then send any message to your bot. It picks up the chat, saves the id,
and sends a confirmation message back so you know the round trip works.

    python scripts/setup_telegram.py [--wait 300]
"""

import argparse
import re
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from src.config import TELEGRAM_BOT_TOKEN, TELEGRAM_PROXY  # noqa: E402

API = "https://api.telegram.org/bot{}/{}"


def call(method: str, **params):
    kwargs = {"timeout": 40}
    if TELEGRAM_PROXY:
        kwargs["proxy"] = TELEGRAM_PROXY
    with httpx.Client(**kwargs) as c:
        r = c.post(API.format(TELEGRAM_BOT_TOKEN, method), json=params)
        r.raise_for_status()
        data = r.json()
    if not data.get("ok"):
        raise SystemExit(f"Telegram API 报错: {data}")
    return data["result"]


def write_env(chat_id: str) -> None:
    path = ROOT / ".env"
    s = path.read_text()
    if re.search(r"^TELEGRAM_CHAT_ID=.*$", s, re.M):
        s = re.sub(r"^TELEGRAM_CHAT_ID=.*$", f"TELEGRAM_CHAT_ID={chat_id}", s, flags=re.M)
    else:
        s = s.rstrip("\n") + f"\nTELEGRAM_CHAT_ID={chat_id}\n"
    path.write_text(s)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", type=int, default=300, help="等待消息的秒数")
    args = ap.parse_args()

    if not TELEGRAM_BOT_TOKEN:
        raise SystemExit("请先在 .env 里设置 TELEGRAM_BOT_TOKEN")

    me = call("getMe")
    print(f"机器人：@{me['username']} ({me.get('first_name', '')})")
    if TELEGRAM_PROXY:
        print(f"代理：{TELEGRAM_PROXY}")
    print(f"\n请现在给 https://t.me/{me['username']} 发一条消息……")

    deadline = time.time() + args.wait
    offset = None
    while time.time() < deadline:
        updates = call("getUpdates", offset=offset, timeout=25)
        for u in updates:
            offset = u["update_id"] + 1
            msg = u.get("message") or u.get("channel_post") or {}
            chat = msg.get("chat") or {}
            if not chat.get("id"):
                continue
            chat_id = str(chat["id"])
            who = chat.get("first_name") or chat.get("title") or chat.get("username", "")
            print(f"\n收到来自 {who} 的消息，chat_id = {chat_id}")
            write_env(chat_id)
            call("sendMessage", chat_id=chat_id,
                 text="✅ 股票 Agent 已连接成功。\n\n"
                      "之后港美股开盘前/盘中/收盘的分析会推送到这里，"
                      "有交易建议时你可以直接点按钮确认或忽略。")
            print("已写入 .env，并发送了一条确认消息，请查收。")
            return
        time.sleep(1)

    raise SystemExit(f"{args.wait} 秒内没有收到消息，请重试。")


if __name__ == "__main__":
    main()
