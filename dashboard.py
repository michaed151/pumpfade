"""提示網頁（電腦版與手機版共用，只用 Python 內建功能）。"""
import os
from datetime import datetime, timezone, timedelta

TW = timezone(timedelta(hours=8))


def tw(ms):
    return datetime.fromtimestamp(ms / 1000, TW).strftime("%m/%d %H:%M")


REASON = {"stop": "停損", "trail": "移動停損", "tp2": "回到盤整高點全出", "time": "抱滿 7 天出場"}


def reason_txt(r):
    if r["status"] == "closed":
        return "已結束：" + REASON.get(r["reason"], r["reason"])
    return r["reason"]


def fmt(x):
    return f"{x:.6g}"


ORDER = {"open": 0, "waiting": 1, "closed": 2}
STATUS_TXT = {"open": "持倉中", "waiting": "可掛單／等待", "closed": "最近已結束"}


def write_dashboard(rows_live, rows_watch, P, cfg, now, errors, out_path, log_dir):
    css = ("body{font-family:'Microsoft JhengHei',sans-serif;margin:20px;color:#222}"
           "table{display:block;overflow-x:auto;border-collapse:collapse;font-size:13px;margin:6px 0 22px}td,th{border:1px solid #ddd;padding:5px 8px;text-align:right}"
           "th{background:#f3f4f6}td:first-child{text-align:left;font-weight:bold}.open{background:#fff7ed}.waiting{background:#eff6ff}"
           ".closed{background:#f9fafb;color:#666}.small{color:#666;font-size:12px}")
    var = "A 版：偵測到就掛分批空單" if P["variant"] == "A" else f"B 版：等 {P['tf']} K 棒量縮確認後進場"
    h = [f"<html><head><meta charset='utf-8'><meta http-equiv='refresh' content='600'><meta name='viewport' content='width=device-width,initial-scale=1'><title>拉盤放空提示</title>"
         f"<style>{css}</style></head><body>",
         f"<h2>拉盤放空提示</h2><p class='small'>更新時間 {datetime.fromtimestamp(now/1000, TW):%Y-%m-%d %H:%M}（每小時自動更新）｜"
         f"{var}｜分批 Fib {P['ladder']}｜停損計畫均價 +{P['stop_pct']:.0%}｜"
         f"資金 {cfg['equity_usdt']} USDT、每筆風險 {cfg['risk_per_trade']:.0%}</p>"]
    rows_live.sort(key=lambda x: (ORDER.get(x["r"]["status"], 9), -x["ev"]["ts"]))
    h.append("<h3>符合策略的幣</h3>")
    if not rows_live:
        h.append("<p>目前沒有符合條件的拉盤。</p>")
    else:
        h.append("<table><tr><th>幣</th><th>狀態</th><th>觸發時間</th><th>現價</th><th>目前最高到 Fib</th>"
                 "<th>分批空單價（比例）</th><th>停損</th><th>第一目標（平 60%）</th><th>全出</th>"
                 "<th>建議槓桿</th><th>總名目 USDT</th><th>保證金 USDT</th><th>已成交</th><th>浮動 R</th><th>資金費率</th></tr>")
        for x in rows_live:
            r, pl = x["r"], x["pl"]
            ladder = "<br>".join(f"{fmt(p)}（{w:.0%}）" for p, w in zip(pl["levels"], pl["weights"]))
            filled = " / ".join(fmt(p) for _, p in r["fills"]) or "—"
            st = r["status"]
            txt = reason_txt(r)
            fr = f"{x['funding']*100:.3f}%" if x["funding"] is not None else "—"
            h.append(f"<tr class='{st}'><td>{x['symbol']}</td><td>{txt}</td><td>{tw(x['ev']['ts'])}</td>"
                     f"<td>{fmt(x['price'])}</td><td>{x['peak_ext']:.1f}</td><td>{ladder}</td><td>{fmt(pl['stop'])}</td>"
                     f"<td>{fmt(pl['tp1'])}</td><td>{fmt(pl['tp2'])}</td><td>{x['lev']}x</td><td>{x['N']:.0f}</td>"
                     f"<td>{x['N']/x['lev']:.0f}</td><td>{filled}</td><td>{r['R']:+.2f}</td><td>{fr}</td></tr>")
        h.append("</table><p class='small'>資金費率為負時，空單要付錢給多單；長時間大幅為負會吃掉利潤。"
                 "第一目標價依計畫均價計算，實際成交批數不同時以「均價往盤整高點回落一半」為準。</p>")
    h.append("<h3>觀察名單：正在盤整、量開始放大</h3>")
    if rows_watch:
        rows_watch.sort(key=lambda x: -x["rvol"])
        h.append("<table><tr><th>幣</th><th>現價</th><th>盤整區</th><th>盤整寬度</th><th>近 4 小時量（倍）</th><th>24h 成交額</th>"
                 "<th>Fib 5 / 8 / 12 會在</th></tr>")
        for w in rows_watch[:25]:
            lo, hi = w["box"]
            ext = " / ".join(fmt(lo + e * (hi - lo)) for e in (5, 8, 12))
            h.append(f"<tr><td>{w['symbol']}</td><td>{fmt(w['price'])}</td><td>{fmt(lo)} – {fmt(hi)}</td>"
                     f"<td>{w['width']:.0%}</td><td>{w['rvol']:.1f}</td><td>{w['t24']/1e6:.1f}M</td><td>{ext}</td></tr>")
        h.append("</table>")
    else:
        h.append("<p>沒有。</p>")
    if errors:
        h.append(f"<p class='small'>本次有 {len(errors)} 筆資料錯誤，詳見 logs\\scan_errors.log</p>")
        with open(os.path.join(log_dir, "scan_errors.log"), "a", encoding="utf-8") as f:
            f.write(f"--- {datetime.now(TW):%Y-%m-%d %H:%M}\n" + "\n".join(errors) + "\n")
    h.append("<p class='small'>只是策略提示，不會自動下單；下單前請自己確認。</p></body></html>")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(h))
