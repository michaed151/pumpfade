"""合併模擬盤：三個策略共用一個 3,000 USDT 帳戶（只用 Python 內建功能，不會下任何真實訂單）。

訊號與進出場完全沿用原本三個模擬盤，這裡只重新計算部位大小與共用帳本：
- 策略一（小幣高空）：每筆風險 5.7%、同時最多 3 筆、單筆保證金 ≤ 20%；讀 logs/live.json
- 策略二（多空比大師）：每筆風險 1.9%、同時最多 3 筆；跟隨 ls/state.json 的新開倉
- 策略三（美股組合 70/30）：總部位 = 帳戶資金 × 1.87 × 策略三當時的持股比例；每個交易日依當時資金重算
- 停止線：帳戶（含未平倉）≤ 1,500 → 全部以當時價格平倉並停止
- 翻倍：帳戶 ≥ 6,000 → 提出 3,000 本金，部位同比例縮小，剩下的繼續跑（只做一次）
- 只接啟動後才進場的策略一、二交易；BYUSDT 利息不計（保守）

由 run_loop.sh 每小時在三個策略之後呼叫。看狀態：python combo_paper.py --show（pumpfade combo）
"""
import os
import sys
import time
from datetime import datetime

import ls_paper as L
import turtle_paper as T

ROOT = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(ROOT, "cb")
START, STOP, DOUBLE = 3000.0, 1500.0, 6000.0
RISK1, MAX1, MARGIN_CAP, LEV_MAX, MMR = 0.057, 3, 0.20, 5, 0.01
RISK2, MAX2 = 0.019, 3
LEV3 = 1.87
COST2 = 2 * (L.P["taker_fee"] + L.P["slip"])


def ld(*p):
    return T.load(os.path.join(ROOT, *p), None)


def say(s, text):
    s["outbox"] = (s.get("outbox") or [])[-19:] + ["【合併模擬盤】" + text]


def flush(s):
    box = s.get("outbox") or []
    while box and T.telegram(box[0]):
        box.pop(0)
    s["outbox"] = box


def equity(s):
    return s["cash"] + sum(p["N"] * p["mark"] for p in s["s1"].values()) + sum(p["N"] * p["mark"] for p in s["s2"].values())


def csv(name, head, row):
    f = os.path.join(D, name)
    new = not os.path.exists(f)
    with open(f, "a", encoding="utf-8") as fh:
        if new:
            fh.write(head + "\n")
        fh.write(row + "\n")


def settle(s, book, key, why, now):
    p = s[book].pop(key)
    usd = p["N"] * p["mark"]
    s["cash"] += usd
    nm = {"s1": "策略一", "s2": "策略二"}[book]
    s["pl"][book] += usd
    csv("trades.csv", "時間,策略,幣,原因,名目USDT,R,損益USDT,帳戶USDT",
        f"{L.tw(now, '%Y-%m-%d %H:%M')},{nm},{p['symbol']},{why},{p['N']:.2f},{p['mark'] / p['stop']:.2f},{usd:.2f},{equity(s):.2f}")


# ---------------- 策略一 ----------------
def step1(s, now):
    live = ld("logs", "live.json")
    if not live:
        return
    ev = {x["key"]: x for x in live["events"]}
    for k in list(s["s1"]):
        x = ev.get(k)
        if x is None:  # 這次沒掃到（該幣資料錯誤）就沿用上次損益；超過 12 天視為結束
            if now - s["s1"][k]["entry_ts"] > 12 * L.DAY:
                settle(s, "s1", k, "資料遺失，以最後損益結算", now)
            continue
        s["s1"][k]["mark"] = x["pnl"]
        if x["status"] == "closed":
            settle(s, "s1", k, x["reason"], now)
    for k, x in sorted(ev.items(), key=lambda kv: kv[1].get("entry_ts") or 0):
        if k in s["seen1"] or x["status"] not in ("open", "closed") or not x.get("entry_ts"):
            continue
        s["seen1"][k] = now
        if x["entry_ts"] + 3600_000 < s["started"] or len(s["s1"]) >= MAX1:
            continue
        lev = max(1, min(LEV_MAX, int(1 / (x["worst_dist"] + MMR + 0.02))))
        eq = equity(s)
        N = min(RISK1 * eq / x["plan_loss"], MARGIN_CAP * eq * lev)
        s["s1"][k] = {"symbol": x["symbol"], "N": N, "mark": x["pnl"], "stop": x["plan_loss"], "entry_ts": x["entry_ts"]}
        if x["status"] == "closed":
            settle(s, "s1", k, x["reason"], now)
    s["seen1"] = {k: v for k, v in s["seen1"].items() if v > now - 40 * L.DAY}


