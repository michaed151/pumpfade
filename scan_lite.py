"""手機版掃描（Android Termux）：只用 Python 內建功能，不需要 pandas。

規則與電腦回測相同（共用 strategy.py），參數讀 best_params.json。
- 有新訊號或狀態改變：推 Telegram
- 每天中午 12 點後第一次執行：推一份總表
- 網頁：www/index.html（run_loop.sh 會開在 http://127.0.0.1:8765）

用法：python scan_lite.py            # 掃描一次
      python scan_lite.py --test     # 只測試 Telegram 是否收得到
"""
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from strategy import DEFAULTS, detect_events_lite, simulate, plan
from dashboard import write_dashboard, reason_txt, TW, fmt, tw

ROOT = os.path.dirname(os.path.abspath(__file__))
KDIR = os.path.join(ROOT, "data", "k")
LOGS = os.path.join(ROOT, "logs")
WWW = os.path.join(ROOT, "www")

H = 3600_000

CONFIG_DEFAULT = {"equity_usdt": 1000, "risk_per_trade": 0.03, "margin_cap": 0.20, "lev_max": 5,
                  "mmr": 0.01, "watch_rvol": 2.0}


class BybitError(RuntimeError):
    pass


def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return {**default, **json.load(f)} if isinstance(default, dict) else json.load(f)
    return dict(default) if isinstance(default, dict) else default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


_CONN = None


def get(path, params, tries=5):
    """沿用同一條連線（省流量、省電），斷了就重連。"""
    global _CONN
    url = path + "?" + urllib.parse.urlencode(params)
    last = None
    for k in range(tries):
        try:
            if _CONN is None:
                _CONN = http.client.HTTPSConnection("api.bybit.com", timeout=20)
            _CONN.request("GET", url, headers={"User-Agent": "pump-fade-mobile/1.0",
                                                "Accept-Encoding": "identity"})
            r = _CONN.getresponse()
            body = r.read()
        except (http.client.HTTPException, OSError) as e:
            last = e
            try:
                _CONN.close()
            except Exception:
                pass
            _CONN = None
            time.sleep(2 + 3 * k)
            continue
        if r.status == 403:
            raise BybitError("Bybit 回 403：這個網路被拒絕（VPN 或 IP 地區受限）")
        if r.status == 429 or r.status >= 500:
            last = r.status
            time.sleep(2 + 3 * k)
            continue
        try:
            j = json.loads(body.decode("utf-8"))
        except ValueError as e:
            last = e
            time.sleep(2 + 3 * k)
            continue
        if j.get("retCode") == 0:
            return j["result"]
        if j.get("retCode") in (10006, 10018):
            time.sleep(2 + 3 * k)
            continue
        raise BybitError(f"{path} -> {j.get('retCode')} {j.get('retMsg')}")
    raise BybitError(f"連線失敗：{path} ({last})")


def telegram(text):
    tok, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT")
    if not tok or not chat:
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=20) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


