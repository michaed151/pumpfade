"""策略三：美股組合的「動能 70%」— 手機自動模擬盤（只用 Python 內建功能）。

規則與電腦回測相同（ls-ratio-us/us_momentum3.py 的 V7）：
- 標的：75 檔有上 Bybit 美股永續合約的大型股，價格用 Yahoo 實股日 K
- 每月最後一個交易日收盤，算 12-1 動能（21 個交易日前收盤 ÷ 252 個交易日前收盤 − 1）
- 依分數由高到低挑 10 檔，每個產業最多 2 檔；等權重（各 10%）、只做多、總曝險 1 倍
- 資金分 4 份，每份每 21 個交易日換股一次，起始錯開 0/5/10/15 個交易日（分批換股，2026-12-19 測試後採用）
- 換股在判斷日的下一個交易日開盤；成本：換手 × 0.105%，資金費率每天 0.009% × 曝險
- 資金以 BYUSDT 當保證金，年息用 config.json 的 byusdt_apr（pumpfade apr 設定，預設 1.3%）
- 這部分用總資金的 70%；另外 30% 由 turtle_paper.py（海龜）管理

由 run_loop.sh 每小時呼叫；美股收盤後（美東 16:30 後）有新的完整交易日才做事。不會下任何真實訂單。
"""
import os
import sys
import time
from datetime import datetime

import turtle_paper as T

D = os.path.join(T.ROOT, "mm")
SHARE = 0.70
FEE, FUND = 0.00055 + 0.0005, 0.00009
TOP, PER_SECTOR = 10, 2
N_TR, GAP, STEP = 4, 5, 21  # 4 份、錯開 5 天、每 21 個交易日
SECT = {}
for _s, _n in {"半導體": "NVDA AVGO AMD INTC MU TSM QCOM ARM ASML AMAT KLAC LRCX TXN",
               "軟體": "MSFT ORCL ADBE CRM NOW PLTR SNOW NET CRWD PANW INTU SHOP",
               "網路媒體": "GOOGL META NFLX DIS SPOT RBLX UBER BKNG MELI AMZN DKNG",
               "硬體": "AAPL CSCO DELL ANET IBM",
               "金融加密": "COIN MSTR HOOD PYPL SOFI JPM BAC GS V MA AXP BX",
               "消費": "WMT COST KO PEP MCD NKE HD PG TSLA",
               "醫療": "LLY UNH JNJ PFE MRK ABBV ISRG TMO",
               "能源工業": "XOM BA GE LMT"}.items():
    for _t in _n.split():
        SECT[_t] = _s


def pick(data, day):
    """用 day（含）以前的收盤算分數，回傳 [(股票, 分數)]。"""
    sc = []
    for tk, rows in data.items():
        idx = next((k for k in range(len(rows) - 1, -1, -1) if rows[k][0] <= day), None)
        if idx is None or idx < 252 or rows[idx][0] != day:
            continue
        sc.append((rows[idx - 21][4] / rows[idx - 252][4] - 1, tk))
    sc.sort(reverse=True)
    cnt, out = {}, []
    for s, tk in sc:
        sec = SECT.get(tk, tk)
        if cnt.get(sec, 0) >= PER_SECTOR:
            continue
        cnt[sec] = cnt.get(sec, 0) + 1
        out.append((tk, s))
        if len(out) >= TOP:
            break
    return out


def bar(data, tk, day):
    return next((r for r in data.get(tk) or [] if r[0] == day), None)


def value(tr, data, day, field):
    """一份資金的部位市值：field 1＝開盤、4＝收盤；沒資料就用最後已知價格。"""
    v = 0.0
    for tk, h in tr["hold"].items():
        b = bar(data, tk, day)
        if b:
            h["last"] = b[field]
        v += h["units"] * h["last"]
    return v


def rebalance(tr, k, picks, data, day, msgs):
    V = tr["cash"] + value(tr, data, day, 1)
    target = {tk: V / TOP for tk, _ in picks}
    turnover, new = 0.0, {}
    for tk in set(target) | set(tr["hold"]):
        cur = tr["hold"].get(tk)
        b = bar(data, tk, day)
        px = b[1] if b else (cur["last"] if cur else None)
        cv = cur["units"] * px if cur and px else 0.0
        tv = target.get(tk, 0.0) if px else 0.0
        turnover += abs(tv - cv)
        if tv > 0:
            new[tk] = {"units": tv / px, "entry": cur["entry"] if cur else px,
                       "since": cur["since"] if cur else day, "last": px}
    cost = turnover * FEE
    added = [tk for tk in target if tk not in tr["hold"]]
    removed = [tk for tk in tr["hold"] if tk not in target]
    tr["hold"] = new
    tr["cash"] = V - cost - sum(h["units"] * h["last"] for h in new.values())
    with open(os.path.join(D, "rebalance.csv"), "a", encoding="utf-8") as fh:
        fh.write(f"{day},第{k + 1}份,{V:.2f},{cost:.2f}," + " ".join(f"{tk}:{s:.2f}" for tk, s in picks) + "\n")
    msgs.append(f"第 {k + 1}/{N_TR} 份換股（{day} 開盤，約 {V:.0f} USDT）：\n  持有 " +
                "、".join(f"{tk}({T.bybit_symbol(tk)}) {s:+.0%}" for tk, s in picks) +
                f"\n  新增 {'、'.join(added) or '無'}｜賣出 {'、'.join(removed) or '無'}｜換手成本 {cost:.2f} USDT")