# ---------------- 策略二 ----------------
def step2(s, now):
    st = ld("ls", "state.json")
    if not st:
        return
    for k in list(s["s2"]):
        p = s["s2"][k]
        rows = ld("ls", "k4h", p["symbol"] + ".json") or []
        res = L.manage(p, rows, now)
        if res:
            px, why, ets = res
            fund = L.funding_sum(p["symbol"], p["entry_bar"], ets)
        else:
            held = [r for r in rows if r[0] >= p["entry_bar"]]
            px, why, fund = (held[-1][4] if held else p["entry"]), None, 0.0
        p["mark"] = p["side"] * (px / p["entry"] - 1) - COST2 - p["side"] * fund
        if why:
            settle(s, "s2", k, why, now)
    for q in st.get("positions", []):
        k = f"{q['symbol']}|{q['entry_bar']}"
        if k in s["seen2"]:
            continue
        s["seen2"][k] = now
        if q["entry_bar"] < s["started"] - L.H4 or len(s["s2"]) >= MAX2:
            continue
        eq = equity(s)
        N = min(RISK2 * eq / q["stop_pct"], L.P["max_notional"] * eq)
        s["s2"][k] = {"symbol": q["symbol"], "side": q["side"], "entry": q["entry"], "entry_bar": q["entry_bar"],
                      "sl": q["sl"], "tp": q["tp"], "N": N, "stop": q["stop_pct"], "mark": -COST2}
    s["seen2"] = {k: v for k, v in s["seen2"].items() if v > now - 40 * L.DAY}


# ---------------- 策略三 ----------------
def turtle_value(t, old):
    """海龜原本只記已實現資金，這裡加上未平倉損益。"""
    v, last = t["equity"], {}
    for p in t["positions"]:
        px = None
        try:
            px = next((r[4] for r in reversed(T.yahoo_daily(p["tk"], "1mo")) if r[0] <= t["last_day"]), None)
        except T.ApiError:
            pass
        px = px or old.get(p["tk"]) or p["entry"]
        last[p["tk"]] = px
        v += p["notional"] * (px / p["entry"] - 1 - 2 * T.P["fee"] - T.P["fund_day"] * p["days"])
    return v, last


def step3(s, now):
    m, t = ld("mm", "state.json"), ld("tt", "state.json")
    if not m or not t or m.get("last_day") != t.get("last_day") or not m.get("last_day"):
        return
    old = s.get("s3")
    if old and old["day"] == m["last_day"]:
        return
    tv, last = turtle_value(t, (old or {}).get("last", {}))
    held = sum(h["units"] * h["last"] for tr in m["tr"] for h in tr["hold"].values()) / m["equity"]
    held_t = sum(p["notional"] for p in t["positions"]) / tv
    new = {"day": m["last_day"], "n": m["n"], "m": m["equity"], "t": tv, "last": last, "expo": .7 * held + .3 * held_t,
           "id": [m.get("started"), t.get("started")]}
    if old and old.get("id") == new["id"] and new["n"] > old["n"]:
        interest = T.byusdt_apr() / 252 * (new["n"] - old["n"])
        r = .7 * (new["m"] / old["m"] - 1) + .3 * (new["t"] / old["t"] - 1) - interest
        usd = LEV3 * equity(s) * r
        s["cash"] += usd
        s["pl"]["s3"] += usd
        csv("trades.csv", "時間,策略,幣,原因,名目USDT,R,損益USDT,帳戶USDT",
            f"{L.tw(now, '%Y-%m-%d %H:%M')},策略三,美股組合,{new['day']} 收盤,{LEV3 * equity(s) * new['expo']:.2f},,{usd:.2f},{equity(s):.2f}")
    s["s3"] = new


