#!/usr/bin/env python
"""Verify the SMTP settings and send yourself a sample of each email.

    python scripts/test_email.py            # 连通性 + 一封测试邮件
    python scripts/test_email.py --report   # 再发一封真实数据的每日汇总
    python scripts/test_email.py --preview  # 不发信，把 HTML 存到本地预览
"""

import argparse
import smtplib
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from src.config import (  # noqa: E402
    SMTP_FROM, SMTP_HOST, SMTP_PASSWORD, SMTP_PORT, SMTP_TO, SMTP_USER,
)

# The errors people actually hit, and what they actually mean.
HINTS = {
    535: "认证失败。QQ/163 邮箱要用「授权码」而不是登录密码；Gmail 要用「应用专用密码」。",
    534: "需要应用专用密码（Gmail 开了两步验证时必须）。",
    550: "发件人被拒。SMTP_FROM 通常必须和 SMTP_USER 是同一个地址。",
}


def check_config() -> None:
    missing = [k for k, v in {
        "SMTP_HOST": SMTP_HOST, "SMTP_USER": SMTP_USER,
        "SMTP_PASSWORD": SMTP_PASSWORD, "SMTP_TO": SMTP_TO,
    }.items() if not v]
    if missing:
        raise SystemExit(f"缺少配置：{', '.join(missing)}（填在 .env 里）")
    print(f"发件服务器 : {SMTP_HOST}:{SMTP_PORT} "
          f"（{'隐式 TLS' if SMTP_PORT == 465 else 'STARTTLS'}）")
    print(f"发件人     : {SMTP_FROM}")
    print(f"收件人     : {SMTP_TO}")
    print(f"密码长度   : {len(SMTP_PASSWORD)} 字符")
    if SMTP_FROM != SMTP_USER:
        print("提示：SMTP_FROM 与 SMTP_USER 不同，多数服务商会拒收。")


def preview() -> None:
    from src.notify.render import daily_report_html, proposal_html
    from src.portfolio import cash_balances, snapshot

    out = ROOT / "data"
    out.mkdir(exist_ok=True)

    (out / "preview_report.html").write_text(
        daily_report_html(snapshot(), cash_balances(), []), encoding="utf-8")
    sample = {
        "id": 1, "symbol": "0700.HK", "name": "TENCENT", "side": "buy",
        "quantity": 100, "price": 476.0, "currency": "HKD", "order_type": "LO",
        "conviction": "medium", "reason": "示例：RSI 回落至 45，价格站稳 SMA20。",
    }
    (out / "preview_proposal.html").write_text(
        proposal_html(sample, "🇭🇰 港股收盘", "https://example.com/confirm/xxx"),
        encoding="utf-8")
    print(f"已生成预览：\n  {out / 'preview_report.html'}\n  {out / 'preview_proposal.html'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true", help="额外发送真实的每日汇总")
    ap.add_argument("--preview", action="store_true", help="只生成本地 HTML 预览，不发信")
    args = ap.parse_args()

    if args.preview:
        preview()
        return

    check_config()

    from src.notify.email import send_email
    from src.notify.render import simple_html

    print("\n发送测试邮件……")
    try:
        subject = "✅ 股票 Agent 邮件通道测试"
        text = ("邮件通道配置成功。\n\n"
                "之后会收到：\n"
                "· 每个交易时段的分析简报\n"
                "· 待确认的交易提案\n"
                "· 每日账户汇总（美股收盘后）")
        send_email(subject, text, simple_html(subject, text))
        print("已发送，请查收（若没看到请翻垃圾邮件）。")
    except smtplib.SMTPResponseException as e:
        hint = HINTS.get(e.smtp_code, "")
        raise SystemExit(f"发送失败 [{e.smtp_code}] "
                         f"{e.smtp_error.decode(errors='ignore') if isinstance(e.smtp_error, bytes) else e.smtp_error}"
                         + (f"\n→ {hint}" if hint else ""))
    except Exception as e:
        raise SystemExit(f"发送失败：{type(e).__name__}: {e}")

    if args.report:
        import asyncio

        from src.scheduler.jobs import daily_report
        print("\n发送每日账户汇总……")
        asyncio.run(daily_report())
        print("已发送。")


if __name__ == "__main__":
    main()
