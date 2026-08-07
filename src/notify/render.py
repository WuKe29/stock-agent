"""HTML rendering for email notifications.

Email clients are not browsers: most strip <style> blocks, none can be trusted
with flexbox or grid, and Outlook still renders through Word. So everything
here is tables with inline styles — ugly to write, but it survives Gmail, QQ
邮箱, Outlook and Apple Mail alike.

Colours follow the dashboard's Hong Kong convention: red is up, green is down.
"""

from datetime import datetime
from typing import Optional

UP = "#e5484d"
DOWN = "#14a164"
TEXT = "#1f2329"
MUTED = "#7a828c"
BORDER = "#e9ecef"
BG = "#f7f8fa"
ACCENT = "#00b98d"

_STATUS_ZH = {
    "pending": "待确认", "approved": "已确认", "rejected": "已忽略",
    "executed": "已下单", "failed": "未执行", "expired": "已过期",
}


def _money(v: Optional[float], digits: int = 2) -> str:
    return "—" if v is None else f"{v:,.{digits}f}"


def _pnl_cell(value: Optional[float], pct: Optional[float]) -> str:
    if value is None:
        return f'<td style="{_TD} text-align:right;color:{MUTED}">—</td>'
    color = UP if value >= 0 else DOWN
    pct_txt = f" ({pct:+.2f}%)" if pct is not None else ""
    return (f'<td style="{_TD} text-align:right;color:{color};font-weight:600">'
            f"{value:+,.2f}{pct_txt}</td>")


_TD = f"padding:10px 12px;border-bottom:1px solid {BORDER};font-size:13px;color:{TEXT};"
_TH = (f"padding:9px 12px;border-bottom:1px solid {BORDER};font-size:12px;"
       f"color:{MUTED};font-weight:500;text-align:left;")


def _shell(title: str, body: str) -> str:
    """Wrap content in the standard email frame."""
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:{BG};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
       style="background:{BG};padding:24px 12px;">
<tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0"
       style="max-width:600px;width:100%;background:#fff;border:1px solid {BORDER};
              border-radius:14px;overflow:hidden;
              font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;">
  <tr><td style="padding:20px 24px;border-bottom:1px solid {BORDER};">
    <div style="font-size:16px;font-weight:600;color:{TEXT};">{title}</div>
    <div style="font-size:12px;color:{MUTED};margin-top:3px;">
      {datetime.now():%Y-%m-%d %H:%M}</div>
  </td></tr>
  <tr><td style="padding:20px 24px;">{body}</td></tr>
  <tr><td style="padding:14px 24px;border-top:1px solid {BORDER};
                 font-size:11px;color:{MUTED};line-height:1.6;">
    本邮件由股票分析 Agent 自动发出，内容不构成投资建议。<br>
    交易需你本人确认后才会执行。
  </td></tr>
</table>
</td></tr></table></body></html>"""


def _section(title: str) -> str:
    return (f'<div style="font-size:13px;font-weight:600;color:{TEXT};'
            f'margin:22px 0 10px;">{title}</div>')


def daily_report_html(port: dict, balances: list[dict], today: list[dict],
                      usage_line: str = "") -> str:
    """The end-of-day account summary."""
    parts = []

    totals = port.get("totals") or {}
    if totals:
        cards = []
        for cur, t in totals.items():
            color = UP if t["pnl"] >= 0 else DOWN
            cards.append(f"""
<td style="padding:14px 16px;background:{BG};border-radius:10px;width:50%;">
  <div style="font-size:11px;color:{MUTED};">{cur} 持仓市值</div>
  <div style="font-size:20px;font-weight:700;color:{TEXT};margin-top:4px;">
    {_money(t['market_value'])}</div>
  <div style="font-size:13px;color:{color};font-weight:600;margin-top:4px;">
    {t['pnl']:+,.2f}</div>