# ---------------- 帳戶規則 ----------------
def rules(s, now):
    eq = equity(s)
    s["peak"] = max(s["peak"], eq)
    s["mdd"] = max(s["mdd"], 1 - eq / s["peak"])
    if eq <= STOP:
        for b in ("s1", "s2"):
            for k in list(s[b]):
                settle(s, b, k, "觸發停止線", now)
        s["status"] = "stopped"
        s["ended"] = now
        say(s, f"觸發停止線：帳戶 {eq:.0f} ≤ {STOP:.0f} USDT，已全部平倉並停止。")
    elif eq >= DOUBLE and not s["withdrawn"]:
        f = (eq - START) / eq
        for b in ("s1", "s2"):
            for p in s[b].values():  # 部位同比例縮小，縮掉的部分先結算
                usd = p["N"] * (1 - f) * p["mark"]
                s["cash"] += usd
                s["pl"][b] += usd
                p["N"] *= f
        s["cash"] -= START
        s["withdrawn"] = START
        s["doubled"] = now
        s["peak"] = equity(s)
        say(s, f"翻倍達成（{(now - s['started']) / L.DAY:.0f} 天）：帳戶 {eq:.0f} USDT，已提出 {START:.0f} 本金，"
               f"剩 {equity(s):.0f} 繼續跑。")


def text(s):
    eq = equity(s)
    tot = eq + s["withdrawn"]
    dd = 1 - eq / s["peak"]
    out = [f"帳戶 {eq:.2f} USDT" + (f"＋已提出 {s['withdrawn']:.0f}" if s["withdrawn"] else "") +
           f"（{tot / START - 1:+.1%}，自 {L.tw(s['started'], '%Y/%m/%d')} 起）",
           f"距高點 −{dd:.1%}，最大回撤 {s['mdd']:.1%}｜停止線 {STOP:.0f}" +
           ("" if s["withdrawn"] else f"，翻倍目標 {DOUBLE:.0f}")]
    if s["status"] == "stopped":
        out.append(f"狀態：已停止（{L.tw(s['ended'], '%Y/%m/%d %H:%M')} 觸發停止線）")
    for b, nm in (("s1", "策略一"), ("s2", "策略二")):
        fl = sum(p["N"] * p["mark"] for p in s[b].values())
        out.append(f"{nm}：已實現 {s['pl'][b]:+.2f}，未平倉 {fl:+.2f}（{len(s[b])} 筆）")
        out += [f"  {p['symbol']} {'空' if b == 's1' or p['side'] < 0 else '多'} 名目 {p['N']:.0f}，{p['N'] * p['mark']:+.2f}"
                for p in s[b].values()]
    x = s.get("s3")
    out.append(f"策略三：累計 {s['pl']['s3']:+.2f}，" + (f"目前部位約 {LEV3 * x['expo']:.2f} 倍（{x['day']} 收盤）" if x else "等待美股資料"))
    return "\n".join(out)


def step(s, now):
    if s["status"] == "running":
        step3(s, now)
        step1(s, now)
        step2(s, now)
        rules(s, now)
        day = L.tw(now, "%Y-%m-%d")
        if s.get("eq_day") != day:
            s["eq_day"] = day
            csv("equity.csv", "日期,帳戶USDT,已提出USDT", f"{day},{equity(s):.2f},{s['withdrawn']:.0f}")


def fresh(now):
    return {"v": 1, "status": "running", "started": now, "cash": START, "withdrawn": 0.0, "peak": START, "mdd": 0.0,
            "pl": {"s1": 0.0, "s2": 0.0, "s3": 0.0}, "s1": {}, "s2": {}, "seen1": {}, "seen2": {}, "s3": None, "outbox": []}


def main():
    sp = os.path.join(D, "state.json")
    s = T.load(sp, None)
    if "--show" in sys.argv:
        print("合併模擬盤 " + (text(s) if s else "還沒開始（下一次每小時掃描後啟動）"))
        return
    os.makedirs(D, exist_ok=True)
    now = int(time.time() * 1000)
    if not s:
        s = fresh(now)
        say(s, f"啟動：{START:.0f} USDT，停止線 {STOP:.0f}，到 {DOUBLE:.0f} 提出本金。\n"
               f"策略一每筆風險 {RISK1:.1%}、策略二 {RISK2:.1%}、策略三最高約 {LEV3} 倍。只接啟動後的新交易。")
    step(s, now)
    T.save(sp, s)  # 先存帳本，再推播
    today, hr = L.tw(now, "%Y-%m-%d"), datetime.now(T.TW).hour
    if hr >= 12 and s.get("summary_date") != today and s.get("final") is None:
        if T.telegram(f"【合併模擬盤】{today}\n" + text(s)):
            s["summary_date"] = today
            if s["status"] == "stopped":
                s["final"] = 1  # 停止後只再推一次總表
    flush(s)
    T.save(sp, s)


if __name__ == "__main__":
    main()
