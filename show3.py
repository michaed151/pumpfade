"""pumpfade paper3：顯示策略三（美股組合：動能 70%＋海龜 30%）的模擬盤狀態。"""
import json
import os

R = os.path.dirname(os.path.abspath(__file__))


def ld(p):
    p = os.path.join(R, p)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


m, t = ld("mm/state.json"), ld("tt/state.json")
if not m and not t:
    print("策略三模擬盤還沒開始（美股收盤後第一次執行）")
else:
    tot = sum(s["equity"] for s in (m, t) if s)
    st = sum(s["start_equity"] for s in (m, t) if s)
    print(f"策略三 美股組合 總資金 {tot:.2f} USDT（起始 {st:.0f}，{tot / st - 1:+.1%}）")
    if m:
        agg = {}
        for tr in m.get("tr", []):
            for tk, h in tr["hold"].items():
                v, c = agg.get(tk, (0.0, 0.0))
                agg[tk] = (v + h["units"] * h["last"], c + h["units"] * h["entry"])
        cash = sum(tr["cash"] for tr in m.get("tr", []))
        print(f"\n[動能 70%，分 4 份換股] {m['equity']:.2f} USDT，持股 {len(agg)} 檔，現金 {cash:.2f}")
        for tk, (v, c) in sorted(agg.items(), key=lambda x: -x[1][0]):
            print(f"  {tk:6s} 市值 {v:8.2f}（{v / m['equity']:.0%}）  {v / c - 1:+.1%}")
    if t:
        print(f"\n[海龜 30%] {t['equity']:.2f} USDT，持倉 {len(t['positions'])} 筆，待進場 {len(t['pending'])} 筆")
        for p in t["positions"]:
            print(f"  {p['tk']:6s} 進場 {p['entry']:.2f}（{p['entry_day']}）停損 {p['stop']:.2f}")
        for x in t["pending"]:
            print(f"  待進場 {x['tk']}（訊號日 {x['signal_day']}）")
    f = os.path.join(R, "tt", "paper_trades.csv")
    if os.path.exists(f):
        print("\n海龜已結束交易：")
        print(open(f, encoding="utf-8").read())
