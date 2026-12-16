"""策略二：多空比大師 — 手機自動模擬盤（只用 Python 內建功能）。

規則與電腦回測相同（ls-ratio-master/strategy2.py 的基準參數），每筆風險 1.25%：
- 每月 1 號：幣安與 Bybit 都有的 USDT 永續，取前 30 天成交額前 30 名
- 小幣異常不做（上市未滿 90 天、7 天漲 > 50%、近 7 天量 > 前 90 天平均 4 倍）
- 日線（台灣 08:00 收盤）：多空比 > 1、比前一天高、收紅 K → 隔天只做多；全反 → 只做空
- 4h 收盤同方向三條件成立 → 下一根 4h 開盤進場
- 停損 ATR(14,4h)×3，停利 = 停損 × 3，最多持有 42 根 4h（7 天）
- 每筆停損虧總資金 1.25%，同時最多 3 筆，同一幣只持有一筆
- 手續費 0.055%＋滑價 0.05%（雙邊）、資金費率照實計

由 run_loop.sh 每小時呼叫；只有新的 4h K 棒收盤時才做事。不會下任何真實訂單。
"""
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(ROOT, "ls")
KD = os.path.join(D, "k4h")
TW = timezone(timedelta(hours=8))
H4 = 4 * 3600_000
DAY = 24 * 3600_000

P = {"atr_mult": 3.0, "rr": 3.0, "max_hold": 42, "risk": 0.0125, "max_pos": 3, "max_notional": 2.0,
     "top_n": 30, "taker_fee": 0.00055, "slip": 0.0005,
     "anom_min_age_days": 90, "anom_ret7": 0.5, "anom_vol_surge": 4.0}
STABLE = {"USDC", "FDUSD", "TUSD", "BUSD", "DAI", "USDP", "USDE", "PYUSD", "EUR", "GBP"}
KEEP_BARS = 700


class ApiError(RuntimeError):
    pass


_conns = {}


def get(host, path, params, tries=5):
    url = path + "?" + urllib.parse.urlencode(params)
    last = None
    for k in range(tries):
        try:
            c = _conns.get(host) or http.client.HTTPSConnection(host, timeout=25)
            _conns[host] = c
            c.request("GET", url, headers={"User-Agent": "ls-paper/1.0", "Accept-Encoding": "identity"})
            r = c.getresponse()
            body = r.read()
        except (http.client.HTTPException, OSError) as e:
            last = e
            try:
                _conns.pop(host).close()
            except Exception:
                pass
            time.sleep(2 + 3 * k)
            continue
        if r.status in (403, 451):
            raise ApiError(f"{host} 回 {r.status}：網路被拒絕（VPN 或地區限制）")
        if r.status in (418, 429) or r.status >= 500:
            last = r.status
            time.sleep(10 + 10 * k)
            continue
        j = json.loads(body.decode("utf-8"))
        if host == "api.bybit.com":
            if j.get("retCode") == 0:
                return j["result"]
            raise ApiError(f"bybit {path} {j.get('retMsg')}")
        if r.status != 200:
            raise ApiError(f"{path} {r.status} {body[:120]}")
        return j
    raise ApiError(f"連線失敗：{host}{path} ({last})")


def bn(path, params):
    return get("fapi.binance.com", path, params)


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