</td>""")
        rows = "".join(
            f'<tr>{"".join(cards[i:i + 2])}</tr>' for i in range(0, len(cards), 2)
        )
        parts.append(f'<table role="presentation" width="100%" cellpadding="0" '
                     f'cellspacing="8" style="border-collapse:separate;">{rows}</table>')

    parts.append(_section("持仓明细"))
    positions = port.get("positions") or []
    if positions:
        body = "".join(
            f"""<tr>
  <td style="{_TD}"><span style="font-weight:600">{p['symbol']}</span>
    <div style="font-size:11px;color:{MUTED};margin-top:2px;">{p.get('name', '')}</div></td>
  <td style="{_TD} text-align:right">{p['quantity']:g}</td>
  <td style="{_TD} text-align:right">{_money(p.get('cost_price'), 3)}</td>
  <td style="{_TD} text-align:right">{_money(p.get('price'), 3)}</td>
  {_pnl_cell(p.get('pnl'), p.get('pnl_pct'))}
</tr>""" for p in positions
        )
        parts.append(f"""
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
       style="border-collapse:collapse;border:1px solid {BORDER};border-radius:10px;">
  <tr><th style="{_TH}">标的</th><th style="{_TH} text-align:right">数量</th>
      <th style="{_TH} text-align:right">成本</th><th style="{_TH} text-align:right">现价</th>
      <th style="{_TH} text-align:right">盈亏</th></tr>
  {body}
</table>""")
    else:
        parts.append(f'<div style="font-size:13px;color:{MUTED};">当前无持仓</div>')

    if balances:
        parts.append(_section("账户资金"))
        rows = "".join(
            f'<tr><td style="{_TD}">{b["currency"]}</td>'
            f'<td style="{_TD} text-align:right">净资产 {_money(b.get("net_assets"))}</td>'
            f'<td style="{_TD} text-align:right">现金 {_money(b.get("total_cash"))}</td></tr>'
            for b in balances
        )
        parts.append(f'<table role="presentation" width="100%" '
                     f'style="border-collapse:collapse;border:1px solid {BORDER};">'
                     f"{rows}</table>")

    if today:
        parts.append(_section("今日提案"))
        rows = "".join(
            f'<tr><td style="{_TD}">#{p["id"]} {p["symbol"]}</td>'
            f'<td style="{_TD}">{"买入" if p["side"] == "buy" else "卖出"} {p["quantity"]:g}</td>'
            f'<td style="{_TD} text-align:right;color:{MUTED}">'
            f'{_STATUS_ZH.get(p["status"], p["status"])}</td></tr>'
            for p in today
        )
        parts.append(f'<table role="presentation" width="100%" '
                     f'style="border-collapse:collapse;border:1px solid {BORDER};">'
                     f"{rows}</table>")

    if usage_line:
        parts.append(
            f'<div style="font-size:12px;color:{MUTED};margin-top:20px;'
            f'padding-top:14px;border-top:1px solid {BORDER};">{usage_line}</div>'
        )
    return _shell(f"📊 每日账户汇总 · {datetime.now():%m-%d}", "".join(parts))


def proposal_html(
    p: dict, label: str, confirm_url: str = "", confirm_note: str = ""
) -> str:
    """A single trade proposal.

    Renders a confirm button only when `confirm_url` is given. With
    confirmation deliberately kept on one channel, the email is a notice and
    `confirm_note` says where to act — a second confirm path would mean
    exposing the web endpoint as well.
    """
    is_buy = p["side"] == "buy"
    color = UP if is_buy else DOWN
    action = "买入" if is_buy else "卖出"
    notional = (p.get("price") or 0) * p["quantity"]
    forced = p.get("conviction") == "forced"

    rows = [
        ("标的", f"{p['symbol']} {p.get('name', '')}"),
        ("方向", f'<span style="color:{color};font-weight:600">{action}</span>'),
        ("数量", f"{p['quantity']:g}"),
        ("价格", f"{_money(p.get('price'), 3)} {p.get('currency', '')}"),
        ("金额", f"≈ {_money(notional)} {p.get('currency', '')}"),
        ("类型", p.get("order_type", "LO")),
        ("信心", "⚠️ 风控强制" if forced else p.get("conviction", "")),
    ]
    table = "".join(
        f'<tr><td style="{_TD} color:{MUTED};width:64px">{k}</td>'
        f'<td style="{_TD}">{v}</td></tr>' for k, v in rows
    )

    banner = ""
    if forced:
        banner = (f'<div style="padding:10px 12px;background:#fff4f4;'
                  f'border:1px solid {UP};border-radius:8px;font-size:12px;'
                  f'color:{UP};margin-bottom:14px;">'
                  f"此提案由硬性风控规则强制生成，与模型判断无关。</div>")

    buttons = ""
    if confirm_url:
        buttons = f"""