def step_day(state, day, prev, data, msgs):
    n = state["n"]  # 這是開始後第幾個交易日（0 起算）
    for k, tr in enumerate(state["tr"]):
        if n >= k * GAP and (n - k * GAP) % STEP == 0:
            picks = pick(data, prev)
            if len(picks) >= 5:
                rebalance(tr, k, picks, data, day, msgs)
    tot = 0.0
    for tr in state["tr"]:
        pos = value(tr, data, day, 4)
        tr["cash"] -= FUND * pos
        tr["cash"] += (tr["cash"] + pos) * T.byusdt_apr() / 252
        tot += tr["cash"] + pos
    state["equity"] = tot
    state["peak"] = max(state.get("peak", tot), tot)
    state["last_day"] = day
    state["n"] = n + 1
    with open(os.path.join(D, "equity.csv"), "a", encoding="utf-8") as fh:
        fh.write(f"{day},{tot:.2f}\n")


def main():
    os.makedirs(D, exist_ok=True)
    cfg = T.load(os.path.join(T.ROOT, "config.json"), {})
    sp = os.path.join(D, "state.json")
    state = T.load(sp, {})
    target = T.last_complete_day()
    if state.get("v") == 2 and state["last_day"] >= target and "--force" not in sys.argv:
        summary(state)
        T.save(sp, state)
        return
    errors, data = [], {}
    for tk in T.STOCKS:
        try:
            rows = [r for r in T.yahoo_daily(tk, "2y") if r[0] <= target]
            if rows:
                data[tk] = rows
        except T.ApiError as e:
            errors.append(str(e))
        time.sleep(0.2)
    days = sorted({r[0] for rows in data.values() for r in rows})
    if not days:
        errors.append("Yahoo 全部抓不到，下個小時再試")
    else:
        if state.get("v") != 2:  # 2026-12-19 改為 4 份分批換股，舊的動能模擬盤重來
            eq = float(cfg.get("equity_usdt", 1000)) * SHARE
            state = {"v": 2, "equity": eq, "start_equity": eq, "started": days[-1], "last_day": days[-1], "n": 0,
                     "peak": eq, "tr": [{"cash": eq / N_TR, "hold": {}} for _ in range(N_TR)]}
            T.telegram(f"【策略三 美股組合｜動能 70%】模擬盤啟動：資金 {eq:.0f} USDT。\n"
                       f"12-1 動能前 10 名、每產業最多 2 檔、等權重；資金分 4 份，每 21 個交易日換一次、錯開 5 天。\n"
                       f"第 1 份在下一個交易日開盤建倉，約 3 週內 4 份建完。")
        msgs = []
        new_days = [d for d in days if d > state["last_day"]]
        for day in new_days:
            if sum(1 for rows in data.values() if rows[-1][0] >= day) < len(data) * 0.5:
                continue
            prev = days[days.index(day) - 1]
            step_day(state, day, prev, data, msgs)
        if msgs:
            dd = 1 - state["equity"] / state["peak"]
            T.telegram(f"【策略三 美股組合｜動能 70%】\n" + "\n".join(msgs) +
                       f"\n動能資金 {state['equity']:.2f} USDT（{state['equity'] / state['start_equity'] - 1:+.1%}，"
                       f"距高點 −{dd:.1%}）")
    if errors:
        with open(os.path.join(D, "errors.log"), "a", encoding="utf-8") as fh:
            fh.write(f"--- {datetime.now(T.TW):%Y-%m-%d %H:%M}\n" + "\n".join(errors[:20]) + "\n")
    with open(os.path.join(D, "run.log"), "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(T.TW):%m-%d %H:%M} 交易日 {state.get('last_day')}、資金 {state.get('equity', 0):.2f}、"
                 f"持股 {len(merged(state))}、錯誤 {len(errors)}\n")
    summary(state)
    T.save(sp, state)


def merged(state):
    """4 份資金合併後的持股：{股票: (市值, 平均報酬)}。"""
    out = {}
    for tr in state.get("tr", []):
        for tk, h in tr["hold"].items():
            v, c = out.get(tk, (0.0, 0.0))
            out[tk] = (v + h["units"] * h["last"], c + h["units"] * h["entry"])
    return out


def summary(state):
    if "equity" not in state:
        return
    today = datetime.now(T.TW).strftime("%Y-%m-%d")
    if datetime.now(T.TW).hour < 12 or state.get("summary_date") == today:
        return
    m = merged(state)
    hold = "、".join(f"{tk} {v / state['equity']:.0%}倉 {v / c - 1:+.1%}" for tk, (v, c) in
                     sorted(m.items(), key=lambda x: -x[1][0])) or "尚未建倉"
    dd = 1 - state["equity"] / state.get("peak", state["equity"])
    if T.telegram(f"【策略三 美股組合｜動能 70%】{today}\n資金 {state['equity']:.2f} USDT"
                  f"（{state['equity'] / state['start_equity'] - 1:+.1%}，自 {state['started']} 起，距高點 −{dd:.1%}）\n"
                  f"持股：{hold}"):
        state["summary_date"] = today


if __name__ == "__main__":
    main()
