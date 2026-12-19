"""策略三：美股組合的「海龜 30%」（只做多）— 手機自動模擬盤（只用 Python 內建功能）。

規則與電腦回測相同（ls-ratio-us/us_methods.py 的 turtle，只做多）：
- 標的：75 檔有上 Bybit 美股永續合約的大型股，價格用 Yahoo 實股日 K（美股正規時段）
- 收盤價突破「前 55 個交易日最高價」→ 下一個交易日開盤做多
- 停損：進場價 − 2 × ATR(20)；出場：跌破「前 20 個交易日最低價」
- 用總資金的 30%（另外 70% 由 mom_paper.py 動能管理）；每筆停損虧這 30% 的 0.4%，同時最多 5 筆，單筆名目 ≤ 這部分資金
- 成本：手續費 0.055%＋滑價 0.05%（雙邊）、資金費率每天 0.009%（保守）
- 資金以 BYUSDT 當保證金，年息用 config.json 的 byusdt_apr（pumpfade apr 設定，預設 1.3%）

由 run_loop.sh 每小時呼叫；只有美股收盤（美東 16:30 後）出現新的完整交易日才做事。
台灣時間約早上 5～6 點收到當天訊號，當晚美股開盤（台灣 21:30／22:30）進場。不會下任何真實訂單。
"""
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(ROOT, "tt")
TW = timezone(timedelta(hours=8))

P = {"n_in": 55, "n_out": 20, "atr_n": 20, "stop_n": 2.0, "risk": 0.004, "max_pos": 5, "max_notional": 1.0,
     "fee": 0.00055 + 0.0005, "fund_day": 0.00009}
STOCKS = ("AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO ORCL AMD INTC MU TSM QCOM ARM ASML AMAT KLAC LRCX TXN ADBE "
          "CRM NOW PLTR SNOW NET CRWD PANW SHOP UBER NFLX DIS COIN MSTR HOOD PYPL SOFI JPM BAC GS V MA WMT COST "
          "KO PEP MCD NKE LLY UNH JNJ PFE MRK ABBV XOM BA GE LMT IBM CSCO DELL ANET HD BKNG INTU ISRG TMO PG "
          "AXP BX MELI SPOT RBLX DKNG").split()
BYBIT_NAME = {"AMD": "AMDSTOCKUSDT"}  # Bybit 合約名稱和股票代號不同的
SHARE = 0.30  # 佔總資金比例


def byusdt_apr():
    """BYUSDT 年息（%），用 pumpfade apr 設定；沒設定時用 1.3%。"""
    c = load(os.path.join(ROOT, "config.json"), {})
    try:
        return float(c.get("byusdt_apr", 1.3)) / 100
    except (TypeError, ValueError):
        return 0.013


def bybit_symbol(tk):
    return BYBIT_NAME.get(tk, tk + "USDT")


# ---------------- 共用 ----------------
class ApiError(RuntimeError):
    pass


_conns = {}


def get_json(host, path, tries=4):
    last = None
    for k in range(tries):
        try:
            c = _conns.get(host) or http.client.HTTPSConnection(host, timeout=25)
            _conns[host] = c
            c.request("GET", path, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 13) turtle-paper/1.0",
                                            "Accept": "application/json", "Accept-Encoding": "identity"})
            r = c.getresponse()
            body = r.read()
        except (http.client.HTTPException, OSError) as e:
            last = e
            try:
                _conns.pop(host).close()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2 + 3 * k)
            continue
        if r.status == 429 or r.status >= 500:
            last = r.status
            time.sleep(5 + 10 * k)
            continue
        if r.status != 200:
            raise ApiError(f"{host} {r.status} {body[:100]!r}")
        return json.loads(body.decode("utf-8"))
    raise ApiError(f"連線失敗：{host} ({last})")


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


def fmt(x):
    return f"{x:.2f}" if x >= 10 else f"{x:.4g}"