def load(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def tw(ms, f="%m/%d %H:%M"):
    return datetime.fromtimestamp(ms / 1000, TW).strftime(f)


def fmt(x):
    return f"{x:.6g}"


# ---------------- 選幣 ----------------
def binance_perps():
    info = bn("/fapi/v1/exchangeInfo", {})
    return {s["symbol"]: int(s.get("onboardDate") or 0) for s in info["symbols"]
            if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT"
            and s.get("status") == "TRADING" and s.get("baseAsset") not in STABLE and "DOM" not in s["symbol"]}


def bybit_symbols():
    out, cur = set(), None
    while True:
        p = {"category": "linear", "limit": 1000}
        if cur:
            p["cursor"] = cur
        res = get("api.bybit.com", "/v5/market/instruments-info", p)
        out |= {x["symbol"] for x in res.get("list", []) if x.get("quoteCoin") == "USDT"}
        cur = res.get("nextPageCursor")
        if not cur:
            return out


def refresh_universe(state, now):
    month = datetime.fromtimestamp(now / 1000, timezone.utc).strftime("%Y-%m")
    if state.get("month") == month and state.get("universe"):
        return
    perps = binance_perps()
    try:
        by = bybit_symbols()
        perps = {s: v for s, v in perps.items() if s in by}
    except ApiError:
        pass
    day0 = now - now % DAY  # 本月 1 號以前的完整日（與回測相同：用前一天為止的 30 天）
    vols = []
    for s in perps:
        try:
            ks = bn("/fapi/v1/klines", {"symbol": s, "interval": "1d", "endTime": day0 - 1, "limit": 30})
        except ApiError:
            continue
        if len(ks) >= 20:
            vols.append((sum(float(k[7]) for k in ks), s))
        time.sleep(0.03)
    vols.sort(reverse=True)
    state["universe"] = [s for _, s in vols[:P["top_n"]]]
    state["onboard"] = {s: perps[s] for s in state["universe"]}
    state["month"] = month


# ---------------- K 線快取 ----------------
def klines(sym, now):
    os.makedirs(KD, exist_ok=True)
    f = os.path.join(KD, f"{sym}.json")
    rows = load(f, [])
    if rows and now - rows[-1][0] < 150 * H4:
        new = bn("/fapi/v1/klines", {"symbol": sym, "interval": "4h", "startTime": rows[-1][0], "limit": 200})
    else:
        new = bn("/fapi/v1/klines", {"symbol": sym, "interval": "4h", "limit": 650})
        rows = []
    m = {r[0]: r for r in rows}
    for x in new:
        m[int(x[0])] = [int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[7]), float(x[10])]
    allr = [m[k] for k in sorted(m)]
    closed = [r for r in allr if r[0] + H4 <= now][-KEEP_BARS:]
    save(f, closed)
    cur = [r for r in allr if r[0] + H4 > now]
    return closed, (cur[0] if cur else None)


# ---------------- 指標（與 strategy2.py 相同） ----------------
def ratio(qv, tbq):
    sell = qv - tbq
    return tbq / sell if sell > 0 else None


def wilder_atr(h, l, c, n=14):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    atr = [None] * len(tr)
    if len(tr) > n:
        atr[n - 1] = sum(tr[:n]) / n
        for i in range(n, len(tr)):
            atr[i] = (atr[i - 1] * (n - 1) + tr[i]) / n
    return atr


def daily(rows):
    days = {}
    for r in rows:
        d = r[0] // DAY
        days.setdefault(d, []).append(r)
    out = []
    for d in sorted(days):
        g = days[d]
        if len(g) == 6:
            out.append({"day": d, "o": g[0][1], "h": max(x[2] for x in g), "l": min(x[3] for x in g), "c": g[-1][4],
                        "qv": sum(x[5] for x in g), "tbq": sum(x[6] for x in g)})
    return out