def usdt_perps(now):
    """合約清單一天更新一次，省流量。"""
    f = os.path.join(ROOT, "data", "instruments.json")
    cache = load_json(f, {})
    if cache.get("ts", 0) > now - 24 * H and cache.get("list"):
        return cache["list"]
    out, cursor = [], None
    while True:
        p = {"category": "linear", "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        res = get("/v5/market/instruments-info", p)
        for it in res.get("list", []):
            if (it.get("quoteCoin") == "USDT" and it.get("contractType") == "LinearPerpetual"
                    and it.get("status") == "Trading"):
                out.append(it["symbol"])
        cursor = res.get("nextPageCursor")
        if not cursor:
            break
    save_json(f, {"ts": now, "list": out})
    return out


def update_klines(sym, now, keep_h):
    """每個幣只保留最近 keep_h 小時，存成小 JSON；每小時只抓新的幾根。"""
    f = os.path.join(KDIR, f"{sym}.json")
    rows = load_json(f, [])
    start = rows[-1][0] if rows else now - keep_h * H
    if rows and now - start > 900 * H:  # 太久沒更新就整段重抓
        rows, start = [], now - keep_h * H
    res = get("/v5/market/kline", {"category": "linear", "symbol": sym, "interval": "60",
                                   "start": int(start), "end": int(now), "limit": 1000})
    new = [[int(x[0])] + [float(y) for y in x[1:7]] for x in res.get("list", [])]
    merged = {r[0]: r for r in rows}
    for r in new:
        merged[r[0]] = r
    rows = [merged[k] for k in sorted(merged) if k + H <= now][-keep_h:]
    save_json(f, rows)
    return rows


def regularize(rows):
    if not rows:
        return rows
    out = [rows[0]]
    for r in rows[1:]:
        while r[0] - out[-1][0] > H:  # 補缺漏的小時
            c = out[-1][4]
            out.append([out[-1][0] + H, c, c, c, c, 0.0, 0.0])
        out.append(r)
    return out


def funding(sym, start, now):
    try:
        res = get("/v5/market/funding/history", {"category": "linear", "symbol": sym,
                                                 "startTime": int(start), "endTime": int(now), "limit": 200})
    except BybitError:
        return None, None
    pts = sorted((int(x["fundingRateTimestamp"]), float(x["fundingRate"])) for x in res.get("list", []))
    return [p[0] for p in pts], [p[1] for p in pts]


def sizing(pl, cfg):
    lev = max(1, min(cfg["lev_max"], int(1 / (pl["worst_dist"] + cfg["mmr"] + 0.02))))
    N = cfg["risk_per_trade"] * cfg["equity_usdt"] / pl["plan_loss"]
    return lev, min(N, cfg["margin_cap"] * cfg["equity_usdt"] * lev)


def line_for(x):
    r, pl = x["r"], x["pl"]
    lv = " / ".join(fmt(p) for p in pl["levels"])
    return (f"{x['symbol']}｜{reason_txt(r)}｜現價 {fmt(x['price'])}（最高到 Fib {x['peak_ext']:.1f}）\n"
            f"  分批空 {lv}｜停損 {fmt(pl['stop'])}｜第一目標 {fmt(pl['tp1'])}\n"
            f"  建議 {x['lev']} 倍、總名目約 {x['N']:.0f} USDT｜浮動 {r['R']:+.2f}R")


def main():
    for d in (KDIR, LOGS, WWW):
        os.makedirs(d, exist_ok=True)
    if "--test" in sys.argv:
        ok = telegram("拉盤放空提示：Telegram 測試成功")
        print("Telegram 測試", "成功" if ok else "失敗（檢查 TG_TOKEN / TG_CHAT）")
        return
    P = load_json(os.path.join(ROOT, "best_params.json"), DEFAULTS)
    cfg = load_json(os.path.join(ROOT, "config.json"), CONFIG_DEFAULT)
    state = load_json(os.path.join(LOGS, "state.json"), {"notified": {}, "summary_date": ""})
    now = int(time.time() * 1000)
    keep_h = int(P["box_hours"] + P["pump_window"] + P["entry_window"] + P["max_hold"] + 60)
    errors, live, watch, combo = [], [], [], []
    t0 = time.time()

    for s in usdt_perps(now):
        try:
            rows = regularize(update_klines(s, now, keep_h))
        except BybitError as e:
            errors.append(f"{s}: {e}")
            if "403" in str(e):
                break
            continue
        n = len(rows)
        if n < P["box_hours"] + P["pump_window"] + 30:
            continue
        ts, o, h, l, c, v, t = (list(col) for col in zip(*rows))
        A = (o, h, l, c, v, ts)
        live_from = max(0, n - int(P["entry_window"] + P["max_hold"]) - 2)
        for ev in detect_events_lite(ts, h, l, v, t, P, live_from):
            ev["symbol"] = s
            fts, frate = funding(s, ev["ts"] - 24 * H, now)
            r = simulate(A, ev, P, fts, frate)
            combo.append({"key": f"{s}|{ev['ts']}", "symbol": s, "status": r["status"], "reason": reason_txt(r),
                          "pnl": r["pnl"], "plan_loss": r["plan_loss"], "worst_dist": r["worst_dist"],
                          "entry_ts": r.get("entry_ts"), "exit_ts": r.get("exit_ts")})
            if r["status"] == "no_trade" or (r["status"] == "closed" and now - r["exit_ts"] > 48 * H):
                continue
            pl = plan(ev, P)
            lev, N = sizing(pl, cfg)
            live.append({"symbol": s, "ev": ev, "r": r, "pl": pl, "lev": lev, "N": N, "price": c[-1],
                         "peak_ext": (max(h[ev["i"]:]) - ev["bl"]) / (ev["bh"] - ev["bl"]),
                         "funding": frate[-1] if frate else None})
        B = int(P["box_hours"])
        width = max(h[-B:]) / min(l[-B:]) - 1
        base_seg = v[-B - 48:-48]
        vbase = sum(base_seg) / len(base_seg) * 24 if base_seg else 0
        v4 = sum(v[-4:]) * 6
        if vbase > 0 and width <= P["box_max_width"] and v4 / vbase >= cfg["watch_rvol"]:
            watch.append({"symbol": s, "width": width, "rvol": v4 / vbase, "price": c[-1],
                          "box": (min(l[-B:]), max(h[-B:])), "t24": sum(t[-24:])})

    save_json(os.path.join(LOGS, "live.json"), {"ts": now, "events": combo})  # 給 combo_paper.py（合併模擬盤）

    # 新訊號／狀態改變 → 立即推播
    for x in live:
        key = f"{x['symbol']}|{x['ev']['ts']}"
        st = x["r"]["status"] + ("_tp1" if x["r"].get("tp1_done") else "")
        if state["notified"].get(key) != st:
            telegram("【拉盤放空】狀態更新\n" + line_for(x))
            state["notified"][key] = st
    # 中午總表
    today = datetime.now(TW).strftime("%Y-%m-%d")
    if datetime.now(TW).hour >= 12 and state.get("summary_date") != today:
        msg = [f"【拉盤放空】{today} 中午總表"]
        msg += [line_for(x) for x in live] or ["目前沒有符合條件的拉盤。"]
        if watch:
            watch.sort(key=lambda w: -w["rvol"])
            msg.append("觀察名單（盤整中、量放大）：" + "、".join(f"{w['symbol']} {w['rvol']:.1f}x" for w in watch[:10]))
        if errors:
            msg.append(f"資料錯誤 {len(errors)} 筆")
        if telegram("\n".join(msg)):
            state["summary_date"] = today
    # 模擬盤紀錄：每筆結束的訊號寫一行，累積 4 週後拿來和回測比
    logged = set(state.get("logged", []))
    pf = os.path.join(LOGS, "paper_trades.csv")
    for x in live:
        r = x["r"]
        key = f"{x['symbol']}|{x['ev']['ts']}"
        if r["status"] == "closed" and key not in logged:
            new_file = not os.path.exists(pf)
            with open(pf, "a", encoding="utf-8") as f:
                if new_file:
                    f.write("幣,觸發,首筆成交,出場,成交批數,出場原因,R,名目報酬%\n")
                f.write(f"{x['symbol']},{tw(x['ev']['ts'])},{tw(r['entry_ts'])},{tw(r['exit_ts'])},"
                        f"{r['n_fills']},{reason_txt(r)},{r['R']:.2f},{r['pnl']*100:.2f}\n")
            logged.add(key)
    state["logged"] = sorted(k for k in logged if int(k.split("|")[1]) > now - 60 * 24 * H)
    # 只保留 30 天內的通知紀錄
    state["notified"] = {k: v for k, v in state["notified"].items() if int(k.split("|")[1]) > now - 30 * 24 * H}
    save_json(os.path.join(LOGS, "state.json"), state)
    write_dashboard(live, watch, P, cfg, now, errors, os.path.join(WWW, "index.html"), LOGS)
    with open(os.path.join(LOGS, "scan.log"), "a", encoding="utf-8") as f:
        f.write(f"{datetime.now(TW):%m-%d %H:%M} 訊號 {len(live)}、觀察 {len(watch)}、錯誤 {len(errors)}、"
                f"{time.time()-t0:.0f} 秒\n")


if __name__ == "__main__":
    main()