# ---------------- 美東時間 ----------------
def et_now(utc=None):
    """美東時間（自己算夏令時間，不依賴手機時區資料庫）。"""
    u = utc or datetime.now(timezone.utc)
    y = u.year

    def nth_sunday(month, n):
        d = datetime(y, month, 1, tzinfo=timezone.utc)
        d += timedelta(days=(6 - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)

    start = nth_sunday(3, 2) + timedelta(hours=7)   # 3 月第 2 個週日 02:00 EST
    end = nth_sunday(11, 1) + timedelta(hours=6)    # 11 月第 1 個週日 02:00 EDT
    off = -4 if start <= u < end else -5
    return (u + timedelta(hours=off)).replace(tzinfo=None), off


def last_complete_day():
    """最近一個『已收盤』的美東日期字串（只看時間；假日交給資料判斷）。"""
    t, _ = et_now()
    d = t.date()
    if t.hour * 60 + t.minute < 16 * 60 + 30:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


# ---------------- 資料 ----------------
def yahoo_daily(tk, rng="1y"):
    """日 K（預設一年）：[(日期, o, h, l, c)]，只留完整的 K 棒。"""
    q = urllib.parse.quote(tk)
    last = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            j = get_json(host, f"/v8/finance/chart/{q}?range={rng}&interval=1d&includePrePost=false")
            break
        except ApiError as e:
            last = e
    else:
        raise ApiError(f"{tk}: {last}")
    res = (j.get("chart") or {}).get("result") or []
    if not res:
        raise ApiError(f"{tk}: Yahoo 沒有資料")
    r = res[0]
    off = int(r["meta"].get("gmtoffset", -18000))
    qd = r["indicators"]["quote"][0]
    rows = []
    for k, ts in enumerate(r.get("timestamp") or []):
        o, h, l, c = (qd[x][k] for x in ("open", "high", "low", "close"))
        if None in (o, h, l, c) or h < l:
            continue
        day = datetime.fromtimestamp(ts + off, timezone.utc).date().isoformat()
        rows.append((day, float(o), float(h), float(l), float(c)))
    out = {}
    for x in rows:
        out[x[0]] = x
    return [out[k] for k in sorted(out)]


def wilder_atr(h, l, c, n):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    atr = [None] * len(tr)
    if len(tr) > n:
        atr[n - 1] = sum(tr[:n]) / n
        for i in range(n, len(tr)):
            atr[i] = (atr[i - 1] * (n - 1) + tr[i]) / n
    return atr


# ---------------- 主流程 ----------------
def log_trade(t):
    f = os.path.join(D, "paper_trades.csv")
    new = not os.path.exists(f)
    with open(f, "a", encoding="utf-8") as fh:
        if new:
            fh.write("股票,Bybit合約,進場日,出場日,進場價,出場價,停損%,出場原因,持有天數,R,報酬%,損益USDT,資金USDT\n")
        fh.write(f"{t['tk']},{bybit_symbol(t['tk'])},{t['entry_day']},{t['exit_day']},{fmt(t['entry'])},{fmt(t['exit'])},"
                 f"{t['stop_pct'] * 100:.2f},{t['reason']},{t['days']},{t['R']:.2f},{t['pnl'] * 100:.2f},"
                 f"{t['pnl_usdt']:.2f},{t['equity_after']:.2f}\n")


def step_day(state, day, data, msgs):
    """處理一個新的完整交易日 day：先成交昨天的訊號，再檢查持倉出場，最後找今天收盤的新訊號。"""
    eq = state["equity"]
    # 1) 昨天收盤的訊號 → 今天開盤進場
    still_pending = []
    for pd_ in state["pending"]:
        rows = data.get(pd_["tk"])
        bar = next((r for r in rows or [] if r[0] == day), None)
        if bar is None:
            still_pending.append(pd_)  # 這檔今天沒資料（停牌或抓失敗），明天再試
            continue
        entry = bar[1]
        stop = entry - P["stop_n"] * pd_["atr"]
        if stop <= 0 or stop >= entry:
            continue
        sp = (entry - stop) / entry
        notional = min(P["risk"] * eq / sp, P["max_notional"] * eq)
        state["positions"].append({"tk": pd_["tk"], "entry": entry, "stop": stop, "stop_pct": sp,
                                   "notional": notional, "entry_day": day, "days": 0})
        msgs.append(f"進場 {pd_['tk']}（{bybit_symbol(pd_['tk'])}）做多 {fmt(entry)}｜停損 {fmt(stop)}（{sp:.1%}）｜"
                    f"名目 {notional:.0f} USDT")
    state["pending"] = still_pending
    # 2) 持倉：先看停損，再看是否跌破前 20 日低點
    exited_today, keep = set(), []
    for p in state["positions"]:
        rows = data.get(p["tk"]) or []
        idx = next((k for k, r in enumerate(rows) if r[0] == day), None)
        if idx is None:
            keep.append(p)
            continue
        _, o, h, l, c = rows[idx]
        p["days"] += 1
        lo20 = min(r[3] for r in rows[max(0, idx - P["n_out"]):idx]) if idx >= P["n_out"] else None
        px = why = None
        if l <= p["stop"]:
            px, why = min(p["stop"], o), "停損"
        elif lo20 is not None and l < lo20:
            px, why = min(o, lo20), "跌破20日低點"
        if why is None:
            keep.append(p)
            continue
        pnl = px / p["entry"] - 1 - 2 * P["fee"] - P["fund_day"] * p["days"]
        pnl_usdt = pnl * p["notional"]
        state["equity"] += pnl_usdt
        t = dict(p, exit=px, reason=why, exit_day=day, pnl=pnl, R=pnl / p["stop_pct"], pnl_usdt=pnl_usdt,
                 equity_after=state["equity"])
        log_trade(t)
        exited_today.add(p["tk"])
        msgs.append(f"出場 {p['tk']}｜{why}｜{fmt(p['entry'])} → {fmt(px)}，{t['R']:+.2f}R，{pnl_usdt:+.2f} USDT")
    state["positions"] = keep
    # 3) 今天收盤的新訊號（明天開盤進場）
    busy = {p["tk"] for p in state["positions"]} | {x["tk"] for x in state["pending"]} | exited_today
    for tk in STOCKS:
        if len(state["positions"]) + len(state["pending"]) >= P["max_pos"]:
            break
        if tk in busy:
            continue
        rows = data.get(tk) or []
        idx = next((k for k, r in enumerate(rows) if r[0] == day), None)
        if idx is None or idx < P["n_in"] + P["atr_n"]:
            continue
        hi55 = max(r[2] for r in rows[idx - P["n_in"]:idx])
        c = rows[idx][4]
        if c <= hi55:
            continue
        atr = wilder_atr([r[2] for r in rows[:idx + 1]], [r[3] for r in rows[:idx + 1]],
                         [r[4] for r in rows[:idx + 1]], P["atr_n"])[idx]
        if not atr:
            continue
        state["pending"].append({"tk": tk, "atr": atr, "signal_day": day, "close": c})
        msgs.append(f"新訊號 {tk}（{bybit_symbol(tk)}）收盤 {fmt(c)} 突破 55 日高 {fmt(hi55)}｜"
                    f"下個交易日開盤做多，預估停損 {fmt(c - P['stop_n'] * atr)}")
    state["equity"] += state["equity"] * byusdt_apr() / 252  # BYUSDT 年息
    state["last_day"] = day


def main():
    os.makedirs(D, exist_ok=True)
    cfg = load(os.path.join(ROOT, "config.json"), {})
    sp = os.path.join(D, "state.json")
    state = load(sp, {})
    target = last_complete_day()
    if state.get("v") != 2:  # 2026-12-19 改成組合裡的 30%、每筆風險 0.4%，舊的模擬盤重來
        eq = float(cfg.get("equity_usdt", 1000)) * SHARE
        state = {"v": 2, "equity": eq, "start_equity": eq, "started": target, "positions": [], "pending": [],
                 "last_day": None}
        telegram(f"【策略三 美股組合｜海龜 30%】模擬盤啟動：資金 {eq:.0f} USDT，只做多、每筆風險 0.4%、同時最多 5 筆。\n"
                 f"每天美股收盤後（台灣早上 5～6 點）通知訊號。")
    if state.get("last_day") and state["last_day"] >= target and "--force" not in sys.argv:
        summary(state)
        save(sp, state)
        return
    errors, data = [], {}
    tks = list(dict.fromkeys(STOCKS + [p["tk"] for p in state["positions"]] + [x["tk"] for x in state["pending"]]))
    for tk in tks:
        try:
            rows = [r for r in yahoo_daily(tk) if r[0] <= target]
            if rows:
                data[tk] = rows
        except ApiError as e:
            errors.append(str(e))
        time.sleep(0.2)
    days = sorted({r[0] for rows in data.values() for r in rows})
    if not days:
        errors.append("Yahoo 全部抓不到，下個小時再試")
    else:
        if not state.get("last_day"):
            state["last_day"] = days[-2] if len(days) > 1 else days[-1]  # 第一次：只看最新一天的訊號
        msgs = []
        for day in [d for d in days if d > state["last_day"]]:
            if sum(1 for rows in data.values() if rows and rows[-1][0] >= day) < len(data) * 0.5:
                continue  # 這一天只有少數股票有資料（可能是部分資料），跳過
            step_day(state, day, data, msgs)
        if msgs:
            telegram(f"【策略三 美股組合｜海龜 30%】{state['last_day']} 收盤\n" + "\n".join(msgs) +
                     f"\n模擬資金 {state['equity']:.2f} USDT（{state['equity'] / state['start_equity'] - 1:+.1%}）")
    if errors:
        with open(os.path.join(D, "errors.log"), "a", encoding="utf-8") as fh:
            fh.write(f"--- {datetime.now(TW):%Y-%m-%d %H:%M}\n" + "\n".join(errors[:20]) + "\n")
    with open(os.path.join(D, "run.log"), "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(TW):%m-%d %H:%M} 交易日 {state.get('last_day')}、資金 {state['equity']:.2f}、"
                 f"持倉 {len(state['positions'])}、待進場 {len(state['pending'])}、錯誤 {len(errors)}\n")
    summary(state)
    save(sp, state)


def summary(state):
    today = datetime.now(TW).strftime("%Y-%m-%d")
    if datetime.now(TW).hour < 12 or state.get("summary_date") == today:
        return
    pos = "\n".join(f"  {p['tk']} 進場 {fmt(p['entry'])}（{p['entry_day']}）｜停損 {fmt(p['stop'])}"
                    for p in state["positions"]) or "  無"
    pend = "、".join(x["tk"] for x in state["pending"]) or "無"
    if telegram(f"【策略三 美股組合｜海龜 30%】{today} 模擬盤\n資金 {state['equity']:.2f} USDT"
                f"（{state['equity'] / state['start_equity'] - 1:+.1%}，自 {state['started']} 起）\n"
                f"持倉：\n{pos}\n下個交易日開盤（台灣晚上）待進場：{pend}"):
        state["summary_date"] = today


if __name__ == "__main__":
    main()