def evaluate(sym, rows, onboard_ms):
    """回傳最後一根已收盤 4h 的訊號方向、是否小幣異常、ATR。"""
    if len(rows) < 30:
        return 0, False, None, "資料不足"
    o, h, l, c = ([r[k] for r in rows] for k in (1, 2, 3, 4))
    i = len(rows) - 1
    atr = wilder_atr(h, l, c)[i]
    ds = daily(rows)
    prev_day = rows[i][0] // DAY - 1
    idx = {d["day"]: k for k, d in enumerate(ds)}
    if prev_day not in idx or idx[prev_day] < 1:
        return 0, False, atr, "缺日線"
    k = idx[prev_day]
    if ds[k - 1]["day"] != prev_day - 1:
        return 0, False, atr, "缺日線"
    dr, drp = ratio(ds[k]["qv"], ds[k]["tbq"]), ratio(ds[k - 1]["qv"], ds[k - 1]["tbq"])
    bias = 0
    if dr and drp:
        if dr > 1 and dr > drp and ds[k]["c"] > ds[k]["o"]:
            bias = 1
        elif dr < 1 and dr < drp and ds[k]["c"] < ds[k]["o"]:
            bias = -1
    # 小幣異常（用前一天以前的日線）
    age = (prev_day - (onboard_ms // DAY)) if onboard_ms else 10 ** 6
    closes = [d["c"] for d in ds[:k + 1]]
    qvs = [d["qv"] for d in ds[:k + 1]]
    ret7 = closes[-1] / closes[-8] - 1 if len(closes) >= 8 else None
    v7 = sum(qvs[-7:]) / 7 if len(qvs) >= 7 else None
    base = qvs[:-7][-90:]
    surge = v7 / (sum(base) / len(base)) if v7 and len(base) >= 30 else None
    anom = age < P["anom_min_age_days"] or (ret7 is not None and ret7 > P["anom_ret7"]) or \
        (surge is not None and surge > P["anom_vol_surge"])
    r4, r4p = ratio(rows[i][5], rows[i][6]), ratio(rows[i - 1][5], rows[i - 1][6])
    sig = 0
    if bias and r4 and r4p:
        if bias > 0 and r4 > 1 and r4 > r4p and c[i] > o[i]:
            sig = 1
        elif bias < 0 and r4 < 1 and r4 < r4p and c[i] < o[i]:
            sig = -1
    return sig, anom, atr, ""


# ---------------- 持倉管理 ----------------
def funding_sum(sym, t0, t1):
    try:
        lst = bn("/fapi/v1/fundingRate", {"symbol": sym, "startTime": t0, "endTime": t1, "limit": 1000})
        return sum(float(x["fundingRate"]) for x in lst)
    except ApiError:
        return 0.0


def manage(pos, rows, now):
    """用已收盤的 4h 逐根檢查停損／停利／時間；回傳 (出場價, 原因, 出場 K 棒結束時間) 或 None。"""
    side, sl, tp = pos["side"], pos["sl"], pos["tp"]
    for r in rows:
        if r[0] < pos["entry_bar"] or r[0] <= pos.get("checked", -1):
            continue
        o, h, l, c = r[1], r[2], r[3], r[4]
        pos["checked"] = r[0]
        bars = (r[0] - pos["entry_bar"]) // H4 + 1
        if side > 0:
            if l <= sl:
                return min(sl, o), "停損", r[0] + H4
            if h >= tp:
                return max(tp, o), "停利", r[0] + H4
        else:
            if h >= sl:
                return max(sl, o), "停損", r[0] + H4
            if l <= tp:
                return min(tp, o), "停利", r[0] + H4
        if bars >= P["max_hold"]:
            return c, "時間到", r[0] + H4
    return None


def log_trade(t):
    f = os.path.join(D, "paper_trades.csv")
    new = not os.path.exists(f)
    with open(f, "a", encoding="utf-8") as fh:
        if new:
            fh.write("幣,方向,進場,出場,進場價,出場價,停損%,出場原因,R,報酬%,損益USDT,資金USDT\n")
        fh.write(f"{t['symbol']},{'多' if t['side'] > 0 else '空'},{tw(t['entry_bar'])},{tw(t['exit_ts'])},"
                 f"{fmt(t['entry'])},{fmt(t['exit'])},{t['stop_pct'] * 100:.2f},{t['reason']},{t['R']:.2f},"
                 f"{t['pnl'] * 100:.2f},{t['pnl_usdt']:.2f},{t['equity_after']:.2f}\n")


def main():
    os.makedirs(D, exist_ok=True)
    cfg = load(os.path.join(ROOT, "config.json"), {})
    sp = os.path.join(D, "state.json")
    state = load(sp, {})
    now = int(time.time() * 1000)
    last_closed = now - now % H4 - H4  # 最近一根已收盤 4h 的開盤時間
    if "equity" not in state:
        state.update(equity=float(cfg.get("equity_usdt", 1000)), start_equity=float(cfg.get("equity_usdt", 1000)),
                     started=now, positions=[], last_bar=0)
        telegram(f"【策略二 多空比大師】模擬盤啟動：資金 {state['equity']:.0f} USDT，每筆風險 1.25%，同時最多 3 筆。")
    if state.get("last_bar", 0) >= last_closed and "--force" not in sys.argv:
        summary(state, now)
        save(sp, state)
        return
    refresh_universe(state, now)
    cost = 2 * (P["taker_fee"] + P["slip"])
    errors = []
    data = {}
    syms = sorted(set(state["universe"]) | {p["symbol"] for p in state["positions"]})
    for s in syms:
        try:
            data[s] = klines(s, now)
        except ApiError as e:
            errors.append(f"{s}: {e}")
        time.sleep(0.05)
    # 1) 先處理持倉
    still = []
    for pos in state["positions"]:
        if pos["symbol"] not in data:
            still.append(pos)
            continue
        res = manage(pos, data[pos["symbol"]][0], now)
        if not res:
            still.append(pos)
            continue
        px, reason, ets = res
        side, entry = pos["side"], pos["entry"]
        pnl = side * (px / entry - 1) - cost - side * funding_sum(pos["symbol"], pos["entry_bar"], ets)
        pnl_usdt = pnl * pos["notional"]
        state["equity"] += pnl_usdt
        t = dict(pos, exit=px, reason=reason, exit_ts=ets, pnl=pnl, R=pnl / pos["stop_pct"], pnl_usdt=pnl_usdt,
                 equity_after=state["equity"])
        log_trade(t)
        telegram(f"【策略二】平倉 {pos['symbol']} {'多' if side > 0 else '空'}｜{reason}\n"
                 f"進場 {fmt(entry)} → 出場 {fmt(px)}｜{t['R']:+.2f}R，{pnl_usdt:+.2f} USDT\n"
                 f"模擬資金 {state['equity']:.2f} USDT（{state['equity'] / state['start_equity'] - 1:+.1%}）")
    state["positions"] = still
    # 2) 找新訊號（只看最新一根已收盤 4h）
    for s in state["universe"]:
        if s not in data or len(state["positions"]) >= P["max_pos"]:
            continue
        if any(p["symbol"] == s for p in state["positions"]):
            continue
        rows, cur = data[s]
        if not rows or rows[-1][0] != last_closed or cur is None:
            continue
        sig, anom, atr, why = evaluate(s, rows, state["onboard"].get(s, 0))
        if sig == 0 or anom or not atr:
            continue
        entry = cur[1]  # 下一根 4h 的開盤價
        d = P["atr_mult"] * atr
        if d <= 0 or d >= entry * 0.5:
            continue
        stop_pct = d / entry
        notional = min(P["risk"] * state["equity"] / stop_pct, P["max_notional"] * state["equity"])
        pos = {"symbol": s, "side": sig, "entry": entry, "entry_bar": cur[0], "sl": entry - sig * d,
               "tp": entry + sig * P["rr"] * d, "stop_pct": stop_pct, "notional": notional}
        state["positions"].append(pos)
        lev = notional / state["equity"]
        telegram(f"【策略二】開倉 {s} {'做多' if sig > 0 else '做空'}（模擬）\n"
                 f"進場 {fmt(entry)}｜停損 {fmt(pos['sl'])}（{stop_pct:.1%}）｜停利 {fmt(pos['tp'])}\n"
                 f"名目 {notional:.0f} USDT（約 {lev:.1f} 倍）｜最多持有到 {tw(cur[0] + P['max_hold'] * H4)}")
    state["last_bar"] = last_closed
    if errors:
        with open(os.path.join(D, "errors.log"), "a", encoding="utf-8") as fh:
            fh.write(f"--- {datetime.now(TW):%Y-%m-%d %H:%M}\n" + "\n".join(errors) + "\n")
    with open(os.path.join(D, "run.log"), "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(TW):%m-%d %H:%M} 資金 {state['equity']:.2f}、持倉 {len(state['positions'])}、"
                 f"錯誤 {len(errors)}\n")
    summary(state, now)
    save(sp, state)


def summary(state, now):
    today = datetime.now(TW).strftime("%Y-%m-%d")
    if datetime.now(TW).hour < 12 or state.get("summary_date") == today:
        return
    pos = "\n".join(f"  {p['symbol']} {'多' if p['side'] > 0 else '空'} 進場 {fmt(p['entry'])}｜停損 {fmt(p['sl'])}｜停利 {fmt(p['tp'])}"
                    for p in state["positions"]) or "  無"
    if telegram(f"【策略二 多空比大師】{today} 模擬盤\n資金 {state['equity']:.2f} USDT"
                f"（{state['equity'] / state['start_equity'] - 1:+.1%}，自 {tw(state['started'], '%m/%d')} 起）\n持倉：\n{pos}"):
        state["summary_date"] = today


if __name__ == "__main__":
    main()