<table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:20px;">
 <tr><td>
  <a href="{confirm_url}" style="display:inline-block;padding:11px 26px;
     background:{ACCENT};color:#fff;text-decoration:none;border-radius:9px;
     font-size:14px;font-weight:600;">确认执行</a>
 </td></tr>
</table>
<div style="font-size:11px;color:{MUTED};margin-top:10px;">
  打开链接后仍需再点一次确认，误点邮件链接不会直接下单。</div>"""
    else:
        buttons = (f'<div style="font-size:12px;color:{MUTED};margin-top:18px;'
                   f'padding:10px 12px;background:{BG};border-radius:8px;">'
                   f"{confirm_note or '本邮件仅供知会，请到 Telegram 确认此提案。'}</div>")

    body = f"""{banner}
<table role="presentation" width="100%" style="border-collapse:collapse;
       border:1px solid {BORDER};border-radius:10px;">{table}</table>
<div style="font-size:13px;font-weight:600;color:{TEXT};margin:20px 0 8px;">理由</div>
<div style="font-size:13px;color:{TEXT};line-height:1.7;background:{BG};
     padding:12px 14px;border-radius:8px;">{p.get('reason', '')}</div>
{buttons}"""
    return _shell(f"{label} · 待确认交易", body)


# tone -> (accent colour, tint, glyph)
_TONE = {
    "ok":   (ACCENT,    "#eefaf6", "✅"),
    "fail": (UP,        "#fff4f4", "❌"),
    "warn": ("#d97706", "#fff8ec", "⚠️"),
    "info": (MUTED,     BG,        "⏳"),
}


def execution_html(
    *,
    tone: str,
    headline: str,
    rows: list[tuple[str, str]],
    note: str = "",
    title: str = "交易执行结果",
) -> str:
    """Outcome card for an order: placed, rejected, drifted, filled.

    The coloured band carries the outcome at a glance, because these arrive
    after the decision is already made — the reader wants to know what
    happened, not to weigh anything.
    """
    color, tint, glyph = _TONE.get(tone, _TONE["info"])

    banner = (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="background:{tint};border:1px solid {color};border-radius:10px;">'
        f'<tr><td style="padding:14px 16px;font-size:15px;font-weight:600;'
        f'color:{color};">{glyph}&nbsp;{headline}</td></tr></table>'
    )

    table = ""
    if rows:
        table = (
            '<table role="presentation" width="100%" style="border-collapse:collapse;'
            f'border:1px solid {BORDER};border-radius:10px;margin-top:16px;">'
            + "".join(
                f'<tr><td style="{_TD} color:{MUTED};width:76px">{k}</td>'
                f'<td style="{_TD}">{v}</td></tr>' for k, v in rows
            )
            + "</table>"
        )

    note_html = ""
    if note:
        note_html = (
            f'<div style="font-size:12px;color:{MUTED};line-height:1.7;'
            f'margin-top:16px;padding:11px 13px;background:{BG};'
            f'border-radius:8px;">{note}</div>'
        )

    return _shell(title, banner + table + note_html)


def simple_html(title: str, text: str) -> str:
    """Fallback frame for plain messages (session briefings, order results)."""
    safe = (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace("\n", "<br>"))
    return _shell(title, f'<div style="font-size:13px;color:{TEXT};'
                         f'line-height:1.8;">{safe}</div>')
